"""The tools of ElevenLabs besides voice-overs and sound effects (elevenlabs.py), without the real service."""

import base64
import io
import zipfile
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from backend import elevenlabs, llm_registry, media_router
from backend.connectors import CONNECTORS
from backend.media_router import MediaError
from backend.search_router import get_search_queries
from backend.encryption import encrypt_api_key
from backend.hero_model import Baymax
from backend.models import Api, ChatFile
from backend.test_chat_fixes import InlineExecutor
from backend.test_media import ASK, _ChatCase, answer, data_url
from backend.toolbox import Toolbox

MP3, MP4, KEYS = b"ID3 sound", b"\0\0\0\x18ftypmp42 film", {"elevenlabs": "k"}
SONG = {"name": "song.mp3", "data": MP3, "new": True}
FILM = {"name": "film.mp4", "data": MP4, "new": True}
VOICES = {"voices": [{"voice_id": "s1", "name": "Sarah - Mature", "labels": {"gender": "female", "age": "young"}},
                     {"voice_id": "g1", "name": "George - Warm", "labels": {"gender": "male"}, "description": "deep and calm"},
                     {"voice_id": "l1", "name": "Laura", "labels": {"gender": "female"}}]}


@patch("backend.elevenlabs.time.sleep")
class MakeTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def make(self, kind, text="", *answers, **more):
        with patch(ASK, side_effect=list(answers)) as ask:
            made = elevenlabs.make(kind, text, KEYS, **more)
        self.calls = [(c.args[0], c.args[1].split(".io/")[-1], c.kwargs) for c in ask.call_args_list]
        return made

    def test_every_kind_has_all_it_needs(self, _):
        self.assertEqual(set(elevenlabs._WORK), {*elevenlabs.KINDS, "voice", "image", "video"})
        self.assertLessEqual(set(elevenlabs.KINDS), set(CONNECTORS["elevenlabs"].makes))
        for kind in elevenlabs.KINDS:
            self.assertEqual([p for p, _ in llm_registry.media_models(kind)], ["elevenlabs"], kind)

    def test_music(self, _):
        made = self.make("music", "calm piano", answer(content=MP3), asked="calm piano, no vocals, one and a half, 90 seconds")
        self.assertEqual(made.files, [("", MP3)])
        body = self.calls[0][2]["json"]
        self.assertEqual((self.calls[0][1], body["music_length_ms"], body["force_instrumental"]), ("v1/music", 90_000, True))
        self.make("music", "folk, instrumental, Lyrics: La la", answer(content=MP3), asked="a folk song with lyrics")
        self.assertNotIn("force_instrumental", self.calls[0][2]["json"])
        for text, seconds in (("a song", 30), ("a 2 minute song", 120), ("a song, 1 minute 20 seconds", 80), ("10 minutes", 180), ("1 second", 3)):
            self.assertEqual(elevenlabs.music_seconds(text), seconds, text)

    def test_a_dialogue_has_a_voice_for_each(self, _):
        self.make("dialogue", "Laura: Hi! | Ben (man): Hello. | Laura: Bye | now", answer(body=VOICES), answer(content=MP3))
        self.assertEqual(self.calls[1][2]["json"]["inputs"], [
            {"text": "Hi!", "voice_id": "l1"}, {"text": "Hello.", "voice_id": "g1"}, {"text": "Bye now", "voice_id": "l1"}])

    def test_voices_by_name_and_by_description(self, _):
        for name, voice in (("sarah", "s1"), ("a deep male voice", "g1"), ("young woman", "s1")):
            self.assertEqual(self.make("voice", "Hi", *([] if cache.get(elevenlabs._cache_name("voices", "k")) else [answer(body=VOICES)]),
                                       answer(content=MP3), name=name).files, [("", MP3)])
            self.assertEqual(self.calls[-1][1], f"v1/text-to-speech/{voice}")
        with self.assertRaisesMessage(MediaError, "You have: Sarah, George, Laura."):
            self.make("voice", "Hi", name="Zork")
        self.assertIn("- George - Warm (male, deep and calm)", self.make("voices").text)

    def test_design_then_keep(self, _):
        with self.assertRaisesMessage(MediaError, "no new voice to save"):
            self.make("keep", name="Grandpa")
        sample = {"previews": [{"audio_base_64": base64.b64encode(MP3).decode(), "generated_voice_id": "new"}]}
        made = self.make("design", "a warm old storyteller", answer(body=sample))
        self.assertEqual((made.files, self.calls[0][1]), ([("", MP3)], "v1/text-to-voice/design"))
        self.assertIn("not saved yet", made.note)
        self.assertIn("as Grandpa", self.make("keep", "", answer(body={"voice_id": "v"}), name="Grandpa").text)
        self.assertEqual(self.calls[0][2]["json"]["generated_voice_id"], "new")

    def test_from_a_recording(self, _):
        self.make("clean", "", answer(content=MP3), files=[SONG])
        self.assertEqual((self.calls[0][1], self.calls[0][2]["files"]["audio"]), ("v1/audio-isolation", ("song.mp3", MP3, "audio/mpeg")))
        self.make("change", "Sarah", answer(body=VOICES), answer(content=MP3), files=[SONG])
        self.assertEqual(self.calls[1][1], "v1/voice-changer/s1")
        self.make("score", "epic", answer(content=MP3), files=[SONG, FILM])
        self.assertEqual(self.calls[0][2]["files"]["videos"][0], "film.mp4")

    def test_tracks_come_out_of_the_zip(self, _):
        box = io.BytesIO()
        with zipfile.ZipFile(box, "w") as z:
            for name, data in (("a/vocals.mp3", MP3), ("a/song_drums.mp3", MP3), ("../../evil.exe", b"MZ")):
                z.writestr(name, data)
        made = self.make("split", "", answer(content=box.getvalue()), files=[SONG])
        self.assertEqual([word for word, _ in made.files], ["vocals", "drums"])

    def test_dubbing_a_sound(self, _):
        path = "v1/dubbing/project/p/language/l"
        made = self.make("dub", "ta", answer(body={"project_id": "p", "language_ids": ["l"]}), answer(body={"status": "queued"}), answer(503),
                         answer(body={"status": "completed", "outputs": {"lossless_audio": "https://x.io/dub.flac"}}), answer(content=b"fLaC sound"), files=[SONG])
        self.assertEqual(made.files, [("", b"fLaC sound")])
        self.assertEqual([c[1] for c in self.calls], ["v1/dubbing/project", path, path, path, "dub.flac"])
        self.assertNotIn("xi-api-key", self.calls[-1][2]["headers"])        # the key only goes to ElevenLabs
        self.assertEqual(media_router.media_type(b"fLaC sound"), "audio/flac")

    def test_dubbing_a_video(self, _):
        made = self.make("dub", "this into Tamil", answer(body={"dubbing_id": "d"}), answer(body={"status": "dubbing"}), answer(body={"status": "dubbed"}),
                         answer(content=MP4), files=[FILM])
        self.assertEqual((made.files, self.calls[-1][1]), ([("", MP4)], "v1/dubbing/d/audio/ta"))
        # the old service is gone
        made = self.make("dub", "ta", answer(404), answer(body={"project_id": "p", "language_ids": ["l"]}),
                         answer(body={"status": "completed", "outputs": {"lossless_audio": "https://x.io/dub.flac"}}), answer(content=b"fLaC sound"), files=[FILM])
        self.assertIn("only the new sound", made.note)

    def test_a_job_that_fails_or_takes_too_long(self, _):
        with self.assertRaisesMessage(MediaError, "It says: No face found"):
            self.make("lipsync", "", answer(body={"lipsync_id": "x"}), answer(body={"status": "failed", "error": {"message": "No face found"}}), files=[FILM])
        with patch("backend.elevenlabs._WAIT", 0), self.assertRaisesMessage(MediaError, "goes on working"):
            self.make("lipsync", "", answer(body={"lipsync_id": "x"}), files=[FILM])

    def test_lipsync_takes_the_sound_that_is_meant(self, _):
        old = {**SONG, "new": False}
        for files, asked, sound in (([FILM, SONG], "", True), ([FILM, old], "lipsync this", False), ([FILM, old], "lipsync it to the voice you made", True)):
            self.make("lipsync", "", answer(body={"lipsync_id": "x"}), answer(body={"status": "completed", "outputs": {"synced_video": "https://x.io/v"}}),
                      answer(content=MP4), files=files, asked=asked)
            self.assertEqual("audio_file" in self.calls[0][2]["files"], sound, asked)

    def test_transcript(self, _):
        def word(text, start, who, kind="word"):
            return {"text": text, "type": kind, "start": start, "end": start + .4, "speaker_id": who}
        two = {"text": "Hi there. Hello.", "words": [word("Hi", 0, "a"), word(" ", .4, "a", "spacing"), word("there.", .5, "a"), word("Hello.", 62, "b")]}
        made = self.make("transcript", "", answer(body=two), files=[SONG])
        self.assertIn("[0:00] Speaker 1: Hi there.\n[1:02] Speaker 2: Hello.", made.text)
        self.assertEqual(made.paper, ())
        long = {"text": "word " * 300, "words": []}
        self.assertEqual(self.make("transcript", "", answer(body=long), files=[SONG]).paper[0], "Transcript.txt")
        with self.assertRaisesMessage(MediaError, "Nobody speaks"):
            self.make("transcript", "", answer(body={"text": " "}), files=[SONG])
        made = self.make("subtitles", "", answer(body=two), files=[SONG])
        self.assertEqual(made.paper, ("Subtitles.srt", "1\n00:00:00,000 --> 00:00:00,900\nHi there.\n\n2\n00:01:02,000 --> 00:01:02,400\nHello."))
        # with the words of the user
        words = "These are the exact words that I say in my recording."
        self.make("subtitles", words, answer(body={"words": [{"text": "These", "start": 0, "end": 1}]}), files=[SONG], asked=f"subtitles: {words}")
        self.assertEqual((self.calls[0][1], self.calls[0][2]["data"]["text"]), ("v1/forced-alignment", words))

    def test_pictures_and_videos(self, _):
        job, done = answer(body={"id": "j"}), answer(body={"status": "completed", "content_url": "https://x.io/file"})
        made = self.make("video", "a boat", job, done, answer(content=MP4), sound=True, seconds=5)
        self.assertEqual((made.files, self.calls[0][1], self.calls[1][1]), ([("", MP4)], "v1/flows/video", "v1/flows/video/j"))
        self.assertIn(self.calls[0][2]["json"]["duration_secs"], (4, 6))
        self.assertIn("with sound", made.note)

    def test_what_the_plan_does_not_include(self, _):
        for status, detail in ((403, {"code": "subscription_required", "message": "Music is for paid subscribers."}),
                               (402, {"status": "paid_plan_required", "message": "Free users cannot use library voices via the API."})):
            with self.assertRaisesMessage(MediaError, "plan does not include this. It says: " + detail["message"]):
                self.make("music", "piano", answer(status, {"detail": detail}))
        with self.assertRaisesMessage(MediaError, "It says: target_lang: not a language"):
            self.make("dub", "xx", answer(422, {"detail": [{"loc": ["body", "target_lang"], "msg": "not a language"}]}), files=[SONG])


