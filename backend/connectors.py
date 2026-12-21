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

from backend.elevenlabs import KINDS as ELEVENLABS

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


def _recipes(text, token=None):
    api, ingredient, more = "https://www.themealdb.com/api/json/v1/1", re.match(r"\s*with\s+(.+)", text, re.IGNORECASE), []
    if ingredient:
        found = _get(f"{api}/filter.php", i=ingredient[1].strip().replace(" ", "_")).get("meals")
        found = found if isinstance(found, list) else []
        meals, more = [(_get(f"{api}/lookup.php", i=m["idMeal"]).get("meals") or [None])[0] for m in found[:3]], found[3:15]
    else:
        meals = (_get(f"{api}/search.php", s=text.strip()).get("meals") or [])[:3]
    results = []
    for m in filter(None, meals):
        parts = [f"{(m.get(f'strMeasure{i}') or '').strip()} {m[f'strIngredient{i}'].strip()}".strip()
                 for i in range(1, 21) if (m.get(f"strIngredient{i}") or "").strip()]
        video = f"\nVideo: {m['strYoutube']}" if m.get("strYoutube") else ""
        results.append((m["strMeal"], f"https://www.themealdb.com/meal/{m['idMeal']}",
                        f"From: {m.get('strArea') or '?'} | Kind: {m.get('strCategory') or '?'}\nIngredients: {'; '.join(parts)}\n"
                        f"Steps: {_plain(m.get('strInstructions'), 2200)}{video}"))
    if more:
        results.append(("More dishes with it", "https://www.themealdb.com", ", ".join(m["strMeal"] for m in more)))
    return results


_FOOD_FACTS = (("energy", "energy-kcal", "kcal"), ("fat", "fat", "g"), ("saturated fat", "saturated-fat", "g"), ("carbohydrates", "carbohydrates", "g"),
               ("sugar", "sugars", "g"), ("fibre", "fiber", "g"), ("protein", "proteins", "g"), ("salt", "salt", "g"))


def _food(text, token=None):
    fields = "code,product_name,brands,quantity,nutriments,nutriscore_grade,ingredients_text"

    def brands(p):
        said = p.get("brands") or []
        return said if isinstance(said, str) else ", ".join(b.split(":")[-1] for b in said)
    code = re.fullmatch(r"\s*(\d{8,14})\s*", text)
    if code:
        product = _get(f"https://world.openfoodfacts.org/api/v2/product/{code[1]}.json", fields=fields).get("product")
        found = [product] if product else []
    else:
        words = set(re.findall(r"\w{3,}", text.lower()))
        ask = dict(q=" ".join(re.findall(r"\w+", text)), page_size=30, fields=fields)
        try:
            found = _get("https://search.openfoodfacts.org/search", _seconds=(3, 14), **ask)["hits"]
        except requests.ConnectTimeout:             # one of its servers often does not answer, the next one does
            found = _get("https://search.openfoodfacts.org/search", _seconds=(4, 12), **ask)["hits"]

        def fits(p):                # it also finds what only has one of the words in its ingredients
            return len(words & set(re.findall(r"\w+", f"{p.get('product_name')} {brands(p)}".lower())))
        found = sorted((p for p in found if p.get("product_name") and fits(p)), key=lambda p: (-fits(p), not p.get("nutriments")))[:3]
    results = []
    for p in found:
        n = p.get("nutriments") or {}
        facts = [f"{label} {n[f'{key}_100g']:.4g} {unit}" for label, key, unit in _FOOD_FACTS if isinstance(n.get(f"{key}_100g"), (int, float))]
        grade = str(p.get("nutriscore_grade") or "").upper()
        results.append((p.get("product_name") or code[1], f"https://world.openfoodfacts.org/product/{p.get('code') or code[1]}",
                        f"Brand: {brands(p) or '?'} | Size: {p.get('quantity') or '?'} | Nutri-Score: {grade if len(grade) == 1 else 'none'}\n"
                        f"In 100 g or 100 ml: {', '.join(facts) or 'not known'}\nIngredients: {_plain(p.get('ingredients_text'), 500) or 'not known'}\n"
                        "Written by volunteers. What the pack says counts"))
    return results


