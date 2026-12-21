"""
backend/company.py
------------------
What Heros knows about HaggLab, the company behind it (RAG over one file).

The file is uploaded at Admin > Company knowledge. A new upload replaces the old text and its index. Until there is
one, the file that comes with Heros is used (knowledge/hagglab.md). It is cut into parts at its headings, and a
question about Heros or HaggLab gets the parts that fit it best. The HaggLab page is made from the same file.
"""

import base64
import logging
import os
import re
from pathlib import Path

import numpy as np
from django.core.cache import cache

from backend import llm_registry
from backend.memory import _embed, _words, heros_name

logger = logging.getLogger(__name__)

SHIPPED = Path(__file__).parent / "knowledge" / "hagglab.md"
MAX_BYTES = 200_000
_PART_CHARS = 900
_PROMPT_CHARS = 2600            # of facts with one question, next to the rules
_CACHE = "company_knowledge_v1"
_CACHE_SECONDS = 60             # other server processes see a new upload after this

_NAMES = r"heros|hero['’]?s?[ -]?ai|hagg?\s?lab\w*|haggi|hudson|mathew|baymax|infinsight|zeno|zuno|halo"
_ABOUT_US = re.compile(
    rf"\b(?:{_NAMES})\b"
    r"|\bwho(?:\s+(?:is|are|r)|['’]s)?\s+(?:(?:made|built|created|developed|designed|trained|founded|owns?|runs?|behind)\s+)?"
    r"(?:you|u|this\s+(?:ai|app|website|site|assistant|chatbot))\b"
    r"|\bwhat\s+(?:are|r)\s+(?:you|u)\s*(?:$|[?.!,]|called|made|built|based|exactly)|\bwhat\s+(?:can|do)\s+(?:you|u)\s+do\b"
    r"|\b(?:are|r)\s+(?:you|u)\s+(?:an?\s+|the\s+|really\s+|just\s+|using\s+|based\s+on\s+)*(?:chat\s?gpt|gpt|claude|gemini|llama|open\s?ai|google|anthropic|bot|ai|human|real)\b"
    r"|\b(?:your|ur)\s+(?:own\s+)?(?:name|company|developers?|creators?|makers?|founders?|owners?|team|boss|studio|products?|website|services?|email|contact|parent)\b",
    re.IGNORECASE)
_POINTS_BACK = re.compile(r"\b(?:it|its|they|them|their|he|she|him|his|her|that|this|there|company|founder|owner|team|more|else|also|email|link|price|cost|hire|contact)\b",
                          re.IGNORECASE)


# ── The file ─────────────────────────────────────────────────────────────────

def split(text) -> list[dict]:
    """[{"title", "text"}]: one part for every heading, long ones in pieces. What stands before the first ## is a note to us."""
    parts, section, title, lines = [], "", "", []

    def close():
        piece = ""
        for line in lines + [None]:
            if piece and (line is None or len(piece) + len(line) > _PART_CHARS):
                parts.append({"title": title, "text": piece.strip("\n")})
                piece = ""
            piece += f"{line}\n" if line is not None else ""

    skip = False
    for line in text.replace("\r\n", "\n").split("\n"):
        heading = re.match(r"(#{1,4})\s+(.+?)\s*#*$", line)
        if heading:
            if title and not skip:
                close()
            lines = []
            name = re.sub(r"^\d+[.)]\s*", "", heading.group(2)).replace("*", "")
            if len(heading.group(1)) <= 2:
                section, title = name, name if len(heading.group(1)) == 2 else ""
            else:
                title = f"{section}: {name}" if section else name
            skip = bool(re.search(r"build instructions", title, re.IGNORECASE))      # for whoever builds Heros
        elif line.strip() and line.strip() != "---":
            lines.append(line.rstrip()[:_PART_CHARS])
    if title and not skip:
        close()
    return parts


def read(data: bytes) -> str:
    """The text of an uploaded file. ValueError says why it cannot be used."""
    if len(data) > MAX_BYTES:
        raise ValueError(f"The file is too big ({MAX_BYTES // 1000} KB at most).")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("This is not a text file. Save it as .md or .txt (UTF-8).") from None
    if "\0" in text or not split(text):
        raise ValueError('The file needs headings, such as "## About the Company", with text below them.')
    return text


