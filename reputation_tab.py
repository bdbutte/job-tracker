# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Reputation tab -- manage talking-point snippets.

Layout::

    +----------------------------------------------------------------+
    |  [Import file]  [Add snippet]   Filter: [____]  [Copy Highl.]  |
    +----------------------------------------------------------------+
    |  [x] Snippet body, wraps as needed.                  Edit  ✕   |
    |  [ ] Another snippet here.                           Edit  ✕   |
    |  ...                                                           |
    +----------------------------------------------------------------+
"""
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QScrollArea,
                               QSizePolicy, QToolButton, QVBoxLayout,
                               QWidget)

import logger
import reputation

log = logger.get_logger("reputation_tab")


# ============================================================
# Dialogs
# ============================================================

class _SnippetDialog(QDialog):
    """Add or edit a snippet."""

    def __init__(self, parent=None, initial: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Snippet")
        self.resize(520, 220)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Snippet text:"))
        self.editor = QPlainTextEdit()
        self.editor.setPlainText(initial)
        layout.addWidget(self.editor, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def text(self) -> str:
        return self.editor.toPlainText().strip()


# ============================================================
# Tab
# ============================================================

class ReputationTab(QWidget):
    """Top-level Reputation tab."""

    def __init__(self, parent=None):
        super().__init__(parent)
        log.debug("Constructing ReputationTab")
        self._filter_text = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        # ---- Toolbar -----------------------------------------------------
        toolbar = QHBoxLayout()
        self.import_btn = QPushButton("Import…")
        self.import_btn.setToolTip(
            "Import a flat .docx of talking points (one snippet per line)."
        )
        self.import_btn.clicked.connect(self._import_file)
        toolbar.addWidget(self.import_btn)

        self.add_btn = QPushButton("Add Snippet…")
        self.add_btn.clicked.connect(self._add_snippet)
        toolbar.addWidget(self.add_btn)

        toolbar.addSpacing(12)
        toolbar.addWidget(QLabel("Filter:"))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Type to narrow the list…")
        self.filter_edit.textChanged.connect(self._on_filter_changed)
        toolbar.addWidget(self.filter_edit, 1)

        self.copy_btn = QPushButton("Copy Highlights")
        self.copy_btn.setToolTip(
            "Copy every highlighted snippet to the clipboard"
        )
        self.copy_btn.clicked.connect(self._copy_highlights)
        toolbar.addWidget(self.copy_btn)
        outer.addLayout(toolbar)

        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet("color: #555; padding: 2px 0;")
        outer.addWidget(self.summary_label)

        # ---- Scrollable list of rows ------------------------------------
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self._scroll_inner = QWidget()
        self._scroll_layout = QVBoxLayout(self._scroll_inner)
        self._scroll_layout.setContentsMargins(8, 4, 8, 4)
        self._scroll_layout.setSpacing(2)
        self._scroll_layout.addStretch(1)
        self.scroll.setWidget(self._scroll_inner)
        outer.addWidget(self.scroll, 1)

        self.refresh()

    # -----------------------------------------------------------------
    #  External
    # -----------------------------------------------------------------

    def refresh(self) -> None:
        # Drop existing rows.
        while self._scroll_layout.count() > 1:
            item = self._scroll_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        all_snippets = reputation.list_snippets()
        filter_lower = self._filter_text.lower().strip()
        if filter_lower:
            visible = [
                s for s in all_snippets
                if filter_lower in s["content"].lower()
            ]
        else:
            visible = list(all_snippets)

        total = len(all_snippets)
        highlighted = sum(1 for s in all_snippets if s["highlighted"])
        if filter_lower:
            self.summary_label.setText(
                f"Showing {len(visible)} of {total} snippet(s); "
                f"{highlighted} highlighted overall."
            )
        else:
            self.summary_label.setText(
                f"{total} snippet(s); {highlighted} highlighted."
            )

        if not visible:
            empty = QLabel(
                "<i>No snippets to show. "
                "Import a talking-points document or click Add Snippet.</i>"
            )
            empty.setStyleSheet("color: #888; padding: 12px;")
            empty.setWordWrap(True)
            self._scroll_layout.insertWidget(
                self._scroll_layout.count() - 1, empty
            )
            return

        for snippet in visible:
            row = self._build_row(snippet)
            self._scroll_layout.insertWidget(
                self._scroll_layout.count() - 1, row
            )

    # -----------------------------------------------------------------
    #  Row construction
    # -----------------------------------------------------------------

    def _build_row(self, snippet: dict) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 1, 0, 1)

        check = QCheckBox()
        check.setChecked(bool(snippet["highlighted"]))
        check.setToolTip("Highlight this snippet for export")
        check.toggled.connect(
            lambda val, sid=snippet["id"]: self._toggle_highlight(sid, val)
        )
        h.addWidget(check)

        text = QLabel(snippet["content"])
        text.setWordWrap(True)
        text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if snippet["highlighted"]:
            text.setStyleSheet(
                "background-color: #fff59d; padding: 4px; border-radius: 2px;"
            )
        else:
            text.setStyleSheet("padding: 4px;")
        h.addWidget(text, 1)

        edit_btn = QToolButton()
        edit_btn.setText("Edit")
        edit_btn.clicked.connect(
            lambda _=False, sid=snippet["id"], current=snippet["content"]:
                self._edit_snippet(sid, current)
        )
        h.addWidget(edit_btn)

        del_btn = QToolButton()
        del_btn.setText("✕")
        del_btn.setToolTip("Delete this snippet")
        del_btn.setProperty("destructive", True)
        del_btn.clicked.connect(
            lambda _=False, sid=snippet["id"]: self._delete_snippet(sid)
        )
        h.addWidget(del_btn)
        return w

    # -----------------------------------------------------------------
    #  Handlers
    # -----------------------------------------------------------------

    def _on_filter_changed(self, text: str) -> None:
        self._filter_text = text
        self.refresh()

    def _toggle_highlight(self, snippet_id: int, highlighted: bool) -> None:
        reputation.set_highlighted(snippet_id, highlighted)
        self.refresh()

    def _add_snippet(self) -> None:
        dlg = _SnippetDialog(self)
        if dlg.exec() != QDialog.Accepted or not dlg.text():
            return
        try:
            reputation.add_snippet(dlg.text())
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        self.refresh()

    def _edit_snippet(self, snippet_id: int, current: str) -> None:
        dlg = _SnippetDialog(self, initial=current)
        if dlg.exec() != QDialog.Accepted or not dlg.text():
            return
        try:
            reputation.update_snippet(snippet_id, dlg.text())
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        self.refresh()

    def _delete_snippet(self, snippet_id: int) -> None:
        if QMessageBox.question(
            self, "Delete Snippet", "Delete this snippet?",
        ) != QMessageBox.Yes:
            return
        reputation.delete_snippet(snippet_id)
        self.refresh()

    def _import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Talking-Points Document",
            "", "Word documents (*.docx *.doc)",
        )
        if not path:
            return
        try:
            result = reputation.import_from_file(path)
        except (ValueError, RuntimeError) as exc:
            log.warning("Reputation import failed: %s", exc)
            QMessageBox.warning(self, "Import Failed", str(exc))
            return
        except Exception:
            log.exception("Unexpected error importing reputation file")
            QMessageBox.critical(
                self, "Import Failed",
                "An unexpected error occurred. See debug.log for details.",
            )
            return
        self.refresh()
        QMessageBox.information(
            self, "Import Complete",
            f"Added {result['added']} snippet(s).\n"
            f"Skipped {result['skipped']} duplicate(s).",
        )

    def _copy_highlights(self) -> None:
        text = reputation.get_highlighted_export()
        if not text:
            QMessageBox.information(
                self, "Nothing Highlighted",
                "No snippets are highlighted yet.\n\n"
                "Tick the checkbox next to any snippet to highlight it.",
            )
            return
        QGuiApplication.clipboard().setText(text)
        # Count for the toast.
        count = sum(1 for s in reputation.list_snippets() if s["highlighted"])
        QMessageBox.information(
            self, "Copied",
            f"{count} highlighted snippet(s) copied to the clipboard.",
        )
