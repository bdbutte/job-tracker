# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Domain expertise management.

A Domain is a body of background information (competencies, titles,
experience entries, projects, tools, etc.) the user can mark up with
highlights -- so when they later draft a cover letter or feed material
to an AI, they can pull just the relevant expertise.

Documents in the format ``Domain - <name>.docx`` (matching the template
the user provided) have a predictable structure:

  * Sections are introduced by ALL-CAPS paragraphs
    (e.g. ``CORE COMPETENCIES``, ``TITLES``, ``EXPERIENCE``).
  * Each non-empty paragraph following a section heading is a single
    entry under that section, until the next section heading appears.
  * Empty paragraphs separate sections visually but carry no data.

The parser is deliberately tolerant: any ALL-CAPS line of two or more
words becomes a section heading, and anything else is an entry.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import db
import logger

log = logger.get_logger("domains")


# ============================================================
# Filename
# ============================================================

# Matches  "Domain - <name>.docx"  (case-insensitive, .doc also OK).
_FILENAME_RE = re.compile(
    r"^\s*Domain\s*-\s*(.+?)\s*\.(?:docx|doc)\s*$",
    re.IGNORECASE,
)


def parse_domain_filename(filename: str) -> Optional[str]:
    """Return the domain name extracted from a filename, or ``None``."""
    m = _FILENAME_RE.match(filename)
    if not m:
        return None
    name = m.group(1).strip()
    return name or None


# ============================================================
# Document parsing
# ============================================================

def _looks_like_heading(text: str) -> bool:
    """Return True when ``text`` reads like an ALL-CAPS section heading.

    The template uses headings like ``CORE COMPETENCIES`` -- short,
    all-uppercase, no trailing punctuation. We accept anything where the
    letters are uppercase and the text is at least two characters long.
    """
    stripped = text.strip()
    if len(stripped) < 2:
        return False
    # Strip trailing punctuation such as a stray colon.
    cleaned = stripped.rstrip(":").strip()
    if not cleaned:
        return False
    # Must contain at least one letter and have all letters be uppercase.
    if not any(c.isalpha() for c in cleaned):
        return False
    if cleaned.upper() != cleaned:
        return False
    # Headings are short. 80 chars is a generous ceiling that still
    # excludes accidentally-uppercased entries.
    if len(cleaned) > 80:
        return False
    return True


def parse_domain_document(path: str) -> List[Dict[str, Any]]:
    """Parse a Domain template .docx and return the section structure.

    Each item in the returned list is::

        {"heading": "CORE COMPETENCIES",
         "entries": ["Innovation Ideation & Strategy", ...]}

    Raises ``RuntimeError`` if the file cannot be opened.
    """
    try:
        from docx import Document  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "python-docx is not installed. Re-run install.bat."
        ) from exc

    log.info("Parsing domain document %s", path)
    try:
        doc = Document(path)
    except Exception as exc:
        raise RuntimeError(f"Could not open {path}: {exc}") from exc

    sections: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None

    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        if _looks_like_heading(text):
            heading = text.rstrip(":").strip()
            current = {"heading": heading, "entries": []}
            sections.append(current)
            log.debug("Found section heading: %s", heading)
            continue
        # Non-heading text. If we haven't seen a heading yet, drop these
        # paragraphs into a synthetic "GENERAL" section so nothing is
        # silently lost.
        if current is None:
            current = {"heading": "GENERAL", "entries": []}
            sections.append(current)
        current["entries"].append(text)

    log.info(
        "Parsed %d section(s) with %d total entr(y/ies)",
        len(sections),
        sum(len(s["entries"]) for s in sections),
    )
    return sections


# ============================================================
# Persistence
# ============================================================

def list_domains() -> List[Dict[str, Any]]:
    """Return all domains, ordered by name."""
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM domains ORDER BY name COLLATE NOCASE"
        )
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def get_domain(domain_id: int) -> Optional[Dict[str, Any]]:
    conn = db.get_connection()
    try:
        cur = conn.execute("SELECT * FROM domains WHERE id = ?", (domain_id,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_domain_by_name(name: str) -> Optional[Dict[str, Any]]:
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM domains WHERE name = ? COLLATE NOCASE", (name,)
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_sections(domain_id: int) -> List[Dict[str, Any]]:
    """Return every section for a domain, including its entries."""
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM domain_sections WHERE domain_id = ? "
            "ORDER BY position, id",
            (domain_id,),
        )
        sections = [dict(r) for r in cur.fetchall()]
        for s in sections:
            cur = conn.execute(
                "SELECT * FROM domain_entries WHERE section_id = ? "
                "ORDER BY position, id",
                (s["id"],),
            )
            s["entries"] = [dict(r) for r in cur.fetchall()]
        return sections
    finally:
        conn.close()


def create_domain(name: str) -> int:
    """Create a new (empty) domain. Raises ValueError if the name is taken."""
    name = name.strip()
    if not name:
        raise ValueError("Domain name cannot be empty")
    if get_domain_by_name(name):
        raise ValueError(f"A domain named '{name}' already exists")
    now = datetime.now().isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO domains (name, created_at) VALUES (?, ?)", (name, now)
        )
        conn.commit()
        log.info("Created domain id=%d name=%r", cur.lastrowid, name)
        return cur.lastrowid
    finally:
        conn.close()


