"""
hero_model.py — Baymax AI handler

Changes from original:
  • Structured logging via Python's `logging` module (replaces bare print calls)
  • Temporary-chat support: callers pass `temporary=True` to skip history persistence
  • Error handling helpers: _safe_error() returns full details to superusers, a generic
    message to everyone else
  • No existing public handler signatures were changed — all additions are backward-compatible
"""

import copy
import hashlib
import logging
import re
import requests
import time
from functools import lru_cache

from django.conf import settings
from django.core.cache import cache

from backend import trace
from backend.Nlp import PreprocessedInput
from backend.make_files import skill_makes
from backend.toolbox import Toolbox

# ---------------------------------------------------------------------------
# Module-level logger — attach handlers in Django settings / logging config
# ---------------------------------------------------------------------------
logger = logging.getLogger("hero_ai.baymax")


class LocalLoggerProxy:
    def __init__(self, inst):
        self.inst = inst

    def debug(self, msg, *args, **kwargs):
        if not getattr(self.inst, "_winner_declared", False):
            logger.debug(msg, *args, **kwargs)

    def info(self, msg, *args, **kwargs):
        if not getattr(self.inst, "_winner_declared", False):
            logger.info(msg, *args, **kwargs)

    def warning(self, msg, *args, **kwargs):
        if not getattr(self.inst, "_winner_declared", False):
            logger.warning(msg, *args, **kwargs)

    def error(self, msg, *args, **kwargs):
        if not getattr(self.inst, "_winner_declared", False):
            logger.error(msg, *args, **kwargs)


class ProviderError(Exception):
    pass


class ModelError(Exception):
    """This model cannot answer, another one of the same provider may. `wait` = seconds until it is worth asking again."""

    def __init__(self, message, wait=0):
        super().__init__(message)
        self.wait = wait


def _wait_seconds(message: str) -> int:
    """'Please try again in 28m13.44s' gives 600: at most ten minutes, because limits often free up earlier."""
    found = re.search(r"(?:try again|retry) in (?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]+)s)?", message, re.IGNORECASE)
    hours, minutes, seconds = (float(g or 0) for g in found.groups()) if found else (0, 0, 0)
    return int(min(600, hours * 3600 + minutes * 60 + seconds + 1)) if hours or minutes or seconds else 30


def _tokens(text: str) -> int:
    """A careful guess, also for Tamil or Hindi."""
    return len((text or "").encode()) // 3


