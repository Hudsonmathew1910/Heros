"""Replies shown while they are written (backend/streaming.py)."""
import json
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from backend.hero_model import Baymax, ProviderError
from backend.models import Chat, User
from backend.streaming import ReplyStopped, ReplyStream
from backend.test_chat_fixes import InlineExecutor


class InlineThread:
    def __init__(self, target, daemon=None): self.start = target


def sse(*events):
    """A streamed provider response."""
    lines = [b": OPENROUTER PROCESSING", b""]
    for e in events:
        lines.append(b"data: " + json.dumps(e if isinstance(e, dict) else {"choices": [{"delta": {"content": e}}]}).encode())
    response = MagicMock(status_code=200)
    response.iter_lines.return_value = lines + [b"data: [DONE]"]
    return response


class ReplyStreamTests(SimpleTestCase):
    def setUp(self):
        self.events = []
        self.stream = ReplyStream(lambda e: self.events.append(e.get("text", "RESET")))
        self.stream.new_round()

    def test_search_request_is_never_shown(self):
        with self.stream.attempt() as a:
            for piece in ("SEA", "RCH_", "REQUIRED: gold", " price"):
                a.add(piece)
            self.assertEqual(a.finish(), "SEARCH_REQUIRED: gold price")
        self.assertEqual(self.events, [])

    def test_look_alike_dashes_become_normal_ones(self):
        with self.stream.attempt() as a:
            a.add("See https://hero\u2010s")
            a.add("\u2011ai.alwaysdata.net")
            self.assertEqual(a.finish(), "See https://hero-s-ai.alwaysdata.net")
        self.assertEqual("".join(self.events), "See https://hero-s-ai.alwaysdata.net")

    def test_a_maker_without_the_keyword_is_not_shown_either(self):
        with self.stream.attempt() as a:
            for piece in ("@vo", "ice Hello", " there.\n\nBye."):
                a.add(piece)
            a.finish()
        self.assertEqual(self.events, [])
        self.stream.new_round()
        with self.stream.attempt() as a:
            a.add("@sam")
            a.add(" hi")
            a.finish()
        self.assertEqual("".join(self.events), "@sam hi")

    def test_normal_text_is_shown_at_once(self):
        with self.stream.attempt() as a:
            a.add("Se")
            self.assertEqual(self.events, [])        # could still become SEARCH_REQUIRED
            a.add("ven")
            a.add(" days")
            a.finish()
        self.assertEqual(self.events, ["Seven", " days"])

    def test_text_of_a_broken_model_is_taken_back(self):
        with self.assertRaises(ValueError), self.stream.attempt() as a:
            a.add("Hello")
            raise ValueError
        with self.stream.attempt() as b:
            b.add("Good day")
            b.finish()
        self.assertEqual(self.events, ["Hello", "RESET", "Good day"])

    def test_only_one_model_of_a_round_is_shown(self):
        first, second = self.stream.attempt(), self.stream.attempt()
        first.add("Hello")
        with self.assertRaises(ReplyStopped):
            second.add("Good day")
        self.stream.new_round()                      # e.g. after a web search
        with self.assertRaises(ReplyStopped):
            first.add(" there")
        self.assertEqual(self.events, ["Hello", "RESET"])


class BaymaxStreamTests(SimpleTestCase):
    def ask(self, *responses, fast=False):
        events = []
        baymax = Baymax(groq_key="k", chat_history=[], is_fast=fast)
        baymax.stream = ReplyStream(lambda e: events.append(e.get("text", "RESET")))
        with patch("requests.post", side_effect=list(responses)), \
                patch.object(Baymax, "_call_gemini", side_effect=ProviderError("down")), \
                patch.object(Baymax, "_call_openrouter", side_effect=ProviderError("down")), \
                patch("backend.models_task.web_search.perform_web_search", return_value="gold is 100"):
            return baymax.handle_text("what is the gold price"), events

    def test_streams_and_falls_back(self):
        for fast in (False, True):
            reply, events = self.ask(sse("Gold", " is up"), fast=fast)
            self.assertEqual((reply, events), ("Gold is up", ["Gold", " is up"]))

    @override_settings(GROQ_API_KEY="env-key")
    def test_error_in_the_middle(self):
        reply, events = self.ask(sse("Gold", {"error": {"message": "overloaded"}}), sse("Silver"))
        self.assertEqual((reply, events), ("Silver", ["Gold", "RESET", "Silver"]))

    def test_answer_after_a_web_search(self):
        reply, events = self.ask(sse("SEARCH_REQUIRED: ", "gold price"), sse("It is", " 100"))
        self.assertEqual((reply, events), ("It is 100", ["It is", " 100"]))


@patch("backend.streaming.connections", MagicMock())
@patch("backend.streaming.threading.Thread", InlineThread)
@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@override_settings(RATELIMIT_ENABLE=False)
class ChatStreamViewTests(TestCase):
    def send(self, *responses, **body):
        with patch("requests.post", side_effect=list(responses)), \
                patch.object(Baymax, "_call_gemini", side_effect=ProviderError("down")), \
                patch.object(Baymax, "_call_openrouter", side_effect=ProviderError("down")):
            r = self.client.post("/api/chat/stream", json.dumps({"message": "tell me a joke", "mode": "text", **body}),
                                 content_type="application/json")
            return [json.loads(line) for line in b"".join(r.streaming_content).splitlines() if line]

    def login(self):
        cache.clear()
        user = User.objects.create(name="T", email="t@example.com", password_hash="x")
        session = self.client.session
        session["user_id"] = str(user.user_id)
        session.save()
        cache.set(f"api_keys_{user.user_id}", {"Gemini": None, "OpenRouter": None, "Groq": "k"})

    def test_reply_is_streamed_and_saved(self):
        self.login()
        *deltas, final = self.send(sse("Knock", " knock"))
        self.assertEqual([d["text"] for d in deltas], ["Knock", " knock"])
        self.assertEqual((final["code"], final["data"]["reply"]), (200, "Knock knock"))
        self.assertEqual(Chat.objects.get().output_text, "Knock knock")

    def test_stopped_reply_is_not_saved(self):
        self.login()
        cache.set("abort_r1", True)
        *deltas, _ = self.send(sse("Knock", " knock"), req_id="r1")
        self.assertEqual((deltas, Chat.objects.count()), ([], 0))

    def test_bad_request(self):
        self.login()
        final, = self.send(message="")
        self.assertEqual((final["code"], final["data"]["status"]), (400, "fail"))
