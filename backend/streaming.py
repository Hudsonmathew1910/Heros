"""
backend/streaming.py
--------------------
Shows a reply on the page while the AI is still writing it.

`stream_response` runs the normal chat view in a thread and sends its progress as one JSON object per line:
    {"type": "delta", "text": "..."}   more text
    {"type": "step", "step": {...}}    a skill or lookup that started or finished (see toolbox.py)
    {"type": "reset"}                  forget the text so far (that model failed, or a web search is needed first)
    {"type": "final", "code": 200, "data": {...}}   exactly what /api/chat would have returned
Empty lines only keep the connection open.
"""

import json
import logging
import queue
import re
import threading
import time

import requests
from django.db import connections
from django.http import StreamingHttpResponse

from backend.search_router import get_search_query

logger = logging.getLogger(__name__)

_SEARCH = "SEARCH_REQUIRED"
_MAKERS = ("@image", "@video", "@voice")

# Some models write "-" as a look-alike character (U+2010, U+2011). It breaks web addresses, commands and code when copied
# or clicked: hero-s-ai.alwaysdata.net became xn--herosai-806cb.alwaysdata.net.
_DASHES = str.maketrans("\u2010\u2011", "--")


def plain_dashes(text: str) -> str:
    return text.translate(_DASHES)


class ReplyStopped(Exception):
    """The user pressed stop, or another model is already answering."""


def _may_be_search_request(text: str) -> bool:
    """True while the start of a reply could still become a SEARCH_REQUIRED line, which is never shown."""
    bare = re.match(r"[^\w@]*(@\w*)(.?)", text, re.DOTALL)         # the same without the keyword, see search_router
    if bare:
        name = bare[1].lower()
        return name in _MAKERS if bare[2] else any(m.startswith(name) for m in _MAKERS)
    start = re.sub(r"^\W+", "", text).upper()[:len(_SEARCH)]
    return _SEARCH.startswith(start)


class ReplyStream:
    """
    One reply can take several model calls. A "round" is one question to the AI; in fast mode several
    models answer the same round at once, and the first that has text to show wins it.
    """

    def __init__(self, emit, stopped=lambda: False):
        self._emit = emit
        self._stopped = stopped
        self._lock = threading.RLock()
        self._round = 0
        self._owner = None
        self._shown = False

    def new_round(self) -> int:
        with self._lock:
            self._round += 1
            self._owner = None
            self._reset()
            return self._round

    def step(self, step: dict):
        """What Heros does before it can answer, e.g. looking up the weather."""
        if self._stopped():
            raise ReplyStopped()
        self._emit({"type": "step", "step": step})

    def attempt(self, round_id=None):
        attempt = Attempt(self, self._round if round_id is None else round_id)
        self._check(attempt)
        return attempt

    def _check(self, attempt):
        if attempt.round_id != self._round or self._owner not in (None, attempt) or self._stopped():
            raise ReplyStopped()

    def _claim(self, attempt, text=""):
        with self._lock:
            self._check(attempt)
            self._owner = attempt
            if text:
                self._shown = True
                self._emit({"type": "delta", "text": text})

    def _release(self, attempt):
        with self._lock:
            if self._owner is attempt:
                self._owner = None
                self._reset()

    def _reset(self):
        if self._shown:
            self._shown = False
            self._emit({"type": "reset"})


class Attempt:
    """One model writing a reply. Use as a context manager: an error takes its text back off the page."""

    def __init__(self, stream, round_id):
        self._stream = stream
        self.round_id = round_id
        self._text = ""
        self._open = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            self._stream._release(self)

    def add(self, piece: str):
        piece = plain_dashes(piece)
        self._text += piece
        if self._open:
            self._stream._claim(self, piece)
        elif _may_be_search_request(self._text):
            self._stream._check(self)
        else:
            self._open = True
            self._stream._claim(self, self._text)

    def finish(self) -> str | None:
        if not self._text:
            return None
        held = not self._open and not get_search_query(self._text)
        self._stream._claim(self, self._text if held else "")
        return self._text

    def read_openai(self, response, first_token_timeout: float) -> str | None:
        """Read a streamed OpenAI-style reply (Groq, OpenRouter, Gemini's OpenAI endpoint)."""
        started = time.time()
        with response:
            for line in response.iter_lines():
                # OpenRouter sends comment lines while a model is queued, so the socket timeout never fires
                if not self._text and time.time() - started > first_token_timeout:
                    raise requests.exceptions.Timeout("No text in time")
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    break
                event = json.loads(payload)
                if event.get("error"):
                    raise requests.exceptions.RequestException(str(event["error"]))
                choices = event.get("choices") or [{}]
                piece = (choices[0].get("delta") or {}).get("content")
                if piece:
                    self.add(piece)
        return self.finish()


def stream_response(request, view, stopped) -> StreamingHttpResponse:
    events = queue.Queue()
    request.reply_stream = ReplyStream(events.put, stopped)

    def work():
        # Runs to the end even if the page is closed, so the reply is still saved
        try:
            response = view(request)
            final = {"code": response.status_code, "data": json.loads(response.content)}
        except Exception:
            logger.exception("Streamed chat failed")
            final = {"code": 500, "data": {"status": "fail", "message": "Something went wrong. Please try again later."}}
        finally:
            connections.close_all()
        events.put({"type": "final", **final})

    threading.Thread(target=work, daemon=True).start()

    def lines():
        yield "\n"
        while True:
            try:
                event = events.get(timeout=10)
            except queue.Empty:
                yield "\n"
                continue
            yield json.dumps(event) + "\n"
            if event["type"] == "final":
                return

    response = StreamingHttpResponse(lines(), content_type="application/x-ndjson")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"       # nginx must not collect the reply before passing it on
    return response
