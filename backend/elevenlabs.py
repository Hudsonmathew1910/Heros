"""
backend/elevenlabs.py
---------------------
Everything that ElevenLabs can do besides plain voice-overs and sound effects (those are in media_router.py):

    from a text        music, dialogue, a new voice, pictures, videos
    from a recording   another voice, less noise, another language, lip-sync, separate tracks, a soundtrack,
                       a transcript, subtitles, a copy of the voice

`make` does one of them with the key of the user and gives back a Made. What ElevenLabs refuses, for example because the
plan does not include it, is explained by media_router._explain. The models are in llm_models.json, under "media".
"""

import base64
import hashlib
import io
import re
import time
import zipfile
from dataclasses import dataclass

import requests
from django.core.cache import cache

from backend import media_router
from backend.media_router import Made, MediaError, _Failed, _ask, _eleven, _eleven_voice, _heard, media_type

# kind: (what it is called, what the step on the page says)
KINDS = {
    "music": ("piece of music", "Made music"),
    "dialogue": ("dialogue", "Made a dialogue"),
    "design": ("new voice", "Designed a voice"),
    "keep": ("saved voice", "Saved the voice"),
    "change": ("recording in another voice", "Changed the voice"),
    "clean": ("cleaned recording", "Removed the noise"),
    "dub": ("dubbed version", "Dubbed it"),
    "lipsync": ("lip-synced video", "Synced the lips"),
    "split": ("separate tracks", "Separated the tracks"),
    "score": ("soundtrack", "Made a soundtrack"),
    "transcript": ("transcript", "Wrote a transcript"),
    "subtitles": ("subtitles", "Made subtitles"),
    "clone": ("voice copy", "Copied the voice"),
    "voices": ("list of voices", "Listed the voices"),
}
NEEDS_RECORDING = {"change", "clean", "dub", "lipsync", "split", "score", "transcript", "subtitles", "clone"}
NEEDS_VIDEO = {"lipsync", "score"}
WRITTEN = {"keep", "transcript", "subtitles", "clone", "voices"}        # the result is text: nothing to store

MUSIC_SECONDS, MAX_MUSIC = 30, 180          # the longest that fits in the storage of a user
_MAX_DIALOGUE = 2000                        # characters
_WAIT = 240                                 # seconds, for jobs that take a while
_LANGUAGES = {
    "arabic": "ar", "bengali": "bn", "bulgarian": "bg", "chinese": "zh", "mandarin": "zh", "croatian": "hr", "czech": "cs", "danish": "da",
    "dutch": "nl", "english": "en", "filipino": "fil", "finnish": "fi", "french": "fr", "german": "de", "greek": "el", "gujarati": "gu",
    "hebrew": "he", "hindi": "hi", "hungarian": "hu", "indonesian": "id", "italian": "it", "japanese": "ja", "kannada": "kn",
    "korean": "ko", "malay": "ms", "malayalam": "ml", "marathi": "mr", "norwegian": "no", "polish": "pl", "portuguese": "pt",
    "punjabi": "pa", "romanian": "ro", "russian": "ru", "slovak": "sk", "spanish": "es", "swedish": "sv", "tamil": "ta", "telugu": "te",
    "thai": "th", "turkish": "tr", "ukrainian": "uk", "urdu": "ur", "vietnamese": "vi"}
_ALLOWED_TO = re.compile(r"\b(?:my (?:own )?voice|(?:have|has|got|with) (?:the |their |his |her )?(?:permission|consent)|agreed|allowed me)\b", re.IGNORECASE)


@dataclass
class _Order:
    text: str                   # what the AI wrote after the kind
    name: str                   # of a voice
    asked: str                  # the message of the user
    files: list                 # {"name", "data", "new"}, the newest first
    sound: bool = False
    seconds: int = 5

    def recording(self, *types):
        """The file to work on, as requests wants it."""
        found = next((f for f in self.files if media_type(f["data"]).startswith(types or ("audio/", "video/"))), None)
        return found and (found["name"], found["data"], media_type(found["data"]))


# ── Before it is made ────────────────────────────────────────────────────────

