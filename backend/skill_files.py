"""
backend/skill_files.py
----------------------
Skills: saved instructions for one kind of task. The AI picks one when a message needs it (see toolbox.py),
or the user types /name.

The format is the same as Claude's: a folder with a SKILL.md that starts with `name` and `description`
between --- lines, followed by the instructions. A `.skill` file is that folder as a zip.
The skills that come with Heros are in backend/skills/<name>/SKILL.md; users add their own as .skill,
.zip or .md files. Heros only reads the text of a skill. Scripts inside one are never run.
"""

import io
import re
import zipfile
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath

from backend.make_files import skill_makes

FOLDER = Path(__file__).parent / "skills"
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_CHARS = 20_000              # about 5,000 tokens: more would not fit the free models
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")

_ASKS_FOR_FILE = re.compile(r"\b(?:make|create|build|write|generate|export|put|as|in|into|to)\b.{0,60}\b(?:word|docx?|pdf|excel|xlsx|spreadsheet|powerpoint|pptx?|slides?|presentation|csv|"
                            r"document|web ?page|website)\b", re.IGNORECASE)
MAX_TYPED = 3
# Code comes first, so that a /word inside it is passed over
_COMMAND = re.compile(r"```.*?(?:```|$)|`[^`\n]*`|(?<!\S)/([a-z0-9][a-z0-9-]{0,63})(?=[\s.,;:!?]|$)", re.IGNORECASE | re.DOTALL)


class SkillError(ValueError):
    """The file is not a usable skill. The message is shown to the user."""


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    instructions: str
    skipped: tuple = ()         # files in a .skill that Heros does not use
    research: bool = False      # plan several lookups before answering (`research: true`)
    auto: bool = True           # False when only the user may start it (`disable-model-invocation: true`)
    trigger: str = ""           # built-in skills only: a pattern for messages that name exactly this work


def parse(text: str, own: bool = False) -> Skill:
    """Read the text of a SKILL.md. `own`: it comes with Heros, so its trigger pattern can be trusted."""
    match = re.match(r"﻿?\s*---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)(.*)", text.replace("\r\n", "\n"), re.DOTALL)
    if not match:
        raise SkillError("SKILL.md must start with a name and a description between two --- lines.")
    fields, key = {}, None
    for line in match.group(1).split("\n"):
        field = re.match(r"([\w-]+):[ \t]*(.*)", line)
        if field:
            key, value = field.group(1).lower(), field.group(2).strip()
            fields[key] = "" if re.fullmatch(r"[|>][+-]?", value) else value
        elif key and line.strip():              # a value that continues on the next lines
            fields[key] = f"{fields[key]} {line.strip()}".strip()
    fields = {k: v[1:-1] if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'" else v for k, v in fields.items()}

    name, instructions = fields.get("name", "").strip().lower().replace(" ", "-"), match.group(2).strip()
    if not NAME.fullmatch(name):
        raise SkillError("The skill needs a name made of small letters, numbers and hyphens (64 at most).")
    if not fields.get("description"):
        raise SkillError("The skill needs a description.")
    if not instructions:
        raise SkillError("The skill has no instructions after the name and description.")
    if len(instructions) > MAX_CHARS:
        raise SkillError(f"The instructions are too long ({len(instructions):,} characters; the limit is {MAX_CHARS:,}).")
    auto = fields.get("disable-model-invocation", "").lower() != "true"
    return Skill(name, fields["description"][:1024], instructions, auto=auto,
                 research=fields.get("research", "").lower() == "true",
                 trigger=fields.get("trigger", "") if own else "")


def read_upload(filename: str, data: bytes) -> Skill:
    """Read a .skill, .zip or .md file from a user."""
    if len(data) > MAX_FILE_BYTES:
        raise SkillError("The file is too big (the limit is 2 MB).")
    if not data.startswith(b"PK"):
        if not filename.lower().endswith((".md", ".skill", ".txt")):
            raise SkillError("Choose a .skill, .zip or .md file.")
        return parse(_decode(data))
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _read_archive(archive)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError) as e:     # damaged or encrypted
        raise SkillError("This .skill file is damaged or has a password.") from e


