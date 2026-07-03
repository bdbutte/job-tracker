# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Side panel that shows the full detail for a selected application.

The panel is broken into three sections:

* **Details** -- read-only summary of the application's stored fields,
  plus a "Rejected" checkbox the user can toggle.
* **Notes** -- free-form notes with automatic created/updated timestamps;
  each note can be edited or deleted.
* **Timeline** -- chronologically ordered interactions (Email, Phone Call,
  Interview, Offer, Other) with a date/time and a description.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Dict, Optional

from PySide6.QtCore import QDateTime, QObject, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox,
                               QDateTimeEdit, QDialog, QDialogButtonBox,
                               QFormLayout, QFrame, QGridLayout, QHBoxLayout,
                               QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QSplitter,
                               QTabWidget, QToolButton, QVBoxLayout,
                               QWidget)

import db
import logger
import research_dispatch
import researcher
import scanner

log = logger.get_logger("side_panel")


# ============================================================
# Dialogs
# ============================================================

class _NoteDialog(QDialog):
    """Add or edit a note."""

    def __init__(self, parent=None, initial: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Note")
        self.resize(420, 240)
        layout = QVBoxLayout(self)
        self.editor = QPlainTextEdit()
        self.editor.setPlainText(initial)
        layout.addWidget(self.editor, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def text(self) -> str:
        return self.editor.toPlainText().strip()


class _InteractionDialog(QDialog):
    """Add or edit a timeline entry."""

    def __init__(
        self,
        parent=None,
        type_: str = "Email",
        when_iso: Optional[str] = None,
        description: str = "",
    ):
        super().__init__(parent)
        self.setWindowTitle("Interaction")
        self.resize(420, 260)
        layout = QFormLayout(self)

        self.type_combo = QComboBox()
        self.type_combo.addItems(db.INTERACTION_TYPES)
        if type_ in db.INTERACTION_TYPES:
            self.type_combo.setCurrentText(type_)
        layout.addRow("Type:", self.type_combo)

        self.when_edit = QDateTimeEdit()
        self.when_edit.setCalendarPopup(True)
        self.when_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        if when_iso:
            try:
                dt = QDateTime.fromString(when_iso, Qt.ISODate)
                if dt.isValid():
                    self.when_edit.setDateTime(dt)
                else:
                    self.when_edit.setDateTime(QDateTime.currentDateTime())
            except Exception:
                self.when_edit.setDateTime(QDateTime.currentDateTime())
        else:
            self.when_edit.setDateTime(QDateTime.currentDateTime())
        layout.addRow("When:", self.when_edit)

        self.desc_edit = QPlainTextEdit()
        self.desc_edit.setPlainText(description)
        self.desc_edit.setPlaceholderText("Optional description…")
        layout.addRow("Description:", self.desc_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def values(self):
        return (
            self.type_combo.currentText(),
            self.when_edit.dateTime().toString(Qt.ISODate),
            self.desc_edit.toPlainText().strip() or None,
        )


class _MessageDialog(QDialog):
    """Add or edit a pasted communication.

    Three fields: a date+time picker, a free-text "from" line, and a
    multi-line body. The "from" field is intentionally not validated
    as an email address -- users paste whatever the email client
    showed them, which is often a name plus a bracketed address.

    The body is required because a message with no body is just
    metadata clutter; an empty body is rejected on save.
    """

    def __init__(
        self,
        parent=None,
        sent_at_iso: Optional[str] = None,
        from_address: str = "",
        body: str = "",
    ):
        super().__init__(parent)
        self.setWindowTitle(
            "Edit Message" if body or from_address else "Add Message"
        )
        # Tall enough that pasted email bodies don't immediately need
        # scrolling; resizable so the user can grow it for long emails.
        self.resize(560, 420)
        layout = QFormLayout(self)

        self.when_edit = QDateTimeEdit()
        self.when_edit.setCalendarPopup(True)
        self.when_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        # Default to "now" when adding a new message; restore the
        # stored value when editing.
        if sent_at_iso:
            try:
                dt = QDateTime.fromString(sent_at_iso, Qt.ISODate)
                if dt.isValid():
                    self.when_edit.setDateTime(dt)
                else:
                    self.when_edit.setDateTime(QDateTime.currentDateTime())
            except Exception:
                self.when_edit.setDateTime(QDateTime.currentDateTime())
        else:
            self.when_edit.setDateTime(QDateTime.currentDateTime())
        layout.addRow("Sent:", self.when_edit)

        self.from_edit = QLineEdit(from_address)
        self.from_edit.setPlaceholderText(
            'e.g. "Jane Doe <jane@acme.com>" or "jane@acme.com"'
        )
        layout.addRow("From:", self.from_edit)

        self.body_edit = QPlainTextEdit()
        self.body_edit.setPlainText(body)
        self.body_edit.setPlaceholderText(
            "Paste the message body here…"
        )
        # Body should dominate the dialog -- it's almost always the
        # field the user is most interested in.
        layout.addRow("Body:", self.body_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _on_accept(self) -> None:
        # Body is required -- a message without a body is just noise.
        # "From" is technically optional (a draft you started but
        # didn't send has no from), but we encourage filling it.
        if not self.body_edit.toPlainText().strip():
            QMessageBox.warning(
                self, "Body required",
                "Please paste or type the message body before saving.",
            )
            return
        self.accept()

    def values(self):
        return (
            self.when_edit.dateTime().toString(Qt.ISODate),
            self.from_edit.text().strip(),
            self.body_edit.toPlainText().rstrip(),
        )


class _PersonDialog(QDialog):
    """Add or edit a "People you can reach out to" contact.

    Two text fields: name (required) and profile URL (optional but
    almost always wanted -- without it the row can't be opened in a
    browser). The dialog returns the dict on accept, ``None`` on
    cancel; classmethods :meth:`create` and :meth:`edit` are the
    callers' entry points so the calling code is one line each.
    """

    def __init__(self, parent=None, initial: Optional[dict] = None):
        super().__init__(parent)
        initial = initial or {}
        self.setWindowTitle(
            "Edit Contact" if initial.get("name") else "Add Contact"
        )
        self.resize(420, 130)
        layout = QVBoxLayout(self)

        # Two-column form: label / field.
        form_row1 = QHBoxLayout()
        form_row1.addWidget(QLabel("Name:"))
        self.name_edit = QLineEdit(initial.get("name") or "")
        self.name_edit.setPlaceholderText("Required")
        form_row1.addWidget(self.name_edit, 1)
        layout.addLayout(form_row1)

        form_row2 = QHBoxLayout()
        form_row2.addWidget(QLabel("Profile URL:"))
        self.url_edit = QLineEdit(initial.get("profile_url") or "")
        self.url_edit.setPlaceholderText(
            "https://www.linkedin.com/in/… (optional)"
        )
        form_row2.addWidget(self.url_edit, 1)
        layout.addLayout(form_row2)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_accept(self) -> None:
        # Bare-minimum validation: name is required, URL must look
        # vaguely URL-shaped if present. We don't aggressively
        # validate URLs (LinkedIn paths, raw domains, custom
        # schemes...) -- anything we reject here we just block the
        # user from saving, which is more annoying than helpful.
        if not self.name_edit.text().strip():
            QMessageBox.warning(
                self, "Name required",
                "Please enter a name for this contact.",
            )
            return
        url = self.url_edit.text().strip()
        if url and not (
            url.startswith("http://") or url.startswith("https://")
        ):
            # Helpful auto-fix: prepend https:// if the user pasted
            # a bare domain. They can cancel if they don't want it.
            if QMessageBox.question(
                self, "Add https:// ?",
                f"The URL doesn't start with http:// or https://. "
                f"Treat it as 'https://{url}'?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            ) == QMessageBox.Yes:
                self.url_edit.setText(f"https://{url}")
            else:
                return
        self.accept()

    def value(self) -> dict:
        return {
            "name": self.name_edit.text().strip(),
            "profile_url": self.url_edit.text().strip(),
            # User-typed records are tagged manual so the LinkedIn
            # merge logic doesn't replace them.
            "source": "manual",
        }

    @classmethod
    def create(cls, parent) -> Optional[dict]:
        dlg = cls(parent)
        if dlg.exec() == QDialog.Accepted:
            return dlg.value()
        return None

    @classmethod
    def edit(cls, parent, initial: dict) -> Optional[dict]:
        dlg = cls(parent, initial)
        if dlg.exec() == QDialog.Accepted:
            # Carry forward fields we don't expose in the dialog
            # (e.g. notes added in a future version) by starting
            # from the original.
            merged = dict(initial)
            merged.update(dlg.value())
            return merged
        return None


# ============================================================
# Worker
# ============================================================

class _SingleResearchWorker(QObject):
    """Researches one application's company on a worker thread."""

    finished = Signal(int, bool)  # (app_id, wrote_data)
    failed = Signal(str)

    def __init__(self, app_id: int, company: str, job_title: Optional[str]):
        super().__init__()
        self._app_id = app_id
        self._company = company
        self._job_title = job_title

    def run(self) -> None:
        try:
            log.info("Single-company research: app_id=%d company=%r",
                     self._app_id, self._company)
            # Fetch the JD from the row (if any) so the model can use
            # it to disambiguate the company and find the website.
            # Pulling from DB rather than passing into __init__ keeps
            # the worker construction site simple.
            row = db.get_application(self._app_id) or {}
            jd = row.get("job_posting_text")
            info = research_dispatch.research_company(
                self._company, self._job_title,
                job_description=jd,
            )
            wrote = db.update_research(
                self._app_id,
                info.get("job_posting_url"),
                info.get("company_website"),
                info.get("company_summary"),
                info.get("job_posting_text"),
                people_contacts=info.get("people_contacts"),
            )
            self.finished.emit(self._app_id, bool(wrote))
        except Exception as exc:
            log.exception("Single research failed")
            self.failed.emit(str(exc))


# ============================================================
# Side panel
# ============================================================

class ApplicationDetailPanel(QWidget):
    """Shows the full information for one selected application."""

    rejectedChanged = Signal(int, bool)   # (app_id, rejected)
    researchUpdated = Signal(int)         # app_id whose research changed

    def __init__(self, parent=None):
        super().__init__(parent)
        self._app_id: Optional[int] = None
        self._research_thread: Optional[QThread] = None
        self._research_worker: Optional[_SingleResearchWorker] = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # -- header (sits above the tab widget) -------------------------
        self.header_label = QLabel("<i>Select an application to see details.</i>")
        self.header_label.setWordWrap(True)
        # Slightly raised banner so the header reads as separate from
        # the tabs below. Colors come from styles.py palette.
        self.header_label.setStyleSheet(
            "QLabel {"
            " padding: 10px 12px;"
            " background-color: #f0f1f3;"
            " border-bottom: 1px solid #dcdcdc;"
            " color: #1f2937;"
            "}"
        )
        outer.addWidget(self.header_label)

        self.tabs = QTabWidget()
        # Object name lets the global stylesheet target this widget
        # specifically (#sideTabs in styles.py) -- distinct purple
        # treatment so the side panel's tab strip is visually
        # distinguishable from the main window's blue strip.
        self.tabs.setObjectName("sideTabs")
        outer.addWidget(self.tabs, 1)

        self._build_details_tab()
        self._build_offer_tab()
        self._build_research_tab()
        self._build_notes_tab()
        self._build_timeline_tab()
        self._build_messages_tab()

        # -- Footer with unified Save / Cancel --------------------------
        footer = QWidget()
        # IMPORTANT: setObjectName lets us scope the stylesheet
        # selector to *this widget only*. The previous code used a
        # bare ``QWidget { background: ... }`` selector, which Qt
        # treats as a type rule and cascades to children -- so the
        # Save and Cancel buttons inherited the gray background and
        # ended up with white text on gray (invisible). Scoping by
        # object name keeps the panel chrome neutral while letting
        # the buttons render with their normal stylesheet treatment.
        footer.setObjectName("sidePanelFooter")
        footer.setStyleSheet(
            "QWidget#sidePanelFooter {"
            " background: #f3f4f6;"
            " border-top: 1px solid #d1d5db;"
            "}"
        )
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(8, 6, 8, 6)
        self._dirty_indicator = QLabel("")
        self._dirty_indicator.setStyleSheet("color: #b00020;")
        footer_layout.addWidget(self._dirty_indicator, 1)
        self.cancel_panel_btn = QPushButton("Cancel")
        self.cancel_panel_btn.setToolTip(
            "Discard your unsaved edits to the Rejected flag and the "
            "Research tab fields, and reload the saved values."
        )
        self.cancel_panel_btn.clicked.connect(self._revert_panel)
        self.cancel_panel_btn.setEnabled(False)
        footer_layout.addWidget(self.cancel_panel_btn)
        self.save_panel_btn = QPushButton("Save")
        self.save_panel_btn.setToolTip(
            "Commit your edits to the Rejected flag and the Research tab."
        )
        self.save_panel_btn.setDefault(True)
        self.save_panel_btn.clicked.connect(self._save_panel)
        self.save_panel_btn.setEnabled(False)
        footer_layout.addWidget(self.save_panel_btn)
        outer.addWidget(footer)

        self.set_application(None)

    # -----------------------------------------------------------------
    #  Details
    # -----------------------------------------------------------------

    def _build_details_tab(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)

        page = QWidget()
        self._details_layout = QVBoxLayout(page)
        self._details_layout.setContentsMargins(10, 10, 10, 10)
        self._details_layout.setSpacing(8)

        self.interview_check = QCheckBox("Interview")
        self.interview_check.toggled.connect(self._on_rejected_toggled)
        self.rejected_check = QCheckBox("Rejected")
        self.rejected_check.toggled.connect(self._on_rejected_toggled)
        self.ghosted_check = QCheckBox("Ghosted")
        self.ghosted_check.toggled.connect(self._on_rejected_toggled)
        # All three checkboxes feed the same "dirty" handler -- they're
        # symmetric status-flag markers. Order matches the table's
        # left-to-right column order (Interview, then the terminal-no
        # flags Rejected and Ghosted). Same row so the user can see
        # them all at a glance.
        status_row = QHBoxLayout()
        status_row.addWidget(self.interview_check)
        status_row.addWidget(self.rejected_check)
        status_row.addWidget(self.ghosted_check)
        status_row.addStretch(1)
        self._details_layout.addLayout(status_row)

        # --- ATS platform selector -----------------------------------
        # A mutually-exclusive checkbox group: which applicant
        # tracking system the hiring firm used. Only one can be
        # active per company; selecting one clears any previous, and
        # clicking the active one again clears it entirely (so a
        # company can go back to "unknown"). We use checkboxes (not
        # radio buttons) per the requested UI, with single-selection
        # enforced manually in _on_ats_toggled -- a QButtonGroup in
        # exclusive mode would forbid unchecking the active box.
        ats_header = QLabel("<b>ATS platform</b>")
        self._details_layout.addWidget(ats_header)
        ats_hint = QLabel(
            "<i>Which applicant tracking system did the hiring firm "
            "use? Pick one, or click it again to clear.</i>"
        )
        ats_hint.setWordWrap(True)
        ats_hint.setStyleSheet("color: #6b7280;")
        self._details_layout.addWidget(ats_hint)

        # Build the checkbox grid. self._ats_checks maps platform key
        # -> QCheckBox. We lay them out in a two-column grid to keep
        # the panel compact.
        self._ats_checks: dict = {}
        ats_grid = QGridLayout()
        ats_grid.setHorizontalSpacing(16)
        ats_grid.setVerticalSpacing(2)
        entries = list(db.ATS_PLATFORMS) + [("other", "Other")]
        for i, (key, label) in enumerate(entries):
            cb = QCheckBox(label)
            cb.toggled.connect(
                lambda checked, k=key: self._on_ats_toggled(k, checked)
            )
            self._ats_checks[key] = cb
            ats_grid.addWidget(cb, i // 2, i % 2)
        self._details_layout.addLayout(ats_grid)

        # Free-text field shown only when "Other" is the active pick.
        self.ats_other_edit = QLineEdit()
        self.ats_other_edit.setPlaceholderText("Name the ATS platform…")
        self.ats_other_edit.textChanged.connect(self._on_offer_dirty)
        self.ats_other_edit.setVisible(False)
        self._details_layout.addWidget(self.ats_other_edit)

        # Guard flag: when we programmatically clear/set checkboxes in
        # the single-selection handler, we don't want the resulting
        # toggled() signals to re-enter the handler or spam the dirty
        # flag. _ats_syncing is True during those internal mutations.
        self._ats_syncing = False

        self._details_body = QLabel("")
        self._details_body.setWordWrap(True)
        self._details_body.setTextFormat(Qt.RichText)
        self._details_body.setTextInteractionFlags(
            Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse
        )
        self._details_body.linkActivated.connect(self._on_link_clicked)
        self._details_layout.addWidget(self._details_body)
        self._details_layout.addStretch(1)

        scroll.setWidget(page)
        self.tabs.addTab(scroll, "Details")

    def _on_link_clicked(self, url: str) -> None:
        # External (http/https) URLs short-circuit straight to the
        # OS; they aren't files we can relink.
        if not url.startswith("file://"):
            QDesktopServices.openUrl(QUrl(url))
            return

        local = url[len("file://"):]
        # Figure out which artifact column this link came from by
        # matching against the current row's three artifact paths.
        # The Details tab only renders file:// links for those three,
        # so the path will match exactly one of them.
        column = self._column_for_artifact_path(local)
        if column is None:
            # Not an artifact link (shouldn't happen given how the
            # HTML is generated, but be safe). Fall back to the
            # simple "open or warn" path.
            if not os.path.exists(local):
                QMessageBox.warning(
                    self, "File Not Found",
                    f"The file no longer exists at:\n\n{local}",
                )
                return
            QDesktopServices.openUrl(QUrl.fromLocalFile(local))
            return

        result = scanner.resolve_artifact_path(local)
        if result.status == "exists":
            QDesktopServices.openUrl(QUrl.fromLocalFile(result.path))
            return
        if result.status == "no_roots":
            QMessageBox.warning(
                self, "File Not Found",
                f"The file no longer exists at:\n\n{local}\n\n"
                "No scan directories are configured, so I can't "
                "search for it. Add a directory in Settings, then "
                "try again.",
            )
            return
        if result.status == "not_found":
            QMessageBox.warning(
                self, "File Not Found",
                f"The file no longer exists at:\n\n{local}\n\n"
                "I also searched all configured scan directories "
                "and couldn't find a file with that name. Re-scan "
                "the directories or move the file back.",
            )
            return
        # Recovered. Persist, refresh the panel, then open.
        if self._app_id is not None:
            try:
                db.relink_artifact(self._app_id, column, result.path)
            except Exception:
                log.exception(
                    "Could not persist relinked path for app id=%s",
                    self._app_id,
                )
            else:
                # Re-fetch and re-render so the link in the Details
                # tab points at the new location for subsequent
                # clicks. Notify upstream so the Applications table
                # also picks it up.
                fresh = db.get_application(self._app_id)
                if fresh:
                    self._render_details(fresh)
                self.researchUpdated.emit(self._app_id)
        if result.status == "ambiguous":
            QMessageBox.information(
                self, "Multiple Matches",
                f"The file moved away from:\n\n{local}\n\n"
                f"I found {len(result.all_hits)} files with that "
                f"name in your scan directories and picked the "
                f"first one:\n\n{result.path}\n\n"
                "Opening it now. If that's the wrong file, re-scan "
                "directories or move the right copy to a higher "
                "spot in the search order.",
            )
        else:
            log.info(
                "Relinked %s on app id=%s: %s -> %s",
                column, self._app_id, local, result.path,
            )
        QDesktopServices.openUrl(QUrl.fromLocalFile(result.path))

    def _column_for_artifact_path(self, path: str) -> Optional[str]:
        """Identify which artifact column produced the given path.

        The Details tab renders file:// links only for the three
        artifact columns, and a single application can't have the
        same file as both CV and Cover Letter (the scanner's
        filename parser puts each kind in its own slot). So an exact
        match against the current row's three paths uniquely
        identifies the column. Returns None when no match (defensive
        -- the caller falls back to a "no-relink" code path).
        """
        if self._app_id is None:
            return None
        app = db.get_application(self._app_id)
        if not app:
            return None
        for col in ("cv_path", "cover_letter_path", "fit_assessment_path"):
            if app.get(col) == path:
                return col
        return None

    def _render_details(self, app: dict) -> None:
        """Build the rich-text body of the Details tab.

        Research fields (website, posting URL, summary) live on a
        dedicated tab -- this view is just the application/document data.
        """

        def row(label: str, value: str) -> str:
            if not value:
                value = "<i>—</i>"
            return (
                f'<tr><td valign="top" style="padding:3px 10px 3px 0;">'
                f'<b>{label}</b></td><td valign="top" style="padding:3px 0;">'
                f'{value}</td></tr>'
            )

        def file_link(path: Optional[str]) -> str:
            if not path:
                return ""
            return f'<a href="file://{path}">{os.path.basename(path)}</a>'

        def fmt_date(value) -> str:
            if not value:
                return ""
            try:
                return datetime.fromisoformat(str(value)).strftime("%Y-%m-%d %H:%M")
            except Exception:
                return str(value)

        html = ['<table cellspacing="0" cellpadding="0">']
        html.append(row("Company", app.get("company") or ""))
        html.append(row("Job Title", app.get("job_title") or ""))
        html.append(row("Date Created", fmt_date(app.get("earliest_created"))))
        html.append(row("CV", file_link(app.get("cv_path"))))
        html.append(row("Cover Letter", file_link(app.get("cover_letter_path"))))
        html.append(row("Fit Assessment", file_link(app.get("fit_assessment_path"))))
        html.append("</table>")
        self._details_body.setText("".join(html))

    def _on_rejected_toggled(self, _checked: bool) -> None:
        # Don't write through immediately -- the unified Save button at
        # the bottom of the panel commits any edits.
        self._mark_dirty()

    # -----------------------------------------------------------------
    #  ATS platform selector
    # -----------------------------------------------------------------

    def _on_ats_toggled(self, key: str, checked: bool) -> None:
        """Enforce single-selection across the ATS checkboxes.

        When the user checks a box, uncheck every other one. When they
        uncheck the active box, the selection becomes empty (unknown).
        The ``_ats_syncing`` guard prevents the programmatic unchecks
        from re-entering this handler.
        """
        if self._ats_syncing:
            return
        self._ats_syncing = True
        try:
            if checked:
                # Uncheck all the others.
                for k, cb in self._ats_checks.items():
                    if k != key and cb.isChecked():
                        cb.setChecked(False)
            # Show/hide the Other free-text field based on whether
            # "other" is the active pick.
            self._update_ats_other_visibility()
        finally:
            self._ats_syncing = False
        self._mark_dirty()

    def _update_ats_other_visibility(self) -> None:
        other_active = self._ats_checks["other"].isChecked()
        self.ats_other_edit.setVisible(other_active)
        if not other_active:
            # Clear the text when Other isn't active so a stale name
            # doesn't get saved. Block signals so this doesn't spam
            # the dirty flag mid-sync.
            self.ats_other_edit.blockSignals(True)
            try:
                self.ats_other_edit.clear()
            finally:
                self.ats_other_edit.blockSignals(False)

    def _selected_ats(self) -> Optional[str]:
        """Return the active ATS platform key, or None if none checked."""
        for key, cb in self._ats_checks.items():
            if cb.isChecked():
                return key
        return None

    def _render_ats(self, app: dict) -> None:
        """Populate the ATS checkboxes + Other field from a DB row."""
        platform = app.get("ats_platform")
        other_text = app.get("ats_other_text") or ""
        self._ats_syncing = True
        try:
            for key, cb in self._ats_checks.items():
                cb.blockSignals(True)
                cb.setChecked(key == platform)
                cb.blockSignals(False)
            # Other text + visibility
            self.ats_other_edit.blockSignals(True)
            try:
                self.ats_other_edit.setText(
                    other_text if platform == "other" else ""
                )
            finally:
                self.ats_other_edit.blockSignals(False)
            self.ats_other_edit.setVisible(platform == "other")
        finally:
            self._ats_syncing = False

    # -----------------------------------------------------------------
    #  Offer
    # -----------------------------------------------------------------

    def _build_offer_tab(self) -> None:
        """Tab capturing whether an offer landed plus its details.

        Layout:
          [ ] Received offer
          Annual Salary:  [...........]
          Bonus:          [...........]
          Equity:         [...........]
          Vacation:       [...........]
          Benefits:       [...........]   (multi-line)
                          [...........]
                          [...........]

        All five detail fields are free-form text. The Received-offer
        checkbox drives the ``offered`` column independently of
        whether any detail field is filled -- so the user can record
        "got an offer but haven't typed in numbers yet" without
        leaving the boolean in an inconsistent state.
        """
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        # "Received offer" sits at the top so it's the first thing the
        # eye lands on. Same dirty-handler the other terminal-state
        # checks use.
        self.offered_check = QCheckBox("Received offer")
        self.offered_check.toggled.connect(self._on_rejected_toggled)
        v.addWidget(self.offered_check)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        # Single-line fields for the four numeric-ish dimensions.
        self.offer_salary_edit = QLineEdit()
        self.offer_salary_edit.setPlaceholderText(
            "e.g. $150,000 or $140k–$160k"
        )
        self.offer_salary_edit.textChanged.connect(self._on_offer_dirty)
        form.addRow("Annual Salary:", self.offer_salary_edit)

        self.offer_bonus_edit = QLineEdit()
        self.offer_bonus_edit.setPlaceholderText(
            "e.g. 15% target / $20k sign-on"
        )
        self.offer_bonus_edit.textChanged.connect(self._on_offer_dirty)
        form.addRow("Bonus:", self.offer_bonus_edit)

        self.offer_equity_edit = QLineEdit()
        self.offer_equity_edit.setPlaceholderText(
            "e.g. 5,000 RSUs / 0.1% / $100k over 4 yrs"
        )
        self.offer_equity_edit.textChanged.connect(self._on_offer_dirty)
        form.addRow("Equity:", self.offer_equity_edit)

        self.offer_vacation_edit = QLineEdit()
        self.offer_vacation_edit.setPlaceholderText(
            "e.g. 20 days PTO / unlimited"
        )
        self.offer_vacation_edit.textChanged.connect(self._on_offer_dirty)
        form.addRow("Vacation:", self.offer_vacation_edit)

        v.addLayout(form)

        # Benefits is the only multi-line field -- the user might
        # paste health-plan lists, 401k details, parental leave
        # specifics, etc.
        v.addWidget(QLabel("Benefits:"))
        self.offer_benefits_edit = QPlainTextEdit()
        self.offer_benefits_edit.setPlaceholderText(
            "Health/dental/vision, 401k match, parental leave, "
            "remote-work policy, training budget, etc."
        )
        self.offer_benefits_edit.textChanged.connect(self._on_offer_dirty)
        v.addWidget(self.offer_benefits_edit, 1)

        self.tabs.addTab(page, "Offer")

    def _on_offer_dirty(self) -> None:
        """Any change to an offer field marks the panel dirty."""
        self._mark_dirty()

    def _render_offer(self, app: Dict) -> None:
        """Populate the Offer tab from a DB row."""
        # Block signals while we mutate the widgets so the population
        # itself doesn't trip the dirty flag.
        widgets = (
            self.offered_check, self.offer_salary_edit,
            self.offer_bonus_edit, self.offer_equity_edit,
            self.offer_vacation_edit, self.offer_benefits_edit,
        )
        for w in widgets:
            w.blockSignals(True)
        try:
            self.offered_check.setChecked(bool(app.get("offered")))
            self.offer_salary_edit.setText(app.get("offer_salary") or "")
            self.offer_bonus_edit.setText(app.get("offer_bonus") or "")
            self.offer_equity_edit.setText(app.get("offer_equity") or "")
            self.offer_vacation_edit.setText(app.get("offer_vacation") or "")
            self.offer_benefits_edit.setPlainText(
                app.get("offer_benefits") or ""
            )
        finally:
            for w in widgets:
                w.blockSignals(False)

    # -----------------------------------------------------------------
    #  Research
    # -----------------------------------------------------------------

    def _build_research_tab(self) -> None:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        # ---- Top action row -------------------------------------------------
        action_row = QHBoxLayout()
        self.research_now_btn = QPushButton("Research now")
        self.research_now_btn.setToolTip(
            "Look up the company website, business summary, and "
            "job-posting URL. Replaces any existing research data."
        )
        self.research_now_btn.clicked.connect(self._research_now)
        action_row.addWidget(self.research_now_btn)

        action_row.addStretch(1)

        self.research_status = QLabel("")
        self.research_status.setStyleSheet("color: #6b7280;")
        action_row.addWidget(self.research_status)
        v.addLayout(action_row)

        # ---- Editable fields below ----------------------------------------
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 4, 0, 0)
        bl.setSpacing(10)

        # -- Website
        bl.addWidget(self._field_label("Website"))
        website_row = QHBoxLayout()
        self.website_edit = QLineEdit()
        self.website_edit.setPlaceholderText("https://example.com")
        self.website_edit.textChanged.connect(self._mark_dirty)
        # Double-click opens the URL. We use an event filter (rather
        # than subclassing QLineEdit) so single-click cursor placement
        # and other editing gestures continue to work normally. The
        # tooltip surfaces the gesture so users know it's there.
        self.website_edit.installEventFilter(self)
        self.website_edit.setToolTip(
            "Double-click to open in browser, or click Open."
        )
        website_row.addWidget(self.website_edit, 1)
        self.website_open_btn = QToolButton()
        self.website_open_btn.setText("Open")
        self.website_open_btn.clicked.connect(
            lambda: self._open_url(self.website_edit.text())
        )
        website_row.addWidget(self.website_open_btn)
        bl.addLayout(website_row)

        # -- Job posting URL
        bl.addWidget(self._field_label("Job Posting URL"))
        posting_row = QHBoxLayout()
        self.posting_url_edit = QLineEdit()
        self.posting_url_edit.setPlaceholderText("https://example.com/careers/123")
        self.posting_url_edit.textChanged.connect(self._mark_dirty)
        self.posting_url_edit.installEventFilter(self)
        self.posting_url_edit.setToolTip(
            "Double-click to open in browser, or click Open."
        )
        posting_row.addWidget(self.posting_url_edit, 1)
        self.posting_open_btn = QToolButton()
        self.posting_open_btn.setText("Open")
        self.posting_open_btn.clicked.connect(
            lambda: self._open_url(self.posting_url_edit.text())
        )
        posting_row.addWidget(self.posting_open_btn)
        bl.addLayout(posting_row)

        # -- Company summary
        bl.addWidget(self._field_label("Company Summary"))
        self.summary_edit = QPlainTextEdit()
        self.summary_edit.setPlaceholderText(
            "What the company does, founded year, key markets, etc. "
            "Editable -- paste anything you want here."
        )
        self.summary_edit.setMinimumHeight(100)
        self.summary_edit.textChanged.connect(self._mark_dirty)
        bl.addWidget(self.summary_edit)

        # -- Job posting text
        posting_text_header = QHBoxLayout()
        posting_text_header.addWidget(self._field_label("Job Posting Text"))
        posting_text_header.addStretch(1)
        self.fetch_text_btn = QToolButton()
        self.fetch_text_btn.setText("Fetch from URL")
        self.fetch_text_btn.setToolTip(
            "Re-fetch the body of the posting URL above"
        )
        self.fetch_text_btn.clicked.connect(self._fetch_posting_text)
        posting_text_header.addWidget(self.fetch_text_btn)
        bl.addLayout(posting_text_header)

        self.posting_text_edit = QPlainTextEdit()
        self.posting_text_edit.setPlaceholderText(
            "Captured automatically when you Research, or paste the "
            "posting body here yourself."
        )
        self.posting_text_edit.setMinimumHeight(180)
        self.posting_text_edit.textChanged.connect(self._mark_dirty)
        bl.addWidget(self.posting_text_edit, 1)

        # -- People you can reach out to (LinkedIn-only, read-only)
        # Only populated when (a) the job is on LinkedIn, (b) the
        # user pasted a li_at cookie in Settings, (c) the page actually
        # had the widget. So most postings will show "(none)".
        bl.addWidget(self._field_label("People You Can Reach Out To"))
        people_intro = QLabel(
            "<i>From LinkedIn (when an authenticated cookie is "
            "configured) plus any contacts you add manually. "
            "Double-click a row to open the profile, or use the "
            "buttons below.</i>"
        )
        people_intro.setStyleSheet("color: #888;")
        people_intro.setWordWrap(True)
        bl.addWidget(people_intro)

        # Editable list of contacts. Each item carries the full
        # contact dict in Qt.UserRole so handlers don't have to
        # maintain a parallel data structure -- the widget IS the
        # source of truth between renders.
        self.people_list = QListWidget()
        self.people_list.setStyleSheet(
            "QListWidget { background-color: #f5f5f5; border-radius: 3px; }"
        )
        self.people_list.setMinimumHeight(80)
        # Double-click opens the profile (consistent with the URL
        # fields above on this same tab). Editing is via the explicit
        # Edit… button below.
        self.people_list.itemDoubleClicked.connect(
            lambda _item: self._open_person_profile()
        )
        bl.addWidget(self.people_list)

        people_btn_row = QHBoxLayout()
        # Labelled "Open" to match the Website / Job Posting URL Open
        # buttons -- visually consistent affordance for the same kind
        # of action across the Research tab.
        self.people_open_btn = QToolButton()
        self.people_open_btn.setText("Open")
        self.people_open_btn.setToolTip(
            "Open the selected person's profile in your browser."
        )
        self.people_open_btn.clicked.connect(self._open_person_profile)
        people_btn_row.addWidget(self.people_open_btn)

        self.people_add_btn = QToolButton()
        self.people_add_btn.setText("Add…")
        self.people_add_btn.clicked.connect(self._add_person)
        people_btn_row.addWidget(self.people_add_btn)

        self.people_edit_btn = QToolButton()
        self.people_edit_btn.setText("Edit…")
        self.people_edit_btn.clicked.connect(self._edit_person)
        people_btn_row.addWidget(self.people_edit_btn)

        self.people_delete_btn = QToolButton()
        self.people_delete_btn.setText("Delete")
        self.people_delete_btn.setProperty("destructive", True)
        self.people_delete_btn.clicked.connect(self._delete_person)
        people_btn_row.addWidget(self.people_delete_btn)

        people_btn_row.addStretch(1)
        bl.addLayout(people_btn_row)

        scroll.setWidget(body)
        v.addWidget(scroll, 1)

        self.tabs.addTab(page, "Research")

        # Track the "have unsaved edits" flag so we can prompt and enable
        # the Save button only when it makes sense.
        self._research_dirty = False
        # Set when we're populating the form from the DB so we don't
        # accidentally mark the form as dirty just by loading it.
        self._loading_research = False

    def _field_label(self, text: str) -> QLabel:
        label = QLabel(f"<b>{text}</b>")
        # Accent-colored field labels (matches the global palette).
        # 8px top padding gives consistent breathing room above each
        # field group; without it adjacent groups feel mashed together.
        label.setStyleSheet("color: #1f3864; padding-top: 8px;")
        return label

    def _open_url(self, url: str) -> None:
        url = (url or "").strip()
        if not url:
            return
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        QDesktopServices.openUrl(QUrl(url))

    def eventFilter(self, obj, event):
        """Open the URL on double-click of the Website / Job Posting fields.

        We use an event filter rather than subclassing QLineEdit so
        the rest of the field's editing behaviour stays untouched --
        single-click cursor placement, drag-select, paste, etc. all
        keep working. Only the double-click is hijacked.

        Returning False after firing the open lets Qt continue with
        its own default handling of the event (which on QLineEdit
        selects the word under the cursor). The minor double-up is
        worth it: if the user wants to *select* a word in the URL
        instead of opening, they can; the visit-the-URL action is
        free and harmless either way.
        """
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.MouseButtonDblClick:
            if obj is self.website_edit:
                self._open_url(self.website_edit.text())
            elif obj is self.posting_url_edit:
                self._open_url(self.posting_url_edit.text())
        return super().eventFilter(obj, event)

    def _mark_dirty(self) -> None:
        if self._loading_research or self._app_id is None:
            return
        if self._research_dirty:
            return
        self._research_dirty = True
        self._update_save_buttons()

    def _update_save_buttons(self) -> None:
        """Sync the footer Save/Cancel buttons with current dirty state."""
        if hasattr(self, "save_panel_btn"):
            enabled = self._research_dirty and self._app_id is not None
            self.save_panel_btn.setEnabled(enabled)
            self.cancel_panel_btn.setEnabled(enabled)
            self._dirty_indicator.setText("Unsaved changes" if enabled else "")

    def _render_research(self, app: dict) -> None:
        """Populate the Research tab form from a database row."""

        def fmt_date(value) -> str:
            if not value:
                return ""
            try:
                return datetime.fromisoformat(str(value)).strftime("%Y-%m-%d %H:%M")
            except Exception:
                return str(value)

        self._loading_research = True
        try:
            self.website_edit.setText(app.get("company_website") or "")
            self.posting_url_edit.setText(app.get("job_posting_url") or "")
            self.summary_edit.setPlainText(app.get("company_summary") or "")
            self.posting_text_edit.setPlainText(app.get("job_posting_text") or "")
            self._render_people_contacts(app.get("people_contacts"))

            if not app.get("researched_at"):
                self.research_status.setText(
                    "<i>Not yet researched.</i>"
                )
            else:
                self.research_status.setText(
                    f"<i>Last update: {fmt_date(app.get('researched_at'))}</i>"
                )
        finally:
            self._loading_research = False
        self._research_dirty = False
        self._update_save_buttons()

    def _render_people_contacts(self, raw: Optional[str]) -> None:
        """Populate the people-contacts list widget from DB JSON.

        ``raw`` is the JSON string straight from the DB column. We
        store the contact dict in each item's UserRole so the CRUD
        handlers don't have to re-parse the column on every action.
        """
        self.people_list.clear()
        if raw is None:
            return
        try:
            contacts = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            log.warning("Could not parse stored people_contacts: %r", raw[:80])
            return
        if not isinstance(contacts, list):
            return
        for c in contacts:
            if not isinstance(c, dict):
                continue
            self._append_person_item(c)

    def _append_person_item(self, contact: dict) -> None:
        """Add one row to the people list. Display = "Name — short URL"."""
        from PySide6.QtWidgets import QListWidgetItem
        name = (contact.get("name") or "").strip()
        url = (contact.get("profile_url") or "").strip()
        if not name and not url:
            return
        # Compact display: name first, truncated path or domain second.
        display_url = ""
        if url:
            # /in/<slug> is the useful part; strip protocol+host.
            try:
                from urllib.parse import urlparse
                p = urlparse(url)
                display_url = p.path or url
            except Exception:
                display_url = url
        if name and display_url:
            label = f"{name}  —  {display_url}"
        else:
            label = name or display_url
        # A small marker so the user can tell LinkedIn-sourced rows
        # from manual ones at a glance.
        if contact.get("source") == "linkedin":
            label = f"🔗 {label}"
        else:
            label = f"✏ {label}"
        item = QListWidgetItem(label)
        # Store a copy of the contact dict so editing doesn't mutate
        # the rendered model in place.
        item.setData(Qt.UserRole, dict(contact))
        if url:
            item.setToolTip(url)
        self.people_list.addItem(item)

    def _current_contacts(self) -> list:
        """Read the contacts currently shown in the list widget."""
        out = []
        for i in range(self.people_list.count()):
            data = self.people_list.item(i).data(Qt.UserRole)
            if isinstance(data, dict):
                out.append(dict(data))
        return out

    def _persist_contacts(self) -> None:
        """Write the current list to the DB and notify listeners."""
        if self._app_id is None:
            return
        db.replace_people_contacts(self._app_id, self._current_contacts())
        # Reuse the research-updated signal so the table model can
        # refresh anything that depends on the row.
        self.researchUpdated.emit(self._app_id)

    def _open_person_profile(self) -> None:
        item = self.people_list.currentItem()
        if item is None:
            return
        contact = item.data(Qt.UserRole) or {}
        url = (contact.get("profile_url") or "").strip()
        if not url:
            QMessageBox.information(
                self, "No URL",
                "This contact has no profile URL stored.",
            )
            return
        QDesktopServices.openUrl(QUrl(url))

    def _add_person(self) -> None:
        if self._app_id is None:
            return
        contact = _PersonDialog.create(self)
        if contact is None:
            return
        self._append_person_item(contact)
        self._persist_contacts()

    def _edit_person(self) -> None:
        item = self.people_list.currentItem()
        if item is None:
            return
        existing = item.data(Qt.UserRole) or {}
        updated = _PersonDialog.edit(self, existing)
        if updated is None:
            return
        # Manually-edited rows always become source=manual so a
        # subsequent LinkedIn enrichment doesn't blow them away.
        updated["source"] = "manual"
        item.setData(Qt.UserRole, updated)
        # Rewrite the visible label by removing and re-inserting at
        # the same row index.
        row = self.people_list.row(item)
        self.people_list.takeItem(row)
        self._append_person_item(updated)
        # The new item is appended at the end; move it back to the
        # original position so editing doesn't shuffle the list.
        new_item = self.people_list.takeItem(self.people_list.count() - 1)
        self.people_list.insertItem(row, new_item)
        self.people_list.setCurrentRow(row)
        self._persist_contacts()

    def _delete_person(self) -> None:
        item = self.people_list.currentItem()
        if item is None:
            return
        contact = item.data(Qt.UserRole) or {}
        name = (contact.get("name") or "").strip() or "this contact"
        if QMessageBox.question(
            self, "Delete Contact",
            f"Remove {name} from this application's contacts?\n\n"
            "If this came from LinkedIn it may reappear on the next "
            "Research run -- delete or edit any LinkedIn entries you "
            "don't want, or remove the LinkedIn cookie in Settings "
            "to stop importing them.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        row = self.people_list.row(item)
        self.people_list.takeItem(row)
        self._persist_contacts()

    def _save_panel(self) -> None:
        """Save Status flags + Offer + Research edits in one transaction."""
        if self._app_id is None:
            return
        try:
            new_rejected = self.rejected_check.isChecked()
            new_ghosted = self.ghosted_check.isChecked()
            new_offered = self.offered_check.isChecked()
            new_interview = self.interview_check.isChecked()
            db.set_rejected(self._app_id, new_rejected)
            db.set_ghosted(self._app_id, new_ghosted)
            db.set_offered(self._app_id, new_offered)
            db.set_interview(self._app_id, new_interview)
            # ATS platform: single-valued selection plus optional
            # Other free-text. set_ats normalises away other_text
            # when the platform isn't "other".
            db.set_ats(
                self._app_id,
                self._selected_ats(),
                other_text=self.ats_other_edit.text(),
            )
            # Offer detail fields. Empty strings become NULL so a
            # later "is there an offer in the table?" query can rely
            # on column-is-null rather than column-is-empty-or-null.
            def _norm(s: str) -> Optional[str]:
                s = (s or "").strip()
                return s if s else None
            db.set_offer_details(
                self._app_id,
                salary=_norm(self.offer_salary_edit.text()),
                bonus=_norm(self.offer_bonus_edit.text()),
                equity=_norm(self.offer_equity_edit.text()),
                vacation=_norm(self.offer_vacation_edit.text()),
                benefits=_norm(self.offer_benefits_edit.toPlainText()),
            )
            db.update_research_manual(
                self._app_id,
                self.posting_url_edit.text().strip() or None,
                self.website_edit.text().strip() or None,
                self.summary_edit.toPlainText().strip() or None,
                self.posting_text_edit.toPlainText().strip() or None,
            )
        except Exception:
            log.exception("Failed to save panel edits")
            QMessageBox.warning(
                self, "Save Failed",
                "Could not save your edits. See debug.log for details.",
            )
            return
        self._research_dirty = False
        self._update_save_buttons()
        # Re-read so the timestamp and any normalised fields refresh.
        app = db.get_application(self._app_id)
        if app:
            self._render_research(app)
            self._render_offer(app)
            self._render_ats(app)
        self.rejectedChanged.emit(self._app_id, new_rejected)
        self.researchUpdated.emit(self._app_id)

    def _revert_panel(self) -> None:
        """Throw away in-flight edits and reload from the database."""
        if self._app_id is None or not self._research_dirty:
            return
        if QMessageBox.question(
            self, "Discard Changes",
            "Discard your unsaved edits on this application?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        app = db.get_application(self._app_id)
        if not app:
            return
        for cb, key in (
            (self.rejected_check, "rejected"),
            (self.ghosted_check, "ghosted"),
            (self.interview_check, "interview"),
        ):
            cb.blockSignals(True)
            cb.setChecked(bool(app.get(key)))
            cb.blockSignals(False)
        self._render_offer(app)
        self._render_ats(app)
        self._render_research(app)

    def _fetch_posting_text(self) -> None:
        url = self.posting_url_edit.text().strip()
        if not url:
            QMessageBox.information(
                self, "No URL",
                "Enter a Job Posting URL above first.",
            )
            return
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        self.fetch_text_btn.setEnabled(False)
        self.research_status.setText("<i>Fetching…</i>")
        try:
            text = researcher.fetch_posting_text(url)
        except Exception:
            log.exception("fetch_posting_text raised")
            text = None
        finally:
            self.fetch_text_btn.setEnabled(True)
        if not text:
            self.research_status.setText(
                "<span style='color:#b00020;'>"
                "Couldn't extract text from that URL.</span>"
            )
            return
        self.posting_text_edit.setPlainText(text)
        self._mark_dirty()
        self.research_status.setText(
            f"<i>Fetched {len(text)} characters. Click Save to keep.</i>"
        )

    def _research_now(self) -> None:
        if self._app_id is None:
            return
        # Don't allow two researches in flight at once on the same panel.
        if self._research_thread is not None and self._research_thread.isRunning():
            return
        if self._research_dirty:
            choice = QMessageBox.question(
                self, "Unsaved Edits",
                "Running research will overwrite the values you have "
                "edited but not yet saved.\n\nContinue anyway?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if choice != QMessageBox.Yes:
                return
        app = db.get_application(self._app_id)
        if not app:
            return

        company = app.get("company") or ""
        job_title = app.get("job_title")
        log.info("User requested research for app id=%d", self._app_id)

        creds = research_dispatch.get_llm_credentials_for("research")
        if creds:
            import llm_researcher
            backend = llm_researcher.get_provider_label(
                creds["provider"], creds["model"],
            )
        else:
            backend = "web scraping"

        self.research_now_btn.setEnabled(False)
        self.research_status.setText(
            f"<i>Researching {company} via {backend}…</i>"
        )

        self._research_thread = QThread(self)
        self._research_worker = _SingleResearchWorker(
            self._app_id, company, job_title
        )
        self._research_worker.moveToThread(self._research_thread)
        self._research_thread.started.connect(self._research_worker.run)
        self._research_worker.finished.connect(self._on_research_finished)
        self._research_worker.failed.connect(self._on_research_failed)
        self._research_worker.finished.connect(self._research_thread.quit)
        self._research_worker.failed.connect(self._research_thread.quit)
        self._research_thread.finished.connect(self._cleanup_research_thread)
        self._research_thread.start()

    def _on_research_finished(self, app_id: int, wrote_data: bool) -> None:
        self.research_now_btn.setEnabled(True)
        # The user may have switched applications mid-flight; only refresh
        # the panel if the result still matches what's selected.
        if self._app_id == app_id:
            app = db.get_application(app_id)
            if app:
                self._render_research(app)
            if not wrote_data:
                # Make the empty result obvious -- otherwise the user
                # clicks "Research now", sees no visible change, and
                # has no way to tell whether anything happened.
                self.research_status.setText(
                    "<span style='color:#b00020;'>Research returned no "
                    "data. Try editing the fields manually, or check "
                    "the wire log if verbose debug mode is on.</span>"
                )
        self.researchUpdated.emit(app_id)

    def _on_research_failed(self, msg: str) -> None:
        self.research_now_btn.setEnabled(True)
        self.research_status.setText(
            f"<span style='color:#b00020;'>Research failed: {msg}</span>"
        )

    def _cleanup_research_thread(self) -> None:
        if self._research_thread is not None:
            self._research_thread.deleteLater()
        self._research_thread = None
        self._research_worker = None

    # -----------------------------------------------------------------
    #  Notes
    # -----------------------------------------------------------------

    def _build_notes_tab(self) -> None:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(8, 8, 8, 8)

        bar = QHBoxLayout()
        self.add_note_btn = QPushButton("Add Note")
        self.add_note_btn.clicked.connect(self._add_note)
        bar.addWidget(self.add_note_btn)

        self.edit_note_btn = QPushButton("Edit")
        self.edit_note_btn.clicked.connect(self._edit_note)
        bar.addWidget(self.edit_note_btn)

        self.delete_note_btn = QPushButton("Delete")
        self.delete_note_btn.clicked.connect(self._delete_note)
        bar.addWidget(self.delete_note_btn)
        bar.addStretch(1)
        v.addLayout(bar)

        self.notes_list = QListWidget()
        self.notes_list.setWordWrap(True)
        self.notes_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.notes_list.itemDoubleClicked.connect(lambda _i: self._edit_note())
        v.addWidget(self.notes_list, 1)

        self.tabs.addTab(page, "Notes")

    def _refresh_notes(self) -> None:
        self.notes_list.clear()
        if self._app_id is None:
            return
        for n in db.get_notes(self._app_id):
            stamp = n["created_at"]
            if n.get("updated_at"):
                stamp += f"  (edited {n['updated_at']})"
            text = f"[{stamp}]\n{n['content']}"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, n["id"])
            self.notes_list.addItem(item)

    def _selected_note_id(self) -> Optional[int]:
        item = self.notes_list.currentItem()
        return None if item is None else item.data(Qt.UserRole)

    def _add_note(self) -> None:
        if self._app_id is None:
            return
        dlg = _NoteDialog(self)
        if dlg.exec() == QDialog.Accepted and dlg.text():
            db.add_note(self._app_id, dlg.text())
            self._refresh_notes()

    def _edit_note(self) -> None:
        nid = self._selected_note_id()
        if nid is None:
            return
        item = self.notes_list.currentItem()
        # The text we displayed has the timestamp prefix; reconstruct just
        # the body for the editor by reading from the database fresh.
        notes = db.get_notes(self._app_id) if self._app_id else []
        body = next((n["content"] for n in notes if n["id"] == nid), "")
        dlg = _NoteDialog(self, initial=body)
        if dlg.exec() == QDialog.Accepted and dlg.text():
            db.update_note(nid, dlg.text())
            self._refresh_notes()

    def _delete_note(self) -> None:
        nid = self._selected_note_id()
        if nid is None:
            return
        if QMessageBox.question(
            self, "Delete Note", "Delete this note?"
        ) == QMessageBox.Yes:
            db.delete_note(nid)
            self._refresh_notes()

    # -----------------------------------------------------------------
    #  Timeline
    # -----------------------------------------------------------------

    def _build_timeline_tab(self) -> None:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(8, 8, 8, 8)

        bar = QHBoxLayout()
        self.add_inter_btn = QPushButton("Add Interaction")
        self.add_inter_btn.clicked.connect(self._add_interaction)
        bar.addWidget(self.add_inter_btn)

        self.edit_inter_btn = QPushButton("Edit")
        self.edit_inter_btn.clicked.connect(self._edit_interaction)
        bar.addWidget(self.edit_inter_btn)

        self.delete_inter_btn = QPushButton("Delete")
        self.delete_inter_btn.clicked.connect(self._delete_interaction)
        bar.addWidget(self.delete_inter_btn)
        bar.addStretch(1)
        v.addLayout(bar)

        self.timeline_list = QListWidget()
        self.timeline_list.setWordWrap(True)
        self.timeline_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.timeline_list.itemDoubleClicked.connect(
            lambda _i: self._edit_interaction()
        )
        v.addWidget(self.timeline_list, 1)

        self.tabs.addTab(page, "Timeline")

    def _refresh_timeline(self) -> None:
        self.timeline_list.clear()
        if self._app_id is None:
            return
        for it in db.get_interactions(self._app_id):
            try:
                when = datetime.fromisoformat(it["occurred_at"]).strftime(
                    "%Y-%m-%d %H:%M"
                )
            except Exception:
                when = it["occurred_at"]
            label = f"[{when}]  {it['interaction_type']}"
            if it.get("description"):
                label += f"\n    {it['description']}"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, it["id"])
            self.timeline_list.addItem(item)

    def _selected_interaction_id(self) -> Optional[int]:
        item = self.timeline_list.currentItem()
        return None if item is None else item.data(Qt.UserRole)

    def _interaction_for(self, iid: int) -> Optional[dict]:
        if self._app_id is None:
            return None
        for it in db.get_interactions(self._app_id):
            if it["id"] == iid:
                return it
        return None

    def _add_interaction(self) -> None:
        if self._app_id is None:
            return
        dlg = _InteractionDialog(self)
        if dlg.exec() == QDialog.Accepted:
            t, when, desc = dlg.values()
            db.add_interaction(self._app_id, t, when, desc)
            self._refresh_timeline()

    def _edit_interaction(self) -> None:
        iid = self._selected_interaction_id()
        if iid is None:
            return
        existing = self._interaction_for(iid)
        if not existing:
            return
        dlg = _InteractionDialog(
            self,
            type_=existing["interaction_type"],
            when_iso=existing["occurred_at"],
            description=existing.get("description") or "",
        )
        if dlg.exec() == QDialog.Accepted:
            t, when, desc = dlg.values()
            db.update_interaction(iid, t, when, desc)
            self._refresh_timeline()

    def _delete_interaction(self) -> None:
        iid = self._selected_interaction_id()
        if iid is None:
            return
        if QMessageBox.question(
            self, "Delete Interaction", "Delete this timeline entry?"
        ) == QMessageBox.Yes:
            db.delete_interaction(iid)
            self._refresh_timeline()

    # -----------------------------------------------------------------
    #  Messages (Communications)
    # -----------------------------------------------------------------

    def _build_messages_tab(self) -> None:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        intro = QLabel(
            "<i>Paste emails and other communications received from "
            "or sent to this company. Each message has a date, a "
            "from address, and the body text.</i>"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #6b7280;")
        v.addWidget(intro)

        bar = QHBoxLayout()
        self.add_msg_btn = QPushButton("Add Message")
        # Mark as default so the global stylesheet renders it as the
        # accent-colored primary button -- the most common action on
        # this tab is adding a new message.
        self.add_msg_btn.setDefault(True)
        self.add_msg_btn.clicked.connect(self._add_message)
        bar.addWidget(self.add_msg_btn)

        self.edit_msg_btn = QPushButton("Edit")
        self.edit_msg_btn.clicked.connect(self._edit_message)
        bar.addWidget(self.edit_msg_btn)

        self.delete_msg_btn = QPushButton("Delete")
        # Destructive style matches Delete buttons elsewhere in the
        # codebase. The global stylesheet doesn't tint Delete buttons
        # automatically because not every Delete is destructive.
        self.delete_msg_btn.setProperty("destructive", True)
        self.delete_msg_btn.clicked.connect(self._delete_message)
        bar.addWidget(self.delete_msg_btn)
        bar.addStretch(1)
        v.addLayout(bar)

        # Splitter so the user can re-allocate space between the
        # message list and the body preview. Defaults to roughly 1:2
        # since the body is what they usually want to read.
        splitter = QSplitter(Qt.Vertical)
        v.addWidget(splitter, 1)

        self.messages_list = QListWidget()
        self.messages_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.messages_list.itemSelectionChanged.connect(
            self._on_message_selected
        )
        self.messages_list.itemDoubleClicked.connect(
            lambda _i: self._edit_message()
        )
        splitter.addWidget(self.messages_list)

        # Read-only preview of the selected message body. Editing
        # happens in the dialog; the preview just lets users read a
        # long email without opening the editor.
        self.message_preview = QPlainTextEdit()
        self.message_preview.setReadOnly(True)
        self.message_preview.setPlaceholderText(
            "Select a message to preview its body here."
        )
        splitter.addWidget(self.message_preview)

        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([180, 360])

        self.tabs.addTab(page, "Messages")

    def _refresh_messages(self) -> None:
        self.messages_list.clear()
        self.message_preview.clear()
        if self._app_id is None:
            return
        for m in db.get_messages(self._app_id):
            try:
                when = datetime.fromisoformat(m["sent_at"]).strftime(
                    "%Y-%m-%d %H:%M"
                )
            except Exception:
                when = m["sent_at"]
            sender = m.get("from_address") or "(unknown sender)"
            # First non-blank line of the body as the preview snippet.
            # Many pasted emails start with a blank line or a quoted-
            # reply marker; skip empties so the snippet is useful.
            snippet_line = ""
            for line in (m.get("body") or "").splitlines():
                if line.strip():
                    snippet_line = line.strip()
                    break
            if len(snippet_line) > 80:
                snippet_line = snippet_line[:77] + "…"
            label = f"[{when}]  from {sender}"
            if snippet_line:
                label += f"\n    {snippet_line}"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, m["id"])
            self.messages_list.addItem(item)

    def _on_message_selected(self) -> None:
        mid = self._selected_message_id()
        if mid is None:
            self.message_preview.clear()
            return
        msg = self._message_for(mid)
        if msg is None:
            self.message_preview.clear()
            return
        self.message_preview.setPlainText(msg.get("body") or "")

    def _selected_message_id(self) -> Optional[int]:
        item = self.messages_list.currentItem()
        return None if item is None else item.data(Qt.UserRole)

    def _message_for(self, mid: int) -> Optional[dict]:
        if self._app_id is None:
            return None
        for m in db.get_messages(self._app_id):
            if m["id"] == mid:
                return m
        return None

    def _add_message(self) -> None:
        if self._app_id is None:
            return
        dlg = _MessageDialog(self)
        if dlg.exec() == QDialog.Accepted:
            sent_at, frm, body = dlg.values()
            db.add_message(self._app_id, sent_at, frm, body)
            self._refresh_messages()

    def _edit_message(self) -> None:
        mid = self._selected_message_id()
        if mid is None:
            return
        existing = self._message_for(mid)
        if not existing:
            return
        dlg = _MessageDialog(
            self,
            sent_at_iso=existing["sent_at"],
            from_address=existing.get("from_address") or "",
            body=existing.get("body") or "",
        )
        if dlg.exec() == QDialog.Accepted:
            sent_at, frm, body = dlg.values()
            db.update_message(mid, sent_at, frm, body)
            self._refresh_messages()

    def _delete_message(self) -> None:
        mid = self._selected_message_id()
        if mid is None:
            return
        if QMessageBox.question(
            self, "Delete Message",
            "Permanently delete this message?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) == QMessageBox.Yes:
            db.delete_message(mid)
            self._refresh_messages()

    # -----------------------------------------------------------------
    #  External API
    # -----------------------------------------------------------------

    def set_application(self, app_id: Optional[int]) -> None:
        """Show details for the given application, or clear the panel."""
        # Guard: if the user has edits-in-progress on the current
        # research form, don't lose them silently.
        if (
            self._app_id is not None
            and self._app_id != app_id
            and getattr(self, "_research_dirty", False)
        ):
            choice = QMessageBox.question(
                self, "Unsaved Edits",
                "You have unsaved changes on this application.\n\n"
                "Save them before switching?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Save,
            )
            if choice == QMessageBox.Cancel:
                return
            if choice == QMessageBox.Save:
                self._save_panel()

        self._app_id = app_id

        enabled = app_id is not None
        self.rejected_check.setEnabled(enabled)
        self.ghosted_check.setEnabled(enabled)
        self.interview_check.setEnabled(enabled)
        self.offered_check.setEnabled(enabled)
        self.offer_salary_edit.setEnabled(enabled)
        self.offer_bonus_edit.setEnabled(enabled)
        self.offer_equity_edit.setEnabled(enabled)
        self.offer_vacation_edit.setEnabled(enabled)
        self.offer_benefits_edit.setEnabled(enabled)
        for cb in self._ats_checks.values():
            cb.setEnabled(enabled)
        self.ats_other_edit.setEnabled(enabled)
        self.research_now_btn.setEnabled(enabled)
        self.website_edit.setEnabled(enabled)
        self.posting_url_edit.setEnabled(enabled)
        self.summary_edit.setEnabled(enabled)
        self.posting_text_edit.setEnabled(enabled)
        self.website_open_btn.setEnabled(enabled)
        self.posting_open_btn.setEnabled(enabled)
        self.fetch_text_btn.setEnabled(enabled)
        self.add_note_btn.setEnabled(enabled)
        self.edit_note_btn.setEnabled(enabled)
        self.delete_note_btn.setEnabled(enabled)
        self.add_inter_btn.setEnabled(enabled)
        self.edit_inter_btn.setEnabled(enabled)
        self.delete_inter_btn.setEnabled(enabled)

        if app_id is None:
            self.header_label.setText(
                "<i>Select an application to see details.</i>"
            )
            for cb in (self.rejected_check, self.ghosted_check,
                       self.interview_check, self.offered_check):
                cb.blockSignals(True)
                cb.setChecked(False)
                cb.blockSignals(False)
            # Clear the ATS selector too.
            self._ats_syncing = True
            try:
                for cb in self._ats_checks.values():
                    cb.blockSignals(True)
                    cb.setChecked(False)
                    cb.blockSignals(False)
                self.ats_other_edit.blockSignals(True)
                try:
                    self.ats_other_edit.clear()
                    self.ats_other_edit.setVisible(False)
                finally:
                    self.ats_other_edit.blockSignals(False)
            finally:
                self._ats_syncing = False
            self._details_body.setText("")
            # Clear the Research form (block textChanged so it doesn't
            # mark itself dirty).
            self._loading_research = True
            try:
                self.website_edit.clear()
                self.posting_url_edit.clear()
                self.summary_edit.clear()
                self.posting_text_edit.clear()
            finally:
                self._loading_research = False
            # Clear the Offer form too. Same block-signal pattern --
            # blocking via _render_offer's own blockSignals path would
            # require a dummy row, so we do it inline here.
            for w in (self.offer_salary_edit, self.offer_bonus_edit,
                      self.offer_equity_edit, self.offer_vacation_edit,
                      self.offer_benefits_edit):
                w.blockSignals(True)
            try:
                self.offer_salary_edit.clear()
                self.offer_bonus_edit.clear()
                self.offer_equity_edit.clear()
                self.offer_vacation_edit.clear()
                self.offer_benefits_edit.clear()
            finally:
                for w in (self.offer_salary_edit, self.offer_bonus_edit,
                          self.offer_equity_edit, self.offer_vacation_edit,
                          self.offer_benefits_edit):
                    w.blockSignals(False)
            self._research_dirty = False
            self._update_save_buttons()
            self.research_status.setText("")
            self.notes_list.clear()
            self.timeline_list.clear()
            self.messages_list.clear()
            self.message_preview.clear()
            return

        app = db.get_application(app_id)
        if not app:
            self.set_application(None)
            return

        title = app["company"]
        if app.get("job_title"):
            title += f" — {app['job_title']}"
        self.header_label.setText(f"<b>{title}</b>")

        for cb, key in (
            (self.rejected_check, "rejected"),
            (self.ghosted_check, "ghosted"),
            (self.interview_check, "interview"),
        ):
            cb.blockSignals(True)
            cb.setChecked(bool(app.get(key)))
            cb.blockSignals(False)

        self._render_details(app)
        self._render_offer(app)
        self._render_ats(app)
        self._render_research(app)
        self._refresh_notes()
        self._refresh_timeline()
        self._refresh_messages()
