"""What Heros knows about HaggLab: the file, the admin upload, the facts in a chat and the page."""

import base64
from unittest.mock import patch

import numpy as np
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from backend import company
from backend.models import CompanyKnowledge
from backend.test_chat_fixes import InlineExecutor
from backend.test_media import _ChatCase

NEW = """# Notes
not for users
## About the Company: HaggLab
- **Founder:** Hudson Mathew
- **Office:** The office is in Bluetown.
## 4. Types of Work
1. **Robots** — Small <b>robots</b>.
## Links
- **HaggLab website:** javascript:alert(1)
- **Shop:** https://shop.example.com/
## Rules for Heros
1. Be honest.
## For Antigravity — Build Instructions
Split this file.
"""


def vectors(key, model, question, texts, about=""):
    """The office part and a question about the place point the same way."""
    def one(text):
        return np.array([100, 0] if "Bluetown" in text or "where" in text else [0, 100], np.int8).tobytes()
    return [one(question), *map(one, texts)]


def upload(content=NEW, name="hagglab.md"):
    return SimpleUploadedFile(name, content if isinstance(content, bytes) else content.encode())


class FileTests(SimpleTestCase):
    def test_split(self):
        parts = company.split(NEW)
        self.assertEqual([p["title"] for p in parts], ["About the Company: HaggLab", "Types of Work", "Links", "Rules for Heros"])
        long = company.split("## A\n" + "- a line of text\n" * 200)
        self.assertGreater(len(long), 3)
        self.assertEqual(sum(p["text"].count("a line") for p in long), 200)
        self.assertTrue(all(len(p["text"]) <= 900 for p in long))
        shipped = [p["title"] for p in company.split(company.SHIPPED.read_text(encoding="utf-8"))]
        self.assertIn("Products of the Company: Haggi", shipped)

    def test_files_that_cannot_be_used(self):
        for data in (b"\xff\xfe\x00bad", b"no headings here", b"", b"## A\n" + b"x" * company.MAX_BYTES):
            with self.assertRaises(ValueError):
                company.read(data)

    def test_which_questions_are_about_us(self):
        for text in ("What is HaggLab?", "What is HaggLab Tech?", "who made you", "Who is your developer?", "who are you?", "are you ChatGPT?", "what can you do", "Who is Hudson Mathew",
                     "tell me about heros", "what is Baymax", "Is Hero's AI free?", "how big is your team", "hagg lab price"):
            self.assertTrue(company.is_about_us(text), text)
        for text in ("what is 2+2?", "who is the CM of Tamil Nadu", "my company needs a logo", "who created Python?", "write a poem about superheroes", "can you help me?",
                     "what are your thoughts on this essay", "how are you", "", "who are the founders of Google"):
            self.assertFalse(company.is_about_us(text), text)
        before = [{"role": "user", "content": "What is HaggLab?"}, {"role": "assistant", "content": "HaggLab is a studio."}]
        self.assertTrue(company.is_about_us("who founded it?", before))
        self.assertFalse(company.is_about_us("what is 2+2?", before))
        self.assertFalse(company.is_about_us("who founded it?", [{"role": "user", "content": "What is Tesla?"}]))


class KnowledgeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@example.com", "x"))
        self.add = reverse("admin:backend_companyknowledge_add")

    def test_without_an_upload_the_shipped_file_is_used(self):
        facts = company.prompt("What is Haggi?")
        self.assertIn("Instagram DM assistant", facts)
        self.assertIn("personal email", facts)             # the rules always go along
        self.assertEqual(company.prompt("What is Python?"), "")
        self.assertLess(len(facts), 5500)

    @patch("backend.company._server_key", return_value="k")
    def test_a_new_file_replaces_the_old_one(self, _):
        with patch("backend.company._embed", side_effect=vectors):
            self.client.post(self.add, {"file": upload("## About the Company\nOld facts."), "text": ""})
            self.assertIn("Old facts", company.prompt("What is HaggLab?"))
            r = self.client.post(self.add, {"file": upload(), "text": ""}, follow=True)
            self.assertContains(r, "Heros now answers from this: 4 parts")
            row = CompanyKnowledge.objects.get()                # only one is left
            self.assertEqual((row.name, len(row.vectors)), ("hagglab.md", 4))
            facts = company.prompt("where is hagglab")
        self.assertIn("Bluetown", facts)
        self.assertIn("Be honest", facts)
        for gone in ("Old facts", "not for users", "Split this file", "Instagram DM"):
            self.assertNotIn(gone, facts)
        change = reverse("admin:backend_companyknowledge_change", args=[row.pk])
        self.assertContains(self.client.get(change), "1 services")
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
        # change the text; Gemini does not answer, so the search goes by words
        with patch("backend.company._embed", side_effect=OSError):
            r = self.client.post(change, {"text": NEW.replace("Bluetown", "Redtown")}, follow=True)
            self.assertContains(r, "Gemini did not answer")
            self.assertIn("Redtown", company.prompt("where is the HaggLab office"))
        with patch("backend.company._embed", side_effect=vectors):
            self.client.post(reverse("admin:backend_companyknowledge_changelist"), {"action": "rebuild", "_selected_action": [row.pk]})
        self.assertEqual(len(CompanyKnowledge.objects.get().vectors), 4)

    def test_a_bad_file_keeps_the_old_one(self):
        with patch("backend.company._embed", side_effect=OSError):
            self.client.post(self.add, {"file": upload(), "text": ""})
            for bad in (upload(b"\xff\xfe\x00"), upload(name="a.exe"), upload("no headings")):
                self.assertEqual(self.client.post(self.add, {"file": bad, "text": ""}).status_code, 200)
        self.assertIn("Bluetown", CompanyKnowledge.objects.get().text)

    def test_only_admins(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.add, {"file": upload()}).status_code, 302)
        self.assertFalse(CompanyKnowledge.objects.exists())

    def test_the_meaning_decides(self):
        texts = ["## Office", "Bluetown", "## Other", "hagglab hagglab"]
        text = "\n".join(texts)
        v = [base64.b64encode(x).decode() for x in vectors("", "", "", ["Bluetown", "other"])[1:]]
        CompanyKnowledge.objects.create(name="a", text=text, parts=company.split(text), vectors=v, embedded_with="m")
        with patch("backend.company._embed", side_effect=vectors), patch("backend.company._PROMPT_CHARS", 10):
            facts = company.prompt("where is hagglab", gemini_key="k")
        self.assertIn("Bluetown", facts)
        self.assertNotIn("[Other]", facts)

    def test_the_page(self):
        page = self.client.get("/hagglab")
        for text in ("Hudson Mathew", "Website Development", "Haggi", "Infinsight", "mailto:hagglab.tech@gmail.com", "Clear scope before work starts", "Who built you?", "Stop doing repeat work by hand.", "<li>CSS</li><li>JavaScript</li>", "lab-art"):
            self.assertContains(page, text)
        for text in ("Rules for Heros", "CV", "Not the same as"):
            self.assertNotContains(page, text)
        self.assertContains(self.client.get("/landing/"), 'href="/hagglab"')
        self.assertContains(self.client.get("/sitemap.xml"), "/hagglab")
        with patch("backend.company._embed", side_effect=OSError):
            self.client.post(self.add, {"file": upload(), "text": ""})
        page = self.client.get("/hagglab")
        self.assertContains(page, "Small &lt;b&gt;robots&lt;/b&gt;")
        self.assertContains(page, "https://shop.example.com/")
        for text in ("javascript:alert", "Our products", "Website Development", "Ask Heros anything"):
            self.assertNotContains(page, text)


@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views._memory_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@patch("backend.company._server_key", return_value=None)
@override_settings(RATELIMIT_ENABLE=False)
class ChatTests(_ChatCase):
    def test_the_facts_reach_the_ai(self, _):
        self.chat("What is Haggi?")
        self.assertIn("Instagram DM assistant", self.prompts[0])
        self.chat("who founded it?", temporary_chat=True, send_history=[{"role": "user", "content": "What is HaggLab?"}])
        self.assertIn("COMPANY FACTS", self.prompts[0])
        self.chat("What is Python?")
        self.assertNotIn("COMPANY FACTS", self.prompts[0])
        self.assertIn("built by HaggLab Tech", self.prompts[0])      # who it is, Heros always knows


del _ChatCase
