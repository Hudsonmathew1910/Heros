"""Regression tests: search routing, Halo backup, text cleaning, API keys, voice and chat endpoints."""
import json
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase, override_settings

from backend.encryption import decrypt_api_key, encrypt_api_key
from backend.halo import Halo
from backend.hero_model import Baymax
from backend.models import Api, Chat, ChatSession, ExternalProviderKeys, User
from backend.Nlp import preprocess, resolve_mode
from backend.search_router import get_search_query
from backend.usage_tracker import get_halo_usage

SEARCH = "backend.models_task.web_search.perform_web_search"


class SearchRouterTests(SimpleTestCase):
    def test_reads_only_a_real_search_request(self):
        self.assertEqual(get_search_query("SEARCH_REQUIRED: [ipl final score]"), "ipl final score")
        self.assertIsNone(get_search_query("Use the SEARCH_REQUIRED: marker"))
        self.assertIsNone(get_search_query(None))

    def test_search_button_does_not_search_normal_messages(self):
        baymax = Baymax(gemini_key="k")
        with patch.object(baymax, "_with_fallback", return_value="Recursion is...") as ai, patch(SEARCH) as web:
            self.assertEqual(baymax.handle_websearch("what is recursion"), "Recursion is...")
        web.assert_not_called()
        self.assertEqual(ai.call_count, 1)

    def test_search_button_searches_when_the_model_asks(self):
        baymax = Baymax(gemini_key="k")
        with patch.object(baymax, "_with_fallback", side_effect=["SEARCH_REQUIRED: gold price", "It is X"]), \
                patch(SEARCH, return_value="evidence") as web:
            self.assertEqual(baymax.handle_websearch("gold price?"), "It is X")
        web.assert_called_once_with("gold price")

    def test_explicit_request_always_searches(self):
        baymax = Baymax(gemini_key="k")
        with patch.object(baymax, "_with_fallback", side_effect=["No idea", "Found"]), \
                patch(SEARCH, return_value="evidence") as web:
            self.assertEqual(baymax.handle_websearch("search for django 6"), "Found")
        web.assert_called_once()

    def test_voice_uses_the_voice_prompt(self):
        self.assertIn("interacting via voice", Baymax(gemini_key="k")._build_system_prompt("voice"))


class NlpTests(SimpleTestCase):
    def test_code_and_symbols_survive(self):
        for text in ("```python\ndef f():\n    return 1\n```", "def f():\n    return x...", "-5 + 3", "__init__"):
            self.assertEqual(preprocess(text)["clean_text"], text)

    def test_modes(self):
        self.assertEqual(resolve_mode(preprocess("hi, explain photosynthesis"), "text"), "text")
        self.assertEqual(resolve_mode(preprocess("hi"), "voice_search"), "voice_search")


class HaloBackupTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def _halo(self, **kwargs):
        halo = Halo(hf_key="hf_test", **kwargs)
        error = __import__("huggingface_hub").errors.HfHubHTTPError("no credit", response=MagicMock(status_code=402))
        halo.clients = [MagicMock(token="hf_test")]
        halo.clients[0].chat_completion.side_effect = error
        return halo

    def test_uses_backup_when_credits_are_gone(self):
        halo = self._halo(backup_keys=[("groq", "key")])
        ok = MagicMock(status_code=200)
        ok.json.return_value = {"choices": [{"message": {"content": "Hello!"}}]}
        with patch("backend.halo.requests.post", return_value=ok):
            self.assertEqual(halo.handle_text("hi"), "Hello!")
            self.assertEqual(halo.handle_text("hi"), "Hello!")
        self.assertFalse(halo.failed)
        self.assertEqual(halo.clients[0].chat_completion.call_count, 1)    # the empty token is paused

    def test_explains_when_nothing_can_answer(self):
        halo = self._halo()
        self.assertIn("credits are used up", halo.handle_text("hi"))
        self.assertTrue(halo.failed)

    def test_search_and_files_work(self):
        halo = self._halo()
        with patch.object(halo, "_call_inference_api", side_effect=["SEARCH_REQUIRED: x", "answer"]), \
                patch(SEARCH, return_value="evidence"):
            self.assertEqual(halo.handle_websearch("news about x"), "answer")
        with patch.object(halo, "_call_inference_api", return_value="summary") as api:
            files = [{"name": "a.txt", "dataUrl": "data:text/plain;base64,aGVsbG8gPCB3b3JsZA=="}]
            self.assertEqual(halo.handle_file("summarise", files), "summary")
        self.assertIn("hello < world", api.call_args.args[0][-1]["content"])


