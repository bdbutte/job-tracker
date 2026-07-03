# Copyright (c) 2026 Brian Butte. All rights reserved.

"""SQLite data store for the Job Application Tracker."""
import json
import os
import shutil
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

import logger

log = logger.get_logger("db")


# The default per-machine application folder. It always exists and is
# never relocated -- it's where we keep the pointer file (config.json)
# that records *where the database actually lives*. The database
# itself can be moved elsewhere (e.g. a network drive) via the
# location setting; the pointer file stays here so the app can always
# find its way to the data on startup.
def get_app_dir() -> Path:
    """Return the fixed per-machine app folder, creating it if needed.

    This is NOT necessarily where the database lives -- it's where the
    pointer file (config.json) and the debug log live. The database
    location is read from the pointer file and may be anywhere.
    """
    appdata = Path.home() / "AppData" / "Local" / "JobTracker"
    appdata.mkdir(parents=True, exist_ok=True)
    return appdata


def _pointer_file() -> Path:
    """Path to the small JSON file recording the DB directory."""
    return get_app_dir() / "config.json"


DB_FILENAME = "tracker.db"


def get_db_dir() -> Path:
    """Return the directory the database should live in.

    Reads the pointer file. When it's absent, unreadable, or doesn't
    name a directory, falls back to the default app folder. We do NOT
    create the directory here -- a network path that's momentarily
    unavailable shouldn't be silently re-created as a local folder;
    that decision belongs to get_db_path which logs the fallback.
    """
    pf = _pointer_file()
    try:
        if pf.exists():
            data = json.loads(pf.read_text(encoding="utf-8"))
            loc = (data.get("db_dir") or "").strip()
            if loc:
                return Path(loc)
    except Exception as exc:
        log.warning("Could not read pointer file %s: %s; using default",
                    pf, exc)
    return get_app_dir()


def set_db_dir(directory: Optional[str]) -> None:
    """Record where the database directory should be (pointer file).

    Pass ``None`` or an empty string to clear the setting, which
    reverts to the default app folder on next launch. Writing the
    pointer does NOT move any data and does NOT take effect until the
    app restarts -- the caller is responsible for migrating the DB
    file (if desired) and prompting for a restart.
    """
    pf = _pointer_file()
    try:
        if directory and directory.strip():
            pf.write_text(
                json.dumps({"db_dir": directory.strip()}, indent=2),
                encoding="utf-8",
            )
            log.info("Set DB directory pointer -> %s", directory.strip())
        else:
            # Clear: remove the pointer so the default applies.
            if pf.exists():
                pf.unlink()
            log.info("Cleared DB directory pointer (reverting to default)")
    except Exception:
        log.exception("Could not write pointer file %s", pf)
        raise


def get_db_path() -> Path:
    """Return the full path to the SQLite database file.

    Resolves the directory via the pointer file, creates that
    directory if it can, and returns ``<dir>/tracker.db``. If the
    configured directory can't be created or reached (e.g. a network
    drive that isn't mounted), we log loudly and fall back to the
    default app folder so the app still launches with a local DB
    rather than crashing -- the user can re-point once the drive is
    back.
    """
    target_dir = get_db_dir()
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        fallback = get_app_dir()
        log.error(
            "Configured DB directory %s is unavailable (%s); "
            "falling back to %s for this session",
            target_dir, exc, fallback,
        )
        target_dir = fallback
    return target_dir / DB_FILENAME