def check(kind, text, name="", asked="", files=()):
    """Raises MediaError when something is missing. Nothing has been paid for yet."""
    order = _Order(text, name, asked, list(files))
    if kind in NEEDS_VIDEO and not order.recording("video/"):
        raise MediaError("This needs a video. Please attach it to your message (MP4 or MOV).")
    if kind in NEEDS_RECORDING and not order.recording():
        raise MediaError("Which recording? Please attach the sound or the video to your message (MP3, WAV, M4A, FLAC, OGG, MP4 or MOV).")
    if kind == "dub":
        _language(text, asked)
    if kind == "dialogue":
        _lines(text)
    if kind in ("music", "design") and not text.strip():
        raise MediaError("Please describe the music." if kind == "music" else "Please describe the voice: age, tone, accent.")
    if kind == "clone":
        if not name:
            raise MediaError("Which name should the voice get? For example: `@elevenlabs clone my voice as Sam`.")
        if not _ALLOWED_TO.search(asked):
            raise MediaError("Only copy your own voice, or one you have permission for. Please say so in your message, "
                             f"for example: `@elevenlabs clone my own voice as {name}`.")
    if kind == "keep" and not name:
        raise MediaError("Which name should the voice get? For example: `@elevenlabs keep this voice as Grandpa`.")


def _language(text, asked="") -> str:
    code = re.match(r"\W*([a-z]{2,3}(?:-[A-Za-z]{2,4})?)\W*$", text)
    if code:
        return code[1]
    for source in (text, asked):
        named = [word for word in re.findall(r"[a-z]+", source.lower()) if word in _LANGUAGES]
        if named:
            return _LANGUAGES[named[-1]]            # "from English to Tamil"
    raise MediaError("Into which language? For example: `@elevenlabs dub this into Tamil`.")


def _lines(text) -> list[tuple[str, str]]:
    """[(who, what they say)] from 'Anna: Hi! | Ben: Hello.'"""
    out = []
    for part in re.split(r"\s*(?:\||\n)\s*", text.strip(" |\n")):
        said = re.match(r"\W*([^:|]{1,40}?)\s*:\s*(.+)", part)
        if said:
            out.append((" ".join(said[1].split()), said[2].strip()))
        elif part and out:                                  # goes on with the last speaker
            out[-1] = (out[-1][0], f"{out[-1][1]} {part}")
    if not out:
        raise MediaError("Please write who says what, for example: `Anna: Hi! | Ben: Hello, Anna.`")
    if sum(len(words) for _, words in out) > _MAX_DIALOGUE:
        raise MediaError(f"The dialogue is too long for one file: {_MAX_DIALOGUE} characters is the most.")
    if len({who.lower() for who, _ in out}) > 10:
        raise MediaError("A dialogue can have 10 speakers at most.")
    return out


# ── Voices ───────────────────────────────────────────────────────────────────

def _cache_name(what, key):
    return f"eleven_{what}_" + hashlib.sha256(key.encode()).hexdigest()


def _voices(key) -> list[dict]:
    """The voices in the account of the user: {"id", "name", "about", "gender"}"""
    voices = cache.get(_cache_name("voices", key))
    if voices is None:
        voices = []
        for v in _eleven("GET", key, "v2/voices", 15, params={"page_size": 100}).json()["voices"]:
            labels = {k: str(x) for k, x in (v.get("labels") or {}).items() if x}
            voices.append({"id": v["voice_id"], "name": v["name"], "gender": labels.get("gender", "").lower(),
                           "about": ", ".join([*labels.values(), v.get("description") or ""]).strip(", ").replace("_", " ")[:160]})
        cache.set(_cache_name("voices", key), voices, 600)
    return voices


