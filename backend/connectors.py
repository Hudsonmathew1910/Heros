"""
backend/connectors.py
---------------------
Connectors: live services Heros can look things up in. All are free and read-only.
toolbox.py decides when one is used; mcp_servers.py has the services that speak MCP.

To add one: write a function that takes the input text and the user's token and returns a list of
(title, url, text), then add it to CONNECTORS.
"""

import difflib
import hashlib
import html
import re
import threading
from dataclasses import dataclass
from datetime import date
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable
from urllib.parse import quote
from xml.etree import ElementTree

import requests
from django.core.cache import cache

_HEADERS = {"User-Agent": "HerosAI/1.0"}


class NeedsToken(Exception):
    """The user has not connected this account yet. The message, if any, says what to tell the user."""


def _get(url, headers=None, _seconds=8, **params):
    r = requests.get(url, params=params, headers={**_HEADERS, **(headers or {})}, timeout=_seconds)
    r.raise_for_status()
    return r.json()


def _plain(markup, limit=600):
    text = html.unescape(re.sub(r"<[^>]+>", " ", markup or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


# ── Services without an account ──────────────────────────────────────────────

_WEATHER = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
    82: "violent showers", 85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}


_place_lock = threading.Lock()


def _find_place(text):
    """
    Where a place is: {name, admin1, country, latitude, longitude}, or None.

    OpenStreetMap knows states and puts the best known place first. Open-Meteo's own search does not: it gives
    Genoa for "Goa". It only helps out when OpenStreetMap cannot be reached.
    """
    text = " ".join(text.lower().split())
    key = "place_" + hashlib.sha256(text.encode()).hexdigest()
    place = cache.get(key)
    if place:
        return place
    try:
        with _place_lock:           # its rules: one request at a time, and remember the answers
            found = _get("https://nominatim.openstreetmap.org/search", q=text, format="jsonv2", limit=1,
                         addressdetails=1, layer="address", **{"accept-language": "en"})
    except requests.RequestException:
        city, *region = [p.strip() for p in text.split(",")]
        for p in _get("https://geocoding-api.open-meteo.com/v1/search", name=city, count=10).get("results") or []:
            names = [str(p.get(k, "")).lower() for k in ("name", "country", "country_code", "admin1")]
            if names[0] == city and all(r in names for r in region):
                return p
        return None
    if not found:
        return None
    address = found[0].get("address") or {}
    place = {"name": found[0].get("name") or text.title(), "admin1": address.get("state"), "country": address.get("country"),
             "latitude": found[0]["lat"], "longitude": found[0]["lon"]}
    cache.set(key, place, 30 * 24 * 3600)
    return place


def _weather(text, token=None):
    place = _find_place(text)
    if not place:
        return []
    data = _get(
        "https://api.open-meteo.com/v1/forecast", latitude=place["latitude"], longitude=place["longitude"],
        timezone="auto", forecast_days=7,
        current="temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m",
        daily="weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset")
    now, days = data["current"], data["daily"]
    lines = [
        f"Now ({now['time']} local time): {_WEATHER.get(now['weather_code'], 'unknown')}, {now['temperature_2m']}°C, "
        f"feels like {now['apparent_temperature']}°C, humidity {now['relative_humidity_2m']}%, "
        f"wind {now['wind_speed_10m']} km/h, rain {now['precipitation']} mm"]
    for i, day in enumerate(days["time"]):
        lines.append(
            f"{date.fromisoformat(day):%A} {day}: {_WEATHER.get(days['weather_code'][i], 'unknown')}, {days['temperature_2m_min'][i]} to "
            f"{days['temperature_2m_max'][i]}°C, chance of rain {days['precipitation_probability_max'][i]}%, "
            f"sunrise {days['sunrise'][i][-5:]}, sunset {days['sunset'][i][-5:]}")
    name = ", ".join(dict.fromkeys(filter(None, (place["name"], place.get("admin1"), place.get("country")))))
    return [(f"Weather in {name}", "https://open-meteo.com/", "\n".join(lines))]


def _currency(text, token=None):
    codes = re.findall(r"\b[A-Z]{3}\b", text.upper())
    if not codes:
        return []
    data = _get(f"https://open.er-api.com/v6/latest/{codes[0]}")
    rates = data.get("rates") or {}
    number = re.search(r"\d[\d,]*(?:\.\d+)?", text)
    amount = float(number.group().replace(",", "")) if number else 1.0
    targets = [c for c in codes[1:] if c in rates]
    targets = targets or [c for c in ("USD", "EUR", "GBP", "INR", "JPY") if c != codes[0] and c in rates]
    if not targets:
        return []
    lines = [f"{amount:,.2f} {codes[0]} = {amount * rates[c]:,.2f} {c} (1 {codes[0]} = {rates[c]} {c})" for c in targets]
    lines.append(f"Daily reference rate, updated {data.get('time_last_update_utc', '')}")
    return [(f"{codes[0]} exchange rate", "https://www.exchangerate-api.com", "\n".join(lines))]


def _crypto(text, token=None):
    coins = []
    for name in re.split(r"[,&]|\band\b", text)[:3]:
        if name.strip():
            coins += _get("https://api.coingecko.com/api/v3/search", query=name.strip()).get("coins", [])[:1]
    if not coins:
        return []
    prices = _get("https://api.coingecko.com/api/v3/simple/price", ids=",".join(c["id"] for c in coins),
                  vs_currencies="usd,eur,inr", include_24hr_change="true", include_market_cap="true")
    results = []
    for c in coins:
        p = prices.get(c["id"]) or {}
        if "usd" in p:
            results.append((
                f"{c['name']} ({c['symbol']}) price", f"https://www.coingecko.com/en/coins/{c['id']}",
                f"USD {p['usd']:,} | EUR {p.get('eur', 0):,} | INR {p.get('inr', 0):,}\n"
                f"Change in 24 hours: {p.get('usd_24h_change') or 0:.2f}%\n"
                f"Market cap: USD {p.get('usd_market_cap') or 0:,.0f}"))
    return results


def _wikipedia(text, token=None):
    data = _get("https://en.wikipedia.org/w/api.php", action="query", format="json", generator="search",
                gsrsearch=text, gsrlimit=3, prop="extracts|info", exintro=1, explaintext=1, exlimit=3, inprop="url")
    pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p["index"])
    return [(p["title"], p["fullurl"], p["extract"][:1800]) for p in pages if p.get("extract")]


