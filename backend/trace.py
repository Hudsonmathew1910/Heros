"""
backend/trace.py
----------------
Shows on the server console how one message becomes a reply, step by step, the same way for Baymax, Halo,
Zeno, Infinsight and Zuno:

    [a1b2] +0.31s  STEP 3: SENT TO AI (call 1) - answer directly, or ask for a tool
    [a1b2] +0.31s     call 1 | TRYING | Groq | openai/gpt-oss-20b | user key
    [a1b2] +0.72s     call 1 | FAILED | Groq | openai/gpt-oss-20b | 429 | 0.41s | Rate limit reached
    [a1b2] +1.92s     call 1 | WINNER | Gemini | gemini-3.5-flash-lite | 200 | 1.20s | 512 characters

[a1b2] is the request: with several users at once, lines of different requests mix. "+0.31s" is the time since it started.

What people write, search and upload is private: `private()` shows it only while DEBUG is on (your own computer).
Keys and the content of memories are never shown.

    @trace.traced("Zuno")               a view: header, then the result with the totals
    trace.step("READING", Files=2)       a numbered step with details
    trace.line("...")                   one line inside the current step
    call = trace.AiCall("final answer") then call.trying(...), and call.failed(error) or call.won(reply)
    pool.submit(trace.carry(fn), ...)   work in another thread that belongs to this request
"""

import json
import logging
import re
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from django.conf import settings

logger = logging.getLogger("hero_ai.trace")

# What an AI call is for
ROUTER = "answer directly, or ask for a tool"
FINAL = "write the final answer"
HELPER = "small question for the tools"

_current = ContextVar("heros_trace", default=None)
_purpose = ContextVar("heros_trace_purpose", default="")
_BAR = "=" * 78


def private(text, length=100) -> str:
    text = " ".join(str(text or "").split())
    if not text:
        return "(empty)"
    if not settings.DEBUG:
        return f"(hidden, {len(text)} characters)"
    return f'"{text[:length]}{"..." if len(text) > length else ""}"'


def size(count) -> str:
    return f"{count / 1048576:.1f} MB" if count >= 1048576 else f"{max(1, round(count / 1024))} KB"


def _rows(rows) -> list[str]:
    return [f"    {name.replace('_', ' '):<14}: {value}" for name, value in rows.items() if value not in (None, "")]


class Trace:
    def __init__(self, title=""):
        self.id = uuid.uuid4().hex[:4]
        self.started = time.monotonic()
        self.steps = self.calls = self.tried = self.failures = 0
        self.ai_seconds = self.tool_seconds = 0.0
        self.winner, self.tools, self.totals, self.ok = "", [], {}, None
        self._ended = False
        self.lock = threading.RLock()
        if title:
            self.write(_BAR, f" {title}  |  {time.strftime('%Y-%m-%d %H:%M:%S')}", _BAR, plain=True)

    def write(self, *lines, plain=False):
        """Lines that belong together are written at once, so another request cannot get between them."""
        if self._ended:
            return          # e.g. a slower model in fast mode, after the reply is out
        tag = f"[{self.id}] "
        clock = "" if plain else f"+{time.monotonic() - self.started:.2f}s "
        text = "\n".join(tag + (clock if i == 0 else " " * len(clock)) + line for i, line in enumerate(lines))
        logger.info("%s", text.encode("ascii", "replace").decode())      # a Windows console fails on other letters

    def step(self, title, rows):
        with self.lock:
            self.steps += 1
            self.write(f" STEP {self.steps}: {title}", *_rows(rows))

    def end(self, outcome, rows):
        with self.lock:
            if self._ended:
                return
            total = time.monotonic() - self.started
            self.write(f" RESULT: {outcome}", *_rows({
                **rows,
                "Total time": f"{total:.2f}s",
                "AI calls": f"{self.calls} ({self.ai_seconds:.2f}s)" if self.calls else "none",
                "Models tried": f"{self.tried} ({self.failures} failed)" if self.tried else None,
                "Winner model": self.winner,
                "Tools used": f"{', '.join(self.tools)} ({self.tool_seconds:.2f}s)" if self.tools else "none",
                **self.totals,
            }))
            self.write(_BAR, plain=True)
            self._ended = True


# ── The request this code runs for ───────────────────────────────────────────

def current() -> Trace:
    """Work outside a request (a title, a script) gets a trace of its own, so nothing is lost."""
    return _current.get() or Trace()


@contextmanager
def request(title):
    trace = Trace(title)
    before = _current.get()
    _current.set(trace)
    try:
        yield trace
    finally:
        _current.set(before)


