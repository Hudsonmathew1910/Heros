"""Skills (/name) and connectors (@name)."""
import io
import json
import zipfile
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings

from backend import skill_files
from backend.connectors import CONNECTORS
from backend.encryption import decrypt_api_key, encrypt_api_key
from backend.hero_model import Baymax
from backend.models import Api, Chat, User, UserSkill
from backend.test_chat_fixes import InlineExecutor
from backend.toolbox import Toolbox, split_mentions

SEARCH = "backend.models_task.web_search.perform_web_search"
SKILL = "---\nname: haiku\ndescription: >\n  Writes a haiku\n  about anything\n---\nUse 5-7-5 syllables."


def zipped(**files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name.replace("__", "/").replace("_dot_", "."), text)
    return out.getvalue()


def connector(connector_id, lookup):
    """Replace one connector's lookup."""
    from dataclasses import replace
    return patch.dict(CONNECTORS, {connector_id: replace(CONNECTORS[connector_id], lookup=lookup)})


class SkillFileTests(SimpleTestCase):
    def test_built_in_skills_are_valid(self):
        skills = skill_files.built_in()
        self.assertGreaterEqual(len(skills), 10)
        for folder in skill_files.FOLDER.iterdir():
            self.assertIn(folder.name, skills)          # folder and name match

    def test_skill_file_with_notes_and_scripts(self):
        data = zipped(haiku__SKILL_dot_md=SKILL, haiku__notes__seasons_dot_md="Name a season.", haiku__run_dot_py="import os",
                      other_dot_md="outside the skill folder")
        skill = skill_files.read_upload("haiku.skill", data)
        self.assertEqual((skill.name, skill.description), ("haiku", "Writes a haiku about anything"))
        self.assertIn("5-7-5", skill.instructions)
        self.assertIn("Name a season.", skill.instructions)
        self.assertEqual(sorted(skill.skipped), ["other.md", "run.py"])

    def test_bad_files_are_explained(self):
        for name, data in (
            ("a.skill", b"PK\x03\x04 broken"), ("a.skill", zipped(readme_dot_md="hi")), ("a.exe", b"MZ"),
            ("a.md", b"no header"), ("a.md", b"---\nname: x\n---\nhi"), ("a.md", b"---\nname: ../x\ndescription: d\n---\nhi"),
            ("a.md", b"---\nname: x\ndescription: d\n---\n"), ("a.md", b"\xff\xfe\x00"),
            ("a.md", b"---\nname: x\ndescription: d\n---\n" + b"a" * 20_001),
            ("a.skill", zipped(SKILL_dot_md="---\nname: x\ndescription: d\n---\n" + "a" * (skill_files.MAX_FILE_BYTES + 1))),
        ):
            with self.assertRaises(skill_files.SkillError, msg=data[:40]):
                skill_files.read_upload(name, data)

    def test_command(self):
        names = {"quiz", "docx", "about-me"}
        for text, result in (
            ("/Quiz  photosynthesis\nplease", (["quiz"], "photosynthesis\nplease")),
            ("a letter /docx for my boss", (["docx"], "a letter for my boss")),
            ("write a letter\n/docx", (["docx"], "write a letter")),
            ("a cover letter /about-me, /docx", (["about-me", "docx"], "a cover letter ,")),
        ):
            self.assertEqual(skill_files.split_commands(text, names), result)
        for text in ("what is a/b", "/usr/bin/python fails", "/ hello", "1/2", "/unknown x", "open /docx/file", "why does `cd /docx` fail",
                     "```\ncd /docx\n```", "https://x.com/docx"):
            self.assertEqual(skill_files.split_commands(text, names), ([], text))

    def test_more_than_three_typed_skills(self):
        names = {"a1", "b1", "c1", "d1", "e1"}
        text = "/a1 /b1 /c1 /d1 /e1 /a1 become an engineer"
        self.assertEqual(skill_files.split_commands(text, names), (["a1", "b1", "c1"], "become an engineer"))
        self.assertIn("did not use: /d1, /e1.", skill_files.left_out(text, names))
        self.assertEqual(skill_files.left_out("/a1 /b1 /c1 `/d1` /nope", names), "")

    def test_two_typed_skills_are_both_used(self):
        skills = skill_files.built_in()
        tools = Toolbox(skill=skills["quiz"], skills=skills, user_text="x")
        tools.add_skill(skills["proofread"])
        self.assertEqual([s["title"] for s in tools.steps], ["quiz", "proofread"])
        self.assertIn(skills["quiz"].instructions, tools.skill.instructions)
        self.assertIn(skills["proofread"].instructions, tools.skill.instructions)


class ToolboxTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_mentions(self):
        self.assertEqual(split_mentions("will it rain in Goa @Weather tomorrow"), (["weather"], "will it rain in Goa tomorrow"))
        for text in ("mail me@weather.com", "@property def x", "@weathering"):
            self.assertEqual(split_mentions(text), ([], text))

    def test_only_usable_connectors_are_offered(self):
        self.assertNotIn("@notion", Toolbox(connectors=True).with_router("hello world"))
        self.assertIn("@notion", Toolbox(connectors=True, tokens={"notion": "t"}).with_router("hello world"))
        self.assertNotIn("@weather", Toolbox().with_router("hello world"))

    def test_picked_connector_is_always_used(self):
        tools = Toolbox(connectors=True, forced=["weather"], user_text="rain in Goa?")
        self.assertEqual(tools.query("It may rain.", "x"), "@weather rain in Goa?")
        self.assertEqual(tools.query("SEARCH_REQUIRED: @weather Goa", "x"), "@weather Goa")

    def test_typed_tools_with_files_need_only_a_small_question_first(self):
        from types import SimpleNamespace
        from backend.multiple_task import MultipleTask
        skill = skill_files.built_in()["compare"]

        def run(*small_answers):
            small, asked = [], []
            with connector("hackernews", lambda text, token: [("H", "u", f"about {text}")]):
                tools = Toolbox(connectors=True, forced=["hackernews"], skill=skill, user_text="How can I become an engineer?")
                ai = SimpleNamespace(tools=tools, failed=False, quick_ask=lambda p, history: small.append(p) or small_answers[0])
                reply = MultipleTask(ai)._answer(skill_files.apply(skill, tools.user_text), lambda p: asked.append(p) or (
                    "final" if "about engineer career" in p else "SEARCH_REQUIRED: @hackernews engineer career"))
            return reply, small[0], asked

        reply, small, asked = run("SEARCH_REQUIRED: @hackernews engineer career")
        self.assertEqual((reply, len(asked)), ("final", 1))
        self.assertNotIn(skill.instructions, small)
        self.assertIn(skill.instructions, asked[0])
        reply, _, asked = run("NEED_FILES")         # then the AI that reads the files says what to look up
        self.assertEqual((reply, len(asked)), ("final", 2))

    def test_several_lookups(self):
        with connector("weather", lambda text, token: [("W", "u", f"sunny in {text}")]), \
                connector("currency", lambda text, token: [("C", "u", text)]):
            tools = Toolbox(connectors=True)
            query = tools.query("SEARCH_REQUIRED: @weather Goa\nSEARCH_REQUIRED: @currency 5 USD to INR", "x")
            found = tools.run(query.splitlines())
        self.assertIn("sunny in Goa", found)
        self.assertIn("5 USD to INR", found)

    def test_failed_connector_falls_back_to_web_search(self):
        def down(text, token): raise requests.ConnectionError
        with connector("weather", down), patch(SEARCH, return_value="from the web") as search:
            self.assertEqual(Toolbox(connectors=True).run(["@weather Goa"]), "from the web")
        search.assert_called_once_with("Goa")

    def test_private_questions_never_reach_the_web_search(self):
        def down(text, token): raise requests.ConnectionError
        with patch(SEARCH) as search, connector("notion", down):
            self.assertIn("did not answer", Toolbox(connectors=True, tokens={"notion": "t"}).run(["@notion salary"]))
            tools = Toolbox(connectors=True, forced=["github"])
            tools.run(["@github my repos"])
            self.assertIn("not connected", tools._refused[0])
            self.assertEqual(tools.connect[0]["id"], "github")
        search.assert_not_called()

    def test_private_results_are_not_shared(self):
        found = []
        with connector("github", lambda text, token: [("R", "u", found.append(token) or f"repos of {token}")]):
            for token in ("ann", "bob"):
                self.assertIn(f"repos of {token}", Toolbox(connectors=True, tokens={"github": token}).run(["@github my repos"]))

    def test_notion_page(self):
        page = {"object": "page", "id": "1", "url": "u", "last_edited_time": "2026-01-02",
                "properties": {"Name": {"type": "title", "title": [{"plain_text": "Trip"}]}}}
        blocks = {"results": [{"type": "to_do", "to_do": {"checked": False, "rich_text": [{"plain_text": "Book hotel"}]}},
                              {"type": "divider", "divider": {}}]}
        with patch("requests.post", return_value=MagicMock(json=lambda: {"results": [page]})), \
                patch("requests.get", return_value=MagicMock(json=lambda: blocks)):
            (title, _, text), = CONNECTORS["notion"].lookup("trip", "t")
        self.assertEqual((title, text), ("Trip", "Page, last edited 2026-01-02\n[to do] Book hotel"))