_NOT_THE_WORD = {"what", "whats", "s", "does", "do", "is", "the", "a", "an", "of", "word", "mean", "means", "meaning",
                 "define", "definition", "synonym", "synonyms", "for", "me", "please", "tell", "give"}


def _dictionary(text, token=None):
    words = re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", text)
    # "what does ephemeral mean" instead of one word
    words = [w for w in words if w.lower() not in _NOT_THE_WORD] or words
    if not words:
        return []
    results = []
    for entry in _get(f"https://api.dictionaryapi.dev/api/v2/entries/en/{quote(words[-1], safe='')}")[:2]:
        lines = [f"Pronunciation: {entry['phonetic']}"] if entry.get("phonetic") else []
        for meaning in entry["meanings"]:
            for d in meaning["definitions"][:3]:
                example = f" Example: {d['example']}" if d.get("example") else ""
                lines.append(f"({meaning['partOfSpeech']}) {d['definition']}{example}")
            if meaning.get("synonyms"):
                lines.append(f"Synonyms: {', '.join(meaning['synonyms'][:8])}")
        results.append((f"Definition of {entry['word']}", (entry.get("sourceUrls") or [""])[0], "\n".join(lines)))
    return results


def _papers(text, token=None):
    words = re.findall(r"[\w-]+", text)
    r = requests.get("https://export.arxiv.org/api/query", headers=_HEADERS, timeout=10, params={
        "search_query": " AND ".join(f"all:{w}" for w in words[:8]), "max_results": 4, "sortBy": "relevance"})
    r.raise_for_status()
    ns = {"a": "http://www.w3.org/2005/Atom"}
    results = []
    for e in ElementTree.fromstring(r.content).findall("a:entry", ns):
        authors = [a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)]
        results.append((
            _plain(e.findtext("a:title", "", ns), 200), e.findtext("a:id", "", ns),
            f"Authors: {', '.join(authors[:5])}\nPublished: {e.findtext('a:published', '', ns)[:10]}\n"
            f"Abstract: {_plain(e.findtext('a:summary', '', ns), 900)}"))
    return results


def _health(text, token=None):
    """Both services are often slow, so both are asked and the first with results wins."""
    pool = ThreadPoolExecutor(max_workers=2)
    jobs, error = [pool.submit(f, text) for f in (_europe_pmc, _pubmed)], None
    try:
        for job in as_completed(jobs):
            try:
                if job.result():
                    return job.result()
            except Exception as e:
                error = e
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if error:
        raise error
    return []


