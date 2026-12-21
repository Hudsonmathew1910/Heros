"""Pictures and voice: the order of the providers, looking at pictures, and making them in a chat."""
import base64
import io
import json
from dataclasses import replace
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from PIL import Image

from backend import media_router
from backend.hero_model import Baymax
from backend.media_router import MediaError
from backend.connectors import CONNECTORS
from backend.encryption import encrypt_api_key
from backend.models import Api, ChatFile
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
        with order(*[(n, "m") for n, _ in workers]):
            try:
                return media_router._route("image", {n: make(n, r) for n, r in workers}, {n: ("k",) for n, _ in workers}), asked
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

    def test_the_real_order_only_names_providers_that_exist(self):
        from backend.llm_registry import media_models
        for kind in (*media_router.KINDS, "video_sound"):
            for provider, _ in media_models(kind):
                self.assertTrue(provider in media_router._KEYLESS or kind.removesuffix("_sound") in CONNECTORS[provider].makes)
        for connector in CONNECTORS.values():
            for kind in connector.makes if connector.account else ():
                self.assertTrue(connector.id in media_router.makers(kind) or media_models(f"{connector.id}_{kind}"))
        for kind in ("vision", "read_aloud", "voice_live"):
            for provider, _ in media_models(kind):
                self.assertIn(provider, ("gemini", "cloudflare", "edge", "google"))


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

    def test_see_falls_back_to_the_users_cloudflare(self):
        ok = answer(body={"choices": [{"message": {"content": "a red square"}}]})
        account = answer(body={"result": [{"id": "acc"}]})
        with order(("gemini", "g"), ("cloudflare", "c")), patch(ASK, side_effect=[answer(429)] * 2 + [account, ok]) as ask:
            self.assertEqual(media_router.see(picture(), "what colour?", ["mine"], {"cloudflare": "cf"}), "a red square")
            self.assertEqual(media_router.see(picture(), "what colour?"), "a red square")
        self.assertEqual(ask.call_args_list[0].kwargs["headers"]["x-goog-api-key"], "mine")       # then the ones of Heros
        self.assertEqual(ask.call_args.kwargs["headers"]["Authorization"], "Bearer cf")
        self.assertIn("/accounts/acc/ai/", ask.call_args.args[1])
        self.assertIn("what colour?", json.dumps(ask.call_args.kwargs["json"]))

    def test_only_gemini_watches_and_listens(self):
        reply = answer(body={"candidates": [{"content": {"parts": [{"text": "A boat."}]}}]})
        with order(("gemini", "g"), ("cloudflare", "c")), patch(ASK, return_value=reply) as ask:
            self.assertEqual(media_router.see(VideoTests.MP4), "A boat.")
            self.assertEqual(ask.call_args.kwargs["json"]["contents"][0]["parts"][1]["inline_data"]["mime_type"], "video/mp4")
            ask.return_value = answer(429)
            with self.assertRaises(MediaError) as e:
                media_router.see(b"ID3 sound", keys={"cloudflare": "k"})
        self.assertEqual(e.exception.connect, ())
        self.assertNotIn("cloudflare", str(ask.call_args_list))

    def test_see_offers_cloudflare_when_gemini_is_used_up(self):
        with order(("gemini", "g"), ("cloudflare", "c")), patch(ASK, return_value=answer(429)):
            with self.assertRaisesMessage(MediaError, "connect your own free Cloudflare account") as e:
                media_router.see(picture())
            self.assertEqual(e.exception.connect, ("cloudflare",))
            with self.assertRaisesMessage(MediaError, "Cloudflare got too many requests") as e:
                media_router.see(picture(), keys={"cloudflare": "cf"})
            self.assertEqual(e.exception.connect, ())

    def test_draw(self):
        body = {"result": {"image": base64.b64encode(picture("JPEG")).decode()}}
        with order(("cloudflare", "c")), patch(ASK, side_effect=[answer(body={"result": [{"id": "a"}]}), answer(body=body)]):
            self.assertEqual(media_router.picture_type(media_router.make("image", "a cat", {"cloudflare": "k"})), "image/jpeg")
        with patch(ASK) as ask:
            for prompt in ("", "  ", "a nude person", "NSFW art", "a cat"):     # the last one: nothing is connected
                self.assertRaises(MediaError, media_router.make, "image", prompt, {})
        ask.assert_not_called()

    def test_an_error_page_is_not_a_picture(self):
        with order(("pollinations", "p")), patch(ASK, return_value=answer(content=b"<html>busy")):
            self.assertRaises(MediaError, media_router.make, "image", "a cat", {"pollinations": "k"})