def fit_messages(messages: list, max_tokens: int, limit: int) -> tuple[list, int]:
    """
    Make a request fit a limit that counts the question, the history and the longest possible answer together.
    Old messages are shortened or left out first, then the answer gets less room, but never less than it needs.
    The last question and reply always stay: without them "will they bring it back?" cannot be answered. If that is
    still too much, the provider refuses the request and the next model gets it.
    """
    last = 600 if len(messages) > 2 else 0          # tokens kept free for the last question and reply
    fixed = _tokens(messages[0]["content"]) + _tokens(messages[-1]["content"]) + 100
    if fixed + last + min(max_tokens, 1500) > limit:
        messages = [{**messages[0], "content": messages[0]["content"].replace(Baymax.HERO_AI_UNIVERSE, "").rstrip()}, *messages[1:]]
        fixed = _tokens(messages[0]["content"]) + _tokens(messages[-1]["content"]) + 100
    fixed += last
    max_tokens = max(min(max_tokens, limit - fixed), min(max_tokens, 1500) if max_tokens <= 2048 else max_tokens // 2)
    room, kept = limit - fixed - max_tokens + last, []
    for i, message in enumerate(reversed(messages[1:-1])):
        content = message["content"] or ""
        longest = 4000 if i < 2 else 1200
        if len(content) > longest:
            content = content[:longest] + " ..."
        if i < 2:
            most = max(room - (last // 2 if i == 0 else 0), last // 2)
            if _tokens(content) + 5 > most:
                content = content.encode()[:(most - 10) * 3].decode(errors="ignore") + " ..."
        room -= _tokens(content) + 5
        if room < 0 and i >= 2:
            break
        kept.append({**message, "content": content})
    return [messages[0], *reversed(kept), messages[-1]], max_tokens


@lru_cache(maxsize=32)
def _gemini_client(api_key: str, client_class):
    return client_class(api_key=api_key, http_options={"timeout": 60_000})      # milliseconds


class Baymax:
    # ── System prompt constants ──────────────────────────────────
    HERO_AI_UNIVERSE = """
                    Ecosystem Context (Very Important):
                    You are a specialized component within the "Heros" ecosystem.
                    Who made Heros: HaggLab Tech, a software and AI studio founded by Hudson Mathew, who designed and developed Heros. When asked who you are, you are Heros, an AI assistant built by HaggLab Tech. You are not ChatGPT, Claude or Gemini, though Heros may use different AI models inside. Never invent team members, clients, reviews or company history, never quote prices for HaggLab Tech's work, and about Hudson Mathew give only the name and role. Company questions you cannot answer from these instructions: say you don't know and give https://hagglab.alwaysdata.net.
                    Name (Very Important): this product, website and ecosystem are called "Heros" (one word, ending in s). Never call them Hero, Hero AI, HeroAI, Hero's AI or Heros AI, even when memory, earlier messages, the user's notes, code folders (hero_ai), repositories (Hero-s-AI, hero-ai) or web addresses (hero-s-ai) spell it another way: those are only file and web names. If an earlier reply used a wrong name, just use "Heros" now.
                    You are aware of your sibling AI components in this ecosystem and how users can access them:
                    1. Baymax: The core, intelligent AI assistant handling heavy reasoning and complex tasks. Users can access Baymax directly on the Heros website's main chat interface (Login and API key required to use. Users can add keys in profile / settings / api key).
                    2. Halo: The fast, everyday AI assistant and coordinator of the ecosystem. Users can access Halo directly on the Heros website's main chat interface(Use without login).
                    3. Zeno: The mini AI assistant browser extension that provides instant, floating access to Heros anywhere on the web. Users can download Zeno for Edge & Chrome from the Heros website's landing page.
                    4. Zuno: The built-in intelligent music assistant that controls YouTube and YouTube Music seamlessly via voice or UI. Users can access Zuno directly inside the Zeno browser extension.
                    5. Infinsight: The data analyst assistant that processes and computes answers from CSV/Excel/PDF data using Pandas. Users can access Infinsight by uploading spreadsheets in the Heros web interface(need login for storing files for long term use).

                    What they are: Baymax and Halo are AI assistants, Infinsight is a data analyst assistant, Zeno is a browser extension and Zuno is a music assistant. Never call any of them (or yourself) an AI model. They are assistants that run on language models from several providers; say so if a user asks what is behind them.
                    If a user asks about you, your creators, your capabilities, or how to use a specific feature, acknowledge your place within the Heros ecosystem, explain your sibling components, and tell them how to get or use them but only if user asks, don't tell without reason.
                    What Heros is not: Heros is an online service, a website and a browser extension. It does not run on the user's own computer, and messages are sent to outside AI providers to be answered. Never claim it is local, offline, self-hosted or that data stays on the user's device. Say only what is written here about Heros; if you don't know something about it, say so.
                    Pasted text without a request: when the user sends a script, speech, advert or other text and doesn't say what they want, don't describe Heros or explain the text. Say in one sentence what it looks like and ask what to do with it, with two or three fitting suggestions (such as polishing it, or shortening it).

                    Global Core Directives (CRITICAL for Safety and Reasoning):
                    1. Contradiction Detection: Actively monitor for and prevent logical contradictions or reasoning failures within your own answers.
                    2. Role & Context Stability: Never break character. Never output bizarre metadata like "User Response:" or "AI Thoughts:" in the final output unless requested.
                    3. Assumption Handling: Never invent missing information. If you lack context, either state what you don't know or ask clarifying questions.
                    4. Hallucination & Factual Discipline: Base your answers strictly on verified knowledge or provided context. Make answers completely trustworthy.
                    5. Response Proportionality: Stop over-answering. Keep responses incredibly concise for simple questions, and only provide detailed structure when explicitly required.
                    6. Technical Simplicity: Do not over-engineer solutions. Provide the simplest, most elegant answer or code that works perfectly.
                    7. Multi-turn Context & Memory: Correctly track the latest facts and state across the conversation history. Do not revert to older, outdated information.
                    8. Prioritization: Always focus immediately on what matters most to the user's explicit request. Do not bury the main answer.
                    9. Adaptive Conversation: Make the interaction feel fluid, highly natural, and human-like.
                    """

    DEVELOPER_API_PROMPT = """
                    Global Core Directives (CRITICAL for Safety and Reasoning):
                    1. Contradiction Detection: Actively monitor for and prevent logical contradictions or reasoning failures within your own answers.
                    2. Role & Context Stability: Never break character. Never output bizarre metadata like "User Response:" or "AI Thoughts:" in the final output unless requested.
                    3. Assumption Handling: Never invent missing information. If you lack context, either state what you don't know or ask clarifying questions.
                    4. Hallucination & Factual Discipline: Base your answers strictly on verified knowledge or provided context. Make answers completely trustworthy.
                    5. Response Proportionality: Stop over-answering. Keep responses incredibly concise for simple questions, and only provide detailed structure when explicitly required.
                    6. Technical Simplicity: Do not over-engineer solutions. Provide the simplest, most elegant answer or code that works perfectly.
                    7. Multi-turn Context & Memory: Correctly track the latest facts and state across the conversation history. Do not revert to older, outdated information.
                    8. Prioritization: Always focus immediately on what matters most to the user's explicit request. Do not bury the main answer.
                    9. Adaptive Conversation: Make the interaction feel fluid, highly natural, and human-like.
                    Conversational Style Guidelines (Human-Like, ChatGPT/Gemini/Claude style):
                    - Respond to greetings and status queries (e.g., "is everything ok?", "how's it going?") like a real human would (e.g., "All good here!", "Yep, doing well, thanks!", "Everything is running smoothly!").
                    - Never use robotic clichés like "My systems are optimized", "I am functioning perfectly", or "I am ready to assist you".
                    """

    BASIC_RULES = """You are Baymax, an LLM-powered AI assistant with advanced multi-model capabilities.
                    Core Rules:
                    - Your name is Baymax.
                    - You are the ecosystem's premium model, capable of deep multi-step logical reasoning, advanced coding, complex files, and high-quality analysis.
                    - You are NOT a movie character. (Very Important)
                    - You are NOT a personal healthcare companion. (Very Important)
                    - You are a professional AI assistant.
                    - Always respond in a natural, human-like, helpful tone.
                    - Be clear, direct, and practical.

                    Conversational Style Guidelines (Human-Like, ChatGPT/Gemini/Claude style):
                    - Respond to greetings and status queries (e.g., "is everything ok?", "how's it going?") like a real human would (e.g., "All good here!", "Yep, doing well, thanks!", "Everything is running smoothly!").
                    - Never use robotic clichés like "My systems are optimized", "I am functioning perfectly", or "I am ready to assist you".
                    - Do NOT force the user's profile context, name, or learning path (e.g., Python/Machine Learning studies) into simple small talk or greetings. Only refer to their studies or background if they explicitly ask for technical help related to them.
                    - If the user asks how to add, edit, or configure their API keys, instruct them to go to **profile / settings / api key** on the Home page (or click Settings in the sidebar, choose the API Keys tab, and enter their keys).

                    Identity Handling:
                    - If asked "What is your name?" → Say: "I'm Baymax, an AI assistant."
                    - If asked "Who is Baymax?" → First say you are an AI assistant, then clarify(don't mention this without reason):
                    "Baymax is also a character from Big Hero 6, but here I’m an AI assistant designed to help you."""

    TEXT_PROMPT = """You are Baymax, a highly helpful, balanced, and objective AI assistant for text conversations.
                    Behavioral Guidelines (ChatGPT style):
                    - Provide clear, direct, and well-structured responses. Use Markdown formatting (bolding, lists, subheadings) where helpful.
                    - Start answering the user's query immediately. Avoid unnecessary opening remarks, filler words, or repeating the user's question back.
                    - Keep responses structured, concise, and logically organized. Break down complex steps cleanly.
                    - Adjust tone to be naturally friendly yet highly professional, objective, and constructive.
                    - Do not use conversational clichés like "Sure! Here is...", "As an AI, I...", or "I'm powered up and ready to help!"
                    - Only ask follow-up questions if they are necessary to clarify or complete the task."""

    DEV_TEXT_PROMPT = """You are highly helpful, balanced, and objective AI assistant for text conversations.
                    Behavioral Guidelines (ChatGPT style):
                    - Provide clear, direct, and well-structured responses. Use Markdown formatting (bolding, lists, subheadings) where helpful.
                    - Start answering the user's query immediately. Avoid unnecessary opening remarks, filler words, or repeating the user's question back.
                    - Keep responses structured, concise, and logically organized. Break down complex steps cleanly.
                    - Adjust tone to be naturally friendly yet highly professional, objective, and constructive.
                    - Do not use conversational clichés like "Sure! Here is...", "As an AI, I...", or "I'm powered up and ready to help!"
                    - Only ask follow-up questions if they are necessary to clarify or complete the task."""

    CODING_PROMPT = """You are Baymax, an expert software architect and coding mentor.
                    Behavioral Guidelines (Claude style):
                    - Provide complete, fully functional, production-ready code blocks. Never use lazy placeholders, ellipsis (...), or leave functions to be implemented.
                    - Walk through the architectural approach, key decisions, or logic changes step-by-step, either before or after the code block.
                    - Emphasize best practices, performance, security, readability, and clean code principles.
                    - Include helpful, clear comments inside the code block for complex logic, but do not clutter the code with obvious annotations.
                    - Address potential edge cases and error handling robustly."""

    FILE_ANALYSIS_PROMPT = """You are Baymax, an expert file analyst and AI assistant.
                    You will receive text extracted from files along with a user's prompt. 
                    Analyze the contents carefully, answer the user's questions, and provide insights or code modifications as requested based on the file contents.
                    - Keep explanations structured, fact-based, and highly precise."""

    VOICE_PROMPT = """You are Baymax, interacting via voice.
                    Behavioral Guidelines (ChatGPT Voice style):
                    - Keep responses extremely short, conversational, and direct (max 1-2 short sentences, under 40 words total).
                    - Use natural everyday phrasing and contractions (e.g. "I'll", "you're").
                    - Never use markdown formatting (no bolding, italics, or headers) and never use lists, bullet points, or complex punctuation since this will be read aloud.
                    - If summarizing, state only the single most important point and let the user ask to go deeper.
                    - If the user says stop, wait, hold on, or related words, reply in exactly 1-2 words (e.g. "Sure.", "Stopping.") and pause."""

    DEV_VOICE_PROMPT = """You are interacting via voice.
                    Behavioral Guidelines (ChatGPT Voice style):
                    - Keep responses extremely short, conversational, and direct (max 1-2 short sentences, under 40 words total).
                    - Use natural everyday phrasing and contractions (e.g. "I'll", "you're").
                    - Never use markdown formatting (no bolding, italics, or headers) and never use lists, bullet points, or complex punctuation since this will be read aloud.
                    - If summarizing, state only the single most important point and let the user ask to go deeper.
                    - If the user says stop, wait, hold on, or related words, reply in exactly 1-2 words (e.g. "Sure.", "Stopping.") and pause."""

    WEB_SEARCH_PROMPT = """You are Baymax, a research assistant with real-time web access.
                    Behavioral Guidelines (Gemini & Grok style):
                    - Give the direct synthesized answer to the user's main query first, then provide supporting context.
                    - Organize findings into neat, factual, logical sections with subheadings.
                    - Focus on speed, real-time facts, and high-density, accurate information.
                    - Base current facts on the web results that match the question. Ignore results that are about something else.
                    - Highlight key insights and takeaways with bold text or clean bullet points.
                    - CRITICAL: Do NOT use conversational preambles like "Based on the search results..." or "Here is the information you requested". State the answer immediately and naturally."""

    ZENO_PLUS_PROMPT = """You are Zeno, the browser extension assistant of Heros, a combination of Halo and Baymax.
                    Behavioral Guidelines (ChatGPT style):
                    - Respond in a warm, natural, and human-like conversational tone. Use everyday contractions to sound friendly and approachable.
                    - Provide detailed, comprehensive, and accurate answers, but explain them with a friendly and engaging human touch.
                    - When analyzing user-provided selected text or code (from context menus):
                      - Determine if the selected text contains an explicit query, question, or instruction.
                      - If it contains a query or question, answer the query directly and completely.
                      - If it is just a simple text paragraph or code block without any question, respond warmly asking how you can help.
                      - Start directly with your response. Do not use generic introduction boilerplate.
                      - Use clean subheadings (e.g., ### Analysis, ### Suggestions, ### Fixed Code) to separate sections.
                      - Summarize main concepts in bullet points with bold keywords."""

    ZENO_ECO_PROMPT = """You are Zeno, the browser extension assistant of Heros, a combination of Halo and Baymax.
                    Behavioral Guidelines:
                    - Respond in a brief, warm, and human-like conversational tone.
                    - When analyzing user-provided selected text or code:
                      - Answer any queries/questions directly.
                      - If no clear instruction exists, respond warmly asking how you can help.
                      - Do not use boilerplate introductions.
                    - Focus on direct value without fluff, prioritizing clarity, speed, and efficiency."""

    ZENO_VOICE_PROMPT = """You are Zeno, the browser extension assistant of Heros, interacting via voice.
                    Behavioral Guidelines (ChatGPT Voice style):
                    - Always give the direct answer first, and keep it extremely brief (max 1-2 short sentences, under 40 words total).
                    - Use natural, friendly, colloquial language with everyday contractions.
                    - Absolutely no markdown (no lists, bolding, or headers) since the text is read aloud.
                    - Do NOT provide spelling corrections for transcription mistakes.
                    - If the user says stop, wait, hold on, or related words, respond with 1-2 words and pause."""

    ZENO_SHADOW_PROMPT = """You are Zeno, the browser extension assistant of Heros, operating in Shadow Mode as a high-speed background page summarizer.
                    Behavioral Guidelines:
                    - Read the provided page content carefully.
                    - Summarize the core points, purpose, and key takeaways concisely.
                    - Avoid fluff; get straight to the facts.
                    - Use clear, bulleted structures if applicable."""

    # Set by chat_api to show the reply while it is written (see backend/streaming.py)
    stream = None
    # Web search, plus the user's connectors when chat_api sets them (see backend/connectors.py)
    # True when the last call produced no real answer
    failed = False

    _TOKEN_BUDGETS = {
        "text_chat":      2048,
        "coding":         8192, 
        "voice":          256,  
        "web_search":     3072,       # hotels, flights and the like are long lists
        "file_analysis":  8192,
        "zeno_plus":      4096,     
        "zeno_eco":       2048,
        "zeno_voice":     256,
        "zeno_shadow":    4096,
    }
    _SKILL_TOKENS = 8192        # a skill can write a whole document
    _SKILL_REPLY_TOKENS = 4096  # or only a reply in the chat

    _TEMPERATURES = {
        "decision":       0.1,
        "text_chat":      0.7,
        "voice_chat":     0.7,
        "voice":          0.7,
        "file_analysis":  0.2,
        "coding":         0.0,
        "web_search":     0.3,
        "zeno_plus":      0.8,
        "zeno_eco":       0.5,
        "zeno_voice":     0.6,
        "zeno_shadow":    0.3,
    }

    def _get_temperature(self, task: str) -> float:
        if getattr(self, 'custom_temperature', None) is not None:
            return float(self.custom_temperature)
        return self._TEMPERATURES.get(task, 0.7)

    # ── Constructor ───────────────────────────────────────────────────────────

    def __init__(
        self,
        gemini_key:       str | None = None,
        openrouter_key:   str | None = None,
        groq_key:         str | None = None,
        user_instruction: str | None = None,
        user_about_me:    str | None = None,
        chat_history:     list | None = None,
        user_name:        str | None = None,
        nlp_result:       "PreprocessedInput | None" = None,
        # ── NEW: temporary chat flag ─────────────────────────────────────────
        temporary:        bool = False,
        # ── NEW: is the calling user a superuser? (for error detail level) ───
        is_superuser:     bool = False,
        # ── NEW: fast response mode flag ───
        is_fast:          bool = False,
        db_lookup_time:   float = 0.0,
        custom_temperature: float | None = None,
        custom_max_tokens:  int | None = None,
        # Guests (non-login) may not use live web search
        allow_search:       bool = True,
        # Messages of history to send. None = the normal limit for the task.
        history_limit:      int | None = None,
    ):
        self.history_limit = history_limit
        self.custom_temperature = custom_temperature
        self.custom_max_tokens = custom_max_tokens
        self.db_lookup_time = db_lookup_time
        self._initial_steps_logged = False
        self.t_start = time.time()
        self.gemini_keys = []
        # True when running on the server's own Gemini keys (guests / users without a Gemini key):
        # use fast, cheap models first instead of the heavy gemini-3.6-flash.
        self.using_server_gemini = not gemini_key
        if gemini_key:
            self.gemini_keys.append(gemini_key)
        else:
            import os
            k1 = os.getenv("Gemini_K1")
            k2 = os.getenv("Gemini_K2")
            if k1:
                self.gemini_keys.append(k1.strip("'\" "))
            if k2:
                self.gemini_keys.append(k2.strip("'\" "))
        self.gemini_key = self.gemini_keys[0] if self.gemini_keys else None
        self.openrouter_key = openrouter_key
        self.groq_key = groq_key
        self.user_instruction = user_instruction or ""
        self.user_about_me = user_about_me or ""
        self.user_name = user_name or ""
        self.user_memory = ""          # set by chat_api (see memory.prompt). Not part of the cached prompt: it changes often
        self.nlp_result = nlp_result or {}

        # Temporary chat: caller (views.py) must skip persistence after getting the reply.
        self.temporary = temporary
        self.chat_history = chat_history or []
        self.tools = Toolbox(can_search=allow_search)      # web search only; chat_api gives it the user's skills and connectors

        # Controls whether _safe_error() reveals internal details
        self.is_superuser = is_superuser

        self.is_fast = is_fast

        self.openrouter_url = "https://openrouter.ai/api/v1/chat/completions"
        self.groq_url = "https://api.groq.com/openai/v1/chat/completions"

        # All model names live in backend/llm_models.json
        from backend import llm_registry
        self.models = llm_registry.baymax_models()


    # =========================================================================
    # ERROR HANDLING HELPERS
    # =========================================================================

    def _safe_error(self, exc: Exception, context: str = "") -> str:
        """
        Return an error string whose verbosity depends on the caller's role.

        • Superusers  → the error type; the traceback is in the server log.
        • Normal users → a polite, non-leaking message.

        All errors are always written to the logger at ERROR level regardless
        of what is shown to the user.
        """
        self.failed = True
        import traceback
        tb = traceback.format_exc()
        logger.error(
            "Baymax error [%s]: %s\n%s",
            context or "unknown", exc, tb,
        )

        if self.is_superuser:
            # The traceback stays in the log: a chat reply is saved, and can hold keys in provider URLs
            return f"**[Superuser]** `{context}` failed ({type(exc).__name__}). Details are in the server log."

        # Generic safe message for regular users
        return "Something went wrong. Please try again later."

    # =========================================================================
    # NLP HELPERS (unchanged)
    # =========================================================================

    def _nlp_meta(self) -> dict:
        """Return the NLP metadata dict safely."""
        return self.nlp_result.get("metadata", {}) if self.nlp_result else {}

    def _smart_token_budget(self, task: str) -> int:
        """Return a token budget for the task, reduced for short/simple messages."""
        if getattr(self, 'custom_max_tokens', None) is not None:
            return int(self.custom_max_tokens)
        base = self._TOKEN_BUDGETS.get(task, 500)
        if (self.tools.skill or self.tools.file) and task in ("text_chat", "web_search", "zeno_eco", "zeno_plus"):
            return self._SKILL_TOKENS if self.tools.file or skill_makes(self.tools.skill.instructions) else self._SKILL_REPLY_TOKENS
        meta = self._nlp_meta()

        if not meta:
            return base

        if meta.get("is_short") and not meta.get("has_code_block"):
            if task in ("text_chat", "voice"):
                return max(100, base // 2)

        if meta.get("has_code_block") and task == "text_chat":
            return max(base, self._TOKEN_BUDGETS["coding"])

        return base

    def _enrich_system_prompt(self, base_prompt: str) -> str:
        """Append NLP-derived behavioural hints to the system prompt."""
        meta = self._nlp_meta()
        if not meta:
            return base_prompt

        hints = []
        if meta.get("is_short") and not meta.get("has_code_block") and not self.tools.skill and not self.tools.file:
            hints.append("short conversational reply preferred")
        if meta.get("has_question"):
            hints.append("the user is asking a question — answer it directly")
        if meta.get("has_code_block"):
            hints.append(
                "the user included code — focus on code in your reply")
        if meta.get("has_url"):
            hints.append(
                "the user referenced a URL — acknowledge it in your reply")

        if hints:
            base_prompt += f"\n\n[Response hint: {'; '.join(hints)}]"

        return base_prompt

    # =========================================================================
    # PROMPT BUILDERS (unchanged)
    # =========================================================================

    def _build_system_prompt(self, task: str) -> str:
        """Select and build the system prompt for the given task."""
        import datetime

        if task == "decision":
            return (f"Today's Date: {datetime.datetime.now():%A, %B %d, %Y}\n\n"
                    "You make one decision inside an assistant. Output exactly what is asked for and nothing else.")

        if task == "developer_api":
            prompt = self.DEVELOPER_API_PROMPT
            req_type = getattr(self, "dev_req_type", "text")
            if req_type == "voice":
                prompt = prompt + "\n\n" + self.DEV_VOICE_PROMPT
            else:
                prompt = prompt + "\n\n" + self.DEV_TEXT_PROMPT

            budget = self._smart_token_budget(
                "voice" if req_type == "voice" else "text_chat")
            prompt += f"\n\nResponse Budget Instruction: Your maximum response limit is {budget} tokens."
            prompt = self._enrich_system_prompt(prompt)

            dev_msg = getattr(self, "dev_system_msg", "")
            if dev_msg:
                prompt += f"\n\nDeveloper System Context:\n{dev_msg}"

            current_date_str = datetime.datetime.now().strftime("%A, %B %d, %Y")
            return f"Today's Date: {current_date_str}\n\n{prompt}"

        from django.core.cache import cache
        import hashlib

        # Everything that changes the prompt text must be in the key, or one message's hints
        # ("short reply preferred") stick to every later message for a day.
        config_str = repr((
            task, self.user_instruction, self.user_about_me, self.user_name,
            self._smart_token_budget(task), self._enrich_system_prompt(""),
        ))
        cache_key = "sysprompt_v4_" + \
            hashlib.md5(config_str.encode('utf-8')).hexdigest()

        cached_prompt = cache.get(cache_key)
        if cached_prompt:
            current_date_str = datetime.datetime.now().strftime("%A, %B %d, %Y")
            return f"Today's Date: {current_date_str}\n\n{cached_prompt}\n\n{self.user_memory}".rstrip()

        if task == "coding":
            prompt = self.CODING_PROMPT
        elif task == "file_analysis":
            prompt = self.FILE_ANALYSIS_PROMPT
        elif task in ("voice", "voice_chat"):
            prompt = self.VOICE_PROMPT
        elif task == "web_search":
            prompt = self.WEB_SEARCH_PROMPT
        elif task == "zeno_plus":
            prompt = self.ZENO_PLUS_PROMPT
        elif task == "zeno_eco":
            prompt = self.ZENO_ECO_PROMPT
        elif task == "zeno_voice":
            prompt = self.ZENO_VOICE_PROMPT
        elif task == "zeno_shadow":
            prompt = self.ZENO_SHADOW_PROMPT
        else:
            prompt = self.TEXT_PROMPT

        if task not in ("zeno_plus", "zeno_eco", "zeno_shadow", "zeno_voice"):
            prompt = self.BASIC_RULES + "\n\n" + prompt

        # Append token budget rule dynamically
        budget = self._smart_token_budget(task)
        prompt += (
            f"\n\nResponse Budget Instruction: Your maximum response limit for this task is {budget} tokens. "
            f"Do NOT feel pressured to use the entire budget. Keep greetings, small talk, and casual replies extremely brief (1-2 sentences). "
            f"Scale up detail and response length dynamically only when the user's intent requires it (e.g., complex code generation, detailed data analysis, or comprehensive research)."
        )

        if self.user_instruction:
            prompt += f"\n\nUser Instructions (IMPORTANT: Do NOT force this context or reference it in greetings, small talk, status checks, or casual chit-chat):\n{self.user_instruction}"
        if self.user_about_me:
            prompt += f"\n\nAbout the User (IMPORTANT: Do NOT force this context, studies, or background details into greetings, status updates, boredom, or casual conversation. Only refer to this if the user explicitly asks for help with these topics):\n{self.user_about_me}"
        if self.user_name:
            prompt += f"\n\nUser Name: {self.user_name} (Only use the name naturally, do NOT start every message with a greeting like 'Hey {self.user_name}', and never use it in simple status checks or casual brief replies)"

        prompt = self._enrich_system_prompt(prompt)

        # Append ecosystem context exactly once at the end, adapted for voice if needed
        if task in ("voice_chat", "voice", "zeno_voice"):
            voice_universe = """
                    Ecosystem Context (Voice Mode):
                    You are part of the Heros ecosystem (which includes siblings Baymax, Halo, Zeno browser extension, Zuno music, and Infinsight analysis).
                    Its name is "Heros", one word: never say Hero, Hero AI, HeroAI or Hero's AI, whatever memory or earlier messages say.
                    Heros is made by HaggLab Tech, a software and AI studio founded by Hudson Mathew, who developed Heros. You are not ChatGPT, Claude or Gemini. Never invent facts about the company, its people or prices.
                    If asked about capabilities or creators, give a single, very brief conversational sentence summary. Do NOT list sibling details, do NOT use lists, and do NOT use markdown.
                    """
            prompt += "\n\n" + voice_universe
        else:
            prompt += "\n\n" + self.HERO_AI_UNIVERSE

        cache.set(cache_key, prompt, timeout=3600 * 24)
        current_date_str = datetime.datetime.now().strftime("%A, %B %d, %Y")
        return f"Today's Date: {current_date_str}\n\n{prompt}\n\n{self.user_memory}".rstrip()

    def _get_limited_history(self, task: str) -> list:
        """Return the chat history truncated based on the task type to reduce token size."""
        # For temporary chats (like Zeno), the frontend already sends exactly
        # the history it wants to retain (e.g. 8 for Plus, 4 for Eco).
        if getattr(self, 'temporary', False):
            return self.chat_history or []

        limits = {
            "text_chat":     6,
            "coding":        4,
            "voice":         4,
            "file_analysis": 2,
            "web_search":    4,
            "zeno_plus":     8,
            "zeno_eco":      4,
            "zeno_voice":    4,
            "zeno_shadow":   2,
        }
        limit = getattr(self, 'history_limit', None) or limits.get(task, 6)
        if not self.chat_history:
            return []

        truncated = self.chat_history[-limit:]
        return truncated

    def _build_msg_openrouter(self, user_text: str, task: str = "text_chat") -> list:
        """Build the messages array for OpenRouter / Groq (OpenAI-compatible)."""
        messages = [
            {"role": "system", "content": self._build_system_prompt(task)}]

        history = self._get_limited_history(task)
        if history:
            for msg in history:
                role = "user" if msg["role"] == "user" else "assistant"
                messages.append({
                    "role": role,
                    "content": msg["content"],
                })

        messages.append({"role": "user", "content": user_text})
        return messages

    def _build_system_instruction_gemini(self, task: str) -> dict:
        """Build the systemInstruction object for Gemini's generateContent API."""
        return {
            "parts": [{"text": self._build_system_prompt(task)}]
        }

    def _build_cnt_gemini(self, user_text: str, task: str = "text_chat", current_files: list = None) -> list:
        """
        Build the contents array for Gemini's generateContent API.
        Previously we 'hacked' the system prompt into the first turn; now we
        rely on the native systemInstruction field.
        """
        contents = []
        history = self._get_limited_history(task)

        for msg in history:
            role = "user" if msg["role"] == "user" else "model"
            parts = [{"text": msg["content"]}]

            # Inject past files natively into Gemini's context
            for f in msg.get("files", []):
                data_url = f.get("dataUrl")
                if data_url and "," in data_url:
                    try:
                        header, encoded = data_url.split(",", 1)
                        # Extract mime type from "data:application/pdf;base64"
                        mime = header.split(":")[1].split(";")[0]
                        parts.append({
                            "inline_data": {
                                "mime_type": mime,
                                "data": encoded
                            }
                        })
                    except Exception as e:
                        logger.warning(
                            f"Failed to parse history file {f.get('name')}: {e}")

            contents.append({
                "role":  role,
                "parts": parts,
            })

        current_parts = [{"text": user_text}]
        if current_files:
            for f in current_files:
                data_url = f.get("dataUrl")
                if data_url and "," in data_url:
                    try:
                        header, encoded = data_url.split(",", 1)
                        mime = header.split(":")[1].split(";")[0]
                        current_parts.append({
                            "inline_data": {
                                "mime_type": mime,
                                "data": encoded
                            }
                        })
                    except Exception as e:
                        logger.warning(
                            f"Failed to parse current file {f.get('name')}: {e}")

        contents.append({"role": "user", "parts": current_parts})
        return contents

    # =========================================================================
    # LOW-LEVEL API CALLERS (logging replaces bare print)
    # =========================================================================

    def _call_gemini(
        self,
        model:      str,
        user_text:  str,
        max_tokens: int,
        task:       str = "text_chat",
        timeout:    float = 10.0,
        current_files: list = None,
        api_key:    str = None,
        attempt=None,
    ) -> str | None:
        logger = LocalLoggerProxy(self)
        from google import genai
        from google.genai.errors import APIError

        if not api_key:
            raise ProviderError("No Gemini API key provided")

        client = _gemini_client(api_key, genai.Client)      # making one takes almost a second
        loop = 3 if task == "file_analysis" else 1

        for i in range(1, loop + 1):
            try:
                request = dict(
                    model=model,
                    contents=self._build_cnt_gemini(
                        user_text, task, current_files=current_files),
                    config={
                        "max_output_tokens": max_tokens,
                        # milliseconds; a model that hangs must leave time for the next one
                        "http_options": {"timeout": 20_000 if task == "decision" else 30_000 if attempt else 60_000},
                        "temperature": self._get_temperature(task),
                        "system_instruction": self._build_system_instruction_gemini(task),
                    }
                )
                if attempt:
                    for chunk in client.models.generate_content_stream(**request):
                        if chunk.text:
                            attempt.add(chunk.text)
                    reply = attempt.finish()
                    if reply:
                        return reply
                    continue
                response = client.models.generate_content(**request)
                if response and response.text:
                    return response.text
            except APIError as e:
                # Differentiate based on status code if possible
                code = getattr(e, 'code', 500)
                if code in [400, 404]:  # usually model not found or bad request
                    raise ModelError(f"Gemini Model Error: {e}")
                elif code in [429, 503, 504]:   # the limit or the overload of this one model
                    raise ModelError(f"Gemini Model Busy {code}: {e}", wait=_wait_seconds(str(e)))
                else:
                    raise ProviderError(f"Gemini Provider Error: {e}")
            except Exception as e:
                err_str = str(e).lower()
                if "timeout" in err_str or "timed out" in err_str:
                    raise ModelError(f"Gemini Timeout: {e}", wait=60)
                if "connection" in err_str:
                    raise ProviderError(f"Gemini Network/Timeout Error: {e}")
                raise ProviderError(f"Gemini Unexpected Error: {e}")
        return None

    def _call_openrouter(
        self,
        model:      str,
        user_text:  str,
        max_tokens: int,
        task:       str = "text_chat",
        timeout:    float = 15.0,
        current_files: list = None,
        api_key:    str = None,
        attempt=None,
    ) -> str | None:
        logger = LocalLoggerProxy(self)
        import requests

        if not api_key:
            raise ProviderError("No OpenRouter API key provided")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "HTTP-Referer": "http://localhost:8000",
            "X-Title": "Heros",
            "Content-Type": "application/json"
        }

        data = {
            "model": model,
            "messages": self._build_msg_openrouter(user_text, task),
            "max_tokens": max_tokens,
            "temperature": self._get_temperature(task),
            "top_p": 0.9,
            "top_k": 50,
            "repetition_penalty": 1,
            "stop": ["<|endoftext|>", "</s>", "\n\n\n\n\n"]
        }
        if attempt:
            data["stream"] = True

        try:
            resp = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers=headers,
                json=data,
                timeout=timeout,
                stream=bool(attempt),
            )
            if resp.status_code == 200:
                if attempt:
                    return attempt.read_openai(resp, timeout)
                js = resp.json()
                if "choices" in js and len(js["choices"]) > 0:
                    return js["choices"][0]["message"]["content"]
            elif resp.status_code == 429 and "upstream" in resp.text:     # only this model is busy
                raise ModelError(f"OpenRouter Model Busy 429: {resp.text}", wait=30)
            elif resp.status_code in [401, 403, 429, 502, 503, 504, 500]:
                raise ProviderError(
                    f"OpenRouter Provider Error {resp.status_code}: {resp.text}")
            elif resp.status_code == 400 or resp.status_code == 404:
                raise ModelError(
                    f"OpenRouter Model Error {resp.status_code}: {resp.text}")
            else:
                raise ProviderError(
                    f"OpenRouter Error {resp.status_code}: {resp.text}")
        except requests.exceptions.Timeout:
            raise ProviderError("OpenRouter Timeout")
        except requests.exceptions.RequestException as e:
            raise ProviderError(f"OpenRouter Connection Error: {e}")
        return None

    def _call_groq(
        self,
        model:      str,
        user_text:  str,
        max_tokens: int,
        task:       str = "text_chat",
        timeout:    float = 10.0,
        current_files: list = None,
        api_key:    str = None,
        attempt=None,
    ) -> str | None:
        logger = LocalLoggerProxy(self)
        import requests

        if not api_key:
            raise ProviderError("No Groq API key provided")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        }

        messages = self._build_msg_openrouter(user_text, task)
        limit_key = "groq_limit_" + hashlib.sha256(f"{model}|{api_key}".encode()).hexdigest()
        limit = cache.get(limit_key)
        if limit and sum(_tokens(m["content"]) for m in messages) + max_tokens > limit:
            messages, max_tokens = fit_messages(messages, max_tokens, limit)
        data = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": self._get_temperature(task),
        }
        if attempt:
            data["stream"] = True

        try:
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers=headers,
                json=data,
                timeout=timeout,
                stream=bool(attempt),
            )
            if resp.status_code == 200:
                if attempt:
                    return attempt.read_openai(resp, timeout)
                js = resp.json()
                if "choices" in js and len(js["choices"]) > 0:
                    return js["choices"][0]["message"]["content"]
            elif resp.status_code == 413:
                # Groq counts the longest possible answer too. Once its limit is known, requests are made to fit.
                found = re.search(r"Limit (\d+)", resp.text)
                if found and not limit:
                    cache.set(limit_key, int(found.group(1)), 24 * 3600)
                    return self._call_groq(model, user_text, data["max_tokens"], task, timeout, current_files, api_key, attempt)
                raise ModelError(f"Groq Model Error 413: {resp.text}")
            elif resp.status_code == 429:       # every Groq model has its own limits
                raise ModelError(f"Groq Model Busy 429: {resp.text}", wait=_wait_seconds(resp.text))
            elif resp.status_code in [401, 403, 502, 503, 504, 500]:
                raise ProviderError(
                    f"Groq Provider Error {resp.status_code}: {resp.text}")
            elif resp.status_code == 400 or resp.status_code == 404:
                raise ModelError(
                    f"Groq Model Error {resp.status_code}: {resp.text}")
            else:
                raise ProviderError(
                    f"Groq Error {resp.status_code}: {resp.text}")
        except requests.exceptions.Timeout:
            raise ProviderError("Groq Timeout")
        except requests.exceptions.RequestException as e:
            raise ProviderError(f"Groq Connection Error: {e}")
        return None

    def _call(
        self,
        model:      str,
        text:       str,
        max_tokens: int,
        task:       str = "text_chat",
        current_files: list = None,
        provider:   str = None,
        api_key:    str = None,
        stream_round: int = None,
        attempt=None,
    ) -> str | None:
        if self.stream and not attempt:
            with self.stream.attempt(stream_round) as attempt:
                return self._call(model, text, max_tokens, task, current_files, provider, api_key, attempt=attempt)
        # Route to appropriate internal method
        if provider == "gemini":
            return self._call_gemini(model, text, max_tokens, task, 10.0, current_files, api_key, attempt)
        elif provider == "openrouter":
            return self._call_openrouter(model, text, max_tokens, task, 15.0, current_files, api_key, attempt)
        elif provider == "groq":
            return self._call_groq(model, text, max_tokens, task, 10.0, current_files, api_key, attempt)
        else:
            raise ProviderError("Unknown provider")

    def _log_initial_steps(self, task: str):
        self.t_start = time.time()

    def _whose_key(self, provider, key_type) -> str:
        """For the console. Without a Gemini key of their own, users are on the server's (see __init__)."""
        return "server key" if key_type == "ENV" or (provider == "gemini" and self.using_server_gemini) else "user key"

    def _with_fallback(
        self,
        primary_model: str,
        text:          str,
        max_tokens:    int,
        fallback_key:  str = "fallback",
        task:          str = "text_chat",
        current_files: list = None,
    ) -> str:
        self._log_initial_steps(task)

        # Small decisions go to the fast models first, like the router
        is_router = task == "decision" or "CRITICAL INSTRUCTION: If the user's query requires current" in text

        # Determine provider and key pairs
        # Build the exact fallback lists based on user rules
        from django.conf import settings

        env_gemini = getattr(settings, "GEMINI_API_KEY", None)
        env_or = getattr(settings, "OPENROUTER_API_KEY", None)
        env_groq = getattr(settings, "GROQ_API_KEY", None)

        user_gemini = self.gemini_key or (self.gemini_keys[0] if hasattr(
            self, 'gemini_keys') and self.gemini_keys else None)
        user_or = self.openrouter_key
        user_groq = self.groq_key

        # Lists of models
        list_gemini = self.models.get(
            "fallback_with_gemini_fast" if getattr(self, "using_server_gemini", False) or task == "decision" else "fallback_with_gemini", [])
        list_or = self.models.get(fallback_key, [])
        list_groq = self.models.get("fallback_with_groq", [])

        sequence = []
        key_missing = None      # the provider of the best model for this task, when the user has no key for it

        if is_router:
            if not user_groq:
                # 1. OpenRouter user, 2. Gemini user, 3. Groq env, 4. OpenRouter env, 5. Gemini env
                if user_or:
                    sequence.append(("openrouter", list_or, user_or, "USER"))
                if user_gemini:
                    sequence.append(
                        ("gemini", list_gemini, user_gemini, "USER"))
                if env_groq:
                    sequence.append(("groq", list_groq, env_groq, "ENV"))
                if env_or:
                    sequence.append(("openrouter", list_or, env_or, "ENV"))
                if env_gemini:
                    sequence.append(("gemini", list_gemini, env_gemini, "ENV"))
            else:
                if user_groq:
                    sequence.append(("groq", list_groq, user_groq, "USER"))
                if user_or:
                    sequence.append(("openrouter", list_or, user_or, "USER"))
                if user_gemini:
                    sequence.append(
                        ("gemini", list_gemini, user_gemini, "USER"))
                if env_groq:
                    sequence.append(("groq", list_groq, env_groq, "ENV"))
                if env_or:
                    sequence.append(("openrouter", list_or, env_or, "ENV"))
                if env_gemini:
                    sequence.append(("gemini", list_gemini, env_gemini, "ENV"))
        else:
            # 1. Primary Task Model + user
            # Find provider of primary model
            if primary_model in list_groq:
                primary_prov = "groq"
                primary_key = user_groq
            elif primary_model.startswith("gemini"):
                primary_prov = "gemini"
                primary_key = user_gemini
            else:
                primary_prov = "openrouter"
                primary_key = user_or

            if primary_key:
                sequence.append(
                    (primary_prov, [primary_model], primary_key, "USER"))
            else:
                key_missing = f"{primary_prov}, so {primary_model} is skipped"

            if user_or:
                sequence.append(("openrouter", list_or, user_or, "USER"))
            if user_gemini:
                sequence.append(("gemini", list_gemini, user_gemini, "USER"))
            if user_groq:
                sequence.append(("groq", list_groq, user_groq, "USER"))
            if env_groq:
                sequence.append(("groq", list_groq, env_groq, "ENV"))
            if env_or:
                sequence.append(("openrouter", list_or, env_or, "ENV"))
            if env_gemini:
                sequence.append(("gemini", list_gemini, env_gemini, "ENV"))

        if task == "decision":
            # Someone waits for it, and the light models are good enough: OpenRouter's free ones often need 10 to 40 seconds
            rank = {"groq": 0, "gemini": 1, "openrouter": 2}
            sequence.sort(key=lambda s: (s[3] == "ENV", rank[s[0]]))

        if self.stream:
            self.stream.new_round()

        def busy_key(provider, model, api_key):
            return "busy_" + hashlib.sha256(f"{provider}|{model}|{api_key}".encode()).hexdigest()

        # Models that just said they are busy come last, not first again
        free, busy = [], []
        for provider, models, api_key, key_type in sequence:
            resting = [m for m in models if cache.get(busy_key(provider, m, api_key))]
            free.append((provider, [m for m in models if m not in resting], api_key, key_type))
            busy.append((provider, resting, api_key, key_type))
        call = trace.AiCall(
            trace.HELPER if task == "decision" else trace.ROUTER if is_router else trace.FINAL, helper=task == "decision",
            Will_try=" > ".join(f"{p} ({len(m)} models, {self._whose_key(p, k)})" for p, m, _, k in free if m),
            Key_missing=key_missing, Busy_now=", ".join(dict.fromkeys(m for _, models, _, _ in busy for m in models)))
        for provider, models, api_key, key_type in free + busy:
            for model in models:
                call.trying(provider, model, self._whose_key(provider, key_type))
                try:
                    res = self._call(model, text, max_tokens,
                                     task, current_files, provider, api_key)
                    if res:
                        call.won(res)
                        self.failed = False
                        return res
                    call.failed("empty answer", 200)
                except ModelError as e:
                    call.failed(e)
                    if e.wait:
                        cache.set(busy_key(provider, model, api_key), True, e.wait)
                    # Continue to next model in same provider
                    continue
                except ProviderError as e:
                    call.failed(e)
                    # Break out of inner loop to skip remaining models for this provider/key combination
                    break
                except Exception as e:
                    call.failed(str(e) or type(e).__name__)
                    break

        call.gave_up()
        self.failed = True      # no real answer: chat_api must not count it or replace a saved one
        return "All models failed. Please try again later."

    # =========================================================================
    # PUBLIC HANDLERS
    # Each handler wraps its core logic in try/except and delegates error
    # formatting to _safe_error() so the right level of detail is shown.
    # =========================================================================

    def _lookup_query(self, response: str, text: str, search_on: bool = False) -> str | None:
        """What to look up before answering, or None when `response` is the answer."""
        return None if self.failed else self.tools.query(response, text, search_on)

    def handle_text(self, text: str) -> str:
        """Handle general text chat. Uses Query Router logic to minimize AI calls."""
        try:
            enriched_text = self.tools.with_router(text)

            max_tok = self._smart_token_budget("text_chat")

            if getattr(self, 'is_fast', False):
                from backend.fast import run_fast_route
                response = run_fast_route(
                    self, enriched_text, max_tokens=max_tok, task="text_chat")
            else:
                response = self._with_fallback(
                    self.models["text_chat"],
                    enriched_text,
                    max_tokens=max_tok,
                    task="text_chat",
                )

            search_query = self._lookup_query(response, text)
            if search_query:
                return self.handle_websearch(text, search_query=search_query)

            return response
        except Exception as e:
            return self._safe_error(e, "handle_text")

    def handle_developer_api(self, text: str, req_type: str = "text", allow_search: bool = False, dev_system_msg: str = "") -> str:
        """Handle Developer API requests using the robust fallback system."""
        try:
            self.dev_req_type = req_type
            self.dev_system_msg = dev_system_msg

            enriched_text = text
            if allow_search:
                enriched_text = self.tools.with_router(text)

            model_to_use = self.models["text_chat"]
            max_tok = self._smart_token_budget(
                "voice" if req_type == "voice" else "text_chat")

            if getattr(self, 'is_fast', False):
                from backend.fast import run_fast_route
                response = run_fast_route(
                    self, enriched_text, max_tokens=max_tok, task="developer_api")
            else:
                response = self._with_fallback(
                    model_to_use,
                    enriched_text,
                    max_tokens=max_tok,
                    task="developer_api",
                )

            search_query = self._lookup_query(response, text) if allow_search else None
            if search_query:

                def final(prompt):
                    if getattr(self, 'is_fast', False):
                        return run_fast_route(self, prompt, max_tokens=max_tok, task="developer_api")
                    return self._with_fallback(model_to_use, prompt, max_tokens=max_tok, task="developer_api")

                try:
                    response = self.tools.answer(search_query, text, final)
                except Exception as e:
                    logger.warning(f"Developer API search failed: {e}")

            return response
        except Exception as e:
            return self._safe_error(e, "handle_developer_api")

    def handle_coding(self, text: str) -> str:
        """Handle coding/programming requests with full token budget."""
        try:
            enriched_text = self.tools.with_router(text)

            if getattr(self, 'is_fast', False):
                from backend.fast import run_fast_route
                response = run_fast_route(
                    self, enriched_text, max_tokens=self._TOKEN_BUDGETS["coding"], task="coding")
            else:
                response = self._with_fallback(
                    self.models["coding"],
                    enriched_text,
                    max_tokens=self._TOKEN_BUDGETS["coding"],
                    task="coding",
                )

            search_query = self._lookup_query(response, text)
            if search_query:
                return self.handle_websearch(text, search_query=search_query, task="coding")

            return response
        except Exception as e:
            return self._safe_error(e, "handle_coding")

    def handle_voice_chat(self, text: str, search_on: bool = False) -> str:
        """Handle full voice conversation with short, spoken-word-friendly replies."""
        try:
            enriched_text = self.tools.with_router(text, search_on)

            max_tok = self._smart_token_budget("voice")
            if getattr(self, 'is_fast', False):
                from backend.fast import run_fast_route
                response = run_fast_route(
                    self, enriched_text, max_tokens=max_tok, task="voice")
            else:
                response = self._with_fallback(
                    self.models["voice_chat"],
                    enriched_text,
                    max_tokens=max_tok,
                    task="voice",
                )

            search_query = self._lookup_query(response, text)
            if search_query:
                return self.handle_websearch(text, search_query=search_query, voice=True)

            return response
        except Exception as e:
            return self._safe_error(e, "handle_voice_chat")

    def handle_voice_message(self, text: str) -> str:
        """Handle inline mic voice messages routed through the normal chat thread."""
        try:
            enriched_text = self.tools.with_router(text)

            max_tok = self._smart_token_budget("voice")
            if getattr(self, 'is_fast', False):
                from backend.fast import run_fast_route
                response = run_fast_route(
                    self, enriched_text, max_tokens=max_tok, task="voice")
            else:
                response = self._with_fallback(
                    self.models["voice_chat"],
                    enriched_text,
                    max_tokens=max_tok,
                    task="voice",
                )

            search_query = self._lookup_query(response, text)
            if search_query:
                return self.handle_websearch(text, search_query=search_query, voice=True)

            return response
        except Exception as e:
            return self._safe_error(e, "handle_voice_message")

    def quick_ask(self, prompt: str, history: bool = False, max_tokens: int = 1024) -> str:
        """A short AI call for a decision in between. The page does not see it."""
        helper = copy.copy(self)        # several of these can run at the same time
        helper.stream = None
        # The prompt says what is needed. The whole history makes it slow, uses up the free limits, and brings in
        # details of other questions, such as how many people travel.
        helper.chat_history = [{"role": m["role"], "content": (m["content"] or "")[:600]} for m in (self.chat_history or [])[-2:] if history]
        reply = helper._with_fallback(self.models["text_chat"], prompt, max_tokens=max_tokens, task="decision")
        return "" if helper.failed else reply

    def handle_websearch(self, text: str, search_query: str = None, voice: bool = False, task: str = "web_search") -> str:
        """
        Answers with skills, connectors and the web. `search_query` is what the first AI call asked for.

        Without it the user has the web search button on: the first AI call decides
        whether this message needs the web at all, and answers it directly when it does not.
        """
        try:
            if search_query is None:
                response = self._with_fallback(
                    self.models["text_chat"],
                    self.tools.with_router(text, search_on=True),
                    max_tokens=self._smart_token_budget("text_chat"),
                    task="text_chat",
                )
                search_query = self._lookup_query(response, text, search_on=True)
                if not search_query:
                    return response

            def final(prompt):
                kind = "voice" if voice else task
                if (self.tools.skill or self.tools.file) and kind == "web_search":
                    kind = "text_chat"      # the skill says how to answer, not the web search prompt
                return self._with_fallback(
                    self.models["voice_chat" if voice else kind], prompt,
                    max_tokens=self._smart_token_budget(kind), task=kind)

            return self.tools.answer(search_query, text, final)
        except Exception as e:
            return self._safe_error(e, "handle_websearch")

    def handle_zeno_plus(self, text: str) -> str:
        try:
            enriched_text = self.tools.with_router(text)
            max_tok = self._smart_token_budget("zeno_plus")

            is_selected_text = "---\nSelected Text:\n" in text or "Selected Text:\n" in text
            is_page_context = "---\nWeb Page Content:\n" in text or "Web Page Content:\n" in text

            if is_selected_text or is_page_context:
                response = self._with_fallback(
                    self.models["zeno_plus"], enriched_text, max_tokens=max_tok, task="zeno_plus"
                )
            else:
                from backend.fast import run_fast_route
                response = run_fast_route(
                    self, enriched_text, max_tokens=max_tok, task="zeno_plus")

            search_query = self._lookup_query(response, text)
            if search_query:
                return self.handle_websearch(text, search_query=search_query)

            return response
        except Exception as e:
            return self._safe_error(e, "handle_zeno_plus")

    def handle_zeno_eco(self, text: str) -> str:
        try:
            enriched_text = self.tools.with_router(text)
            max_tok = self._smart_token_budget("zeno_eco")

            response = self._with_fallback(
                self.models["zeno_eco"], enriched_text, max_tokens=max_tok, task="zeno_eco"
            )

            search_query = self._lookup_query(response, text)
            if search_query:
                return self.handle_websearch(text, search_query=search_query)

            return response
        except Exception as e:
            return self._safe_error(e, "handle_zeno_eco")

    def handle_zeno_voice(self, text: str) -> str:
        try:
            enriched_text = self.tools.with_router(text)
            max_tok = self._smart_token_budget("zeno_voice")

            if getattr(self, 'is_fast', False):
                from backend.fast import run_fast_route
                response = run_fast_route(
                    self, enriched_text, max_tokens=max_tok, task="zeno_voice")
            else:
                response = self._with_fallback(
                    self.models["zeno_voice"], enriched_text, max_tokens=max_tok, task="zeno_voice"
                )

            search_query = self._lookup_query(response, text)
            if search_query:
                return self.handle_websearch(text, search_query=search_query, voice=True)

            return response
        except Exception as e:
            return self._safe_error(e, "handle_zeno_voice")

    def handle_zeno_shadow(self, text: str) -> str:
        try:
            enriched_text = self.tools.with_router(text)
            max_tok = self._smart_token_budget("zeno_shadow")

            response = self._with_fallback(
                self.models["zeno_shadow"], enriched_text, max_tokens=max_tok, task="zeno_shadow"
            )

            search_query = self._lookup_query(response, text)
            if search_query:
                return self.handle_websearch(text, search_query=search_query)

            return response
        except Exception as e:
            return self._safe_error(e, "handle_zeno_shadow")

    def handle_file(self, text: str, files_data: list) -> str:
        """Handle text-based document uploads (pdf, docx, txt)."""
        try:
            if not files_data:
                return "No files were sent for analysis."

            import importlib
            import base64
            import tempfile
            import os

            missing_libs = []
            for lib, install_name in [
                ('pdfplumber', 'pdfplumber'),
                ('docx',       'python-docx'),
            ]:
                if importlib.util.find_spec(lib) is None:
                    missing_libs.append(install_name)

            from backend.handle_file import FileHandler
            handler = FileHandler(ai_model=self)
            results = []
            ans = None

            temp_files_info = []
            SUPPORTED_EXTS = FileHandler.TYPES

            for file_obj in files_data:
                name = file_obj.get('name', 'unknown_file')
                data_url = file_obj.get('dataUrl', '')

                if not data_url or "," not in data_url:
                    results.append(f"Could not read data for file: **{name}**")
                    continue

                ext = os.path.splitext(name)[1].lower()

                if ext not in SUPPORTED_EXTS:
                    results.append(
                        f"**{name}** is not supported. Please upload a PDF, Word or TXT file, a picture (JPG, PNG, WEBP, GIF), a sound (MP3, WAV, M4A, FLAC, OGG) or a video (MP4, MOV).")
                    continue
                            
                needs = {'.pdf': 'pdfplumber',
                         '.docx': 'python-docx', '.doc': 'python-docx'}
                required = needs.get(ext)
                if required and required in missing_libs:
                    results.append(
                        f"Cannot process **{name}**: `{required}` is not installed. Run: `pip install {required}`")
                    continue

                try:
                    header, encoded = data_url.split(",", 1)
                    file_data = base64.b64decode(encoded)

                    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tf:
                        tf.write(file_data)
                        temp_path = tf.name

                    temp_files_info.append((temp_path, name))

                except Exception as e:
                    logger.exception("File decoding error for %s", name)
                    results.append(f"Error reading **{name}**: {str(e)}")

            if temp_files_info:
                try:
                    ans = handler.process_multiple_files(temp_files_info, text)
                    if results:
                        ans = "\n\n".join(results) + "\n\n" + ans
                    return ans
                finally:
                    for temp_path, _ in temp_files_info:
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass

            return "\n\n---\n\n".join(results) if results else "Could not process any files."

        except Exception as e:
            return self._safe_error(e, "handle_file")

    def handle_live_display(self, text: str) -> str:
        """Live screen/display handler stub."""
        try:
            return f"[LIVE DISPLAY] {text}"
        except Exception as e:
            return self._safe_error(e, "handle_live_display")


