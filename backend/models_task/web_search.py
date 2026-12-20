"""
web_search.py (FIXED)
─────────────────────────────────────────────
Searches DuckDuckGo, Wikipedia, Serpstack, and Serply.
Returns raw context for the Query Router / Final Model.

Dependencies:
    pip install ddgs wikipedia requests lxml beautifulsoup4
"""

import logging
import re
import concurrent.futures
import trafilatura
import os
import time

import requests
from django.core.cache import cache

from backend.mcp_client import PublicAdapter

logger = logging.getLogger("hero_ai.web_search")

SEARCH_SECONDS = 10
ENOUGH_SECONDS = 5          # after this, do not wait for the others when DuckDuckGo has results


# ── DuckDuckGo ────────────────────────────────────────────────────────────────

_PAGE_BYTES = 3 * 1024 * 1024
_PAGE_SECONDS = 8


def _download(url: str) -> bytes:
    """
    A web page. Anyone can own a page that the search finds, and it may redirect to an address inside our own
    network, so only public addresses are read, and not more than a page needs.
    """
    with requests.Session() as http:
        http.trust_env = False
        http.max_redirects = 5
        http.mount("https://", PublicAdapter())
        http.mount("http://", PublicAdapter())
        with http.get(url, stream=True, timeout=(4, _PAGE_SECONDS), headers={
                "User-Agent": "Mozilla/5.0 (compatible; HerosAI/1.0)", "Accept": "text/html,*/*;q=0.5"}) as response:
            if response.status_code != 200:
                return b""
            page, deadline = b"", time.monotonic() + _PAGE_SECONDS
            for chunk in response.iter_content(65536):
                page += chunk
                if len(page) > _PAGE_BYTES or time.monotonic() > deadline:
                    return b""
            return page


def _scrape_page(url: str) -> str:
    """Fetch and extract readable text from a URL, truncated to 3000 chars."""
    try:
        downloaded = _download(url)
        if not downloaded:
            return ""
        text = trafilatura.extract(downloaded, include_links=False, include_images=False)
        if text:
            return text[:3000]
    except Exception as e:
        logger.error(f"[web_search] Trafilatura error scraping {url}: {e}")
    return ""

def _search_duckduckgo(query: str, max_results: int = 5) -> list[dict]:
    """Return a list of {source, title, url, snippet} dicts from DuckDuckGo."""
    try:
        from ddgs import DDGS
        results = []
        with DDGS() as ddgs:
            for r in ddgs.text(query, max_results=max_results):
                if not str(r.get("href", "")).startswith("http"):      # an advert or a broken link
                    continue
                results.append({
                    "source": "DuckDuckGo",
                    "title":   r.get("title", ""),
                    "url":     r.get("href",  ""),
                    "snippet": r.get("body",  ""),
                })
        
        # Scrape full text for top 2 URLs concurrently
        top_urls = [r["url"] for r in results[:2] if r.get("url")]
        
        if top_urls:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                scraped_texts = list(executor.map(_scrape_page, top_urls))
                
            for i, text in enumerate(scraped_texts):
                if text and len(text) > 50:
                    results[i]["snippet"] = text + "\n[End of full page context]"

        return results
    except Exception as e:
        logger.error(f"[web_search] DuckDuckGo error: {e}")
        return []


# ── Wikipedia ─────────────────────────────────────────────────────────────────

_STOPWORDS = frozenset("the a an of in on for to and or is are was were who what when where why how did does do "
                       "latest current today now news price new".split())


def _words(text: str) -> set:
    return {w for w in re.findall(r"\w+", text.lower()) if w not in _STOPWORDS}


def _search_wikipedia(query: str, sentences: int = 5) -> dict | None:
    """
    Return {title, url, summary} of the best matching article, or None.

    The page title must share a real word with the query. Wikipedia always offers *some* page,
    and an unrelated one used to be handed to the model as evidence.
    """
    import wikipedia
    try:
        wikipedia.set_lang("en")
        wikipedia.set_user_agent("HerosAI/1.0 (hudson@heros.ai)")
        wanted = _words(query)
        for title in wikipedia.search(query, results=3):
            if not (_words(title) & wanted):
                continue
            try:
                page = wikipedia.page(title, auto_suggest=False)
            except (wikipedia.exceptions.DisambiguationError, wikipedia.exceptions.PageError):
                continue
            summary = " ".join(re.split(r"(?<=[.!?])\s+", page.summary)[:sentences])
            return {"title": page.title, "url": page.url, "summary": summary}
    except Exception as e:
        logger.error(f"[web_search] Wikipedia error: {e}")
    return None


# ── Serpstack ─────────────────────────────────────────────────────────────────

def _search_serpstack(query: str, max_results: int = 5) -> list[dict]:
    api_key = os.getenv("Serpstack")
    if not api_key:
        logger.error("[web_search] Serpstack API key not found in env.")
        return None
        
    try:
        params = {
            'access_key': api_key,
            'query': query,
            'num': max_results
        }
        response = requests.get('http://api.serpstack.com/search', params=params, timeout=10)
        response.raise_for_status()
        data = response.json()
        
        if 'error' in data:
            logger.error(f"[web_search] Serpstack returned error: {data['error']}")
            return None
            
        results = []
        for r in data.get("organic_results", [])[:max_results]:
            results.append({
                "source": "Serpstack",
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "snippet": r.get("snippet", ""),
                "published_at": r.get("displayed_link", "")
            })
        return results
    except Exception as e:
        logger.error(f"[web_search] Serpstack error: {type(e).__name__}")       # the message holds the address with our key
        return None


