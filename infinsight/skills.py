"""
infinsight/skills.py
--------------------
Skills for data analysis, used with /name in an Infinsight question ("/trend of sales by month").
Each is a SKILL.md in infinsight/skills/<name>/, in the same format as the Heros skills, with one more line:
`files: table` (CSV and Excel), `document` (PDF) or `any`. A skill is offered only for the files it fits.

Its instructions go to both AI calls: the one that writes the pandas code and the one that writes the answer.

Users can add more in Infinsight > Settings > Skills: their own files, or skills of the Heros chat (AnalysisSkill).
These work with every kind of file, and one with the name of a skill above replaces it for that user.
"""

import re
from functools import lru_cache
from pathlib import Path

from backend import skill_files
from backend.make_files import skill_makes
from backend.models import UserSkill

from .models import AnalysisSkill

FOLDER = Path(__file__).parent / "skills"
_KINDS = {"csv": "table", "excel": "table", "pdf": "document"}


@lru_cache(maxsize=1)
def _all() -> dict:
    found = {}
    for path in sorted(FOLDER.glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        skill = skill_files.parse(text, own=True)
        files = re.search(r"^files:[ \t]*(\w+)", text, re.MULTILINE)
        found[skill.name] = (skill, files.group(1).lower() if files else "any")
    return found


def _added(user):
    return AnalysisSkill.objects.filter(user=user).order_by("name") if user else []


def for_file(file_type: str, user=None) -> dict:
    """{name: Skill} of the skills that fit this kind of file, with the ones the user added."""
    kind = _KINDS.get(file_type, "any")
    skills = {name: skill for name, (skill, files) in _all().items() if files in ("any", kind)}
    skills.update((s.name, skill_files.Skill(s.name, s.description, s.instructions)) for s in _added(user))
    return skills


def listing(user=None) -> list[dict]:
    """For the / menu and the settings. `source`: "infinsight" (built in), "chat" or "own"."""
    found = {name: {"name": name, "description": skill.description, "files": files, "source": "infinsight"}
             for name, (skill, files) in _all().items()}
    found.update((s.name, {"name": s.name, "description": s.description, "files": "any",
                           "source": "chat" if s.from_chat else "own"}) for s in _added(user))
    return sorted(found.values(), key=lambda s: s["name"])


def split(message: str, skills: dict):
    """The /skills typed in the question (three at most) and the question without them."""
    return skill_files.split_commands(message, skills)


def instructions(names, skills: dict) -> str:
    """The text both AI calls get for the skills in use; empty without skills."""
    parts = [f'<skill name="{n}">\n{skills[n].instructions}\n</skill>' for n in names if n in skills]
    if not parts:
        return ""
    return ("### SKILLS THE USER CHOSE\nFollow these instructions for this answer (without mentioning them). "
            "When there are several, combine them in one answer.\n" + "\n".join(parts))


# ── Skills a user adds ───────────────────────────────────────────────────────

def chat_skills(user) -> dict:
    """
    {name: (Skill, is_own)}: the skills of the Heros chat that also work here. Those that make files or research
    the web are left out, because Infinsight does neither.
    """
    skills = {name: (skill, False) for name, skill in skill_files.built_in().items()}
    skills.update((s.name, (skill_files.Skill(s.name, s.description, s.instructions), True))
                  for s in UserSkill.objects.filter(user=user))
    return {name: pair for name, pair in sorted(skills.items())
            if not pair[0].research and not skill_makes(pair[0].instructions)}


def add(user, skill, from_chat=False):
    """Save a skill for this user; one of the same name is replaced. Raises SkillError when there is no room."""
    mine = AnalysisSkill.objects.filter(user=user)
    if mine.count() >= skill_files.MAX_SKILLS and not mine.filter(name=skill.name).exists():
        raise skill_files.SkillError(f"You can keep {skill_files.MAX_SKILLS} skills. Delete one first.")
    AnalysisSkill.objects.update_or_create(user=user, name=skill.name, defaults={
        "description": skill.description, "instructions": skill.instructions, "from_chat": from_chat})