def rename_domain(domain_id: int, new_name: str) -> None:
    new_name = new_name.strip()
    if not new_name:
        raise ValueError("Domain name cannot be empty")
    existing = get_domain_by_name(new_name)
    if existing and existing["id"] != domain_id:
        raise ValueError(f"A domain named '{new_name}' already exists")
    now = datetime.now().isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE domains SET name = ?, updated_at = ? WHERE id = ?",
            (new_name, now, domain_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_domain(domain_id: int) -> None:
    """Delete a domain and (via explicit cleanup) its sections + entries."""
    log.info("Deleting domain id=%d", domain_id)
    conn = db.get_connection()
    try:
        # Foreign-key cascades are off by default in SQLite, so do it
        # explicitly. Order matters: entries -> sections -> domain.
        conn.execute(
            "DELETE FROM domain_entries "
            "WHERE section_id IN ("
            "  SELECT id FROM domain_sections WHERE domain_id = ?"
            ")",
            (domain_id,),
        )
        conn.execute(
            "DELETE FROM domain_sections WHERE domain_id = ?", (domain_id,)
        )
        conn.execute("DELETE FROM domains WHERE id = ?", (domain_id,))
        conn.commit()
    finally:
        conn.close()


def replace_sections(domain_id: int, parsed: List[Dict[str, Any]]) -> None:
    """Replace every section + entry for a domain with parsed content.

    ``parsed`` is the list returned by :func:`parse_domain_document`.
    Used by both the import path and "re-import to refresh" flows.
    """
    log.info("Replacing sections of domain id=%d (%d new section(s))",
             domain_id, len(parsed))
    now = datetime.now().isoformat(timespec="seconds")
    conn = db.get_connection()
    try:
        # Wipe the existing structure first.
        conn.execute(
            "DELETE FROM domain_entries WHERE section_id IN ("
            "  SELECT id FROM domain_sections WHERE domain_id = ?)",
            (domain_id,),
        )
        conn.execute(
            "DELETE FROM domain_sections WHERE domain_id = ?", (domain_id,)
        )
        for s_pos, section in enumerate(parsed):
            cur = conn.execute(
                "INSERT INTO domain_sections (domain_id, heading, position) "
                "VALUES (?, ?, ?)",
                (domain_id, section["heading"], s_pos),
            )
            section_id = cur.lastrowid
            for e_pos, entry in enumerate(section.get("entries", [])):
                conn.execute(
                    "INSERT INTO domain_entries "
                    "(section_id, content, highlighted, position) "
                    "VALUES (?, ?, 0, ?)",
                    (section_id, entry, e_pos),
                )
        conn.execute(
            "UPDATE domains SET updated_at = ? WHERE id = ?",
            (now, domain_id),
        )
        conn.commit()
    finally:
        conn.close()


def import_domain_from_file(path: str) -> int:
    """Parse a Domain template file and create or refresh a domain.

    The domain name comes from the filename. If a domain with that name
    already exists, its sections and entries are replaced -- but
    highlights on entries with identical text are preserved (so the user
    doesn't lose their selections after re-importing).
    """
    p = Path(path)
    name = parse_domain_filename(p.name)
    if name is None:
        raise ValueError(
            f"Filename does not match the 'Domain - <name>.docx' "
            f"convention: {p.name}"
        )
    parsed = parse_domain_document(str(p))
    if not parsed:
        raise ValueError(
            f"No content was found in {p.name}. "
            "Check that the document has section headings."
        )

    existing = get_domain_by_name(name)
    if existing:
        # Save the highlighted texts before we overwrite them.
        previous_highlights: set[Tuple[str, str]] = set()
        for s in get_sections(existing["id"]):
            for e in s["entries"]:
                if e["highlighted"]:
                    previous_highlights.add((s["heading"], e["content"]))
        replace_sections(existing["id"], parsed)
        if previous_highlights:
            _restore_highlights(existing["id"], previous_highlights)
        log.info("Refreshed existing domain id=%d name=%r", existing["id"], name)
        return existing["id"]

    domain_id = create_domain(name)
    replace_sections(domain_id, parsed)
    return domain_id


def _restore_highlights(
    domain_id: int, previous: set[Tuple[str, str]]
) -> None:
    """Re-mark entries as highlighted when their (heading, content) matches."""
    if not previous:
        return
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT s.heading AS heading, e.id AS id, e.content AS content "
            "FROM domain_entries e JOIN domain_sections s "
            "ON e.section_id = s.id WHERE s.domain_id = ?",
            (domain_id,),
        )
        to_mark = [
            row["id"]
            for row in cur.fetchall()
            if (row["heading"], row["content"]) in previous
        ]
        if to_mark:
            conn.executemany(
                "UPDATE domain_entries SET highlighted = 1 WHERE id = ?",
                [(eid,) for eid in to_mark],
            )
            conn.commit()
            log.info("Preserved %d highlight(s) across re-import", len(to_mark))
    finally:
        conn.close()