class VideoTests(SimpleTestCase):
    MP4 = b"\0\0\0\x20ftypisom" + b"\0" * 50

    def film(self, *answers, prompt="a boat", **more):
        with patch(ASK, side_effect=list(answers)) as self.ask, patch("backend.media_router.time.sleep"):
            return media_router.make("video", prompt, {"wavespeed": "mine"}, **more)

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
            cache.clear()
            self.assertIn(name, start.args[1])
            self.assertEqual((start.kwargs["json"]["duration"], start.kwargs["json"].get("save_audio", False)), (seconds, name == "p-video"))

    def test_problems_are_explained(self):
        self.assertRaisesMessage(MediaError, "refused your key", self.film, answer(401))
        money = lambda has: (answer(body={"data": {"balance": has}}), answer(body={"data": {"unit_price": 0.2}}))
        self.assertRaisesMessage(MediaError, "costs $0.20, and your WaveSpeed credit is $0.14. Add credit at wavespeed.ai, or ask", self.film, answer(400), *money(0.14))
        self.assertRaisesMessage(MediaError, "It says: Prompt not allowed", self.film,
                                 answer(400, body={"message": "Prompt not allowed"}), *money(5))
        self.assertRaisesMessage(MediaError, "try again in a few minutes", self.film, answer(500), answer(500))
        self.assertRaises(MediaError, self.film, prompt="nude dance")
        self.ask.assert_not_called()


class AccountTests(SimpleTestCase):
    """What the user hears when an account is missing, refused or used up, and which ones they can connect."""

    def setUp(self):
        cache.clear()

    def problem(self, kind, text, keys, *answers, only=""):
        with patch(ASK, side_effect=list(answers)) as self.ask, self.assertRaises(MediaError) as e:
            media_router.make(kind, text, keys, only)
        return str(e.exception), e.exception.connect

    def test_nothing_connected(self):
        for kind, able in (("image", ("cloudflare", "pollinations", "wavespeed")), ("video", ("wavespeed",)),
                           ("voice", ("cloudflare", "pollinations", "elevenlabs")), ("sound", ("elevenlabs",))):
            text, connect = self.problem(kind, "hello", {"gemini": "x"})
            self.assertEqual(connect, able)
            self.assertIn("connected yet", text)
        self.ask.assert_not_called()

    def test_only_the_one_that_was_named(self):
        text, connect = self.problem("image", "a cat", {"cloudflare": "k"}, only="pollinations")
        self.assertEqual(connect, ("pollinations",))
        self.ask.assert_not_called()

    def test_limits_say_what_is_used_up(self):
        account = answer(body={"result": [{"id": "a"}]})
        used_up = answer(429, {"errors": [{"code": 4006, "message": "you have used up your daily free allocation of 10,000 neurons"}]})
        text, connect = self.problem("image", "a cat", {"cloudflare": "k"}, account, used_up)
        self.assertIn("starts again at 00:00 UTC", text)
        self.assertEqual(connect, ("pollinations", "wavespeed"))
        self.assertIn("too many requests", self.problem("image", "a cat", {"cloudflare": "k"}, answer(429, {}))[0])
        self.assertIn("balance is used up", self.problem("image", "a cat", {"pollinations": "k"}, answer(402, {}))[0])
        left = answer(body={"character_count": 9990, "character_limit": 10000, "next_character_count_reset_unix": 1738356858})
        voices = answer(body={"voices": [{"voice_id": "v"}]})
        for status, detail in ((401, {"status": "quota_exceeded", "message": "x"}), (402, {"code": "insufficient_credits", "message": "x"})):
            cache.clear()
            text, _ = self.problem("voice", "hi", {"elevenlabs": "k"}, voices, answer(status, {"detail": detail}), left)
            self.assertIn("You have 10 left, and get new ones on 31 January", text)

    def test_a_refused_key_can_be_entered_again(self):
        text, connect = self.problem("sound", "rain", {"elevenlabs": "k"}, answer(401, {"detail": {"status": "invalid_api_key", "message": "x"}}))
        self.assertEqual((text, connect), ("ElevenLabs refused your key. Connect it again below.", ("elevenlabs",)))
        text, connect = self.problem("sound", "rain", {"elevenlabs": "k"}, answer(401, {"detail": {"status": "missing_permissions", "message": "x"}}))
        self.assertIn("not allowed to do this", text)
        broken = answer(400, {"errors": [{"code": 6003, "message": "Invalid request headers"}]})
        self.assertIn("refused your key", self.problem("image", "a cat", {"cloudflare": "k"}, broken)[0])

    def test_all_reasons_when_several_fail(self):
        text, _ = self.problem("image", "a cat", {"cloudflare": "k", "pollinations": "p"}, answer(401), answer(402))
        self.assertIn("- Cloudflare refused your key", text)
        self.assertIn("- Your Pollinations balance", text)


class VoiceTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_bare_samples_become_a_wav(self):
        part = {"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": base64.b64encode(b"\0\1" * 50).decode()}}
        with order(("gemini", "g")), patch.dict("os.environ", {"Gemini_K1": "k"}), \
                patch(ASK, return_value=answer(body={"candidates": [{"content": {"parts": [part]}}]})):
            sound, kind = media_router.speak("hello")
        self.assertEqual((sound[:4], sound[8:12], kind), (b"RIFF", b"WAVE", "audio/wav"))

    def test_a_voice_file_has_limits(self):
        keys = {"pollinations": "k"}
        with patch(ASK) as ask:
            self.assertRaisesMessage(MediaError, "too long", media_router.make, "voice", "a" * 1501, keys)
            self.assertRaises(MediaError, media_router.make, "voice", " ", keys)
            ask.assert_not_called()
        with patch(ASK, return_value=answer(content=b"<html>")):
            self.assertRaisesMessage(MediaError, "did not answer", media_router.make, "voice", "hello", keys)

    def test_the_english_voice_does_not_read_other_scripts(self):
        tamil = "வணக்கம், how are you"
        with patch(ASK, return_value=answer(content=b"ID3 sound")) as ask:
            for keys, only in (({"cloudflare": "k"}, ""), ({"cloudflare": "k", "pollinations": "p"}, "cloudflare"), ({}, "")):
                self.assertRaisesMessage(MediaError, "only speaks English", media_router.make, "voice", tamil, keys, only)
            ask.assert_not_called()
            self.assertEqual(media_router.make("voice", tamil, {"cloudflare": "k", "pollinations": "p"}), b"ID3 sound")
        self.assertIn("pollinations", ask.call_args.args[1])

    def test_elevenlabs(self):
        voices, sound = answer(body={"voices": [{"voice_id": "v1"}]}), answer(content=b"ID3 sound")
        with patch(ASK, side_effect=[voices, sound, sound]) as ask:
            self.assertEqual(media_router.make("voice", "வணக்கம்", {"elevenlabs": "k"}), b"ID3 sound")
            self.assertEqual(media_router.make("sound", "rain", {"elevenlabs": "k"}), b"ID3 sound")
        self.assertTrue(ask.call_args_list[1].args[1].endswith("/v1/text-to-speech/v1"))
        self.assertTrue(ask.call_args.args[1].endswith("/v1/sound-generation"))
        self.assertEqual(ask.call_args.kwargs["headers"], {"xi-api-key": "k"})

    def test_quick_order_for_conversations_and_other_voices(self):
        for more, kind in (({}, "read_aloud"), ({"live": True}, "voice_live"), ({"voice": "en-GB-RyanNeural"}, "voice_live")):
            with patch("backend.media_router._route", return_value=(b"", "")) as route:
                media_router.speak("hi", **more)
            self.assertEqual(route.call_args.args[0], kind)