class GithubCodeTests(SimpleTestCase):
    """The GitHub connector reads a repository's code, so Heros can review it."""

    TREE = {"tree": [{"type": "blob", "path": p, "size": n} for p, n in [
        ("README.md", 100), ("requirements.txt", 50), ("app/views.py", 900), ("app/models.py", 700),
        ("app/migrations/0001_initial.py", 400), ("node_modules/x/index.js", 100), (".env", 30),
        ("static/app.min.js", 5000), ("examples/demo.py", 300), ("logo.png", 800)]]}

    def fake_get(self, asked):
        def get(url, params=None, headers=None, timeout=None):
            asked.append(url)
            res = MagicMock(ok=True, status_code=200)
            if url.endswith("/git/trees/main"):
                res.json.return_value = self.TREE
            elif "raw.githubusercontent.com" in url:
                res.text = "code of " + url.split("/main/", 1)[1]
            elif "/contents/" in url:
                res.json.return_value = {"type": "file"}
            else:
                res.json.return_value = {"full_name": "ann/shop", "default_branch": "main"}
            return res
        return get

    def test_code_lookup_lists_files_and_reads_the_main_ones(self):
        asked = []
        with patch("requests.get", side_effect=self.fake_get(asked)):
            results = CONNECTORS["github"].lookup("ann/shop code", "t")
        titles = [t for t, _, _ in results]
        self.assertEqual(titles[0], "Files of ann/shop")
        self.assertEqual(titles[1:], ["README.md", "requirements.txt", "app/views.py", "app/models.py"])
        listing = results[0][2]
        self.assertIn("examples/demo.py", listing)        # listed, but examples are not read
        for skipped in ("node_modules", ".env", "app.min.js", "0001_initial", "logo.png"):
            self.assertNotIn(skipped, listing)
        self.assertIn("code of app/views.py", results[3][2])

    def test_one_file_by_its_path(self):
        with patch("requests.get", side_effect=self.fake_get([])):
            (title, url, text), = CONNECTORS["github"].lookup("ann/shop app/views.py", "t")
        self.assertEqual((title, url), ("app/views.py", "https://github.com/ann/shop/blob/main/app/views.py"))
        self.assertIn("code of app/views.py", text)

    def test_private_repository_without_a_token_asks_to_connect(self):
        missing = MagicMock(status_code=404)
        missing.raise_for_status.side_effect = requests.HTTPError(response=missing)
        with patch("requests.get", return_value=missing), patch(SEARCH) as search:
            found = Toolbox(connectors=True).run(["@github ann/secret-shop code"])
        self.assertIn("If it is private, tell the user to connect GitHub", found)
        search.assert_not_called()          # the name of a private repository stays private

    def test_public_files_do_not_use_the_api_limit(self):
        asked = []
        with patch("requests.get", side_effect=self.fake_get(asked)):
            CONNECTORS["github"].lookup("ann/shop code", None)
        reads = [u for u in asked if "/contents/" in u or "raw.githubusercontent" in u]
        self.assertTrue(reads)
        self.assertTrue(all("raw.githubusercontent.com" in u for u in reads))

    def test_wrong_name_reads_the_closest_repository(self):
        missing = MagicMock(status_code=404, text="Not Found")
        missing.raise_for_status.side_effect = requests.HTTPError(response=missing)
        get = self.fake_get([])

        def answer(url, params=None, headers=None, timeout=None):
            if url.endswith("/repos/ann/shop-app"):
                return missing
            if url.endswith("/users/ann/repos"):
                return MagicMock(ok=True, json=lambda: [{"name": "blog", "full_name": "ann/blog", "owner": {"login": "ann"}},
                                                        {"name": "Shop", "full_name": "ann/Shop", "owner": {"login": "ann"}}])
            return get(url, params, headers, timeout)
        with patch("requests.get", side_effect=answer):
            results = CONNECTORS["github"].lookup("ann/shop-app code", None)
        self.assertIn("There is no repository called ann/shop-app", results[0][2])
        self.assertIn("ann/Shop", results[0][2])
        self.assertIn("app/views.py", [t for t, _, _ in results])

    def test_hourly_limit_is_explained(self):
        limited = MagicMock(status_code=403, text='{"message": "API rate limit exceeded"}')
        limited.raise_for_status.side_effect = requests.HTTPError(response=limited)
        with patch("requests.get", return_value=limited):
            found = Toolbox(connectors=True).run(["@github ann/shop code"])
        self.assertIn("60 lookups an hour without a token", found)

    def test_a_repository_points_to_its_code(self):
        info = {"full_name": "ann/shop", "html_url": "u", "stargazers_count": 1, "open_issues_count": 0}
        res = MagicMock(ok=False, status_code=200, json=lambda: info)
        with patch("requests.get", return_value=res):
            results = CONNECTORS["github"].lookup("ann/shop", None)
        self.assertIn("'@github ann/shop code'", results[0][2])

    def test_long_code_lookup_is_not_cut_to_the_usual_size(self):
        code = [("app.py", "u", "x" * 20_000)]
        with connector("github", lambda text, token: code), connector("weather", lambda text, token: [("W", "u", "sunny")]):
            found = Toolbox(connectors=True).run(["@github ann/shop code", "@weather Goa"])
        self.assertGreater(len(found), 19_000)
        self.assertIn("sunny", found)

