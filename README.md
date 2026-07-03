<!-- Copyright (c) 2026 Brian Butte. All rights reserved. -->

# Job Application Tracker

A Windows 11 desktop tool for organising a job search. Scans folders of
CVs, cover letters, and fit assessments, parses company + job title
from the filenames, and gives you one place to track every application,
research the companies, and pull together expertise / talking-points
for cover letters.

## Tabs at a glance

- **Applications** — every CV / cover letter / fit assessment as a
  single row, with a side panel for the selected application.
- **Expertise** — domain-specific competencies, titles, experience,
  projects, and tools you can highlight per cover letter.
- **Reputation** — flat list of reusable talking-point snippets.
- **Settings** — directories to scan, LLM provider/key for research,
  and debug logging controls.

## Applications

The main table has seven columns: **Rejected**, **Company**, **Job
Title**, **Date Created**, **CV**, **Cover Letter**, **Fit
Assessment**. Filter live by typing in the box above the table; tick
**Hide rejected** to drop rejected rows from the view.

Selecting a row opens a side panel on the right with four tabs:

- **Details** — read-only application/document data plus the **Rejected**
  checkbox.
- **Research** — Website, Job Posting URL, Company Summary, and the
  full captured Job Posting Text. All editable; an **Open** button
  next to each URL launches the browser, **Fetch from URL** re-scrapes
  the posting body, **Research now** runs the configured backend.
- **Notes** — free-form notes per application with automatic
  created/updated timestamps; Add / Edit / Delete with confirmation.
- **Timeline** — chronological interactions (Email, Phone Call,
  Interview, Offer, Other) with date/time and description.

A **Save / Cancel** footer at the bottom of the panel commits or
reverts your edits to the Rejected flag *and* the four Research-tab
fields together. Switching to a different application with unsaved
edits prompts Save / Discard / Cancel. Notes and Timeline entries use
their own Add/Edit/Delete dialogs (each entry is transactional on its
own).

Double-click a CV / Cover Letter / Fit Assessment cell in the table to
open the file in Word. Double-click the **Rejected** column to toggle
that flag without going through the side panel. Rejected rows render
in italic grey across all columns.

## Expertise

The Expertise tab manages **domains** — bodies of background you might
draw on for cover letters. Each domain has a name and a list of
sections (e.g. CORE COMPETENCIES, TITLES, EXPERIENCE, PROJECTS, TOOLS),
each containing one or more entries.

Two ways to populate a domain:

1. **Import** a `Domain - <name>.docx` file. The parser treats every
   ALL-CAPS paragraph as a section heading and the lines under it as
   entries. Re-importing the same domain refreshes the content while
   preserving any highlights you made on entries that haven't changed.
2. **Add manually**. Create an empty domain, then `+ Section` and
   `+ Entry` your way through.

Tick the checkbox next to any entry to highlight it (yellow
background). **Copy Highlights** drops the formatted highlights to the
clipboard, ready to paste into a cover letter or AI prompt.

Editing: every section has Edit-Heading and Delete-Section buttons;
every entry has Edit and ✕ buttons. Domains can be renamed or deleted
(deletion confirms first).

## Reputation

A flat pool of one-liner snippets for cover letters or AI prompts.
Import a flat `.docx` (e.g. a TALKING POINTS file — the first paragraph
is recognised as a title and skipped) or click **Add Snippet…** to
type one in. Each snippet has a checkbox to highlight it; **Copy
Highlights** dumps every highlighted snippet to the clipboard. Re-imports
deduplicate by exact text match.

## Research

There are two backends.

**Web scraping (default).** No API keys, no setup. Uses DuckDuckGo for
search, Wikipedia REST for company summaries, falls back to meta tags
on the company site. The job-posting search is biased toward the
canonical job boards — LinkedIn (`/jobs/view/`), Greenhouse, Indeed,
Lever, Ashby, SmartRecruiters, Workday — with the company's own
careers site as a backup. The captured posting body is cleaned of
nav/footer/script and shown as plain text.

**LLM (opt-in).** Configure in Settings → Research source. Tick the
"Use an LLM" checkbox, pick a provider/model (Anthropic Claude or
OpenAI GPT), paste your API key, and click **Test Connection**. From
that point on, both the bulk **Research Companies** button and the
side-panel **Research now** button route through the LLM. The LLM
prompt asks for postings on the canonical boards and demands strict
JSON output; values it isn't confident about come back as null. If the
LLM call fails for any reason, the tool transparently falls back to
the scrape backend so you always get a result.

The bulk and per-application research status lines name the active
backend (e.g. *"Researching 3 of 12 via Claude Opus 4.7: Acme Corp"*)
so you always know which path is running.

## Installation

Requires **Python 3.10 or later** on Windows 11.

### Option A — automated (recommended)

Double-click `install.bat`. It checks for Python, creates a virtual
environment, installs dependencies, runs a smoke test of the GUI, and
launches the app. Re-run it any time afterwards to start the app
again. See `install.md` for the full diagnostic flow and
troubleshooting (the installer detects OneDrive paths, broken venvs,
and missing C++ runtimes).