def _voice(key, wanted):
    """The voice that is called so, or fits a description such as "deep male"."""
    if not wanted.strip():
        return _eleven_voice(key)
    voices, wanted = _voices(key), wanted.lower().strip(" .'\"")
    called = [v for v in voices if v["name"].lower().startswith(wanted)] or [v for v in voices if wanted in v["name"].lower()]
    if called:
        return called[0]["id"]
    words = set(re.findall(r"\w+", wanted)) - {"a", "an", "the", "voice", "to", "of", "with", "and", "in", "into", "very", "s"}
    words = {{"man": "male", "boy": "male", "woman": "female", "girl": "female", "lady": "female"}.get(w, w) for w in words}

    def fits(v):
        return len(words & set(re.findall(r"\w+", f"{v['name']} {v['about']}".lower())))
    best = max(voices, key=fits, default=None)
    if best and fits(best):
        return best["id"]
    raise MediaError(f"There is no voice called \"{wanted}\" in your ElevenLabs account. You have: "
                     + ", ".join(v["name"].split(" - ")[0] for v in voices[:15]) + ".")


def _speakers(key, names) -> dict:
    """A voice for each speaker: the one with that name, else another one for each, women and men in turn."""
    voices, out = _voices(key), {}
    free = {v["id"] for v in voices}
    for name in names:
        bare = re.sub(r"\s*\(.*?\)", "", name).lower()
        voice = next((v for v in voices if v["name"].split(" - ")[0].lower() == bare), None)
        if not voice:
            hint = re.search(r"\b(female|woman|girl|male|man|boy)\b", name, re.IGNORECASE)
            gender = ({"woman": "female", "girl": "female", "man": "male", "boy": "male"}.get(hint[1].lower(), hint[1].lower()) if hint
                      else ("female", "male")[len(out) % 2])
            voice = next((v for v in voices if v["id"] in free and v["gender"] == gender),
                         next((v for v in voices if v["id"] in free), voices[0] if voices else None))
        if not voice:
            raise MediaError("There is no voice in your ElevenLabs account yet. Add one there first.")
        free.discard(voice["id"])
        out[name] = voice["id"]
    return out


def _list_voices(key, model, order):
    voices = _voices(key)
    return Made(text="The voices in the user's ElevenLabs account (use one with '@elevenlabs voice by NAME: text'):\n"
                     + "\n".join(f"- {v['name']}" + (f" ({v['about']})" if v["about"] else "") for v in voices[:60]))


def _speak(key, model, order):
    return Made([("", _heard(_eleven("POST", key, f"v1/text-to-speech/{_voice(key, order.name)}", 90,
                                     json={"text": order.text, "model_id": model}).content))])


def _design(key, model, order):
    """A new voice from a description. With the name of a voice, that one is changed."""
    body = {"voice_description": order.text[:1000], "auto_generate_text": True, "model_id": model}
    path = f"v1/text-to-voice/{_voice(key, order.name)}/remix" if order.name else "v1/text-to-voice/design"
    sample = _eleven("POST", key, path, 120, json=body).json()["previews"][0]
    cache.set(_cache_name("designed", key), (sample["generated_voice_id"], order.text[:900]), 24 * 3600)
    return Made([("", _heard(base64.b64decode(sample["audio_base_64"])))],
                note="This is a sample of the new voice. It is not saved yet: to keep it, the user writes '@elevenlabs keep this voice as NAME'.")


def _keep(key, model, order):
    designed = cache.get(_cache_name("designed", key))
    if not designed:
        raise MediaError("There is no new voice to save. Design one first, for example: `@elevenlabs design a warm old storyteller voice`.")
    _eleven("POST", key, "v1/text-to-voice", 60, json={
        "voice_name": order.name, "voice_description": designed[1].ljust(20, "."), "generated_voice_id": designed[0]})
    cache.delete(_cache_name("voices", key))
    return Made(text=f"The voice is saved in the user's ElevenLabs account as {order.name}. To use it: '@elevenlabs voice by {order.name}: text'.")


def _clone(key, model, order):
    answer = _eleven("POST", key, "v1/voices/add", 120, data={"name": order.name}, files={"files": order.recording()}).json()
    cache.delete(_cache_name("voices", key))
    return Made(text=f"The copy is saved in the user's ElevenLabs account as {order.name}. " + (
        "ElevenLabs wants to verify the voice first: the user does that at elevenlabs.io, under Voices."
        if answer.get("requires_verification") else f"To use it: '@elevenlabs voice by {order.name}: text'."))


