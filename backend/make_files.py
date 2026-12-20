"""
backend/make_files.py
---------------------
Turns what the AI writes into real files: Word, PDF, Excel, PowerPoint and more.

The file skills let the AI write `<heros-file name="report.docx">...</heros-file>` in its reply, with simple
Markdown inside. That text stays in the chat, so the AI can read and change it later. The page shows it as a
card, and asks for the real file when the user downloads it, so no file is ever stored on the server.
"""

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

MAX_CHARS = 200_000
FONTS = Path(__file__).parent / "fonts"
ACCENT = "1F4E79"


class FileError(ValueError):
    """The message is shown to the user."""


def tidy(reply: str) -> str:
    """AIs sometimes put the whole file in a ``` block. The page could then not see it."""
    return re.sub(r'```[\w-]*[ \t]*\n(\s*<heros-file name=.*?</heros-file>)\s*\n```', r'\1', reply, flags=re.DOTALL)


_SKILL_FILE = re.compile(r'<heros-file name="[^"]+\.(\w+)">')
_STARTS = {
    "docx": r"^#{1,2} ", "pdf": r"^#{1,2} ", "xlsx": r"^(?:#{1,2} |\|)", "pptx": r"^(?:accent:|#{1,2} )",
    "html": r"<!doctype html|<html", "skill": r"^---\s*\nname:", "md": r"^#{1,2} ",
}

# ── Does the user want a file? ───────────────────────────────────────────────

_FORMATS = {"markdown": "md", "text": "txt", "word": "docx", "doc": "docx", "excel": "xlsx", "spreadsheet": "xlsx",
            "powerpoint": "pptx", "ppt": "pptx", "yml": "yaml"}
_NAMED = r"(markdown|md|txt|csv|pdf|docx?|xlsx|excel|pptx?|powerpoint)"
_WITH_FILE = (r"(markdown|md|txt|text|csv|pdf|docx?|word|xlsx|excel|pptx?|powerpoint|json|xml|ya?ml|html|css|js|py|sql|svg|ics)"
              r"[ -](?:file|document)")
_WANTS = [re.compile(p, re.IGNORECASE) for p in (
    rf"\b(?:in|as|on|into)\s+(?:an?\s+|the\s+)?\.?{_NAMED}\b(?!\s+(?:i|you|we|that|which|is|are|has)\b)",
    r"\b(?:in|as)\s+(?:an?\s+)?(?:ms\s+|microsoft\s+)?(word)\s+(?:file|format|document)\b",
    rf"\b(?:convert|export|turn|change|save)\b.{{0,60}}\bto\s+(?:an?\s+)?\.?{_NAMED}\b",
    r"\b(?:give|make|create|generate|write|export|save|send|provide|prepare|produce|need|want|download|build|get)\b.{0,60}?"
    rf"(?<!the )(?<!this )(?<!that )(?<!my )(?<!of )(?<!from )(?<!attached )(?<!uploaded )\b{_WITH_FILE}\b",
)]
_WANTS_ANY = re.compile(r"\b(?:in|as)\s+(?:an?\s+)?file\s+format\b|\bas\s+an?\s+(?:downloadable\s+)?file\b|\bdownloadable\s+file\b",
                        re.IGNORECASE)
# Questions about files, and programs that work with them
_NOT_WANTED = re.compile(
    r"^\W*(?:what|why|which|who|when|is|are|does|did)\b|\bhow\s+(?:to|do|can|does|many|much)\b|"
    r"\b(?:code|script|function|program|parser|regex|query|app|tool)\s+(?:to|that|which|for|in|using)\b|"
    r"\b(?:not|never|don'?t)\b.{0,20}\b(?:file|pdf|word|docx?|md|markdown|csv|excel|xlsx)\b", re.IGNORECASE)


def wanted(message: str) -> str:
    """The kind of file the user asks for ("md"), "file" when they do not say which, or ""."""
    if _NOT_WANTED.search(message):
        return ""
    for pattern in _WANTS:
        found = pattern.search(message)
        if found:
            kind = found.group(1).lower()
            return _FORMATS.get(kind, kind)
    return "file" if _WANTS_ANY.search(message) else ""


def how_to_hand_over(ext: str) -> str:
    """For files that need no skill, such as .md"""
    ending = "a fitting ending, such as .docx, .md or .csv" if ext == "file" else f"the ending .{ext}"
    return ("\n\n[The user wants a real file, and Heros makes it from your reply. Write one short sentence, then the whole content "
            "of the file between these two lines, not inside a ``` block:\n"
            f"<heros-file name=\"Short clear name.{'md' if ext == 'file' else ext}\">\n</heros-file>\n"
            f"Give it a name that fits, with {ending}. The user gets a card with a Download button, so do not repeat the content and "
            "do not tell them to copy or save it.]")


