"""Memory, Personalization learned from chats, and uploaded files that stay with their chat."""
import base64
import json
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from backend import chat_files, memory
from backend.halo import Halo
from backend.hero_model import Baymax
from backend.models import Chat, ChatFile, ChatSession, Setting, User, UserMemory
from backend.test_chat_fixes import InlineExecutor


def data_url(data, mime="text/plain"):
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


class MemoryTextTests(SimpleTestCase):
    def test_which_messages_are_looked_at(self):
        for text in ("My name is hudson", "i'm a student in Chennai", "I prefer Python over Java", "remember that I have an exam",
                     "Always reply in Tamil", "stop using emojis", "my favourite team is CSK", "from now on be brief",
                     "I have two kids", "call me Hud", "I don't like long answers", "என் பெயர் ஹட்சன்"):
            self.assertTrue(memory.worth_a_look(text), text)
        for text in ("what is the weather in Goa", "I am getting an error in line 3", "write a letter to my boss",
                     "I'm looking for a laptop under 50000", "fix this code", "I need a plan for Python", "hi, how are you?",
                     "explain how I can deploy django", "Fix grammar: i am live in delhi",
                     "Write a story: 'My name is Ravi'"):
            self.assertFalse(memory.worth_a_look(text), text)

    def test_cut_off_decision(self):
        cut = '{"memory":[{"add":"Budget is $100"},{"add":"Uses \\"VS Code\\""},{"add":"Pyth'
        self.assertEqual(memory._read_decision(cut), {"memory": [{"add": "Budget is $100"}, {"add": 'Uses "VS Code"'}]})
        self.assertTrue(memory._read_decision("sorry")["failed"])
        self.assertTrue(memory.worth_a_look("my budget is 300 dollars now"))

    def test_import(self):
        text = "# About me\n\nHere is what I know:\n- **Lives** in Chennai\n2. Studies CS.\n[2025-04-01] - Likes cricket\n- studies cs\n---"
        self.assertEqual(memory.read_import(text), ["Lives in Chennai", "Studies CS.", "Likes cricket"])
        data = {"memories": [{"id": "1", "memory": "Lives in Chennai", "created": "x"}, "Likes tea"], "version": "2"}
        self.assertEqual(memory.read_import(json.dumps(data)), ["Lives in Chennai", "Likes tea"])
        answer = "Sure, here is what I know about you.\n```text\nLives in Chennai\nLikes tea\n```\nWant more?\n```\nUses VS Code\n```\nBye!"
        self.assertEqual(memory.read_import(answer), ["Lives in Chennai", "Likes tea", "Uses VS Code"])
        long = memory.read_import("This is a sentence about me. " * 60)
        self.assertTrue(len(long) >= 1 and all(len(p) <= memory.MAX_CHARS for p in long))


class _ChatCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create(name="T", email="t@example.com", password_hash="x")
        self.other = User.objects.create(name="O", email="o@example.com", password_hash="x")
        self.login(self.user)

    def login(self, user):
        session = self.client.session
        session["user_id"] = str(user.user_id)
        session.save()
        cache.set(f"api_keys_{user.user_id}", {"Gemini": None, "OpenRouter": None, "Groq": "k"})

    def post(self, url, body=None):
        return self.client.post(url, json.dumps(body or {}), content_type="application/json")

    def chat(self, message, decision="{}", **body):
        """The reply's data. `self.prompts` has the system prompt of every normal AI call, `self.asked` the decisions."""
        self.prompts, self.asked, self.histories = [], [], []

        def ai(baymax, model, text, *args, task="text_chat", **kwargs):
            if task == "decision":
                self.asked.append(text)
                return decision if isinstance(decision, str) else json.dumps(decision)
            self.prompts.append(baymax._build_system_prompt(task))
            self.histories.append(baymax.chat_history)
            self.text = text
            return "Nice!"
        with patch.object(Baymax, "_with_fallback", ai):
            return self.post("/api/chat", {"message": message, "mode": "text", **body}).json()