class CheckTests(SimpleTestCase):
    def test_what_is_missing_is_said_before_anything_is_paid(self):
        for kind, text, name, asked, files, problem in (
                ("clean", "", "", "", [], "Which recording?"), ("lipsync", "", "", "", [SONG], "needs a video"), ("dub", "", "", "dub this", [SONG], "Into which language?"),
                ("dialogue", "just talk", "", "", [], "who says what"), ("music", " ", "", "", [], "describe the music"),
                ("clone", "", "", "", [SONG], "Which name"), ("clone", "", "Tom", "clone this as Tom", [SONG], "Only copy your own voice"),
                ("keep", "", "", "", [], "Which name")):
            with self.assertRaisesMessage(MediaError, problem):
                elevenlabs.check(kind, text, name, asked, files)
        elevenlabs.check("clone", "", "Tom", "clone my own voice as Tom", [SONG])
        elevenlabs.check("dub", "", "", "dub it from English to Tamil", [SONG])


class ToolTests(SimpleTestCase):
    def tools(self, asked="x", make=None, **more):
        return Toolbox(connectors=True, make=make or MagicMock(return_value=MP3), tokens=KEYS, forced=["elevenlabs"], user_text=asked, **more)

    def test_what_the_ai_or_the_user_writes(self):
        for line, asked, kind, text, voice in (
                ("music: calm piano", "x", "music", "calm piano", ""), ("song: calm piano", "x", "music", "calm piano", ""),
                ("(tamil) dub: ta", "x", "dub", "ta", ""), ("dub this into Tamil", "x", "dub", "this into Tamil", ""), ("clean", "x", "clean", "", ""),
                ("transcript:", "x", "transcript", "", ""), ("voice by Sarah: Hello: you", "x", "voice", "Hello: you", "Sarah"),
                ("voice: Tamil: hi", "x", "voice", "Tamil: hi", ""), ("design from Sarah: deeper", "x", "design", "deeper", "Sarah"),
                ("clone my own voice as Sam", "x", "clone", "", "Sam"), ("keep this voice as Grandpa", "x", "keep", "", "Grandpa"),
                ("a happy tune", "make a song about rain", "music", "a happy tune", ""), ("please", "remove the background noise", "clean", "please", ""),
                ("please", "turn my recording into a deep male voice", "change", "please", ""), ("Hello", "make a voice-over: Hello", "voice", "Hello", ""),
                ("video: a boat", "a video of a boat", "video", "a boat", "")):
            make = MagicMock(return_value=MP3)
            self.tools(asked, make).run([f"@elevenlabs {line}"])
            self.assertEqual((make.call_args.args[:3], make.call_args.kwargs["name"]), ((kind, text, "elevenlabs"), voice), line)

    def test_many_lines_stay_together(self):
        self.assertEqual(get_search_queries("SEARCH_REQUIRED: @elevenlabs dialogue: Anna: Hi!\nBen: Hello.\n"), ["@elevenlabs dialogue: Anna: Hi! | Ben: Hello."])
        self.assertEqual(get_search_queries("@music pop. Lyrics:\nLa la\nLo lo"), ["@music pop. Lyrics: | La la | Lo lo"])
        self.assertEqual(get_search_queries("SEARCH_REQUIRED: @elevenlabs voice by Sarah: Hi\nyou"), ["@elevenlabs voice by Sarah: Hi you"])

    def test_text_goes_to_the_ai_and_long_text_becomes_a_file(self):
        made = elevenlabs.Made(text="The transcript of a.mp3:\nHello", paper=("Transcript.txt", "Hello"))
        tools, prompts = self.tools(make=MagicMock(return_value=made)), []
        reply = tools.answer("@elevenlabs transcript:", "x", lambda p: prompts.append(p) or "Here is the transcript.")
        self.assertEqual((reply, tools.pictures), ("Here is the transcript.", []))
        self.assertIn("The transcript of a.mp3:\nHello", prompts[0])
        self.assertNotIn("SEARCH_REQUIRED", prompts[0])              # a recording cannot make Heros look things up
        self.assertEqual(tools.papers, ['<heros-file name="Transcript.txt">\nHello\n</heros-file>'])
        self.assertEqual((tools.steps[0]["kind"], tools.steps[0]["made"], tools.steps[0]["state"]), ("studio", "Wrote a transcript", "done"))

    def test_several_files_and_one_of_a_kind(self):
        make = MagicMock(return_value=elevenlabs.Made([("vocals", MP3), ("drums", MP3)]))
        tools = self.tools("split this rain song", make)
        tools.run(["@elevenlabs (rain) split:", "@elevenlabs split: again", "@elevenlabs clean:"])
        self.assertEqual([p["word"] for p in tools.pictures if p["kind"] == "split"], ["rain-vocals", "rain-drums"])
        self.assertEqual([c.args[0] for c in make.call_args_list if c.args[0] == "split"], ["split"])     # the second one was refused

    def test_when_the_ai_hears_of_it(self):
        def menu(asked, keys=KEYS):
            return "- @elevenlabs" in Toolbox(connectors=True, make=MagicMock(), tokens=keys, user_text=asked).with_router(asked)
        self.assertTrue(menu("dub this video into Hindi", {}))       # and it is offered to connect
        self.assertTrue(menu("transcribe this"))
        self.assertFalse(menu("transcribe this", {}))                # Gemini does that for free
        self.assertFalse(menu("hello there"))
        self.assertFalse("- @elevenlabs" in Toolbox(connectors=True, tokens=KEYS, user_text="dub this").with_router("dub this"))

    def test_the_recording_is_not_read_twice(self):
        with patch("backend.toolbox.media_router.see", return_value="seen") as see:
            self.assertIn("Nobody has listened", self.tools("clean this").look_at(MP3))
            see.assert_not_called()
            self.assertEqual(Toolbox(connectors=True, tokens=KEYS, user_text="what is this?").look_at(MP3), "seen")

    def test_music_needs_the_account(self):
        tools = Toolbox(connectors=True, make=MagicMock(), forced=["music"], user_text="calm piano")
        self.assertIn("ElevenLabs account", tools.ask_back())
        self.assertEqual(tools.connect[0]["id"], "elevenlabs")