class ToolboxTests(SimpleTestCase):
    def test_one_video_for_a_message(self):
        make = MagicMock(return_value=b"MP4")
        tools = Toolbox(connectors=True, make=make)
        self.assertIn("- @video", tools.with_router("make a video"))
        tools.run(["@video a boat", "@video a car"])                # each one costs money
        self.assertEqual((make.call_args.args, len(tools.pictures)), (("video", "a boat", "", False, 5), 1))
        self.assertIn("is 5 seconds long, 480p and without sound", "".join(tools._drawn))

    def test_what_is_not_connected_is_offered_without_an_ai(self):
        make, final = MagicMock(), MagicMock()
        for name, text, able in (("image", "a cat", ["cloudflare", "pollinations", "wavespeed"]), ("wavespeed", "a cat", ["wavespeed"]),
                                 ("elevenlabs", "", ["elevenlabs"]), ("notion", "tasks", ["notion"])):
            tools = Toolbox(connectors=True, make=make, forced=[name], user_text=text)
            self.assertIn("below", tools.ask_back())
            self.assertEqual([(c["id"], c["action"], c["again"]) for c in tools.connect], [(i, "token", False) for i in able])
            self.assertTrue(all(c["token_url"].startswith("https://") for c in tools.connect))
        self.assertEqual(Toolbox(connectors=True, make=make, forced=["image"], user_text="a cat", tokens={"pollinations": "k"}).ask_back(), "")
        self.assertIn("in Settings > Skills", Toolbox(connectors=True, card=False, forced=["notion"], user_text="x").ask_back())
        # picked by the AI
        tools = Toolbox(connectors=True, make=MagicMock(side_effect=MediaError("Connect one below.", ["wavespeed"])))
        self.assertEqual(tools.answer("@video a boat", "x", final), "Connect one below.")
        self.assertEqual(tools.connect[0]["id"], "wavespeed")
        final.assert_not_called()

    def test_a_service_by_its_name(self):
        make = MagicMock(return_value=b"x")
        keys = {i: "k" for i in ("cloudflare", "pollinations", "wavespeed", "elevenlabs")}
        for name, line, asked, want in (
                ("cloudflare", "image: a cat", "a cat", ("image", "a cat")), ("cloudflare", "voice: Hello", "say hello", ("voice", "Hello")),
                ("elevenlabs", "Sound effect: rain", "rain", ("sound", "rain")), ("elevenlabs", "rain", "the sound of rain", ("sound", "rain")),
                ("elevenlabs", "Hello there", "Hello there", ("voice", "Hello there")), ("pollinations", "a cat", "a cat", ("image", "a cat")),
                ("wavespeed", "a cat", "a picture of a cat", ("image", "a cat")), ("wavespeed", "a cat", "a cat", ("video", "a cat"))):
            tools = Toolbox(connectors=True, make=make, tokens=keys, forced=[name], user_text=asked)
            self.assertEqual(tools.ask_back(), "")
            tools.run([f"@{name} {line}"])
            self.assertEqual(make.call_args.args[:3], (*want, name), line)
        make.reset_mock()
        tools = Toolbox(connectors=True, make=make, tokens=keys, forced=["cloudflare"], user_text="a video of a cat")
        self.assertIn("cannot make videos", tools.answer("@cloudflare image: a cat", "x", lambda p: "ok"))
        make.assert_not_called()
        # the AI only hears of @image and the like
        menu = Toolbox(connectors=True, make=make, tokens=keys).with_router("draw a cat")
        self.assertIn("- @sound", menu)
        self.assertNotIn("- @cloudflare", menu)

    def test_the_word_for_the_name_of_the_file(self):
        make = MagicMock(return_value=b"x")
        for tool, line, asked, word, text in (
                ("image", "(kite) a vibrant red kite", "draw a red kite", "kite", "a vibrant red kite"),
                ("image", "a vibrant red kite in the sky", "draw a red kite", "kite", "a vibrant red kite in the sky"),
                ("cloudflare", "image: (sun-set) a sunset", "a sunset", "sun", "a sunset"),
                ("video", "(boat) with sound: a boat", "a video", "boat", "with sound: a boat"),
                ("voice", "(greeting) வணக்கம்", "say it in Tamil", "greeting", "வணக்கம்"), ("voice", "வணக்கம்", "say hello in Tamil", "voice", "வணக்கம்"),
                ("voice", "(yes) of course", "@voice (yes) of course", "yes", "(yes) of course"),
                ("image", "(../../x) a cat", "a cat", "cat", "(../../x) a cat")):
            tools = Toolbox(connectors=True, make=make, user_text=asked)
            tools.run([f"@{tool} {line}"])
            self.assertEqual((tools.pictures[0]["word"], tools.pictures[0]["prompt"]), (word, text), line)

    def test_limits_and_refused_tokens_of_other_connectors(self):
        def fails(status, name="github", tokens=None, text=""):
            error = requests.HTTPError(response=MagicMock(status_code=status, text=text))
            tools = Toolbox(connectors=True, tokens=tokens, user_text="x")
            tools._tools = {**tools._tools, name: replace(CONNECTORS[name], lookup=MagicMock(side_effect=error))}
            with patch("backend.models_task.web_search.perform_web_search", return_value=""):
                found = tools.run([f"@{name} key words"])
            return found, tools
        found, tools = fails(403, text="API rate limit exceeded")
        self.assertIn("reached its limit", found)
        self.assertEqual(tools.connect[0]["id"], "github")
        found, tools = fails(429, "books")
        self.assertIn("reached its limit", found)
        self.assertEqual(tools.connect, [])
        found, tools = fails(401, "notion", {"notion": "old"})
        self.assertIn("refused the saved token", tools._refused[0])
        self.assertTrue(tools.connect[0]["again"])

    def test_what_kind_of_video_the_user_wants(self):
        for asked, line, wish in (("video of a boat", "a boat", (False, 5)), ("a 10-second video", "a boat", (False, 10)),
                                  ("video with audio of a dog", "a dog", (True, 5)), ("8 sec clip with music", "x, 3 seconds", (True, 8)),
                                  ("make it again", "with sound: a dog barks", (True, 5)),
                                  ("video of a dog without sound", "with sound: a dog", (False, 5)),
                                  ("a silent video of a singer", "a singer", (False, 5))):
            self.assertEqual(Toolbox(user_text=asked)._video_wish(line), wish, asked)

    def test_a_voice_over_speaks_the_exact_words(self):
        make, prompts = MagicMock(return_value=b"MP3"), []
        tools = Toolbox(connectors=True, make=make, user_text="voice for this")
        tools.user_name = "Sam"
        self.assertIn("- @voice", tools.with_router("voice for this"))
        self.assertNotIn("- @voice", Toolbox(connectors=True).with_router("voice for this"))
        tools.answer("@voice Hello Sam. Are you ready?", "voice for this", lambda p: prompts.append(p) or "Here it is!")
        self.assertEqual(make.call_args.args[:2], ("voice", "Hello Sam. Are you ready?"))
        self.assertIn("already made this voice-over", prompts[0])
        self.assertNotIn("found nothing", prompts[0])

    def test_a_voice_over_of_an_earlier_message_uses_its_own_text(self):
        make = MagicMock(return_value=b"MP3")
        tools = Toolbox(connectors=True, make=make, user_text="voice for this")
        tools.history = [{"role": "user", "content": "One.\n\nTwo."}, {"role": "assistant", "content": "**Nice** script!"}]
        replies = iter(["@voice One. Two. Again.", "never used"])       # it asks again instead of replying
        self.assertEqual(tools.answer("@voice LAST_MESSAGE", "voice for this", lambda p: next(replies)), "Here it is!")
        make.assert_called_once()
        self.assertEqual(make.call_args.args[1], "One. Two.")
        tools.run(["@voice LAST_REPLY"])
        self.assertEqual(make.call_args.args[1], "Nice script!")

    def test_the_request_itself_is_not_spoken(self):
        make = MagicMock(return_value=b"MP3")
        for line in ("@voice", "@voice Read it aloud"):
            Toolbox(connectors=True, make=make, user_text="read it aloud").run([line])
        make.assert_not_called()
        Toolbox(connectors=True, make=make, user_text="Hello there", forced=["voice"]).run(["@voice Hello there"])     # typed as @voice Hello there
        self.assertEqual(make.call_args.args[:2], ("voice", "Hello there"))

    def test_a_script_in_several_lines_or_without_the_keyword(self):
        from backend.search_router import get_search_queries as queries
        self.assertEqual(queries("@voice Hello.\n\nAre you ready?"), ["@voice Hello. Are you ready?"])
        self.assertEqual(queries("SEARCH_REQUIRED: @voice One.\nTwo.\nSEARCH_REQUIRED: @image a cat"), ["@voice One. Two.", "@image a cat"])
        self.assertEqual(queries("Type @voice and a text."), [])

    def test_only_offered_where_it_can_be_shown(self):
        self.assertIn("@image", Toolbox(connectors=True, make=lambda *a: b"").with_router("draw a cat"))
        self.assertNotIn("@image", Toolbox(connectors=True).with_router("draw a cat"))
        self.assertEqual(Toolbox(connectors=True, forced=["image", "cloudflare"]).forced, [])

    def test_picture_is_made_and_the_ai_only_hears_of_it(self):
        prompts, steps = [], []
        tools = Toolbox(connectors=True, make=lambda *a: b"JPG", on_step=steps.append, user_text="draw a cat")
        self.assertEqual(tools.answer("@image a ginger cat", "draw a cat", lambda p: prompts.append(p) or "Here it is!"), "Here it is!")
        self.assertEqual(tools.pictures, [{"prompt": "a ginger cat", "data": b"JPG", "kind": "image", "word": "cat"}])
        self.assertIn("already made this picture", prompts[0])
        self.assertNotIn("found nothing", prompts[0])
        self.assertEqual((tools.evidence, steps[-1]["kind"], steps[-1]["state"]), ("", "picture", "done"))

    def test_a_failure_is_explained_and_never_searched(self):
        prompts = []

        def make(kind, *more):
            if kind == "image":
                raise MediaError("All busy.")
            return b"MP3"
        tools = Toolbox(connectors=True, make=make)
        with patch("backend.models_task.web_search.perform_web_search") as search:
            self.assertEqual(tools.answer("@image a cat", "draw a cat", lambda p: prompts.append(p) or "Sorry"), "All busy.")
            tools.answer("@image a dog\n@voice hello", "both", lambda p: prompts.append(p) or "Sorry")         # one worked
        search.assert_not_called()
        self.assertIn("did NOT work. Tell the user why: All busy.", prompts[0])

    def test_only_the_name_of_a_tool_asks_what_to_make(self):
        more = dict(connectors=True, make=lambda *a: b"", tokens={i: "k" for i in ("cloudflare", "pollinations", "wavespeed", "elevenlabs", "pexels")})
        for name, c in CONNECTORS.items():
            if c.makes:
                self.assertIn(f"`@{name} ", Toolbox(**more, forced=[name], user_text="").ask_back())
        self.assertEqual(Toolbox(**more, forced=["image"], user_text="a cat").ask_back(), "")
        self.assertEqual(Toolbox(**more, forced=["image"], user_text="").ask_back(has_files=True), "")
        self.assertEqual(Toolbox(**more, forced=["weather"], user_text="").ask_back(), "")

    def test_at_most_two(self):
        make = MagicMock(return_value=b"JPG")
        tools = Toolbox(connectors=True, make=make)
        tools.run(["@image a", "@image b", "@image c"])
        self.assertEqual((make.call_count, len(tools.pictures)), (2, 2))