### Option B — manual

```powershell
git clone <this folder> job_tracker
cd job_tracker
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

For a silent launcher that doesn't keep a console window around, use
`pythonw.exe main.py` instead.

## Filename conventions for scanned documents

The tool is case-insensitive and tolerates an optional initial /
"Doe" prefix on CVs and cover letters.

| Document type             | Pattern                                                       | Example                                                  |
| ------------------------- | ------------------------------------------------------------- | -------------------------------------------------------- |
| CV                        | `[Initial] Doe CV - {Job Title} - {Company}.docx`           | `J Doe CV - Senior Engineer - Acme Corp.docx`          |
| CV (no initial)           | `Doe CV - {Job Title} - {Company}.docx`                     | `Doe CV - Senior Engineer - Acme Corp.docx`            |
| Cover Letter              | `[Initial] Doe Cover Letter - {Job Title} - {Company}.docx` | `J Doe Cover Letter - Senior Engineer - Acme Corp.docx`|
| Cover Letter (short form) | `[Initial] Doe CL - {Job Title} - {Company}.docx`           | `J Doe CL - Senior Engineer - Acme Corp.docx`          |
| Fit Assessment            | `Fit Assessment - {Job Title} - {Company}.docx`               | `Fit Assessment - Senior Engineer - Acme Corp.docx`      |
| Fit Assessment (no title) | `Fit Assessment - {Company}.docx`                             | `Fit Assessment - Acme Corp.docx`                        |

Files whose names don't match any of these patterns are skipped (and
remembered as "unrecognised" so they aren't re-checked on every scan).
Documents that share the same **company** + **job title** are merged
into one application row.

For Expertise documents, use `Domain - <name>.docx`. For Reputation,
any flat `.docx` works.

## Daily workflow

1. Save a new CV / cover letter / fit assessment using the naming
   convention above into one of your scanned folders.
2. **Scan Directories** on the Applications tab — the new file appears.
3. **Research now** on the side panel for the new application — pulls
   in website / posting / summary. (Or **Research Companies** in the
   toolbar to research everything new in one shot.)
4. Edit the Research fields if anything looks wrong, click **Save**.
5. Add **Notes** and **Timeline** entries as you talk to the company.
6. When drafting the cover letter: Expertise → tick the relevant
   competencies / projects → **Copy Highlights** → paste into your
   editor or AI prompt of choice. Same with Reputation snippets.

## Where data is stored

```
%LOCALAPPDATA%\JobTracker\tracker.db          all application data
%LOCALAPPDATA%\JobTracker\debug.log           current run's debug log
%LOCALAPPDATA%\JobTracker\debug.log.previous  prior run's log
%LOCALAPPDATA%\JobTracker\STARTUP_ERROR.txt   only present after a crash
%LOCALAPPDATA%\JobTracker\last_started.txt    Python startup breadcrumb
```

(Typically under `C:\Users\<you>\AppData\Local\JobTracker\`.) Delete
`tracker.db` to start over. The database also stores your LLM API key
when configured — keep it private.

## Debug logging

The application writes a detailed log of every operation to `debug.log`.
If anything misbehaves, that file is the first place to look:

- **App fails to launch** → check `STARTUP_ERROR.txt` for the Python
  traceback. The installer also runs a pre-flight import test and
  smoke test, so most installation problems surface in the install
  console rather than in the app itself.
- **Verbose logging** is toggled in Settings → Debugging. The
  **Clear All** button on the Applications toolbar appears only when
  verbose logging is on; it wipes every application/note/timeline
  entry and the scanned-files cache (your configured directories
  and settings are preserved).
- **Open Debug Log** / **Open Log Folder** buttons in Settings.
- Each launch rotates the previous log to `debug.log.previous`.

## Project layout

```
job_tracker/
├── main.py                 # entry point + startup instrumentation
├── logger.py               # logging setup + crash tombstone
├── db.py                   # SQLite schema + CRUD
├── scanner.py              # filename parsing + directory walk
├── researcher.py           # DuckDuckGo + Wikipedia + meta-tag scraping
├── llm_researcher.py       # Anthropic / OpenAI providers
├── research_dispatch.py    # picks LLM or scrape backend
├── domains.py              # Domain expertise parsing + CRUD
├── reputation.py           # Reputation snippet parsing + CRUD
├── models.py               # QAbstractTableModel for Applications
├── side_panel.py           # ApplicationDetailPanel (Details/Research/Notes/Timeline)
├── expertise_tab.py        # Expertise tab UI
├── reputation_tab.py       # Reputation tab UI
├── main_window.py          # MainWindow + ApplicationsTab + SettingsTab + workers
├── install.bat             # Windows installer / launcher
├── reset.bat               # wipe venv + logs to start over
├── diagnose.bat            # write a diagnostic dump for bug reports
├── install.md              # installer documentation + troubleshooting
├── requirements.txt
└── README.md               # this file
```

---

_Copyright &copy; 2026 Brian Butte. All rights reserved._