def _pubmed(text):
    api = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
    ids = _get(f"{api}/esearch.fcgi", _seconds=12, db="pubmed", term=f"{text} AND hasabstract", retmode="json",
               sort="relevance", retmax=4)["esearchresult"].get("idlist")
    if not ids:
        return []
    r = requests.get(f"{api}/efetch.fcgi", headers=_HEADERS, timeout=12,
                     params={"db": "pubmed", "id": ",".join(ids), "retmode": "xml"})
    r.raise_for_status()

    def words(node):
        return re.sub(r"\s+", " ", "".join(node.itertext())).strip() if node is not None else ""

    results = []
    for a in ElementTree.fromstring(r.content).findall("PubmedArticle"):
        authors = [words(n) for n in a.findall(".//Author/LastName")]
        kinds = [words(n) for n in a.findall(".//PublicationType")]
        results.append((
            words(a.find(".//ArticleTitle"))[:200], f"https://pubmed.ncbi.nlm.nih.gov/{words(a.find('.//PMID'))}/",
            f"Authors: {', '.join(authors[:5])}\nPublished: {words(a.find('.//PubDate')) or '?'} | "
            f"Type: {', '.join(kinds[:3])}\n"
            f"Abstract: {' '.join(words(n) for n in a.findall('.//Abstract/AbstractText'))[:1100]}"))
    return results


def _europe_pmc(text):
    data = _get("https://www.ebi.ac.uk/europepmc/webservices/rest/search", _seconds=20, format="json", resultType="core",
                pageSize=4, query=f"{text} AND HAS_ABSTRACT:Y")
    results = []
    for p in (data.get("resultList") or {}).get("result", []):
        results.append((
            _plain(p.get("title"), 200), f"https://europepmc.org/article/{p['source']}/{p['id']}",
            f"Authors: {str(p.get('authorString', ''))[:120]}\nPublished: {p.get('firstPublicationDate', '?')} | "
            f"Type: {', '.join(((p.get('pubTypeList') or {}).get('pubType') or [])[:3])} | Cited by: {p.get('citedByCount', 0)}\n"
            f"Abstract: {_plain(p.get('abstractText'), 1100)}"))
    return results


def _hackernews(text, token=None):
    url = "https://hn.algolia.com/api/v1/search"
    if re.fullmatch(r"\s*(top|front page|today|latest|news)?\s*", text, re.IGNORECASE):
        hits = _get(url, tags="front_page", hitsPerPage=12)["hits"]
    else:
        hits = _get(url, query=text, tags="story", hitsPerPage=8)["hits"]
    results = []
    for h in hits:
        talk = f"https://news.ycombinator.com/item?id={h['objectID']}"
        results.append((h["title"], h.get("url") or talk,
                        f"{h.get('points', 0)} points, {h.get('num_comments', 0)} comments, "
                        f"posted {h['created_at'][:10]}. Discussion: {talk}"))
    return results


def _stackoverflow(text, token=None):
    api = "https://api.stackexchange.com/2.3"
    found = _get(f"{api}/search/advanced", site="stackoverflow", q=text, order="desc", sort="relevance",
                 answers=1, pagesize=3, filter="withbody").get("items", [])
    if not found:
        return []
    ids = ";".join(str(q["question_id"]) for q in found)
    best = {}
    for a in _get(f"{api}/questions/{ids}/answers", site="stackoverflow", order="desc", sort="votes",
                  pagesize=20, filter="withbody").get("items", []):
        if a["question_id"] not in best or a.get("is_accepted"):
            best[a["question_id"]] = a
    results = []
    for q in found:
        body = f"Question: {_plain(q['body'], 500)}"
        answer = best.get(q["question_id"])
        if answer:
            kind = "Accepted answer" if answer.get("is_accepted") else "Top answer"
            body += f"\n{kind} ({answer['score']} votes): {_plain(answer['body'], 1300)}"
        results.append((html.unescape(q["title"]), q["link"], body))
    return results


def _books(text, token=None):
    data = _get("https://openlibrary.org/search.json", q=text, limit=6,
                fields="title,author_name,first_publish_year,key,number_of_pages_median,ratings_average,subject")
    results = []
    for b in data.get("docs", []):
        rating = f"{b['ratings_average']:.1f} of 5" if b.get("ratings_average") else "none"
        results.append((
            b["title"], f"https://openlibrary.org{b['key']}",
            f"Author: {', '.join(b.get('author_name', ['unknown'])[:3])}\n"
            f"First published: {b.get('first_publish_year', '?')} | Pages: {b.get('number_of_pages_median', '?')} | Rating: {rating}\n"
            f"Subjects: {', '.join(b.get('subject', [])[:6])}"))
    return results


