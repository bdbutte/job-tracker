# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Qt table model for the applications list."""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor, QFont


# (db key, header label, default width)
#
# The four status columns (I / O / R / G) live at the front, narrow
# and single-letter so the table doesn't get cluttered. Hovering the
# header reveals the full name via HEADER_TOOLTIPS below. Width 40
# is enough for "✓" plus padding without sort-arrow overlap.
#
# Order is deliberate: "positive progress" first (Interview, Offered),
# then "terminal-no" flags (Rejected, Ghosted). Scanning a row
# left-to-right tells you immediately how the application is going.
COLUMNS = [
    ("interview",              "I",                40),
    ("offered",                "O",                40),
    ("rejected",               "R",                40),
    ("ghosted",                "G",                40),
    ("company",                "Company",         200),
    ("job_title",              "Job Title",       220),
    ("earliest_created",       "Date Created",    140),
    ("cv_path",                "CV",              180),
    ("cover_letter_path",      "Cover Letter",    180),
    ("fit_assessment_path",    "Fit Assessment",  180),
    ("interview_guide_path",   "Interview Guide", 180),
]

# Columns whose underlying DB value is a 0/1 status flag rendered as
# a centered "✓" or blank. Grouped here so the data/flags methods
# can treat them uniformly.
STATUS_COLUMNS = {"interview", "offered", "rejected", "ghosted"}

# Header tooltips for the narrow single-letter status columns -- so
# users hovering "I" see "Interview", etc.
HEADER_TOOLTIPS = {
    "interview": "Interview",
    "offered":   "Offered",
    "rejected":  "Rejected",
    "ghosted":   "Ghosted",
}
# All columns whose value is a filesystem path to a document. Cells in
# these columns render the file's basename (instead of the full path)
# and double-click opens the file in the default OS application.
DOC_COLUMNS = {
    "cv_path",
    "cover_letter_path",
    "fit_assessment_path",
    "interview_guide_path",
}
LINK_COLUMNS: set[str] = set()
# Column index of the editable date cell. Looked up from COLUMNS above
# so this stays in sync if the order changes.
DATE_COLUMN_INDEX = next(
    i for i, (k, _, _) in enumerate(COLUMNS) if k == "earliest_created"
)


def _format_date(value: Any) -> str:
    if not value:
        return ""
    try:
        return datetime.fromisoformat(str(value)).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(value)