@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views._memory_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@override_settings(RATELIMIT_ENABLE=False)
class MemoryTests(_ChatCase):
    def saved(self, user=None):
        return [m.text for m in memory.load(user or self.user)]

    def test_name_goes_to_memory_and_personalization(self):
        data = self.chat("My name is hudson and I study CS", {
            "memory": [{"add": "Name is Hudson"}, {"add": "Studies computer science"}], "name": "Hudson",
            "role": {"add": "Computer science student"}})
        self.assertEqual(set(self.saved()), {"Name is Hudson", "Studies computer science"})
        setting = Setting.objects.get(user=self.user)
        self.assertEqual((setting.user_name, setting.user_role), ("Hudson", "Computer science student"))
        step = data["steps"][-1]
        self.assertEqual((step["kind"], step["state"], len(step["result"].splitlines())), ("memory", "done", 4))
        self.assertIn("Computer science student", json.loads(Chat.objects.get().steps)[-1]["result"])
        # and the next message, in a new chat, knows it
        self.chat("what should I learn next?")
        self.assertEqual(self.asked, [])                    # nothing to learn: no extra AI call
        self.assertIn("- Studies computer science", self.prompts[0])
        self.assertIn("What they do: Computer science student", self.prompts[0])
        self.assertIn("User Name: Hudson", self.prompts[0])

    def test_text_is_encrypted_in_the_database(self):
        from django.db import connection
        UserMemory.objects.create(user=self.user, text="Lives in Chennai")
        with connection.cursor() as cursor:
            cursor.execute("SELECT text FROM backend_usermemory")
            self.assertNotIn("Chennai", cursor.fetchone()[0])

    def test_works_without_an_answer_from_the_ai(self):
        self.chat("My name is hudson", "")
        self.assertEqual((self.saved(), Setting.objects.get(user=self.user).user_name), (["Name is Hudson"], "Hudson"))
        self.chat("please remember that I have an exam on 3 March", "sorry, I can't")
        self.assertIn("I have an exam on 3 March", self.saved())
        self.chat("do you remember my birthday?", "{}")
        self.chat("my name is not important", "{}")                         
        self.assertEqual(len(self.saved()), 2)

    def test_change_and_forget(self):
        for text in ("Lives in Chennai", "Has a dog"):
            UserMemory.objects.create(user=self.user, text=text)
        self.chat("I live in Pune now", {"memory": [{"replace": 1, "with": "Lives in Pune"}]})
        listed = self.asked[0].split("ALREADY REMEMBERED:")[1]
        self.assertIn("1. ", listed)
        self.assertIn("Lives in Pune", self.saved())
        self.assertEqual(len(self.saved()), 2)
        number = 1 + ["Lives in Pune", "Has a dog"].index("Has a dog")
        self.chat("forget my dog", {"memory": [{"remove": number}]})
        self.assertEqual(len(self.saved()), 1)
        UserMemory.objects.create(user=self.user, text="Has a blue car")
        self.chat("I no longer study", {"memory": [{"remove": 1}, {"remove": 2}]})         # an AI mistake
        self.assertEqual(len(self.saved()), 2)
        self.post("/api/memory/clear")
        UserMemory.objects.create(user=self.user, text="Has a blue car")
        self.chat("forget everything wrong", {"memory": [{"remove": 99}, {"remove": "x"}, "junk", {"add": 5}]})
        self.assertEqual(len(self.saved()), 1)

    def test_instructions(self):
        Setting.objects.create(user=self.user, user_instruction="Be friendly\nUse emojis")
        self.chat("always reply in short points and stop using emojis",
                  {"instructions": {"add": "Reply in short points", "remove": "use emojis"}})
        self.assertEqual(Setting.objects.get(user=self.user).user_instruction, "Be friendly\nReply in short points")
        self.chat("I like tea", {"instructions": {"add": "Reply in short points", "remove": "something else"}})
        self.assertEqual(Setting.objects.get(user=self.user).user_instruction, "Be friendly\nReply in short points")
        Setting.objects.filter(user=self.user).update(enable_custom_instructions=False)
        cache.delete(f"settings_{self.user.user_id}")
        self.chat("always reply in Tamil", {"instructions": {"add": "Reply in Tamil"}})
        self.assertNotIn("Tamil", Setting.objects.get(user=self.user).user_instruction)

    def test_pasted_profile_of_a_remembered_company(self):
        UserMemory.objects.create(user=self.user, text="Founder of Leafline")
        rows = memory.load(self.user)
        profile = "About Leafline\nLeafline is a plant delivery shop that rents office plants. Founded by Aisha.\nWebsite: leafline.example.com"
        self.assertTrue(memory.worth_a_look(profile.replace(" Founded by Aisha.", ""), rows))
        self.assertFalse(memory.worth_a_look("Photosynthesis turns light into sugar. " * 5, rows))
        self.assertFalse(memory.worth_a_look("Do you know about leafline?", rows))
        self.chat("Do you know about leafline")
        self.assertIn("From Heros' memory", self.text)
        self.assertIn("- Founder of Leafline", self.text)
        self.chat("what is photosynthesis")
        self.assertNotIn("From Heros' memory", self.text)

    def test_forget_also_cleans_personalization(self):
        UserMemory.objects.create(user=self.user, text="Founder of Leafline")
        Setting.objects.create(user=self.user, user_role="Founder of Leafline\nGardener")
        step = self.chat("Forget my company", {"memory": [{"remove": 1}]})["steps"][-1]
        self.assertEqual((step["title"], step["input"]), ("Forgotten", "Founder of Leafline"))
        self.assertEqual((self.saved(), Setting.objects.get(user=self.user).user_role), ([], "Gardener"))

    def test_a_command_that_failed_is_shown(self):
        UserMemory.objects.create(user=self.user, text="Has a dog")
        step = self.chat("Forget my dog", "All models failed.")["steps"][-1]
        self.assertEqual((step["title"], step["state"]), ("Not done", "failed"))
        self.assertNotIn("steps", self.chat("I like tea", "All models failed."))

    def test_other_scripts(self):
        self.chat("என் பெயர் கவிதா", {"name": "Kavitha", "memory": [{"add": "Name is Kavitha"}]})
        self.assertEqual((self.saved(), Setting.objects.get(user=self.user).user_name), (["Name is Kavitha"], "Kavitha"))

    def test_name_stays_out_of_web_searches(self):
        from backend.toolbox import Toolbox
        tools = Toolbox(user_text="Do you know about leafline")
        tools.user_name = "Sam"
        for query, sent in (("leafline company Sam founder", "leafline company founder"), ("Sam Altman news", "Sam Altman news"),
                            ("Samsung phones", "Samsung phones"), ("Sam", "Sam")):
            self.assertEqual(tools._without_name(query), sent)
        tools.user_text = "who is Sam"
        self.assertEqual(tools._without_name("Sam singer"), "Sam singer")

    def test_rules_and_facts_are_kept_apart(self):
        UserMemory.objects.create(user=self.user, text="Has no budget")
        self.chat("my budget is $100. From now on use simple English and give the answer first", {
            "memory": [{"replace": 1, "with": "Budget $100"}],
            "instructions": {"add": ["Use simple English", "Give the answer first", "Budget $100.", 5]}})
        self.assertEqual(self.saved(), ["Budget $100"])
        self.assertEqual(Setting.objects.get(user=self.user).user_instruction, "Use simple English\nGive the answer first")

    def test_one_name(self):
        self.chat("my name is hudson", {"memory": [{"add": "The user's name: hudson"}], "name": "hudson"})
        self.chat("call me Hud", {"memory": [{"add": "Name is Hud"}], "name": "Hud"})
        self.assertEqual((self.saved(), Setting.objects.get(user=self.user).user_name), (["Name is Hud"], "Hud"))

    def test_slow_decision_is_saved_later(self):
        from concurrent.futures import Future, TimeoutError
        slow = Future()
        with patch.object(slow, "result", side_effect=TimeoutError), patch("backend.views._memory_executor") as pool, \
                patch("backend.views.close_old_connections"):
            pool.submit.return_value = slow
            data = self.chat("I like tea")
            self.assertEqual((data["reply"], self.saved()), ("Nice!", []))
        with patch("backend.views.close_old_connections"):
            slow.set_result({"memory": [{"add": "Likes tea"}]})
        self.assertEqual(self.saved(), ["Likes tea"])

    def test_a_made_up_name_or_a_secret_is_not_saved(self):
        self.chat("I am a friend of the family", {"name": "Robert", "memory": [{"add": "Password is hunter2"}]})
        self.chat("remember my card 4111 1111 1111 1111", "")
        self.assertEqual(self.saved(), [])
        self.assertIsNone(Setting.objects.get(user=self.user).user_name)

    def test_off_temporary_and_guests(self):
        UserMemory.objects.create(user=self.user, text="Lives in Chennai")
        save = {"memory": [{"add": "Likes tea"}]}
        self.chat("I like tea", save, temporary_chat=True)
        self.assertNotIn("Chennai", self.prompts[0])
        self.assertEqual(self.post("/api/user/settings", {"memory_enabled": False}).status_code, 200)
        self.chat("I like tea", save)
        self.assertNotIn("Chennai", self.prompts[0])
        self.assertIn("turned off", self.prompts[0])
        self.assertEqual((self.saved(), self.asked), (["Lives in Chennai"], []))
        self.client.logout()
        self.assertEqual(self.client.get("/api/memory").status_code, 401)
        self.chat("my name is Guest", save)
        self.assertEqual(UserMemory.objects.count(), 1)

    def test_halo_gets_it_too(self):
        halo = Halo(hf_key="hf_test")
        halo.user_context = memory.prompt([UserMemory(text="Lives in Chennai")])
        self.assertIn("- Lives in Chennai", halo._build_system_prompt("base", "text_chat"))

    def test_settings_page(self):
        self.assertEqual(self.post("/api/memory/add", {"text": "Has a dog"}).json()["added"], 1)
        self.assertEqual(self.post("/api/memory/add", {"text": "has a dog."}).status_code, 400)
        imported = self.post("/api/memory/add", {"text": "- Lives in Goa\n- Has a dog\n- Likes tea", "import": True}).json()
        self.assertEqual((imported["added"], imported["skipped"]), (2, 1))
        first, *rest = self.client.get("/api/memory").json()["memories"]
        self.assertEqual((first["text"], first["source"], len(rest)), ("Lives in Goa", "import", 2))
        self.assertEqual(self.post(f"/api/memory/{first['id']}/update", {"text": "Lives in Pune"}).status_code, 200)
        self.assertEqual(self.post(f"/api/memory/{first['id']}/update", {"text": None}).status_code, 400)
        self.login(self.other)
        self.assertEqual(self.client.get("/api/memory").json()["memories"], [])
        for action in ("update", "delete"):
            self.assertEqual(self.post(f"/api/memory/{first['id']}/{action}", {"text": "stolen"}).status_code, 404)
        self.post("/api/memory/clear")
        self.assertEqual(len(self.saved()), 3)
        self.login(self.user)
        self.post(f"/api/memory/{first['id']}/delete")
        self.assertEqual(len(self.saved()), 2)
        self.post("/api/memory/clear")
        self.assertEqual(self.saved(), [])

    def test_limit(self):
        with patch.object(memory, "MAX_MEMORIES", 2):
            self.assertEqual(self.post("/api/memory/add", {"text": "one\ntwo\nthree", "import": True}).json()["added"], 2)
            self.assertIn("full", memory.add(self.user, "four", "chat")[0])
            self.assertEqual(self.post("/api/memory/add", {"text": "four"}).status_code, 400)