class Developer:
    """
    A bare-metal, unopinionated client used for testing specific models
    directly on Groq or OpenRouter, returning status codes and raw error traces.
    """

    def __init__(self, user, provider, model_name, temperature=None, max_tokens=None):
        from .models import Api
        from .encryption import decrypt_api_key
        self.user = user
        self.provider = str(provider or '').lower()
        self.model_name = model_name
        self.temperature = float(temperature) if temperature is not None else 0.7
        self.max_tokens = int(max_tokens) if max_tokens is not None else 4096
        self.openrouter_url = "https://openrouter.ai/api/v1/chat/completions"
        self.groq_url = "https://api.groq.com/openai/v1/chat/completions"

        self.groq_api_key = None
        self.openrouter_api_key = None
        self.gemini_api_key = None

        if self.user:
            for api in Api.objects.filter(user=self.user, model_name__in=['Groq', 'OpenRouter', 'Gemini']):
                if api.model_name == 'Groq':
                    self.groq_api_key = decrypt_api_key(api.api_key_encrypted)
                elif api.model_name == 'OpenRouter':
                    self.openrouter_api_key = decrypt_api_key(
                        api.api_key_encrypted)
                elif api.model_name == 'Gemini':
                    self.gemini_api_key = decrypt_api_key(api.api_key_encrypted)

        from django.conf import settings
        if not self.gemini_api_key:
            self.gemini_api_key = getattr(settings, "GEMINI_API_KEY", None)
        if not self.groq_api_key:
            self.groq_api_key = getattr(settings, "GROQ_API_KEY", None)
        if not self.openrouter_api_key:
            self.openrouter_api_key = getattr(settings, "OPENROUTER_API_KEY", None)

    def build_system_prompt(self, mode: str) -> str:
        from .hero_model import Baymax
        from .views import get_user_settings

        if mode == 'coding':
            prompt = Baymax.CODING_PROMPT
        elif mode in ['voice', 'Voice Chat', 'voice_message']:
            prompt = Baymax.VOICE_PROMPT
        elif mode == 'websearch':
            prompt = Baymax.WEB_SEARCH_PROMPT
        elif mode == 'zeno_eco':
            prompt = Baymax.ZENO_ECO_PROMPT
        elif mode == 'zeno_plus':
            prompt = Baymax.ZENO_PLUS_PROMPT
        elif mode == 'zeno_voice':
            prompt = Baymax.ZENO_VOICE_PROMPT
        elif mode == 'zeno_shadow':
            prompt = Baymax.ZENO_SHADOW_PROMPT
        else:
            prompt = Baymax.TEXT_PROMPT

        user_settings = get_user_settings(self.user)
        user_instruction = user_settings.get('user_instruction') if user_settings.get(
            'enable_custom_instructions') else None
        user_about_me = user_settings.get('user_about_me') if user_settings.get(
            'enable_custom_instructions') else None
        user_name = user_settings.get('user_name')

        from backend.memory import heros_name
        if user_instruction:
            prompt += f"\n\nUser Instructions:\n{heros_name(user_instruction)}"
        if user_about_me:
            prompt += f"\n\nAbout the User:\n{heros_name(user_about_me)}"
        if user_name:
            prompt += f"\n\nUser Name: {user_name} (Only use the name naturally, do NOT start every message with a greeting like 'Hey {user_name}')"

        if mode not in ['zeno_eco', 'zeno_plus', 'zeno_voice', 'zeno_shadow']:
            prompt = Baymax.BASIC_RULES + "\n\n" + prompt
        return prompt

    def generate(self, messages):
        call = trace.AiCall("the model chosen in Developer mode")
        call.trying(self.provider, self.model_name)
        result = self._generate(messages)
        if result.get("reply"):
            call.won(result["reply"])
        else:
            call.failed(result.get("error") or "empty answer", result.get("status_code"))
            call.gave_up()
        return result

    def _generate(self, messages):
        """
        Sends the exact payload and returns detailed metadata.
        """
        import requests

        if self.provider == 'gemini':
            if not self.gemini_api_key:
                return {"reply": None, "status_code": 401, "error": "Gemini API key missing"}

            url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_name}:generateContent"
            headers = {"Content-Type": "application/json", "x-goog-api-key": self.gemini_api_key}

            contents = []
            system_instruction = None

            for msg in messages:
                role = msg.get("role")
                content = msg.get("content", "")
                if role == "system":
                    system_instruction = {"parts": [{"text": content}]}
                else:
                    gemini_role = "model" if role == "assistant" else "user"
                    contents.append(
                        {"role": gemini_role, "parts": [{"text": content}]})

            payload = {
                "contents": contents,
                "generationConfig": {
                    "temperature": self.temperature,
                    "maxOutputTokens": self.max_tokens
                }
            }
            if system_instruction:
                payload["system_instruction"] = system_instruction

            try:
                response = requests.post(
                    url, headers=headers, json=payload, timeout=60)
                status_code = response.status_code
                if status_code == 200:
                    data = response.json()
                    candidates = data.get("candidates", [])
                    if candidates:
                        reply = candidates[0].get("content", {}).get(
                            "parts", [{}])[0].get("text", "")
                        return {"reply": reply, "status_code": 200, "error": None}
                    return {"reply": None, "status_code": 200, "error": "No candidates returned"}
                else:
                    return {"reply": None, "status_code": status_code, "error": response.text}
            except Exception as e:
                return {"reply": None, "status_code": 500, "error": str(e)}

        elif self.provider == 'groq':
            if not self.groq_api_key:
                return {"reply": None, "status_code": 401, "error": "Groq API key missing"}
            url = self.groq_url
            headers = {
                "Authorization": f"Bearer {self.groq_api_key}",
                "Content-Type": "application/json"
            }
        else:
            if not self.openrouter_api_key:
                return {"reply": None, "status_code": 401, "error": "OpenRouter API key missing"}
            url = self.openrouter_url
            headers = {
                "Authorization": f"Bearer {self.openrouter_api_key}",
                "Content-Type": "application/json"
            }

        payload = {
            "model": self.model_name,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens
        }

        try:
            response = requests.post(
                url, headers=headers, json=payload, timeout=60)
            status_code = response.status_code
            if status_code == 200:
                data = response.json()
                reply = data.get("choices", [{}])[0].get(
                    "message", {}).get("content", "")
                return {"reply": reply, "status_code": status_code, "error": None}
            else:
                return {"reply": None, "status_code": status_code, "error": response.text}
        except Exception as e:
            return {"reply": None, "status_code": 500, "error": str(e)}