def _packages(text, token=None):
    words = text.split()
    wanted = words[0].lower() if len(words) > 1 and words[0].lower() in ("pypi", "npm") else None
    name = words[-1] if words else ""
    if not re.fullmatch(r"(@[\w-][\w.-]*/)?[\w-][\w.-]*", name):
        return []
    results = []
    if wanted != "npm" and not name.startswith("@"):
        r = requests.get(f"https://pypi.org/pypi/{name}/json", headers=_HEADERS, timeout=8)
        if r.ok:
            data = r.json()
            i, released = data["info"], (data.get("urls") or [{}])[0].get("upload_time", "?")[:10]
            results.append((
                f"{i['name']} on PyPI (Python)", i["package_url"],
                f"Latest version: {i['version']} (released {released})\nNeeds Python: {i.get('requires_python') or 'any'}\n"
                f"Summary: {i.get('summary')}\nInstall: pip install {i['name']}"))
    if wanted != "pypi":
        r = requests.get(f"https://registry.npmjs.org/{quote(name, safe='@')}/latest", headers=_HEADERS, timeout=8)
        if r.ok:
            i = r.json()
            results.append((
                f"{i['name']} on npm (JavaScript)", f"https://www.npmjs.com/package/{i['name']}",
                f"Latest version: {i['version']}\nLicence: {i.get('license')}\n"
                f"Summary: {i.get('description')}\nInstall: npm install {i['name']}"))
    return results


def _mdn(text, token=None):
    docs = _get("https://developer.mozilla.org/api/v1/search", q=text, size=5).get("documents", [])
    return [(d["title"], f"https://developer.mozilla.org{d['mdn_url']}", _plain(d.get("summary"), 700)) for d in docs]


def _tv(text, token=None):
    results = []
    for i, found in enumerate(_get("https://api.tvmaze.com/search/shows", q=text)[:3]):
        s = found["show"]
        channel = (s.get("network") or s.get("webChannel") or {}).get("name", "?")
        rating = (s.get("rating") or {}).get("average") or "?"
        lines = [f"Status: {s.get('status')} | First shown: {s.get('premiered')} | Ended: {s.get('ended') or '-'}",
                 f"Channel: {channel} | Genres: {', '.join(s.get('genres', []))} | Rating: {rating} of 10",
                 _plain(s.get("summary"), 500)]
        if i == 0:
            more = _get(f"https://api.tvmaze.com/shows/{s['id']}?embed[]=nextepisode&embed[]=previousepisode")
            for label, key in (("Next episode", "nextepisode"), ("Latest episode", "previousepisode")):
                e = (more.get("_embedded") or {}).get(key)
                if e:
                    lines.append(f"{label}: season {e['season']} episode {e['number']}, \"{e['name']}\", {e['airdate']}")
        results.append((s["name"], s["url"], "\n".join(lines)))
    return results


# ── Services with the user's own account ─────────────────────────────────────

# Reading a repository's code, for a review or a question about it
_CODE_WORDS = r"\b(code|codes|codebase|source|files?|review|audit|structure|tree|implementation|read)\b"
_CODE_CHARS = 17_000                # all files of one lookup together
_FILE_CHARS = 4_000                 # one file, when several are read
_ONE_FILE_CHARS = 18_000            # one file asked for by its path
_SKIP_DIRS = re.compile(r"(^|/)(node_modules|vendor|dist|build|staticfiles|\.git|\.github|__pycache__|\.venv|venv|env|"
                        r"migrations|coverage|\.next|\.idea|\.vscode|site-packages|bower_components)/", re.IGNORECASE)
_CODE_FILE = re.compile(r"\.(py|js|jsx|ts|tsx|mjs|cjs|go|rs|java|kt|kts|swift|rb|php|cs|c|cc|cpp|h|hpp|scala|dart|lua|"
                        r"vue|svelte|sql|sh|ps1|html|css|scss|ya?ml|toml|json|md|txt|cfg|ini|gradle)$|(^|/)(Dockerfile|Makefile|Procfile)$",
                        re.IGNORECASE)
_SKIP_FILE = re.compile(r"(\.min\.(js|css)$|\.map$|(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|"
                        r"Pipfile\.lock|composer\.lock|Cargo\.lock|\.env[^/]*|.*secret[^/]*|.*credential[^/]*)$)", re.IGNORECASE)
# What tells the most about an app: one README, one list of packages, then its main code files
_README = r"(^|/)README\.md$"
_MANIFEST = r"(^|/)(requirements\.txt|pyproject\.toml|package\.json|go\.mod|Cargo\.toml|pom\.xml|composer\.json|Gemfile)$"
_KEY_CODE = [r"(^|/)(main|app|server|index|wsgi|asgi)\.(py|js|ts|go|rs)$", r"(^|/)settings\.py$", r"(^|/)urls\.py$",
             r"(^|/)views?\.py$", r"(^|/)models?\.py$", r"(^|/)(routes?|api|handlers?|controllers?)\.(py|js|ts)$",
             r"(^|/)(auth|security|middleware|permissions?)\w*\.(py|js|ts)$"]