def migrate_db_to(new_dir: str) -> Path:
    """Copy the current database file into ``new_dir``.

    Used when the user picks a new location that doesn't yet contain a
    database -- we carry their existing data across rather than
    starting empty. Returns the destination path. Raises on failure
    (caller surfaces the error and leaves the pointer unchanged).

    Refuses to overwrite an existing DB at the destination: if one is
    already there, the caller should offer "use the existing one"
    instead, so we never clobber data that might belong to another
    machine in the sync pair.
    """
    src = get_db_path()
    dest_dir = Path(new_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / DB_FILENAME
    if dest.exists():
        raise FileExistsError(
            f"A database already exists at {dest}. Use the existing "
            "one instead of copying over it."
        )
    if src.exists():
        shutil.copy2(str(src), str(dest))
        log.info("Migrated database %s -> %s", src, dest)
    else:
        log.info("No existing database to migrate; %s will be created fresh",
                 dest)
    return dest


def db_exists_in(directory: str) -> bool:
    """True if a tracker.db already exists in ``directory``."""
    try:
        return (Path(directory) / DB_FILENAME).exists()
    except Exception:
        return False


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(get_db_path()))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create the database schema if it does not already exist."""
    db_path = get_db_path()
    log.info("Initializing database at %s", db_path)
    log.debug("Database file %s exists=%s", db_path, db_path.exists())
    conn = get_connection()
    try:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS directories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT UNIQUE NOT NULL,
            added_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company TEXT NOT NULL,
            job_title TEXT,
            cv_path TEXT,
            cv_created TEXT,
            cover_letter_path TEXT,
            cover_letter_created TEXT,
            fit_assessment_path TEXT,
            fit_assessment_created TEXT,
            earliest_created TEXT,
            job_posting_url TEXT,
            company_website TEXT,
            company_summary TEXT,
            researched_at TEXT,
            rejected INTEGER NOT NULL DEFAULT 0,
            -- Status flags. ``offered``, ``ghosted``, and
            -- ``interview`` are symmetric in spirit with
            -- ``rejected``: at most one "terminal" state is set per
            -- application, although the schema doesn't enforce
            -- that (the UI does). ``interview`` is a positive
            -- progress flag -- like ``offered`` -- meaning the
            -- candidate has been interviewed (so they're past
            -- application but not yet past offer/rejection).
            offered INTEGER NOT NULL DEFAULT 0,
            ghosted INTEGER NOT NULL DEFAULT 0,
            interview INTEGER NOT NULL DEFAULT 0,
            -- Offer details. All free-form text so the user can
            -- enter ranges ($120k-$140k), percentages (15% target),
            -- dollar amounts, day counts, or whatever phrasing
            -- fits. Empty until the application gets an offer.
            offer_salary TEXT,
            offer_bonus TEXT,
            offer_equity TEXT,
            offer_vacation TEXT,
            offer_benefits TEXT,
            -- ATS (applicant tracking system) the hiring firm used.
            -- ``ats_platform`` holds a platform key ("workday",
            -- "greenhouse", ... or "other"), or NULL when unknown.
            -- Single-valued by construction -- one company uses one
            -- ATS for a given posting -- so it's a string, not a
            -- per-platform boolean set. ``ats_other_text`` holds the
            -- free-text name when ``ats_platform == 'other'``.
            ats_platform TEXT,
            ats_other_text TEXT,
            job_posting_text TEXT
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_app_company_title
            ON applications(company, IFNULL(job_title, ''));

        CREATE TABLE IF NOT EXISTS scanned_files (
            path TEXT PRIMARY KEY,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            scanned_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT,
            FOREIGN KEY (application_id) REFERENCES applications(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_notes_app
            ON notes(application_id, created_at);

        CREATE TABLE IF NOT EXISTS interactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            interaction_type TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            description TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (application_id) REFERENCES applications(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_interactions_app
            ON interactions(application_id, occurred_at);

        -- One row per pasted email/communication. ``sent_at`` is the
        -- timestamp on the email itself (often hours-to-weeks before
        -- the user pasted it), so we keep ``created_at`` separately
        -- so chronological order in the UI doesn't shift if the user
        -- back-fills old correspondence days later.
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            sent_at TEXT NOT NULL,        -- ISO 8601, when the message was sent
            from_address TEXT NOT NULL,   -- "Jane Doe <jane@acme.com>" or just an email
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (application_id) REFERENCES applications(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_messages_app
            ON messages(application_id, sent_at);

        -- Pending research staged from the Compose tab. The user pastes
        -- a job description + URL on Compose *before* applying; later,
        -- after Scan picks up the actual application files on disk,
        -- we match the new application row against these pending rows
        -- (by company + job_title) and offer to populate the Research
        -- panel with the saved data. Match-and-consume; rejected
        -- prompts leave the row in place so the user can match it
        -- to a different application later.
        CREATE TABLE IF NOT EXISTS pending_research (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company TEXT,                 -- NULL ok if extraction failed
            job_title TEXT,
            job_posting_url TEXT,
            job_posting_text TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_pending_company_title
            ON pending_research(company COLLATE NOCASE, job_title COLLATE NOCASE);

        CREATE TABLE IF NOT EXISTS domains (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT
        );

        CREATE TABLE IF NOT EXISTS domain_sections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain_id INTEGER NOT NULL,
            heading TEXT NOT NULL,
            position INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (domain_id) REFERENCES domains(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_sections_domain
            ON domain_sections(domain_id, position);

        CREATE TABLE IF NOT EXISTS domain_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            section_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            highlighted INTEGER NOT NULL DEFAULT 0,
            position INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (section_id) REFERENCES domain_sections(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_entries_section
            ON domain_entries(section_id, position);

        CREATE TABLE IF NOT EXISTS reputation_snippets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            highlighted INTEGER NOT NULL DEFAULT 0,
            source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_reputation_highlight
            ON reputation_snippets(highlighted, id);

        CREATE TABLE IF NOT EXISTS resumes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            source_path TEXT,
            source_format TEXT,
            content TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_resumes_name
            ON resumes(name COLLATE NOCASE);

        -- Interview prompt templates. The user maintains a list of
        -- prompts (e.g. "challenge me on technical depth", "behavioural
        -- focus", "deep-dive into the fit assessment") and picks one
        -- on the Interview tab when generating a guide for a specific
        -- application. Same shape as resumes -- pure name+body store.
        CREATE TABLE IF NOT EXISTS interview_prompts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_interview_prompts_name
            ON interview_prompts(name COLLATE NOCASE);

        -- Library of LLM API key entries. Each row is one (provider,
        -- model, key) combination with a friendly name. The user can
        -- have several entries (e.g. personal Anthropic, work
        -- Anthropic, OpenAI) and assign each entry to one or more
        -- "use cases" via settings keys (llm_use_case_research,
        -- llm_use_case_extract, llm_use_case_interview). Values are
        -- stored plaintext, matching the legacy single-key setting --
        -- adding encryption now would be theatre because the key
        -- still needs to be in memory in plaintext to make HTTP
        -- calls, the SQLite file lives in the user's profile
        -- directory, and the threat model is "my own machine."
        CREATE TABLE IF NOT EXISTS llm_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            api_key TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_llm_keys_name
            ON llm_keys(name COLLATE NOCASE);

        -- Saved Compose-tab prompts. Parallel to interview_prompts;
        -- a separate table because compose prompts steer the LLM
        -- toward producing whatever the user is composing (cover
        -- letter, fit assessment, resume tweak) while interview
        -- prompts steer it toward an interview guide. Different
        -- content patterns, kept separate so each can evolve.
        CREATE TABLE IF NOT EXISTS compose_prompts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_compose_prompts_name
            ON compose_prompts(name COLLATE NOCASE);

        -- Community / civic engagement content for the Compose tab:
        -- accomplishments the user wants the model to mention (awards,
        -- certifications, achievements outside formal work) and
        -- volunteer positions (board roles, regular service, etc).
        -- Stored as two tables rather than one with a type column so
        -- each list's UI and semantics stay independent -- the user
        -- can add a volunteer position without specifying a "type"
        -- and the two display nicely as side-by-side panels.
        CREATE TABLE IF NOT EXISTS accomplishments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,           -- short label e.g. "Eagle Scout"
            description TEXT NOT NULL,     -- markdown body shown to the LLM
            created_at TEXT NOT NULL,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_accomplishments_title
            ON accomplishments(title COLLATE NOCASE);

        CREATE TABLE IF NOT EXISTS volunteer_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,           -- short label e.g. "Habitat for Humanity board"
            description TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_volunteer_positions_title
            ON volunteer_positions(title COLLATE NOCASE);
        """)
        # Default to verbose debug logging on first run; the user can turn
        # it off in the Settings tab.
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('debug_enabled', '1')"
        )
        # Migrate older databases that pre-date the rejected column.
        cur = conn.execute("PRAGMA table_info(applications)")
        cols = {row["name"] for row in cur.fetchall()}
        if "rejected" not in cols:
            log.info("Migrating: adding rejected column to applications")
            conn.execute(
                "ALTER TABLE applications ADD COLUMN rejected INTEGER NOT NULL DEFAULT 0"
            )
        if "job_posting_text" not in cols:
            log.info("Migrating: adding job_posting_text column to applications")
            conn.execute(
                "ALTER TABLE applications ADD COLUMN job_posting_text TEXT"
            )
        if "people_contacts" not in cols:
            # Stored as JSON: a list of {"name": str, "profile_url": str}.
            # NULL means "we never tried"; an empty list means "we tried
            # and found nothing", which lets the UI distinguish the two.
            log.info("Migrating: adding people_contacts column to applications")
            conn.execute(
                "ALTER TABLE applications ADD COLUMN people_contacts TEXT"
            )
        if "date_created_override" not in cols:
            # When the user manually corrects a date in the Applications
            # table, we store their value here instead of mutating
            # ``earliest_created`` -- which is recomputed from the
            # per-file ``*_created`` columns whenever a scan runs and
            # would otherwise clobber the user's correction.
            log.info(
                "Migrating: adding date_created_override column to applications"
            )
            conn.execute(
                "ALTER TABLE applications ADD COLUMN date_created_override TEXT"
            )
        if "interview_guide_path" not in cols:
            # Path to the .docx interview guide generated on the
            # Interview tab. NULL until the user has generated one.
            # Double-clicking the cell in the Applications table opens
            # this file in Word (via QDesktopServices).
            log.info(
                "Migrating: adding interview_guide_path column to applications"
            )
            conn.execute(
                "ALTER TABLE applications ADD COLUMN interview_guide_path TEXT"
            )
        # New status flags + offer detail columns. Added together so a
        # single migration pass handles all of them; each column is
        # individually guarded so re-runs are safe and partial-upgrade
        # databases (someone who ran a build that added only some of
        # these) heal cleanly.
        if "offered" not in cols:
            log.info("Migrating: adding offered column to applications")
            conn.execute(
                "ALTER TABLE applications ADD COLUMN offered "
                "INTEGER NOT NULL DEFAULT 0"
            )
        if "ghosted" not in cols:
            log.info("Migrating: adding ghosted column to applications")
            conn.execute(
                "ALTER TABLE applications ADD COLUMN ghosted "
                "INTEGER NOT NULL DEFAULT 0"
            )
        if "interview" not in cols:
            log.info("Migrating: adding interview column to applications")
            conn.execute(
                "ALTER TABLE applications ADD COLUMN interview "
                "INTEGER NOT NULL DEFAULT 0"
            )
        if "ats_platform" not in cols:
            log.info("Migrating: adding ats_platform column to applications")
            conn.execute(
                "ALTER TABLE applications ADD COLUMN ats_platform TEXT"
            )
        if "ats_other_text" not in cols:
            log.info("Migrating: adding ats_other_text column to applications")
            conn.execute(
                "ALTER TABLE applications ADD COLUMN ats_other_text TEXT"
            )
        for offer_col in ("offer_salary", "offer_bonus", "offer_equity",
                          "offer_vacation", "offer_benefits"):
            if offer_col not in cols:
                log.info(
                    "Migrating: adding %s column to applications",
                    offer_col,
                )
                conn.execute(
                    f"ALTER TABLE applications ADD COLUMN {offer_col} TEXT"
                )

        # Migrate the legacy single-key settings (llm_provider, llm_model,
        # llm_api_key) into the new llm_keys library. Runs at most once:
        # we only migrate when the library is empty AND a legacy key is
        # present. After migration the legacy settings are *kept in
        # place* (we don't delete them) so a downgrade-then-upgrade
        # cycle still works, but only the library is ever read going
        # forward.
        cur = conn.execute("SELECT COUNT(*) FROM llm_keys")
        existing_count = cur.fetchone()[0]
        if existing_count == 0:
            cur = conn.execute(
                "SELECT key, value FROM settings WHERE key IN "
                "('llm_provider', 'llm_model', 'llm_api_key', "
                "'research_use_llm')"
            )
            legacy = {r["key"]: (r["value"] or "") for r in cur.fetchall()}
            legacy_key = (legacy.get("llm_api_key") or "").strip()
            legacy_provider = (legacy.get("llm_provider") or "").strip()
            legacy_model = (legacy.get("llm_model") or "").strip()
            if legacy_key and legacy_provider and legacy_model:
                log.info(
                    "Migrating legacy single-key settings to llm_keys "
                    "library (provider=%s, model=%s)",
                    legacy_provider, legacy_model,
                )
                now = datetime.now().isoformat()
                cur = conn.execute(
                    "INSERT INTO llm_keys "
                    "(name, provider, model, api_key, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    ("Default", legacy_provider, legacy_model,
                     legacy_key, now),
                )
                new_id = cur.lastrowid
                # If research was enabled in the old world, point all
                # three use cases at this entry. Otherwise leave them
                # unassigned -- the user can wire them up themselves.
                if (legacy.get("research_use_llm") or "0") == "1":
                    for uc_key in ("llm_use_case_research",
                                   "llm_use_case_extract",
                                   "llm_use_case_interview"):
                        conn.execute(
                            "INSERT OR REPLACE INTO settings (key, value) "
                            "VALUES (?, ?)",
                            (uc_key, str(new_id)),
                        )
                    log.info(
                        "Pointed all three use cases at migrated "
                        "key id=%d", new_id,
                    )

        # Migrate the legacy single-prompt setting (compose_prompt)
        # into the new compose_prompts library. Runs once: only when
        # the library is empty AND a non-empty legacy value is present.
        # The legacy setting stays on disk so a downgrade/upgrade cycle
        # is safe, but only the library is read going forward.
        cur = conn.execute("SELECT COUNT(*) FROM compose_prompts")
        if cur.fetchone()[0] == 0:
            legacy_prompt = (
                conn.execute(
                    "SELECT value FROM settings WHERE key = 'compose_prompt'"
                ).fetchone() or {"value": ""}
            )["value"] or ""
            if legacy_prompt.strip():
                log.info(
                    "Migrating legacy compose_prompt setting to "
                    "compose_prompts library (%d chars)",
                    len(legacy_prompt),
                )
                now = datetime.now().isoformat()
                cur = conn.execute(
                    "INSERT INTO compose_prompts "
                    "(name, body, created_at) VALUES (?, ?, ?)",
                    ("Default", legacy_prompt, now),
                )
                # Point the active-prompt-id at the migrated entry so
                # the Compose tab loads it on first launch after upgrade.
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) "
                    "VALUES (?, ?)",
                    ("compose_active_prompt_id", str(cur.lastrowid)),
                )
        conn.commit()
        log.info("Database schema ready")
    finally:
        conn.close()