class InlineExecutor:
    """Runs the chat endpoint's parallel lookups in the test's own thread (SQLite allows one connection)."""

    def __init__(self, *args, **kwargs): pass

    def __enter__(self): return self

    def __exit__(self, *args): pass

    def submit(self, fn, *args):
        result = getattr(fn, "__wrapped__", fn)(*args)
        return MagicMock(result=lambda timeout=None: result)


@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@override_settings(RATELIMIT_ENABLE=False)
class ViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create(name="T", email="t@example.com", password_hash="x")
        session = self.client.session
        session["user_id"] = str(self.user.user_id)
        session.save()

    def post(self, url, body):
        return self.client.post(url, json.dumps(body), content_type="application/json")

    def test_blank_key_fields_keep_saved_keys(self):
        Api.objects.create(user=self.user, model_name="Groq", api_key_encrypted=encrypt_api_key("old-groq"))
        r = self.post("/api/keys/save", {"gemini": "new-gemini", "groq": "", "huggingface": "", "openrouter": None})
        self.assertEqual(r.status_code, 200)
        saved = {a.model_name: decrypt_api_key(a.api_key_encrypted) for a in Api.objects.filter(user=self.user)}
        self.assertEqual(saved, {"Groq": "old-groq", "Gemini": "new-gemini"})
        platform = ExternalProviderKeys.objects.get(user=self.user)
        self.assertEqual(decrypt_api_key(platform.gemini_key), "new-gemini")

    def test_speech_falls_back_to_google(self):
        with patch("backend.media_router._edge", side_effect=Exception("403")), patch("gtts.gTTS") as gtts, \
                patch("backend.llm_registry.media_models", return_value=[("edge", ""), ("google", "")]):
            gtts.return_value.write_to_fp.side_effect = lambda fp: fp.write(b"mp3")
            r = self.post("/api/tts", {"text": "hello"})
        self.assertEqual((r.status_code, r["Content-Type"], r.content), (200, "audio/mpeg", b"mp3"))

    def test_failed_halo_answer_is_free(self):
        with patch("backend.halo.Halo.handle_text", autospec=True) as handler, \
                patch.dict("os.environ", {"HF_TOKEN_1": "hf_x"}):
            def fail(halo, text):
                halo.failed = True
                return "unavailable"
            handler.side_effect = fail
            self.post("/api/chat", {"message": "tell me a joke", "model": "Halo", "mode": "text", "temporary_chat": True})
            self.assertEqual(get_halo_usage(f"user_{self.user.user_id}"), 0)
            handler.side_effect = lambda halo, text: "ha"
            self.post("/api/chat", {"message": "tell me a joke", "model": "Halo", "mode": "text", "temporary_chat": True})
            self.assertEqual(get_halo_usage(f"user_{self.user.user_id}"), 1)
        self.assertFalse(ChatSession.objects.exists())       # temporary chats leave no row

    def test_bad_input_is_not_a_server_error(self):
        with patch("backend.hero_model.Baymax.handle_text", return_value="ok"):
            self.assertEqual(self.post("/api/chat", {"message": None}).status_code, 400)
            self.assertEqual(self.post("/api/chat", ["x"]).status_code, 400)
            r = self.post("/api/chat", {"message": "tell me a joke", "session_id": "not-a-uuid", "send_history": None})
        self.assertEqual(r.json()["reply"], "ok")

    def test_google_login_needs_matching_state(self):
        with patch("backend.views.requests.post") as token:
            self.client.get("/auth/google?next=https://evil.example/")
            self.client.get("/auth/google/callback?code=abc&state=wrong")
        token.assert_not_called()
        self.assertEqual(self.client.session["oauth_next"], "/")

    def chat(self, reply, message, **body):
        """Send a message; returns (response, the history the AI was given)."""
        seen = []

        def answer(baymax, text):
            seen.extend(baymax.chat_history)
            baymax.failed = reply is None
            return reply or "All models are busy"
        with patch("backend.hero_model.Baymax.handle_text", autospec=True, side_effect=answer):
            r = self.post("/api/chat", {"message": message, "mode": "text", **body}).json()
        return r, [m["content"] for m in seen]

    def saved(self):
        return [(c.input_text, c.output_text) for c in Chat.objects.order_by("timestamp")]

    def test_edit_replaces_the_last_message(self):
        first, _ = self.chat("a1", "tell me a joke")
        sid = first["session_id"]
        before = [{"role": "user", "content": "tell me a joke"}, {"role": "assistant", "content": "a1"}]
        second, _ = self.chat("a2", "tell me a story", session_id=sid, send_history=before)
        _, seen = self.chat("a3", "tell me a poem", session_id=sid, send_history=before,
                            edit_message_id=second["message_id"])
        self.assertEqual(seen, ["tell me a joke", "a1"])
        self.assertEqual(self.saved(), [("tell me a joke", "a1"), ("tell me a poem", "a3")])
        # The server's own copy of the history forgot the old message too
        _, seen = self.chat("a4", "tell me a riddle", session_id=sid)
        self.assertEqual(seen, ["tell me a joke", "a1", "tell me a poem", "a3"])
        shown = self.client.get(f"/api/chat/history/{sid}").json()["messages"]
        self.assertEqual(shown[2]["id"], second["message_id"])

    def test_edit_of_the_first_message(self):
        first, _ = self.chat("a1", "tell me a joke")
        edit = dict(session_id=first["session_id"], send_history=[], edit_message_id=first["message_id"])
        _, seen = self.chat("a2", "tell me a poem", **edit)
        self.assertEqual((seen, self.saved()), ([], [("tell me a poem", "a2")]))
        self.assertEqual(ChatSession.objects.get().title, "tell me a poem")
        self.post(f"/api/chat/history/{first['session_id']}/rename", {"title": "My chat"})
        self.chat("a3", "tell me a story", **edit)
        self.assertEqual(ChatSession.objects.get().title, "My chat")

    def test_failed_edit_keeps_the_saved_answer(self):
        first, _ = self.chat("a1", "tell me a joke")
        r, _ = self.chat(None, "tell me a poem", session_id=first["session_id"], edit_message_id=first["message_id"])
        self.assertIsNone(r["message_id"])
        self.assertEqual(self.saved(), [("tell me a joke", "a1")])

    def test_failed_baymax_answer_is_flagged(self):
        first, _ = self.chat("a1", "tell me a joke")
        for fast in (False, True):
            with patch("backend.hero_model.Baymax._call", side_effect=Exception("down")):
                r = self.post("/api/chat", {"message": "tell me a poem", "mode": "text", "is_fast": fast,
                                            "session_id": first["session_id"], "edit_message_id": first["message_id"]})
            self.assertIn("failed", r.json()["reply"])
            self.assertEqual(self.saved(), [("tell me a joke", "a1")])

    def test_edit_cannot_touch_another_users_message(self):
        other = User.objects.create(name="O", email="o@example.com", password_hash="x")
        session = ChatSession.objects.create(user=other, title="private")
        theirs = Chat.objects.create(user=other, session=session, task_type="text", model_used="m",
                                     input_text="secret", output_text="reply")
        _, seen = self.chat("a1", "tell me a joke", session_id=str(session.session_id),
                            edit_message_id=str(theirs.history_id))
        self.assertEqual(seen, [])
        theirs.refresh_from_db()
        self.assertEqual((theirs.input_text, theirs.output_text), ("secret", "reply"))

    def test_rename_and_pin(self):
        mine = ChatSession.objects.create(user=self.user, title="old")
        Chat.objects.create(user=self.user, session=mine, task_type="text", model_used="m", input_text="q", output_text="a")
        url = f"/api/chat/history/{mine.session_id}"
        self.assertEqual(self.post(url + "/rename", {"title": "  New   name "}).status_code, 200)
        self.assertEqual(self.post(url + "/pin", {"pinned": True}).status_code, 200)
        row = self.client.get("/api/chat/history").json()["chats"][0]
        self.assertEqual((row["preview"], row["is_pinned"]), ("New name", True))
        changed = ChatSession.objects.get()
        self.assertEqual(changed.updated_at, mine.updated_at)
        for bad in ("   ", 5, None):
            self.assertEqual(self.post(url + "/rename", {"title": bad}).status_code, 400)
        other = User.objects.create(name="O", email="o@example.com", password_hash="x")
        theirs = ChatSession.objects.create(user=other, title="private")
        for action, body in (("rename", {"title": "x"}), ("pin", {"pinned": True})):
            self.assertEqual(self.post(f"/api/chat/history/{theirs.session_id}/{action}", body).status_code, 404)