def _route(text, token=None):
    names = re.split(r"\s+to\s+|\s*(?:->|→)\s*", re.sub(r"^\s*from\s+", "", text, flags=re.IGNORECASE), flags=re.IGNORECASE)
    names = [n for n in (n.strip(" .?") for n in names) if n][:6]
    places = [_find_place(n) for n in names]
    if len(places) < 2 or not all(places):
        return []
    data = _get("https://router.project-osrm.org/route/v1/driving/" + ";".join(f"{p['longitude']},{p['latitude']}" for p in places),
                _seconds=12, overview="false")

    def told(part):
        km, minutes = part["distance"] / 1000, round(part["duration"] / 60)
        return f"{km:,.{0 if km >= 10 else 1}f} km, about {f'{minutes // 60} h {minutes % 60} min' if minutes >= 60 else f'{minutes} min'} by car"
    full = [", ".join(dict.fromkeys(filter(None, (p["name"], p.get("admin1"), p.get("country"))))) for p in places]
    way = data["routes"][0]
    lines = [f"{a} to {b}: {told(leg)}" for a, b, leg in zip(full, full[1:], way["legs"])]
    if len(lines) > 1:
        lines.append(f"Together: {told(way)}")
    return [(f"By road from {full[0]} to {full[-1]}", "https://www.openstreetmap.org/directions",
             "\n".join(lines) + "\nWithout traffic and breaks. For trains and flights the distance is another one")]


def _jobs(text, token=None):
    said = re.match(r"(.*?)\s+in\s+([A-Za-z .]+)$", text.strip())
    words, country = (said[1], said[2].strip()) if said else (text.strip(), "")
    found = _get("https://himalayas.app/jobs/api/search", _seconds=12, q=words, **({"country": country} if country else {})).get("jobs") or []
    if country:                     # without a list of countries, a job is open to everybody
        found = [j for j in found if not j.get("locationRestrictions") or country.lower() in " ".join(j["locationRestrictions"]).lower()]
    results = []
    for j in found[:8]:
        least, most = j.get("minSalary"), j.get("maxSalary")
        pay = f"{j.get('currency') or ''} {least:,} to {most or least:,} ({j.get('salaryPeriod') or 'annual'})" if least else "not said"
        results.append((f"{j['title']} at {j['companyName']}", j.get("guid") or j["applicationLink"],
                        f"{j.get('employmentType') or '?'} | {', '.join(j.get('seniority') or []) or 'any level'} | Pay: {pay}\n"
                        f"Open to: {', '.join((j.get('locationRestrictions') or [])[:12]) or 'everywhere'} | "
                        f"Posted: {date.fromtimestamp(int(j['pubDate'])) if j.get('pubDate') else '?'}\n{_plain(j.get('excerpt'), 300)}"))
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
    check: Callable | None = None   # instead of check_url, when one address cannot tell
    makes: tuple = ()               # what it can make (media_router.KINDS). toolbox.py runs these, there is no lookup

    def needs_token(self, text):
        return not self.private or bool(re.match(self.private, text, re.IGNORECASE))

    @property
    def key_name(self):
        """Name of the user's token in the Api table."""
        return f"connector:{self.id}"


def _todoist(text, token=None):
    if not token:
        raise NeedsToken()
    api, headers, text = "https://api.todoist.com/api/v1", {"Authorization": f"Bearer {token}"}, text.strip()
    query = {"today": "today | overdue", "overdue": "overdue", "week": "7 days | overdue", "all": "", "": ""}.get(text.lower().removesuffix(" tasks"))
    if query is None:                       # these signs mean something in its search
        query = "search: " + " ".join(re.sub(r"[&|!()\\,*]", " ", text).split())
    found = _get(f"{api}/tasks/filter", headers, query=query, limit=50) if query else _get(f"{api}/tasks", headers, limit=50)
    projects = {p["id"]: p["name"] for p in _get(f"{api}/projects", headers, limit=100).get("results", [])}
    lines = []
    for t in found.get("results", []):
        due = t.get("due") or {}
        lines.append(" | ".join(filter(None, (
            f"- {t['content']}", due and f"due {due.get('date')} ({due.get('string') or 'once'})", projects.get(t.get("project_id")),
            t.get("priority", 1) > 1 and f"priority {5 - t['priority']} of 4", _plain(t.get("description"), 200)))))
    return [("Your Todoist tasks", "https://app.todoist.com/app/today",
             f"Today is {date.today()}. " + ("Open tasks:\n" + "\n".join(lines) if lines else "There are no open tasks for this."))]


def _pexels_works(token) -> bool:
    return requests.get("https://api.pexels.com/v1/curated", params={"per_page": 1}, headers={**_HEADERS, "Authorization": token}, timeout=10).ok