class MemorySearchTests(_ChatCase):
    """Many memories: only those that fit the question are sent."""

    def setUp(self):
        super().setUp()
        for i in range(60):
            UserMemory.objects.create(user=self.user, text=f"Filler number {i} " + "x" * 60)
        UserMemory.objects.create(user=self.user, text="Allergic to peanuts")
        self.rows = sorted(memory.load(self.user), key=lambda r: "peanuts" in r.text)      # it comes last

    @staticmethod
    def vectors(url, headers, timeout, json):
        """Food is one direction, everything else another."""
        out = [{"values": [1, 0.1] if ("peanut" in t or "snack" in t) else [0.1, 1]}
               for t in (r["content"]["parts"][0]["text"] for r in json["requests"])]
        return MagicMock(json=lambda: {"embeddings": out})

    def test_by_meaning(self):
        with patch("backend.memory.requests.post", side_effect=self.vectors) as post, patch.object(memory, "_EMBED_AT_ONCE", 100):
            picked = memory.pick(self.user, self.rows, "which snack can I bring?", "key")
            self.assertEqual(picked[0].text, "Allergic to peanuts")
            self.assertLess(len(picked), 40)
            self.assertEqual(len(post.call_args.kwargs["json"]["requests"]), 62)
            memory.pick(self.user, self.rows, "another snack?", "key")
            self.assertEqual(len(post.call_args.kwargs["json"]["requests"]), 1)        # the vectors are kept
            cache.clear()
            memory.pick(self.user, self.rows, "another snack?", "key")
            self.assertEqual(len(post.call_args.kwargs["json"]["requests"]), 1)        # also in the database
            row = next(r for r in self.rows if "peanuts" in r.text)
            memory.edit(self.user, row, "Allergic to milk")
            memory.pick(self.user, memory.load(self.user), "another snack?", "key")
            self.assertEqual(len(post.call_args.kwargs["json"]["requests"]), 2)        # a changed text needs a new one

    def test_by_words_when_google_fails(self):
        with patch("backend.memory.requests.post", side_effect=OSError) as post:
            for _ in range(2):
                self.assertEqual(memory.pick(self.user, self.rows, "am I allergic to peanut butter", "key")[0].text, "Allergic to peanuts")
        self.assertEqual(post.call_count, 1)                # not tried again for a minute

    def test_few_memories_need_no_call(self):
        with patch("backend.memory.requests.post") as post:
            self.assertEqual(memory.pick(self.user, self.rows[:3], "hi", "key"), self.rows[:3])
        post.assert_not_called()


