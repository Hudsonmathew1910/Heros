"""Pictures and voice: the order of the providers, looking at pictures, and making them in a chat."""
import base64
import io
import json
import os
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from PIL import Image

from backend import media_router
from backend.hero_model import Baymax
from backend.media_router import MediaError
from backend.models import ChatFile
from backend.test_chat_fixes import InlineExecutor
from backend.test_memory import ChatFileTests, data_url
from backend.toolbox import Toolbox

ASK = "backend.media_router.requests.request"
_ChatCase = ChatFileTests.__base__       # logs in and has chat()
del ChatFileTests                       # or its tests would run here again


def picture(kind="PNG", size=(40, 30), **more):
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, kind, **more)
    return out.getvalue()


def answer(status=200, body=None, content=b""):
    r = MagicMock(status_code=status, ok=status < 400, content=content)
    r.json.return_value = body
    return r


def order(*pairs):
    return patch("backend.llm_registry.media_models", return_value=list(pairs))


class RouterTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def providers(self, *workers):
        """Runs the router with (name, result or error) pairs; returns (what came back, who was asked)."""
        asked = []

        def make(name, result):
            def work(key, model):
                asked.append(name)
                if isinstance(result, Exception):
                    raise result
                return result
            return work
        with order(*[(n, "m") for n, _ in workers]), patch("backend.media_router._keys", return_value=["k"]):
            try:
                return media_router._route("image", {n: make(n, r) for n, r in workers}), asked
            except MediaError:
                return None, asked

    def test_next_one_takes_over_and_a_busy_one_rests(self):
        busy = media_router._Failed("status 429", 600)
        self.assertEqual(self.providers(("cloudflare", busy), ("pollinations", b"x")), (b"x", ["cloudflare", "pollinations"]))
        self.assertEqual(self.providers(("cloudflare", busy), ("pollinations", b"x")), (b"x", ["pollinations"]))

    def test_all_kinds_of_failure_go_on(self):
        for problem in (requests.ConnectionError("secret-address"), KeyError("choices"), None, b""):
            cache.clear()
            with self.assertLogs("backend.media_router", "WARNING") as logs:
                self.assertEqual(self.providers(("cloudflare", problem), ("pollinations", b"x"))[0], b"x")
            self.assertNotIn("secret-address", "".join(logs.output))

    def test_resting_ones_are_still_tried_when_nothing_else_is_left(self):
        busy = media_router._Failed("status 429", 600)
        self.assertEqual(self.providers(("cloudflare", busy)), (None, ["cloudflare"]))
        self.assertEqual(self.providers(("cloudflare", b"x")), (b"x", ["cloudflare"]))

    def test_without_a_key_a_provider_is_skipped(self):
        with order(("cloudflare", "m")), patch.dict(os.environ, {"Cloudflare_Test": ""}), patch(ASK) as ask:
            self.assertRaises(MediaError, media_router.draw, "a cat")
        ask.assert_not_called()

    def test_the_real_order_only_names_providers_that_exist(self):
        from backend.llm_registry import media_models
        for kind in ("vision", "image", "voice", "voice_live"):
            for provider, _ in media_models(kind):
                self.assertIn(provider, {**media_router.KEYS, "edge": 0, "google": 0})


class PictureTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_types_come_from_the_content(self):
        for kind, mime in media_router.PICTURES.items():
            self.assertEqual(media_router.picture_type(picture(kind)), mime)
        for fake in (b"", b"<svg onload=alert(1)>", b"<html>", b"%PDF-1.7", b"RIFF1234WAVE"):
            self.assertEqual(media_router.picture_type(fake), "")

    def test_only_a_clean_small_copy_is_sent(self):
        exif = Image.Exif()
        exif[0x010E] = "my home address"
        copy = media_router._as_jpeg(picture("JPEG", (3000, 1000), exif=exif), 1600)
        self.assertNotIn(b"my home address", copy)
        self.assertEqual(Image.open(io.BytesIO(copy)).size, (1600, 533))
        for bad in (b"", b"<svg/>", picture()[:60]):
            self.assertRaises(MediaError, media_router._as_jpeg, bad, 1600)
        with patch.object(media_router, "MAX_PIXELS", 100):
            self.assertRaisesMessage(MediaError, "too large", media_router._as_jpeg, picture(), 1600)

    def test_see_falls_back_and_remembers(self):
        ok = answer(body={"choices": [{"message": {"content": "a red square"}}]})
        account = answer(body={"result": [{"id": "acc"}]})
        with order(("gemini", "g"), ("cloudflare", "c")), patch(ASK, side_effect=[answer(429), answer(429), answer(429), account, ok]) as ask, \
                patch("backend.media_router._keys", side_effect=lambda p, own=(): ["1", "2", "3"] if p == "gemini" else ["k"]):
            self.assertEqual(media_router.see(picture(), "what colour?"), "a red square")
            self.assertEqual(media_router.see(picture(), "what colour?"), "a red square")
        self.assertEqual(ask.call_count, 5)
        self.assertIn("/accounts/acc/ai/", ask.call_args.args[1])
        self.assertIn("what colour?", json.dumps(ask.call_args.kwargs["json"]))

    def test_own_gemini_key_comes_first(self):
        reply = answer(body={"candidates": [{"content": {"parts": [{"text": "red"}]}}]})
        with order(("gemini", "g")), patch(ASK, return_value=reply) as ask:
            media_router.see(picture(), gemini_keys=["mine"])
        self.assertEqual(ask.call_args.kwargs["headers"]["x-goog-api-key"], "mine")

    def test_draw(self):
        body = {"result": {"image": base64.b64encode(picture("JPEG")).decode()}}
        with order(("cloudflare", "c")), patch(ASK, side_effect=[answer(body={"result": [{"id": "a"}]}), answer(body=body)]):
            self.assertEqual(media_router.picture_type(media_router.draw("a cat")), "image/jpeg")
        with patch(ASK) as ask:
            for prompt in ("", "  ", "a nude person", "NSFW art"):
                self.assertRaises(MediaError, media_router.draw, prompt)
        ask.assert_not_called()

    def test_an_error_page_is_not_a_picture(self):
        with order(("pollinations", "p")), patch(ASK, return_value=answer(content=b"<html>busy")):
            self.assertRaises(MediaError, media_router.draw, "a cat")


class VideoTests(SimpleTestCase):
    MP4 = b"\0\0\0\x20ftypisom" + b"\0" * 50

    def film(self, *answers, prompt="a boat", **more):
        with patch(ASK, side_effect=list(answers)) as self.ask, patch("backend.media_router.time.sleep"):
            return media_router.film(prompt, "mine", **more)

    def test_made_with_the_users_key_only(self):
        states = [answer(body={"data": {"id": "j"}}), answer(body={"data": {"status": "processing"}}),
                  answer(body={"data": {"status": "completed", "outputs": ["https://cdn.example/v.mp4"]}}), answer(content=self.MP4)]
        self.assertEqual(self.film(*states), self.MP4)
        sent = [c.kwargs["headers"].get("Authorization") for c in self.ask.call_args_list]
        self.assertEqual(sent, ["Bearer mine"] * 3 + [None])        # the file's address never gets the key

    def test_sound_or_more_seconds_use_the_other_model(self):
        done = [answer(body={"data": {"id": "j"}}), answer(body={"data": {"status": "completed", "outputs": ["https://cdn.example/v.mp4"]}}),
                answer(content=self.MP4)]
        for more, name, seconds in (({}, "wan", 5), ({"sound": True}, "p-video", 5), ({"seconds": 60}, "p-video", 10)):
            self.film(*done, **more)
            start = self.ask.call_args_list[0]
            self.assertIn(name, start.args[1])
            self.assertEqual((start.kwargs["json"]["duration"], start.kwargs["json"].get("save_audio", False)), (seconds, name == "p-video"))

    def test_problems_are_explained(self):
        self.assertRaisesMessage(MediaError, "refused your key", self.film, answer(401))
        self.assertRaisesMessage(MediaError, "credit may be used up", self.film, answer(402))
        self.assertRaises(MediaError, self.film, prompt="nude dance")
        self.ask.assert_not_called()


class VoiceTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_bare_samples_become_a_wav(self):
        part = {"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": base64.b64encode(b"\0\1" * 50).decode()}}
        with order(("gemini", "g")), patch(ASK, return_value=answer(body={"candidates": [{"content": {"parts": [part]}}]})):
            sound, kind = media_router.speak("hello")
        self.assertEqual((sound[:4], sound[8:12], kind), (b"RIFF", b"WAVE", "audio/wav"))

    def test_a_voice_file_has_limits(self):
        with patch("backend.media_router.speak", return_value=(b"<html>", "audio/mpeg")) as speak:
            self.assertRaisesMessage(MediaError, "too long", media_router.narrate, "a" * 1501)
            self.assertRaises(MediaError, media_router.narrate, " ")
            speak.assert_not_called()
            self.assertRaisesMessage(MediaError, "cannot be played", media_router.narrate, "hello")

    def test_the_english_voice_does_not_read_other_scripts(self):
        with order(("cloudflare", "c"), ("google", "")), patch("backend.media_router._google", return_value=b"mp3"), patch(ASK) as ask:
            self.assertEqual(media_router.speak("வணக்கம், how are you")[0], b"mp3")
            ask.assert_not_called()

    def test_quick_order_for_conversations_and_other_voices(self):
        for more, kind in (({}, "voice"), ({"live": True}, "voice_live"), ({"voice": "en-GB-RyanNeural"}, "voice_live")):
            with patch("backend.media_router._route", return_value=(b"", "")) as route:
                media_router.speak("hi", **more)
            self.assertEqual(route.call_args.args[0], kind)