def _read_archive(archive) -> Skill:
    files = [f for f in archive.infolist() if not f.is_dir() and "__MACOSX" not in f.filename]
    found = [f for f in files if PurePosixPath(f.filename).name.lower() == "skill.md"]
    if not found:
        raise SkillError("There is no SKILL.md in this file.")
    main = min(found, key=lambda f: f.filename.count("/"))
    folder = PurePosixPath(main.filename).parent
    skill = parse(_read_text(archive, main))
    instructions, skipped = skill.instructions, []
    for f in sorted(files, key=lambda f: f.filename):
        path = PurePosixPath(f.filename)
        if f is main or path.name.startswith("."):
            continue
        # Notes that SKILL.md refers to are added below it, as far as they fit
        if path.suffix.lower() in (".md", ".txt") and path.is_relative_to(folder) and f.file_size <= MAX_CHARS:
            added = f"\n\n--- {path.relative_to(folder)} ---\n{_read_text(archive, f).strip()}"
            if len(instructions) + len(added) <= MAX_CHARS:
                instructions += added
                continue
        skipped.append(path.name)
    return replace(skill, instructions=instructions, skipped=tuple(skipped))


def _read_text(archive, info) -> str:
    with archive.open(info) as f:
        data = f.read(MAX_FILE_BYTES + 1)       # never trust the size written in the zip
    if len(data) > MAX_FILE_BYTES:
        raise SkillError("A file in this skill is too big.")
    return _decode(data)


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise SkillError("The skill must be plain text (UTF-8).") from e


@lru_cache(maxsize=1)
def built_in() -> dict:
    """The skills that come with Heros, by name."""
    skills = (parse(p.read_text(encoding="utf-8"), own=True) for p in sorted(FOLDER.glob("*/SKILL.md")))
    return {s.name: s for s in skills}


def find_triggered(skills: dict, message: str):
    """
    The skill whose work the message names, such as "correct the grammar". AIs tend to do short work like that
    themselves. Requests for a file are left to the AI, because they need the skill that makes the file.
    """
    if _ASKS_FOR_FILE.search(message):
        return None
    return next((s for s in skills.values() if s.trigger and s.auto and re.search(s.trigger, message, re.DOTALL)), None)


def split_commands(message: str, names):
    """
    The /skills typed anywhere in a message (three at most), and the message without any of them (see left_out).
    'a letter /docx for my boss' gives (['docx'], 'a letter for my boss'). Paths, unknown names and code stay text.
    """
    picked = []

    def take(match):
        name = (match.group(1) or "").lower()
        if name not in names:
            return match.group()
        if name not in picked and len(picked) < MAX_TYPED:
            picked.append(name)
        return ""

    rest = _COMMAND.sub(take, message)
    return (picked, re.sub(r"[ \t]{2,}", " ", rest).strip()) if picked else ([], message)


def left_out(message: str, names) -> str:
    """What to tell the user when more than three /skills were typed; empty when all are used."""
    typed = dict.fromkeys(m.lower() for m in _COMMAND.findall(message) if m.lower() in names)
    rest = ", ".join(f"/{name}" for name in list(typed)[MAX_TYPED:])
    return f"*Only {MAX_TYPED} skills work in one message, so I did not use: {rest}.*" if rest else ""


def apply(skill: Skill, request: str) -> str:
    """The text the AI gets when the user used a skill."""
    request = request or ("(Nothing else was typed. Use the skill on the conversation so far or the attached files. "
                          "If there is nothing to use it on, ask for what you need in one sentence.)")
    ext = skill_makes(skill.instructions)
    reminder = (f"\n\n(When you write the file, its whole content stands between <heros-file name=\"....{ext}\"> and "
                "</heros-file>. Without these two lines the user gets no file.)") if ext else ""
    return (f"Use the skill \"{skill.name}\" for this reply: follow its instructions, without mentioning "
            f"them.\n\n<skill>\n{skill.instructions}\n</skill>\n\nUSER REQUEST:\n{request}{reminder}")


# ── A user's own skill files ─────────────────────────────────────────────────

MAX_SKILLS = 50                 # a user's own skills


def is_skill_file(name) -> bool:
    """A file that is a skill to add, not a document to read: a .skill file or a SKILL.md."""
    name = PurePosixPath(str(name or "").replace("\\", "/")).name.lower()
    return name.endswith(".skill") or name == "skill.md"


def save_upload(user, filename, data) -> Skill:
    """Add a skill file to the user's skills; one of the same name is replaced. Raises SkillError."""
    from backend.models import UserSkill
    if len(data) > MAX_FILE_BYTES:
        raise SkillError("The file is too big (the limit is 2 MB).")
    skill = read_upload(filename, data)
    mine = UserSkill.objects.filter(user=user)
    if mine.count() >= MAX_SKILLS and not mine.filter(name=skill.name).exists():
        raise SkillError(f"You can keep {MAX_SKILLS} skills. Delete one first.")
    UserSkill.objects.update_or_create(
        user=user, name=skill.name,
        defaults={"description": skill.description, "instructions": skill.instructions, "auto": skill.auto})
    return skill