_SIDE_DIRS = re.compile(r"(^|/)(examples?|samples?|docs?|tests?|__tests__|spec|scripts|benchmarks?|fixtures|\.devcontainer)/",
                        re.IGNORECASE)


def _github_code(base, repo, headers, path=""):
    """The repository's file list and its most telling files, or the one file or folder at `path`."""
    info = _get(base, headers)
    branch = info.get("default_branch") or "main"
    raw = {**_HEADERS, **headers, "Accept": "application/vnd.github.raw+json"}
    web = f"https://github.com/{repo}/blob/{branch}/"

    def read(file_path, limit):
        if info.get("private"):
            r = requests.get(f"{base}/contents/{quote(file_path)}", headers=raw, params={"ref": branch}, timeout=10)
        else:   # public files come from the raw server, which does not use up GitHub's hourly API limit
            r = requests.get(f"https://raw.githubusercontent.com/{repo}/{quote(branch)}/{quote(file_path)}",
                             headers=_HEADERS, timeout=10)
        if not r.ok:
            return None
        text = r.text
        return text if len(text) <= limit else text[:limit] + f"\n... ({len(text) - limit:,} more characters not shown)"

    if path:
        r = requests.get(f"{base}/contents/{quote(path)}", headers={**_HEADERS, **headers}, params={"ref": branch}, timeout=10)
        r.raise_for_status()
        found = r.json()
        if isinstance(found, list):         # a folder
            listing = "\n".join(f"{i['path']}{'/' if i['type'] == 'dir' else ''}" for i in found)
            return [(f"Folder {path}", f"https://github.com/{repo}/tree/{branch}/{path}", listing[:6000])]
        return [(path, web + path, read(path, _ONE_FILE_CHARS) or "This file could not be read.")]

    tree = _get(f"{base}/git/trees/{quote(branch)}", headers, _seconds=12, recursive="1")
    files = [t for t in tree.get("tree", []) if t.get("type") == "blob" and not _SKIP_DIRS.search(t["path"])
             and _CODE_FILE.search(t["path"]) and not _SKIP_FILE.search(t["path"])]
    code = [f for f in files if not f["path"].lower().endswith((".md", ".txt", ".json", ".yml", ".yaml"))]

    readable = [f for f in files if 0 < (f.get("size") or 0) <= 300_000]
    shallow = lambda pattern: sorted((f for f in readable if re.search(pattern, f["path"], re.IGNORECASE)),
                                     key=lambda f: f["path"].count("/"))[:1]
    main = [f for f in readable if f in code and not _SIDE_DIRS.search(f["path"])]
    picks = [(f, 1500) for f in shallow(_README) + shallow(_MANIFEST)]
    for pattern in _KEY_CODE:              # at most two files of each kind
        picks += [(f, _FILE_CHARS) for f in sorted((f for f in main if re.search(pattern, f["path"], re.IGNORECASE)),
                                                    key=lambda f: (f["path"].count("/"), -f["size"]))[:2]]
    picks += [(f, _FILE_CHARS) for f in sorted(main, key=lambda f: -f["size"])]   # then the biggest code files

    chosen, used, seen = [], 0, set()
    for f, limit in picks:
        if used >= _CODE_CHARS - 500 or len(chosen) >= 8:
            break
        if f["path"] in seen:
            continue
        seen.add(f["path"])
        body = read(f["path"], min(limit, _CODE_CHARS - used))
        if body:
            chosen.append((f["path"], web + f["path"], body))
            used += len(body)
    listing = "\n".join(f"{f['path']} ({f.get('size') or 0:,} bytes)" for f in code[:150])
    more = f"\n... and {len(code) - 150} more files" if len(code) > 150 else ""
    note = ("" if tree.get("truncated") is not True else "\nThe repository is very large, so this list is not complete.")
    summary = (f"{info.get('full_name', repo)}: {len(files)} source files on branch {branch}. Shown below: "
               f"{', '.join(c[0] for c in chosen) or 'none'}. To read any other file, look up '@github {repo} <path>'."
               f"{note}\nCode files:\n{listing}{more}")
    return [(f"Files of {repo}", f"https://github.com/{repo}", summary)] + chosen