@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views._memory_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@override_settings(RATELIMIT_ENABLE=False)
class ChatFileTests(_ChatCase):
    FILE = {"name": "notes.txt", "type": "text/plain", "dataUrl": data_url(b"The launch code name is Bluebird.")}

    def test_file_survives_a_reload(self):
        data = self.chat("summarize", mode="file_handle", files=[self.FILE])
        saved, = data["files"]
        self.assertIn("Bluebird", self.text)
        self.assertNotIn(b"Bluebird", bytes(ChatFile.objects.get().data))
        # the chat is opened again
        messages = self.client.get(f"/api/chat/history/{data['session_id']}").json()["messages"]
        self.assertEqual(messages[0]["files"], [{"id": saved["id"], "name": "notes.txt", "type": "text/plain", "available": True}])
        got = self.client.get(f"/api/files/{saved['id']}")
        self.assertEqual(got.content, b"The launch code name is Bluebird.")
        self.assertIn("attachment", got["Content-Disposition"])
        # a question about it, with only the id
        self.chat("what was the code name?", session_id=data["session_id"], send_history=messages)
        self.assertIn("Bluebird", self.histories[0][0]["content"])
        self.assertEqual(self.histories[0][0]["files"], [])
        self.assertIn("Bluebird", ChatFile.objects.get().text)
        # the first message sent again, with only the id
        self.chat("shorter", mode="file_handle", files=messages[0]["files"], edit_message_id=data["message_id"],
                  session_id=data["session_id"])
        self.assertIn("Bluebird", self.text)
        self.assertEqual(str(ChatFile.objects.get().id), saved["id"])
        self.post(f"/api/chat/history/{data['session_id']}/delete")
        self.assertEqual(ChatFile.objects.count(), 0)

    def test_nobody_else_can_read_it(self):
        saved, = self.chat("summarize", mode="file_handle", files=[self.FILE])["files"]
        self.login(self.other)
        self.assertEqual(self.client.get(f"/api/files/{saved['id']}").status_code, 404)
        self.chat("what is in it?", mode="file_handle", files=[saved])
        self.assertFalse(hasattr(self, "text") and "Bluebird" in self.text and self.prompts)
        self.chat("what was it?", send_history=[{"role": "user", "content": "x", "files": [saved]}])
        self.assertNotIn("Bluebird", json.dumps(self.histories))
        self.assertEqual(ChatFile.objects.filter(user=self.other).count(), 0)

    def test_edit_without_the_file_and_temporary_chats(self):
        data = self.chat("summarize", mode="file_handle", files=[self.FILE])
        self.chat("never mind", edit_message_id=data["message_id"], session_id=data["session_id"])
        self.assertEqual(ChatFile.objects.count(), 0)
        data = self.chat("summarize", mode="file_handle", files=[self.FILE], temporary_chat=True)
        self.assertEqual((ChatFile.objects.count(), "files" in data), (0, False))
        # in a temporary chat the page still sends the file itself with the history
        self.chat("and?", temporary_chat=True, send_history=[{"role": "user", "content": "x", "files": [self.FILE]}])
        self.assertIn("Bluebird", self.histories[0][0]["content"])

    def test_space(self):
        chat = Chat.objects.create(user=self.user, session=ChatSession.objects.create(user=self.user), input_text="a", output_text="b")
        with patch.object(chat_files, "MAX_FILE_BYTES", 20):
            self.assertIsNone(chat_files.keep(self.user, chat.history_id, [self.FILE])[0]["id"])
        size = len(chat_files._pack(b"a" * 100))
        files = [{"name": f"{c}.txt", "dataUrl": data_url(c.encode() * 100)} for c in "abc"]
        with patch.object(chat_files, "MAX_SPACE", {True: 0, False: size * 2}):
            kept = chat_files.keep(self.user, chat.history_id, files)
            self.assertEqual([f.get("why") for f in kept], [None, None, "full"])        # nothing older is thrown away
            self.assertEqual([f["name"] for f in chat_files.of_chats([chat.history_id])[chat.history_id]], ["a.txt", "b.txt"])
            # The same message again, with one file less and a new one: only what stays counts
            self.assertIsNone(chat_files.uploads_full(self.user, [kept[0], files[2]], chat.history_id))
            self.assertEqual(chat_files.uploads_full(self.user, [files[2]])["used"], size * 2)

    def test_full_upload_storage_asks_first(self):
        with patch.object(chat_files, "MAX_SPACE", {True: 0, False: 10}):
            data = self.chat("summarize", mode="file_handle", files=[self.FILE], save_files=True)
            self.assertEqual((data["status"], data["storage_full"]["space"], data["storage_full"]["limit"]), ("fail", "uploads", 10))
            self.assertEqual(Chat.objects.count(), 0)
            data = self.chat("summarize", mode="file_handle", files=[self.FILE], save_files=False)      # "Send without saving"
            self.assertEqual((data["status"], data["files"][0]["id"], data["files"][0]["why"]), ("success", None, "choice"))
            self.assertIn("Bluebird", self.text)
            data = self.chat("summarize", mode="file_handle", files=[self.FILE])                        # Zeno and voice cannot ask
            self.assertEqual((data["status"], data["files"][0]["why"]), ("success", "full"))
            self.assertEqual(self.chat("x", mode="file_handle", files=[self.FILE], save_files=True, temporary_chat=True)["status"], "success")

    def test_storage_page_and_delete(self):
        data = self.chat("summarize", mode="file_handle", files=[self.FILE])
        file_id = data["files"][0]["id"]
        page = self.client.get("/api/storage").json()
        self.assertEqual([(f["id"], f["name"], f["space"], f["chat"]) for f in page["files"]], [(file_id, "notes.txt", "uploads", data["session_id"])])
        self.assertEqual((page["spaces"]["uploads"]["used"], page["spaces"]["made"]["used"]), (page["files"][0]["size"], 0))
        for bad in ({}, {"ids": "x"}, {"ids": ["nope"]}, {"ids": []}):
            self.assertEqual(self.post("/api/files/delete", bad).status_code, 400)
        self.login(self.other)
        self.assertEqual(self.post("/api/files/delete", {"ids": [file_id]}).json()["deleted"], 0)
        self.assertEqual(self.client.get("/api/storage").json()["files"], [])
        self.login(self.user)
        self.assertEqual(self.post("/api/files/delete", {"ids": [file_id]}).json()["deleted"], 1)
        row = ChatFile.objects.get()
        self.assertEqual((row.data, row.stored, row.text), (None, 0, ""))
        messages = self.client.get(f"/api/chat/history/{data['session_id']}").json()["messages"]
        self.assertFalse(messages[0]["files"][0]["available"])
        self.chat("what was in it?", session_id=data["session_id"], send_history=messages)
        self.assertIn("has deleted it since", self.histories[-1][0]["content"])
        self.client.logout()
        self.assertEqual(self.client.get("/api/storage").status_code, 401)

    def test_bad_input(self):
        for files in ("x", [5], [{"id": "nope"}], [{"name": None, "dataUrl": "data:,"}]):
            self.assertEqual(self.chat("hi", files=files)["status"], "success")


del _ChatCase


class HerosNameTests(SimpleTestCase):
    """The product is "Heros": wrong spellings from older replies or memories are not passed on."""

    def test_wrong_spellings_become_heros(self):
        for wrong in ("HeroAI", "Hero AI", "Hero's AI", "Hero’s AI", "Heros AI", "heroai"):
            self.assertEqual(memory.heros_name(f"Main project is {wrong}."), "Main project is Heros.")

    def test_file_and_web_names_are_kept(self):
        for name in ("Hero-s-AI", "hero_ai", "hero-s-ai.alwaysdata.net", "Big Hero 6", "Heros"):
            self.assertEqual(memory.heros_name(f"see {name}"), f"see {name}")

    def test_memories_in_the_prompt_use_the_right_name(self):
        text = memory.prompt([UserMemory(text="User's main project is HeroAI")])
        self.assertIn("User's main project is Heros", text)
        self.assertNotIn("HeroAI", text)

    def test_every_assistant_is_told_its_name(self):
        for universe in (Baymax.HERO_AI_UNIVERSE, Halo.HERO_AI_UNIVERSE):
            self.assertIn('called "Heros"', universe)