# ── Serply ─────────────────────────────────────────────────────────────────

def _search_serply(query: str, max_results: int = 5) -> list[dict]:
    api_key = os.getenv("Serply")
    if not api_key:
        logger.error("[web_search] Serply API key not found in env.")
        return []
        
    try:
        headers = {
            'X-Api-Key': api_key,
            'Content-Type': 'application/json'
        }
        url = f"https://api.serply.io/v1/search/q={requests.utils.quote(query)}"
        if cache.get("serply_used_up"):
            return []
        response = requests.get(url, headers=headers, timeout=10)
        if response.status_code == 402:         # no free searches left: asking again only costs time
            cache.set("serply_used_up", True, 6 * 3600)
        response.raise_for_status()
        data = response.json()
        
        results = []
        for r in data.get("results", [])[:max_results]:
            results.append({
                "source": "Serply",
                "title": r.get("title", ""),
                "url": r.get("link", ""),
                "snippet": r.get("snippet", "") or r.get("description", ""),
            })
        return results
    except Exception as e:
        logger.error(f"[web_search] Serply error: {e}")
        return []

def _search_serpstack_with_fallback(query: str, max_results: int = 3) -> tuple:
    results = _search_serpstack(query, max_results)
    if results is None:
        return (True, _search_serply(query, max_results))
    return (False, results)


def _clean_and_dedupe(results: list, seen_urls: set, max_length: int = 1000) -> list:
    cleaned = []
    for r in results:
        url = r.get("url", "").strip()
        if not url or url in seen_urls:
            continue
            
        snippet = r.get("snippet", "").strip()
        if not snippet:
            continue
            
        # Basic cleanup: remove extra whitespace, trim length
        snippet = " ".join(snippet.split())
        if len(snippet) > max_length:
            snippet = snippet[:max_length] + "..."
            
        seen_urls.add(url)
        r["snippet"] = snippet
        cleaned.append(r)
        
        if len(cleaned) >= 3:
            break
    return cleaned

# ── Raw Search Fetcher ───────────────────────────────────────────────────────

def perform_web_search(query: str) -> str:
    """
    Search DuckDuckGo + Wikipedia + (Serpstack -> Serply) and return the raw text context.
    """
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=3)
    futures = [
        executor.submit(_search_duckduckgo, query, 5),
        executor.submit(_search_wikipedia, query, 5),
        executor.submit(_search_serpstack_with_fallback, query, 5),
    ]
    # Answer with whatever has arrived by then instead of waiting for the slowest site
    started = time.monotonic()
    while time.monotonic() - started < SEARCH_SECONDS:
        _, waiting = concurrent.futures.wait(futures, timeout=0.2)
        ready = futures[0].done() and not futures[0].exception() and futures[0].result()
        if not waiting or (ready and time.monotonic() - started > ENOUGH_SECONDS):
            break
    executor.shutdown(wait=False, cancel_futures=True)

    def result_or(future, default):
        try:
            return future.result(timeout=0) if future.done() else default
        except Exception:
            return default

    ddg_raw = result_or(futures[0], []) or []
    wiki = result_or(futures[1], None)
    serpstack_failed, serp_raw = result_or(futures[2], (True, []))
    serp_raw = serp_raw or []

    # Status Logging
    wiki_status = "1 RESULTS" if wiki else "NO RESULTS"
    print(f"[WebSearch] Wikipedia: {wiki_status}")
    
    ddg_status = f"{len(ddg_raw)} RESULTS" if ddg_raw else "NO RESULTS"
    print(f"[WebSearch] DuckDuckGo: {ddg_status}")
    
    if serpstack_failed:
        print("[WebSearch] Serpstack: FAILED")
        serply_status = f"{len(serp_raw)} RESULTS" if serp_raw else "NO RESULTS"
        print(f"[WebSearch] Serply: {serply_status}")
    else:
        serpstack_status = f"{len(serp_raw)} RESULTS" if serp_raw else "NO RESULTS"
        print(f"[WebSearch] Serpstack: {serpstack_status}")

    # Formatting and Cleanup
    context_parts = []
    seen_urls = set()
    
    if wiki:
        context_parts.append(
            f"=== Wikipedia ===\nTitle: {wiki['title']}\nURL: {wiki['url']}\nContent:\n{wiki['summary']}")

    ddg_cleaned = _clean_and_dedupe(ddg_raw, seen_urls)
    if ddg_cleaned:
        lines = ["=== DuckDuckGo ==="]
        for i, r in enumerate(ddg_cleaned, 1):
            source_txt = f"Result {i}\nTitle: {r.get('title', '')}\nURL: {r.get('url', '')}\nContent:\n{r.get('snippet', '')}"
            if r.get("published_at"):
                source_txt += f"\nPublished: {r.get('published_at')}"
            lines.append(source_txt)
        context_parts.append("\n\n".join(lines))
        
    serp_cleaned = _clean_and_dedupe(serp_raw, seen_urls)
    if serp_cleaned:
        provider_name = "Serply" if serpstack_failed else "Serpstack"
        lines = [f"=== {provider_name} ==="]
        for i, r in enumerate(serp_cleaned, 1):
            source_txt = f"Result {i}\nTitle: {r.get('title', '')}\nURL: {r.get('url', '')}\nContent:\n{r.get('snippet', '')}"
            if r.get("published_at"):
                source_txt += f"\nPublished: {r.get('published_at')}"
            lines.append(source_txt)
        context_parts.append("\n\n".join(lines))
        
    return "\n\n".join(context_parts)