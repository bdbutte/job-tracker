# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Compose tab.

Builds a single markdown file the user can paste into an LLM. Has three
sections:

* A free-form prompt that the user writes once and saves between
  sessions.
* A list of Expertise domains, each with a checkbox; the highlighted
  entries from every selected domain are included in the output.
* A list of Reputation snippets, each with a checkbox; the selected
  ones go into the output.

The Generate MD button opens a Save-As dialog and writes a structured
markdown file with the prompt, selected expertise highlights, and
selected snippets.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Set

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog,
                               QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QSplitter,
                               QToolButton, QVBoxLayout, QWidget)

import db
import domains
import logger
import reputation
import resumes

log = logger.get_logger("compose")


# ============================================================
# Settings keys
# ============================================================

# These live in the existing settings table (see db.set_setting /
# db.get_setting). They're scoped with a "compose_" prefix so they
# don't collide with anything else.
PROMPT_KEY = "compose_prompt"          # legacy single-prompt setting; kept for migration only
ACTIVE_PROMPT_KEY = "compose_active_prompt_id"
DOMAINS_KEY = "compose_domains"
SNIPPETS_KEY = "compose_snippets"
ACCOMPLISHMENTS_KEY = "compose_accomplishments"
VOLUNTEERS_KEY = "compose_volunteers"
RESUME_KEY = "compose_resume_id"
OUTPUT_DIR_KEY = "compose_output_dir"

DEFAULT_PROMPT = (
    "I'm applying for a job. Below is the prompt context, my relevant "
    "expertise highlights, and reusable talking points. Please draft a "
    "concise, specific cover letter that uses the highlights naturally "
    "and matches the tone of the talking points."
)


# ============================================================
# Helpers
# ============================================================

def _load_id_set(key: str) -> Set[int]:
    raw = db.get_setting(key, "")
    if not raw:
        return set()
    try:
        data = json.loads(raw)
        return {int(x) for x in data}
    except (ValueError, TypeError):
        log.warning("Could not parse %s setting: %r", key, raw)
        return set()


def _save_id_set(key: str, ids: Set[int]) -> None:
    db.set_setting(key, json.dumps(sorted(ids)))


# ============================================================
# Background worker for title/company extraction
# ============================================================

class _ExtractTitleCompanyWorker(QObject):
    """Runs the LLM extraction on a worker thread.

    Emits :attr:`finished` with the parsed dict on success, or
    :attr:`failed` with a string error message on any exception.
    Keeps the UI responsive while the network call is in flight.
    """

    finished = Signal(dict)
    failed = Signal(str)

    def __init__(self, provider, api_key, model, description, url):
        super().__init__()
        self._provider = provider
        self._api_key = api_key
        self._model = model
        self._description = description
        self._url = url

    def run(self) -> None:
        try:
            import llm_researcher
            payload = llm_researcher.extract_title_and_company(
                self._provider,
                self._api_key,
                self._model,
                self._description,
                self._url,
            )
            self.finished.emit(payload)
        except Exception as exc:
            log.exception("extract_title_and_company worker failed")
            self.failed.emit(str(exc))


# ============================================================
# Prompt-edit dialog
# ============================================================