# ── Something new from a text ────────────────────────────────────────────────

def music_seconds(text, asked="") -> int:
    for source in (asked, text):
        minutes = re.search(r"\b(\d{1,2}(?:\.\d)?|an?|one|two|three)[\s-]*(?:m|mins?|minutes?)\b", source, re.IGNORECASE)
        seconds = re.search(r"\b(\d{1,3})[\s-]*(?:s|secs?|seconds?)\b", source, re.IGNORECASE)
        if minutes or seconds:
            many = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3}
            total = (float(many.get(minutes[1].lower(), 0) or minutes[1]) * 60 if minutes else 0) + (int(seconds[1]) if seconds else 0)
            return int(max(3, min(total, MAX_MUSIC)))
    return MUSIC_SECONDS


def _music(key, model, order):
    seconds = music_seconds(order.text, order.asked)
    without = re.compile(r"\binstrumental\b|\b(?:no|without(?: any)?) (?:vocals?|singing|lyrics|voices?)\b|\bbackground music\b", re.IGNORECASE)
    sung = re.search(r"\b(?:lyrics|sings?|singing|sung|singer|vocals?)\b", f"{order.asked} {order.text}", re.IGNORECASE)
    without = without.search(order.asked) or (without.search(order.text) and not sung)      # AIs sometimes write both
    sound = _eleven("POST", key, "v1/music", 240, params={"output_format": "mp3_44100_128"}, json={
        "prompt": order.text.replace(" | ", "\n")[:4000], "model_id": model, "music_length_ms": seconds * 1000,
        **({"force_instrumental": True} if without else {})}).content
    return Made([("", _heard(sound))], note=f"It is {seconds} seconds long. {MAX_MUSIC // 60} minutes is the most.")


def _dialogue(key, model, order):
    lines = _lines(order.text)
    voices = _speakers(key, dict.fromkeys(who for who, _ in lines))
    return Made([("", _heard(_eleven("POST", key, "v1/text-to-dialogue", 150, json={
        "model_id": model, "inputs": [{"text": words, "voice_id": voices[who]} for who, words in lines]}).content))])


def _flow(key, model, order):
    """Pictures and videos. Only the plans from Pro on can make them through the API."""
    video = model.startswith("veo")
    seconds = min((4, 6, 8), key=lambda s: abs(s - order.seconds))
    path, options = ("v1/flows/video", {"duration_secs": seconds, "generate_audio": order.sound}) if video else (
        "v1/flows/image", {"aspect_ratio": "1:1"})
    job = _eleven("POST", key, path, 40, json={"model_id": model, "prompt": order.text, **options}).json()["id"]
    data = _fetch(_wait(lambda: _eleven("GET", key, f"{path}/{job}", 20).json())["content_url"])
    if not video:
        return Made([("", media_router._as_jpeg(data, 1280))])
    if not media_type(data).startswith("video/"):
        raise _Failed("no video came back")
    return Made([("", data)], note=f"It is {seconds} seconds long, 720p and {'with' if order.sound else 'without'} sound.")


# ── From a recording ─────────────────────────────────────────────────────────

def _change(key, model, order):
    voice = _voice(key, order.name or order.text)
    return Made([("", _heard(_eleven("POST", key, f"v1/voice-changer/{voice}", 200, params={"output_format": "mp3_44100_128"},
                                     data={"model_id": model}, files={"audio": order.recording()}).content))])


def _clean(key, model, order):
    return Made([("", _heard(_eleven("POST", key, "v1/audio-isolation", 200, files={"audio": order.recording()}).content))],
                note="Only the voices are left." + (" It is the sound of the video, not the video itself." if order.recording("video/") else ""))


