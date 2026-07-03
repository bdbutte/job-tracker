# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Community tab.

Two side-by-side panels managing two tables: ``accomplishments`` and
``volunteer_positions``. Same shape, different content.

  +-------------------------+-------------------------+
  |  Accomplishments        |  Volunteer Positions    |
  |   * Eagle Scout         |   * Habitat board       |
  |   * Marathon finisher   |   * Tutoring at library |
  |                         |                         |
  |  [Add…][Edit…][Delete]  |  [Add…][Edit…][Delete]  |
  +-------------------------+-------------------------+

The Compose tab's Community section reads from these tables and renders
the selected items into the generated markdown.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QPushButton, QSplitter, QVBoxLayout, QWidget)

import db
import logger

log = logger.get_logger("community_tab")


class _CommunityItemDialog(QDialog):
    """Add or edit one (title, description) pair.

    Used for both accomplishments and volunteer positions; the only
    visible difference is the dialog title, which the caller passes
    via ``window_title``.
    """

    def __init__(
        self,
        parent=None,
        window_title: str = "Item",
        title: str = "",
        description: str = "",
    ):
        super().__init__(parent)
        self.setWindowTitle(window_title)
        self.resize(520, 360)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.title_edit = QLineEdit(title)
        self.title_edit.setPlaceholderText(
            "Short label (e.g. Eagle Scout, Marathon finisher)"
        )
        form.addRow("Title:", self.title_edit)
        layout.addLayout(form)

        layout.addWidget(QLabel("Description:"))
        self.desc_edit = QPlainTextEdit()
        self.desc_edit.setPlainText(description)
        self.desc_edit.setPlaceholderText(
            "What you'd like the model to know about this. A few "
            "sentences is usually enough."
        )
        layout.addWidget(self.desc_edit, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_accept(self) -> None:
        if not self.title_edit.text().strip():
            QMessageBox.warning(
                self, "Title required",
                "Please enter a title so this item shows up in the list.",
            )
            return
        if not self.desc_edit.toPlainText().strip():
            QMessageBox.warning(
                self, "Description required",
                "Please enter a description.",
            )
            return
        self.accept()

    def values(self) -> tuple:
        return (
            self.title_edit.text().strip(),
            self.desc_edit.toPlainText().rstrip(),
        )


class _CommunityPanel(QWidget):
    """One CRUD panel bound to one community table.

    Encapsulates the list widget, the three buttons, and the dialog
    interaction. Two of these get instantiated by ``CommunityTab`` --
    one for accomplishments, one for volunteer positions.
    """

    def __init__(
        self,
        table: str,
        heading: str,
        singular: str,
        parent=None,
    ):
        super().__init__(parent)
        self._table = table
        self._singular = singular   # used in dialog/confirmation copy

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel(f"<b>{heading}</b>"))

        self.list_widget = QListWidget()
        self.list_widget.itemDoubleClicked.connect(
            lambda _i: self._edit_item()
        )
        self.list_widget.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.list_widget, 1)

        button_row = QHBoxLayout()
        self.add_btn = QPushButton("Add…")
        self.add_btn.clicked.connect(self._add_item)
        button_row.addWidget(self.add_btn)
        self.edit_btn = QPushButton("Edit…")
        self.edit_btn.clicked.connect(self._edit_item)
        button_row.addWidget(self.edit_btn)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setProperty("destructive", True)
        self.delete_btn.clicked.connect(self._delete_item)
        button_row.addWidget(self.delete_btn)
        button_row.addStretch(1)
        layout.addLayout(button_row)

        self.reload()

    # -- list reload ----------------------------------------------------

    def reload(self) -> None:
        """Repopulate the list, preserving the selected id if possible."""
        prev_id = self._selected_id()
        self.list_widget.blockSignals(True)
        try:
            self.list_widget.clear()
            for row in db.list_community_items(self._table):
                item = QListWidgetItem(row["title"])
                item.setData(Qt.UserRole, row["id"])
                # Tooltip: first chunk of description, helps disambiguate.
                preview = (row["description"] or "")[:200]
                item.setToolTip(preview)
                self.list_widget.addItem(item)
                if prev_id is not None and row["id"] == prev_id:
                    self.list_widget.setCurrentItem(item)
        finally:
            self.list_widget.blockSignals(False)
        self._update_buttons()

    def _selected_id(self) -> Optional[int]:
        item = self.list_widget.currentItem()
        return None if item is None else item.data(Qt.UserRole)

    def _update_buttons(self) -> None:
        has = self._selected_id() is not None
        self.edit_btn.setEnabled(has)
        self.delete_btn.setEnabled(has)

    # -- CRUD -----------------------------------------------------------

    def _add_item(self) -> None:
        dlg = _CommunityItemDialog(self, window_title=f"Add {self._singular}")
        if dlg.exec() == QDialog.Accepted:
            title, desc = dlg.values()
            try:
                new_id = db.add_community_item(self._table, title, desc)
            except Exception as exc:
                log.exception("Could not add %s", self._table)
                QMessageBox.critical(self, "Could Not Save", str(exc))
                return
            self.reload()
            # Select the newly-added row.
            for i in range(self.list_widget.count()):
                if self.list_widget.item(i).data(Qt.UserRole) == new_id:
                    self.list_widget.setCurrentRow(i)
                    break

    def _edit_item(self) -> None:
        iid = self._selected_id()
        if iid is None:
            return
        row = db.get_community_item(self._table, iid)
        if not row:
            return
        dlg = _CommunityItemDialog(
            self,
            window_title=f"Edit {self._singular}",
            title=row.get("title") or "",
            description=row.get("description") or "",
        )
        if dlg.exec() == QDialog.Accepted:
            title, desc = dlg.values()
            try:
                db.update_community_item(self._table, iid, title, desc)
            except Exception as exc:
                log.exception("Could not update %s", self._table)
                QMessageBox.critical(self, "Could Not Save", str(exc))
                return
            self.reload()

    def _delete_item(self) -> None:
        iid = self._selected_id()
        if iid is None:
            return
        row = db.get_community_item(self._table, iid)
        title = (row or {}).get("title") or f"this {self._singular.lower()}"
        if QMessageBox.question(
            self, f"Delete {self._singular}",
            f"Delete “{title}”?\n\n"
            "If it's currently ticked on the Compose tab, that "
            "selection will be cleared.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        db.delete_community_item(self._table, iid)
        self.reload()


class CommunityTab(QWidget):
    """Top-level Community tab: two CRUD panels side by side."""

    def __init__(self, parent=None):
        super().__init__(parent)
        log.debug("Constructing CommunityTab")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        outer.addWidget(QLabel(
            "<i>Maintain two libraries of content the model can draw on "
            "when composing application materials. Tick items on the "
            "Compose tab to fold them into the generated markdown.</i>"
        ))

        splitter = QSplitter(Qt.Horizontal)
        outer.addWidget(splitter, 1)

        self.accomplishments_panel = _CommunityPanel(
            table="accomplishments",
            heading="Accomplishments",
            singular="Accomplishment",
        )
        splitter.addWidget(self.accomplishments_panel)

        self.volunteers_panel = _CommunityPanel(
            table="volunteer_positions",
            heading="Volunteer positions",
            singular="Volunteer position",
        )
        splitter.addWidget(self.volunteers_panel)

        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)

    # -- external ------------------------------------------------------

    def refresh(self) -> None:
        """Reload both lists. Called when the tab becomes visible."""
        self.accomplishments_panel.reload()
        self.volunteers_panel.reload()
