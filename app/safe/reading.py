"""A policy file read into titled sections, each with the place a citation points at.

    read(data, media_type) -> [{"ref", "title", "page", "text"}, ...]

Markdown and text: a line starting with # opens a section; a title that starts with the source's own numbering
("(f)(10)(ii)(B) Residents ...") keeps that numbering as the reference, otherwise the title is the reference.
Text without # headings is split at numbered headings ("4.2 Gift cards") or, failing that, into parts.
PDF: page by page (pypdf), split the same way inside each page; the reference names the page.

Nothing is reworded: a section's text is the file's own text, with spaces tidied.
"""
from __future__ import annotations

import io
import re

MAX_BYTES = 10 * 1024 * 1024
MAX_SECTIONS = 400
MAX_SECTION_CHARS = 6000
MEDIA = {"application/pdf": "pdf", "text/markdown": "md", "text/plain": "txt"}
SUFFIX = {".pdf": "application/pdf", ".md": "text/markdown", ".markdown": "text/markdown", ".txt": "text/plain"}

HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*$")
NUMBERING = re.compile(r"^((?:\([0-9a-zA-Z]{1,6}\))+)\s+(.+)$")          # (f)(10)(ii)(B) Title
NUMBERED_LINE = re.compile(r"^((?:\d{1,3}\.)+\d{0,3}|[A-Z]\.|Section\s+\d+(?:\.\d+)*)\s+(\S.{1,90})$")


class Unreadable(Exception):
    """The file is not one SAFE can read; the reason is plain words for the person who uploaded it."""


def media_type(file_name: str, declared: str | None = None) -> str:
    """The file's kind from its name (the browser's own claim is only a hint)."""
    suffix = "." + file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    found = SUFFIX.get(suffix) if suffix else (declared if declared in MEDIA else None)
    if not found:
        raise Unreadable("SAFE reads PDF, Markdown (.md) and text (.txt) files.")
    return found


def _tidy(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _pieces(paragraph: str) -> list[str]:
    """A paragraph in pieces of at most MAX_SECTION_CHARS, cut after a sentence where one ends in the second half of
    the piece, else after a word: every word is kept (a long paragraph is never cut short)."""
    pieces = []
    while len(paragraph) > MAX_SECTION_CHARS:
        window = paragraph[:MAX_SECTION_CHARS]
        cut = max(window.rfind(". "), window.rfind("; "))
        cut = cut + 1 if cut > MAX_SECTION_CHARS // 2 else window.rfind(" ")
        cut = cut if cut > 0 else MAX_SECTION_CHARS
        pieces.append(paragraph[:cut].strip())
        paragraph = paragraph[cut:].strip()
    return pieces + ([paragraph] if paragraph else [])


def _split_long(section: dict) -> list[dict]:
    text = section["text"]
    if len(text) <= MAX_SECTION_CHARS:
        return [section]
    parts, current = [], ""
    for paragraph in (piece for block in text.split("\n\n") for piece in _pieces(block)):
        if current and len(current) + len(paragraph) + 2 > MAX_SECTION_CHARS:
            parts.append(current)
            current = ""
        current = f"{current}\n\n{paragraph}" if current else paragraph
    parts.append(current)
    return [{**section, "ref": section["ref"] if n == 1 else f"{section['ref']} (part {n})", "text": part}
            for n, part in enumerate(parts, 1)]


def _titled(title: str) -> tuple[str, str]:
    """(reference, title): the source's own numbering, "(f)(10)(ii)(B)" or "4.2", is the reference."""
    numbered = NUMBERING.match(title) or NUMBERED_LINE.match(title)
    if numbered:
        return numbered.group(1), numbered.group(2)
    return title, title


def _by_headings(text: str, fallback_title: str, page: int | None = None) -> list[dict]:
    sections, title, ref, body = [], None, None, []

    def close():
        content = _tidy("\n".join(body))
        if content:  # a heading with nothing under it (a subheading follows at once) is not a section
            name = title or fallback_title
            where = ref or (f"page {page}" if page else name)
            sections.append({"ref": where, "title": name, "page": page, "text": content})

    for line in text.split("\n"):
        heading = HEADING.match(line.strip())
        if heading:
            close()
            ref, title = _titled(" ".join(heading.group(2).split()))
            body = []
        else:
            body.append(line)
    close()
    return sections


def _numbered(text: str, fallback_title: str, page: int | None) -> list[dict]:
    """Plain text: a short numbered line ("4.2 Gift cards", "Section 3 Deposits") opens a section."""
    marked = []
    for line in text.split("\n"):
        found = NUMBERED_LINE.match(line.strip())
        marked.append(f"# {found.group(1)} {found.group(2)}" if found and not line.strip().endswith(".") else line)
    sections = _by_headings("\n".join(marked), fallback_title, page)
    for section in sections:
        if page and not section["ref"].startswith("page "):
            section["ref"] = f"page {page}, {section['ref']}"
    return sections


def _plain(text: str, fallback_title: str, page: int | None = None) -> list[dict]:
    if any(HEADING.match(line.strip()) for line in text.split("\n")):
        return _by_headings(text, fallback_title, page)
    found = _numbered(text, fallback_title, page)
    return found if len(found) > 1 or page else [{"ref": fallback_title, "title": fallback_title, "page": page,
                                                   "text": _tidy(text)}]


def read(data: bytes, kind: str, title: str) -> list[dict]:
    if not data:
        raise Unreadable("The file is empty.")
    if len(data) > MAX_BYTES:
        raise Unreadable("The file is larger than 10 MB.")
    if kind == "application/pdf":
        sections = _pdf(data, title)
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise Unreadable("The text file is not UTF-8 text.") from None
        sections = _plain(text, title)
    sections = [part for section in sections for part in _split_long(section) if part["text"].strip()]
    if not sections:
        raise Unreadable("No text was found in the file. A scanned PDF needs to be a PDF with text.")
    if len(sections) > MAX_SECTIONS:
        raise Unreadable(f"The file has more than {MAX_SECTIONS} sections; upload it in parts.")
    return sections


def _pdf(data: bytes, title: str) -> list[dict]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise Unreadable("The PDF is locked with a password.")
        pages = [(n, page.extract_text() or "") for n, page in enumerate(reader.pages, 1)]
    except (PdfReadError, ValueError, KeyError, TypeError):
        raise Unreadable("The PDF could not be opened.") from None
    sections = []
    for number, text in pages:
        if text.strip():
            sections.extend(_plain(text, f"{title}, page {number}", number))
    return sections