def _dub(key, model, order):
    language, source = _language(order.text, order.asked), order.recording()
    if source[2].startswith("video/"):
        # Only the older service gives the whole video back. When it is gone one day, the user still gets the sound
        try:
            job = _eleven("POST", key, "v1/dubbing", 120, data={"target_lang": language.split("-")[0]}, files={"file": source}).json()["dubbing_id"]
        except _Failed as e:
            if e.status not in (400, 403, 404, 405, 410, 422) or "permission" in e.code:
                raise
        else:
            _wait(lambda: _eleven("GET", key, f"v1/dubbing/{job}", 20).json())
            return Made([("", _eleven("GET", key, f"v1/dubbing/{job}/audio/{language.split('-')[0]}", 90).content)])
    project = _eleven("POST", key, "v1/dubbing/project", 120, data={"model_id": model, "target_language": language},
                      files={"file": source}).json()
    path = f"v1/dubbing/project/{project['project_id']}/language/{project['language_ids'][0]}"
    sound = _fetch(_wait(lambda: _eleven("GET", key, path, 20).json())["outputs"]["lossless_audio"])
    return Made([("", _heard(sound))], note="ElevenLabs gave only the new sound, not the video with it." if source[2].startswith("video/") else "")


def _lipsync(key, model, order):
    video, files = order.recording("video/"), {}
    # The sound of another file: one from this message, or one the user speaks about ("sync it to the voice you made")
    about_sound = re.search(r"\b(?:voice\w*|audio|sounds?|speech|songs?|recording|dub\w*|dialogue)\b", order.asked, re.IGNORECASE)
    sound = next((f for f in order.files if media_type(f["data"]).startswith("audio/") and (f["new"] or about_sound)), None)
    if sound:
        files["audio_file"] = (sound["name"], sound["data"], media_type(sound["data"]))
    job = _eleven("POST", key, "v1/lipsync", 150, data={"model_id": model}, files={"video_file": video, **files}).json()["lipsync_id"]
    done = _wait(lambda: _eleven("GET", key, f"v1/lipsync/{job}", 20).json())
    return Made([("", _fetch(done["outputs"]["synced_video"]))],
                note="" if sound else "The lips follow the sound that the video already had. For another sound, the user attaches it too.")


def _split(key, model, order):
    """The voice and the instruments of a song, each as its own file."""
    data = _eleven("POST", key, "v1/music/stem-separation", 240, params={"output_format": "mp3_44100_128"},
                   files={"file": order.recording()}, **({"data": {"stem_variation_id": model}} if model else {})).content
    files = []
    with zipfile.ZipFile(io.BytesIO(data)) as box:
        for item in box.infolist()[:12]:
            if not item.is_dir() and item.file_size < 40_000_000:
                sound = box.read(item)
                if media_type(sound).startswith("audio/"):
                    word = re.findall(r"[a-z]{3,}", item.filename.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower())
                    files.append((word[-1] if word else "track", sound))
    if not files:
        raise _Failed("no tracks came back")
    return Made(files, note="The tracks: " + ", ".join(word for word, _ in files) + ".")


def _score(key, model, order):
    effects = re.search(r"\b(?:sound effects?|sfx)\b", order.asked, re.IGNORECASE)
    return Made([("", _heard(_eleven("POST", key, "v1/music/video-to-music", 240, params={"output_format": "mp3_44100_128"}, data={
        "description": order.text[:1000], "add_sfx": "true" if effects else "false", **({"model_id": model} if model else {})},
        files={"videos": order.recording("video/")}).content))], note="It is the music alone, as long as the video.")


def _words(key, model, order) -> dict:
    return _eleven("POST", key, "v1/speech-to-text", 240, files={"file": order.recording()}, data={
        "model_id": model, "diarize": "true", "tag_audio_events": "true", "timestamps_granularity": "word"}).json()


def _transcript(key, model, order):
    heard = _words(key, model, order)
    if not (heard.get("text") or "").strip():
        raise MediaError("Nobody speaks in this recording, so there is nothing to write down.")
    turns = []
    for w in heard.get("words") or []:
        who = w.get("speaker_id")
        if w["type"] == "spacing" and turns:
            turns[-1][2] += w["text"]
        elif not turns or who != turns[-1][0]:
            turns.append([who, w.get("start") or 0, w["text"]])
        else:
            turns[-1][2] += w["text"]
    people = list(dict.fromkeys(t[0] for t in turns))
    text = heard["text"].strip() if len(people) < 2 else "\n".join(
        f"[{int(at // 60)}:{int(at % 60):02d}] Speaker {people.index(who) + 1}: {words.strip()}" for who, at, words in turns)
    return Made(text=f"The transcript of {order.recording()[0]}:\n{text}",
                paper=("Transcript.txt", text) if len(text) > 700 else ())