class _ComposePromptDialog(QDialog):
    """Add or edit one entry in the Compose prompt library.

    Two fields: short Name (for the list display) and Body (the
    actual prompt text that gets folded into the markdown). Save
    rejects empty values via the parent _on_accept handler; Cancel
    (mapped to "Clear" in the user-facing button row) discards.
    """

    def __init__(self, parent=None, name: str = "", body: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Edit Compose Prompt" if name else "Add Compose Prompt")
        self.resize(560, 420)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.name_edit = QLineEdit(name)
        self.name_edit.setPlaceholderText("e.g. Cover letter, Fit assessment")
        form.addRow("Name:", self.name_edit)
        layout.addLayout(form)

        layout.addWidget(QLabel("Prompt body:"))
        self.body_edit = QPlainTextEdit()
        self.body_edit.setPlainText(body)
        self.body_edit.setPlaceholderText(
            "Describe what you want the model to produce. This is the "
            "text that gets placed at the top of the generated "
            "markdown, before the job description and other context."
        )
        layout.addWidget(self.body_edit, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_accept(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(
                self, "Name required",
                "Please enter a name so you can find this prompt later.",
            )
            return
        if not self.body_edit.toPlainText().strip():
            QMessageBox.warning(
                self, "Body required",
                "Please enter the prompt body.",
            )
            return
        self.accept()

    def values(self) -> tuple:
        return (
            self.name_edit.text().strip(),
            self.body_edit.toPlainText().rstrip(),
        )


# ============================================================
# Tab
# ============================================================

class ComposeTab(QWidget):
    """Top-level Compose tab."""

    # Emitted when Generate MD creates (or merges into) an application
    # row, with that row's id. The MainWindow connects this to refresh
    # the Applications table and select the new row.
    applicationCreated = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        log.debug("Constructing ComposeTab")

        # Track selections in memory so we can write them back to
        # settings when the user clicks Save.
        self._domain_checks: dict[int, QCheckBox] = {}
        self._snippet_checks: dict[int, QCheckBox] = {}
        self._accomplishment_checks: dict[int, QCheckBox] = {}
        self._volunteer_checks: dict[int, QCheckBox] = {}
        self._dirty = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        # --- Toolbar --------------------------------------------------
        toolbar = QHBoxLayout()
        self.save_btn = QPushButton("Save")
        self.save_btn.setToolTip(
            "Save the prompt and current selections so they're "
            "restored next time you open this tab."
        )
        self.save_btn.clicked.connect(self._save_state)
        toolbar.addWidget(self.save_btn)

        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setToolTip(
            "Reset the prompt to the default and uncheck every domain "
            "and snippet."
        )
        self.clear_btn.clicked.connect(self._clear_state)
        toolbar.addWidget(self.clear_btn)

        toolbar.addStretch(1)

        self.generate_btn = QPushButton("Generate MD")
        self.generate_btn.setToolTip(
            "Write a markdown file containing the prompt, selected "
            "expertise highlights, and selected snippets."
        )
        self.generate_btn.setDefault(True)
        self.generate_btn.clicked.connect(self._generate_md)
        toolbar.addWidget(self.generate_btn)

        outer.addLayout(toolbar)

        self.dirty_label = QLabel("")
        self.dirty_label.setStyleSheet("color: #b00020;")
        outer.addWidget(self.dirty_label)

        # --- Splitter: prompt on top, selection panes below ----------
        splitter = QSplitter(Qt.Vertical)
        outer.addWidget(splitter, 1)

        # Prompt picker -- a library of named prompts the user can
        # save, edit, and switch between. Replaces the older single-
        # text-area design; the currently-selected row is what gets
        # folded into the generated MD.
        prompt_box = QWidget()
        prompt_layout = QVBoxLayout(prompt_box)
        prompt_layout.setContentsMargins(0, 0, 0, 4)
        prompt_layout.addWidget(QLabel("<b>Prompt</b>"))
        prompt_layout.addWidget(QLabel(
            "<i>Pick a saved prompt below -- its body gets pasted at "
            "the top of the generated markdown. Use the buttons to "
            "add, edit, or delete prompts.</i>"
        ))

        self.prompts_list = QListWidget()
        self.prompts_list.setMinimumHeight(80)
        self.prompts_list.itemSelectionChanged.connect(
            self._on_prompt_selected
        )
        self.prompts_list.itemDoubleClicked.connect(
            lambda _i: self._edit_prompt()
        )
        prompt_layout.addWidget(self.prompts_list, 1)

        prompt_btns = QHBoxLayout()
        self.prompt_add_btn = QPushButton("Add…")
        self.prompt_add_btn.clicked.connect(self._add_prompt)
        prompt_btns.addWidget(self.prompt_add_btn)
        self.prompt_edit_btn = QPushButton("Edit…")
        self.prompt_edit_btn.clicked.connect(self._edit_prompt)
        prompt_btns.addWidget(self.prompt_edit_btn)
        self.prompt_delete_btn = QPushButton("Delete")
        self.prompt_delete_btn.setProperty("destructive", True)
        self.prompt_delete_btn.clicked.connect(self._delete_prompt)
        prompt_btns.addWidget(self.prompt_delete_btn)
        prompt_btns.addStretch(1)
        prompt_layout.addLayout(prompt_btns)

        # Read-only preview of whichever prompt is currently selected.
        # Lets the user verify what's about to be folded into the MD
        # without opening the editor dialog.
        prompt_layout.addWidget(QLabel("<b>Selected prompt body</b>"))
        self.prompt_preview = QPlainTextEdit()
        self.prompt_preview.setReadOnly(True)
        self.prompt_preview.setPlaceholderText(
            "Select a prompt above to preview its body."
        )
        self.prompt_preview.setMinimumHeight(100)
        prompt_layout.addWidget(self.prompt_preview, 1)

        # --- Job posting URL + description ---------------------------------
        # The user pastes a JD here before applying. On Generate MD
        # we (a) include it in the markdown after the prompt, and
        # (b) decipher the title and company so we can later match
        # the staged record to a freshly-scanned application row.
        jd_label = QLabel("<b>Job Posting</b>")
        prompt_layout.addWidget(jd_label)
        prompt_layout.addWidget(QLabel(
            "<i>Paste the URL and the description from the posting. "
            "Both go into the generated markdown so the model has "
            "the context. Click <b>Extract</b> to ask the LLM for "
            "the job title and company name.</i>"
        ))

        jd_url_row = QHBoxLayout()
        jd_url_row.setContentsMargins(0, 0, 0, 0)
        jd_url_row.addWidget(QLabel("URL:"))
        self.jd_url_edit = QLineEdit()
        self.jd_url_edit.setPlaceholderText(
            "https://www.linkedin.com/jobs/view/… (optional)"
        )
        self.jd_url_edit.textChanged.connect(self._on_dirty)
        jd_url_row.addWidget(self.jd_url_edit, 1)
        prompt_layout.addLayout(jd_url_row)

        self.jd_desc_edit = QPlainTextEdit()
        self.jd_desc_edit.setPlaceholderText(
            "Paste the job description body here…"
        )
        self.jd_desc_edit.setMinimumHeight(120)
        self.jd_desc_edit.textChanged.connect(self._on_dirty)
        prompt_layout.addWidget(self.jd_desc_edit, 1)

        # Job title and company. The user can type these directly --
        # useful when the description doesn't contain them clearly,
        # or when Extract runs and gets one of them wrong. Extract
        # populates these same fields, so the result of the LLM call
        # is always editable rather than hidden state.
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(QLabel("Job Title:"))
        self.jd_title_edit = QLineEdit()
        self.jd_title_edit.setPlaceholderText("e.g. Senior Engineer")
        self.jd_title_edit.textChanged.connect(self._on_dirty)
        title_row.addWidget(self.jd_title_edit, 1)
        title_row.addSpacing(8)
        title_row.addWidget(QLabel("Company:"))
        self.jd_company_edit = QLineEdit()
        self.jd_company_edit.setPlaceholderText("e.g. Acme Corp")
        self.jd_company_edit.textChanged.connect(self._on_dirty)
        title_row.addWidget(self.jd_company_edit, 1)
        prompt_layout.addLayout(title_row)

        jd_action_row = QHBoxLayout()
        jd_action_row.setContentsMargins(0, 0, 0, 0)
        # Result/status line for the extraction call. With the title
        # and company visible above as editable fields, this line is
        # mostly used to surface error messages and "thinking…"
        # states; the actual values are read from the edits.
        self.jd_extract_status = QLabel("")
        self.jd_extract_status.setStyleSheet("color: #6b7280;")
        self.jd_extract_status.setWordWrap(True)
        jd_action_row.addWidget(self.jd_extract_status, 1)
        self.jd_extract_btn = QPushButton("Extract Title && Company")
        self.jd_extract_btn.setToolTip(
            "Use the LLM (configured in Settings) to read the URL and "
            "description and fill the Job Title and Company fields."
        )
        self.jd_extract_btn.clicked.connect(self._extract_title_and_company)
        jd_action_row.addWidget(self.jd_extract_btn)
        prompt_layout.addLayout(jd_action_row)

        # Resume picker. The list is rebuilt every time refresh()
        # runs (so a resume added on the Resume tab shows up here
        # after switching back). Item data carries the resume id;
        # index 0 is the "(none)" sentinel and stores -1.
        resume_row = QHBoxLayout()
        resume_row.setContentsMargins(0, 6, 0, 0)
        resume_label = QLabel("Resume:")
        resume_label.setToolTip(
            "Optional. The chosen resume's content is appended to "
            "the markdown under a ## Resume heading."
        )
        resume_row.addWidget(resume_label)
        self.resume_combo = QComboBox()
        self.resume_combo.setToolTip(resume_label.toolTip())
        # currentIndexChanged fires for both user and programmatic
        # changes. We block signals during programmatic setup to
        # avoid spurious dirty marks.
        self.resume_combo.currentIndexChanged.connect(self._on_dirty)
        resume_row.addWidget(self.resume_combo, 1)
        prompt_layout.addLayout(resume_row)

        splitter.addWidget(prompt_box)

        # Selection: domains + snippets, side by side
        selection = QSplitter(Qt.Horizontal)
        splitter.addWidget(selection)

        # Domains pane
        domains_pane = QWidget()
        dl = QVBoxLayout(domains_pane)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(QLabel("<b>Expertise — domains to include</b>"))
        dl.addWidget(QLabel(
            "<i>For each selected domain, every highlighted entry is "
            "included in the output. Toggle highlights on the "
            "Expertise tab.</i>"
        ))
        domains_buttons = QHBoxLayout()
        self.domains_all_btn = QToolButton()
        self.domains_all_btn.setText("All")
        self.domains_all_btn.clicked.connect(
            lambda: self._set_all_domains(True)
        )
        domains_buttons.addWidget(self.domains_all_btn)
        self.domains_none_btn = QToolButton()
        self.domains_none_btn.setText("None")
        self.domains_none_btn.clicked.connect(
            lambda: self._set_all_domains(False)
        )
        domains_buttons.addWidget(self.domains_none_btn)
        domains_buttons.addStretch(1)
        dl.addLayout(domains_buttons)

        self.domains_scroll = QScrollArea()
        self.domains_scroll.setWidgetResizable(True)
        self.domains_scroll.setFrameShape(QFrame.StyledPanel)
        self._domains_inner = QWidget()
        self._domains_layout = QVBoxLayout(self._domains_inner)
        self._domains_layout.setContentsMargins(8, 4, 8, 4)
        self._domains_layout.setSpacing(2)
        self._domains_layout.addStretch(1)
        self.domains_scroll.setWidget(self._domains_inner)
        dl.addWidget(self.domains_scroll, 1)

        selection.addWidget(domains_pane)

        # Snippets pane
        snippets_pane = QWidget()
        sl = QVBoxLayout(snippets_pane)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(QLabel("<b>Reputation — snippets to include</b>"))
        sl.addWidget(QLabel(
            "<i>Tick each snippet you want copied into the output.</i>"
        ))
        snippets_buttons = QHBoxLayout()
        self.snippets_all_btn = QToolButton()
        self.snippets_all_btn.setText("All")
        self.snippets_all_btn.clicked.connect(
            lambda: self._set_all_snippets(True)
        )
        snippets_buttons.addWidget(self.snippets_all_btn)
        self.snippets_none_btn = QToolButton()
        self.snippets_none_btn.setText("None")
        self.snippets_none_btn.clicked.connect(
            lambda: self._set_all_snippets(False)
        )
        snippets_buttons.addWidget(self.snippets_none_btn)
        # A filter to make finding snippets in a long list easier.
        self.snippets_filter = QLineEdit()
        self.snippets_filter.setPlaceholderText("Filter…")
        self.snippets_filter.textChanged.connect(self._apply_snippet_filter)
        snippets_buttons.addWidget(self.snippets_filter, 1)
        sl.addLayout(snippets_buttons)

        self.snippets_scroll = QScrollArea()
        self.snippets_scroll.setWidgetResizable(True)
        self.snippets_scroll.setFrameShape(QFrame.StyledPanel)
        self._snippets_inner = QWidget()
        self._snippets_layout = QVBoxLayout(self._snippets_inner)
        self._snippets_layout.setContentsMargins(8, 4, 8, 4)
        self._snippets_layout.setSpacing(2)
        self._snippets_layout.addStretch(1)
        self.snippets_scroll.setWidget(self._snippets_inner)
        sl.addWidget(self.snippets_scroll, 1)

        selection.addWidget(snippets_pane)

        # Community pane: Accomplishments + Volunteer Positions stacked
        # vertically. The two share one pane in the selection splitter
        # rather than getting their own slots, because they're closely
        # related and would crowd the splitter individually.
        community_pane = QWidget()
        cl = QVBoxLayout(community_pane)
        cl.setContentsMargins(4, 0, 0, 0)
        cl.addWidget(QLabel("<b>Community</b>"))
        cl.addWidget(QLabel(
            "<i>Tick items to fold them into the generated markdown. "
            "Manage the lists on the Community tab.</i>"
        ))

        # Accomplishments
        cl.addWidget(QLabel("<b>Accomplishments</b>"))
        accomp_scroll = QScrollArea()
        accomp_scroll.setWidgetResizable(True)
        accomp_scroll.setFrameShape(QFrame.StyledPanel)
        self._accomplishments_container = QWidget()
        accomp_layout = QVBoxLayout(self._accomplishments_container)
        accomp_layout.setContentsMargins(8, 4, 8, 4)
        accomp_layout.setSpacing(2)
        accomp_layout.addStretch(1)
        accomp_scroll.setWidget(self._accomplishments_container)
        cl.addWidget(accomp_scroll, 1)

        # Volunteer positions
        cl.addWidget(QLabel("<b>Volunteer positions</b>"))
        volunteer_scroll = QScrollArea()
        volunteer_scroll.setWidgetResizable(True)
        volunteer_scroll.setFrameShape(QFrame.StyledPanel)
        self._volunteers_container = QWidget()
        volunteer_layout = QVBoxLayout(self._volunteers_container)
        volunteer_layout.setContentsMargins(8, 4, 8, 4)
        volunteer_layout.setSpacing(2)
        volunteer_layout.addStretch(1)
        volunteer_scroll.setWidget(self._volunteers_container)
        cl.addWidget(volunteer_scroll, 1)

        selection.addWidget(community_pane)
        selection.setStretchFactor(0, 1)
        selection.setStretchFactor(1, 1)
        selection.setStretchFactor(2, 1)

        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)

        self.refresh()

    # -----------------------------------------------------------------
    #  External
    # -----------------------------------------------------------------

    def refresh(self) -> None:
        """Reload domains, snippets, and resumes from the database.

        Preserves any in-memory selections that still exist after the
        reload. Settings are loaded only on the very first call.
        """
        first_run = not self._domain_checks and not self._snippet_checks

        # Load saved state on the first refresh, otherwise keep what
        # the user has done in this session.
        if first_run:
            domain_ids = _load_id_set(DOMAINS_KEY)
            snippet_ids = _load_id_set(SNIPPETS_KEY)
            try:
                resume_id = int(db.get_setting(RESUME_KEY, "") or "-1")
            except ValueError:
                resume_id = -1
        else:
            domain_ids = self._selected_domain_ids()
            snippet_ids = self._selected_snippet_ids()
            resume_id = self._selected_resume_id()

        # The prompt picker reloads on every refresh -- it's cheap
        # and we want adds/edits made elsewhere (a future feature)
        # to show up immediately.
        self._reload_prompts()
        # Community checkbox lists are similarly cheap and live on
        # both first-load and every refresh.
        accomp_ids = _load_id_set(ACCOMPLISHMENTS_KEY) if first_run \
            else self._selected_community_ids("accomplishments")
        volunteer_ids = _load_id_set(VOLUNTEERS_KEY) if first_run \
            else self._selected_community_ids("volunteer_positions")

        self._rebuild_domains(domain_ids)
        self._rebuild_snippets(snippet_ids)
        self._rebuild_resume_combo(resume_id)
        self._rebuild_community("accomplishments", accomp_ids)
        self._rebuild_community("volunteer_positions", volunteer_ids)
        self._set_dirty(False)

    # -----------------------------------------------------------------
    #  Prompt library
    # -----------------------------------------------------------------

    def _reload_prompts(self) -> None:
        """Repopulate the prompt list and restore the active selection.

        The active prompt id is stored in settings so the choice
        survives a restart. After re-populating we re-select that
        id; if it doesn't exist anymore (deleted elsewhere), we
        clear the selection and let the user pick.
        """
        try:
            saved_id = int(db.get_setting(ACTIVE_PROMPT_KEY, "") or "")
        except ValueError:
            saved_id = None
        # If we're already showing the list and the user has clicked
        # a row this session, respect that selection rather than
        # snapping back to the saved one.
        current_id = self._selected_prompt_id()
        target_id = current_id if current_id is not None else saved_id

        self.prompts_list.blockSignals(True)
        try:
            self.prompts_list.clear()
            selected_row = -1
            for i, p in enumerate(db.list_compose_prompts()):
                item = QListWidgetItem(p["name"])
                item.setData(Qt.UserRole, p["id"])
                # Tooltip shows a snippet of the body so the user can
                # disambiguate similarly-named prompts at a glance.
                preview = (p["body"] or "")[:200]
                item.setToolTip(preview)
                self.prompts_list.addItem(item)
                if target_id is not None and p["id"] == target_id:
                    selected_row = i
            if selected_row >= 0:
                self.prompts_list.setCurrentRow(selected_row)
        finally:
            self.prompts_list.blockSignals(False)
        self._on_prompt_selected()  # populate preview

    def _selected_prompt_id(self) -> Optional[int]:
        item = self.prompts_list.currentItem()
        return None if item is None else item.data(Qt.UserRole)

    def _on_prompt_selected(self) -> None:
        pid = self._selected_prompt_id()
        if pid is None:
            self.prompt_preview.clear()
        else:
            row = db.get_compose_prompt(pid)
            self.prompt_preview.setPlainText((row or {}).get("body") or "")
        # Selection change counts as "dirty" since the next save would
        # persist a different active-id.
        self._set_dirty(True)

    def _add_prompt(self) -> None:
        dlg = _ComposePromptDialog(self)
        if dlg.exec() == QDialog.Accepted:
            name, body = dlg.values()
            try:
                new_id = db.add_compose_prompt(name, body)
            except Exception as exc:
                log.exception("Could not add compose prompt")
                QMessageBox.critical(self, "Could Not Save", str(exc))
                return
            # Persist the new id immediately so refresh restores it.
            db.set_setting(ACTIVE_PROMPT_KEY, str(new_id))
            self._reload_prompts()

    def _edit_prompt(self) -> None:
        pid = self._selected_prompt_id()
        if pid is None:
            return
        row = db.get_compose_prompt(pid)
        if not row:
            return
        dlg = _ComposePromptDialog(
            self, name=row.get("name") or "", body=row.get("body") or ""
        )
        if dlg.exec() == QDialog.Accepted:
            name, body = dlg.values()
            try:
                db.update_compose_prompt(pid, name, body)
            except Exception as exc:
                log.exception("Could not update compose prompt")
                QMessageBox.critical(self, "Could Not Save", str(exc))
                return
            self._reload_prompts()

    def _delete_prompt(self) -> None:
        pid = self._selected_prompt_id()
        if pid is None:
            return
        row = db.get_compose_prompt(pid)
        name = (row or {}).get("name") or "this prompt"
        if QMessageBox.question(
            self, "Delete Prompt",
            f"Delete the compose prompt “{name}”?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        db.delete_compose_prompt(pid)
        self._reload_prompts()

    # -----------------------------------------------------------------
    #  Community selections
    # -----------------------------------------------------------------

    def _rebuild_community(
        self, table: str, selected_ids: Set[int]
    ) -> None:
        """Rebuild one of the two Community checkbox lists.

        ``table`` is "accomplishments" or "volunteer_positions" and
        selects which dict-of-checkboxes attribute we populate.
        """
        if table == "accomplishments":
            checks = self._accomplishment_checks
            container = self._accomplishments_container
        else:
            checks = self._volunteer_checks
            container = self._volunteers_container

        # Tear down existing widgets so a renamed item or a deleted
        # one disappears, then rebuild from scratch. The trailing
        # stretch added at construction time is *also* removed -- we
        # re-add it at the end so checkboxes stay top-aligned.
        layout = container.layout()
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            # Spacer items have no widget; takeAt already detached the
            # item so we just drop it on the floor.
        checks.clear()

        items = db.list_community_items(table)
        if not items:
            empty = QLabel(
                "<i>No items yet. Add some on the Community tab.</i>"
            )
            empty.setStyleSheet("color: #888;")
            layout.addWidget(empty)
            layout.addStretch(1)
            return

        for item in items:
            cb = QCheckBox(item["title"])
            cb.setToolTip((item["description"] or "")[:200])
            if item["id"] in selected_ids:
                cb.setChecked(True)
            cb.toggled.connect(self._on_dirty)
            checks[item["id"]] = cb
            layout.addWidget(cb)
        layout.addStretch(1)

    def _selected_community_ids(self, table: str) -> Set[int]:
        checks = (self._accomplishment_checks
                  if table == "accomplishments"
                  else self._volunteer_checks)
        return {cid for cid, cb in checks.items() if cb.isChecked()}

    # -----------------------------------------------------------------
    #  Building lists
    # -----------------------------------------------------------------

    def _rebuild_resume_combo(self, selected_id: int) -> None:
        """Repopulate the resume dropdown with the current resume list.

        ``selected_id`` is restored if it still exists; otherwise we
        fall back to the "(none)" sentinel rather than silently
        picking some other resume.
        """
        self.resume_combo.blockSignals(True)
        try:
            self.resume_combo.clear()
            # Index 0 is always "(none)"; data is -1 so int() round-trip
            # is unambiguous.
            self.resume_combo.addItem("(none)", -1)
            current_index = 0
            for r in resumes.list_resumes():
                label = f"{r['name']}  [{r['source_format']}]"
                self.resume_combo.addItem(label, int(r["id"]))
                if r["id"] == selected_id:
                    current_index = self.resume_combo.count() - 1
            self.resume_combo.setCurrentIndex(current_index)
        finally:
            self.resume_combo.blockSignals(False)

    def _selected_resume_id(self) -> int:
        """Return the currently-chosen resume id, or -1 for none."""
        data = self.resume_combo.currentData()
        try:
            return int(data) if data is not None else -1
        except (TypeError, ValueError):
            return -1

    def _rebuild_domains(self, selected_ids: Set[int]) -> None:
        # Clear existing rows, keep the trailing stretch.
        while self._domains_layout.count() > 1:
            item = self._domains_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._domain_checks.clear()

        all_domains = domains.list_domains()
        if not all_domains:
            empty = QLabel(
                "<i>No domains yet. Import or add some on the "
                "Expertise tab.</i>"
            )
            empty.setStyleSheet("color: #888; padding: 8px;")
            empty.setWordWrap(True)
            self._domains_layout.insertWidget(
                self._domains_layout.count() - 1, empty
            )
            return

        for d in all_domains:
            domain_id = d["id"]
            # Count highlights so the user knows whether a domain will
            # contribute anything to the output.
            highlight_count = self._highlight_count_for_domain(domain_id)
            label = d["name"]
            if highlight_count == 0:
                label += "  (no highlighted entries)"
            else:
                label += f"  ({highlight_count} highlighted)"
            cb = QCheckBox(label)
            cb.setChecked(domain_id in selected_ids)
            cb.toggled.connect(self._on_dirty)
            self._domain_checks[domain_id] = cb
            self._domains_layout.insertWidget(
                self._domains_layout.count() - 1, cb
            )

    def _highlight_count_for_domain(self, domain_id: int) -> int:
        sections = domains.get_sections(domain_id)
        return sum(
            1 for s in sections for e in s["entries"] if e["highlighted"]
        )

    def _rebuild_snippets(self, selected_ids: Set[int]) -> None:
        while self._snippets_layout.count() > 1:
            item = self._snippets_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._snippet_checks.clear()

        all_snippets = reputation.list_snippets()
        if not all_snippets:
            empty = QLabel(
                "<i>No snippets yet. Import or add some on the "
                "Reputation tab.</i>"
            )
            empty.setStyleSheet("color: #888; padding: 8px;")
            empty.setWordWrap(True)
            self._snippets_layout.insertWidget(
                self._snippets_layout.count() - 1, empty
            )
            return

        for s in all_snippets:
            snippet_id = s["id"]
            cb = QCheckBox(s["content"])
            cb.setChecked(snippet_id in selected_ids)
            cb.setToolTip(s["content"])
            # Snippets can be long; allow the checkbox label to wrap by
            # forcing the widget to expand horizontally.
            cb.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            cb.toggled.connect(self._on_dirty)
            self._snippet_checks[snippet_id] = cb
            self._snippets_layout.insertWidget(
                self._snippets_layout.count() - 1, cb
            )

        self._apply_snippet_filter(self.snippets_filter.text())

    def _apply_snippet_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for cb in self._snippet_checks.values():
            if not needle or needle in cb.text().lower():
                cb.show()
            else:
                cb.hide()

    # -----------------------------------------------------------------
    #  Selection helpers
    # -----------------------------------------------------------------

    def _selected_domain_ids(self) -> Set[int]:
        return {did for did, cb in self._domain_checks.items() if cb.isChecked()}

    def _selected_snippet_ids(self) -> Set[int]:
        return {sid for sid, cb in self._snippet_checks.items() if cb.isChecked()}

    def _set_all_domains(self, value: bool) -> None:
        for cb in self._domain_checks.values():
            cb.blockSignals(True)
            cb.setChecked(value)
            cb.blockSignals(False)
        self._on_dirty()

    def _set_all_snippets(self, value: bool) -> None:
        # Only affect visible (filtered) snippets so the All/None button
        # respects whatever the user has narrowed down to.
        for cb in self._snippet_checks.values():
            if cb.isVisible():
                cb.blockSignals(True)
                cb.setChecked(value)
                cb.blockSignals(False)
        self._on_dirty()

    # -----------------------------------------------------------------
    #  Dirty state
    # -----------------------------------------------------------------

    def _on_dirty(self, *_args) -> None:
        self._set_dirty(True)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty
        self.dirty_label.setText("Unsaved changes" if dirty else "")

    # -----------------------------------------------------------------
    #  Save / Clear
    # -----------------------------------------------------------------

    def _save_state(self) -> None:
        active_pid = self._selected_prompt_id()
        db.set_setting(ACTIVE_PROMPT_KEY, str(active_pid) if active_pid else "")
        _save_id_set(DOMAINS_KEY, self._selected_domain_ids())
        _save_id_set(SNIPPETS_KEY, self._selected_snippet_ids())
        _save_id_set(ACCOMPLISHMENTS_KEY,
                     self._selected_community_ids("accomplishments"))
        _save_id_set(VOLUNTEERS_KEY,
                     self._selected_community_ids("volunteer_positions"))
        # Resume id stored as a single int rather than a JSON list.
        # -1 means "(none)" -- we still persist that so a deliberate
        # de-selection is honored on restart.
        db.set_setting(RESUME_KEY, str(self._selected_resume_id()))
        log.info(
            "Compose state saved: prompt_id=%s, %d domains, %d snippets, "
            "%d accomplishments, %d volunteer, resume_id=%d",
            active_pid,
            len(self._selected_domain_ids()),
            len(self._selected_snippet_ids()),
            len(self._selected_community_ids("accomplishments")),
            len(self._selected_community_ids("volunteer_positions")),
            self._selected_resume_id(),
        )
        self._set_dirty(False)

    def _clear_state(self) -> None:
        # Two-step confirmation because clearing is mildly destructive
        # (the user might have selections they care about).
        if QMessageBox.question(
            self, "Clear Compose",
            "Deselect the active prompt, uncheck every domain, "
            "snippet, accomplishment, and volunteer position, and "
            "clear the resume selection?\n\n"
            "Click Save afterwards to make the reset persistent. "
            "The prompt library itself is left alone -- use the "
            "Delete button next to a prompt to remove it.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        # Deselect the prompt without deleting the underlying entry.
        self.prompts_list.blockSignals(True)
        try:
            self.prompts_list.setCurrentRow(-1)
            self.prompts_list.clearSelection()
        finally:
            self.prompts_list.blockSignals(False)
        self.prompt_preview.clear()
        for cb in self._domain_checks.values():
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)
        for cb in self._snippet_checks.values():
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)
        for cb in self._accomplishment_checks.values():
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)
        for cb in self._volunteer_checks.values():
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)
        self.resume_combo.blockSignals(True)
        try:
            self.resume_combo.setCurrentIndex(0)  # "(none)"
        finally:
            self.resume_combo.blockSignals(False)
        self._set_dirty(True)

    # -----------------------------------------------------------------
    #  Title / company extraction
    # -----------------------------------------------------------------

    def _extract_title_and_company(self) -> None:
        """Ask the configured LLM for the job title and company.

        The call runs on a worker thread so the UI stays responsive
        (the LLM round-trip can be 5+ seconds, especially with
        web_search-enabled Anthropic models). Result lands in
        ``_on_extract_finished`` / ``_on_extract_failed``.
        """
        url = self.jd_url_edit.text().strip()
        desc = self.jd_desc_edit.toPlainText().strip()
        if not url and not desc:
            QMessageBox.information(
                self, "Nothing to Extract",
                "Paste a URL or job description first.",
            )
            return

        import research_dispatch
        creds = research_dispatch.get_llm_credentials_for("extract")
        if not creds:
            QMessageBox.warning(
                self, "LLM Not Configured for Extract",
                "Title/company extraction needs an LLM key assigned to "
                "the 'Extract title & company' use case. Open Settings → "
                "Use Cases and pick a key, then try again.",
            )
            return

        # Disable the button while a call is in flight so the user
        # can't queue up a stack of identical extractions.
        self.jd_extract_btn.setEnabled(False)
        self.jd_extract_status.setText(
            f"<i>Asking {creds['name']}…</i>"
        )

        worker = _ExtractTitleCompanyWorker(
            creds["provider"], creds["api_key"], creds["model"], desc, url
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_extract_finished)
        worker.failed.connect(self._on_extract_failed)
        # Tear-down: when worker emits either finished or failed, both
        # the worker and the thread go away. We hold thread/worker
        # refs on self to keep them alive while running.
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._extract_thread = thread
        self._extract_worker = worker
        thread.start()

    def _on_extract_finished(self, payload: dict) -> None:
        self.jd_extract_btn.setEnabled(True)
        title = (payload.get("job_title") or "").strip()
        company = (payload.get("company") or "").strip()
        # Populate the visible fields with whatever the LLM returned.
        # Only overwrite when the LLM came back with non-empty -- if
        # extraction couldn't determine a value, keep whatever the
        # user already typed (or just leave the field empty).
        if title:
            self.jd_title_edit.setText(title)
        if company:
            self.jd_company_edit.setText(company)
        if title and company:
            self.jd_extract_status.setText(
                f"<i>Filled Title and Company. Edit if needed.</i>"
            )
        elif title:
            self.jd_extract_status.setText(
                f"<i>Filled Title. Company unclear -- enter it manually.</i>"
            )
        elif company:
            self.jd_extract_status.setText(
                f"<i>Filled Company. Title unclear -- enter it manually.</i>"
            )
        else:
            self.jd_extract_status.setText(
                "<i>Could not determine title or company. "
                "Please fill them in manually.</i>"
            )

    def _on_extract_failed(self, msg: str) -> None:
        self.jd_extract_btn.setEnabled(True)
        self.jd_extract_status.setText(
            f"<span style='color:#b00020;'>Extraction failed: "
            f"{msg[:200]}</span>"
        )

    # -----------------------------------------------------------------
    #  Generate MD
    # -----------------------------------------------------------------

    def _suggest_filename(self, jd_title: str, jd_company: str) -> str:
        """Pick a default filename for the generated markdown.

        Mirrors the CV / Cover Letter / Fit Assessment convention the
        scanner recognises -- ``<prefix> Prompt - <title> - <company>``
        with title first, company second. The "J Doe Prompt" prefix
        is a placeholder name stem; the scanner matches any leading
        words, so this only affects the default filename, not whether
        files are recognised later.

        Falls back gracefully when one or both fields are blank:
            both:        ``J Doe Prompt - <title> - <company>.md``
            company:     ``J Doe Prompt - <company>.md``
            title:       ``J Doe Prompt - <title>.md``
            neither:     ``J Doe Prompt.md``

        The caller still sanitises the filename for illegal characters
        (Windows: ``< > : " / \\ | ? *`` plus control chars) so we
        don't need to do that here.

        Note: this does not escape literal " - " inside title or
        company. The scanner's regex would misparse such names, but
        this is a pre-existing limitation of the CV/CL/FA convention;
        replicating that behaviour keeps the prompt file's name
        consistent with however the user names everything else.
        """
        title = (jd_title or "").strip()
        company = (jd_company or "").strip()
        if title and company:
            return f"J Doe Prompt - {title} - {company}.md"
        if company:
            return f"J Doe Prompt - {company}.md"
        if title:
            return f"J Doe Prompt - {title}.md"
        return "J Doe Prompt.md"

    def _generate_md(self) -> None:
        # The prompt body comes from the currently-selected library
        # entry. If nothing's selected, the prompt section just won't
        # appear in the output -- this still allows the user to
        # generate an MD with only JD + domains + snippets.
        pid = self._selected_prompt_id()
        if pid is not None:
            row = db.get_compose_prompt(pid)
            prompt = (row.get("body") if row else "") or ""
        else:
            prompt = ""
        prompt = prompt.strip()
        jd_url = self.jd_url_edit.text().strip()
        jd_desc = self.jd_desc_edit.toPlainText().strip()
        jd_title = self.jd_title_edit.text().strip()
        jd_company = self.jd_company_edit.text().strip()
        domain_ids = self._selected_domain_ids()
        snippet_ids = self._selected_snippet_ids()
        accomplishment_ids = self._selected_community_ids("accomplishments")
        volunteer_ids = self._selected_community_ids("volunteer_positions")
        resume_id = self._selected_resume_id()

        if (not prompt and not jd_url and not jd_desc
                and not jd_title and not jd_company
                and not domain_ids and not snippet_ids
                and not accomplishment_ids and not volunteer_ids
                and resume_id < 0):
            QMessageBox.information(
                self, "Nothing to Generate",
                "Nothing is selected to fold into the markdown. "
                "Pick a prompt, paste a JD, or check some content.",
            )
            return

        # Persist the current selections (prompt, domains, snippets,
        # community items, resume) before doing any heavy work. The
        # user clicked Generate so the form is in a meaningful state
        # they likely want carried forward to the next session. This
        # is in addition to the explicit Save button -- now they can
        # treat Save as optional rather than required.
        try:
            self._save_state()
        except Exception:
            # Don't block generation if persistence fails; the file
            # write below is the user's actual goal.
            log.exception("Auto-save of Compose state failed")

        md = self._build_markdown(
            prompt, domain_ids, snippet_ids, resume_id,
            jd_url=jd_url, jd_desc=jd_desc,
            jd_title=jd_title, jd_company=jd_company,
            accomplishment_ids=accomplishment_ids,
            volunteer_ids=volunteer_ids,
        )

        # Suggested filename mirrors the CV / Cover Letter / Fit
        # Assessment convention recognised by the scanner -- title
        # first, then company. When either is missing we degrade
        # gracefully (Fit Assessment-style "Prompt - <company>",
        # the bare "J Doe Prompt" when neither is set).
        default_name = self._suggest_filename(jd_title, jd_company)
        # If the user configured a default output directory in
        # Settings, pre-fill the dialog with that path. Otherwise Qt
        # picks its own default (typically the last-used folder).
        configured_dir = (db.get_setting(OUTPUT_DIR_KEY, "") or "").strip()
        if configured_dir and os.path.isdir(configured_dir):
            initial_path = os.path.join(configured_dir, default_name)
        else:
            initial_path = default_name
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Markdown", initial_path, "Markdown (*.md)"
        )
        if not path:
            return

        # Sanitize only the filename component; leave the directory
        # path alone so the OS-native separators (\ on Windows, / on
        # POSIX) don't get rewritten into underscores. Windows is the
        # strictest of the OSes we support, so we apply its rule:
        # < > : " / \ | ? * are illegal in filenames, plus ASCII
        # control characters (0-31). Each illegal byte gets replaced
        # with an underscore. We don't try to handle reserved device
        # names (CON, PRN, etc.) or trailing-space/dot: those are
        # rare enough that a clear OSError is acceptable.
        out = Path(path)
        original_name = out.name
        sanitized_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", original_name)
        if sanitized_name != original_name:
            log.info(
                "Sanitised filename: %r -> %r", original_name, sanitized_name
            )
            out = out.with_name(sanitized_name)

        # Make sure we end in .md even if the user typed something else.
        if out.suffix.lower() != ".md":
            out = out.with_suffix(".md")
        try:
            out.write_text(md, encoding="utf-8")
        except OSError as exc:
            log.exception("Could not write markdown file")
            QMessageBox.critical(
                self, "Write Failed",
                f"Could not write the file:\n\n{out}\n\n{exc}",
            )
            return
        log.info("Wrote markdown file: %s (%d bytes)", out, len(md))

        # Decide what to do with the JD content:
        #
        #   * If both Job Title and Company are populated, create (or
        #     find) the application row right now and attach the URL
        #     and JD body as research data. The user sees the new
        #     row in the Applications table immediately; a future
        #     scan of CV / cover letter / fit assessment files for
        #     the same company+title will merge into this row via
        #     case-insensitive matching in db.upsert_document.
        #
        #   * If title or company is missing, fall back to the older
        #     pending_research staging mechanism. The row sits there
        #     until a scan produces a matching application; the user
        #     then gets prompted to attach.
        #
        #   * If there's no JD content at all, do nothing -- this was
        #     a generic prompt-only generation.
        jd_title = self.jd_title_edit.text().strip()
        jd_company = self.jd_company_edit.text().strip()
        created_app_id: Optional[int] = None
        # Create (or merge into) an application whenever we have a
        # title and company -- a JD URL/description is NOT required.
        # Pressing Generate MD is the moment the user decides "this is
        # an application I'm working on," so that press should capture
        # the application and stamp its creation time, even for a
        # prompt-only / expertise-only generation with no posting
        # pasted in.
        if jd_title and jd_company:
            try:
                created_app_id = db.create_or_get_application(
                    company=jd_company, job_title=jd_title,
                )
                # Only write research fields when there's actually JD
                # content to store. update_research is non-overwriting
                # (COALESCE on every field), so re-running Generate MD
                # on the same job won't blow away anything the user has
                # typed into the Research panel since the last run.
                if jd_url or jd_desc:
                    db.update_research(
                        created_app_id,
                        jd_url or None,
                        None,                    # no website to set
                        None,                    # no summary
                        jd_desc or None,
                        people_contacts=None,
                    )
                # Capture the creation timestamp as *now* -- the moment
                # Generate MD was pressed -- if it isn't already set.
                # This makes the button press the canonical creation
                # time, so a later directory scan that finds a
                # CV/cover-letter with an older file timestamp doesn't
                # backdate the row. The helper is a no-op when the
                # override is already set, so re-running Generate MD on
                # the same row keeps the original press time.
                db.set_date_created_override_if_unset(
                    created_app_id, datetime.now().isoformat()
                )
                log.info(
                    "Created/merged application id=%d for %s — %s "
                    "(JD: %d chars, url=%r)",
                    created_app_id, jd_company, jd_title,
                    len(jd_desc or ""), jd_url,
                )
                # Tell the MainWindow to refresh -- the new row should
                # be visible in the Applications table right away.
                self.applicationCreated.emit(created_app_id)
            except Exception:
                log.exception(
                    "Could not create application from Compose; "
                    "falling back to pending_research"
                )
                created_app_id = None
        if (jd_url or jd_desc) and created_app_id is None:
            # Either title/company were missing, or the direct-create
            # path threw. Stage to pending_research so a future scan
            # can prompt the user to attach the JD.
            try:
                pending_id = db.add_pending_research(
                    company=jd_company or None,
                    job_title=jd_title or None,
                    job_posting_url=jd_url or None,
                    job_posting_text=jd_desc or None,
                )
                log.info(
                    "Staged pending_research id=%d (title=%r, company=%r)",
                    pending_id, jd_title, jd_company,
                )
            except Exception:
                log.exception("Could not stage pending_research")

        # Tailor the success dialog to what we actually did, so the
        # user can tell whether an Applications row was created vs.
        # JD staged for later.
        if created_app_id is not None:
            QMessageBox.information(
                self, "Generated",
                f"Wrote {len(md):,} characters to:\n\n{out}\n\n"
                f"Added <b>{jd_company}</b> — <b>{jd_title}</b> to "
                f"the Applications list. CV and cover-letter files "
                f"with matching names will be merged into this row "
                f"on the next Scan.",
            )
        else:
            QMessageBox.information(
                self, "Generated",
                f"Wrote {len(md):,} characters to:\n\n{out}",
            )

        # Clear the JD fields after a successful save -- the user is
        # done with this job description and the next one they paste
        # should start fresh. Leave the prompt and other selections
        # alone, since those are usually reused across applications.
        if jd_url or jd_desc or jd_title or jd_company:
            for w in (self.jd_url_edit, self.jd_desc_edit,
                      self.jd_title_edit, self.jd_company_edit):
                w.blockSignals(True)
            try:
                self.jd_url_edit.clear()
                self.jd_desc_edit.clear()
                self.jd_title_edit.clear()
                self.jd_company_edit.clear()
                self.jd_extract_status.setText("")
            finally:
                for w in (self.jd_url_edit, self.jd_desc_edit,
                          self.jd_title_edit, self.jd_company_edit):
                    w.blockSignals(False)

    def _build_markdown(
        self,
        prompt: str,
        domain_ids: Set[int],
        snippet_ids: Set[int],
        resume_id: int = -1,
        jd_url: str = "",
        jd_desc: str = "",
        jd_title: str = "",
        jd_company: str = "",
        accomplishment_ids: Optional[Set[int]] = None,
        volunteer_ids: Optional[Set[int]] = None,
    ) -> str:
        """Produce the markdown body. Pure function -- easy to unit-test.

        ``resume_id`` of -1 means "no resume selected"; otherwise the
        resume's content is appended under a ``## Resume`` heading.

        ``jd_url`` and ``jd_desc`` are the Compose-tab Job Posting
        fields; when either is non-empty (or when ``jd_title`` /
        ``jd_company`` are set), a ``## Job Description`` section is
        inserted between the prompt and the Expertise block.

        Inside that section we render Company and Job Title as bolded
        lines just above the description body so the model knows what
        role the JD is for, even when the pasted body doesn't repeat
        them. The URL still appears as an italic source line if
        provided.

        The output is deliberately unbranded -- no "generated by"
        line, no app name, no timestamp. The user pastes this into
        chat windows / cover-letter drafts and doesn't want the tool
        identified.
        """
        parts: List[str] = []

        if prompt:
            parts.append("## Prompt")
            parts.append("")
            parts.append(prompt)
            parts.append("")

        # Job description goes after the prompt and before the
        # Expertise section so the model has the target context
        # before it gets to "here are the candidate's strengths."
        if jd_url or jd_desc or jd_title or jd_company:
            parts.append("## Job Description")
            parts.append("")
            # Company / Job Title as a small header block. These come
            # from the dedicated Compose fields, which the user may
            # have typed by hand or filled via the Extract button.
            # Putting them just above the body keeps the "what role is
            # this?" answer in the model's first few tokens of the
            # section.
            if jd_company:
                parts.append(f"**Company:** {jd_company}")
            if jd_title:
                parts.append(f"**Job Title:** {jd_title}")
            if jd_company or jd_title:
                parts.append("")
            if jd_url:
                parts.append(f"_Source: {jd_url}_")
                parts.append("")
            if jd_desc:
                parts.append(jd_desc.strip())
                parts.append("")

        # Domain selection semantics: an explicit set of checked
        # domains includes just those; an *empty* set is treated as
        # "all domains" rather than "no domains". This mirrors the
        # within-domain rule (no highlights = include everything) one
        # level up: not narrowing the selection means you want the
        # whole thing, not nothing. The user can still get "no
        # expertise at all" by leaving the entire Expertise area
        # unbuilt -- i.e. there simply are no domains -- but once
        # domains exist, the section always contributes.
        all_domains = domains.list_domains()
        if domain_ids:
            effective_domain_ids = set(domain_ids)
        else:
            effective_domain_ids = {d["id"] for d in all_domains}

        if effective_domain_ids and all_domains:
            parts.append("## Expertise")
            parts.append("")
            for d in all_domains:
                if d["id"] not in effective_domain_ids:
                    continue
                sections = domains.get_sections(d["id"])
                if not sections:
                    continue

                # Include behavior:
                #   * If the user has highlighted any entries in this
                #     domain, include only the highlighted ones (curated
                #     export -- the original intent of the highlight
                #     feature).
                #   * Otherwise the user just checked the domain box
                #     without curating, so include every entry. Silently
                #     dropping the whole domain when nothing is
                #     highlighted is the bug we're fixing.
                domain_has_highlights = any(
                    e["highlighted"]
                    for s in sections
                    for e in s["entries"]
                )

                # Filter sections to those that have at least one entry
                # we'll actually print (under whichever rule applies).
                if domain_has_highlights:
                    visible_sections = [
                        s for s in sections
                        if any(e["highlighted"] for e in s["entries"])
                    ]
                else:
                    visible_sections = [
                        s for s in sections if s["entries"]
                    ]
                if not visible_sections:
                    continue

                # Prefix the domain title so it's unambiguous in the
                # prompt -- the user can write "use the Expertise: AI
                # bullets" and there's no risk of the model confusing
                # the heading with a section title elsewhere.
                parts.append(f"### Expertise: {d['name']}")
                parts.append("")
                for s in visible_sections:
                    parts.append(f"#### {s['heading']}")
                    parts.append("")
                    for e in s["entries"]:
                        if domain_has_highlights and not e["highlighted"]:
                            continue
                        parts.append(f"- {e['content']}")
                    parts.append("")

        if snippet_ids:
            parts.append("## Reputation talking points")
            parts.append("")
            # Pull current text from the DB so renames are reflected.
            for s in reputation.list_snippets():
                if s["id"] in snippet_ids:
                    parts.append(f"- {s['content']}")
            parts.append("")

        # Community: accomplishments + volunteer positions, each as
        # their own subsection so the model can treat them distinctly.
        # We pull fresh from the DB so renames / edits on the Community
        # tab are reflected without needing a Compose-tab refresh.
        a_ids = accomplishment_ids or set()
        v_ids = volunteer_ids or set()
        if a_ids or v_ids:
            parts.append("## Community")
            parts.append("")
            if a_ids:
                parts.append("### Accomplishments")
                parts.append("")
                for a in db.list_community_items("accomplishments"):
                    if a["id"] in a_ids:
                        parts.append(f"**{a['title']}**")
                        parts.append("")
                        parts.append(a["description"].strip())
                        parts.append("")
            if v_ids:
                parts.append("### Volunteer positions")
                parts.append("")
                for v in db.list_community_items("volunteer_positions"):
                    if v["id"] in v_ids:
                        parts.append(f"**{v['title']}**")
                        parts.append("")
                        parts.append(v["description"].strip())
                        parts.append("")

        # Resume goes last so it doesn't push the prompt and selected
        # highlights below the fold when the user pastes the file
        # into a chat window. Pulled fresh from the DB so any edits
        # made on the Resume tab are reflected.
        if resume_id and resume_id > 0:
            r = resumes.get_resume(resume_id)
            if r and (r.get("content") or "").strip():
                parts.append(f"## Resume — {r['name']}")
                parts.append("")
                parts.append(r["content"].strip())
                parts.append("")

        # Single trailing newline, no double-blank tail.
        return "\n".join(parts).rstrip() + "\n"