@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views._memory_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@override_settings(RATELIMIT_ENABLE=False)
class ChatPictureTests(_ChatCase):
    def setUp(self):
        super().setUp()
        Api.objects.create(user=self.user, model_name="connector:cloudflare", api_key_encrypted=encrypt_api_key("mine"))

    def draw(self, message="draw a cat", image=None, **body):
        """Like chat(), with an AI that asks for a picture first."""
        replies, self.sent, self.histories = iter(["SEARCH_REQUIRED: @image a ginger cat", "Here is your cat!", "x", "x"]), [], []

        def ai(baymax, model, text, *args, **kwargs):
            self.sent.append(text)
            self.histories.append(baymax.chat_history)
            return next(replies)
        with patch.object(Baymax, "_with_fallback", ai), patch("backend.media_router.draw", return_value=image or picture("JPEG")) as self.drawn:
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
        self.assertEqual(made["type"], "video/mp4")
        self.assertRegex(made["name"], r"^heros-cat-[a-z0-9]{6}\.mp4$")
        url = f"/api/files/{made['id']}"
        self.assertEqual(self.client.get(url)["Content-Type"], "video/mp4")
        part = self.client.get(url, headers={"Range": "bytes=4-7"})
        self.assertEqual((part.status_code, part.content, part["Content-Range"]), (206, b"ftyp", f"bytes 4-7/{len(VideoTests.MP4)}"))
        for odd in ("bytes=9999-", "bytes=9-2", "bytes=-5", "x"):
            self.assertEqual(self.client.get(url, headers={"Range": odd}).status_code, 200)

    def test_a_voice_over_is_kept_and_can_be_played(self):
        for sound, kind, name in ((b"\xff\xf3" + b"0" * 20, "audio/mpeg", ".mp3"),
                                  (media_router._wav(b"\0\1" * 9, 24_000), "audio/wav", ".wav")):
            made, = self.draw(image=sound)["pictures"]
            self.assertEqual((made["type"], made["name"][-4:]), (kind, name))
            got = self.client.get(f"/api/files/{made['id']}")
            self.assertEqual((got["Content-Type"], got.content), (kind, sound))

    def test_too_big_is_explained(self):
        r = self.client.post("/api/chat", "{}", content_type="application/json", CONTENT_LENGTH=str(21 * 1024 * 1024))
        self.assertEqual(r.status_code, 413)
        self.assertIn("too big", r.json()["message"])

    def test_full_storage_stops_before_anything_is_made(self):
        from backend import chat_files
        with patch.object(chat_files, "MAX_SPACE", {True: 400_000, False: 0}):
            data = self.draw()                                  # fits: the space is still empty
            self.assertIn("pictures", data)
            again = self.draw(edit_message_id=data["message_id"], session_id=data["session_id"])        # takes its place
            self.assertIn("pictures", again)
            with patch.object(chat_files, "taken_by_others", return_value=1):
                full = self.draw()
            self.assertEqual((full["storage_full"]["space"], full["storage_full"]["needed"]), ("made", 400_000))
            self.assertNotIn("pictures", full)
            self.assertIn("press Try again", full["reply"])
            self.assertIn("pictures", self.draw(temporary_chat=True))

    def test_a_video_is_not_paid_for_without_room(self):
        from backend import views
        sizes, keys = [], {"wavespeed": "k"}
        with patch("backend.media_router.film", return_value=b"") as film:
            views._maker(sizes.append, keys)("video", "a", "", False, 5)
            views._maker(sizes.append, keys)("video", "a", "", True, 60)
            with self.assertRaises(MediaError):
                views._maker(MagicMock(side_effect=MediaError("full")), keys)("video", "a")
            with self.assertRaises(MediaError):
                views._maker(sizes.append, {})("video", "a")            # not connected: the space does not matter
        self.assertEqual((film.call_count, sizes), (2, [1_500_000, 11_000_000]))

    def test_admin_sees_the_space(self):
        from django.contrib.auth.models import User as Admin
        self.draw()
        self.client.force_login(Admin.objects.create_superuser("boss", "b@example.com", "x"))
        page = self.client.get("/admin/")
        self.assertContains(page, "Database space")

    def test_only_the_accounts_of_the_user_are_used(self):
        self.assertIn("pictures", self.draw())
        self.assertEqual(self.drawn.call_args.args, ("a ginger cat", {"cloudflare": "mine"}, ""))
        Api.objects.all().delete()
        missing = self.draw()
        self.drawn.assert_not_called()
        self.assertNotIn("pictures", missing)
        self.assertEqual([c["id"] for c in missing["connect"]], ["cloudflare", "pollinations", "wavespeed"])
        self.assertNotIn("mine", json.dumps(missing))
        typed = self.draw("@cloudflare draw a cat")
        self.assertEqual((self.sent, [c["id"] for c in typed["connect"]]), ([], ["cloudflare"]))            # no AI was asked

    def test_connecting_and_the_settings(self):
        shown = lambda: {c["id"]: c for c in self.client.get("/api/tools").json()["connectors"]}
        self.assertEqual([shown()[i]["ready"] for i in ("cloudflare", "image", "voice", "video", "wavespeed", "notion")],
                         [True, True, True, False, False, False])
        reply = lambda ok, result=(): MagicMock(ok=ok, text="", **{"json.return_value": {"result": list(result)}})
        for replies, good in (([reply(False)], False), ([reply(True)], False), ([reply(True, [{"id": "a"}]), reply(False)], False),
                              ([reply(True, [{"id": "a"}]), reply(True)], True)):
            with patch("backend.connectors.requests.get", side_effect=replies):
                r = self.post("/api/connectors/cloudflare/connect", {"token": "t"}).json()
            self.assertEqual(r["status"] == "success", good)
        self.assertEqual(self.post("/api/connectors/cloudflare/disconnect", {}).json()["status"], "success")
        self.assertFalse(shown()["image"]["ready"])
        for text, good in (("Invalid API key", False), ("missing_permissions", True)):
            with patch("backend.connectors.requests.get", return_value=MagicMock(ok=False, text=text)) as get:
                r = self.post("/api/connectors/elevenlabs/connect", {"token": "t"}).json()
            self.assertEqual((r["status"] == "success", get.call_args.kwargs["headers"]["xi-api-key"]), (good, "t"))

    def test_an_mcp_server_that_is_off_or_wants_a_token(self):
        from backend.mcp_client import McpAuthError
        from backend.models import UserMcpServer
        off = self.draw("@aws what is S3?")
        self.assertEqual((off["connect"][0]["id"], off["connect"][0]["action"], self.sent), ("aws", "on", []))
        own = UserMcpServer.objects.create(user=self.user, handle="mine", name="Mine", url="https://example.com/mcp", token="old")
        with patch("backend.mcp_servers.consult", side_effect=McpAuthError("no")):
            data = self.chat("@mine my orders")
        self.assertIn("new token below", data["reply"])
        self.assertEqual((data["connect"][0]["mcp"], data["connect"][0]["again"]), (True, True))
        self.assertNotIn("old", json.dumps(data["connect"]))
        with patch("backend.tools_views.McpClient") as client:
            client.return_value.__enter__.return_value.list_tools.side_effect = [McpAuthError("Refused."), []]
            self.assertEqual(self.post("/api/mcp/mine/update", {"token": "bad"}).json()["message"], "Refused.")
            self.assertEqual(self.post("/api/mcp/mine/update", {"token": "new"}).json()["status"], "success")
        own.refresh_from_db()
        self.assertEqual(own.token, "new")
        self.assertEqual(self.post("/api/mcp/aws/update", {"token": "x"}).status_code, 404)
        self.login(self.other)
        self.assertEqual(self.post("/api/mcp/mine/update", {"token": "x"}).status_code, 404)

    def test_old_names_are_moved(self):
        from importlib import import_module
        from django.apps import apps
        from backend.models import UserMcpServer
        move = import_module("backend.migrations.0034_media_connectors")
        Api.objects.create(user=self.user, model_name="connector:video", api_key_encrypted="w")
        UserMcpServer.objects.create(user=self.user, handle="cloudflare")
        move.forwards(apps, None)
        self.assertTrue(Api.objects.filter(model_name="connector:wavespeed", api_key_encrypted="w").exists())
        self.assertEqual(UserMcpServer.objects.get().handle, "cloudflare-docs")
        move.backwards(apps, None)
        self.assertEqual(UserMcpServer.objects.get().handle, "cloudflare")

    def test_temporary_chat_keeps_nothing(self):
        made, = self.draw(temporary_chat=True)["pictures"]
        self.assertEqual((made["id"], ChatFile.objects.count()), (None, 0))

    def test_guests_and_voice_cannot(self):
        self.assertNotIn("pictures", self.draw(mode="Voice Chat"))
        self.client.logout()
        self.assertNotIn("pictures", self.draw())

    def test_a_stored_file_can_be_sent_again(self):
        made, = self.draw()["pictures"]
        with patch("backend.media_router.see", return_value="a ginger cat") as see:
            data = self.chat("what is it?", mode="file_handle", files=[{"id": made["id"], "name": "x", "type": ""}])
        see.assert_called_once()
        copy, = data["files"]
        self.assertEqual((copy["name"], copy["available"], copy["id"] != made["id"]), (made["name"], True, True))
        ChatFile.objects.get(id=made["id"]).chat.delete()                       # the first chat can go
        self.assertEqual(self.client.get(f"/api/files/{copy['id']}").status_code, 200)
        self.login(self.other)
        with patch("backend.media_router.see") as see:
            self.chat("what is it?", mode="file_handle", files=[{"id": copy["id"], "name": "x.jpg", "type": "image/jpeg"}])
        see.assert_not_called()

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
