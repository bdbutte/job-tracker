# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Interview tab.

Two-pane layout:

  Left pane: a list of saved interview prompt templates with Add /
  Edit / Delete buttons. The user can keep e.g. a "behavioural focus"
  prompt and a "deep technical" prompt and pick the one they want.

  Right pane: details about the application currently selected in the
  Applications tab (company, title, file paths) and a Generate button.
  Pressing Generate fires off an LLM call that combines the chosen
  prompt with the candidate's CV / cover letter / fit assessment text
  and produces a Word document the user can open and edit.

The tab listens for selection changes on the Applications table via
``set_application(app_id)``, which the MainWindow calls. Without a
selection the Generate button is disabled and a hint explains why.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QSizePolicy, QSplitter, QToolButton,
                               QVBoxLayout, QWidget)

import db
import interview_guide
import logger
import research_dispatch

log = logger.get_logger("interview")


# ============================================================
# Prompt-edit dialog
# ============================================================

class _PromptDialog(QDialog):
    """Add or edit an interview prompt template.

    Two fields: a short Name and a multi-line Body. The body is the
    actual prompt passed to the LLM; the name is just for the user's
    own reference in the list.
    """

    def __init__(self, parent=None, name: str = "", body: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Edit Interview Prompt" if name else "Add Interview Prompt")
        self.resize(560, 420)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.name_edit = QLineEdit(name)
        self.name_edit.setPlaceholderText("e.g. Behavioural focus")
        form.addRow("Name:", self.name_edit)
        layout.addLayout(form)

        layout.addWidget(QLabel("Prompt body:"))
        self.body_edit = QPlainTextEdit()
        self.body_edit.setPlainText(body)
        self.body_edit.setPlaceholderText(
            "Describe how you want the interview guide structured. "
            "The candidate's CV, cover letter, fit assessment, and the "
            "job description will be appended automatically -- just "
            "tell the model what kind of guide you want."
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

    def values(self) -> tuple[str, str]:
        return (
            self.name_edit.text().strip(),
            self.body_edit.toPlainText().rstrip(),
        )


# ============================================================
# Worker thread for the LLM call
# ============================================================

class _GenerateGuideWorker(QObject):
    """Off-UI worker that calls the LLM and writes the .docx.

    Splitting this out keeps the UI responsive during what can be a
    20-60 second round-trip. ``finished`` carries the path of the
    written file; ``failed`` carries a string error message.
    """

    finished = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        provider, api_key, model,
        user_prompt,
        cv_text, cover_letter_text, fit_assessment_text,
        company, job_title, job_posting_text,
        out_path, doc_title, doc_subtitle,
    ):
        super().__init__()
        self._provider = provider
        self._api_key = api_key
        self._model = model
        self._user_prompt = user_prompt
        self._cv_text = cv_text
        self._cover_letter_text = cover_letter_text
        self._fit_text = fit_assessment_text
        self._company = company
        self._job_title = job_title
        self._jd_text = job_posting_text
        self._out_path = out_path
        self._doc_title = doc_title
        self._doc_subtitle = doc_subtitle

    def run(self) -> None:
        try:
            import llm_researcher
            markdown = llm_researcher.generate_interview_guide(
                self._provider, self._api_key, self._model,
                self._user_prompt,
                self._cv_text, self._cover_letter_text, self._fit_text,
                self._company, self._job_title, self._jd_text,
            )
            interview_guide.write_interview_guide_docx(
                markdown, self._out_path,
                title=self._doc_title, subtitle=self._doc_subtitle,
            )
            self.finished.emit(self._out_path)
        except Exception as exc:
            log.exception("Interview-guide worker failed")
            self.failed.emit(str(exc))


# ============================================================
# Tab
# ============================================================

class InterviewTab(QWidget):
    """Top-level Interview tab."""

    # Emitted after a guide is successfully generated. The MainWindow
    # connects this to refresh the Applications table so the new
    # interview-guide column lights up immediately.
    guideGenerated = Signal(int)  # app_id

    def __init__(self, parent=None):
        super().__init__(parent)
        log.debug("Constructing InterviewTab")
        self._app_id: Optional[int] = None
        self._gen_thread: Optional[QThread] = None
        self._gen_worker: Optional[_GenerateGuideWorker] = None

        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        splitter = QSplitter(Qt.Horizontal)
        outer.addWidget(splitter, 1)

        # ---------- Left pane: prompt templates ----------
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(6)

        ll.addWidget(QLabel("<b>Saved prompts</b>"))
        ll.addWidget(QLabel(
            "<i>Templates the model uses to shape the interview "
            "guide. Pick one before clicking Generate.</i>"
        ))

        self.prompts_list = QListWidget()
        self.prompts_list.itemSelectionChanged.connect(
            self._on_prompt_selected
        )
        self.prompts_list.itemDoubleClicked.connect(
            lambda _i: self._edit_prompt()
        )
        ll.addWidget(self.prompts_list, 1)

        prompts_btns = QHBoxLayout()
        self.prompt_add_btn = QPushButton("Add…")
        self.prompt_add_btn.clicked.connect(self._add_prompt)
        prompts_btns.addWidget(self.prompt_add_btn)
        self.prompt_edit_btn = QPushButton("Edit…")
        self.prompt_edit_btn.clicked.connect(self._edit_prompt)
        prompts_btns.addWidget(self.prompt_edit_btn)
        self.prompt_delete_btn = QPushButton("Delete")
        self.prompt_delete_btn.setProperty("destructive", True)
        self.prompt_delete_btn.clicked.connect(self._delete_prompt)
        prompts_btns.addWidget(self.prompt_delete_btn)
        prompts_btns.addStretch(1)
        ll.addLayout(prompts_btns)

        # Preview of the selected prompt body, read-only.
        ll.addWidget(QLabel("<b>Prompt body</b>"))
        self.prompt_preview = QPlainTextEdit()
        self.prompt_preview.setReadOnly(True)
        self.prompt_preview.setPlaceholderText(
            "Select a prompt above to preview its body."
        )
        self.prompt_preview.setMinimumHeight(120)
        ll.addWidget(self.prompt_preview, 1)

        splitter.addWidget(left)

        # ---------- Right pane: application info + generate ----------
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)

        rl.addWidget(QLabel("<b>Selected application</b>"))
        rl.addWidget(QLabel(
            "<i>Pick an application on the Applications tab; details "
            "appear here. The interview guide draws on the company, "
            "job title, posting description, and any CV / cover "
            "letter / fit assessment files attached.</i>"
        ))

        self.app_summary = QLabel("<i>(no application selected)</i>")
        self.app_summary.setStyleSheet(
            "padding: 8px; background-color: #f5f5f5;"
            " border-radius: 3px; color: #1f2937;"
        )
        self.app_summary.setWordWrap(True)
        rl.addWidget(self.app_summary)

        # File-status block: shows whether each input document is
        # available and roughly how big its extracted text is.
        self.files_status = QLabel("")
        self.files_status.setWordWrap(True)
        self.files_status.setStyleSheet("color: #6b7280;")
        rl.addWidget(self.files_status)

        rl.addSpacing(6)

        # Existing-guide indicator. When the user has previously
        # generated a guide for this application, show its path and
        # an Open button so they can re-open it without regenerating.
        self.existing_label = QLabel("")
        self.existing_label.setWordWrap(True)
        self.existing_label.setStyleSheet("color: #1f2937;")
        rl.addWidget(self.existing_label)

        existing_row = QHBoxLayout()
        self.open_existing_btn = QToolButton()
        self.open_existing_btn.setText("Open existing guide")
        self.open_existing_btn.clicked.connect(self._open_existing_guide)
        self.open_existing_btn.setVisible(False)
        existing_row.addWidget(self.open_existing_btn)
        existing_row.addStretch(1)
        rl.addLayout(existing_row)

        rl.addSpacing(6)

        # Generate button + status line
        gen_row = QHBoxLayout()
        self.generate_btn = QPushButton("Generate Interview Guide")
        self.generate_btn.setToolTip(
            "Send the selected prompt and the application's "
            "documents to the LLM and save the result as a .docx."
        )
        self.generate_btn.clicked.connect(self._generate_guide)
        gen_row.addWidget(self.generate_btn)

        self.gen_status = QLabel("")
        self.gen_status.setWordWrap(True)
        self.gen_status.setStyleSheet("color: #6b7280;")
        gen_row.addWidget(self.gen_status, 1)
        rl.addLayout(gen_row)

        rl.addStretch(1)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([420, 520])

        self.refresh()
        self._update_buttons()

    # -----------------------------------------------------------------
    #  Public API
    # -----------------------------------------------------------------

    def refresh(self) -> None:
        """Reload the prompt list. Called when the tab gets focus."""
        self._reload_prompts()
        # Re-populate the application summary in case data changed.
        self.set_application(self._app_id)

    def set_application(self, app_id: Optional[int]) -> None:
        """Sync the right-pane readout to the given application id."""
        self._app_id = app_id
        if app_id is None:
            self.app_summary.setText("<i>(no application selected)</i>")
            self.files_status.setText("")
            self.existing_label.setText("")
            self.open_existing_btn.setVisible(False)
            self._update_buttons()
            return
        try:
            row = db.get_application(app_id)
        except Exception:
            log.exception("Could not load app id=%d", app_id)
            row = None
        if not row:
            self.app_summary.setText("<i>(application not found)</i>")
            self.files_status.setText("")
            self.existing_label.setText("")
            self.open_existing_btn.setVisible(False)
            self._update_buttons()
            return

        company = row.get("company") or "(no company)"
        title = row.get("job_title") or "(no title)"
        self.app_summary.setText(
            f"<b>{company}</b> — {title}"
        )

        # Per-document status. We don't read the files yet -- that
        # happens at generate time on the worker thread -- but we do
        # tell the user which inputs are available so they aren't
        # surprised by an empty section in the result.
        statuses = []
        for label, key in (
            ("CV", "cv_path"),
            ("Cover letter", "cover_letter_path"),
            ("Fit assessment", "fit_assessment_path"),
        ):
            path = row.get(key)
            if path and os.path.isfile(path):
                statuses.append(f"✓ {label}")
            elif path:
                statuses.append(f"✗ {label} (file missing)")
            else:
                statuses.append(f"– {label} (not attached)")
        # Job description / URL come from the Research panel.
        jd = (row.get("job_posting_text") or "").strip()
        if jd:
            statuses.append(f"✓ Job description ({len(jd):,} chars)")
        else:
            statuses.append("– Job description (not attached)")
        self.files_status.setText(" &nbsp;·&nbsp; ".join(statuses))

        existing = row.get("interview_guide_path")
        if existing and os.path.isfile(existing):
            self.existing_label.setText(
                f"<b>Existing guide:</b> {existing}"
            )
            self.open_existing_btn.setVisible(True)
        elif existing:
            self.existing_label.setText(
                f"<b>Existing guide path on file but missing on disk:</b> "
                f"{existing}"
            )
            self.open_existing_btn.setVisible(False)
        else:
            self.existing_label.setText("")
            self.open_existing_btn.setVisible(False)

        self._update_buttons()

    # -----------------------------------------------------------------
    #  Prompt CRUD
    # -----------------------------------------------------------------

    def _reload_prompts(self) -> None:
        # Preserve the current selection by id when we rebuild.
        prev_id = self._selected_prompt_id()
        self.prompts_list.clear()
        for p in db.list_interview_prompts():
            item = QListWidgetItem(p["name"])
            item.setData(Qt.UserRole, p["id"])
            item.setToolTip(p["body"][:200])
            self.prompts_list.addItem(item)
            if prev_id is not None and p["id"] == prev_id:
                self.prompts_list.setCurrentItem(item)
        # If there was no prior selection (or the selected prompt was
        # deleted), default to the first row so the Generate button
        # works without an extra click.
        if self.prompts_list.currentRow() < 0 and self.prompts_list.count() > 0:
            self.prompts_list.setCurrentRow(0)

    def _selected_prompt_id(self) -> Optional[int]:
        item = self.prompts_list.currentItem()
        return None if item is None else item.data(Qt.UserRole)

    def _on_prompt_selected(self) -> None:
        pid = self._selected_prompt_id()
        if pid is None:
            self.prompt_preview.clear()
        else:
            row = db.get_interview_prompt(pid)
            self.prompt_preview.setPlainText((row or {}).get("body") or "")
        self._update_buttons()

    def _add_prompt(self) -> None:
        dlg = _PromptDialog(self)
        if dlg.exec() == QDialog.Accepted:
            name, body = dlg.values()
            try:
                new_id = db.add_interview_prompt(name, body)
            except Exception as exc:
                log.exception("Could not add prompt")
                QMessageBox.critical(self, "Could Not Save", str(exc))
                return
            self._reload_prompts()
            # Select the new row
            for i in range(self.prompts_list.count()):
                if self.prompts_list.item(i).data(Qt.UserRole) == new_id:
                    self.prompts_list.setCurrentRow(i)
                    break

    def _edit_prompt(self) -> None:
        pid = self._selected_prompt_id()
        if pid is None:
            return
        row = db.get_interview_prompt(pid)
        if not row:
            return
        dlg = _PromptDialog(
            self, name=row.get("name") or "", body=row.get("body") or ""
        )
        if dlg.exec() == QDialog.Accepted:
            name, body = dlg.values()
            try:
                db.update_interview_prompt(pid, name, body)
            except Exception as exc:
                log.exception("Could not update prompt")
                QMessageBox.critical(self, "Could Not Save", str(exc))
                return
            self._reload_prompts()

    def _delete_prompt(self) -> None:
        pid = self._selected_prompt_id()
        if pid is None:
            return
        row = db.get_interview_prompt(pid)
        name = (row or {}).get("name") or "this prompt"
        if QMessageBox.question(
            self, "Delete Prompt",
            f"Delete the interview prompt “{name}”?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        db.delete_interview_prompt(pid)
        self._reload_prompts()

    # -----------------------------------------------------------------
    #  Button enable/disable logic
    # -----------------------------------------------------------------

    def _update_buttons(self) -> None:
        has_prompt_selected = self._selected_prompt_id() is not None
        has_any_prompt = self.prompts_list.count() > 0
        self.prompt_edit_btn.setEnabled(has_prompt_selected)
        self.prompt_delete_btn.setEnabled(has_prompt_selected)
        self.generate_btn.setEnabled(
            has_prompt_selected and self._app_id is not None
        )
        # Tooltip explains why the button is disabled when it is.
        if not has_any_prompt:
            self.generate_btn.setToolTip(
                "Add at least one interview prompt template first."
            )
        elif not has_prompt_selected:
            self.generate_btn.setToolTip(
                "Select a prompt template on the left."
            )
        elif self._app_id is None:
            self.generate_btn.setToolTip(
                "Select an application on the Applications tab."
            )
        else:
            self.generate_btn.setToolTip(
                "Send the selected prompt and the application's "
                "documents to the LLM and save the result as a .docx."
            )

    # -----------------------------------------------------------------
    #  Generate
    # -----------------------------------------------------------------

    def _generate_guide(self) -> None:
        if self._app_id is None:
            return
        pid = self._selected_prompt_id()
        if pid is None:
            return
        prompt = db.get_interview_prompt(pid)
        if not prompt:
            return
        row = db.get_application(self._app_id)
        if not row:
            QMessageBox.warning(
                self, "Application Missing",
                "The selected application could not be loaded.",
            )
            return

        # Confirm overwrite if a guide already exists for this app.
        existing = row.get("interview_guide_path")
        if existing and os.path.isfile(existing):
            if QMessageBox.question(
                self, "Overwrite Existing?",
                f"An interview guide already exists at:\n\n{existing}\n\n"
                "Generate a new one and replace it?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return

        # LLM check. Interview-guide use case has its own assignment
        # in Settings -- typically a long-context model since the CV
        # / cover letter / fit assessment all go in.
        creds = research_dispatch.get_llm_credentials_for("interview")
        if not creds:
            QMessageBox.warning(
                self, "LLM Not Configured for Interview",
                "Generating an interview guide needs an LLM key "
                "assigned to the 'Interview guide' use case. Open "
                "Settings → Use Cases and pick a key, then try again.",
            )
            return

        # Pick the output filename.
        company = (row.get("company") or "Application").strip()
        title = (row.get("job_title") or "").strip()
        # Reuse the Compose tab's output dir setting so the user has
        # one place to control where generated documents land.
        from compose_tab import OUTPUT_DIR_KEY
        configured_dir = (db.get_setting(OUTPUT_DIR_KEY, "") or "").strip()
        default_name = self._suggest_filename(company, title)
        if configured_dir and os.path.isdir(configured_dir):
            initial_path = os.path.join(configured_dir, default_name)
        else:
            initial_path = default_name
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Interview Guide", initial_path,
            "Word Document (*.docx)",
        )
        if not path:
            return

        # Sanitise filename component (same rule used for Compose
        # markdown exports). Windows is the strictest set:
        # < > : " / \ | ? * + ASCII control characters.
        out = Path(path)
        original_name = out.name
        import re as _re
        sanitised_name = _re.sub(
            r'[<>:"/\\|?*\x00-\x1f]', "_", original_name
        )
        if sanitised_name != original_name:
            log.info(
                "Sanitised filename: %r -> %r",
                original_name, sanitised_name,
            )
            out = out.with_name(sanitised_name)
        if out.suffix.lower() != ".docx":
            out = out.with_suffix(".docx")

        # Read the source documents synchronously here -- they're on
        # the local filesystem and small; the slow part is the LLM
        # call which runs on the worker thread.
        cv_text = interview_guide.read_document_text(row.get("cv_path"))
        cl_text = interview_guide.read_document_text(row.get("cover_letter_path"))
        fit_text = interview_guide.read_document_text(row.get("fit_assessment_path"))
        jd_text = (row.get("job_posting_text") or "").strip()

        provider = creds["provider"]
        api_key = creds["api_key"]
        model = creds["model"]

        doc_title = f"Interview Guide — {company}"
        if title:
            doc_title += f" / {title}"
        doc_subtitle = f"Prompt: {prompt['name']} · Key: {creds['name']}"

        self.generate_btn.setEnabled(False)
        self.gen_status.setText(
            "<i>Asking the model… this can take 30-60 seconds.</i>"
        )

        worker = _GenerateGuideWorker(
            provider, api_key, model,
            prompt["body"],
            cv_text, cl_text, fit_text,
            company, title, jd_text,
            str(out), doc_title, doc_subtitle,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_generate_finished)
        worker.failed.connect(self._on_generate_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        # Keep references on self so the GC doesn't take them out
        # mid-run.
        self._gen_thread = thread
        self._gen_worker = worker
        thread.start()

    def _suggest_filename(self, company: str, title: str) -> str:
        """Pick a reasonable default filename for the saved guide.

        Mirrors the Compose-tab pattern but with content-aware naming
        since by the time a user generates a guide the company and
        title are known. Sanitised by the caller before use.
        """
        stamp = datetime.now().strftime("%Y%m%d")
        if company and title:
            return f"Interview Guide - {company} - {title} - {stamp}.docx"
        if company:
            return f"Interview Guide - {company} - {stamp}.docx"
        return f"Interview Guide - {stamp}.docx"

    def _on_generate_finished(self, out_path: str) -> None:
        self.generate_btn.setEnabled(True)
        self.gen_status.setText("")
        # Persist the path to the application row so the table column
        # updates and the user can re-open later without regenerating.
        if self._app_id is not None:
            try:
                db.set_interview_guide_path(self._app_id, out_path)
            except Exception:
                log.exception(
                    "Could not store interview_guide_path on app id=%d",
                    self._app_id,
                )
            self.guideGenerated.emit(self._app_id)

        QMessageBox.information(
            self, "Interview Guide Ready",
            f"Generated:\n\n{out_path}\n\n"
            "Opening it in your default Word app.",
        )
        # And open it for them.
        QDesktopServices.openUrl(QUrl.fromLocalFile(out_path))
        # Refresh our right-pane readout.
        self.set_application(self._app_id)

    def _on_generate_failed(self, msg: str) -> None:
        self.generate_btn.setEnabled(True)
        self.gen_status.setText(
            f"<span style='color:#b00020;'>Failed: {msg[:300]}</span>"
        )

    def _open_existing_guide(self) -> None:
        if self._app_id is None:
            return
        row = db.get_application(self._app_id)
        path = (row or {}).get("interview_guide_path")
        if not path:
            return
        if not os.path.isfile(path):
            QMessageBox.warning(
                self, "File Missing",
                f"Could not find:\n\n{path}\n\n"
                "It may have been moved or deleted. Generate a new "
                "guide to replace it.",
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