def _subtitles(key, model, order):
    """With the exact words, when the user typed them. Otherwise ElevenLabs writes down what it hears."""
    text, plain = order.text.strip(), " ".join(order.asked.split()).lower()
    if len(text) > 40 and " ".join(text.split()).lower()[:40] in plain:
        words = _eleven("POST", key, "v1/forced-alignment", 240, data={"text": text}, files={"file": order.recording()}).json()["words"]
    else:
        words = [w for w in _words(key, model, order).get("words") or [] if w["type"] == "word"]
    lines = srt([w for w in words if w["text"].strip()])
    if not lines:
        raise MediaError("Nobody speaks in this recording, so there are no subtitles.")
    return Made(text=f"The subtitles of {order.recording()[0]} (SRT):\n{lines}", paper=("Subtitles.srt", lines))


def srt(words) -> str:
    """Subtitles from [{"text", "start", "end"}]: a new one after a sentence, a pause, 80 letters or 6 seconds."""
    parts = []
    for w in words:
        last = parts[-1] if parts else None
        if (not last or w["start"] - last["end"] > 0.8 or w["end"] - last["start"] > 6
                or len(last["text"]) + len(w["text"]) > 79 or re.search(r"[.!?。।]$", last["text"])):
            parts.append({"text": w["text"].strip(), "start": w["start"], "end": w["end"]})
        else:
            last.update(text=f"{last['text']} {w['text'].strip()}", end=w["end"])

    def clock(t):
        ms = round(t * 1000)
        return f"{ms // 3_600_000:02d}:{ms // 60_000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "\n\n".join(f"{i}\n{clock(p['start'])} --> {clock(p['end'])}\n{p['text']}" for i, p in enumerate(parts, 1))


# ── Jobs that take a while ───────────────────────────────────────────────────

def _wait(look) -> dict:
    """Ask until the job is done. It is paid for, so a short problem on the way does not end it."""
    end = time.monotonic() + _WAIT
    while time.monotonic() < end:
        time.sleep(3)
        try:
            state = look()
        except requests.RequestException:
            continue
        except _Failed as e:
            if e.status < 500 and e.status != 429:
                raise
            continue
        if state["status"] in ("completed", "dubbed"):
            return state
        if state["status"] == "failed":
            why = state.get("error_message") or state.get("error") or ""
            why = why.get("message") or "" if isinstance(why, dict) else str(why)
            raise _Failed("the job failed", tell=f"ElevenLabs could not do this. {f'It says: {why[:200]}' if why else 'Please try another file or text.'}")
    raise MediaError("ElevenLabs needs longer than usual for this. It goes on working: look in your account at elevenlabs.io in a few minutes.")


def _fetch(url) -> bytes:
    if not str(url).startswith("https://"):
        raise _Failed("no address for the result")
    return _ask("GET", url, timeout=90).content             # a signed link: the key is not sent there


_WORK = {"voice": _speak, "music": _music, "dialogue": _dialogue, "design": _design, "keep": _keep, "change": _change, "clean": _clean,
         "dub": _dub, "lipsync": _lipsync, "split": _split, "score": _score, "transcript": _transcript, "subtitles": _subtitles,
         "clone": _clone, "voices": _list_voices, "image": _flow, "video": _flow}


def make(kind, text, keys, name="", asked="", files=(), sound=False, seconds=5) -> Made:
    """`name`: of a voice. `asked`: the message of the user. `files`: the recordings of the chat, the newest first."""
    order = _Order(text, name, asked, list(files), sound, seconds)
    return media_router._made(kind, {"elevenlabs": lambda key, model: _WORK[kind](key, model, order)}, keys, "elevenlabs",
                              slot=f"elevenlabs_{kind}" if kind in ("image", "video") else "")
