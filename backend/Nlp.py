from __future__ import annotations

import re
import unicodedata
from typing import TypedDict


# ══════════════════════════════════════════════════════════════════════════════
# OUTPUT SCHEMA
# ══════════════════════════════════════════════════════════════════════════════

class PreprocessedInput(TypedDict):
    """Structured output produced by the NLP pipeline."""
    clean_text : str          # Cleaned, ready-to-send text
    intent     : str          # Detected intent label
    source     : str          # Original source/mode string
    metadata   : dict         # Token count, flags, language hints, etc.


# ══════════════════════════════════════════════════════════════════════════════
# CONSTANTS — INTENT SIGNALS
# ══════════════════════════════════════════════════════════════════════════════

# Each intent maps to a set of trigger keywords / regex patterns.
# Order matters: more specific intents are checked first.
_INTENT_RULES: list[tuple[str, list[str]]] = [
    # ── Code / programming ────────────────────────────────────────────────
    ("coding", [
        r"\bcode\b", r"\bprogram\b", r"\bscript\b", r"\bfunction\b",
        r"\bclass\b", r"\bdebugg?\b", r"\bfix\s+(?:the\s+)?(?:bug|error|issue)\b",
        r"\bwrite\s+(?:a\s+)?(?:python|js|java|c\+\+|typescript|sql|bash|html|css)\b",
        r"\bimplement\b", r"\brefactor\b", r"\boptimize\s+(?:the\s+)?code\b",
        r"\bapi\b", r"\bsyntax\b", r"\balgorithm\b", r"\bdata\s+structure\b",
        r"\bloop\b", r"\brecursion\b", r"\blambda\b", r"\bregex\b",
        r"\bgit\b", r"\bdocker\b", r"\bdjango\b", r"\bflask\b", r"\breact\b",
    ]),

    # ── Web search / research (Legacy / Explicit overrides) ───────────────
    # The new Agentic Orchestrator in handle_text will handle most implied searches.
    # We only trigger forced web_search here if the user is extremely explicit.
    ("web_search", [
        r"\bsearch\s+(?:for|google|web)\b",
        r"\blook\s+up\s+on\s+(?:the\s+)?(?:web|google|internet)\b",
    ]),

    # ── Music / Zuno ──────────────────────────────────────────────────────
    ("play_song", [
        r"^(?:hey\s+zuno\s+|zuno\s+)?(?:play|search\s+artist)\b",
        r"\b(?:play|listen\s+to)\s+(?:song|music|track|album|artist)\b",
        r"\b(?:put\s+on|queue)\s+(?:some|a)?\s*(?:music|song)\b"
    ]),

    # ── Task automation / actions ─────────────────────────────────────────
    ("task", [
        r"\bremind\b", r"\bschedule\b", r"\bset\s+(?:a\s+)?(?:timer|alarm|reminder)\b",
        r"\bcreate\s+(?:a\s+)?(?:file|folder|document|list|task)\b",
        r"\bsend\s+(?:an?\s+)?(?:email|message|notification)\b",
        r"\bautomate\b", r"\brun\s+(?:a\s+)?(?:script|command|task)\b",
        r"\bdownload\b", r"\bupload\b", r"\bbackup\b",
        r"\borganize\b", r"\bmanage\b",
    ]),

    # ── File / document analysis ──────────────────────────────────────────
    ("file_analysis", [
        r"\banalyze\s+(?:this\s+)?(?:file|document|pdf|image|csv|spreadsheet)\b",
        r"\bread\s+(?:this\s+)?(?:file|document)\b",
        r"\bsummarize\s+(?:this\s+)?(?:file|document|pdf|text)\b",
        r"\bextract\s+(?:data|text|info)\s+from\b",
        r"\bwhat\s+(?:does\s+)?(?:this\s+)?file\s+(?:say|contain|show)\b",
    ]),

    # ── Creative writing ──────────────────────────────────────────────────
    ("creative", [
        r"\bwrite\s+(?:a\s+)?(?:story|poem|essay|blog\s+post|song|lyrics?|script)\b",
        r"\bcompose\b", r"\bcreate\s+(?:a\s+)?(?:story|poem|essay)\b",
        r"\bimagine\b", r"\bbrainstorm\b", r"\bgive\s+me\s+(?:ideas?|suggestions?)\b",
        r"\bhelp\s+me\s+write\b",
    ]),

    # ── Math / calculations ───────────────────────────────────────────────
    ("math", [
        r"\bcalculate\b", r"\bcompute\b", r"\bsolve\b",
        r"\bwhat\s+is\s+\d+", r"\bequation\b", r"\bformula\b",
        r"\bintegral\b", r"\bderivative\b", r"\bstatistics?\b",
        r"\bprobability\b", r"\bmatrix\b",
    ]),

    # ── Voice / conversational ────────────────────────────────────────────
    ("voice_chat", [
        r"\bhey\s+(?:baymax|hero|ai)\b", r"\bhello\b", r"\bhi\b",
        r"\bwhat\'?s\s+up\b", r"\bhow\s+are\s+you\b",
        r"\btalk\s+to\s+me\b", r"\bchat\s+(?:with\s+me)?\b",
        r"\bwho\s+are\s+you\b", r"\bwhat\s+are\s+you\b",
        r"\bwhich\s+model\b", r"\bare\s+you\b",
    ]),

    # ── Explanation / learning ────────────────────────────────────────────
    ("explain", [
        r"\bexplain\b", r"\bwhat\s+(?:is|are|does|do)\b",
        r"\bhow\s+(?:does|do|to|can)\b", r"\bwhy\s+(?:is|are|does|do)\b",
        r"\bteach\s+me\b", r"\bhelp\s+me\s+understand\b",
        r"\bdifference\s+between\b", r"\bcompare\b",
        r"\bdefine\b", r"\bmeaning\s+of\b",
    ]),

    # ── General chat (catch-all) ──────────────────────────────────────────
    ("chat", []),  # Always matches as the final fallback
]