class InlinePool(InlineExecutor):
    def map(self, fn, jobs):
        return map(fn, jobs)


@patch("backend.views._db_executor", InlineExecutor())
@patch("backend.views._memory_executor", InlineExecutor())
@patch("backend.views.ThreadPoolExecutor", InlineExecutor)
@patch("backend.toolbox.ThreadPoolExecutor", InlinePool)
@override_settings(RATELIMIT_ENABLE=False)
class ChatTests(_ChatCase):
    def say(self, message, line, *answers, **body):
        """The user sends `message`, the AI asks for `line`, and ElevenLabs gives `answers`."""
        ai = lambda baymax, model, text, *a, **k: self.sent.append(text) or (f"SEARCH_REQUIRED: {line}" if len(self.sent) == 1 else "Done!")
        self.sent = []
        with patch.object(Baymax, "_with_fallback", ai), patch(ASK, side_effect=list(answers)) as self.ask, \
                patch("backend.media_router.see", return_value="a man speaks") as self.see:
            return self.post("/api/chat", {"message": message, "mode": "text", **body}).json()

    def test_attached_then_used_again_in_the_next_message(self):
        file = {"name": "talk.mp3", "type": "audio/mpeg", "dataUrl": data_url(MP3, "audio/mpeg")}
        self.assertEqual(self.say("@elevenlabs clean this", "@elevenlabs clean:", files=[file])["connect"][0]["id"], "elevenlabs")
        Api.objects.create(user=self.user, model_name="connector:elevenlabs", api_key_encrypted=encrypt_api_key("mine"))
        data = self.say("@elevenlabs clean this", "@elevenlabs (talk) clean:", answer(content=MP3 + b" clean"), files=[file])
        self.see.assert_not_called()
        self.assertEqual(self.ask.call_args.kwargs["files"]["audio"], ("talk.mp3", MP3, "audio/mpeg"))
        self.assertRegex(data["pictures"][0]["name"], r"^heros-talk-[a-z0-9]{6}\.mp3$")
        self.assertEqual((data["reply"], data["steps"][0]["made"]), ("Done!", "Removed the noise"))
        # the newest recording of the chat is the one that was just made
        heard = answer(body={"text": "Good morning. " * 60, "words": []})
        data = self.say("transcribe it", "@elevenlabs transcript:", heard, session_id=data["session_id"])
        self.assertEqual(self.ask.call_args.kwargs["files"]["file"][1], MP3 + b" clean")
        self.assertIn('<heros-file name="Transcript.txt">\nGood morning.', data["reply"])
        self.assertEqual((data.get("pictures") or [], ChatFile.objects.filter(made=True).count()), ([], 1))
        # nobody else can use it
        self.login(self.other)
        Api.objects.create(user=self.other, model_name="connector:elevenlabs", api_key_encrypted=encrypt_api_key("theirs"))
        data = self.say("@elevenlabs clean it", "@elevenlabs clean:", session_id=data["session_id"])
        self.assertIn("Which recording?", data["reply"])
        self.ask.assert_not_called()

    def test_a_full_storage_stops_it_before_it_is_paid(self):
        Api.objects.create(user=self.user, model_name="connector:elevenlabs", api_key_encrypted=encrypt_api_key("mine"))
        with patch("backend.chat_files.MAX_SPACE", {True: 1000, False: 10_000_000}):
            data = self.say("@music calm piano", "@music calm piano")
        self.assertIn("storage", data["reply"])
        self.ask.assert_not_called()


del _ChatCase