# ------------------------ Settings (key / value) ------------------------

def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    try:
        conn = get_connection()
        try:
            cur = conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
            row = cur.fetchone()
            return row["value"] if row else default
        finally:
            conn.close()
    except sqlite3.Error as exc:
        log.warning("Could not read setting %r: %s", key, exc)
        return default


def set_setting(key: str, value: str) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (key, str(value)),
        )
        conn.commit()
    finally:
        conn.close()


def get_application(app_id: int) -> Optional[Dict[str, Any]]:
    """Look up a single application by id, or return ``None``."""
    conn = get_connection()
    try:
        cur = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def set_rejected(app_id: int, rejected: bool) -> None:
    log.info("Setting rejected=%s on app id=%d", rejected, app_id)
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE applications SET rejected = ? WHERE id = ?",
            (1 if rejected else 0, app_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_ghosted(app_id: int, ghosted: bool) -> None:
    """Mark an application as ghosted (or un-ghost it).

    Behaviourally identical to ``set_rejected`` -- both are terminal
    statuses that exclude the row from the active set when the user
    has Hide enabled. They're distinguished so reporting can tell
    them apart later: "rejected" is an explicit decision by the
    company, "ghosted" is silence.
    """
    log.info("Setting ghosted=%s on app id=%d", ghosted, app_id)
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE applications SET ghosted = ? WHERE id = ?",
            (1 if ghosted else 0, app_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_offered(app_id: int, offered: bool) -> None:
    """Mark an application as having received an offer.

    Setting this to True prevents the auto-ghost pass from later
    moving the row to ghosted, since the offer state takes
    precedence over silence.
    """
    log.info("Setting offered=%s on app id=%d", offered, app_id)
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE applications SET offered = ? WHERE id = ?",
            (1 if offered else 0, app_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_interview(app_id: int, interview: bool) -> None:
    """Mark an application as having reached the interview stage.

    Like ``set_offered``, setting this to True is treated as
    positive progress: an interview means the company responded,
    so the row is excluded from the auto-ghost pass even if it's
    older than the threshold.
    """
    log.info("Setting interview=%s on app id=%d", interview, app_id)
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE applications SET interview = ? WHERE id = ?",
            (1 if interview else 0, app_id),
        )
        conn.commit()
    finally:
        conn.close()


# Known ATS platforms, in display order. Workday is first by request;
# the rest follow rough order of how often a job seeker encounters them
# when applying (per 2026 market analysis -- Workday, Greenhouse,
# iCIMS, Lever, and Taleo together cover most Fortune 1000 hiring).
# Each entry is (key, label). "other" is appended by the UI, not here,
# because it carries a companion free-text field.
ATS_PLATFORMS = [
    ("workday",        "Workday"),
    ("greenhouse",     "Greenhouse"),
    ("icims",          "iCIMS"),
    ("lever",          "Lever"),
    ("taleo",          "Taleo (Oracle)"),
    ("successfactors", "SAP SuccessFactors"),
    ("smartrecruiters", "SmartRecruiters"),
    ("ashby",          "Ashby"),
    ("jobvite",        "Jobvite"),
    ("workable",       "Workable"),
    ("bamboohr",       "BambooHR"),
]

# Valid ats_platform values = the known keys plus the literal "other".
_VALID_ATS_KEYS = {k for k, _ in ATS_PLATFORMS} | {"other"}


def set_ats(
    app_id: int,
    platform: Optional[str],
    other_text: Optional[str] = None,
) -> None:
    """Record which ATS the hiring firm used for an application.

    ``platform`` is one of the keys in ``ATS_PLATFORMS`` (e.g.
    "workday"), the literal "other", or ``None`` to clear the
    selection entirely. ``other_text`` is only meaningful when
    ``platform == 'other'`` -- it holds the user-typed platform
    name. For any other platform value we store NULL in
    ``ats_other_text`` so a leftover string from a previous "Other"
    selection doesn't linger.

    Single-valued by construction: setting a new platform overwrites
    whatever was there, which is exactly the "selecting one deselects
    the previous" behaviour the UI wants, enforced at the data layer
    too.
    """
    if platform is not None and platform not in _VALID_ATS_KEYS:
        raise ValueError(
            f"Unknown ATS platform {platform!r}; expected one of "
            f"{sorted(_VALID_ATS_KEYS)} or None"
        )
    # Normalise: only keep other_text when platform is "other".
    stored_other = None
    if platform == "other":
        stored_other = (other_text or "").strip() or None
    log.info(
        "Setting ATS on app id=%d: platform=%r other=%r",
        app_id, platform, stored_other,
    )
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE applications SET ats_platform = ?, ats_other_text = ? "
            "WHERE id = ?",
            (platform, stored_other, app_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_offer_details(
    app_id: int,
    salary: Optional[str],
    bonus: Optional[str],
    equity: Optional[str],
    vacation: Optional[str],
    benefits: Optional[str],
) -> None:
    """Store the five free-form offer fields. None clears the field."""
    log.info("Updating offer details on app id=%d", app_id)
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE applications "
            "SET offer_salary = ?, offer_bonus = ?, offer_equity = ?, "
            "    offer_vacation = ?, offer_benefits = ? "
            "WHERE id = ?",
            (salary, bonus, equity, vacation, benefits, app_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_ghost_threshold_days() -> int:
    """Read the auto-ghost threshold (days) from settings.

    Default is 56 days (8 weeks). Stored as a stringified integer
    under the ``ghost_threshold_days`` setting. Garbage values fall
    back to the default and are logged -- the typical cause would
    be a hand-edited tracker.db.
    """
    raw = (get_setting("ghost_threshold_days", "") or "").strip()
    if not raw:
        return 56
    try:
        n = int(raw)
        if n <= 0:
            log.warning(
                "ghost_threshold_days=%r is non-positive; using default",
                raw,
            )
            return 56
        return n
    except ValueError:
        log.warning(
            "ghost_threshold_days=%r is not an integer; using default",
            raw,
        )
        return 56


def set_ghost_threshold_days(days: int) -> None:
    """Persist the auto-ghost threshold."""
    if days <= 0:
        raise ValueError(f"ghost_threshold_days must be > 0, got {days}")
    set_setting("ghost_threshold_days", str(int(days)))


def auto_ghost_stale_applications(
    threshold_days: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Mark applications as ghosted when they're old and unresolved.

    Called once at app startup. The rule: any row that hasn't been
    rejected, hasn't received an offer, hasn't reached the
    interview stage, and isn't already ghosted, whose effective
    creation date is ``threshold_days`` ago or earlier, gets
    ``ghosted = 1``.

    ``interview`` is part of the exclusion list because an interview
    means the company responded -- by definition the row hasn't
    been ghosted, even if no further word has come.

    ``threshold_days`` defaults to the value from settings (which
    itself defaults to 56). Pass an explicit value when calling
    from tests so the system setting isn't required.

    "Effective creation date" follows the same fallback chain the
    table uses for the Date Created column:
    ``COALESCE(date_created_override, earliest_created)``. A row
    with *both* values NULL is skipped (defensive -- shouldn't
    happen in practice because either a scan or Generate MD will
    have set one of them).

    Returns the list of rows that were just ghosted, each as a dict
    with ``id``, ``company``, and ``job_title``. The caller can
    iterate this to build a "here's what got ghosted" startup
    message. Returns an empty list when nothing changed.
    """
    if threshold_days is None:
        threshold_days = get_ghost_threshold_days()
    cutoff = (datetime.now() - timedelta(days=threshold_days)).isoformat()
    conn = get_connection()
    try:
        # First gather the rows that *will* be ghosted so we can
        # return them. A separate SELECT before the UPDATE is the
        # simplest correct approach -- SQLite doesn't support
        # RETURNING in all versions we might ship against, and
        # doing a second SELECT after UPDATE has a race risk if
        # another process writes between the two statements. Both
        # statements run inside the same implicit transaction so
        # consistency is preserved.
        cur = conn.execute(
            "SELECT id, company, job_title "
            "FROM applications "
            "WHERE rejected = 0 "
            "  AND offered = 0 "
            "  AND ghosted = 0 "
            "  AND interview = 0 "
            "  AND COALESCE(date_created_override, earliest_created) "
            "      IS NOT NULL "
            "  AND COALESCE(date_created_override, earliest_created) "
            "      <= ?",
            (cutoff,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        if rows:
            conn.execute(
                "UPDATE applications "
                "SET ghosted = 1 "
                "WHERE rejected = 0 "
                "  AND offered = 0 "
                "  AND ghosted = 0 "
                "  AND interview = 0 "
                "  AND COALESCE(date_created_override, earliest_created) "
                "      IS NOT NULL "
                "  AND COALESCE(date_created_override, earliest_created) "
                "      <= ?",
                (cutoff,),
            )
            conn.commit()
            log.info(
                "Auto-ghost: marked %d application(s) as ghosted "
                "(threshold=%dd, cutoff=%s)",
                len(rows), threshold_days, cutoff,
            )
        return rows
    finally:
        conn.close()


def set_date_override(app_id: int, iso_value: Optional[str]) -> None:
    """Record a user-corrected creation date for an application.

    Pass ``None`` to clear the override (returning the row to using
    its computed ``earliest_created``).

    The override is stored separately from ``earliest_created`` so a
    subsequent scan -- which recomputes ``earliest_created`` from the
    per-file timestamps -- doesn't blow away the user's correction.
    """
    log.info("Setting date_created_override=%r on app id=%d", iso_value, app_id)
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE applications SET date_created_override = ? WHERE id = ?",
            (iso_value, app_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_date_created_override_if_unset(app_id: int, iso_value: str) -> bool:
    """Set the override only when the row currently has none.

    Used by Generate MD so the *first* generation locks the application's
    "created" date to the user's intent ("I started this application now")
    against later file-metadata scans, while re-running Generate MD on the
    same row leaves the original timestamp in place. Returns True if a
    write occurred, False otherwise.
    """
    conn = get_connection()
    try:
        cur = conn.execute(
            "UPDATE applications SET date_created_override = ? "
            "WHERE id = ? AND date_created_override IS NULL",
            (iso_value, app_id),
        )
        conn.commit()
        wrote = cur.rowcount > 0
        if wrote:
            log.info(
                "Generate MD locked date_created_override=%r on app id=%d",
                iso_value, app_id,
            )
        return wrote
    finally:
        conn.close()


def delete_application(app_id: int) -> None:
    """Delete a single application and all its dependent rows.

    Removes notes and interactions linked to this application, plus any
    scanned_files cache entries that point to its document paths so the
    next scan can re-discover them as new applications if the files are
    moved back into a scanned folder.

    Settings, directories, expertise, and reputation are untouched.
    """
    log.info("Deleting application id=%d (and its notes/timeline/files)", app_id)
    conn = get_connection()
    try:
        # Pull the document paths first so we can clean up scanned_files.
        cur = conn.execute(
            "SELECT cv_path, cover_letter_path, fit_assessment_path "
            "FROM applications WHERE id = ?",
            (app_id,),
        )
        row = cur.fetchone()
        paths = []
        if row is not None:
            for col in ("cv_path", "cover_letter_path", "fit_assessment_path"):
                p = row[col]
                if p:
                    paths.append(p)

        conn.execute("DELETE FROM notes WHERE application_id = ?", (app_id,))
        conn.execute("DELETE FROM interactions WHERE application_id = ?", (app_id,))
        conn.execute("DELETE FROM messages WHERE application_id = ?", (app_id,))
        for p in paths:
            conn.execute("DELETE FROM scanned_files WHERE path = ?", (p,))
        conn.execute("DELETE FROM applications WHERE id = ?", (app_id,))
        conn.commit()
    finally:
        conn.close()


def clear_all_applications() -> int:
    """Delete every application, note, interaction, and scanned-file record.

    Settings and configured directories are preserved. Returns the number of
    application rows that were removed.
    """
    log.warning("Clearing all application data")
    conn = get_connection()
    try:
        cur = conn.execute("SELECT COUNT(*) AS c FROM applications")
        count = cur.fetchone()["c"]
        # Notes and interactions cascade via FK, but be explicit for safety
        # since SQLite needs PRAGMA foreign_keys=ON for cascades to fire and
        # the default is OFF.
        conn.execute("DELETE FROM interactions")
        conn.execute("DELETE FROM notes")
        conn.execute("DELETE FROM messages")
        conn.execute("DELETE FROM applications")
        conn.execute("DELETE FROM scanned_files")
        conn.commit()
        log.info("Cleared %d applications and related records", count)
        return count
    finally:
        conn.close()


# ------------------------ Notes ------------------------

def add_note(app_id: int, content: str) -> int:
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO notes (application_id, content, created_at) VALUES (?, ?, ?)",
            (app_id, content, now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_note(note_id: int, content: str) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE notes SET content = ?, updated_at = ? WHERE id = ?",
            (content, now, note_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_note(note_id: int) -> None:
    conn = get_connection()
    try:
        conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        conn.commit()
    finally:
        conn.close()


def get_notes(app_id: int) -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM notes WHERE application_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (app_id,),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


# ------------------------ Interactions ------------------------

INTERACTION_TYPES = ("Email", "Phone Call", "Interview", "Offer", "Other")


def add_interaction(
    app_id: int,
    interaction_type: str,
    occurred_at: str,
    description: Optional[str],
) -> int:
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO interactions "
            "(application_id, interaction_type, occurred_at, description, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (app_id, interaction_type, occurred_at, description, now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_interaction(
    interaction_id: int,
    interaction_type: str,
    occurred_at: str,
    description: Optional[str],
) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE interactions SET interaction_type = ?, occurred_at = ?, "
            "description = ? WHERE id = ?",
            (interaction_type, occurred_at, description, interaction_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_interaction(interaction_id: int) -> None:
    conn = get_connection()
    try:
        conn.execute("DELETE FROM interactions WHERE id = ?", (interaction_id,))
        conn.commit()
    finally:
        conn.close()


def get_interactions(app_id: int) -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM interactions WHERE application_id = ? "
            "ORDER BY occurred_at DESC, id DESC",
            (app_id,),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


# ============================================================
# Messages (Communications tab)
# ============================================================

def add_message(
    app_id: int, sent_at: str, from_address: str, body: str
) -> int:
    """Insert a pasted communication. Returns the new row id.

    ``sent_at`` is an ISO-8601 timestamp; ``from_address`` is free-text
    (an email, a name, or a name + bracketed email). Body is required
    -- if the user opens the dialog and saves with no body, the side
    panel rejects the save before we get here.
    """
    conn = get_connection()
    try:
        now = datetime.now().isoformat()
        cur = conn.execute(
            "INSERT INTO messages "
            "(application_id, sent_at, from_address, body, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (app_id, sent_at, from_address, body, now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_message(
    message_id: int, sent_at: str, from_address: str, body: str
) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE messages SET sent_at = ?, from_address = ?, body = ? "
            "WHERE id = ?",
            (sent_at, from_address, body, message_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_message(message_id: int) -> None:
    conn = get_connection()
    try:
        conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        conn.commit()
    finally:
        conn.close()


def get_messages(app_id: int) -> List[Dict[str, Any]]:
    """Return all messages for one app, newest first.

    Sorted by ``sent_at`` (the email timestamp), not ``created_at``,
    so back-filling old correspondence still slots into the right
    chronological position in the UI.
    """
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM messages WHERE application_id = ? "
            "ORDER BY sent_at DESC, id DESC",
            (app_id,),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


# ============================================================
# Pending research (staged from the Compose tab)
# ============================================================

def add_pending_research(
    company: Optional[str],
    job_title: Optional[str],
    job_posting_url: Optional[str],
    job_posting_text: Optional[str],
) -> int:
    """Stage a job description + URL for later matching.

    Any of the four fields may be empty. We still write the row -- the
    user might paste only a URL with no description, or vice versa,
    and the matcher uses whichever fields are populated.
    """
    conn = get_connection()
    try:
        now = datetime.now().isoformat()
        cur = conn.execute(
            "INSERT INTO pending_research "
            "(company, job_title, job_posting_url, job_posting_text, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                (company or None),
                (job_title or None),
                (job_posting_url or None),
                (job_posting_text or None),
                now,
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def get_pending_research_all() -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM pending_research ORDER BY created_at DESC"
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def find_pending_research_for(
    company: Optional[str], job_title: Optional[str]
) -> Optional[Dict[str, Any]]:
    """Look for a pending row matching the given app's (company, title).

    Returns the most recently-staged matching row, or ``None`` if no
    pending row plausibly matches. Match rules:

      * Both company and job_title compared case-insensitively.
      * A pending row matches if its non-NULL fields all match.
        So a pending row staged with ``(Acme, None)`` matches any
        Acme application; a pending row with ``(Acme, Engineer)``
        matches only when the application's title also contains
        Engineer.
      * Substring match either direction so "Senior Engineer" pasted
        into Compose matches an "Engineer" application and vice
        versa -- titles in the DB are usually shorter than what's
        in the description.
    """
    company = (company or "").strip().lower()
    job_title = (job_title or "").strip().lower()
    if not company and not job_title:
        return None
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM pending_research ORDER BY created_at DESC"
        )
        for row in cur.fetchall():
            r_company = (row["company"] or "").strip().lower()
            r_title = (row["job_title"] or "").strip().lower()
            if r_company:
                if not company:
                    continue
                if r_company not in company and company not in r_company:
                    continue
            if r_title:
                if not job_title:
                    continue
                if r_title not in job_title and job_title not in r_title:
                    continue
            # At least one of (company, title) must have been compared.
            if not (r_company or r_title):
                continue
            return dict(row)
        return None
    finally:
        conn.close()


def delete_pending_research(pending_id: int) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "DELETE FROM pending_research WHERE id = ?", (pending_id,)
        )
        conn.commit()
    finally:
        conn.close()


# ============================================================
# Interview prompts (templates) + per-app guide path
# ============================================================

def list_interview_prompts() -> List[Dict[str, Any]]:
    """Return every saved interview prompt, alphabetised by name."""
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM interview_prompts "
            "ORDER BY name COLLATE NOCASE"
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_interview_prompt(prompt_id: int) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM interview_prompts WHERE id = ?", (prompt_id,)
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def add_interview_prompt(name: str, body: str) -> int:
    """Insert a new prompt template. Returns the new row id.

    Empty name or body is rejected with ValueError -- the dialog
    layer should validate before calling, but we double-check at
    the DB layer so a bug in the UI can't produce empty templates.
    """
    if not (name or "").strip():
        raise ValueError("name is required")
    if not (body or "").strip():
        raise ValueError("body is required")
    now = datetime.now().isoformat()
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO interview_prompts (name, body, created_at) "
            "VALUES (?, ?, ?)",
            (name.strip(), body, now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_interview_prompt(prompt_id: int, name: str, body: str) -> None:
    if not (name or "").strip():
        raise ValueError("name is required")
    if not (body or "").strip():
        raise ValueError("body is required")
    now = datetime.now().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE interview_prompts SET name = ?, body = ?, updated_at = ? "
            "WHERE id = ?",
            (name.strip(), body, now, prompt_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_interview_prompt(prompt_id: int) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "DELETE FROM interview_prompts WHERE id = ?", (prompt_id,)
        )
        conn.commit()
    finally:
        conn.close()


def set_interview_guide_path(app_id: int, path: Optional[str]) -> None:
    """Record the .docx path for an application's interview guide.

    Pass ``None`` to clear it (e.g. if the user deletes the file
    on disk and wants the table cell to go blank again).
    """
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE applications SET interview_guide_path = ? WHERE id = ?",
            (path, app_id),
        )
        conn.commit()
    finally:
        conn.close()


_RELINKABLE_COLUMNS = ("cv_path", "cover_letter_path", "fit_assessment_path")


def relink_artifact(app_id: int, column: str, new_path: str) -> None:
    """Repoint one of the three artifact path columns at a new file.

    Used by the broken-link recovery flow: when a stored CV /
    cover-letter / fit-assessment path no longer points at an
    existing file but a file with the same basename turns up
    elsewhere under the configured scan roots, we update the row
    to the recovered location.

    ``column`` is whitelisted to the three artifact columns; the
    helper raises ``ValueError`` for anything else (defence in depth
    against accidental misuse from new code paths). ``new_path`` is
    stored verbatim -- no normalisation, since the caller knows
    whether they have a Windows or POSIX path on hand.
    """
    if column not in _RELINKABLE_COLUMNS:
        raise ValueError(
            f"column {column!r} is not a relinkable artifact column; "
            f"expected one of {_RELINKABLE_COLUMNS}"
        )
    log.info("Relinking %s on app id=%d to %s", column, app_id, new_path)
    conn = get_connection()
    try:
        conn.execute(
            f"UPDATE applications SET {column} = ? WHERE id = ?",
            (new_path, app_id),
        )
        conn.commit()
    finally:
        conn.close()


# ============================================================
# LLM keys library + per-use-case assignments
# ============================================================
#
# The library is a flat list of (name, provider, model, api_key)
# entries. Use-case assignments are stored as plain settings with
# keys like ``llm_use_case_research`` whose value is a stringified
# llm_keys row id, or empty/missing if no key is assigned.

# The three use cases the app actually has. Adding a new one means
# adding a tuple here AND wiring up a call site that reads it.
LLM_USE_CASES: List[tuple] = [
    # (key, label, description shown next to the dropdown)
    ("research",
     "Research",
     "Bulk research and the side-panel research button."),
    ("extract",
     "Extract title & company",
     "The Extract button on the Compose tab. Cheap call -- a small "
     "model is fine."),
    ("interview",
     "Interview guide",
     "Generate Interview Guide on the Interview tab. Long context, "
     "no web search needed."),
]


def list_llm_keys() -> List[Dict[str, Any]]:
    """Return every saved key entry, alphabetised by name."""
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM llm_keys ORDER BY name COLLATE NOCASE"
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_llm_key(key_id: int) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM llm_keys WHERE id = ?", (key_id,)
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def add_llm_key(name: str, provider: str, model: str, api_key: str) -> int:
    """Insert a new key entry. Empty fields rejected with ValueError.

    Empty fields are rejected at the DB layer as well as the dialog so
    a UI bug can't write garbage rows. A unique-name constraint is
    deliberately *not* enforced -- two entries called "Personal" with
    different providers is sometimes useful.
    """
    if not (name or "").strip():
        raise ValueError("name is required")
    if not (provider or "").strip():
        raise ValueError("provider is required")
    if not (model or "").strip():
        raise ValueError("model is required")
    if not (api_key or "").strip():
        raise ValueError("api_key is required")
    now = datetime.now().isoformat()
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO llm_keys "
            "(name, provider, model, api_key, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name.strip(), provider.strip(), model.strip(),
             api_key.strip(), now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_llm_key(
    key_id: int, name: str, provider: str, model: str, api_key: str,
) -> None:
    if not (name or "").strip():
        raise ValueError("name is required")
    if not (provider or "").strip():
        raise ValueError("provider is required")
    if not (model or "").strip():
        raise ValueError("model is required")
    if not (api_key or "").strip():
        raise ValueError("api_key is required")
    now = datetime.now().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE llm_keys SET name = ?, provider = ?, model = ?, "
            "api_key = ?, updated_at = ? WHERE id = ?",
            (name.strip(), provider.strip(), model.strip(),
             api_key.strip(), now, key_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_llm_key(key_id: int) -> None:
    """Delete a key entry and clear any use-case assignments to it."""
    conn = get_connection()
    try:
        conn.execute("DELETE FROM llm_keys WHERE id = ?", (key_id,))
        # Clear any settings rows pointing at this id so a future read
        # doesn't return a stale assignment.
        target = str(key_id)
        for uc_key, _, _ in LLM_USE_CASES:
            setting_key = f"llm_use_case_{uc_key}"
            cur = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (setting_key,)
            )
            row = cur.fetchone()
            if row and (row["value"] or "") == target:
                log.info(
                    "Clearing use-case assignment %r (was pointing at "
                    "deleted key id=%d)", setting_key, key_id,
                )
                conn.execute(
                    "DELETE FROM settings WHERE key = ?", (setting_key,)
                )
        conn.commit()
    finally:
        conn.close()


def get_llm_key_for_use_case(use_case: str) -> Optional[Dict[str, Any]]:
    """Return the full key entry assigned to a use case, or None.

    ``use_case`` is one of the keys in ``LLM_USE_CASES`` ("research",
    "extract", "interview"). Returns the resolved key row -- caller
    reads ``provider``, ``model``, ``api_key``, ``name``. Returns
    ``None`` when no entry is assigned, or when the assigned id no
    longer exists in the library (cleaning up a dangling pointer is
    the caller's job; we just report what we see).
    """
    valid = {k for k, _, _ in LLM_USE_CASES}
    if use_case not in valid:
        raise ValueError(
            f"Unknown use case {use_case!r}; expected one of {sorted(valid)}"
        )
    raw = (get_setting(f"llm_use_case_{use_case}") or "").strip()
    if not raw:
        return None
    try:
        key_id = int(raw)
    except ValueError:
        log.warning(
            "Use-case %r has non-integer assignment %r; ignoring",
            use_case, raw,
        )
        return None
    return get_llm_key(key_id)


def set_llm_key_for_use_case(use_case: str, key_id: Optional[int]) -> None:
    """Assign a library entry id to a use case, or pass None to clear."""
    valid = {k for k, _, _ in LLM_USE_CASES}
    if use_case not in valid:
        raise ValueError(
            f"Unknown use case {use_case!r}; expected one of {sorted(valid)}"
        )
    setting_key = f"llm_use_case_{use_case}"
    if key_id is None:
        # Delete the row so future reads see "unassigned" rather than
        # stumbling over an empty string.
        conn = get_connection()
        try:
            conn.execute("DELETE FROM settings WHERE key = ?", (setting_key,))
            conn.commit()
        finally:
            conn.close()
        return
    set_setting(setting_key, str(int(key_id)))


# ============================================================
# Compose prompts (library)
# ============================================================
#
# Same shape as interview_prompts. Kept in a separate table because
# the two prompt kinds are used for different tasks.

def list_compose_prompts() -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM compose_prompts ORDER BY name COLLATE NOCASE"
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_compose_prompt(prompt_id: int) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM compose_prompts WHERE id = ?", (prompt_id,)
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def add_compose_prompt(name: str, body: str) -> int:
    if not (name or "").strip():
        raise ValueError("name is required")
    if not (body or "").strip():
        raise ValueError("body is required")
    now = datetime.now().isoformat()
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO compose_prompts (name, body, created_at) "
            "VALUES (?, ?, ?)",
            (name.strip(), body, now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_compose_prompt(prompt_id: int, name: str, body: str) -> None:
    if not (name or "").strip():
        raise ValueError("name is required")
    if not (body or "").strip():
        raise ValueError("body is required")
    now = datetime.now().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE compose_prompts SET name = ?, body = ?, updated_at = ? "
            "WHERE id = ?",
            (name.strip(), body, now, prompt_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_compose_prompt(prompt_id: int) -> None:
    """Delete the prompt and clear the active-prompt setting if it points here."""
    conn = get_connection()
    try:
        conn.execute("DELETE FROM compose_prompts WHERE id = ?", (prompt_id,))
        # Clear the active-pointer if it referenced this row, so the
        # Compose tab doesn't keep a dangling reference.
        cur = conn.execute(
            "SELECT value FROM settings WHERE key = 'compose_active_prompt_id'"
        )
        row = cur.fetchone()
        if row and (row["value"] or "") == str(prompt_id):
            conn.execute(
                "DELETE FROM settings WHERE key = 'compose_active_prompt_id'"
            )
        conn.commit()
    finally:
        conn.close()


# ============================================================
# Community: accomplishments + volunteer positions
# ============================================================
#
# Identical shape, two tables. We factor through a small helper so
# the SQL is only spelled out once -- the table name is interpolated,
# which is normally a SQL-injection footgun, but here it's a fixed
# literal at the call site.

_COMMUNITY_TABLES = ("accomplishments", "volunteer_positions")


def _check_community_table(table: str) -> None:
    if table not in _COMMUNITY_TABLES:
        raise ValueError(
            f"Unknown community table {table!r}; "
            f"expected one of {_COMMUNITY_TABLES}"
        )


def list_community_items(table: str) -> List[Dict[str, Any]]:
    _check_community_table(table)
    conn = get_connection()
    try:
        cur = conn.execute(
            f"SELECT * FROM {table} ORDER BY title COLLATE NOCASE"
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_community_item(table: str, item_id: int) -> Optional[Dict[str, Any]]:
    _check_community_table(table)
    conn = get_connection()
    try:
        cur = conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (item_id,)
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def add_community_item(table: str, title: str, description: str) -> int:
    _check_community_table(table)
    if not (title or "").strip():
        raise ValueError("title is required")
    if not (description or "").strip():
        raise ValueError("description is required")
    now = datetime.now().isoformat()
    conn = get_connection()
    try:
        cur = conn.execute(
            f"INSERT INTO {table} (title, description, created_at) "
            f"VALUES (?, ?, ?)",
            (title.strip(), description, now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_community_item(
    table: str, item_id: int, title: str, description: str
) -> None:
    _check_community_table(table)
    if not (title or "").strip():
        raise ValueError("title is required")
    if not (description or "").strip():
        raise ValueError("description is required")
    now = datetime.now().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            f"UPDATE {table} SET title = ?, description = ?, "
            f"updated_at = ? WHERE id = ?",
            (title.strip(), description, now, item_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_community_item(table: str, item_id: int) -> None:
    _check_community_table(table)
    conn = get_connection()
    try:
        conn.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))
        conn.commit()
    finally:
        conn.close()


def get_debug_enabled() -> bool:
    """Return True if verbose debug logging is enabled (default True)."""
    return get_setting("debug_enabled", "1") == "1"


def set_debug_enabled(enabled: bool) -> None:
    set_setting("debug_enabled", "1" if enabled else "0")
    log.info("Debug-enabled setting persisted: %s", enabled)


# ------------------------ Directories ------------------------

def add_directory(path: str) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO directories (path, added_at) VALUES (?, ?)",
            (path, datetime.now().isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def remove_directory(path: str) -> None:
    conn = get_connection()
    try:
        conn.execute("DELETE FROM directories WHERE path = ?", (path,))
        conn.commit()
    finally:
        conn.close()


def get_directories() -> List[str]:
    conn = get_connection()
    try:
        cur = conn.execute("SELECT path FROM directories ORDER BY path")
        return [row["path"] for row in cur.fetchall()]
    finally:
        conn.close()


# ------------------------ Scanned files cache ------------------------

def is_file_scanned(path: str, mtime: float, size: int) -> bool:
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT mtime, size FROM scanned_files WHERE path = ?",
            (path,),
        )
        row = cur.fetchone()
        if row is None:
            return False
        return abs(row["mtime"] - mtime) < 0.001 and row["size"] == size
    finally:
        conn.close()


def mark_file_scanned(path: str, mtime: float, size: int) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO scanned_files (path, mtime, size, scanned_at) "
            "VALUES (?, ?, ?, ?)",
            (path, mtime, size, datetime.now().isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


# ------------------------ Applications ------------------------

_TYPE_TO_PATH_COL = {
    "cv": "cv_path",
    "cover_letter": "cover_letter_path",
    "fit_assessment": "fit_assessment_path",
}
_TYPE_TO_CREATED_COL = {
    "cv": "cv_created",
    "cover_letter": "cover_letter_created",
    "fit_assessment": "fit_assessment_created",
}


def _norm_match_key(s: Optional[str]) -> str:
    """Normalize a company / job_title string for matching purposes.

    Lower-cases, strips outer whitespace, collapses internal runs of
    whitespace to a single space. Used by ``upsert_document`` and
    ``create_or_get_application`` so the same logical company name
    written differently doesn't produce duplicate rows.
    """
    if s is None:
        return ""
    return " ".join(str(s).lower().split())


def create_or_get_application(
    company: str, job_title: Optional[str]
) -> int:
    """Return the id of the application matching (company, job_title).

    Creates the row if no match exists. No file paths are touched --
    this is the path used by Compose's Generate MD button when the
    user has supplied title and company but no documents have been
    scanned yet. A subsequent scan of CV / cover letter / fit
    assessment files will merge into this row via ``upsert_document``
    using the same case-insensitive matching logic.
    """
    if not (company or "").strip():
        raise ValueError("company is required to create an application")
    norm_company = _norm_match_key(company)
    norm_title = _norm_match_key(job_title) if job_title is not None else None

    conn = get_connection()
    try:
        if norm_title is None or not norm_title:
            cur = conn.execute(
                """
                SELECT id FROM applications
                 WHERE LOWER(TRIM(company)) = ?
                   AND job_title IS NULL
                """,
                (norm_company,),
            )
        else:
            cur = conn.execute(
                """
                SELECT id FROM applications
                 WHERE LOWER(TRIM(company)) = ?
                   AND LOWER(TRIM(job_title)) = ?
                """,
                (norm_company, norm_title),
            )
        row = cur.fetchone()
        if row:
            return row["id"]

        # No file yet -- insert a row with company and (optionally)
        # title only. The other columns are left NULL; they fill in
        # on subsequent scans.
        cur = conn.execute(
            "INSERT INTO applications (company, job_title) VALUES (?, ?)",
            (
                company.strip(),
                (job_title.strip() if job_title and job_title.strip() else None),
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def upsert_document(
    company: str,
    job_title: Optional[str],
    doc_type: str,
    file_path: str,
    created: Optional[str],
) -> int:
    """Create or update an application record with a new document.

    Match is case-insensitive on company and job_title and tolerant of
    whitespace variation: "Acme Corp" matches "ACME Corp" matches
    "Acme  Corp" (double space). This means a scan of a file named
    "J Doe CV - Senior Engineer - acme corp.docx" merges into a row
    the user previously created on Compose with company "Acme Corp"
    and title "Senior Engineer" -- no duplicate.

    The row's stored ``company`` / ``job_title`` are NOT overwritten on
    a match; the values present at first creation win. So if the user
    typed "Acme Corp" on Compose and later scans a file with "acme
    corp" in its name, the row keeps the nicely-cased original.
    """
    if doc_type not in _TYPE_TO_PATH_COL:
        raise ValueError(f"Unknown doc type: {doc_type}")

    path_col = _TYPE_TO_PATH_COL[doc_type]
    created_col = _TYPE_TO_CREATED_COL[doc_type]

    conn = get_connection()
    try:
        # Find an existing record for the same company/title using
        # case-insensitive whitespace-normalised matching. We lower()
        # both sides and collapse whitespace so subtle inconsistencies
        # don't produce duplicate rows.
        norm_company = _norm_match_key(company)
        norm_title = _norm_match_key(job_title) if job_title is not None else None

        if norm_title is None:
            cur = conn.execute(
                """
                SELECT id FROM applications
                 WHERE LOWER(TRIM(company)) = ?
                   AND job_title IS NULL
                """,
                (norm_company,),
            )
        else:
            cur = conn.execute(
                """
                SELECT id FROM applications
                 WHERE LOWER(TRIM(company)) = ?
                   AND LOWER(TRIM(job_title)) = ?
                """,
                (norm_company, norm_title),
            )
        row = cur.fetchone()

        if row:
            app_id = row["id"]
            conn.execute(
                f"UPDATE applications SET {path_col} = ?, {created_col} = ? WHERE id = ?",
                (file_path, created, app_id),
            )
        else:
            cur = conn.execute(
                f"INSERT INTO applications (company, job_title, {path_col}, {created_col}) "
                "VALUES (?, ?, ?, ?)",
                (company, job_title, file_path, created),
            )
            app_id = cur.lastrowid

        # Recompute the earliest_created date across the three documents.
        conn.execute(
            """
            UPDATE applications
               SET earliest_created = (
                   SELECT MIN(d) FROM (
                       SELECT cv_created AS d FROM applications WHERE id = :i
                       UNION ALL SELECT cover_letter_created FROM applications WHERE id = :i
                       UNION ALL SELECT fit_assessment_created FROM applications WHERE id = :i
                   ) WHERE d IS NOT NULL
               )
             WHERE id = :i
            """,
            {"i": app_id},
        )

        conn.commit()
        return app_id
    finally:
        conn.close()


def get_applications() -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM applications ORDER BY company COLLATE NOCASE, job_title COLLATE NOCASE"
        )
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def get_applications_needing_research() -> List[Dict[str, Any]]:
    """Return applications that should be (re-)researched in bulk.

    Includes:
      * Rows that have never been researched (``researched_at IS NULL``).
      * Rows where ``researched_at`` was stamped but every content
        field came back empty -- these are previous research attempts
        that found nothing, and they're worth retrying.

    The second case used to silently leave broken rows behind: the
    bulk Research button would say "all applications already have
    research" while the side panel showed empty fields. Including
    empty-content rows in this query lets the next bulk run heal them.
    """
    conn = get_connection()
    try:
        cur = conn.execute(
            """
            SELECT * FROM applications
             WHERE researched_at IS NULL
                OR (
                    COALESCE(company_website,  '') = ''
                AND COALESCE(company_summary,  '') = ''
                AND COALESCE(job_posting_url,  '') = ''
                AND COALESCE(job_posting_text, '') = ''
                )
            """
        )
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def update_research(
    app_id: int,
    job_posting_url: Optional[str],
    company_website: Optional[str],
    company_summary: Optional[str],
    job_posting_text: Optional[str] = None,
    people_contacts: Optional[List[Dict[str, str]]] = None,
) -> bool:
    """Merge research data into an application row.

    All scalar fields use COALESCE-on-incoming-value-NULL semantics,
    so passing ``None`` (or empty string -- treated as NULL) for any
    field leaves the existing value alone. Only fields with actual
    new content overwrite the database. This means a research run
    that finds the website but not the summary won't blow away an
    existing summary.

    To deliberately *clear* a field, the user edits it to empty in
    the side panel, which goes through ``update_research_manual``
    rather than this function. ``update_research`` is for adding
    information from automated sources, never for clearing it.

    ``people_contacts`` continues to use the existing merge semantics
    (LinkedIn rows replace LinkedIn rows; manual rows always survive).

    Returns ``True`` when a row was actually written, ``False`` when
    every field was empty and the call was treated as a no-op (so the
    application stays in the "needs research" pool for next time).
    """
    def _empty(v: Optional[str]) -> bool:
        return v is None or not str(v).strip()

    # Coerce empty-string inputs to NULL so the COALESCE in the SQL
    # treats them as "no incoming value." Without this, a caller that
    # passes "" would silently clear a previously-populated field --
    # exactly the overwrite bug we're fixing.
    def _norm(v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = str(v).strip()
        return s if s else None

    job_posting_url = _norm(job_posting_url)
    company_website = _norm(company_website)
    company_summary = _norm(company_summary)
    job_posting_text = _norm(job_posting_text)

    has_contacts = bool(people_contacts)  # non-empty list counts as data
    if all(_empty(v) for v in (
        job_posting_url, company_website, company_summary, job_posting_text
    )) and not has_contacts:
        log.info(
            "update_research(%d): all fields empty, skipping write so "
            "the row stays in the bulk-research pool",
            app_id,
        )
        return False

    # Encode people_contacts as JSON. ``None`` means "didn't try";
    # ``[]`` means "tried and found nothing"; a populated list is
    # what we actually want.
    contacts_json: Optional[str]
    if people_contacts is None:
        contacts_json = None
    else:
        # Merge: when the incoming list contains LinkedIn-sourced
        # entries (the dispatcher tags them with source="linkedin"),
        # replace any existing linkedin-sourced rows with the fresh
        # set, but keep every manually-added row. This means a user
        # who adds their own contacts won't lose them on the next
        # bulk research run, while LinkedIn data still gets refreshed.
        merged = _merge_people_contacts(app_id, people_contacts)
        try:
            contacts_json = json.dumps(merged, ensure_ascii=False)
        except (TypeError, ValueError):
            log.warning("Could not JSON-encode people_contacts; storing NULL")
            contacts_json = None

    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE applications
               SET job_posting_url = COALESCE(?, job_posting_url),
                   company_website = COALESCE(?, company_website),
                   company_summary = COALESCE(?, company_summary),
                   job_posting_text = COALESCE(?, job_posting_text),
                   people_contacts = COALESCE(?, people_contacts),
                   researched_at = ?
             WHERE id = ?
            """,
            (
                job_posting_url,
                company_website,
                company_summary,
                job_posting_text,
                contacts_json,
                datetime.now().isoformat(),
                app_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return True


def _merge_people_contacts(
    app_id: int, fresh: List[Dict[str, str]]
) -> List[Dict[str, str]]:
    """Merge a freshly-fetched contact list with what's already stored.

    The incoming list is expected to be from a LinkedIn enrichment
    pass (every entry should carry ``source: "linkedin"``). The merge
    rules are:

    * Rows currently tagged ``source: "manual"`` are preserved.
    * Rows currently tagged ``source: "linkedin"`` are *replaced* by
      the fresh data so renames / role changes / removals on
      LinkedIn flow through.
    * Untagged rows from old data (pre-source-field) are treated as
      manual and preserved -- safer than guessing.
    * If a manual row and a fresh LinkedIn row share the same
      profile_url, the manual one wins (the user may have edited the
      name to add a note like "ex-colleague").
    """
    existing_raw = _get_people_contacts_raw(app_id) or "[]"
    try:
        existing = json.loads(existing_raw)
    except (TypeError, ValueError):
        existing = []
    if not isinstance(existing, list):
        existing = []
    manual = [
        c for c in existing
        if isinstance(c, dict) and c.get("source") != "linkedin"
    ]
    manual_urls = {
        (c.get("profile_url") or "").strip()
        for c in manual
        if c.get("profile_url")
    }
    fresh_kept = [
        c for c in fresh
        if isinstance(c, dict)
        and (c.get("profile_url") or "").strip() not in manual_urls
    ]
    return manual + fresh_kept


def _get_people_contacts_raw(app_id: int) -> Optional[str]:
    """Read just the people_contacts JSON column for one app."""
    conn = get_connection()
    try:
        cur = conn.execute(
            "SELECT people_contacts FROM applications WHERE id = ?",
            (app_id,),
        )
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def replace_people_contacts(
    app_id: int, contacts: List[Dict[str, str]]
) -> None:
    """Overwrite the people_contacts column for one application.

    Used by the side panel's manual CRUD operations. Bypasses the
    merge logic in ``update_research`` because the caller is the user
    typing in the UI -- whatever they hand us is exactly what we
    store. ``researched_at`` is left alone so manual contact edits
    don't trigger the "needs research" gate to flip.
    """
    try:
        contacts_json = json.dumps(contacts, ensure_ascii=False)
    except (TypeError, ValueError):
        log.warning("Could not JSON-encode contacts; not writing")
        return
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE applications SET people_contacts = ? WHERE id = ?",
            (contacts_json, app_id),
        )
        conn.commit()
    finally:
        conn.close()


def update_research_manual(
    app_id: int,
    job_posting_url: Optional[str],
    company_website: Optional[str],
    company_summary: Optional[str],
    job_posting_text: Optional[str],
) -> None:
    """Save manually edited research fields.

    Unlike ``update_research``, this *always* writes -- even when the
    user has cleared every field. If they typed nothing on purpose,
    we honour that and stamp ``researched_at`` so they know when they
    last touched the data. Bypasses the all-empty no-op gate that
    automated research uses.
    """
    log.info("Manual research edit for app id=%d", app_id)
    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE applications
               SET job_posting_url = ?,
                   company_website = ?,
                   company_summary = ?,
                   job_posting_text = ?,
                   researched_at = ?
             WHERE id = ?
            """,
            (
                job_posting_url,
                company_website,
                company_summary,
                job_posting_text,
                datetime.now().isoformat(),
                app_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()
