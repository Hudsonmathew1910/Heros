"""What the AI gets of the chat so far."""

from unittest.mock import patch

from django.test import override_settings

from backend.hero_model import Baymax
from backend.test_chat_fixes import InlineExecutor
from backend.test_media import _ChatCase


@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views._memory_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@override_settings(RATELIMIT_ENABLE=False)
class HistoryTests(_ChatCase):
    def test_the_recent_chat_goes_along(self):
        said = [{"role": role, "content": f"{role} {i}"} for i in range(8) for role in ("user", "assistant")]
        for mode, count in (("text", 12), ("coding", 8), ("websearch", 8)):
            sent = []

            def ai(baymax, model, text, *args, task="text_chat", **kwargs):
                if task != "decision":
                    sent.append((baymax._build_msg_openrouter(text, task), baymax._build_cnt_gemini(text, task)))
                return "{}" if task == "decision" else "Nice!"

            with self.subTest(mode), patch.object(Baymax, "_with_fallback", ai):
                self.post("/api/chat", {"message": "will they bring it back?", "mode": mode, "send_history": said})
                messages, contents = sent[0]
                self.assertEqual(messages[1:-1], said[-count:])
                self.assertEqual([c["parts"][0]["text"] for c in contents[:-1]], [m["content"] for m in said[-count:]])


del _ChatCase