def _cloudflare_works(token) -> bool:
    """A token can be right and still not be allowed to use Workers AI."""
    def ask(path):
        return requests.get(f"https://api.cloudflare.com/client/v4/accounts{path}", timeout=10,
                            headers={**_HEADERS, "Authorization": f"Bearer {token}"})
    accounts = ask("")
    found = accounts.json().get("result") if accounts.ok else None
    return bool(found) and ask(f"/{found[0]['id']}/ai/models/search?per_page=1").ok


def _elevenlabs_works(token) -> bool:
    r = requests.get("https://api.elevenlabs.io/v1/user/subscription", headers={**_HEADERS, "xi-api-key": token}, timeout=10)
    return r.ok or "permission" in r.text       # a key that may only speak is good enough


CONNECTORS = {c.id: c for c in (
    Connector("image", "Picture", "fa-solid fa-image", "Makes a picture, drawing, illustration or logo from a description",
              "a full description in English of a NEW picture to make: subject, setting, style, colours, light. The only way to "
              "make a picture, so use it whenever the user asks you to draw, paint, design or generate one, or to change one you "
              "made (then describe the whole changed picture). Not for charts, diagrams or code, and not for a real photo of something that exists (that is @photo)", None,
              makes=("image",)),
    Connector("video", "Video", "fa-solid fa-film", "Makes a short video with your own WaveSpeed credit: 5 seconds without sound ($0.05), or up to 10 seconds with sound ($0.02 a second)",
              "a full description in English of a NEW video: subject, movement, setting, style, camera. When the user wants sound, music "
              "or speech, start with 'with sound:' and also describe what is heard, with spoken words in quotes. When they name a "
              "length, write it in, like '8 seconds' (10 at most). The only way to make a video. It costs the user money, so use it once, and only when they clearly ask for a video, clip or animation", None,
              makes=("video",)),
    Connector("voice", "Voice", "fa-solid fa-microphone-lines", "Turns a text into a voice-over you can play and download",
              "ONLY the exact words to speak, complete, on one line, without stage "
              "directions or quotes. When the user names a language ('in Tamil'), translate the words into it first and write them in its "
              "own script. The only way to make a sound file, so use it whenever the user asks for a voice, voice-over, "
              "narration, audio or mp3, or to say or read a text aloud. When they mean a text from earlier in the chat ('voice for this'), do "
              "NOT copy it: the whole input is then LAST_MESSAGE for their previous message, or LAST_REPLY for your previous reply. "
              "Never shorten or change their words. At most 1500 characters. There is one voice, a woman's; no music or singing. When the "
              "user pastes a script without a request, do not use it yet but offer it", None, makes=("voice",)),
    Connector("sound", "Sound effect", "fa-solid fa-volume-high", "Makes a short sound effect, such as rain, a door or an engine, with your ElevenLabs credits",
              "a short description in English of the sound to make. The only way to make a sound effect or noise; not for speech, songs or music", None,
              makes=("sound",)),
    Connector("music", "Music", "fa-solid fa-music", "Makes a song or background music from a description, up to 3 minutes. Needs a paid ElevenLabs plan",
              "a description in English of the music to make: style, mood, instruments, speed, singer or 'instrumental', and the length when the user "
              "names one. For a song with singing, write the real lyrics yourself (or take theirs), in the language they want, after 'Lyrics:'. The only way to make a song or music; never "
              "name a real artist. It costs the user money, so use it once, and only when they ask for music to be made, not to play or find a song", None,
              makes=("music",)),
    Connector("photo", "Photo", "fa-solid fa-camera", "Finds a real photo that is free to use, from Openverse or your Pexels account",
              "1 to 5 key words in English. For a real photo of a place, animal, thing or scene that exists, when the user wants to see one or needs one", None,
              makes=("photo",)),
    Connector("footage", "Stock video", "fa-solid fa-clapperboard", "Finds a real video that is free to use, with your free Pexels account",
              "1 to 4 key words in English. For a real, free video of nature, cities, people at work and so on, when the user wants a stock or real "
              "video. @video invents a new one and costs money", None, makes=("footage",)),
    # The accounts that make them. "@image" uses the first one that is connected, "@cloudflare" always this one
    Connector("cloudflare", "Cloudflare", "fa-brands fa-cloudflare", "Pictures, English voice-overs and a second pair of eyes for your photos. Free: about 170 pictures a day",
              "'image: ' and a full description in English of the picture, or 'voice: ' and the exact words to speak, complete", None,
              account="required", check=_cloudflare_works, token_url="https://dash.cloudflare.com/profile/api-tokens", makes=("image", "voice"),
              token_help="Choose Create Token, then the template Workers AI, then Continue and Create. Copy the token. It is free, without a card."),
    Connector("pollinations", "Pollinations", "fa-solid fa-seedling", "Pictures and voice-overs in many languages, with your own balance there",
              "'image: ' and a full description in English of the picture, or 'voice: ' and the exact words to speak, complete", None,
              account="required", check_url="https://gen.pollinations.ai/account/key", token_url="https://enter.pollinations.ai", makes=("image", "voice"),
              token_help="Sign in, create a secret key (it starts with sk_) and copy it."),
    Connector("wavespeed", "WaveSpeed", "fa-solid fa-water", "Videos ($0.05, or $0.02 a second with sound) and pictures, with your own credit there",
              "'video: ' and a full description in English of the video (put 'with sound' and the length in when the user names them), "
              "or 'image: ' and a full description of the picture", None,
              account="required", check_url="https://api.wavespeed.ai/api/v3/balance", token_url="https://wavespeed.ai/accesskey", makes=("video", "image"),
              token_help="Create an access key at WaveSpeed. It uses your own credit there."),
    Connector("pexels", "Pexels", "fa-solid fa-photo-film", "Real photos and videos of every kind, free to use. Free: 200 searches an hour",
              "'photo: ' or 'footage: ' and 1 to 5 key words in English", None,
              account="required", check=_pexels_works, token_url="https://www.pexels.com/api/", makes=("photo", "footage"),
              token_help="Sign in at Pexels, ask for an API key and copy it. It is free, without a card."),
    Connector("elevenlabs", "ElevenLabs", "fa-solid fa-wave-square", "Voices, dialogues, music, sound effects, dubbing, lip-sync, transcripts, subtitles, noise removal and more. "
              "Free: 10,000 credits a month. Music needs a paid plan, its pictures and videos a Pro plan",
              "one word from this list, a colon, and its input. "
              "FROM TEXT: 'voice: ' the exact words to speak, complete ('voice by Sarah: ' for a certain voice); 'dialogue: ' several speakers, all in one "
              "line, like 'Anna (female): Hi! | Ben (male): Hello.'; 'sound: ' a sound effect in English; 'music: ' style, mood, instruments, length and "
              "any lyrics; 'design: ' a new voice that does not exist yet: age, accent, tone ('design from Sarah: ' to change a voice); 'keep as Name:' saves the "
              "voice designed last; 'voices:' lists the user's voices; 'image: ' or 'video: ' a full description in English. "
              "FROM THE SOUND OR VIDEO the user attached or that was made last in this chat: 'transcript:' speech to text; 'subtitles:' an SRT file; 'dub: ' the "
              "code of the new language, like 'ta' or 'hi'; 'change: ' the voice it should have, by name or like 'deep male'; 'clean:' removes noise; "
              "'split:' vocals and instruments apart; 'lipsync:' fits the lips in a video to a sound; 'score: ' music that fits a video, with its style; "
              "'clone as Name:' copies a voice. It uses the user's credits, so do only what they asked for", None,
              account="required", check=_elevenlabs_works, token_url="https://elevenlabs.io/app/settings/api-keys", makes=("voice", "sound", "image", "video", *ELEVENLABS),
              token_help="Sign in, open API Keys, create a key and copy it. Give it access to everything, or only to what you want to use. The free plan works."),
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
    Connector("recipes", "Recipes", "fa-solid fa-utensils", "Recipes with amounts and steps from TheMealDB",
              "the name of one dish, or 'with <one ingredient>'", _recipes),
    Connector("food", "Food facts", "fa-solid fa-apple-whole", "Calories, sugar and ingredients of packaged food, from Open Food Facts",
              "a brand and product, or the number below its barcode", _food),
    Connector("route", "Distance", "fa-solid fa-route", "Distance and driving time between places, from OpenStreetMap",
              "'<place> to <place>', each with its city or state; more places with another 'to'", _route),
    Connector("jobs", "Remote jobs", "fa-solid fa-briefcase", "Open remote jobs from Himalayas",
              "the job or skill in 1 to 3 words, and 'in <country>' when the user names one", _jobs),
    Connector("todoist", "Todoist", "fa-solid fa-list-check", "Your own Todoist tasks",
              "'today', 'overdue', 'week', 'all', or key words of a task", _todoist,
              account="required", check_url="https://api.todoist.com/api/v1/projects",
              token_url="https://app.todoist.com/app/settings/integrations/developer",
              token_help="Open Settings, Integrations, Developer, and copy the API token. Heros only reads your tasks."),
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
    if connector.check:
        return connector.check(token)
    return requests.get(connector.check_url, timeout=10, headers={
        **_HEADERS, "Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28"}).ok