def index(text) -> dict:
    """The fields of CompanyKnowledge that are made from the text. Without vectors, the search goes by words."""
    parts, model, vectors = split(text), llm_registry.embedding_model(), []
    key = _server_key()
    try:
        if not key:
            raise ValueError("no Gemini key")
        for i in range(0, len(parts), 50):
            _, *new = _embed(key, model, "HaggLab", [f"{p['title']}\n{p['text']}" for p in parts[i:i + 50]], about="HaggLab and Heros")
            vectors += [base64.b64encode(v).decode() for v in new]
    except Exception as e:
        logger.warning("Company knowledge was saved without vectors: %s", type(e).__name__)
        vectors = []
    return {"parts": parts, "vectors": vectors, "embedded_with": model if vectors else ""}


def _server_key():
    return next((os.getenv(n, "").strip("'\" ") for n in ("Gemini_K1", "Gemini_K2") if os.getenv(n)), None)


def load() -> dict:
    """{"text", "parts", "vectors", "embedded_with"} of the newest upload, or of the file that comes with Heros."""
    found = cache.get(_CACHE)
    if found is None:
        from backend.models import CompanyKnowledge
        try:
            found = CompanyKnowledge.objects.order_by("-updated_at").values("text", "parts", "vectors", "embedded_with").first()
        except Exception as e:                  # e.g. before the migration
            logger.warning("Company knowledge could not be read: %s", type(e).__name__)
        if not found or not found["parts"]:
            text = SHIPPED.read_text(encoding="utf-8")
            found = {"text": text, "parts": split(text), "vectors": [], "embedded_with": ""}
        cache.set(_CACHE, found, _CACHE_SECONDS)
    return found


def forget_cache():
    cache.delete(_CACHE)


# ── For a question ───────────────────────────────────────────────────────────

def is_about_us(question, history=()) -> bool:
    """A question about Heros or HaggLab, or a short one that goes on about it ("who founded it?")."""
    question = (question or "")[:3000]
    if _ABOUT_US.search(question):
        return True
    before = " ".join(str(m.get("content") or "")[:400] for m in list(history)[-2:])
    return len(question.split()) <= 12 and bool(_POINTS_BACK.search(question)) and bool(
        re.search(r"\bhagg?lab|\bhudson mathew|\bheros\b", before, re.IGNORECASE))


def prompt(question, history=(), gemini_key=None) -> str:
    """The facts for this question, for the system prompt. Empty when it is about something else."""
    if not is_about_us(question, history):
        return ""
    known = load()
    if not _ABOUT_US.search(question[:3000]):
        question = " ".join([str(m.get("content") or "")[:300] for m in list(history)[-2:]] + [question])
    rules = [p for p in known["parts"] if re.search(r"\brules\b", p["title"], re.IGNORECASE)][:2]
    parts = _best(known, question[:2000], gemini_key, skip=rules)
    return heros_name(
        "COMPANY FACTS, from the official HaggLab Tech file. HaggLab Tech (or HaggLab) is the company that makes Heros. If the message is about Heros, HaggLab, "
        "its people or its products, answer from these facts and from what these instructions say about Heros. Do NOT search the web "
        "or use a connector for it. What is written in neither place you do not know: say so, and never guess people, clients, "
        "history or prices. If the message is about something else that has the same name (a film, a game, a philosopher), ignore "
        "the facts. Do not mention this file.\n\n"
        + "\n\n".join(f"[{p['title']}]\n{p['text']}" for p in parts + rules))


def _best(known, question, gemini_key, skip) -> list:
    parts = [p for p in known["parts"] if p not in skip]
    words = _words(question)
    scores = {i: len(words & _words(f"{p['title']} {p['text']}")) / (len(words) or 1) for i, p in enumerate(known["parts"])}
    key = gemini_key or _server_key()
    if key and known["vectors"] and len(known["vectors"]) == len(known["parts"]) and not cache.get("company_embed_pause"):
        try:
            asked = np.frombuffer(_embed(key, known["embedded_with"], question, [])[0], np.int8).astype(np.float32)
            rows = np.stack([np.frombuffer(base64.b64decode(v), np.int8) for v in known["vectors"]]).astype(np.float32)
            close = rows @ asked / np.maximum(np.linalg.norm(rows, axis=1) * np.linalg.norm(asked), 1e-9)
            # Texts about one company are all close to each other, so only the difference between them counts
            close = (close - close.min()) / max(float(close.max() - close.min()), 1e-9)
            scores = {i: s * 0.5 + float(close[i]) for i, s in scores.items()}
        except Exception as e:
            logger.warning("Company question goes by words: %s", type(e).__name__)
            cache.set("company_embed_pause", True, 60)
    picked, room = [], _PROMPT_CHARS
    for i in sorted(scores, key=lambda i: -scores[i]):
        part = known["parts"][i]
        if part in parts and len(part["text"]) <= room:
            picked.append((i, part))
            room -= len(part["text"])
    return [part for _, part in sorted(picked, key=lambda x: x[0])]