# ============================================================
# Section / entry CRUD (manual editing)
# ============================================================

def add_section(domain_id: int, heading: str) -> int:
    heading = heading.strip()
    if not heading:
        raise ValueError("Section heading cannot be empty")
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 AS next_pos "
            "FROM domain_sections WHERE domain_id = ?",
            (domain_id,),
        )
        next_pos = cur.fetchone()["next_pos"]
        cur = conn.execute(
            "INSERT INTO domain_sections (domain_id, heading, position) "
            "VALUES (?, ?, ?)",
            (domain_id, heading, next_pos),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_section_heading(section_id: int, heading: str) -> None:
    heading = heading.strip()
    if not heading:
        raise ValueError("Section heading cannot be empty")
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE domain_sections SET heading = ? WHERE id = ?",
            (heading, section_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_section(section_id: int) -> None:
    conn = db.get_connection()
    try:
        conn.execute("DELETE FROM domain_entries WHERE section_id = ?",
                     (section_id,))
        conn.execute("DELETE FROM domain_sections WHERE id = ?", (section_id,))
        conn.commit()
    finally:
        conn.close()


def add_entry(section_id: int, content: str) -> int:
    content = content.strip()
    if not content:
        raise ValueError("Entry text cannot be empty")
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 AS next_pos "
            "FROM domain_entries WHERE section_id = ?",
            (section_id,),
        )
        next_pos = cur.fetchone()["next_pos"]
        cur = conn.execute(
            "INSERT INTO domain_entries (section_id, content, position) "
            "VALUES (?, ?, ?)",
            (section_id, content, next_pos),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_entry(entry_id: int, content: str) -> None:
    content = content.strip()
    if not content:
        raise ValueError("Entry text cannot be empty")
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE domain_entries SET content = ? WHERE id = ?",
            (content, entry_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_entry(entry_id: int) -> None:
    conn = db.get_connection()
    try:
        conn.execute("DELETE FROM domain_entries WHERE id = ?", (entry_id,))
        conn.commit()
    finally:
        conn.close()


def set_entry_highlighted(entry_id: int, highlighted: bool) -> None:
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE domain_entries SET highlighted = ? WHERE id = ?",
            (1 if highlighted else 0, entry_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_all_entries_highlighted(domain_id: int, highlighted: bool) -> int:
    """Set the highlighted flag on every entry in a domain at once.

    Used by the Expertise tab's Select All / Clear buttons. Updates
    all entries across all sections of the domain in a single
    statement. Returns the number of rows affected so the caller can
    report or log it.

    The join through ``domain_sections`` is necessary because
    ``domain_entries`` rows reference a section, not the domain
    directly -- so "all entries in this domain" means "all entries
    whose section belongs to this domain".
    """
    conn = db.get_connection()
    try:
        cur = conn.execute(
            "UPDATE domain_entries SET highlighted = ? "
            "WHERE section_id IN ("
            "    SELECT id FROM domain_sections WHERE domain_id = ?"
            ")",
            (1 if highlighted else 0, domain_id),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def get_highlighted_export(domain_id: int) -> str:
    """Return a clean text dump of every highlighted entry in a domain.

    Useful to copy/paste into AI prompts when drafting cover letters.
    """
    parts: List[str] = []
    domain = get_domain(domain_id)
    if not domain:
        return ""
    parts.append(f"Domain: {domain['name']}")
    parts.append("")
    sections = get_sections(domain_id)
    for s in sections:
        highlighted = [e for e in s["entries"] if e["highlighted"]]
        if not highlighted:
            continue
        parts.append(s["heading"])
        for e in highlighted:
            parts.append(f"  - {e['content']}")
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"