class ZenoConnectorTests(SimpleTestCase):
    """Every Zeno chat mode goes through the router, so it can use a connector (typed with @ or picked by the AI)."""

    def test_zeno_modes_use_the_router(self):
        halo = Halo.__new__(Halo)
        for handler in ("handle_zeno_eco", "handle_zeno_plus", "handle_zeno_voice"):
            with patch.object(Halo, "_answer_or_search", return_value="ok", create=True) as route:
                self.assertEqual(getattr(halo, handler)("weather in Goa?"), "ok")
            route.assert_called_once()


class ZenoToolsViewTests(TestCase):
    """Zeno's text modes get skills and read attached files like Heros; the file maker works for the extension."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create(name="Z", email="z@example.com", password_hash="x")
        session = self.client.session
        session["user_id"] = str(self.user.user_id)
        session.save()

    def post(self, body):
        return self.client.post("/api/chat", json.dumps({"model": "Baymax", "temporary_chat": True, **body}),
                                content_type="application/json")

    def test_a_file_in_zeno_is_read_by_the_file_handler(self):
        import base64
        url = "data:text/plain;base64," + base64.b64encode(b"Q3 revenue was 42").decode()
        with patch("backend.multiple_task.MultipleTask.handle_file", autospec=True, return_value="read it") as read, \
             patch("backend.hero_model.Baymax.handle_zeno_eco", return_value="no file"):
            r = self.post({"message": "what was the revenue?", "mode": "zeno_eco",
                           "files": [{"name": "r.txt", "type": "text/plain", "dataUrl": url}]})
        self.assertEqual(r.json()["reply"], "read it")
        self.assertEqual(read.call_args.args[2][0]["name"], "r.txt")

    def test_zeno_text_modes_get_the_skills(self):
        seen = {}

        def answer(baymax, text):
            seen["skills"], seen["skill"] = baymax.tools._skills, baymax.tools.skill
            return "ok"
        with patch("backend.hero_model.Baymax.handle_zeno_eco", autospec=True, side_effect=answer):
            self.post({"message": "/summarize the meeting went well and we ship friday", "mode": "zeno_eco"})
        self.assertIn("summarize", seen["skills"])
        self.assertEqual(seen["skill"].name, "summarize")

    def test_the_extension_can_make_a_file_without_a_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        r = client.post("/api/files/make", json.dumps({"name": "notes.md", "content": "# Hi"}), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r["Content-Disposition"].startswith("attachment"))


class ChatPageUrlTests(SimpleTestCase):
    """Each chat has its own address; it serves the home page, whose script opens the chat."""

    def test_chat_address_serves_home_page(self):
        res = self.client.get('/chat/3f2b8c1e-4d5a-4b6c-9e7f-0a1b2c3d4e5f')
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'home.html')

    def test_bad_chat_address_is_not_found(self):
        res = self.client.get('/chat/not-a-chat')
        self.assertEqual(res.status_code, 404)
