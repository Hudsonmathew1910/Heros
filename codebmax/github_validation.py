"""Checks every value the browser sends before it can reach a GitHub URL or request."""

import re

MAX_COMMIT_FILES = 200
MAX_COMMIT_CHARS = 8 * 1024 * 1024
MAX_MESSAGE_LENGTH = 5000
MAX_PATH_LENGTH = 1024
ALLOWED_MODES = {"100644", "100755"}
MAX_SEARCH_LENGTH = 200
MAX_COMMENT_LENGTH = 20000

_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_SHA = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_BRANCH_FORBIDDEN = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


class ValidationFailed(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def owner(value):
    if not isinstance(value, str) or not _OWNER.match(value):
        raise ValidationFailed("That repository owner isn't valid.")
    return value


def repo(value):
    if not isinstance(value, str) or not _REPO.match(value) or value in (".", ".."):
        raise ValidationFailed("That repository name isn't valid.")
    return value


def sha(value):
    if not isinstance(value, str) or not _SHA.match(value):
        raise ValidationFailed("That commit or file ID isn't valid.")
    return value


def branch(value):
    """Follow Git's ref name rules, which also rule out path traversal."""
    valid = (
        isinstance(value, str)
        and 0 < len(value) <= 200
        and not _BRANCH_FORBIDDEN.search(value)
        and ".." not in value
        and "//" not in value
        and "@{" not in value
        and value != "@"
        and not value.startswith(("/", "-"))
        and not value.endswith(("/", ".", ".lock"))
        and not any(part.startswith(".") or part.endswith(".lock") for part in value.split("/"))
    )
    if not valid:
        raise ValidationFailed("That branch name isn't valid.")
    return value


def file_path(value):
    if not isinstance(value, str) or not 0 < len(value) <= MAX_PATH_LENGTH:
        raise ValidationFailed("A file path isn't valid.")
    if "\\" in value or any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValidationFailed("A file path isn't valid.")
    for segment in value.split("/"):
        if segment in ("", ".", "..") or segment.lower() == ".git":
            raise ValidationFailed("A file path isn't valid.")
    return value


def message(value):
    if not isinstance(value, str) or not value.strip():
        raise ValidationFailed("Enter a commit message.")
    if len(value) > MAX_MESSAGE_LENGTH:
        raise ValidationFailed("That message is too long.")
    return value.strip()


def commit_changes(files, deletes):
    """Validate a commit's changes and return them as GitHub tree entries."""
    if not isinstance(files, list) or not isinstance(deletes, list):
        raise ValidationFailed("That commit isn't valid.")
    if not files and not deletes:
        raise ValidationFailed("There are no changes to commit.")
    if len(files) + len(deletes) > MAX_COMMIT_FILES:
        raise ValidationFailed(f"Commit up to {MAX_COMMIT_FILES} files at a time.")

    entries = []
    seen = set()
    total = 0
    for item in files:
        if not isinstance(item, dict):
            raise ValidationFailed("That commit isn't valid.")
        path = file_path(item.get("path"))
        mode = item.get("mode", "100644")
        if mode not in ALLOWED_MODES:
            raise ValidationFailed("A file mode isn't valid.")
        entry = {"path": path, "mode": mode, "type": "blob"}
        if "sha" in item:
            # A renamed file reuses its existing content.
            entry["sha"] = sha(item["sha"])
        else:
            content = item.get("content")
            if not isinstance(content, str):
                raise ValidationFailed("That commit isn't valid.")
            total += len(content)
            entry["content"] = content
        if path in seen:
            raise ValidationFailed("A file appears twice in this commit.")
        seen.add(path)
        entries.append(entry)

    if total > MAX_COMMIT_CHARS:
        raise ValidationFailed("This commit is larger than 8 MB. Commit fewer files at a time.")

    for path in deletes:
        path = file_path(path)
        if path in seen:
            raise ValidationFailed("A file appears twice in this commit.")
        seen.add(path)
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
    return entries


def number(value):
    """A pull request number."""
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationFailed("That number isn't valid.") from exc
    if not 0 < parsed < 10**9:
        raise ValidationFailed("That number isn't valid.")
    return parsed


def search_query(value):
    """Quote the text, so it can't add qualifiers such as repo: to the search."""
    if not isinstance(value, str) or not value.strip():
        raise ValidationFailed("Enter something to search for.")
    if len(value) > MAX_SEARCH_LENGTH:
        raise ValidationFailed("That search is too long.")
    return '"' + value.replace("\\", " ").replace('"', " ").strip() + '"'


def comment_body(value):
    if not isinstance(value, str) or not value.strip():
        raise ValidationFailed("Enter a comment.")
    if len(value) > MAX_COMMENT_LENGTH:
        raise ValidationFailed("That comment is too long.")
    return value.strip()


def description(value):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 350 or any(ord(c) < 32 for c in value):
        raise ValidationFailed("That description isn't valid.")
    return value