def skill_makes(instructions: str) -> str:
    """The kind of file a skill makes ("docx"), or "" when it makes none."""
    found = _SKILL_FILE.search(instructions)
    return found.group(1) if found else ""


def rescue(reply: str, ext: str) -> str:
    """AIs sometimes write the file but forget the <heros-file> around it. Without this the user gets no file."""
    if ext in (*_PLAIN, "csv") and ext != "html" and "<heros-file" not in reply:
        # The last ``` closes a Markdown file, because it can hold code blocks itself
        names = {"md": "markdown|md", "txt": "text|txt|plaintext", "yaml": "ya?ml"}.get(ext, ext)
        block = re.search(rf"^```(?:{names})[ \t]*\n(.{'*' if ext == 'md' else '*?'})\n```[ \t]*$", reply,
                          re.IGNORECASE | re.DOTALL | re.MULTILINE)
        if block and block.group(1).strip():
            content = block.group(1).strip("\n")
            title = re.search(r"^# (.*)", content, re.MULTILINE) if ext == "md" else None
            return (f'{reply[:block.start()].strip()}\n\n<heros-file name="{_file_name(title)}.{ext}">\n{content}\n</heros-file>'
                    f'\n\n{reply[block.end():].strip()}').strip()
    start = re.search(_STARTS.get(ext, r"(?!)"), reply, re.IGNORECASE | re.MULTILINE)
    if "<heros-file" in reply or not start or len(reply) - start.start() < 200:
        return reply
    before, content = reply[:start.start()], reply[start.start():].strip()
    before = re.sub(r"```[\w-]*\s*$", "", before).strip()
    after = ""
    if ext == "html" and "</html>" in content.lower():
        end = content.lower().rindex("</html>") + len("</html>")
        content, after = content[:end], content[end:].strip("`\n ")
    content = re.sub(r"\n```\s*$", "", content) if content.count("```") % 2 else content
    title = re.search(r"<title>(.*?)</title>", content, re.IGNORECASE | re.DOTALL) if ext == "html" else (
        re.search(r"^name:(.*)", content, re.MULTILINE) if ext == "skill" else re.search(r"^#{1,2} (.*)", content, re.MULTILINE))
    return f'{before}\n\n<heros-file name="{_file_name(title)}.{ext}">\n{content}\n</heros-file>\n\n{after}'.strip()


def _file_name(title) -> str:
    return " ".join(re.sub(r"[^\w .-]+", " ", plain(title.group(1)) if title else "").split())[:60].strip() or "File"


def clean_name(name: str) -> str:
    name = re.sub(r'[\x00-\x1f\\/:*?"<>|]+', " ", str(name)).strip(" .")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        raise FileError("The file name needs an ending, like .docx")
    return f"{stem[:100].strip() or 'file'}.{ext.lower()}"


def make(name: str, content: str) -> tuple[str, bytes, str]:
    """(file name, the file, its type)"""
    name = clean_name(name)
    ext = name.rpartition(".")[2]
    if ext not in _MAKERS:
        raise FileError(f"Heros cannot make .{ext[:10]} files.")
    if not isinstance(content, str) or not content.strip():
        raise FileError("The file is empty.")
    if len(content) > MAX_CHARS:
        raise FileError("The file is too long.")
    maker, mime = _MAKERS[ext]
    # Characters that XML, and so Office files, cannot hold
    content = re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿\ud800-\udfff]", "", content.replace("\r\n", "\n"))
    return name, maker(content), mime


# ── Reading the Markdown ─────────────────────────────────────────────────────

@dataclass
class Block:
    kind: str                   # heading, text, item, table, code, quote, line, page
    text: str = ""
    level: int = 0              # of a heading, or how deep a list item is
    number: str = ""            # of a numbered item
    rows: list = field(default_factory=list)
    chart: str = ""             # bar, line or pie


_SEPARATOR = re.compile(r"[\s|:-]*-[\s|:-]*")


def _cells(line):
    cells = re.split(r"(?<!\\)\|", line.strip().removeprefix("|").removesuffix("|"))
    return [c.strip().replace("\\|", "|") for c in cells]


