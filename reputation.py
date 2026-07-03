# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Reputation snippet management.

A "reputation snippet" is a one-liner the user has accumulated for use
when drafting cover letters or when feeding context into an AI.  The
companion document format is a flat ``.docx`` file along the lines of
the user's ``TALKING POINTS.docx`` -- the first paragraph is treated as
a title and ignored, every other non-empty paragraph becomes a snippet.

Unlike Domains there is only ever one pool of reputation snippets;
imports add to the existing pool with optional deduplication.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import db
import logger

log = logger.get_logger("reputation")


# ============================================================
# Document parsing
# ============================================================

def parse_reputation_document(path: str) -> List[str]:
    """Parse a flat .docx of talking points into a list of snippets.

    Heuristics:
      * The first non-empty paragraph is treated as a title and skipped
        if it looks like a header (short, all-caps, or contains the
        word "talking points").
      * Every other non-empty paragraph becomes one snippet.
      * Internal whitespace is normalised; leading/trailing whitespace
        is stripped.
    """
    try:
        from docx import Document  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "python-docx is not installed. Re-run install.bat."
        ) from exc

    log.info("Parsing reputation document %s", path)
    try:
        doc = Document(path)
    except Exception as exc:
        raise RuntimeError(f"Could not open {path}: {exc}") from exc

    snippets: List[str] = []
    first_seen = False
    for para in doc.paragraphs:
        text = " ".join(para.text.split()).strip()  # collapse whitespace
        if not text:
            continue
        if not first_seen:
            first_seen = True
            # Skip a likely header line ("TALKING POINTS", etc.)
            if (
                len(text) <= 60
                and (text.upper() == text or "talking point" in text.lower())
            ):
                log.debug("Skipping likely title line: %r", text)
                continue
        snippets.append(text)

    log.info("Parsed %d snippet(s)", len(snippets))
    return snippets


# ============================================================
# Persistence
# ============================================================

def list_snippets() -> List[Dict[str, Any]]:
    """Return every snippet, ordered most-recent first."""
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM reputation_snippets ORDER BY id DESC"
        )
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def get_snippet(snippet_id: int) -> Optional[Dict[str, Any]]:
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM reputation_snippets WHERE id = ?", (snippet_id,)
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def add_snippet(content: str, source: Optional[str] = None) -> int:
    content = content.strip()
    if not content:
        raise ValueError("Snippet text cannot be empty")
    now = datetime.now().isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO reputation_snippets (content, source, created_at) "
            "VALUES (?, ?, ?)",
            (content, source, now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_snippet(snippet_id: int, content: str) -> None:
    content = content.strip()
    if not content:
        raise ValueError("Snippet text cannot be empty")
    now = datetime.now().isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE reputation_snippets SET content = ?, updated_at = ? "
            "WHERE id = ?",
            (content, now, snippet_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_snippet(snippet_id: int) -> None:
    conn = db.get_connection()
    try:
        conn.execute(
            "DELETE FROM reputation_snippets WHERE id = ?", (snippet_id,)
        )
        conn.commit()
    finally:
        conn.close()


def set_highlighted(snippet_id: int, highlighted: bool) -> None:
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE reputation_snippets SET highlighted = ? WHERE id = ?",
            (1 if highlighted else 0, snippet_id),
        )
        conn.commit()
    finally:
        conn.close()


def import_from_file(path: str) -> Dict[str, int]:
    """Import a reputation document, skipping snippets that already exist.

    Returns ``{"added": N, "skipped": M}``.  Duplicate detection is by
    exact content match (case-sensitive) so we don't accidentally fold
    intentional variants together.
    """
    parsed = parse_reputation_document(path)
    if not parsed:
        return {"added": 0, "skipped": 0}

    source = Path(path).name
    existing = {s["content"] for s in list_snippets()}
    added = 0
    skipped = 0
    for content in parsed:
        if content in existing:
            skipped += 1
            continue
        add_snippet(content, source=source)
        existing.add(content)
        added += 1
    log.info("Reputation import: %d added, %d skipped (already present)",
             added, skipped)
    return {"added": added, "skipped": skipped}


def get_highlighted_export() -> str:
    """Return a clean text dump of every highlighted snippet.

    Format mirrors :func:`domains.get_highlighted_export` -- one bullet
    per line so it pastes cleanly into a cover letter or AI prompt.
    """
    parts: List[str] = ["Reputation talking points", ""]
    found = False
    for s in list_snippets():
        if s["highlighted"]:
            parts.append(f"- {s['content']}")
            found = True
    if not found:
        return ""
    return "\n".join(parts).rstrip() + "\n"