class ApplicationsModel(QAbstractTableModel):
    """Table model with one user-editable column (the creation date).

    Emits :attr:`dateOverrideChanged` when the user commits a new date
    so the controller can persist via ``db.set_date_override``. The
    model deliberately does NOT call into the db layer itself -- that
    would couple this module to db.py and make it harder to test in
    isolation. The MainWindow connects the signal to the persistence
    helper at construction time.
    """

    # (app_id, iso_string_or_None)
    dateOverrideChanged = Signal(int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: List[Dict[str, Any]] = []

    # -- data ----------------------------------------------------------------

    def set_rows(self, rows: List[Dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def get_row(self, row: int) -> Dict[str, Any]:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return {}

    def _effective_date(self, row_data: Dict[str, Any]) -> Optional[str]:
        """The date the user should see: override if set, else computed.

        Returning ``None`` means "no date known"; the caller should
        render that as an empty cell.
        """
        ov = row_data.get("date_created_override")
        if ov:
            return ov
        return row_data.get("earliest_created") or None

    # -- Qt overrides --------------------------------------------------------

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal:
            col_key = COLUMNS[section][0]
            if role == Qt.DisplayRole:
                return COLUMNS[section][1]
            # Surface the full name on hover for the single-letter
            # status columns. Other columns get no tooltip (the
            # header label is the full word already).
            if role == Qt.ToolTipRole and col_key in HEADER_TOOLTIPS:
                return HEADER_TOOLTIPS[col_key]
            return None
        if role == Qt.DisplayRole and orientation == Qt.Vertical:
            # Vertical (row-number) header. ``section + 1`` so the
            # user sees 1-indexed numbers. The view sees the
            # proxy-model row number, which means numbers track the
            # visible (sorted/filtered) order correctly -- row 1 is
            # always the topmost visible row.
            return str(section + 1)
        if role == Qt.TextAlignmentRole and orientation == Qt.Vertical:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def flags(self, index: QModelIndex):
        base = super().flags(index)
        if not index.isValid():
            return base
        # The Date Created cell is the only user-editable column.
        # Everything else stays read-only -- the three status columns
        # (Offered / Rejected / Ghosted) are toggled via the side
        # panel, not via in-table editing.
        if index.column() == DATE_COLUMN_INDEX:
            return base | Qt.ItemIsEditable
        return base

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        col_key = COLUMNS[index.column()][0]
        row_data = self._rows[index.row()]
        raw = row_data.get(col_key)

        if role in (Qt.DisplayRole, Qt.EditRole):
            if col_key in STATUS_COLUMNS:
                # All three status columns render the same way: a
                # centered "✓" when set, blank otherwise. EditRole
                # returns the underlying bool so future in-table
                # editing would Just Work.
                if role == Qt.EditRole:
                    return bool(raw)
                return "✓" if raw else ""
            if col_key == "earliest_created":
                effective = self._effective_date(row_data)
                if role == Qt.EditRole:
                    # Hand the delegate the ISO value verbatim; it
                    # parses it into a QDateTime.
                    return effective or ""
                return _format_date(effective)
            if raw is None:
                return ""
            if col_key in DOC_COLUMNS:
                return os.path.basename(str(raw)) if raw else ""
            return str(raw)

        # Italic + grey text on rows the user has marked as
        # finished-in-a-non-positive-way. Both Rejected and Ghosted
        # apply -- they're symmetric "no result" terminal states.
        # Offered does NOT grey the row (offers are good news; the
        # user wants those to stand out, not blend in).
        deprioritized = bool(row_data.get("rejected") or
                             row_data.get("ghosted"))
        if role == Qt.ForegroundRole:
            if deprioritized:
                return QColor("#8a8a8a")
        if role == Qt.FontRole:
            if deprioritized:
                f = QFont()
                f.setItalic(True)
                return f

        if role == Qt.TextAlignmentRole:
            if col_key in STATUS_COLUMNS:
                return int(Qt.AlignCenter)

        if role == Qt.ToolTipRole:
            if col_key in STATUS_COLUMNS:
                return HEADER_TOOLTIPS[col_key] if raw else ""
            if col_key == "earliest_created":
                # Surface both values when there's an override so the
                # user can see what the auto-computed date would have
                # been. Helpful when deciding whether to clear an
                # accidental override.
                ov = row_data.get("date_created_override")
                comp = row_data.get("earliest_created")
                if ov and comp and ov != comp:
                    return (
                        f"Edited by you: {_format_date(ov)}\n"
                        f"Auto-computed: {_format_date(comp)}\n"
                        "(double-click to edit; clear the field and "
                        "press Enter to revert to auto-computed)"
                    )
                if ov:
                    return f"Edited by you: {_format_date(ov)}"
                return ""
            if col_key in DOC_COLUMNS and raw:
                return str(raw)

        if role == Qt.UserRole:
            # Full underlying value -- used for double-click handling.
            return raw

        return None

    def setData(self, index: QModelIndex, value, role=Qt.EditRole) -> bool:
        """Commit an edit. Currently only the date column is writable.

        Empty value clears the override (row reverts to its computed
        ``earliest_created``). Non-empty value is parsed as ISO 8601
        and stored as the override.
        """
        if not index.isValid() or role != Qt.EditRole:
            return False
        if index.column() != DATE_COLUMN_INDEX:
            return False

        row = index.row()
        if not (0 <= row < len(self._rows)):
            return False
        row_data = self._rows[row]
        app_id = row_data.get("id")
        if app_id is None:
            return False

        # Normalize the new value. Three accepted shapes:
        #   * empty / None / whitespace          -> clear the override
        #   * ISO 8601 string                    -> store verbatim
        #   * QDateTime (delegate handed it back) -> serialise
        new_iso: Optional[str]
        if value is None:
            new_iso = None
        elif hasattr(value, "toString") and callable(value.toString):
            # QDateTime / QDate -- serialise to ISO. Empty/invalid
            # QDateTimes serialize to "" which we treat as "clear".
            s = value.toString(Qt.ISODate)
            new_iso = s or None
        else:
            s = str(value).strip()
            new_iso = s or None
        # Validate by attempting to parse non-empty values, so a typo
        # in a free-text edit doesn't silently land in the DB.
        if new_iso:
            try:
                datetime.fromisoformat(new_iso)
            except ValueError:
                return False

        # Update the in-memory row so the visible cell refreshes
        # immediately, then announce the change for persistence.
        row_data["date_created_override"] = new_iso
        self.dataChanged.emit(index, index, [Qt.DisplayRole, Qt.EditRole, Qt.ToolTipRole])
        self.dateOverrideChanged.emit(int(app_id), new_iso)
        return True


# ============================================================
# Date-edit delegate
# ============================================================

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import QDateTimeEdit, QStyledItemDelegate


class DateEditDelegate(QStyledItemDelegate):
    """Delegate that edits the Date Created column with a QDateTimeEdit.

    The editor opens populated with the current effective date (the
    user's override if set, else the auto-computed value). Pressing
    Enter / clicking outside commits; Escape cancels. To clear an
    override and revert to auto-computed, double-click the cell and
    change the date back -- a future enhancement could add an explicit
    "Clear override" right-click action.
    """

    DISPLAY_FORMAT = "yyyy-MM-dd HH:mm"

    def createEditor(self, parent, option, index):
        editor = QDateTimeEdit(parent)
        editor.setCalendarPopup(True)
        editor.setDisplayFormat(self.DISPLAY_FORMAT)
        # Sensible default range -- otherwise QDateTimeEdit accepts
        # anything from year 0 to year 9999, which is silly for a job
        # tracker. 1970-2100 covers every realistic case while still
        # letting the user enter a wrong year and notice it.
        editor.setDateTimeRange(
            QDateTime.fromString("1970-01-01T00:00:00", Qt.ISODate),
            QDateTime.fromString("2100-01-01T00:00:00", Qt.ISODate),
        )
        return editor

    def setEditorData(self, editor: QDateTimeEdit, index):
        # The model returns the ISO string in EditRole; parse it.
        raw = index.data(Qt.EditRole) or ""
        if raw:
            dt = QDateTime.fromString(str(raw), Qt.ISODate)
            if dt.isValid():
                editor.setDateTime(dt)
                return
        # Fall back to "now" so the user sees a reasonable starting
        # value even when the row had no date at all.
        editor.setDateTime(QDateTime.currentDateTime())

    def setModelData(self, editor: QDateTimeEdit, model, index):
        # Hand the model a QDateTime; setData() serialises to ISO.
        model.setData(index, editor.dateTime(), Qt.EditRole)