# ── Source → default intent mapping ──────────────────────────────────────────
# Used when the source already tells us the intent unambiguously.
_SOURCE_INTENT_MAP: dict[str, str] = {
    "coding":        "coding",
    "websearch":     "web_search",
    "Voice Chat":    "voice_chat",
    "voice_message": "voice_chat",
    "file_handle":   "file_analysis",
    "live_display":  "task",
    # "text" and "" → run full detection
}


# ══════════════════════════════════════════════════════════════════════════════
# STEP 1 — NOISE REMOVAL
# ══════════════════════════════════════════════════════════════════════════════

def _remove_noise(text: str) -> str:
    """
    Strip characters and patterns that add no semantic value.

    Removes:
    - Zero-width / invisible Unicode characters
    - Repeated punctuation (e.g. '???' → '?', '!!!' → '!') in one-line messages
    - Excessive whitespace (tabs, spaces → single space) in one-line messages

    Multi-line messages keep their spacing: it may be pasted code, a table or a log,
    where indentation and '...' carry meaning.
    """
    # Normalize Unicode to NFC (canonical composition)
    text = unicodedata.normalize("NFC", text)

    # Remove zero-width and control characters (except newline \n, tab \t)
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]", "", text)

    if _keeps_layout(text):
        return text.strip("\r\n").rstrip()

    # Collapse repeated punctuation: '???' → '?', '!!!' → '!' (an ellipsis stays)
    text = re.sub(r"([!?])[!?]+", r"\1", text)

    # Replace multiple spaces / tabs with a single space
    return re.sub(r"[ \t]+", " ", text).strip()


def _keeps_layout(text: str) -> bool:
    """True for code and any other text whose line breaks and indentation matter."""
    return "\n" in text.strip() or "`" in text


# ══════════════════════════════════════════════════════════════════════════════
# STEP 2 — TEXT NORMALIZATION  (lowercase snapshot for analysis only)
# ══════════════════════════════════════════════════════════════════════════════

def _normalize(text: str) -> str:
    """
    Return a lowercase, collapsed version of the text used ONLY
    for intent detection. The original casing is always preserved in
    `clean_text` so code, names, and proper nouns are not mangled.
    """
    return text.lower().strip()


# ══════════════════════════════════════════════════════════════════════════════
# STEP 3 — BASIC CLEANING
# ══════════════════════════════════════════════════════════════════════════════

def _basic_clean(text: str, source: str) -> str:
    """
    Light cleaning that preserves meaningful content.

    - Voice sources: collapse newlines to spaces (speech has no line breaks)
    - All sources: strip leading/trailing punctuation that is clearly junk
    - Preserve code blocks, URLs, and structured text
    """
    is_voice = source in ("Voice Chat", "voice_message")

    if is_voice:
        # Voice transcripts arrive as a single flat string; normalize spaces
        text = re.sub(r"\s+", " ", text).strip()
        # Remove filler words that STT engines commonly inject
        fillers = r"\b(um+|uh+|er+|hmm+|mhm+|ah+|like\s+uh|you\s+know)\b"
        text = re.sub(fillers, "", text, flags=re.IGNORECASE)
        text = re.sub(r" {2,}", " ", text).strip()

    # Strip junk such as "--- hello ---". It must stand apart from the words, so "-5 + 3",
    # "__init__" and "`code`" are left alone.
    if not _keeps_layout(text):
        text = re.sub(r"^[\-_=~•·]{2,}\s+|\s+[\-_=~•·]{2,}$", "", text).strip()

    return text