def _github_others(api, name, headers, token):
    """The owner's repositories, closest name first, when `name` is not found."""
    owner, wanted = name.split("/", 1)
    try:
        found = _get(f"{api}/users/{owner}/repos", headers, per_page=100, sort="updated")
        if token:                           # private ones too, when they are the user's own
            found += [r for r in _get(f"{api}/user/repos", headers, per_page=100, sort="updated")
                      if r["owner"]["login"].lower() == owner.lower() and r["full_name"] not in {f["full_name"] for f in found}]
    except requests.RequestException:
        return []
    plain = lambda n: re.sub(r"[^a-z0-9]", "", n.lower())
    score = lambda r: difflib.SequenceMatcher(None, plain(wanted), plain(r["name"])).ratio()
    return sorted(found, key=score, reverse=True), score


def _github(text, token=None):
    api = "https://api.github.com"
    headers = {"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {token}"} if token else {})}
    wants_issues = re.search(r"\b(issues?|pulls?|pull requests?|prs?|bugs?)\b", text, re.IGNORECASE)

    def issues(items):
        return [(f"{i['title']} (#{i['number']})", i["html_url"],
                 f"{'Pull request' if 'pull_request' in i else 'Issue'}, {i['state']}, opened {i['created_at'][:10]} "
                 f"by {i['user']['login']}\n{_plain(i.get('body'), 400)}") for i in items]

    def repos(items):
        return [(r["full_name"], r["html_url"],
                 f"{r.get('description') or 'No description'}\n{r['stargazers_count']:,} stars | {r.get('language') or '?'} | "
                 f"{r['open_issues_count']} open issues | {'private' if r.get('private') else 'public'} | "
                 f"last push {(r.get('pushed_at') or '?')[:10]}") for r in items]

    if re.match(r"\s*my\b", text, re.IGNORECASE):
        if not token:
            raise NeedsToken()
        if wants_issues:
            return issues(_get(f"{api}/search/issues", headers, q="is:open involves:@me", sort="updated", per_page=10)["items"])
        return repos(_get(f"{api}/user/repos", headers, sort="updated", per_page=15))

    repo = re.search(r"(?<![\w./-])([\w-][\w.-]*/[\w-][\w.-]*)", re.sub(r"https?://(www\.)?github\.com/", "", text))
    if not repo:
        return repos(_get(f"{api}/search/repositories", headers, q=text, per_page=6)["items"])
    name = repo.group(1).removesuffix('.git')
    base = f"{api}/repos/{name}"
    # A path after the repository ("owner/repo backend/views.py") is one file or folder to read
    rest = text[repo.end():].strip()
    path = re.match(r"([\w.-]+/)*[\w.-]+\.[\w]+$|([\w.-]+/)+[\w.-]*$", rest)
    try:
        if path or re.search(_CODE_WORDS, text, re.IGNORECASE):
            return _github_code(base, name, headers, path.group(0).strip("/") if path else "")
        results = repos([_get(base, headers)])
    except requests.HTTPError as e:
        status = e.response.status_code if e.response is not None else None
        if status in (403, 429) and "rate limit" in (e.response.text or "").lower():
            raise NeedsToken("has reached GitHub's limit of 60 lookups an hour without a token. Tell the user to try "
                             "again later, or connect GitHub with a read-only token in Settings > Skills & Connectors "
                             "(5,000 lookups an hour)" if not token else
                             "has reached GitHub's hourly limit for the saved token. Tell the user to try again later") from e
        if status != 404:
            raise
        # A wrong name, or a private repository GitHub hides from anyone without a token
        others, score = _github_others(api, name, headers, token) or ([], None)
        if others and score(others[0]) >= 0.6 and others[0]["full_name"].lower() != name.lower():
            closest = others[0]["full_name"]
            results = _github(closest + text[repo.end():], token)
            note = (f"There is no repository called {name} that Heros can see, so this is {closest}, the closest name "
                    f"of {name.split('/')[0]}'s repositories. Tell the user which one you read.\n")
            return [(results[0][0], results[0][1], note + results[0][2])] + results[1:]
        if others:
            listing = "\n".join(f"{r['full_name']}: {r.get('description') or 'no description'}" for r in others[:20])
            return [(f"No repository called {name}", f"https://github.com/{name.split('/')[0]}",
                     f"Heros cannot see {name}. It may be private"
                     + (" or the saved token has no access to it" if token else
                        ": then the user must connect GitHub with a read-only token in Settings > Skills & Connectors")
                     + f". Tell the user. The repositories Heros can see are:\n{listing}")]
        if not token:
            raise NeedsToken(f"could not see {name}. If it is private, tell the user to connect GitHub with a "
                             f"read-only token in Settings > Skills & Connectors; otherwise check the name") from e
        raise
    results[0] = (results[0][0], results[0][1], results[0][2] + f"\nTo read its code, look up '@github {name} code'.")
    if wants_issues:
        return results + issues(_get(f"{base}/issues", headers, state="open", per_page=10))
    release = requests.get(f"{base}/releases/latest", headers={**_HEADERS, **headers}, timeout=8)
    if release.ok:
        r = release.json()
        results.append((f"Latest release: {r.get('name') or r['tag_name']}", r["html_url"],
                        f"Tag {r['tag_name']}, published {r['published_at'][:10]}\n{_plain(r.get('body'), 900)}"))
    raw = {**_HEADERS, **headers, "Accept": "application/vnd.github.raw+json"}
    readme = requests.get(f"{base}/readme", headers=raw, timeout=8)
    if readme.ok:
        results.append(("README", f"https://github.com/{repo.group(1)}#readme", _plain(readme.text, 2500)))
    return results