def carry(fn, purpose=""):
    """`fn` for another thread, still part of this request. `purpose` names the AI calls it makes."""
    trace = _current.get()

    @wraps(fn)
    def run(*args, **kwargs):
        before = _current.get(), _purpose.get()
        _current.set(trace)
        _purpose.set(purpose)
        try:
            return fn(*args, **kwargs)
        finally:
            _current.set(before[0])
            _purpose.set(before[1])
    return run


def step(title, **rows):
    current().step(title, rows)


def received(model, task, **rows):
    """The first step of every request."""
    current().step("USER SENT A REQUEST", {"Assistant": f"{model} | Task: {task}", **rows})


def line(text):
    current().write("    " + text)


def total(ok=None, **rows):
    """Something for the result at the end. `ok` says whether the AI really answered."""
    trace = current()
    trace.totals.update(rows)
    if ok is not None:
        trace.ok = ok


def tool_done(name, seconds):
    trace = current()
    with trace.lock:
        trace.tools.append(name)
        trace.tool_seconds += seconds


def traced(title):
    """For a view that returns JSON. `title` is a text, or makes one from the request."""
    def decorator(view):
        @wraps(view)
        def run(req, *args, **kwargs):
            with request(title(req) if callable(title) else title) as trace:
                try:
                    response = view(req, *args, **kwargs)
                except Exception as e:
                    trace.end(f"ERROR ({type(e).__name__})", {})
                    raise
                trace.end(*_outcome(trace, response))
                return response
        return run
    return decorator


def _outcome(trace, response):
    try:
        data = json.loads(response.content)
    except (ValueError, AttributeError):
        data = {}
    data = data if isinstance(data, dict) else {}
    reply, rows = str(data.get("reply") or ""), {"Status code": response.status_code}
    if response.status_code >= 400 or data.get("status") == "fail":
        return "FAILED", {**rows, "Reason": short(data.get("error") or data.get("message") or "")}
    if reply:
        rows["Reply"] = f"{len(reply):,} characters"
    if trace.ok is False:
        return "FAILED - no real answer", rows
    if reply and not trace.calls:
        return "ANSWERED WITHOUT AI", {**rows, "Reason": private(reply)}
    return "SUCCESS", rows


# ── AI calls ─────────────────────────────────────────────────────────────────

def short(error, length=170) -> str:
    """The useful part of a provider's error, on one line."""
    text = str(error)
    found = re.search(r"""["']message["']\s*:\s*["'](.+?)["']\s*[,}]""", text, re.DOTALL)
    text = " ".join((found.group(1) if found else text).split())
    text = re.sub(r" for url .*|\s*\(Request ID.*", "", text)
    text = re.sub(r"\b(?:org|sk|gsk|hf)[_-][\w-]{6,}|\bAIza[\w-]+", "***", text)
    return text[:length] + ("..." if len(text) > length else "")


def status_code(error):
    for holder in (error, getattr(error, "response", None)):
        for name in ("status_code", "code"):
            code = getattr(holder, name, None)
            if isinstance(code, int):
                return code
    found = re.search(r"\b[45]\d\d\b", str(error)[:60])
    return found.group() if found else "no status"


class AiCall:
    """One question to the AI. Several models may be tried for it; in fast mode several at the same time."""

    def __init__(self, purpose, helper=False, **rows):
        """`helper`: a small question in between, whose winner did not write the reply."""
        self.trace, self.helper, self._won = current(), helper, False
        self._began = time.monotonic()
        self._attempt = threading.local()
        with self.trace.lock:
            self.trace.calls += 1
            self.number = self.trace.calls
            self.trace.step(f"SENT TO AI (call {self.number}) - {_purpose.get() or purpose}", rows)

    def _write(self, state, *parts):
        self.trace.write(f"    call {self.number} | {state} | " + " | ".join(str(p) for p in parts if p not in (None, "")))

    def _seconds(self):
        return f"{time.monotonic() - self._attempt.began:.2f}s"

    def trying(self, provider, model, key=""):
        self._attempt.what, self._attempt.began = (provider, model), time.monotonic()
        with self.trace.lock:
            if self._won:
                return
            self.trace.tried += 1
            self._write("TRYING", provider, model, key)

    def failed(self, error, code=None):
        with self.trace.lock:
            if self._won:           # only a slower model in fast mode
                return
            self.trace.failures += 1
            self._write("FAILED", *self._attempt.what, code or status_code(error), self._seconds(), short(error))

    def won(self, reply):
        with self.trace.lock:
            if self._won:
                return
            self._write("WINNER", *self._attempt.what, 200, self._seconds(), f"{len(str(reply)):,} characters")
            self._won = True
            self.trace.ai_seconds += time.monotonic() - self._began
            if not self.helper:
                self.trace.winner = " | ".join(self._attempt.what)

    def gave_up(self):
        with self.trace.lock:
            self.trace.ai_seconds += time.monotonic() - self._began
            self._write("NO ANSWER", "no model answered")