@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@override_settings(RATELIMIT_ENABLE=False)
class ToolsViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create(name="T", email="t@example.com", password_hash="x")
        session = self.client.session
        session["user_id"] = str(self.user.user_id)
        session.save()

    def post(self, url, body=None):
        return self.client.post(url, json.dumps(body or {}), content_type="application/json")

    def chat(self, message, *replies, **body):
        """Send a message; returns the prompts the AI got."""
        replies = iter(replies)

        def call(baymax, model, text, *args, **kwargs):
            prompts.append(text)
            return next(replies)
        prompts = []
        with patch.object(Baymax, "_call", autospec=True, side_effect=call):
            self.reply = self.post("/api/chat", {"message": message, "mode": "text", **body}).json()
        return prompts

    def test_skill_in_a_message(self):
        prompt, = self.chat("/quiz photosynthesis", "Question 1 of 5")
        self.assertIn("one question at a time", prompt)
        self.assertTrue(prompt.endswith("USER REQUEST:\nphotosynthesis"))         # no file, so no reminder
        self.assertEqual(Chat.objects.get().input_text, "/quiz photosynthesis")     # saved as typed

    def test_skill_file_sent_in_a_chat_is_added(self):
        import base64
        data = "data:application/zip;base64," + base64.b64encode(zipped(haiku__SKILL_dot_md=SKILL)).decode()
        prompt, = self.chat("add this skill", "Added /haiku.", mode="file_handle",
                            files=[{"name": "haiku.skill", "type": "application/zip", "dataUrl": data}])
        self.assertTrue(UserSkill.objects.filter(user=self.user, name="haiku").exists())
        self.assertIn("was added to the user's skills as /haiku", prompt)
        self.assertNotIn("is not supported", self.reply["reply"])
        self.assertEqual(self.reply["skills_added"], ["haiku"])
        prompt, = self.chat("/haiku rain", "Rain...")                     # ready at once
        self.assertIn("5-7-5", prompt)

    def test_broken_skill_file_in_a_chat_is_explained(self):
        prompt, = self.chat("add this skill", "It could not be added.", mode="file_handle",
                            files=[{"name": "x.skill", "type": "application/zip", "dataUrl": "data:,bm90IGEgemlw"}])
        self.assertIn("could not be added", prompt)
        self.assertFalse(UserSkill.objects.exists())

    def test_unknown_command_is_normal_text(self):
        prompt, = self.chat("/nosuchskill hello there", "Hi")
        self.assertTrue(prompt.endswith("User Message: /nosuchskill hello there"))

    def test_ai_picks_a_connector_by_itself(self):
        with connector("weather", lambda text, token: [("W", "u", f"sunny in {text}")]):
            first, second = self.chat("do i need an umbrella in goa", "SEARCH_REQUIRED: @weather Goa", "No umbrella needed")
        self.assertIn("- @weather", first)
        self.assertIn("sunny in Goa", second)
        self.assertEqual(self.reply["reply"], "No umbrella needed")
        self.assertIn("sunny in Goa", self.reply["web_evidence"])

    def test_no_lookup_when_not_needed(self):
        self.assertEqual(len(self.chat("tell me a joke", "Knock knock")), 1)

    def test_picked_connector_in_every_mode(self):
        for mode in ("text", "coding", "websearch"):
            with connector("github", lambda text, token: [("R", "u", "90,000 stars")]):
                prompts = self.chat("@github how popular is django", "I think very popular", "90,000 stars", mode=mode)
            self.assertEqual(len(prompts), 2, mode)
            self.assertIn("90,000 stars", prompts[1])

    def test_guests_get_skills_but_no_connectors(self):
        self.client.logout()
        data = self.client.get("/api/tools").json()
        self.assertTrue(data["skills"])
        self.assertEqual(data["connectors"], [])
        with connector("weather", MagicMock(side_effect=AssertionError)):
            self.chat("@weather Goa", "SEARCH_REQUIRED: @weather Goa")
        self.assertIn("log in", self.reply["reply"])

    def test_upload_use_and_delete_a_skill(self):
        file = SimpleUploadedFile("haiku.skill", zipped(haiku__SKILL_dot_md=SKILL))
        self.assertEqual(self.client.post("/api/skills/upload", {"file": file}).json()["name"], "haiku")
        prompt, = self.chat("/haiku rain", "Rain...")
        self.assertIn("5-7-5", prompt)
        other = User.objects.create(name="O", email="o@example.com", password_hash="x")
        UserSkill.objects.create(user=other, name="not-mine", description="d", instructions="private")
        self.assertNotIn("not-mine", str(self.client.get("/api/tools").json()))
        self.assertEqual(self.post("/api/skills/not-mine/delete").status_code, 404)
        self.assertEqual(self.post("/api/skills/haiku/delete").status_code, 200)
        self.assertEqual(UserSkill.objects.get().name, "not-mine")

    def test_connect_and_disconnect(self):
        with patch("backend.tools_views.token_works", return_value=False):
            self.assertEqual(self.post("/api/connectors/notion/connect", {"token": "bad"}).status_code, 400)
        self.assertFalse(Api.objects.exists())
        with patch("backend.tools_views.token_works", return_value=True):
            self.assertEqual(self.post("/api/connectors/notion/connect", {"token": " good "}).status_code, 200)
        self.assertEqual(decrypt_api_key(Api.objects.get().api_key_encrypted), "good")
        answer = self.client.get("/api/tools").content.decode()
        self.assertNotIn("good", answer)                            # the token never goes back to the page
        self.assertEqual(self.post("/api/connectors/weather/connect", {"token": "x"}).status_code, 404)
        self.assertEqual(self.post("/api/connectors/notion/disconnect").status_code, 200)
        self.assertFalse(Api.objects.exists())

    def test_saved_token_is_used(self):
        Api.objects.create(user=self.user, model_name="connector:notion", api_key_encrypted=encrypt_api_key("tok"))
        seen = []
        with connector("notion", lambda text, token: seen.append(token) or [("N", "u", "note")]):
            self.chat("@notion trip", "SEARCH_REQUIRED: @notion trip", "Your trip")
        self.assertEqual(seen, ["tok"])
