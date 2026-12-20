"""
backend/file_safety.py
----------------------
Looks at the content of an uploaded file before a parser opens it. The name of a file proves nothing.
"""

import io
import zipfile

MAX_UNZIPPED = 200 * 1024 * 1024        # Word and Excel files are zips, and a tiny one can hold gigabytes
_MAX_PARTS = 5000


def zip_problem(data: bytes) -> str:
    """Why this Word or Excel file must not be opened, or ''."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            parts = archive.infolist()
    except (zipfile.BadZipFile, ValueError, OSError):
        return "The file is damaged."
    # A part cannot give more than the size written in the zip: Python stops reading there
    if len(parts) > _MAX_PARTS or sum(p.file_size for p in parts) > MAX_UNZIPPED:
        return "The file is too big when it is opened."
    return ""


def content_problem(ext: str, data: bytes) -> str:
    """Why `data` is not a usable file of this kind, or ''."""
    wrong = f"This is not a real .{ext} file."
    if ext == "pdf":
        return "" if b"%PDF-" in data[:1024] else wrong
    if ext == "csv":
        return wrong if b"\0" in data[:8192] else ""
    if ext in ("xlsx", "xls", "docx"):
        if data.startswith(b"PK"):
            return zip_problem(data)
        old_office = data.startswith(b"\xd0\xcf\x11\xe0")       # .xls from before 2007, also files with a password
        return "" if old_office and ext != "docx" else wrong
    return wrong