def read_blocks(text: str) -> list[Block]:
    blocks, paragraph, chart = [], [], ""
    lines = text.split("\n")

    def close():
        if paragraph:
            blocks.append(Block("text", " ".join(paragraph)))
            paragraph.clear()

    i = 0
    while i < len(lines):
        line, i = lines[i].rstrip(), i + 1
        bare = line.strip()
        item = re.match(r"(\s*)(?:[-*+•]|(\d+)[.)])\s+(.*)", line)
        if bare.startswith("```"):
            close()
            code = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            blocks.append(Block("code", "\n".join(code)))
        elif not bare:
            close()
        elif re.match(r"chart:\s*(bar|line|pie)\b", bare, re.IGNORECASE):
            close()
            chart = re.search(r"bar|line|pie", bare, re.IGNORECASE).group().lower()
        elif "|" in bare and i < len(lines) and "|" in lines[i] and (
                _SEPARATOR.fullmatch(lines[i]) or (bare[0] == "|" and lines[i].strip()[0] == "|")):     # AIs forget the --- line
            close()
            rows = [_cells(bare)]
            i += bool(_SEPARATOR.fullmatch(lines[i]))
            while i < len(lines) and "|" in lines[i]:
                rows.append(_cells(lines[i]))
                i += 1
            width = len(rows[0])
            blocks.append(Block("table", rows=[(r + [""] * width)[:width] for r in rows], chart=chart))
            chart = ""
        elif re.match(r"#{1,6}\s", bare):
            close()
            marks, _, title = bare.partition(" ")
            blocks.append(Block("heading", title.strip().rstrip("#").strip(), len(marks)))
        elif re.fullmatch(r"-{3,}|\*{3,}|_{3,}", bare):
            close()
            blocks.append(Block("line"))
        elif bare.lower() in ("<pagebreak>", "\\pagebreak", "[page break]"):
            close()
            blocks.append(Block("page"))
        elif item:
            close()
            depth = min(len(item.group(1).expandtabs(4)) // 2, 4)
            blocks.append(Block("item", item.group(3), depth, item.group(2) or ""))
        elif bare.startswith(">"):
            close()
            blocks.append(Block("quote", bare.lstrip("> ")))
        else:
            paragraph.append(bare)
    close()
    return blocks


_INLINE = re.compile(
    r"\*\*\*(?P<both>.+?)\*\*\*|\*\*(?P<bold>.+?)\*\*|(?<![\w*])\*(?P<italic>[^*\s][^*]*?)\*(?![\w*])|"
    r"`(?P<code>[^`]+)`|\[(?P<label>[^\]]+)\]\((?P<url>https?://[^\s)]+)\)")


def read_inline(text: str) -> list[tuple]:
    """[(text, style, link)], where style is '', 'b', 'i', 'bi' or 'code'"""
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    parts, at = [], 0
    for m in _INLINE.finditer(text):
        if m.start() > at:
            parts.append((text[at:m.start()], "", ""))
        for key, style in (("both", "bi"), ("bold", "b"), ("italic", "i"), ("code", "code"), ("label", "")):
            if m[key] is not None:
                parts.append((m[key], style, m["url"] or ""))
        at = m.end()
    if at < len(text):
        parts.append((text[at:], "", ""))
    return parts


def plain(text: str) -> str:
    return "".join(t for t, _, _ in read_inline(text))


_NUMBER = re.compile(r"(-?)\s*([$€£₹¥]?)\s*(-?\d[\d,]*(?:\.\d+)?)\s*(%?)")
_TOTALS = ("total", "sum", "average", "grand total")


def number(text: str):
    """(value, Excel format) when a cell holds a number, else None. Keeps ids like 007 and phone numbers as text."""
    m = _NUMBER.fullmatch(text.strip())
    if not m or re.match(r"-?0\d", m[3]) or len(re.sub(r"\D", "", m[3])) > 15:
        return None
    value = float(m[3].replace(",", ""))
    if m[1]:
        value = -value
    places = len(m[3].partition(".")[2])
    shown = ("#,##0" if "," in m[3] or m[2] else "0") + (f".{'0' * places}" if places else "")
    if m[4]:
        return value / 100, f"{shown}%"
    if value == int(value) and not places:
        value = int(value)
    return value, f'"{m[2]}"{shown}' if m[2] else shown


def _chart_data(rows):
    """(labels, [(name, values)]) of a table whose first column has the labels"""
    columns = []
    for c in range(1, len(rows[0])):
        values = [number(plain(r[c])) for r in rows[1:]]
        if values and all(values):
            columns.append((plain(rows[0][c]), [v[0] for v in values]))
    return ([plain(r[0]) for r in rows[1:]], columns) if columns else None


# ── Word ─────────────────────────────────────────────────────────────────────

def _docx(content):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(2.3)
    section.top_margin = section.bottom_margin = Cm(2.2)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(11)
    normal.paragraph_format.space_after, normal.paragraph_format.line_spacing = Pt(8), 1.12
    for level, size in enumerate((24, 17, 14, 12, 11, 11, 11)):
        style = doc.styles["Title" if level == 0 else f"Heading {level}"]
        style.font.size, style.font.color.rgb = Pt(size), RGBColor.from_string(ACCENT)
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        fonts.attrib.clear()                    # the template's theme font would win over the name
        style.font.name = "Calibri"

    def element(tag, **attributes):
        e = OxmlElement(f"w:{tag}")
        for key, value in attributes.items():
            e.set(qn(f"w:{key}"), value)
        return e

    def write(paragraph, text, bold=False, color=None):
        for part, style, url in read_inline(text):
            run = paragraph.add_run(part)
            run.bold, run.italic = bold or style in ("b", "bi") or None, style in ("i", "bi") or None
            if style == "code":
                run.font.name, run.font.size = "Consolas", Pt(10)
            if color:
                run.font.color.rgb = RGBColor.from_string(color)
            if url:
                run.font.color.rgb, run.font.underline = RGBColor(0x05, 0x63, 0xC1), True
                link = element("hyperlink")
                link.set(qn("r:id"), doc.part.relate_to(
                    url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True))
                paragraph._p.append(link)
                link.append(run._r)

    def new_number_list(start):
        """Every numbered list counts from its own start."""
        numbering = doc.part.numbering_part.element
        base = doc.styles["List Number"].element.pPr.numPr.numId.val
        abstract = next(n for n in numbering.num_lst if n.numId == base).abstractNumId.val
        num = numbering.add_num(abstract)
        num.add_lvlOverride(ilvl=0).add_startOverride(start)
        return num.numId

    blocks = read_blocks(content)
    has_title = bool(blocks) and blocks[0].kind == "heading" and blocks[0].level == 1
    if has_title:
        doc.core_properties.title = plain(blocks[0].text)[:200]
    number_list = None
    for i, b in enumerate(blocks):
        if b.kind != "item":
            number_list = None
        if b.kind == "heading":
            level = 0 if has_title and i == 0 else min(max(b.level - has_title, 1), 6)
            write(doc.add_heading(level=level), b.text)
        elif b.kind == "text":
            write(doc.add_paragraph(), b.text)
        elif b.kind == "item":
            depth = min(b.level, 2)
            p = doc.add_paragraph(style=("List Number" if b.number else "List Bullet") + (f" {depth + 1}" if depth else ""))
            p.paragraph_format.space_after = Pt(3)
            if b.number and not depth:
                number_list = number_list or new_number_list(int(b.number[:6]))
                numbering = p._p.get_or_add_pPr().get_or_add_numPr()
                numbering.get_or_add_ilvl().val = 0
                numbering.get_or_add_numId().val = number_list
            write(p, b.text)
        elif b.kind == "quote":
            write(doc.add_paragraph(style="Intense Quote"), b.text)
        elif b.kind == "code":
            p = doc.add_paragraph()
            p._p.get_or_add_pPr().append(element("shd", val="clear", color="auto", fill="F3F4F6"))
            run = p.add_run(b.text)
            run.font.name, run.font.size = "Consolas", Pt(9.5)
        elif b.kind == "page":
            doc.add_page_break()
        elif b.kind == "line":
            border = element("pBdr")
            border.append(element("bottom", val="single", sz="6", space="1", color="BFBFBF"))
            doc.add_paragraph()._p.get_or_add_pPr().append(border)
        elif b.kind == "table":
            table = doc.add_table(rows=0, cols=len(b.rows[0]), style="Table Grid")
            for r, row in enumerate(b.rows):
                new = table.add_row()
                new._tr.get_or_add_trPr().append(element("cantSplit"))
                if r == 0:
                    new._tr.get_or_add_trPr().append(element("tblHeader"))     # repeated on every page
                for cell, text in zip(new.cells, row):
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_after = p.paragraph_format.space_before = Pt(3)
                    write(p, text, bold=r == 0, color="FFFFFF" if r == 0 else None)
                    if r == 0:
                        cell._tc.get_or_add_tcPr().append(element("shd", val="clear", color="auto", fill=ACCENT))
                    elif number(plain(text)):
                        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            doc.add_paragraph().paragraph_format.space_after = Pt(4)

    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for kind in ("begin", "", "end"):           # the page number
        run = footer.add_run()
        run.font.size = Pt(9)
        e = element("fldChar", fldCharType=kind) if kind else element("instrText")
        if not kind:
            e.text = "PAGE"
        run._r.append(e)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# ── PDF ──────────────────────────────────────────────────────────────────────

# Fonts for other scripts and symbols, only loaded when the text has them
_EXTRA_FONTS = (("NotoSansDevanagari-Regular", "\u0900-\u097f"), ("NotoSansTamil-Regular", "\u0b80-\u0bff"),
                ("DejaVuSans", "\u0600-\u06ff\u2190-\u2bff\U0001f600-\U0001f64f"))


def _pdf(content):
    from fpdf import FPDF, FontFace

    accent = tuple(bytes.fromhex(ACCENT))
    link_color = (5, 99, 193)

    class Pdf(FPDF):
        def footer(self):
            self.set_y(-14)
            self.set_font("Noto", size=8)
            self.set_text_color(120)
            self.cell(0, 8, str(self.page_no()), align="C")

    pdf = Pdf(format="A4")
    pdf.set_margins(21, 20, 21)
    pdf.set_auto_page_break(True, 20)
    for style, file in (("", "Regular"), ("B", "Bold"), ("I", "Italic"), ("BI", "BoldItalic")):
        pdf.add_font("Noto", style, FONTS / f"NotoSans-{file}.ttf")
    pdf.add_font("Mono", "", FONTS / "NotoSansMono-Regular.ttf")
    extra = [name for name, letters in _EXTRA_FONTS if re.search(f"[{letters}]", content)]
    for name in extra:
        pdf.add_font(name, "", FONTS / f"{name}.ttf")
    if extra:
        pdf.set_fallback_fonts(extra, exact_match=False)
    if re.search("[\u0600-\u06ff\u0900-\u097f\u0b80-\u0bff]", content):
        pdf.set_text_shaping(True)              # joins the letters correctly
    pdf.add_page()

    def write(text, size=10.5, color=(40, 40, 40), bold=False, height=5.6):
        for part, style, url in read_inline(text):
            mono = style == "code"
            marks = "" if mono else ("B" if bold or style in ("b", "bi") else "") + ("I" if style in ("i", "bi") else "")
            pdf.set_font("Mono" if mono else "Noto", marks, size * 0.92 if mono else size)
            pdf.set_text_color(*(link_color if url else color))
            pdf.write(height, part, url)

    blocks = read_blocks(content)
    if blocks and blocks[0].kind == "heading":
        pdf.set_title(plain(blocks[0].text)[:200])
    left = pdf.l_margin
    for i, b in enumerate(blocks):
        pdf.set_x(left)
        if b.kind == "heading":
            size = (20, 15, 12.5, 11, 10.5, 10.5)[b.level - 1]
            if pdf.will_page_break(size + 16):      # never a heading alone at the bottom
                pdf.add_page()
            elif i:
                pdf.ln(2 if b.level > 2 else 4)
            write(b.text, size, accent, bold=True, height=size * 0.5)
            pdf.ln(size * 0.5 + 2)
            if b.level == 1:
                pdf.set_draw_color(*accent)
                pdf.line(left, pdf.get_y(), pdf.w - left, pdf.get_y())
                pdf.ln(4)
        elif b.kind == "text":
            write(b.text)
            pdf.ln(8.4)
        elif b.kind in ("item", "quote"):
            quote = b.kind == "quote"
            indent = left + (4 if quote else 6 + 6 * b.level)
            top, page = pdf.get_y(), pdf.page
            if not quote:
                pdf.set_font("Noto", size=10.5)
                pdf.set_text_color(*accent)
                pdf.set_x(indent - 6)
                pdf.cell(6, 5.6, f"{b.number}." if b.number else "•")
            pdf.set_left_margin(indent)         # so that the next lines start here too
            pdf.set_x(indent)
            write(b.text, color=(90, 90, 90) if quote else (40, 40, 40))
            pdf.ln(6.6)
            pdf.set_left_margin(left)
            if quote and pdf.page == page:
                pdf.set_draw_color(*accent)
                pdf.line(left + 1, top, left + 1, pdf.get_y() - 1)
            if i + 1 == len(blocks) or blocks[i + 1].kind != b.kind:
                pdf.ln(2)
        elif b.kind == "code":
            pdf.set_font("Mono", size=8.6)
            pdf.set_text_color(40)
            pdf.set_fill_color(243, 244, 246)
            pdf.multi_cell(0, 4.6, b.text or " ", fill=True, align="L", new_x="LMARGIN", new_y="NEXT", padding=2)
            pdf.ln(4)
        elif b.kind == "line":
            pdf.set_draw_color(190)
            pdf.line(left, pdf.get_y() + 1, pdf.w - left, pdf.get_y() + 1)
            pdf.ln(5)
        elif b.kind == "page":
            pdf.add_page()
        elif b.kind == "table":
            pdf.set_font("Noto", size=9)
            pdf.set_text_color(40)
            pdf.set_draw_color(200)
            rows = [[plain(c) for c in r] for r in b.rows]
            columns = range(len(rows[0]))
            widths = [min(max(len(r[c]) for r in rows), 45) + 4 for c in columns]
            align = ["RIGHT" if len(rows) > 1 and all(number(r[c]) for r in rows[1:] if r[c]) else "LEFT" for c in columns]
            head = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=accent)
            with pdf.table(rows, col_widths=widths, text_align=align, headings_style=head, line_height=5, padding=1.2):
                pass
            pdf.ln(5)
    return bytes(pdf.output())