def _notion(text, token=None):
    if not token:
        raise NeedsToken()
    api = "https://api.notion.com/v1"
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28"}
    recent = re.fullmatch(r"\s*(latest|recent|all)?\s*", text, re.IGNORECASE)

    def find(query):
        r = requests.post(f"{api}/search", headers={**_HEADERS, **headers}, timeout=10, json={
            "query": query, "page_size": 6, "sort": {"direction": "descending", "timestamp": "last_edited_time"}})
        r.raise_for_status()
        return r.json().get("results", [])

    # Notion only compares titles, so "my to-do list" can miss a page called "Tasks": then show the latest pages
    found = ([] if recent else find(re.sub(r"^\s*my\s+", "", text, flags=re.IGNORECASE))) or find("")
    if not found:
        return [("No pages are shared with Heros", "https://www.notion.so",
                 "Notion is connected, but none of the user's pages are shared with the integration, so nothing can be read. "
                 "Tell the user: open the page in Notion, click ... at the top right, choose Connections, and add the "
                 "integration whose token was saved in Heros.")]

    def words(rich):
        return "".join(t.get("plain_text", "") for t in rich or [])

    results = []
    for i, page in enumerate(found):
        titles = [p["title"] for p in (page.get("properties") or {}).values()
                  if isinstance(p, dict) and p.get("type") == "title" and isinstance(p.get("title"), list)]
        title = words(titles[0] if titles else page.get("title")) or "Untitled"
        lines = [f"{page['object'].capitalize()}, last edited {page.get('last_edited_time', '')[:10]}"]
        if page["object"] == "page" and i < 3:
            for block in _get(f"{api}/blocks/{page['id']}/children", headers, page_size=60).get("results", []):
                body = block.get(block["type"])
                line = words(body.get("rich_text")) if isinstance(body, dict) else ""
                if line and block["type"] == "to_do":
                    line = ("[done] " if body.get("checked") else "[to do] ") + line
                if line:
                    lines.append(line)
        results.append((title, page.get("url", ""), "\n".join(lines)[:1800]))
    return results


# ── Registry ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Connector:
    id: str
    name: str
    icon: str                       # Font Awesome class
    description: str                # shown to the user
    usage: str                      # tells the AI what to write after @id
    lookup: Callable
    account: str = ""               # "" = no account needed, "optional" or "required"
    token_help: str = ""
    token_url: str = ""
    check_url: str = ""             # answers 200 when the token works
    private: str = ""               # pattern of inputs that may read the user's own data; "" means all, when connected
    max_chars: int = 8000           # of one lookup, for the AI

    def needs_token(self, text):
        return not self.private or bool(re.match(self.private, text, re.IGNORECASE))

    @property
    def key_name(self):
        """Name of the user's token in the Api table."""
        return f"connector:{self.id}"


