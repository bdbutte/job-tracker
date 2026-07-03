# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Resume tab.

A list of resume documents the user has imported. Layout:

  +-----------------+----------------------------------------+
  |  Resumes        |  Name:   [_________________]           |
  |   * Backend CV  |  Source: ~/Documents/Backend CV.docx   |
  |   * Pivot CV    |                                        |
  |                 |  +-- editable text area -----------+   |
  |  + Import       |  |  ...resume content...           |   |
  |  + Add manual   |  |                                 |   |
  |  Rename         |  +---------------------------------+   |
  |  Delete         |                                        |
  |                 |  [Save] [Cancel]                       |
  +-----------------+----------------------------------------+
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QPushButton, QSplitter,
                               QVBoxLayout, QWidget)

import logger
import resumes

log = logger.get_logger("resume_tab")


# Comma-separated extension filter for the Import dialog.
_FILE_FILTER = (
    "Resume documents ("
    "*.docx *.pdf *.txt *.md *.markdown"
    ");;Word (*.docx);;PDF (*.pdf);;Text (*.txt);;"
    "Markdown (*.md *.markdown);;All files (*)"
)


class ResumeTab(QWidget):
    """Top-level Resume tab."""

    def __init__(self, parent=None):
        super().__init__(parent)
        log.debug("Constructing ResumeTab")
        self._current_id: Optional[int] = None
        self._dirty = False
        # Set when we're populating the editor programmatically; when
        # True, textChanged is ignored so loading doesn't mark dirty.
        self._loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        # --- Top hint about supported formats --------------------------
        hint = QLabel(
            "Import a resume in Word (.docx), PDF, plain text (.txt), "
            "Markdown (.md), or directly from a publicly-shared Google "
            "Docs URL."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #555;")
        outer.addWidget(hint)

        splitter = QSplitter(Qt.Horizontal)
        outer.addWidget(splitter, 1)

        # --- Left pane: resume list + actions --------------------------
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)

        left_layout.addWidget(QLabel("<b>Resumes</b>"))
        self.resume_list = QListWidget()
        self.resume_list.itemSelectionChanged.connect(self._on_selection_changed)
        left_layout.addWidget(self.resume_list, 1)

        button_row = QHBoxLayout()
        self.import_btn = QPushButton("Import file…")
        self.import_btn.setToolTip(
            "Import a resume document. Supported: .docx, .pdf, .txt, .md"
        )
        self.import_btn.clicked.connect(self._import_resume)
        button_row.addWidget(self.import_btn)

        self.import_gdoc_btn = QPushButton("Import Google Doc…")
        self.import_gdoc_btn.setToolTip(
            "Import directly from a Google Docs URL.\n"
            "The document must be shared with 'Anyone with the link'.")
        self.import_gdoc_btn.clicked.connect(self._import_gdoc)
        button_row.addWidget(self.import_gdoc_btn)

        self.add_btn = QPushButton("Add empty…")
        self.add_btn.setToolTip("Create an empty resume to type into.")
        self.add_btn.clicked.connect(self._add_resume)
        button_row.addWidget(self.add_btn)
        left_layout.addLayout(button_row)

        button_row2 = QHBoxLayout()
        self.rename_btn = QPushButton("Rename")
        self.rename_btn.clicked.connect(self._rename_resume)
        self.rename_btn.setEnabled(False)
        button_row2.addWidget(self.rename_btn)

        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setProperty("destructive", True)
        self.delete_btn.clicked.connect(self._delete_resume)
        self.delete_btn.setEnabled(False)
        button_row2.addWidget(self.delete_btn)
        left_layout.addLayout(button_row2)

        splitter.addWidget(left)

        # --- Right pane: editor ----------------------------------------
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)

        # Header rows: name + source path.
        self.name_label = QLabel("<i>Select or import a resume.</i>")
        nf = self.name_label.font()
        nf.setBold(True)
        nf.setPointSize(nf.pointSize() + 2)
        self.name_label.setFont(nf)
        right_layout.addWidget(self.name_label)

        self.source_label = QLabel("")
        self.source_label.setStyleSheet("color: #666;")
        self.source_label.setWordWrap(True)
        self.source_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        right_layout.addWidget(self.source_label)

        rule = QFrame()
        rule.setFrameShape(QFrame.HLine)
        rule.setFrameShadow(QFrame.Sunken)
        right_layout.addWidget(rule)

        # The editable content. A monospace-ish font helps readability
        # for plain-text resumes that rely on alignment.
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText(
            "Resume content will appear here once you select or import "
            "one. The text is fully editable; click Save to persist."
        )
        self.editor.textChanged.connect(self._on_editor_changed)
        self.editor.setEnabled(False)
        right_layout.addWidget(self.editor, 1)

        # Footer: Save / Cancel
        footer = QHBoxLayout()
        self.dirty_label = QLabel("")
        self.dirty_label.setStyleSheet("color: #b00020;")
        footer.addWidget(self.dirty_label, 1)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self._cancel_edits)
        self.cancel_btn.setEnabled(False)
        footer.addWidget(self.cancel_btn)
        self.save_btn = QPushButton("Save")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._save_edits)
        self.save_btn.setEnabled(False)
        footer.addWidget(self.save_btn)
        right_layout.addLayout(footer)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([240, 900])

        self.refresh()

    # -----------------------------------------------------------------
    #  External
    # -----------------------------------------------------------------

    def refresh(self) -> None:
        """Reload the resume list, preserving selection where possible."""
        previously_selected = self._current_id
        self.resume_list.clear()
        for r in resumes.list_resumes():
            item = QListWidgetItem(r["name"])
            item.setData(Qt.UserRole, r["id"])
            self.resume_list.addItem(item)

        if previously_selected is not None and self._select_id(previously_selected):
            return
        if self.resume_list.count() > 0:
            self.resume_list.setCurrentRow(0)
        else:
            self._show_resume(None)

    # -----------------------------------------------------------------
    #  Selection helpers
    # -----------------------------------------------------------------

    def _select_id(self, resume_id: int) -> bool:
        for i in range(self.resume_list.count()):
            if self.resume_list.item(i).data(Qt.UserRole) == resume_id:
                self.resume_list.setCurrentRow(i)
                return True
        return False

    def _selected_id(self) -> Optional[int]:
        item = self.resume_list.currentItem()
        return None if item is None else item.data(Qt.UserRole)

    def _on_selection_changed(self) -> None:
        new_id = self._selected_id()
        if new_id == self._current_id:
            return
        # Guard against losing unsaved edits.
        if self._dirty and self._current_id is not None:
            choice = QMessageBox.question(
                self, "Unsaved Edits",
                "You have unsaved changes on this resume.\n\n"
                "Save them before switching?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Save,
            )
            if choice == QMessageBox.Cancel:
                # Snap selection back to the row we were on.
                self._select_id(self._current_id)
                return
            if choice == QMessageBox.Save:
                self._save_edits()
            # Discard falls through.
        self._show_resume(new_id)

    # -----------------------------------------------------------------
    #  Render
    # -----------------------------------------------------------------

    def _show_resume(self, resume_id: Optional[int]) -> None:
        self._current_id = resume_id
        if resume_id is None:
            self.name_label.setText("<i>Select or import a resume.</i>")
            self.source_label.setText("")
            self._loading = True
            try:
                self.editor.clear()
            finally:
                self._loading = False
            self.editor.setEnabled(False)
            self.rename_btn.setEnabled(False)
            self.delete_btn.setEnabled(False)
            self._set_dirty(False)
            return

        r = resumes.get_resume(resume_id)
        if not r:
            self._show_resume(None)
            return
        self.name_label.setText(r["name"])
        bits = []
        if r.get("source_format"):
            bits.append(f"Format: <b>{r['source_format'].upper()}</b>")
        if r.get("source_path"):
            bits.append(f"Imported from: <code>{r['source_path']}</code>")
        if r.get("updated_at"):
            bits.append(f"Last edited: {r['updated_at']}")
        elif r.get("created_at"):
            bits.append(f"Created: {r['created_at']}")
        self.source_label.setText("<br>".join(bits) if bits else "")

        self._loading = True
        try:
            self.editor.setPlainText(r.get("content") or "")
        finally:
            self._loading = False
        self.editor.setEnabled(True)
        self.rename_btn.setEnabled(True)
        self.delete_btn.setEnabled(True)
        self._set_dirty(False)

    # -----------------------------------------------------------------
    #  Edit state
    # -----------------------------------------------------------------

    def _on_editor_changed(self) -> None:
        if self._loading or self._current_id is None:
            return
        if not self._dirty:
            self._set_dirty(True)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty
        self.save_btn.setEnabled(dirty)
        self.cancel_btn.setEnabled(dirty)
        self.dirty_label.setText("Unsaved changes" if dirty else "")

    def _save_edits(self) -> None:
        if self._current_id is None:
            return
        try:
            resumes.update_resume_content(
                self._current_id, self.editor.toPlainText()
            )
        except Exception:
            log.exception("Could not save resume content")
            QMessageBox.warning(
                self, "Save Failed",
                "Could not save the resume. See debug.log for details.",
            )
            return
        self._set_dirty(False)
        # Re-render so the "Last edited" timestamp updates.
        self._show_resume(self._current_id)

    def _cancel_edits(self) -> None:
        if self._current_id is None or not self._dirty:
            return
        if QMessageBox.question(
            self, "Discard Edits",
            "Discard your unsaved changes and reload the saved resume?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._show_resume(self._current_id)

    # -----------------------------------------------------------------
    #  Resume CRUD
    # -----------------------------------------------------------------

    def _import_resume(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Resume", "", _FILE_FILTER,
        )
        if not path:
            return
        try:
            new_id = resumes.import_resume_from_file(path)
        except (ValueError, RuntimeError) as exc:
            log.warning("Resume import failed: %s", exc)
            QMessageBox.warning(self, "Import Failed", str(exc))
            return
        except Exception:
            log.exception("Unexpected error importing resume")
            QMessageBox.critical(
                self, "Import Failed",
                "An unexpected error occurred. See debug.log for details.",
            )
            return
        self.refresh()
        self._select_id(new_id)

    def _import_gdoc(self) -> None:
        # Two-step prompt: URL first, then a chance to override the
        # default name (which is just the doc id).
        url, ok = QInputDialog.getText(
            self,
            "Import Google Doc",
            "Paste the URL of a Google Doc that is shared with "
            "'Anyone with the link':",
            QLineEdit.Normal,
            "",
        )
        if not ok or not url.strip():
            return
        # Default name suggestion -- the user can override.
        suggested_name, ok = QInputDialog.getText(
            self,
            "Resume Name",
            "Name for this resume:",
            QLineEdit.Normal,
            "Google Doc resume",
        )
        if not ok or not suggested_name.strip():
            return
        try:
            new_id = resumes.import_resume_from_gdoc(url, suggested_name)
        except (ValueError, RuntimeError) as exc:
            log.warning("Google Doc import failed: %s", exc)
            QMessageBox.warning(self, "Import Failed", str(exc))
            return
        except Exception:
            log.exception("Unexpected error importing Google Doc")
            QMessageBox.critical(
                self, "Import Failed",
                "An unexpected error occurred. See debug.log for details.",
            )
            return
        self.refresh()
        self._select_id(new_id)

    def _add_resume(self) -> None:
        name, ok = QInputDialog.getText(self, "Add Resume", "Resume name:")
        if not ok or not name.strip():
            return
        try:
            new_id = resumes.create_resume(name)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        self.refresh()
        self._select_id(new_id)

    def _rename_resume(self) -> None:
        if self._current_id is None:
            return
        r = resumes.get_resume(self._current_id)
        if not r:
            return
        new_name, ok = QInputDialog.getText(
            self, "Rename Resume", "New name:",
            QLineEdit.Normal, r["name"]
        )
        if not ok or not new_name.strip():
            return
        try:
            resumes.rename_resume(self._current_id, new_name)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        # Re-render the right pane explicitly: refresh() rebuilds the
        # list and re-selects the same id, but selecting an
        # already-current row doesn't fire itemSelectionChanged so the
        # name label would otherwise stay stale.
        self.refresh()
        self._select_id(self._current_id)
        self._show_resume(self._current_id)

    def _delete_resume(self) -> None:
        if self._current_id is None:
            return
        r = resumes.get_resume(self._current_id)
        if not r:
            return
        if QMessageBox.warning(
            self, "Delete Resume",
            f"Delete the resume {r['name']!r}?\n\n"
            "This removes the database record. The original file on "
            "disk (if any) is not touched.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        resumes.delete_resume(self._current_id)
        self._current_id = None
        self._set_dirty(False)
        self.refresh()
