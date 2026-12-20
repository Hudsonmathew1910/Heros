"""The step-by-step output on the server console (backend/trace.py)."""
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.http import JsonResponse
from django.test import Client, SimpleTestCase, TestCase, override_settings

from backend import trace
from backend.hero_model import Baymax, ModelError
from backend.models import User


class TraceTests(SimpleTestCase):
    def output(self, work, title="TEST"):
        with self.assertLogs("hero_ai.trace", "INFO") as logs:
            with trace.request(title) as tracing:
                work()
                tracing.end("SUCCESS", {})
        return "\n".join(r.getMessage() for r in logs.records)

    def test_each_model_and_the_winner_are_shown(self):
        def answer(self, model, *args, **kwargs):
            if model == "a":
                raise ModelError('Groq Model Busy 429: {"error":{"message":"Rate limit in organization `org_01abcdefgh`"}}', wait=1)
            return "hello"

        def work():
            cache.clear()
            baymax = Baymax(groq_key="gsk_secretsecret")
            baymax.gemini_key, baymax.gemini_keys = None, []       # the server's own key, when .env has one
            baymax.models["fallback_with_groq"] = ["a", "b"]
            with patch.object(Baymax, "_call", answer):
                baymax._with_fallback("a", "hi", 100)
        text = self.output(work)
        self.assertRegex(text, r"call 1 \| TRYING \| groq \| a \| user key")
        self.assertRegex(text, r"call 1 \| FAILED \| groq \| a \| 429 \| [\d.]+s \| Rate limit in organization `\*\*\*`")
        self.assertRegex(text, r"call 1 \| WINNER \| groq \| b \| 200 \| [\d.]+s \| 5 characters")
        self.assertRegex(text, r"Winner model +: groq \| b")
        self.assertNotIn("secret", text)

    def test_whose_key(self):
        with patch.dict("os.environ", {"Gemini_K1": "server"}):
            self.assertEqual(Baymax(groq_key="g")._whose_key("gemini", "USER"), "server key")
            self.assertEqual(Baymax(groq_key="g")._whose_key("groq", "USER"), "user key")
            self.assertEqual(Baymax(gemini_key="g")._whose_key("gemini", "USER"), "user key")

    def test_work_in_other_threads_belongs_to_the_request(self):
        def work():
            with ThreadPoolExecutor(1) as pool:
                pool.submit(trace.carry(lambda: trace.line("from a thread"))).result()
                pool.submit(lambda: self.assertIsNone(trace._current.get())).result()
        text = self.output(work)
        self.assertIn("from a thread", text)
        self.assertEqual(len({line[:6] for line in text.splitlines()}), 1)

    def test_a_helper_question_is_not_the_winner(self):
        def work():
            for helper, model in ((False, "main"), (True, "small")):
                call = trace.AiCall("x", helper=helper)
                call.trying("groq", model)
                call.won("ok")
        self.assertRegex(self.output(work), r"Winner model +: groq \| main")

    def test_private_text_is_only_shown_in_debug(self):
        with override_settings(DEBUG=False):
            self.assertEqual(trace.private("my secret"), "(hidden, 9 characters)")
        with override_settings(DEBUG=True):
            self.assertEqual(trace.private("my secret"), '"my secret"')

    def test_nothing_is_written_after_the_result(self):
        with self.assertLogs("hero_ai.trace", "INFO") as logs:
            tracing = trace.Trace("T")
            tracing.end("SUCCESS", {})
            count = len(logs.records)
            tracing.write("late")
        self.assertEqual(len(logs.records), count)

    def test_failed_view(self):
        view = trace.traced("ZUNO")(lambda request: JsonResponse({"error": "All models failed"}, status=500))
        with self.assertLogs("hero_ai.trace", "INFO") as logs:
            view(SimpleNamespace())
        text = "\n".join(logs.output)
        self.assertIn("RESULT: FAILED", text)
        self.assertIn("All models failed", text)


class ChatTraceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(HTTP_HOST="localhost")
        user = User.objects.create(name="T", email="trace@example.com")
        session = self.client.session
        session["user_id"] = str(user.user_id)
        session.save()

    def chat(self, **body):
        with self.assertLogs("hero_ai.trace", "INFO") as logs, patch.object(Baymax, "_call", return_value="hello"):
            self.client.post("/api/chat", json.dumps({
                "message": "tell me a private thing", "mode": "text", "temporary_chat": True, **body}), content_type="application/json")
        return "\n".join(r.getMessage() for r in logs.records)

    @override_settings(DEBUG=False, GROQ_API_KEY="x")
    def test_a_message_from_start_to_reply(self):
        text = self.chat()
        order = ["HEROS CHAT - Baymax", "USER SENT A REQUEST", "Assistant     : Baymax | Task: text", "PREPROCESSING",
                 "SENT TO AI (call 1)", "TRYING", "WINNER", "AI ANSWERED DIRECTLY", "RESULT: SUCCESS", "Total time",
                 "Chat saved    : no, temporary chat"]
        places = [text.find(part) for part in order]
        self.assertNotIn(-1, places)
        self.assertEqual(places, sorted(places))
        self.assertNotIn("private thing", text)

    @override_settings(GROQ_API_KEY="x")
    def test_only_what_matters_is_shown(self):
        text = self.chat(temporary_chat=False)
        for part in ("From ", "Files", "Turned on", "Task changed", "Typed by user", "Message", "Intent", "Prompt"):
            self.assertNotIn(f"    {part}", text)
        self.assertIn("Turned on     : temporary chat", self.chat())
        self.client.logout()
        self.assertIn("guest, not logged in", self.chat())

    @override_settings(GROQ_API_KEY="x")
    def test_what_was_not_used_is_shown(self):
        text = self.chat(message="/explain /compare /quiz /proofread atoms", is_fast=True, mode="websearch")
        self.assertIn("Not used      : /proofread (only 3 skills per message)", text)
        self.assertIn("Fast mode     : not used with web search", text)

    @override_settings(GROQ_API_KEY="x")
    def test_a_skill_that_was_left_out_is_told_in_the_reply(self):
        with patch.object(Baymax, "_call", return_value="hello"):
            reply = self.client.post("/api/chat", json.dumps({
                "message": "/explain /compare /quiz /proofread atoms", "mode": "text", "temporary_chat": True}),
                content_type="application/json").json()["reply"]
        self.assertTrue(reply.startswith("hello"))
        self.assertIn("did not use: /proofread.", reply)

    @override_settings(GROQ_API_KEY="x")
    def test_the_ai_or_the_user_picks_the_tool(self):
        with patch("backend.toolbox.Toolbox._look_up", return_value="sunny"):
            with patch.object(Baymax, "handle_text", lambda b, t: b.tools.answer(
                    b.tools.query("SEARCH_REQUIRED: @weather Goa", t), t, lambda p: "ok")):
                self.assertRegex(self.chat(), r"AI ASKED FOR A TOOL\n.*Weather \(connector\)")
            with patch.object(Baymax, "handle_text", lambda b, t: b.tools.answer(b.tools.query("hi", t), t, lambda p: "ok")):
                text = self.chat(message="@weather Goa")
                self.assertIn("TOOL TYPED BY THE USER", text)
                self.assertIn("Typed by user : @weather", text)

    @override_settings(GROQ_API_KEY="x")
    def test_zeno_has_its_own_title(self):
        self.assertIn("ZENO  |", self.chat(mode="zeno_eco"))