# ══════════════════════════════════════════════════════════════════════════════
# STEP 4 — INTENT DETECTION
# ══════════════════════════════════════════════════════════════════════════════

def _detect_intent(text: str, source: str) -> str:
    """
    Determine the user's intent using a two-pass approach:

    Pass 1 — Source override:
        If the frontend already signals the mode (coding, websearch, etc.)
        we trust that and skip heavy text analysis. This is correct ~100%
        of the time because the user explicitly selected the mode.

    Pass 2 — Rule-based keyword matching:
        Iterate through _INTENT_RULES in priority order.
        First rule whose any pattern matches the normalised text wins.
        Final entry ("chat", []) always matches as the fallback.
    """
    # Pass 1: source override (only for persistent modes)
    persistent_sources = ("coding", "websearch", "Voice Chat", "file_handle", "live_display")
    if source in persistent_sources and source in _SOURCE_INTENT_MAP:
        return _SOURCE_INTENT_MAP[source]

    # Pass 2: keyword / regex matching on normalised text
    lowered = _normalize(text)
    for intent, patterns in _INTENT_RULES:
        if not patterns:          # catch-all "chat" entry
            return intent
        for pattern in patterns:
            if re.search(pattern, lowered):
                return intent

    return "chat"   # absolute fallback (should never reach here)


# ══════════════════════════════════════════════════════════════════════════════
# STEP 5 — METADATA ENRICHMENT
# ══════════════════════════════════════════════════════════════════════════════

def _build_metadata(original: str, clean: str, intent: str, source: str) -> dict:
    """
    Attach lightweight metadata that downstream modules (views.py,
    hero_model.py) can use for logging, routing decisions, or rate-limiting.

    Fields:
    - token_estimate  : rough word-count proxy for token budgeting
    - char_count      : character length of the clean text
    - has_code_block  : True if the text contains a markdown code fence
    - has_url         : True if the text contains a URL
    - has_question    : True if the text ends with '?' or contains wh-words
    - is_short        : True if clean_text is ≤ 12 words (voice-friendly)
    - language_hint   : 'en' (extendable; currently always 'en')
    - source_changed  : True if inferred intent differs from source default
    """
    words          = clean.split()
    token_estimate = len(words)
    source_default = _SOURCE_INTENT_MAP.get(source, "chat")

    metadata = {
        "token_estimate": token_estimate,
        "char_count":     len(clean),
        "has_code_block": bool(re.search(r"```[\s\S]*?```|`[^`]+`", original)),
        "has_url":        bool(re.search(r"https?://\S+|www\.\S+", original)),
        "has_question":   bool(
            clean.rstrip().endswith("?") or
            re.search(r"\b(?:what|who|where|when|why|how|which|whose|whom)\b",
                      clean, re.IGNORECASE)
        ),
        "is_short":       token_estimate <= 12,
        "language_hint":  "en",     # placeholder — extend with langdetect if needed
        "source_changed": intent != source_default,
    }
    return metadata


# ══════════════════════════════════════════════════════════════════════════════
# PUBLIC API
# ══════════════════════════════════════════════════════════════════════════════

def preprocess(text: str, source: str = "text") -> PreprocessedInput:
    """
    Run the full NLP preprocessing pipeline on a user message.

    Parameters
    ----------
    text   : Raw user input string (from any source).
    source : The frontend mode string. Accepted values match the project's
             existing mode keys:
               "text"         – default text chat
               "coding"       – coding mode
               "websearch"    – web search mode
               "Voice Chat"   – full voice conversation
               "voice_message"– inline mic message
               "file_handle"  – file upload chat
               "live_display" – live screen / display mode

    Returns
    -------
    PreprocessedInput dict with keys:
        clean_text, intent, source, metadata
    """
    if not isinstance(text, str):
        text = str(text)

    # Guard: return a safe default for empty input
    if not text.strip():
        return PreprocessedInput(
            clean_text="",
            intent="chat",
            source=source,
            metadata={"token_estimate": 0, "char_count": 0, "has_code_block": False,
                      "has_url": False, "has_question": False, "is_short": True,
                      "language_hint": "en", "source_changed": False},
        )

    original  = text                          # keep for metadata inspection

    # ── Pipeline ─────────────────────────────────────────────────────────────
    step1 = _remove_noise(original)           # Step 1: noise removal
    step2 = _basic_clean(step1, source)       # Step 2 & 3: normalize + clean
    clean = step2                             # final clean text

    intent   = _detect_intent(clean, source)  # Step 4: intent detection
    metadata = _build_metadata(              # Step 5: metadata
        original, clean, intent, source
    )
    # ─────────────────────────────────────────────────────────────────────────

    return PreprocessedInput(
        clean_text=clean,
        intent=intent,
        source=source,
        metadata=metadata,
    )


