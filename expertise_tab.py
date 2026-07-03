# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Expertise tab -- manage domain expertise documents.

Layout::

    +-----------------+----------------------------------------+
    |  Domain list    |     Section heading [edit] [delete]    |
    |                 |       [ ] entry text                   |
    | + Import file   |       [x] highlighted entry            |
    | + Add manual    |       ...                              |
    | - Delete        |     Section heading                    |
    |                 |       ...                              |
    | (toolbar above) |                                        |
    +-----------------+----------------------------------------+
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox,
                               QDialog, QDialogButtonBox, QFileDialog,
                               QFrame, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QSplitter,
                               QToolButton, QVBoxLayout, QWidget)

import db
import domains
import logger

log = logger.get_logger("expertise")


# ============================================================
# Helpers
# ============================================================

class _WrappingLabel(QLabel):
    """A QLabel that actually reports its wrapped height to layouts.

    Stock ``QLabel.setWordWrap(True)`` is unreliable inside nested
    layouts: Qt's layout engine asks for a size hint *before* the label
    has been allocated a width, so the hint reflects the unwrapped
    one-line height. Multi-line text then gets clipped by whatever
    sits below it.

    This subclass overrides the size-hint protocol so that once the
    label has been given a width by its parent, it reports the height
    needed to fit the wrapped text at that width. Combined with a
    size-policy that has heightForWidth enabled (set by callers), this
    gives reliable multi-line rendering.
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        sp = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.MinimumExpanding)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        # Subtract the margins set by any stylesheet padding so we
        # measure against the *actual* content area.  fontMetrics
        # gives us a tight bound on what each wrapped line will need.
        fm = self.fontMetrics()
        margins = self.contentsMargins()
        usable = max(width - margins.left() - margins.right(), 1)
        rect = fm.boundingRect(
            0, 0, usable, 0,
            Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop,
            self.text(),
        )
        return rect.height() + margins.top() + margins.bottom()

    def sizeHint(self):
        # Default sizeHint based on the current width if we have one,
        # otherwise on the parent's width (or 400 as a last resort).
        w = self.width() if self.width() > 0 else 400
        return self.minimumSizeHint().expandedTo(
            type(self.minimumSizeHint())(w, self.heightForWidth(w))
        )

    def minimumSizeHint(self):
        # Minimum width is roughly the longest unbreakable word so the
        # label always renders something even when squeezed.
        fm = self.fontMetrics()
        words = (self.text() or "").split()
        longest = max(words, key=len, default="")
        from PySide6.QtCore import QSize
        return QSize(fm.horizontalAdvance(longest) + 8, fm.lineSpacing())

    def resizeEvent(self, event):
        # When our width changes, our height-for-width does too.
        # Tell the layout system to re-poll us.
        super().resizeEvent(event)
        self.updateGeometry()


# ============================================================
# Dialogs
# ============================================================

class _EntryDialog(QDialog):
    """Add or edit an entry."""

    def __init__(self, parent=None, initial: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Entry")
        self.resize(480, 220)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Entry text:"))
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
# Section widget
# ============================================================

class _SectionWidget(QWidget):
    """Renders one section: a heading row with edit/delete/add-entry
    buttons, and a vertical list of entry-rows below.
    """

    changed = Signal()    # emitted whenever the section is modified

    def __init__(self, section: dict, parent=None):
        super().__init__(parent)
        self._section = section
        self._building = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(4)

        header = QHBoxLayout()
        self.heading_label = QLabel(section["heading"])
        f = QFont()
        f.setBold(True)
        f.setPointSize(self.heading_label.font().pointSize() + 1)
        self.heading_label.setFont(f)
        self.heading_label.setStyleSheet(
            "QLabel { color: #1f3864; padding: 4px 0; }"
        )
        header.addWidget(self.heading_label)
        header.addStretch(1)

        self.edit_heading_btn = QToolButton()
        self.edit_heading_btn.setText("Edit Heading")
        self.edit_heading_btn.clicked.connect(self._edit_heading)
        header.addWidget(self.edit_heading_btn)

        self.add_entry_btn = QToolButton()
        self.add_entry_btn.setText("+ Entry")
        self.add_entry_btn.clicked.connect(self._add_entry)
        header.addWidget(self.add_entry_btn)

        self.delete_section_btn = QToolButton()
        self.delete_section_btn.setText("Delete Section")
        self.delete_section_btn.setProperty("destructive", True)
        self.delete_section_btn.clicked.connect(self._delete_section)
        header.addWidget(self.delete_section_btn)
        layout.addLayout(header)

        rule = QFrame()
        rule.setFrameShape(QFrame.HLine)
        rule.setFrameShadow(QFrame.Sunken)
        layout.addWidget(rule)

        # Entries.
        self._entries_layout = QVBoxLayout()
        self._entries_layout.setContentsMargins(16, 0, 0, 0)
        self._entries_layout.setSpacing(2)
        layout.addLayout(self._entries_layout)
        self._render_entries()
        self._building = False

    def _render_entries(self) -> None:
        # Clear existing rows.
        while self._entries_layout.count():
            item = self._entries_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not self._section.get("entries"):
            empty = QLabel("<i>No entries yet. Click '+ Entry' to add one.</i>")
            empty.setStyleSheet("color: #888;")
            self._entries_layout.addWidget(empty)
            return

        for entry in self._section["entries"]:
            row = self._build_entry_row(entry)
            self._entries_layout.addWidget(row)

    def _build_entry_row(self, entry: dict) -> QWidget:
        w = QWidget()
        # The row's height depends on its content (the QLabel below
        # wraps and grows), so we mark the row itself as
        # MinimumExpanding vertically and enable height-for-width so
        # the QVBoxLayout that owns us actually allocates the wrapped
        # height instead of squashing the row to one line.
        sp_row = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.MinimumExpanding)
        sp_row.setHeightForWidth(True)
        w.setSizePolicy(sp_row)

        h = QHBoxLayout(w)
        h.setContentsMargins(0, 4, 0, 4)
        h.setSpacing(6)
        # Top-align so the checkbox and buttons stay at the first line
        # of a wrapped multi-line entry rather than floating in the
        # vertical centre of a tall row.
        h.setAlignment(Qt.AlignTop)

        check = QCheckBox()
        check.setChecked(bool(entry["highlighted"]))
        check.setToolTip("Highlight this entry for export to a cover letter / AI prompt")
        check.toggled.connect(
            lambda val, eid=entry["id"]: self._toggle_highlight(eid, val)
        )
        h.addWidget(check, 0, Qt.AlignTop)

        # Use a custom wrapping label that reports its true wrapped
        # height to the parent layout. The default QLabel +
        # setWordWrap(True) combination is famously unreliable inside
        # nested layouts: Qt sometimes lays out using the unwrapped
        # one-line height first, which clips the bottom of multi-line
        # entries.
        text = _WrappingLabel(entry["content"])
        if entry["highlighted"]:
            text.setStyleSheet(
                "background-color: #fff59d; padding: 4px; border-radius: 2px;"
            )
        else:
            text.setStyleSheet("padding: 4px;")
        h.addWidget(text, 1)

        edit_btn = QToolButton()
        edit_btn.setText("Edit")
        edit_btn.clicked.connect(
            lambda _=False, eid=entry["id"], current=entry["content"]:
                self._edit_entry(eid, current)
        )
        h.addWidget(edit_btn, 0, Qt.AlignTop)

        del_btn = QToolButton()
        del_btn.setText("✕")
        del_btn.setToolTip("Delete this entry")
        del_btn.setProperty("destructive", True)
        del_btn.clicked.connect(
            lambda _=False, eid=entry["id"]: self._delete_entry(eid)
        )
        h.addWidget(del_btn, 0, Qt.AlignTop)
        return w

    def _toggle_highlight(self, entry_id: int, highlighted: bool) -> None:
        domains.set_entry_highlighted(entry_id, highlighted)
        self.changed.emit()

    def _edit_heading(self) -> None:
        new_text, ok = QInputDialog.getText(
            self, "Edit Heading", "Section heading:",
            QLineEdit.Normal, self._section["heading"]
        )
        if not ok:
            return
        try:
            domains.update_section_heading(self._section["id"], new_text)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        self.changed.emit()

    def _delete_section(self) -> None:
        if QMessageBox.question(
            self, "Delete Section",
            f"Delete the '{self._section['heading']}' section "
            f"and all its entries?",
        ) != QMessageBox.Yes:
            return
        domains.delete_section(self._section["id"])
        self.changed.emit()

    def _add_entry(self) -> None:
        dlg = _EntryDialog(self)
        if dlg.exec() != QDialog.Accepted or not dlg.text():
            return
        try:
            domains.add_entry(self._section["id"], dlg.text())
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        self.changed.emit()

    def _edit_entry(self, entry_id: int, current: str) -> None:
        dlg = _EntryDialog(self, initial=current)
        if dlg.exec() != QDialog.Accepted or not dlg.text():
            return
        try:
            domains.update_entry(entry_id, dlg.text())
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        self.changed.emit()

    def _delete_entry(self, entry_id: int) -> None:
        if QMessageBox.question(
            self, "Delete Entry", "Delete this entry?",
        ) != QMessageBox.Yes:
            return
        domains.delete_entry(entry_id)
        self.changed.emit()


# ============================================================
# Tab
# ============================================================

class ExpertiseTab(QWidget):
    """Top-level Expertise tab."""

    def __init__(self, parent=None):
        super().__init__(parent)
        log.debug("Constructing ExpertiseTab")

        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        splitter = QSplitter(Qt.Horizontal)
        outer.addWidget(splitter, 1)

        # ---- Left: domain list + actions --------------------------------
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)

        left_layout.addWidget(QLabel("<b>Domains</b>"))
        self.domain_list = QListWidget()
        self.domain_list.itemSelectionChanged.connect(self._on_domain_selected)
        left_layout.addWidget(self.domain_list, 1)

        button_row = QHBoxLayout()
        self.import_btn = QPushButton("Import…")
        self.import_btn.setToolTip("Import a 'Domain - <name>.docx' file")
        self.import_btn.clicked.connect(self._import_domain)
        button_row.addWidget(self.import_btn)

        self.add_btn = QPushButton("Add…")
        self.add_btn.setToolTip("Create an empty domain manually")
        self.add_btn.clicked.connect(self._add_domain)
        button_row.addWidget(self.add_btn)
        left_layout.addLayout(button_row)

        button_row2 = QHBoxLayout()
        self.rename_btn = QPushButton("Rename")
        self.rename_btn.clicked.connect(self._rename_domain)
        button_row2.addWidget(self.rename_btn)

        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setProperty("destructive", True)
        self.delete_btn.clicked.connect(self._delete_domain)
        button_row2.addWidget(self.delete_btn)
        left_layout.addLayout(button_row2)

        splitter.addWidget(left)

        # ---- Right: header + scrollable section list --------------------
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)

        header_row = QHBoxLayout()
        self.domain_header = QLabel("<i>Select or create a domain.</i>")
        f = QFont()
        f.setPointSize(self.domain_header.font().pointSize() + 2)
        f.setBold(True)
        self.domain_header.setFont(f)
        header_row.addWidget(self.domain_header, 1)

        self.add_section_btn = QPushButton("+ Section")
        self.add_section_btn.clicked.connect(self._add_section)
        header_row.addWidget(self.add_section_btn)

        # Select All / Clear operate on every entry in the selected
        # domain (across all sections). They flip the same persisted
        # "highlighted" flag the per-entry checkboxes use, so the
        # selection survives between sessions automatically -- it's a
        # DB column, not in-memory UI state.
        self.select_all_btn = QPushButton("Select All")
        self.select_all_btn.setToolTip(
            "Highlight every entry in this domain"
        )
        self.select_all_btn.clicked.connect(self._select_all_entries)
        header_row.addWidget(self.select_all_btn)

        self.clear_all_btn = QPushButton("Clear")
        self.clear_all_btn.setToolTip(
            "Un-highlight every entry in this domain"
        )
        self.clear_all_btn.clicked.connect(self._clear_all_entries)
        header_row.addWidget(self.clear_all_btn)

        self.copy_btn = QPushButton("Copy Highlights")
        self.copy_btn.setToolTip(
            "Copy every highlighted entry to the clipboard\n"
            "(formatted for pasting into a cover letter or AI prompt)"
        )
        self.copy_btn.clicked.connect(self._copy_highlights)
        header_row.addWidget(self.copy_btn)
        right_layout.addLayout(header_row)

        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet("color: #555; padding: 2px 0;")
        right_layout.addWidget(self.summary_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self._scroll_inner = QWidget()
        self._scroll_layout = QVBoxLayout(self._scroll_inner)
        self._scroll_layout.setContentsMargins(8, 4, 8, 4)
        self._scroll_layout.addStretch(1)
        self.scroll.setWidget(self._scroll_inner)
        right_layout.addWidget(self.scroll, 1)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([240, 900])

        self._update_button_state()
        self.refresh()

    # -----------------------------------------------------------------
    #  External
    # -----------------------------------------------------------------

    def refresh(self) -> None:
        """Reload the domain list from the database."""
        previously_selected = self._selected_domain_id()
        self.domain_list.clear()
        for d in domains.list_domains():
            item = QListWidgetItem(d["name"])
            item.setData(Qt.UserRole, d["id"])
            self.domain_list.addItem(item)

        if previously_selected is not None:
            self._select_domain_id(previously_selected)
        elif self.domain_list.count() > 0:
            self.domain_list.setCurrentRow(0)
        else:
            self._render_domain(None)
        self._update_button_state()

    # -----------------------------------------------------------------
    #  Selection helpers
    # -----------------------------------------------------------------

    def _selected_domain_id(self) -> Optional[int]:
        item = self.domain_list.currentItem()
        return None if item is None else item.data(Qt.UserRole)

    def _select_domain_id(self, domain_id: int) -> None:
        for i in range(self.domain_list.count()):
            if self.domain_list.item(i).data(Qt.UserRole) == domain_id:
                self.domain_list.setCurrentRow(i)
                return
        self._render_domain(None)

    def _update_button_state(self) -> None:
        has_selection = self._selected_domain_id() is not None
        self.rename_btn.setEnabled(has_selection)
        self.delete_btn.setEnabled(has_selection)
        self.add_section_btn.setEnabled(has_selection)
        self.select_all_btn.setEnabled(has_selection)
        self.clear_all_btn.setEnabled(has_selection)
        self.copy_btn.setEnabled(has_selection)

    # -----------------------------------------------------------------
    #  Domain-list actions
    # -----------------------------------------------------------------

    def _on_domain_selected(self) -> None:
        domain_id = self._selected_domain_id()
        self._render_domain(domain_id)
        self._update_button_state()

    def _import_domain(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Domain Document",
            "", "Word documents (*.docx *.doc)",
        )
        if not path:
            return
        try:
            domain_id = domains.import_domain_from_file(path)
        except (ValueError, RuntimeError) as exc:
            log.warning("Import failed: %s", exc)
            QMessageBox.warning(self, "Import Failed", str(exc))
            return
        except Exception:
            log.exception("Unexpected error importing domain")
            QMessageBox.critical(
                self, "Import Failed",
                "An unexpected error occurred. See debug.log for details.",
            )
            return
        self.refresh()
        self._select_domain_id(domain_id)

    def _add_domain(self) -> None:
        name, ok = QInputDialog.getText(
            self, "Add Domain", "Domain name:"
        )
        if not ok or not name.strip():
            return
        try:
            domain_id = domains.create_domain(name)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        self.refresh()
        self._select_domain_id(domain_id)

    def _rename_domain(self) -> None:
        domain_id = self._selected_domain_id()
        if domain_id is None:
            return
        domain = domains.get_domain(domain_id)
        if not domain:
            return
        name, ok = QInputDialog.getText(
            self, "Rename Domain", "New name:",
            QLineEdit.Normal, domain["name"]
        )
        if not ok or not name.strip():
            return
        try:
            domains.rename_domain(domain_id, name)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        self.refresh()
        self._select_domain_id(domain_id)

    def _delete_domain(self) -> None:
        domain_id = self._selected_domain_id()
        if domain_id is None:
            return
        domain = domains.get_domain(domain_id)
        if not domain:
            return
        if QMessageBox.warning(
            self, "Delete Domain",
            f"Delete the domain '{domain['name']}' and all its sections "
            f"and entries?\n\nThis cannot be undone.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        domains.delete_domain(domain_id)
        log.info("User deleted domain id=%d", domain_id)
        self.refresh()

    # -----------------------------------------------------------------
    #  Section/entry rendering
    # -----------------------------------------------------------------

    def _render_domain(self, domain_id: Optional[int]) -> None:
        # Remove every widget from the scroll layout except the trailing
        # stretch.
        while self._scroll_layout.count() > 1:
            item = self._scroll_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if domain_id is None:
            self.domain_header.setText("<i>Select or create a domain.</i>")
            self.summary_label.setText("")
            return

        domain = domains.get_domain(domain_id)
        if not domain:
            self.domain_header.setText("<i>Domain not found.</i>")
            self.summary_label.setText("")
            return

        self.domain_header.setText(domain["name"])
        sections = domains.get_sections(domain_id)
        total_entries = sum(len(s["entries"]) for s in sections)
        highlighted = sum(
            1 for s in sections for e in s["entries"] if e["highlighted"]
        )
        self.summary_label.setText(
            f"{len(sections)} section(s), {total_entries} entr(y/ies), "
            f"{highlighted} highlighted"
        )

        for section in sections:
            sw = _SectionWidget(section)
            sw.changed.connect(self._on_section_changed)
            # Insert before the trailing stretch.
            self._scroll_layout.insertWidget(
                self._scroll_layout.count() - 1, sw
            )

        if not sections:
            empty = QLabel(
                "<i>This domain has no sections yet. "
                "Click '+ Section' or import a file.</i>"
            )
            empty.setStyleSheet("color: #888; padding: 8px;")
            self._scroll_layout.insertWidget(
                self._scroll_layout.count() - 1, empty
            )

    def _on_section_changed(self) -> None:
        # Section widget changed something -- re-render to pick up new
        # state and refresh counts.
        self._render_domain(self._selected_domain_id())

    def _add_section(self) -> None:
        domain_id = self._selected_domain_id()
        if domain_id is None:
            return
        heading, ok = QInputDialog.getText(
            self, "Add Section", "Section heading:"
        )
        if not ok or not heading.strip():
            return
        try:
            domains.add_section(domain_id, heading)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid", str(exc))
            return
        self._render_domain(domain_id)

    def _select_all_entries(self) -> None:
        self._set_all_highlighted(True)

    def _clear_all_entries(self) -> None:
        self._set_all_highlighted(False)

    def _set_all_highlighted(self, highlighted: bool) -> None:
        domain_id = self._selected_domain_id()
        if domain_id is None:
            return
        n = domains.set_all_entries_highlighted(domain_id, highlighted)
        log.info(
            "%s %d entr(y/ies) in domain id=%d",
            "Highlighted" if highlighted else "Cleared", n, domain_id,
        )
        # Re-render so the checkboxes and highlight styling update.
        # The Compose tab reads these selections fresh from the DB
        # each time it's shown, so no signal wiring is needed -- the
        # persisted highlighted flag is the single source of truth.
        self._render_domain(domain_id)

    def _copy_highlights(self) -> None:
        domain_id = self._selected_domain_id()
        if domain_id is None:
            return
        # Count highlighted entries directly rather than parsing the export.
        sections = domains.get_sections(domain_id)
        count = sum(
            1 for s in sections for e in s["entries"] if e["highlighted"]
        )
        if count == 0:
            QMessageBox.information(
                self, "Nothing Highlighted",
                "No entries are highlighted in this domain.\n\n"
                "Tick the checkbox next to any entry to highlight it.",
            )
            return
        text = domains.get_highlighted_export(domain_id)
        QGuiApplication.clipboard().setText(text)
        QMessageBox.information(
            self, "Copied",
            f"{count} highlighted entr(y/ies) copied to the clipboard.",
        )