# ── The HaggLab page ─────────────────────────────────────────────────────────

def _fields(text) -> list[tuple]:
    """[(name, value)] of the lines "- **Name:** value"."""
    return [(name.strip().rstrip(":").strip(), value.strip()) for name, value in
            re.findall(r"^\s*- \*\*(.+?)\*\*[ :—–-]*(\S.*)$", text, re.MULTILINE)]


# The drawing next to a type of work (partials/hagglab_art.html): the first match counts
_ART = (("care", r"maintenance|support"), ("api", r"\bapi|backend"), ("auto", r"automation"), ("data", r"data|machine learning"),
        ("app", r"\bapp"), ("site", r"web"), ("ai", r"\bai\b|chatbot"))


def page() -> dict:
    """What the HaggLab page shows. A part that the file does not have is left out of the page."""
    sections = {}
    for part in load()["parts"]:
        sections[part["title"]] = sections.get(part["title"], "") + part["text"] + "\n"

    def section(words):
        return next((text for title, text in sections.items() if re.search(words, title, re.IGNORECASE)), "")

    about = {name.lower(): value for name, value in _fields(section(r"about the company"))}

    def fact(words):
        return next((value for name, value in about.items() if re.search(words, name)), "")

    products = []
    for title, text in sections.items():
        name = re.match(r"products[^:]*:\s*([^(:—]+)", title, re.IGNORECASE)
        fields = _fields(text)
        what = next((v for n, v in fields if n.lower() == "what it is"), "")
        if name and what:
            parts = [(n, v) for n, v in fields if n in ("Baymax", "Infinsight", "Zeno", "Zuno", "Halo")]
            products.append({"name": heros_name(name.group(1).strip()), "what": what, "parts": parts})
    answers = _fields(section(r"^answers"))
    chat = [(asks[0], says) for asks, says in ((re.findall(r"[^?]+\?", q), a) for q, a in answers)
            if asks and re.search(r"who built you|what can heros do", asks[0], re.IGNORECASE)][:2]
    tools = [t.strip() for _, text in _fields(section(r"tech stack")) for t in re.split(r",\s*|\s+and\s+", text.rstrip(". ")) if t.strip()]
    half = (len(tools) + 1) // 2
    links = []
    for name, value in _fields(section(r"^links")):
        if re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", value):
            links.append({"name": name, "show": value, "url": f"mailto:{value}", "kind": "email"})
        elif re.fullmatch(r"https://\S+", value):
            links.append({"name": name, "show": re.sub(r"^https://(www\.)?|/$", "", value), "url": value,
                          "kind": "instagram" if "instagram.com" in value else "website"})
    return {
        "type": fact("^type"), "founder": fact("founder"), "does": fact("does"), "headline": [s for s in re.split(r"(?<=[.!?])\s+", fact("idea"), maxsplit=1) if s], "chat": chat,
        "steps": [s.strip().rstrip(".").capitalize() for s in re.split(r",\s*", fact("works")) if s.strip()],
        "services": [{"name": n, "text": t, "kind": next((k for k, words in _ART if re.search(words, n, re.IGNORECASE)), "")} for n, t in re.findall(
            r"^\d+\.\s+\*\*(.+?)\*\*\s*[—–:-]+\s*(.+)$", section(r"builds|types of work|services"), re.MULTILINE)],
        "products": products, "tools": tools, "tool_rows": [row for row in (tools[:half], tools[half:]) if row], "links": links,
        "website": next((link["url"] for link in links if link["kind"] == "website" and "hagglab" in link["name"].lower()), ""),
    }