# ── Excel ────────────────────────────────────────────────────────────────────

# Formulas that could reach out of the workbook are written as plain text
_UNSAFE_FORMULA = re.compile(r"\||\[|WEBSERVICE|DDE|CALL\(|REGISTER|FILTERXML|RTD\(|HYPERLINK|IMPORT", re.IGNORECASE)


def _xlsx(content):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    book = Workbook()
    book.remove(book.active)
    sheet, row = None, 1
    thin = Side(style="thin", color="D9D9D9")

    def new_sheet(title):
        base = re.sub(r"[\[\]:*?/\\']", " ", plain(title)).strip()[:28] or "Sheet"
        name, n = base, 2
        while name.lower() in (s.lower() for s in book.sheetnames):
            name, n = f"{base[:25]} {n}", n + 1
        return book.create_sheet(name)

    def add_chart(b, first, last, width):
        if plain(b.rows[-1][0]).lower() in _TOTALS:
            last -= 1
        chart = {"bar": BarChart, "line": LineChart, "pie": PieChart}[b.chart]()
        columns = [c for c in range(2, width + 1) if sheet.cell(first + 1, c).data_type in ("n", "f")
                   and sheet.cell(first + 1, c).value is not None]
        for c in columns[:1] if b.chart == "pie" else columns:
            chart.add_data(Reference(sheet, min_col=c, min_row=first, max_row=last), titles_from_data=True)
        chart.set_categories(Reference(sheet, min_col=1, min_row=first + 1, max_row=last))
        chart.height, chart.width, chart.title = 8, 15, sheet.title
        chart.title.overlay = False
        chart.legend.position = "b"
        if b.chart != "pie":
            chart.x_axis.delete = chart.y_axis.delete = False
        if columns:
            sheet.add_chart(chart, f"{get_column_letter(width + 2)}{first}")

    blocks = read_blocks(content)
    for i, b in enumerate(blocks):
        if b.kind == "heading" and b.level <= 2:
            # A title directly above another heading names the workbook, not a sheet
            if b.level == 1 and i + 1 < len(blocks) and blocks[i + 1].kind == "heading":
                continue
            sheet, row = new_sheet(b.text), 1
            continue
        if b.kind in ("line", "page"):
            continue
        sheet = sheet or new_sheet("Sheet1")
        if b.kind != "table":
            cell = sheet.cell(row, 1, plain(b.text))
            cell.data_type = "s"
            cell.font = Font(bold=b.kind == "heading", italic=b.kind == "text")
            row += 1
            continue
        first, width = row, len(b.rows[0])
        for r, cells in enumerate(b.rows):
            is_total = r > 0 and plain(cells[0]).lower() in _TOTALS
            for c, raw in enumerate(cells, 1):
                text = raw if raw.startswith("=") else plain(raw)
                cell, value = sheet.cell(row, c), number(text)
                cell.border = Border(bottom=thin)
                if r and raw.startswith("=") and len(raw) > 1 and not _UNSAFE_FORMULA.search(raw):
                    cell.value = raw
                    if r > 1:
                        cell.number_format = sheet.cell(row - 1, c).number_format
                elif r and value:
                    cell.value, cell.number_format = value
                elif text:
                    cell.value = text
                    cell.data_type = "s"        # never a formula
                    cell.alignment = Alignment(wrap_text=len(text) > 60 or not r, vertical="center" if not r else "top")
                if not r:
                    cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor=ACCENT)
                elif is_total:
                    cell.font = Font(bold=True)
            row += 1
        if first == 1:
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = f"A1:{get_column_letter(width)}{row - 1}"
        for c in range(width):
            column = sheet.column_dimensions[get_column_letter(c + 1)]
            longest = max((len(plain(x[c])) for x in b.rows if not x[c].startswith("=")), default=8)
            column.width = max(column.width if first > 1 else 0, min(longest + 4, 60), 11)
        if b.chart and len(b.rows) > 2 and width > 1:
            add_chart(b, first, row - 1, width)
        row += 1
    if not book.sheetnames:
        new_sheet("Sheet1")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# ── PowerPoint ───────────────────────────────────────────────────────────────