# ══════════════════════════════════════════════════════════════════════════════
# CONVENIENCE HELPERS  (used directly by views.py / hero_model.py)
# ══════════════════════════════════════════════════════════════════════════════

def get_clean_text(text: str, source: str = "text") -> str:
    """Return only the cleaned text. Useful for quick inline calls."""
    return preprocess(text, source)["clean_text"]


def get_intent(text: str, source: str = "text") -> str:
    """Return only the detected intent label."""
    return preprocess(text, source)["intent"]


def resolve_mode(preprocessed: PreprocessedInput, current_mode: str) -> str:
    """
    Final router using a strict 5-step priority system.
    """
    intent = preprocessed["intent"]
    clean_text = preprocessed["clean_text"].lower()
    
    # 1. Explicit user command (Persistent modes beat NLP)
    persistent_modes = ("coding", "websearch", "Voice Chat", "voice_file", "voice_message", "file_handle", "live_display", "zeno_eco", "zeno_voice", "zeno_shadow", "search_code", "search_file", "code_file", "search_code_file",
                        "voice_search", "voice_search_file", "voice_code", "voice_code_file", "voice_search_code",
                        "voice_search_code_file", "infinsight")
    if current_mode in persistent_modes:
        return current_mode

    # 2. Safety override (chat detection)
    safety_chat_patterns = [
        r"\bwho\s+are\s+you\b",
        r"\bintroduce\s+yourself\b",
        r"\bexplain\s+yourself\b",
        r"\bwhat\s+can\s+you\s+do\b",
        r"\btell\s+me\s+about\s+yourself\b",
        r"\bwhat\s+are\s+you\b",
    ]
    for pattern in safety_chat_patterns:
        if re.search(pattern, clean_text):
            return current_mode if current_mode in ("zeno_plus", "zeno_eco", "infinsight") else "text"

    # Anti-WebSearch Guard: if NLP suggested web_search but it's a broad conversational question
    if intent == "web_search":
        anti_websearch = [
            r"\bwhat\s+is\b",
            r"\bwho\s+(?:is|was|are|were)\b",
            r"\btell\s+me\s+about\b",
        ]
        for pattern in anti_websearch:
            if re.search(pattern, clean_text):
                # Allow if they explicitly use search/live words
                allow_websearch = [
                    r"\bsearch\b", r"\bgoogle\b", r"\blatest\s+news\b", r"\bcurrent\s+price\b", r"\blive\b",
                    r"\bnow\b", r"\bcurrently\b", r"\btoday\b"
                ]
                if not any(re.search(p, clean_text) for p in allow_websearch):
                    intent = "chat"
                    break

    # 3. NLP Prediction
    if current_mode == "voice_message" and intent == "chat":
        return "voice_message"

    _intent_to_mode: dict[str, str] = {
        "coding":        "coding",
        "web_search":    "websearch",
        # Typed greetings stay text: voice mode cuts answers to one or two spoken sentences.
        "voice_chat":    "text",
        "file_analysis": "file_handle",
        "task":          "text",
        "creative":      "text",
        "math":          "text",
        "explain":       "text",
        "chat":          "text",
    }
    
    # 4. Default -> chat (text)
    resolved = _intent_to_mode.get(intent, "text")
    if resolved == "text" and current_mode in ("zeno_plus", "zeno_eco"):
        return current_mode
    return resolved


# ══════════════════════════════════════════════════════════════════════════════
# BATCH PROCESSING  (optional — useful for analysis / logging pipelines)
# ══════════════════════════════════════════════════════════════════════════════

def preprocess_batch(
    items: list[dict[str, str]],
) -> list[PreprocessedInput]:
    """
    Process a list of {"text": ..., "source": ...} dicts in one call.
    Useful for offline log analysis or bulk intent classification.

    Example:
        results = preprocess_batch([
            {"text": "write a python function", "source": "text"},
            {"text": "latest AI news",          "source": "websearch"},
        ])
    """
    return [preprocess(item.get("text", ""), item.get("source", "text"))
            for item in items]