class ToolboxTests(SimpleTestCase):
    def test_a_video_needs_the_users_own_key(self):
        film, prompts = MagicMock(return_value=b"MP4"), []
        more = dict(connectors=True, draw=lambda p: b"", film=film)
        self.assertNotIn("- @video", Toolbox(**more).with_router("make a video"))
        self.assertIn("connects their own WaveSpeed key", Toolbox(**more).with_router("make a video"))
        Toolbox(**more, forced=["video"]).answer("@video a boat", "x", lambda p: prompts.append(p) or "ok")
        film.assert_not_called()
        self.assertIn("could NOT be made. Tell the user why: Connect your own WaveSpeed key", prompts[0])
        tools = Toolbox(**more, tokens={"video": "mine"})
        self.assertIn("- @video", tools.with_router("make a video"))
        tools.run(["@video a boat", "@video a car"])                # each one costs money: one per message
        self.assertEqual((film.call_count, film.call_args.args[1], len(tools.pictures)), (1, "mine", 1))
        self.assertIn("is 5 seconds long, 480p and without sound", "".join(tools._drawn))

    def test_what_kind_of_video_the_user_wants(self):
        for asked, line, wish in (("video of a boat", "a boat", (False, 5)), ("a 10-second video", "a boat", (False, 10)),
                                  ("video with audio of a dog", "a dog", (True, 5)), ("8 sec clip with music", "x, 3 seconds", (True, 8)),
                                  ("make it again", "with sound: a dog barks", (True, 5)),
                                  ("video of a dog without sound", "with sound: a dog", (False, 5)),
                                  ("a silent video of a singer", "a singer", (False, 5))):
            self.assertEqual(Toolbox(user_text=asked)._video_wish(line), wish, asked)

    def test_a_voice_over_speaks_the_exact_words(self):
        say, prompts = MagicMock(return_value=b"MP3"), []
        tools = Toolbox(connectors=True, say=say, user_text="voice for this")
        tools.user_name = "Sam"
        self.assertIn("- @voice", tools.with_router("voice for this"))
        self.assertNotIn("- @voice", Toolbox(connectors=True).with_router("voice for this"))
        tools.answer("@voice Hello Sam. Are you ready?", "voice for this", lambda p: prompts.append(p) or "Here it is!")
        say.assert_called_once_with("Hello Sam. Are you ready?")
        self.assertIn("already made this voice-over", prompts[0])
        self.assertNotIn("found nothing", prompts[0])

    def test_a_voice_over_of_an_earlier_message_uses_its_own_text(self):
        say = MagicMock(return_value=b"MP3")
        tools = Toolbox(connectors=True, say=say, user_text="voice for this")
        tools.history = [{"role": "user", "content": "One.\n\nTwo."}, {"role": "assistant", "content": "**Nice** script!"}]
        replies = iter(["@voice One. Two. Again.", "never used"])       # it asks again instead of replying
        self.assertEqual(tools.answer("@voice LAST_MESSAGE", "voice for this", lambda p: next(replies)), "Here it is!")
        say.assert_called_once_with("One. Two.")
        tools.run(["@voice LAST_REPLY"])
        self.assertEqual(say.call_args.args, ("Nice script!",))

    def test_the_request_itself_is_not_spoken(self):
        say = MagicMock(return_value=b"MP3")
        for line in ("@voice", "@voice Read it aloud"):
            Toolbox(connectors=True, say=say, user_text="read it aloud").run([line])
        say.assert_not_called()
        Toolbox(connectors=True, say=say, user_text="Hello there", forced=["voice"]).run(["@voice Hello there"])     # typed as @voice Hello there
        say.assert_called_once_with("Hello there")

    def test_a_script_in_several_lines_or_without_the_keyword(self):
        from backend.search_router import get_search_queries as queries
        self.assertEqual(queries("@voice Hello.\n\nAre you ready?"), ["@voice Hello. Are you ready?"])
        self.assertEqual(queries("SEARCH_REQUIRED: @voice One.\nTwo.\nSEARCH_REQUIRED: @image a cat"), ["@voice One. Two.", "@image a cat"])
        self.assertEqual(queries("Type @voice and a text."), [])

    def test_only_offered_where_it_can_be_shown(self):
        self.assertIn("@image", Toolbox(connectors=True, draw=lambda p: b"").with_router("draw a cat"))
        self.assertNotIn("@image", Toolbox(connectors=True).with_router("draw a cat"))
        self.assertEqual(Toolbox(connectors=True, forced=["image"]).forced, [])

    def test_picture_is_made_and_the_ai_only_hears_of_it(self):
        prompts, steps = [], []
        tools = Toolbox(connectors=True, draw=lambda p: b"JPG", on_step=steps.append, user_text="draw a cat")
        self.assertEqual(tools.answer("@image a ginger cat", "draw a cat", lambda p: prompts.append(p) or "Here it is!"), "Here it is!")
        self.assertEqual(tools.pictures, [{"prompt": "a ginger cat", "data": b"JPG"}])
        self.assertIn("already made this picture", prompts[0])
        self.assertNotIn("found nothing", prompts[0])
        self.assertEqual((tools.evidence, steps[-1]["kind"], steps[-1]["state"]), ("", "picture", "done"))

    def test_a_failure_is_explained_and_never_searched(self):
        prompts = []
        tools = Toolbox(connectors=True, draw=MagicMock(side_effect=MediaError("All busy.")))
        with patch("backend.models_task.web_search.perform_web_search") as search:
            tools.answer("@image a cat", "draw a cat", lambda p: prompts.append(p) or "Sorry")
        search.assert_not_called()
        self.assertIn("could NOT be made. Tell the user why: All busy.", prompts[0])

    def test_at_most_two(self):
        draw = MagicMock(return_value=b"JPG")
        tools = Toolbox(connectors=True, draw=draw)
        tools.run(["@image a", "@image b", "@image c"])
        self.assertEqual((draw.call_count, len(tools.pictures)), (2, 2))


