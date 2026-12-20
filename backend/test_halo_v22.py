"""Halo v2.2: our own model on our own server, next to the normal Halo."""
import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, TestCase

from backend import llm_registry
from backend.models import User


class FakeServer:
    """A small server that speaks the OpenAI chat format, like llama.cpp or Ollama."""

    def __init__(self, status=200):
        seen = self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append({"path": self.path, "auth": self.headers.get("Authorization"), **body})
                self.send_response(status)
                self.end_headers()
                if status != 200:
                    return
                if body["stream"]:
                    for piece in ("Hi from ", "v2.2"):
                        self.wfile.write(f'data: {json.dumps({"choices": [{"delta": {"content": piece}}]})}\n\n'.encode())
                    self.wfile.write(b"data: [DONE]\n\n")
                else:
                    self.wfile.write(json.dumps({"choices": [{"message": {"content": "Hi from v2.2"}}]}).encode())

            def log_message(self, *args):
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"

    def __enter__(self):
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.http.shutdown()
        self.http.server_close()


class HaloV22Tests(TestCase):
    def setUp(self):
        cache.clear()
        user = User.objects.create(name="V", email="v22@example.com")
        session = self.client.session
        session["user_id"] = str(user.user_id)
        session.save()

    def ask(self, url, client=None, **body):
        with patch.dict(os.environ, {"HALO_V22_URL": url, "HALO_V22_KEY": "k"}):
            return (client or self.client).post("/api/chat", json.dumps({
                "message": "tell me about the moon", "model": "Halo v2.2", "mode": "text",
                "session_id": str(uuid.uuid4()), "temporary_chat": True, **body}), content_type="application/json").json()

    def test_v22_answers_from_its_own_server(self):
        with FakeServer() as server, patch("huggingface_hub.InferenceClient.chat_completion") as normal:
            self.assertEqual(self.ask(server.url)["reply"], "Hi from v2.2")
        normal.assert_not_called()
        sent = server.seen[0]
        self.assertEqual((sent["path"], sent["auth"]), ("/v1/chat/completions", "Bearer k"))
        self.assertEqual(sent["model"], "hudsonmathew/Halo-Hero-AI-8B-v2.2")

    def test_v22_streams(self):
        from backend.halo import Halo
        from backend.streaming import ReplyStream
        events = []
        with FakeServer() as server:
            halo = Halo(own_server={"url": server.url + "/chat/completions", "key": "", "model": "m"})
            halo.stream = ReplyStream(events.append, lambda: False)
            self.assertEqual(halo.handle_text("tell me about the moon"), "Hi from v2.2")
        self.assertTrue(server.seen[0]["stream"])
        self.assertIsNone(server.seen[0]["auth"])

    def test_no_other_model_answers_for_v22(self):
        with FakeServer(status=503) as server, patch("backend.halo.Halo._call_backup") as backup, \
             patch("huggingface_hub.InferenceClient.chat_completion") as normal:
            self.assertIn("not reachable", self.ask(server.url)["reply"])
        backup.assert_not_called()
        normal.assert_not_called()

    def test_v22_codes_without_a_hugging_face_key_and_has_no_message_limit(self):
        with FakeServer() as server:
            for _ in range(7):
                self.assertEqual(self.ask(server.url, mode="coding")["reply"], "Hi from v2.2")

    def test_normal_halo_does_not_use_the_new_server(self):
        with FakeServer() as server, patch("backend.halo.Halo._call_inference_api", autospec=True, return_value="normal") as call:
            self.assertEqual(self.ask(server.url, model="Halo")["reply"], "normal")
        self.assertIsNone(call.call_args.args[0].own_server)
        self.assertEqual(server.seen, [])

    def test_guests_must_log_in(self):
        self.assertTrue(self.ask("http://127.0.0.1:9", client=Client())["login_required"])

    def test_without_an_address_it_is_hidden_and_says_so(self):
        self.assertIn("not available yet", self.ask("")["reply"])
        with patch.dict(os.environ, {"HALO_V22_URL": ""}):
            self.assertNotContains(self.client.get("/"), 'value="Halo v2.2"')
        with patch.dict(os.environ, {"HALO_V22_URL": "https://x.example"}):
            self.assertContains(self.client.get("/"), 'value="Halo v2.2"')

    def test_address_forms(self):
        for url in ("https://x.example", "https://x.example/v1/", "https://x.example/v1/chat/completions"):
            with patch.dict(os.environ, {"HALO_V22_URL": url}):
                self.assertEqual(llm_registry.own_server("halo_v22")["url"], "https://x.example/v1/chat/completions")

    def test_the_weekly_check_leaves_it_alone(self):
        self.assertNotIn("Halo-Hero-AI-8B-v2.2", str(list(llm_registry.iter_models())))