CONNECTORS = {c.id: c for c in (
    # toolbox.py runs this one itself: what it gives is a picture, not text
    Connector("image", "Picture", "fa-solid fa-image", "Makes a picture, drawing, illustration or logo from a description",
              "a full description in English of a NEW picture to make: subject, setting, style, colours, light. The only way to "
              "make a picture, so use it whenever the user asks you to draw, paint, design or generate one, or to change one you "
              "made (then describe the whole changed picture). Not for charts, diagrams, code or finding existing photos", None),
    Connector("video", "Video", "fa-solid fa-film", "Makes a short video with your own WaveSpeed credit: 5 seconds without sound ($0.05), or up to 10 seconds with sound ($0.02 a second)",
              "a full description in English of a NEW video: subject, movement, setting, style, camera. When the user wants sound, music "
              "or speech, start with 'with sound:' and also describe what is heard, with spoken words in quotes. When they name a "
              "length, write it in, like '8 seconds' (10 at most). The only way to make a video. It costs the user money, so use it once, and only when they clearly ask for a video, clip or animation", None,
              account="required", check_url="https://api.wavespeed.ai/api/v3/balance", token_url="https://wavespeed.ai/accesskey",
              token_help="Create an access key at WaveSpeed. A video uses $0.05 of your own credit there, or $0.02 a second with sound."),
    Connector("voice", "Voice", "fa-solid fa-microphone-lines", "Turns a text into a voice-over you can play and download",
              "ONLY the exact words to speak, complete, on one line, without stage "
              "directions or quotes. When the user names a language ('in Tamil'), translate the words into it first and write them in its "
              "own script. The only way to make a sound file, so use it whenever the user asks for a voice, voice-over, "
              "narration, audio or mp3, or to say or read a text aloud. When they mean a text from earlier in the chat ('voice for this'), do "
              "NOT copy it: the whole input is then LAST_MESSAGE for their previous message, or LAST_REPLY for your previous reply. "
              "Never shorten or change their words. At most 1500 characters. There is one voice, a woman's; no music, singing or sound effects. When the "
              "user pastes a script without a request, do not use it yet but offer it", None),
    Connector("weather", "Weather", "fa-solid fa-cloud-sun", "Current weather and a 7-day forecast (places from OpenStreetMap)",
              "a place, as 'city, state, country' when you know them", _weather),
    Connector("currency", "Currency", "fa-solid fa-money-bill-transfer", "Exchange rates for 160 currencies",
              "'<amount> <FROM> to <TO>' with 3-letter codes, e.g. '100 USD to INR'", _currency),
    Connector("crypto", "Crypto prices", "fa-brands fa-bitcoin", "Live coin prices from CoinGecko",
              "up to 3 coin names separated by commas", _crypto),
    Connector("wikipedia", "Wikipedia", "fa-brands fa-wikipedia-w", "Facts about people, places and topics",
              "the topic", _wikipedia),
    Connector("dictionary", "Dictionary", "fa-solid fa-spell-check", "Meanings, pronunciation and synonyms",
              "one English word", _dictionary),
    Connector("papers", "Research papers", "fa-solid fa-graduation-cap", "Papers on physics, maths, computing and AI from arXiv (nothing on medicine)",
              "2 to 5 key words", _papers),
    Connector("health", "Medical studies", "fa-solid fa-heart-pulse", "Medical studies on health, sleep, food, illness and biology from Europe PMC and PubMed",
              "2 to 5 key words", _health),
    Connector("hackernews", "Hacker News", "fa-brands fa-hacker-news", "Tech and startup news",
              "key words, or 'top' for today's front page", _hackernews),
    Connector("stackoverflow", "Stack Overflow", "fa-brands fa-stack-overflow",
              "Answers to programming errors and questions",
              "the error or problem in a few key words", _stackoverflow),
    Connector("books", "Books", "fa-solid fa-book", "Books and authors from Open Library",
              "a title, author or subject", _books),
    Connector("packages", "Packages", "fa-solid fa-cube", "Latest versions on PyPI and npm",
              "'pypi <name>' or 'npm <name>'", _packages),
    Connector("mdn", "MDN Web Docs", "fa-brands fa-html5", "Reference for HTML, CSS and JavaScript",
              "the feature name", _mdn),
    Connector("tv", "TV shows", "fa-solid fa-tv", "Shows, channels and next episode dates",
              "the show's name", _tv),
    Connector("github", "GitHub", "fa-brands fa-github", "Code, issues and releases of repositories, and your own when connected",
              "'owner/repo', 'owner/repo issues', 'owner/repo code' (its files, to review or explain the code), "
              "'owner/repo path/to/file' (one file or folder), 'my repos', 'my issues', or key words to find repositories", _github,
              account="optional", check_url="https://api.github.com/user", private=r"\s*my\b|\S+/\S+",
              token_url="https://github.com/settings/personal-access-tokens",
              token_help="Create a fine-grained token with read-only access (Contents and Issues) to the repositories you want.",
              max_chars=24_000),
    Connector("notion", "Notion", "fa-solid fa-n", "Your own Notion pages and to-do lists",
              "key words to find in the user's own notes, or 'recent'", _notion,
              account="required", check_url="https://api.notion.com/v1/users/me",
              token_url="https://www.notion.so/my-integrations",
              token_help="Create an internal integration with read access, copy its secret, then share your pages with it."),
)}


def token_works(connector, token) -> bool:
    return requests.get(connector.check_url, timeout=10, headers={
        **_HEADERS, "Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28"}).ok
