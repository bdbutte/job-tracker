# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Interview-guide IO: read source documents, write the generated .docx.

Two responsibilities:

* Read plain text out of the candidate's CV / cover letter / fit
  assessment (.docx, .pdf, .txt, .md). The Compose tab already has
  similar logic in ``resumes.py``; we duplicate the small subset
  needed here rather than coupling the two modules.
* Write a Word document from the markdown the LLM produces. Headings
  (``##`` / ``###``), numbered lists, and bullet lists are rendered
  as proper Word styles so the user can keep editing in Word.

We use ``python-docx`` (already a project dependency) for both reads
and writes. Heavier alternatives (LibreOffice subprocess, Node's
docx-js) would produce nicer-looking documents but add deployment
fragility; for an interview guide that the user will edit anyway,
plain styled paragraphs are enough.
"""
from __future__ import annotations

import os
import re
from typing import Optional

import logger

log = logger.get_logger("interview_guide")


# ============================================================
# Reading source documents
# ============================================================

def read_document_text(path: Optional[str]) -> str:
    """Return the plain text of a CV / cover letter / fit assessment.

    Empty string for a missing path or unreadable file -- the caller
    treats empty input as "this section is absent" and lets the LLM
    know via a placeholder. We never raise on read failure; a missing
    file shouldn't block guide generation when the user has the other
    inputs they need.
    """
    if not path:
        return ""
    if not os.path.isfile(path):
        log.warning("Source document missing: %s", path)
        return ""

    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".docx":
            from docx import Document  # type: ignore
            doc = Document(path)
            # Body paragraphs first, then any tables (tables sometimes
            # carry the whole CV in one cell, so we don't want to skip
            # them).
            parts = [p.text for p in doc.paragraphs if p.text]
            for table in doc.tables:
                for row in table.rows:
                    for cell in row.cells:
                        for p in cell.paragraphs:
                            if p.text:
                                parts.append(p.text)
            return "\n".join(parts).strip()
        if ext in (".txt", ".md"):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read().strip()
        if ext == ".pdf":
            # Mirror the optional-dep pattern used elsewhere in the
            # codebase: try pypdf, fall back to empty if it's not
            # installed. The user has a clear error in debug.log.
            try:
                from pypdf import PdfReader  # type: ignore
            except ImportError:
                log.warning(
                    "pypdf is not installed; skipping PDF: %s", path
                )
                return ""
            try:
                reader = PdfReader(path)
                pages = [page.extract_text() or "" for page in reader.pages]
                return "\n".join(pages).strip()
            except Exception:
                log.exception("Failed to extract text from PDF: %s", path)
                return ""
        log.warning("Unsupported document type: %s", path)
        return ""
    except Exception:
        log.exception("Failed to read document text: %s", path)
        return ""


# ============================================================
# Writing the interview guide as a .docx
# ============================================================

# Simple marker patterns. We deliberately accept only a small slice of
# Markdown since the LLM is instructed to produce just headings, lists,
# and paragraphs. Anything fancier comes through as plain text, which
# is fine.
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
_NUMBERED_RE = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_BULLET_RE = re.compile(r"^\s*[-*•]\s+(.*)$")


def write_interview_guide_docx(
    markdown: str,
    out_path: str,
    title: str,
    subtitle: str = "",
) -> None:
    """Write a Word document from the LLM's markdown.

    ``title`` is the document title (typically "Interview Guide -- Acme
    Corp / Senior Engineer"). ``subtitle`` is an optional secondary
    line shown in italic below the title (e.g. the prompt name used).

    The conversion is intentionally simple: we recognise ``## Heading``,
    ``### Subheading``, numbered lists (``1. ...``), bullet lists
    (``- ...``), and otherwise treat lines as plain paragraphs. Blank
    lines act as paragraph breaks; consecutive list items are grouped.
    """
    from docx import Document  # type: ignore
    from docx.shared import Pt

    doc = Document()

    # Title block. Built-in 'Title' and 'Subtitle' styles render with
    # appropriate font / spacing on any modern Word install.
    if title:
        doc.add_heading(title, level=0)
    if subtitle:
        p = doc.add_paragraph(subtitle)
        # Italic via the run; setting style="Subtitle" works in newer
        # python-docx but is fragile across versions, italic is safe.
        for run in p.runs:
            run.italic = True

    # Walk the markdown line-by-line. We skip purely blank lines but
    # insert a paragraph break before the next content line so the
    # output has the breathing room the user expects.
    lines = (markdown or "").splitlines()
    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            continue

        m = _HEADING_RE.match(line)
        if m:
            hashes, text = m.group(1), m.group(2).strip()
            level = len(hashes)
            # H1 in the markdown maps to Word Heading 1, etc. ##
            # is the most common since the system prompt asks for it.
            doc.add_heading(text, level=level)
            continue

        m = _NUMBERED_RE.match(line)
        if m:
            doc.add_paragraph(m.group(1).strip(), style="List Number")
            continue

        m = _BULLET_RE.match(line)
        if m:
            doc.add_paragraph(m.group(1).strip(), style="List Bullet")
            continue

        # Plain paragraph. We don't try to handle inline emphasis
        # (**bold**, *italic*) -- the LLM rarely emits much of it in
        # this context, and dropping it loses negligible information
        # compared to adding a markdown parser dependency.
        doc.add_paragraph(line)

    doc.save(out_path)
    log.info(
        "Wrote interview guide: %s (%d markdown chars, %d paragraphs)",
        out_path, len(markdown or ""),
        sum(1 for _ in doc.paragraphs),
    )