def _slides(content):
    """[(heading, blocks, notes)]. A slide starts at # or ##."""
    slides = []
    for b in read_blocks(content):
        if b.kind in ("line", "page"):
            continue
        if b.kind == "heading" and b.level <= 2 and not re.match(r"(speaker )?notes?\b", plain(b.text), re.IGNORECASE):
            slides.append((b, [], []))
            continue
        if not slides:
            slides.append((Block("heading", "Presentation", 1), [], []))
        _, body, notes = slides[-1]
        note = re.match(r"\W*(?:speaker )?notes?\W*:\W*(.*)", b.text, re.IGNORECASE | re.DOTALL) if b.kind != "table" else None
        if note or (b.kind == "heading" and re.match(r"(speaker )?notes?\b", plain(b.text), re.IGNORECASE)):
            notes.append(plain(note[1]) if note else "")
        elif notes and b.kind != "table":
            notes.append(plain(b.text))         # everything after "Notes:" belongs to the notes
        else:
            body.append(b)
    return slides


def _pptx(content):
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    strong = RGBColor.from_string(ACCENT)
    chosen = re.search(r"^accent:\s*#?([0-9a-f]{6})\s*$", content, re.IGNORECASE | re.MULTILINE)
    if chosen:
        strong = RGBColor.from_string(chosen.group(1).upper())
        content = content.replace(chosen.group(), "", 1)
    dark, white, pale = RGBColor(0x2B, 0x2F, 0x36), RGBColor(255, 255, 255), RGBColor(0xF6, 0xF8, 0xFA)

    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)

    def write(paragraph, text, size, color=dark, bold=False):
        for part, style, url in read_inline(text):
            run = paragraph.add_run()
            run.text = part.replace("\n", " ")
            run.font.size, run.font.color.rgb, run.font.name = Pt(size), color, "Consolas" if style == "code" else "Calibri"
            run.font.bold, run.font.italic = bold or style in ("b", "bi"), style in ("i", "bi")
            if url:
                run.hyperlink.address = url

    def text_box(slide, left, top, width, height):
        frame = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height)).text_frame
        frame.word_wrap = True
        return frame

    def add_texts(slide, texts, left, top, width, height):
        frame = text_box(slide, left, top, width, height)
        # Smaller text when there is a lot, so nothing runs off the slide
        for size in (22, 20, 18, 16, 14, 12, 11):
            per_line = width * 72 / (size * 0.5)
            used = sum(-(-max(len(plain(b.text)), 1) // per_line) + b.text.count("\n") for b in texts) * size * 1.2
            if used + len(texts) * size * 0.45 <= height * 72:
                break
        for n, b in enumerate(texts):
            p = frame.add_paragraph() if n else frame.paragraphs[0]
            p.space_after = Pt(size * 0.45)
            if b.kind == "item":
                p.level = b.level
                mark = f"{b.number}.  " if b.number else "–  " if b.level else "•  "
                write(p, mark + b.text, size - 2 if b.level else size)
            else:
                write(p, b.text, size, strong if b.kind == "heading" else dark, b.kind == "heading")

    def add_chart(slide, b, data, area):
        labels, series = data
        chart_data = CategoryChartData()
        chart_data.categories = labels
        for name, values in series[:1] if b.chart == "pie" else series:
            chart_data.add_series(name, values)
        kind = {"bar": XL_CHART_TYPE.COLUMN_CLUSTERED, "line": XL_CHART_TYPE.LINE_MARKERS, "pie": XL_CHART_TYPE.PIE}[b.chart]
        chart = slide.shapes.add_chart(kind, *area, chart_data).chart
        chart.font.size = Pt(13)
        chart.has_legend = b.chart == "pie" or len(series) > 1
        if chart.has_legend:
            chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
        chart.plots[0].has_data_labels = len(labels) <= 8
        if b.chart != "pie":
            shape = chart.plots[0].series[0].format
            fill = shape.fill if b.chart == "bar" else shape.line.fill
            fill.solid()
            fill.fore_color.rgb = strong
            lines = chart.value_axis.major_gridlines.format.line
            lines.color.rgb = RGBColor(0xD9, 0xD9, 0xD9)

    def add_table(slide, b, area):
        rows = b.rows[:16]
        size = 15 if len(rows) <= 8 else 12
        table = slide.shapes.add_table(len(rows), len(rows[0]), *area[:3], Inches(0.42 * len(rows))).table
        for r, cells in enumerate(rows):
            for c, text in enumerate(cells):
                cell = table.cell(r, c)
                write(cell.text_frame.paragraphs[0], text, size, dark if r else white, not r)
                cell.fill.solid()
                cell.fill.fore_color.rgb = strong if not r else pale if r % 2 else white

    for index, (head, body, notes) in enumerate(_slides(content), 1):
        tables = [b for b in body if b.kind == "table"]
        texts = [b for b in body if b.kind != "table"]
        slide = deck.slides.add_slide(deck.slide_layouts[5])       # has a real title, for the outline and screen readers
        title = slide.shapes.title
        frame = title.text_frame
        frame.word_wrap = True
        frame.paragraphs[0].alignment = PP_ALIGN.LEFT
        if head.level == 1 and not tables and len(texts) <= 2:      # an opening slide
            slide.background.fill.solid()
            slide.background.fill.fore_color.rgb = strong
            title.left, title.top, title.width, title.height = Inches(1), Inches(2.1), Inches(11.3), Inches(2)
            frame.vertical_anchor = MSO_ANCHOR.BOTTOM
            write(frame.paragraphs[0], head.text, 44 if len(head.text) < 45 else 34, white, True)
            under = text_box(slide, 1, 4.3, 11.3, 1.6)
            for n, b in enumerate(texts):
                write(under.add_paragraph() if n else under.paragraphs[0], b.text, 20, white)
        else:
            side = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(0.22), deck.slide_height)
            side.fill.solid()
            side.fill.fore_color.rgb = strong
            side.line.fill.background()
            title.left, title.top, title.width, title.height = Inches(0.7), Inches(0.4), Inches(12), Inches(1)
            frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            write(frame.paragraphs[0], head.text, 30 if len(head.text) < 60 else 24, strong, True)
            top, height, left = 1.6, 5.2, 0.7
            if texts:
                width = 5.0 if tables else 12.0
                add_texts(slide, texts, left, top, width, height)
                left += width + 0.4
            each = height / max(len(tables), 1)
            for n, b in enumerate(tables):
                area = Inches(left), Inches(top + n * each), Inches(12.7 - left), Inches(each - 0.2)
                data = _chart_data(b.rows) if b.chart else None
                if data:
                    add_chart(slide, b, data, area)
                else:
                    add_table(slide, b, area)
            corner = text_box(slide, 12.2, 6.95, 0.9, 0.4).paragraphs[0]
            corner.alignment = PP_ALIGN.RIGHT
            write(corner, str(index), 11, RGBColor(0x8A, 0x8F, 0x98))
        if any(notes):
            slide.notes_slide.notes_text_frame.text = "\n".join(filter(None, notes))
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


# ── The rest ─────────────────────────────────────────────────────────────────

def _text(content):
    return content.encode()


def _csv(content):
    """Also when the AI wrote a Markdown table."""
    table = next((b for b in read_blocks(content) if b.kind == "table"), None)
    if table:
        out = io.StringIO(newline="")
        csv.writer(out).writerows([plain(c) for c in r] for r in table.rows)
        content = out.getvalue()
    return content.strip("\r\n").encode("utf-8-sig")       # Excel needs the mark to read other languages


def _skill(content):
    from backend.skill_files import SkillError, parse
    try:
        name = parse(content).name
    except SkillError as e:
        raise FileError(str(e)) from e
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{name}/SKILL.md", content)
    return out.getvalue()


_OFFICE = "application/vnd.openxmlformats-officedocument."
_PLAIN = (
    "txt", "md", "html", "css", "js", "ts", "jsx", "tsx", "py", "json", "xml", "svg", "yml", "yaml", "sql", "ics",
    "java", "c", "cpp", "h", "cs", "go", "rs", "php", "rb", "sh", "tex", "srt")
_MAKERS = {
    "docx": (_docx, _OFFICE + "wordprocessingml.document"),
    "xlsx": (_xlsx, _OFFICE + "spreadsheetml.sheet"),
    "pptx": (_pptx, _OFFICE + "presentationml.presentation"),
    "pdf": (_pdf, "application/pdf"),
    "csv": (_csv, "text/csv"),
    "skill": (_skill, "application/zip"),
    **{ext: (_text, "text/plain") for ext in _PLAIN},
}
