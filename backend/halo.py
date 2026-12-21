import copy
import hashlib
import os
import json
import time
import re
import logging

import requests
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from backend import llm_registry, trace
from backend.toolbox import Toolbox
from huggingface_hub import InferenceClient
from huggingface_hub.errors import HfHubHTTPError

# Set up module-level logger
logger = logging.getLogger("hero_ai.halo")

ROUTER_TEXT = "CRITICAL INSTRUCTION: If the user's query requires current"       # see search_router.py

class Halo:
    """
    Halo: Everyday AI assistant and coordinator for the Heros ecosystem.
    Connects to the Hugging Face Serverless Inference API to query the custom fine-tuned model.
    Includes fallbacks for high availability and robust smart output parsing.
    """

    # All model names live in backend/llm_models.json (huggingface section)
    MODELS = llm_registry.get("huggingface", "halo_tasks")
    PRIMARY_MODEL = MODELS["default"]
    FALLBACK_MODEL = llm_registry.get("huggingface", "halo_fallback")

    # Shape FileHandler and MultipleTask expect from an AI model (same names as Baymax).
    models = {**MODELS, "file_analysis": MODELS["default"], "voice_chat": MODELS["voice"]}
    _TOKEN_BUDGETS = {"voice": 256, "file_analysis": 2048, "coding": 2048, "text_chat": 1024}

    # Used when Hugging Face cannot answer (its free credits run out every month).
    # All three speak the OpenAI chat format, so one request function is enough.
    BACKUP_URLS = {
        "groq": "https://api.groq.com/openai/v1/chat/completions",
        "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    }
    BACKUP_SLOTS = {"groq": "baymax_fallback", "gemini": "baymax_fallback_fast", "openrouter": "baymax_fallback"}
    OWN_SERVER_SECONDS = 90      # a small free server needs time to wake up and to read the prompt
    HF_PAUSE_SECONDS = 30 * 60   # do not retry a token that has no credit left on every message

    # Default model parameters
    DEFAULT_TEMPERATURE = 0.7
    DEFAULT_MAX_TOKENS = 1024
    SKILL_MAX_TOKENS = 6000         # a skill can write a whole document

    # Ecosystem Context for Halo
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

    SYSTEM_PROMPT = (
        "You are Halo, the core AI routing engine and coordinator for the Heros ecosystem. "
        "You are optimized for high-efficiency, speed, and direct responses. "
        "Focus on fast coordination. For extremely complex programming, multi-file analysis, or deep logical reasoning, suggest using Baymax."
    )

    TEXT_PROMPT = """You are Halo, a highly helpful, balanced, and objective AI routing engine and assistant.
                    Conversational Style Guidelines (Human-Like, ChatGPT/Gemini/Claude style):
                    - Respond to greetings and status queries (e.g., "is everything ok?", "how's it going?") like a real human would (e.g., "All good here!", "Yep, doing well, thanks!", "Everything is running smoothly!").
                    - Never use robotic clichés like "My systems are optimized", "I am functioning perfectly", or "I am ready to assist you".
                    - Do NOT force the user's profile context, name, or learning path (e.g., Python/Machine Learning studies) into simple small talk or greetings. Only refer to their studies or background if they explicitly ask for technical help related to them.
                    - If the user asks how to add, edit, or configure their API keys, instruct them to go to **profile / settings / api key** on the Home page (or click Settings in the sidebar, choose the API Keys tab, and enter their keys).

                    Behavioral Guidelines (ChatGPT style):
                    - Provide clear, direct, and well-structured responses. Use Markdown formatting (bolding, lists, subheadings) where helpful.
                    - Start answering the user's query immediately. Avoid unnecessary opening remarks, filler words, or repeating the user's question back.
                    - Keep responses structured, concise, and logically organized. Break down complex steps cleanly.
                    - Adjust tone to be naturally friendly yet highly professional, objective, and constructive.
                    - Do not use conversational clichés like "Sure! Here is...", "As an AI, I...", or "I'm powered up and ready to help!"
                    - Only ask follow-up questions if they are necessary to clarify or complete the task."""

    CODING_PROMPT = """You are Halo, an expert software architect and coding maestro.
                    Behavioral Guidelines (Claude style):
                    - Provide complete, fully functional, production-ready code blocks. Never use lazy placeholders, ellipsis (...), or leave functions to be implemented.
                    - Walk through the architectural approach, key decisions, or logic changes step-by-step, either before or after the code block.
                    - Emphasize best practices, performance, security, readability, and clean code principles.
                    - Include helpful, clear comments inside the code block for complex logic, but do not clutter the code with obvious annotations.
                    - Address potential edge cases and error handling robustly."""

    VOICE_PROMPT = """You are Halo, interacting via voice.
                    Behavioral Guidelines (ChatGPT Voice style):
                    - Keep responses extremely short, conversational, and direct (max 1-2 short sentences, under 40 words total).
                    - Use natural everyday phrasing and contractions (e.g. "I'll", "you're").
                    - Never use markdown formatting (no bolding, italics, or headers) and never use lists, bullet points, or complex punctuation since this will be read aloud.
                    - If summarizing, state only the single most important point and let the user ask to go deeper.
                    - If the user says stop, wait, hold on, or related words, reply in exactly 1-2 words (e.g. "Sure.", "Stopping.") and pause."""

    WEB_SEARCH_PROMPT = """You are Halo, a research assistant with real-time web access.
                    Behavioral Guidelines (Gemini & Grok style):
                    - CRITICAL - CONVERSATIONAL VS SEARCH DISCRIMINATION: Determine if the user query requires live/real-time factual information from the web search results (e.g. news, recent events, lookups). If the query is a greeting (e.g. "Hey buddy", "Hello"), small talk, casual chat, or does not require live/real-time search data, you MUST completely IGNORE all search results/live data and respond naturally and conversationally. Do not mention search results, search queries, or that you searched the web.
                    - Give the direct synthesized answer to the user's main query first, then provide supporting context.
                    - Organize findings into neat, logical sections with subheadings.
                    - Focus on speed, real-time facts, and high-density, accurate information.
                    - Only base factual answers on the provided search results when the query actually requires live data.
                    - Highlight key insights and takeaways with bold text or clean bullet points.
                    - Do NOT use conversational preambles like "Based on the search results..." or "Here is the information you requested". State the answer immediately and naturally."""

    FILE_PROMPT = """You are Halo, an advanced document analysis engine.
                    Rules:
                    - Analyze the provided file content thoroughly.
                    - Extract key data points, structure, and insights.
                    - Respond directly to the user's query based on the file context.
                    - Do not hallucinate outside the provided file context."""

    ZENO_PROMPT = """You are Zeno, the browser extension assistant of Heros, a combination of Halo and Baymax.
                    Behavioral Guidelines (ChatGPT style):
                    - Provide extremely fast, context-aware answers.
                    - Assume the user is currently browsing the web and needs quick help.
                    - Keep formatting minimal to fit in small extension windows.
                    - Be precise and action-oriented.
                    - If this is a voice conversation, keep responses extremely brief (max 1-2 short sentences, under 40 words total) and never use markdown, lists, or bullets.
                    - If the user says stop, wait, hold on, or related words, respond with 1-2 words and pause."""

    def __init__(
        self,
        chat_history: list | None = None,
        temporary: bool = False,
        is_superuser: bool = False,
        is_fast: bool = False,
        hf_key: str | None = None,
        **kwargs
    ):
        """
        Initializes the Halo assistant.
        
        Args:
            chat_history (list): Active conversation history. Each message is a dict with 'role' and 'content'.
            temporary (bool): If True, session is not persisted.
            is_superuser (bool): Verbosity manager for debug logs.
            is_fast (bool): Active performance/speed flag.
            hf_key (str): Optional custom Hugging Face API key.
        """
        self.chat_history = chat_history or []
        self.temporary = temporary
        self.is_superuser = is_superuser
        self.is_fast = is_fast
        self.db_lookup_time = kwargs.get("db_lookup_time", 0.0)
        self._initial_steps_logged = False
        self.t_start = time.time()

        # [(provider, api key)] in the order to try them
        self.backup_keys = [(p, k) for p, k in kwargs.get("backup_keys", []) if k and p in self.BACKUP_URLS]
        self.tools = Toolbox()         # web search only; chat_api gives it the user's skills and connectors
        self.stream = None             # set by chat_api to show the reply while it is written
        self.is_helper = False         # True in quick_ask, for the console
        self.failed = False            # True when the last call produced no real answer
        self.user_context = ""         # set by chat_api: who the user is, and what Heros remembers about them

        self.clients = []
        if hf_key:
            self.clients.append(self._hf_client(hf_key))
        else:
            # Securely retrieve Hugging Face authentication tokens from environment
            hf_token_1 = os.getenv("HF_TOKEN_1")
            hf_token_2 = os.getenv("HF_TOKEN_2")
            hf_token_3 = os.getenv("HF_TOKEN_3")
            
            # Fallback to the original HF_TOKEN name if HF_TOKEN_1 is missing
            if not hf_token_1:
                hf_token_1 = os.getenv("HF_TOKEN")
                
            if hf_token_1:
                self.clients.append(self._hf_client(hf_token_1))
            if hf_token_2:
                self.clients.append(self._hf_client(hf_token_2))
            if hf_token_3:
                self.clients.append(self._hf_client(hf_token_3))
                
        # Halo v2.2 is our own fine-tuned model on our own server: {"url", "key", "model"}
        self.own_server = kwargs.get("own_server")

        if not self.clients and not self.backup_keys and not self.own_server:
            logger.error("Halo initialization failed: Hugging Face API key is missing.")
            raise ImproperlyConfigured("Hugging Face API key is missing. Please add it to your configuration.")
        

    @staticmethod
    def _hf_client(token: str) -> InferenceClient:
        return InferenceClient(token=token.strip("'\" "), timeout=60)

    @staticmethod
    def _pause_key(client) -> str:
        return "halo_hf_paused_" + hashlib.sha256(str(client.token).encode()).hexdigest()[:24]

    def _call_backup(self, call, messages: list, max_tokens: int, temperature: float) -> str | None:
        """Ask Groq / Gemini / OpenRouter with the same prompt. Returns None if none of them answers."""
        for provider, api_key in self.backup_keys:
            for model in llm_registry.get(provider, self.BACKUP_SLOTS[provider])[:3]:
                call.trying(provider, model, "backup key")
                try:
                    r = requests.post(
                        self.BACKUP_URLS[provider],
                        headers={"Authorization": f"Bearer {api_key}"},
                        # Reasoning models spend tokens before they answer, so very small limits return nothing.
                        json={"model": model, "messages": messages, "temperature": temperature,
                              "max_tokens": max(max_tokens, 1024), **({"stream": True} if self.stream else {})},
                        timeout=40,
                        stream=bool(self.stream),
                    )
                    if r.status_code == 200 and self.stream:
                        with self.stream.attempt() as attempt:
                            content = attempt.read_openai(r, 40)
                        if content:
                            call.won(content)
                            return content
                    elif r.status_code == 200:
                        content = r.json()["choices"][0]["message"].get("content")
                        if content:
                            call.won(content)
                            return content
                    call.failed("empty answer" if r.status_code == 200 else r.text, r.status_code)
                    if r.status_code in (401, 403):
                        break       # this key is refused, so its other models would be too
                except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as e:
                    call.failed(type(e).__name__)
        return None

    def _ai_call(self, messages, will_try):
        text = messages[-1]["content"]
        return trace.AiCall(
            trace.HELPER if self.is_helper else trace.ROUTER if ROUTER_TEXT in text else trace.FINAL, helper=self.is_helper,
            Will_try=will_try)

    def _call_own_server(self, messages: list, max_tokens: int, temperature: float, task: str) -> str:
        """Ask Halo v2.2. No other model answers in its place, so the user always knows who replied."""
        server, content = self.own_server, None
        call = self._ai_call(messages, "own server")
        call.trying("own server", server["model"])
        try:
            r = requests.post(
                server["url"],
                headers={"Authorization": f"Bearer {server['key']}"} if server["key"] else {},
                json={"model": server["model"], "messages": messages, "temperature": temperature,
                      "max_tokens": max_tokens, "stream": bool(self.stream)},
                timeout=(10, self.OWN_SERVER_SECONDS),
                stream=bool(self.stream),
            )
            if r.status_code != 200:
                call.failed(r.text, r.status_code)
            elif self.stream:
                with self.stream.attempt() as attempt:
                    content = attempt.read_openai(r, self.OWN_SERVER_SECONDS)
            else:
                content = r.json()["choices"][0]["message"].get("content")
            if content:
                call.won(content)
            elif r.status_code == 200:
                call.failed("empty answer", 200)
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as e:
            call.failed(type(e).__name__)
        self.failed = not content
        return content or "Halo v2.2 is not reachable right now. Please try again in a minute, or switch to Halo 3.6 or Baymax."

    def parse_smart_output(self, text: str) -> dict | str:
        """
        Checks if the generated response is a valid JSON string (often used for Zeno extensions).
        If valid, parses it into a Python dictionary. Otherwise, returns the raw text.
        Handles nested code block wrappers (e.g. ```json ... ```) defensively.
        
        Args:
            text (str): The raw response string from the model.
            
        Returns:
            dict | str: Parsed dictionary or raw text string.
        """
        if not text:
            return ""

        cleaned = text.strip()
        
        # Defensive check: Extract JSON if wrapped in Markdown backticks
        match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', cleaned, re.DOTALL)
        if match:
            cleaned = match.group(1).strip()

        # Check if the text matches basic structural criteria of a JSON object
        if cleaned.startswith("{") and cleaned.endswith("}"):
            try:
                parsed_data = json.loads(cleaned)
                logger.debug("Successfully parsed JSON payload from model response.")
                return parsed_data
            except json.JSONDecodeError as e:
                logger.debug("Content resembles JSON but failed to decode: %s", e)
        
        return text

    def _log_initial_steps(self, task: str):
        if getattr(self, "_initial_steps_logged", False):
            return
        self._initial_steps_logged = True
        self.t_start = time.time()
        

    def _call_inference_api(
        self,
        messages: list,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        temperature: float = DEFAULT_TEMPERATURE,
        task: str = "text_chat"
    ) -> str:
        """
        Submits request to Hugging Face Serverless Inference API with resilient fallback controls.
        
        Args:
            messages (list): List of conversation messages (role, content).
            max_tokens (int): Maximum new tokens to generate.
            temperature (float): Generation temperature.
            
        Returns:
            str: Generated model output.
        """
        if self.stream:
            self.stream.new_round()
        if self.own_server:
            return self._call_own_server(messages, max_tokens, temperature, task)
        primary_model = self.MODELS.get(task, self.MODELS["default"])
        models_to_try = [primary_model, self.FALLBACK_MODEL]
        
        resting = sum(bool(cache.get(self._pause_key(c))) for c in self.clients)
        call = self._ai_call(messages, " > ".join(
            ([f"huggingface ({len(self.clients) - resting} keys)"] if resting < len(self.clients) else [])
            + [f"{p} (backup key)" for p in dict.fromkeys(p for p, _ in self.backup_keys)]))
        if resting:
            trace.line(f"Hugging Face  : {resting} of {len(self.clients)} keys have no credit, skipped for up to 30 minutes")

        winner = None
        content = ""
        out_of_credit = False
        
        for model in models_to_try:
            for i, client in enumerate(self.clients):
                if cache.get(self._pause_key(client)):
                    out_of_credit = True
                    continue
                call.trying("huggingface", model, f"key {i + 1}")
                try:
                    request = dict(model=model, messages=messages, max_tokens=max_tokens, temperature=temperature)
                    if self.stream:
                        with self.stream.attempt() as attempt:
                            for chunk in client.chat_completion(**request, stream=True):
                                piece = chunk.choices[0].delta.content if chunk.choices else None
                                if piece:
                                    attempt.add(piece)
                            content = attempt.finish()
                    else:
                        content = client.chat_completion(**request).choices[0].message.content
                    if not content:
                        call.failed("empty answer", 200)
                        continue
                    call.won(content)
                    winner = model
                    break
                    
                except HfHubHTTPError as e:
                    status_code = getattr(e.response, "status_code", None)
                    call.failed(e, status_code)
                    if status_code == 402:
                        out_of_credit = True
                        cache.set(self._pause_key(client), True, self.HF_PAUSE_SECONDS)
                except Exception as e:
                    call.failed(str(e) or type(e).__name__)
            
            if winner:
                break

        if not winner:
            content = self._call_backup(call, messages, max_tokens, temperature)

        self.failed = not content
        if content:
            return content
        call.gave_up()
        if out_of_credit:
            return (
                "Halo's free Hugging Face credits are used up for this month. Add a **Gemini** or **Groq** key in "
                "profile / settings / api key and Halo will use it instead, or switch to Baymax."
            )
        return "The Halo routing service is currently unavailable after trying all fallbacks. Please try again shortly."

    def _build_system_prompt(self, base_prompt: str, task: str) -> str:
        """Build the system prompt, appending token budget instructions and ecosystem context."""
        prompt = base_prompt

        # Determine budget limit based on task
        budgets = {
            "text_chat": 1024,
            "coding": 2048,
            "voice": 256,
            "web_search": 1024,
            "file_analysis": 2048,
            "zeno_plus": 1024,
            "zeno_eco": 512,
            "zeno_voice": 256,
            "zeno_shadow": 1024,
        }
        budget = budgets.get(task, 1024)
        
        prompt += (
            f"\n\nResponse Budget Instruction: Your maximum response limit for this task is {budget} tokens. "
            f"Do NOT feel pressured to use the entire budget. Keep greetings, small talk, and casual replies extremely brief (1-2 sentences). "
            f"Scale up detail and response length dynamically only when the user's intent requires it (e.g., complex code generation, detailed data analysis, or comprehensive research)."
        )
        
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

        import datetime
        current_date_str = datetime.datetime.now().strftime("%A, %B %d, %Y")
        return f"Today's Date: {current_date_str}\n\n{prompt}\n\n{self.user_context}".rstrip()

    def _execute_query(
        self,
        user_text: str,
        system_prompt_override: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        temperature: float = DEFAULT_TEMPERATURE,
        task: str = "text_chat"
    ) -> str:
        """
        Prepares request payload with system prompt and history, then invokes the model.
        
        Args:
            user_text (str): Incoming user query.
            system_prompt_override (str): Alternative system prompt instructions.
            max_tokens (int): Max tokens to generate.
            temperature (float): Generation temperature.
            
        Returns:
            str: Raw text response from the API client.
        """
        self._log_initial_steps(task)
        # Assemble message payload beginning with the system prompt
        base_sys_prompt = system_prompt_override or self.SYSTEM_PROMPT
        sys_prompt = self._build_system_prompt(base_sys_prompt, task)
        messages = [{"role": "system", "content": sys_prompt}]

        # Append recent context (up to last 10 messages = 5 turns)
        history = self.chat_history[-10:] if self.chat_history else []
        for msg in history:
            if isinstance(msg, dict) and "role" in msg and "content" in msg:
                messages.append({"role": msg["role"], "content": msg["content"]})

        # Append current user prompt
        messages.append({"role": "user", "content": user_text})

        # Query inference API
        return self._call_inference_api(messages, max_tokens=max_tokens, temperature=temperature, task=task)

    # =========================================================================
    # PUBLIC HANDLERS
    # Mirrors the router-style API interface expected by Django views/services.
    # =========================================================================

    def _with_fallback(self, primary_model: str, text: str, max_tokens: int, fallback_key: str = "fallback",
                       task: str = "text_chat", current_files: list = None) -> str:
        """Same entry point as Baymax._with_fallback, used by FileHandler and MultipleTask."""
        if current_files:
            return self.handle_file(text, current_files)    # Halo's models read text, not attachments
        prompts = {"file_analysis": self.FILE_PROMPT, "voice": self.VOICE_PROMPT, "coding": self.CODING_PROMPT}
        return self._execute_query(
            text, system_prompt_override=prompts.get(task, self.TEXT_PROMPT), max_tokens=max_tokens, task=task)

    def quick_ask(self, prompt: str, history: bool = False, max_tokens: int = 1024) -> str:
        """A short AI call for a decision in between. The page does not see it."""
        helper = copy.copy(self)        # several of these can run at the same time
        helper.stream = None
        helper.own_server = None        # the normal Halo decides, so v2.2 only has the reply to write
        helper.user_context = ""
        helper.is_helper = True
        helper.chat_history = [{**m, "content": (m["content"] or "")[:600]} for m in (self.chat_history or [])[-2:] if history]
        reply = helper._execute_query(prompt, max_tokens=max_tokens, temperature=0.1)
        return "" if helper.failed else reply

    def _answer_or_search(self, text: str, search_on: bool = False, voice: bool = False,
                          final_task: str = "web_search", **query) -> str:
        """One AI call that either answers directly or asks for a web search (see search_router)."""
        prompt = self.tools.with_router(text, search_on)        # may pick a skill
        if self.tools.skill or self.tools.file:
            query["max_tokens"] = max(query.get("max_tokens", 0), self.SKILL_MAX_TOKENS)
        response = self._execute_query(prompt, **query)
        search_query = None if self.failed else self.tools.query(response, text, search_on)
        if not search_query:
            return response
        return self.handle_websearch(text, search_query=search_query, voice=voice, task=final_task)

    def handle_text(self, text: str) -> str:
        """Processes general conversational text queries."""
        try:
            return self._answer_or_search(text, system_prompt_override=self.TEXT_PROMPT, task="text_chat")
        except Exception as e:
            logger.error("Exception in Halo handle_text: %s", e)
            self.failed = True
            return "An error occurred while routing your text request."

    def handle_coding(self, text: str) -> str:
        """Processes technical programming and code generation queries."""
        try:
            # Keep higher generation limit for code files
            return self._answer_or_search(
                text, final_task="coding", system_prompt_override=self.CODING_PROMPT, max_tokens=2048, task="coding")
        except Exception as e:
            logger.error("Exception in Halo handle_coding: %s", e)
            return "An error occurred while routing your programming request."

    def handle_voice_chat(self, text: str, search_on: bool = False) -> str:
        """Processes casual queries; returns concise responses for Voice TTS."""
        try:
            # Voice needs highly concise and fast generation limits
            return self._answer_or_search(
                text, search_on, voice=True,
                system_prompt_override=self.VOICE_PROMPT, max_tokens=150, temperature=0.6, task="voice")
        except Exception as e:
            logger.error("Exception in Halo handle_voice_chat: %s", e)
            return "An error occurred in voice communication routing."

    def handle_voice_message(self, text: str) -> str:
        """Processes audio transcribed voice messages."""
        return self.handle_voice_chat(text)

    def handle_websearch(self, text: str, search_query: str = None, voice: bool = False, task: str = "web_search") -> str:
        """
        Answers from the web. Without `search_query` the user has the web search button on, and
        the first AI call decides whether this message needs the web at all.
        """
        try:
            if search_query is None:
                return self._answer_or_search(
                    text, search_on=True, system_prompt_override=self.TEXT_PROMPT, task="text_chat")

            def final(prompt):
                if voice:
                    return self._execute_query(
                        prompt, system_prompt_override=self.VOICE_PROMPT, max_tokens=150, temperature=0.6, task="voice")
                if task == "coding":
                    return self._execute_query(
                        prompt, system_prompt_override=self.CODING_PROMPT, max_tokens=2048, task="coding")
                if self.tools.skill or self.tools.file:     # the skill says how to answer, not the web search prompt
                    return self._execute_query(
                        prompt, system_prompt_override=self.TEXT_PROMPT, max_tokens=self.SKILL_MAX_TOKENS, task="text_chat")
                return self._execute_query(
                    prompt, system_prompt_override=self.WEB_SEARCH_PROMPT, temperature=0.3, task="web_search")

            return self.tools.answer(search_query, text, final)
        except Exception as e:
            logger.error("Exception in Halo handle_websearch: %s", e)
            self.failed = True
            return "An error occurred in web search synthesis routing."

    def handle_zeno_plus(self, text: str) -> str:
        """Processes premium float overlay extension queries."""
        try:
            return self._answer_or_search(text, system_prompt_override=self.ZENO_PROMPT, task="zeno_plus")
        except Exception as e:
            logger.error("Exception in Halo handle_zeno_plus: %s", e)
            return "An error occurred in Zeno Plus routing."

    def handle_zeno_eco(self, text: str) -> str:
        """Processes eco-friendly/light extension routing queries."""
        try:
            return self._answer_or_search(
                text, system_prompt_override=self.ZENO_PROMPT, max_tokens=512, task="zeno_eco")
        except Exception as e:
            logger.error("Exception in Halo handle_zeno_eco: %s", e)
            return "An error occurred in Zeno Eco routing."

    def handle_zeno_voice(self, text: str) -> str:
        """Processes browser extension voice controller actions."""
        try:
            # Like voice chat: one routing call, so a spoken question can use a connector or the web too
            return self._answer_or_search(
                text, voice=True, system_prompt_override=self.ZENO_PROMPT, max_tokens=150, temperature=0.6, task="zeno_voice")
        except Exception as e:
            logger.error("Exception in Halo handle_zeno_voice: %s", e)
            return "An error occurred in Zeno Voice routing."

    def handle_zeno_shadow(self, text: str) -> str:
        """Processes shadow analysis of text selections."""
        try:
            return self._execute_query(text, system_prompt_override=self.ZENO_PROMPT, max_tokens=1024, task="zeno_shadow")
        except Exception as e:
            logger.error("Exception in Halo handle_zeno_shadow: %s", e)
            return "An error occurred in selection shadow analysis routing."

    def handle_file(self, text: str, files_data: list) -> str:
        """Processes document uploads and structural file analysis queries."""
        try:
            if not files_data:
                return "No files were sent for analysis."

            import importlib, base64, tempfile, os

            missing_libs = []
            for lib, install_name in [('pdfplumber', 'pdfplumber'), ('docx', 'python-docx')]:
                if importlib.util.find_spec(lib) is None:
                    missing_libs.append(install_name)

            from backend.handle_file import FileHandler
            handler = FileHandler(ai_model=self)
            results = []
            temp_files_info = []
            SUPPORTED_EXTS = FileHandler.TYPES

            for file_obj in files_data:
                name     = file_obj.get('name', 'unknown_file')
                data_url = file_obj.get('dataUrl', '')

                if not data_url or "," not in data_url:
                    results.append(f"Could not read data for file: **{name}**")
                    continue

                ext = os.path.splitext(name)[1].lower()

                if ext not in SUPPORTED_EXTS:
                    results.append(f"**{name}** is not supported. Please upload a PDF, Word or TXT file, or a picture (JPG, PNG, WEBP, GIF).")
                    continue

                needs = {'.pdf': 'pdfplumber', '.docx': 'python-docx', '.doc': 'python-docx'}
                required = needs.get(ext)
                if required and required in missing_libs:
                    results.append(f"Cannot process **{name}**: `{required}` is not installed. Run: `pip install {required}`")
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
            logger.error("Exception in Halo handle_file: %s", e)
            return "An error occurred while routing your file analysis request."

    def handle_live_display(self, text: str) -> str:
        """Processes real-time display widget updates."""
        try:
            return self._execute_query(text, max_tokens=256, task="live_display")
        except Exception as e:
            logger.error("Exception in Halo handle_live_display: %s", e)
            return "An error occurred in display coordination routing."