@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views._memory_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@override_settings(RATELIMIT_ENABLE=False)
class ChatPictureTests(_ChatCase):
    def draw(self, message="draw a cat", image=None, **body):
        """Like chat(), with an AI that asks for a picture first."""
        replies, self.sent, self.histories = iter(["SEARCH_REQUIRED: @image a ginger cat", "Here is your cat!", "x", "x"]), [], []

        def ai(baymax, model, text, *args, **kwargs):
            self.sent.append(text)
            self.histories.append(baymax.chat_history)
            return next(replies)
        with patch.object(Baymax, "_with_fallback", ai), patch("backend.media_router.draw", return_value=image or picture("JPEG")):
            return self.post("/api/chat", {"message": message, "mode": "text", **body}).json()

    def test_made_saved_shown_again_and_remembered(self):
        data = self.draw()
        made, = data["pictures"]
        self.assertEqual(data["reply"], "Here is your cat!")
        self.assertTrue(made["dataUrl"].startswith("data:image/jpeg;base64,"))
        self.assertNotIn("dataUrl", json.dumps(data["steps"]))
        messages = self.client.get(f"/api/chat/history/{data['session_id']}").json()["messages"]
        self.assertEqual((messages[0]["files"], [f["id"] for f in messages[1]["files"]]), ([], [made["id"]]))
        got = self.client.get(f"/api/files/{made['id']}")
        self.assertEqual((got["Content-Type"], got.content), ("image/jpeg", picture("JPEG")))
        with patch("backend.media_router.see") as see:
            self.chat("make it blue", session_id=data["session_id"], send_history=messages)
        see.assert_not_called()
        self.assertIn("You made a picture here: a ginger cat", self.histories[0][1]["content"])
        self.login(self.other)
        self.assertEqual(self.client.get(f"/api/files/{made['id']}").status_code, 404)

    def test_editing_the_message_replaces_the_picture(self):
        data = self.draw()
        again = self.draw(edit_message_id=data["message_id"], session_id=data["session_id"])
        self.assertEqual([str(f.id) for f in ChatFile.objects.all()], [again["pictures"][0]["id"]])
        self.chat("never mind", edit_message_id=data["message_id"], session_id=data["session_id"])
        self.assertEqual(ChatFile.objects.count(), 0)

    def test_a_video_is_kept_and_sent_in_parts(self):
        data = self.draw(image=VideoTests.MP4)
        made, = data["pictures"]
        self.assertEqual((made["type"], made["name"]), ("video/mp4", "heros-video-1.mp4"))
        url = f"/api/files/{made['id']}"
        self.assertEqual(self.client.get(url)["Content-Type"], "video/mp4")
        part = self.client.get(url, headers={"Range": "bytes=4-7"})
        self.assertEqual((part.status_code, part.content, part["Content-Range"]), (206, b"ftyp", f"bytes 4-7/{len(VideoTests.MP4)}"))
        for odd in ("bytes=9999-", "bytes=9-2", "bytes=-5", "x"):
            self.assertEqual(self.client.get(url, headers={"Range": odd}).status_code, 200)

    def test_a_voice_over_is_kept_and_can_be_played(self):
        for sound, kind, name in ((b"\xff\xf3" + b"0" * 20, "audio/mpeg", "heros-voice-1.mp3"),
                                  (media_router._wav(b"\0\1" * 9, 24_000), "audio/wav", "heros-voice-1.wav")):
            made, = self.draw(image=sound)["pictures"]
            self.assertEqual((made["type"], made["name"]), (kind, name))
            got = self.client.get(f"/api/files/{made['id']}")
            self.assertEqual((got["Content-Type"], got.content), (kind, sound))

    def test_too_big_is_explained(self):
        r = self.client.post("/api/chat", "{}", content_type="application/json", CONTENT_LENGTH=str(21 * 1024 * 1024))
        self.assertEqual(r.status_code, 413)
        self.assertIn("too big", r.json()["message"])

    def test_temporary_chat_keeps_nothing(self):
        made, = self.draw(temporary_chat=True)["pictures"]
        self.assertEqual((made["id"], ChatFile.objects.count()), (None, 0))

    @override_settings(RATELIMIT_ENABLE=True)
    def test_limit_of_the_day(self):
        from django.core.cache import caches
        caches["ratelimit"].clear()
        with patch("backend.views.PICTURES_PER_DAY", 1), patch("django_ratelimit.core._get_window", return_value=2_000_000_000):
            self.assertIn("pictures", self.draw())
            self.assertNotIn("pictures", self.draw())
        self.assertIn("the limit", self.sent[-1])
        caches["ratelimit"].clear()

    def test_guests_and_voice_cannot(self):
        self.assertNotIn("pictures", self.draw(mode="Voice Chat"))
        self.client.logout()
        self.assertNotIn("pictures", self.draw())

    def test_question_about_a_photo(self):
        photo = {"name": "Photo.JPG", "type": "image/jpeg", "dataUrl": data_url(picture("JPEG"), "image/jpeg")}
        with patch("backend.media_router.see", return_value="a red square") as see:
            data = self.chat("what colour is it?", mode="file_handle", files=[photo])
        self.assertEqual(see.call_args.args[1], "what colour is it?")
        self.assertIn("a red square", self.text)
        self.assertNotIn("Cover ALL sections", self.text)
        # later, only the id is sent. A failure must not be saved as "nothing in it"
        history = self.client.get(f"/api/chat/history/{data['session_id']}").json()["messages"]
        with patch("backend.media_router.see", side_effect=MediaError("busy")):
            self.chat("and the shape?", session_id=data["session_id"], send_history=history)
        self.assertIsNone(ChatFile.objects.get().text)
        with patch("backend.media_router.see", return_value="a red square"):
            self.chat("and the shape?", session_id=data["session_id"], send_history=history)
        self.assertIn("a red square", self.histories[0][0]["content"])

    def test_a_photo_that_cannot_be_read_is_explained(self):
        fake = {"name": "x.png", "type": "image/png", "dataUrl": data_url(b"<svg onload=alert(1)>", "image/png")}
        self.assertIn("not a picture that Heros can open", self.chat("what is it?", mode="file_handle", files=[fake])["reply"])

    def test_voice_api(self):
        with patch("backend.media_router.speak", return_value=(b"snd", "audio/wav")) as speak:
            r = self.post("/api/tts", {"text": "hi"})
            self.assertEqual((r.content, r["Content-Type"], speak.call_args.args[2]), (b"snd", "audio/wav", False))
            self.post("/api/tts", {"text": "hi", "live": True})
            self.assertTrue(speak.call_args.args[2])
            self.client.logout()
            self.post("/api/tts", {"text": "hi"})
            self.assertTrue(speak.call_args.args[2])
        with patch("backend.media_router.speak", side_effect=MediaError("busy")):
            self.assertEqual(self.post("/api/tts", {"text": "hi"}).status_code, 503)
