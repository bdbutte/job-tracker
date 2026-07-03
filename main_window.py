# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Main window: Applications and Settings tabs."""
from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import (QItemSelectionModel, QObject, QRegularExpression,
                            QSortFilterProxyModel, Qt, QThread, QUrl, Signal)
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox,
                               QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QFrame, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow,
                               QMenu, QMessageBox, QPushButton, QScrollArea,
                               QSpinBox, QSplitter, QStatusBar, QTableView,
                               QTabWidget, QToolButton, QVBoxLayout, QWidget)

import db
import llm_researcher
import logger
import research_dispatch
import researcher
import scanner
from models import (COLUMNS, DATE_COLUMN_INDEX, DOC_COLUMNS,
                    ApplicationsModel, DateEditDelegate)
from side_panel import ApplicationDetailPanel

log = logger.get_logger("ui")


# The applications table inherits its appearance from the global
# stylesheet (see styles.py). The previous inline TABLE_STYLE constant
# is gone -- it predated the global sheet and is no longer needed.


class ApplicationsProxyModel(QSortFilterProxyModel):
    """Proxy model that adds a "hide rejected & ghosted" toggle on top
    of the standard text-filter behaviour.

    Method names kept as ``set_hide_rejected`` / ``hide_rejected`` for
    backwards-compatibility -- they hide *both* rejected and ghosted
    rows. Externally we still spell the toolbar control "Hide rejected"
    so the user sees the original semantics; in the docstrings here
    the broader meaning is documented.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hide_rejected = False
        self.setFilterKeyColumn(-1)
        self.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.setSortCaseSensitivity(Qt.CaseInsensitive)

    def set_hide_rejected(self, hide: bool) -> None:
        if self._hide_rejected != hide:
            self._hide_rejected = hide
            self.invalidateFilter()

    def hide_rejected(self) -> bool:
        return self._hide_rejected

    def filterAcceptsRow(self, source_row, source_parent):
        if self._hide_rejected:
            row_data = self.sourceModel().get_row(source_row)
            if row_data.get("rejected") or row_data.get("ghosted"):
                return False
        return super().filterAcceptsRow(source_row, source_parent)


# ----------------------------- Worker objects ------------------------------

class ScanWorker(QObject):
    """Runs ``scanner.scan_directories`` on a background thread."""
    finished = Signal(int, int, int)   # processed, skipped, unrecognised
    failed = Signal(str)

    def __init__(self, directories):
        super().__init__()
        self._dirs = list(directories)

    def run(self) -> None:
        try:
            log.info("ScanWorker starting (%d dirs)", len(self._dirs))
            self.finished.emit(*scanner.scan_directories(self._dirs))
            log.info("ScanWorker finished cleanly")
        except Exception as exc:                   # pragma: no cover
            log.exception("ScanWorker failed")
            self.failed.emit(str(exc))


class ResearchWorker(QObject):
    """Researches every application that lacks usable research data."""
    progress = Signal(int, int, str)   # current, total, label
    finished = Signal(int, int)        # (wrote_data, empty_results)
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            apps = db.get_applications_needing_research()
            total = len(apps)
            log.info("ResearchWorker starting (%d apps to research)", total)
            wrote = 0
            empty = 0
            for i, app in enumerate(apps, 1):
                if self._cancelled:
                    log.info("ResearchWorker cancelled at %d/%d", i, total)
                    break
                label = app["company"]
                if app.get("job_title"):
                    label += f" — {app['job_title']}"
                self.progress.emit(i, total, label)
                try:
                    info = research_dispatch.research_company(
                        app["company"],
                        app.get("job_title"),
                        job_description=app.get("job_posting_text"),
                    )
                    # update_research returns True when it actually wrote
                    # something. All-empty payloads no-op so the row
                    # stays in the pool for next time.
                    if db.update_research(
                        app["id"],
                        info.get("job_posting_url"),
                        info.get("company_website"),
                        info.get("company_summary"),
                        info.get("job_posting_text"),
                        people_contacts=info.get("people_contacts"),
                    ):
                        wrote += 1
                    else:
                        empty += 1
                except Exception:
                    # Swallow per-company errors so one failure doesn't stop the run.
                    log.exception("Research failed for app id=%s", app.get("id"))
                    empty += 1
            log.info(
                "ResearchWorker finished: %d wrote data, %d empty, %d/%d processed",
                wrote, empty, wrote + empty, total,
            )
            self.finished.emit(wrote, empty)
        except Exception as exc:                   # pragma: no cover
            log.exception("ResearchWorker failed")
            self.failed.emit(str(exc))


class TestConnectionWorker(QObject):
    """Runs ``llm_researcher.test_credentials`` on a worker thread so the
    Settings UI doesn't freeze while waiting for the API."""
    succeeded = Signal(str)   # human-readable success message
    failed = Signal(str)

    def __init__(self, provider: str, api_key: str, model: str):
        super().__init__()
        self._provider = provider
        self._api_key = api_key
        self._model = model

    def run(self) -> None:
        try:
            msg = llm_researcher.test_credentials(
                self._provider, self._api_key, self._model
            )
            self.succeeded.emit(msg)
        except Exception as exc:                   # pragma: no cover
            # An invalid key or a network glitch is normal here, not a
            # crash -- log at WARNING with a short message rather than
            # spilling a full traceback.
            log.warning("TestConnectionWorker failed: %s", exc)
            self.failed.emit(str(exc))


class _LlmKeyDialog(QDialog):
    """Add or edit one entry in the API-keys library.

    Fields: a free-form Name, a Provider/Model dropdown (drawn from
    the same registry the rest of the app uses), and a masked API key
    with a Show/Hide toggle. A Test Connection button right inside
    the dialog lets the user sanity-check the key before saving.

    The dialog is intentionally modal -- the user is here briefly,
    typing a key, and it's tied to one specific entry. Saving is via
    the standard Save button; closing without Save discards changes.
    """

    def __init__(
        self,
        parent=None,
        name: str = "",
        provider: str = "",
        model: str = "",
        api_key: str = "",
    ):
        super().__init__(parent)
        self.setWindowTitle("Edit API Key" if name else "Add API Key")
        self.resize(560, 320)
        self._test_thread: Optional[QThread] = None
        self._test_worker: Optional[TestConnectionWorker] = None

        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.name_edit = QLineEdit(name)
        self.name_edit.setPlaceholderText(
            "e.g. Personal Anthropic, Work OpenAI"
        )
        form.addRow("Name:", self.name_edit)

        self.provider_combo = QComboBox()
        for label, prov, m in llm_researcher.PROVIDER_OPTIONS:
            self.provider_combo.addItem(label, (prov, m))
        # Pre-select if editing. If the saved (provider, model) pair
        # isn't in the current registry (e.g. it was valid when saved
        # but the model has since been retired upstream), we insert a
        # temporary "(unknown)" entry at the top showing the actual
        # stored values, and select it. This gives the user a visual
        # cue that the entry is on a model we don't recognise and
        # prevents Save-without-change from silently rewriting the
        # stored model to whatever happens to be at combo index 0.
        if provider and model:
            matched = False
            for i in range(self.provider_combo.count()):
                data = self.provider_combo.itemData(i)
                if data == (provider, model):
                    self.provider_combo.setCurrentIndex(i)
                    matched = True
                    break
            if not matched:
                log.warning(
                    "Saved key references unknown provider/model "
                    "(%s / %s); flagging in dialog",
                    provider, model,
                )
                self.provider_combo.insertItem(
                    0,
                    f"⚠ (unknown / retired) {provider} — {model}",
                    (provider, model),
                )
                self.provider_combo.setCurrentIndex(0)
        form.addRow("Provider / model:", self.provider_combo)

        # Key field with Show/Hide toggle.
        key_row = QHBoxLayout()
        self.key_edit = QLineEdit(api_key)
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("sk-…")
        key_row.addWidget(self.key_edit, 1)
        self.show_btn = QToolButton()
        self.show_btn.setText("Show")
        self.show_btn.setCheckable(True)
        self.show_btn.toggled.connect(self._on_show_toggled)
        key_row.addWidget(self.show_btn)
        form.addRow("API key:", key_row)

        layout.addLayout(form)

        # Test Connection row -- inside the dialog so the user can
        # confirm the key works *before* saving it to the library.
        test_row = QHBoxLayout()
        self.test_btn = QPushButton("Test Connection")
        self.test_btn.clicked.connect(self._test_connection)
        test_row.addWidget(self.test_btn)
        self.test_status = QLabel("")
        self.test_status.setStyleSheet("color: #555;")
        self.test_status.setWordWrap(True)
        test_row.addWidget(self.test_status, 1)
        layout.addLayout(test_row)

        # Buttons
        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_show_toggled(self, shown: bool) -> None:
        self.key_edit.setEchoMode(
            QLineEdit.Normal if shown else QLineEdit.Password
        )
        self.show_btn.setText("Hide" if shown else "Show")

    def _on_accept(self) -> None:
        name, provider, model, key = self.values()
        if not name:
            QMessageBox.warning(
                self, "Name required",
                "Please give this entry a name (e.g. \"Personal Anthropic\").",
            )
            return
        if not provider or not model:
            QMessageBox.warning(
                self, "Provider required",
                "Please pick a provider and model.",
            )
            return
        if not key:
            QMessageBox.warning(
                self, "Key required",
                "Please paste the API key.",
            )
            return
        self.accept()

    def values(self) -> tuple[str, str, str, str]:
        data = self.provider_combo.currentData()
        provider, model = data if data else ("", "")
        return (
            self.name_edit.text().strip(),
            provider,
            model,
            self.key_edit.text().strip(),
        )

    # -- Test Connection -------------------------------------------------

    def _test_connection(self) -> None:
        if self._test_thread is not None and self._test_thread.isRunning():
            return  # already in flight
        _, provider, model, key = self.values()
        if not key:
            self.test_status.setText(
                "<span style='color:#b00020;'>Paste an API key first.</span>"
            )
            return
        if not provider:
            self.test_status.setText(
                "<span style='color:#b00020;'>Pick a provider first.</span>"
            )
            return
        self.test_btn.setEnabled(False)
        self.test_status.setText("<i>Testing…</i>")

        self._test_thread = QThread(self)
        self._test_worker = TestConnectionWorker(provider, key, model)
        self._test_worker.moveToThread(self._test_thread)
        self._test_thread.started.connect(self._test_worker.run)
        self._test_worker.succeeded.connect(self._on_test_succeeded)
        self._test_worker.failed.connect(self._on_test_failed)
        self._test_worker.succeeded.connect(self._test_thread.quit)
        self._test_worker.failed.connect(self._test_thread.quit)
        self._test_thread.finished.connect(self._cleanup_test_thread)
        self._test_thread.start()

    def _on_test_succeeded(self, msg: str) -> None:
        self.test_btn.setEnabled(True)
        self.test_status.setText(
            f"<span style='color:#2e7d32;'>{msg}</span>"
        )

    def _on_test_failed(self, msg: str) -> None:
        self.test_btn.setEnabled(True)
        log.warning("LLM connection test failed: %s", msg)
        self.test_status.setText(
            f"<span style='color:#b00020;'>Failed: {msg[:200]}</span>"
        )

    def _cleanup_test_thread(self) -> None:
        if self._test_thread is not None:
            self._test_thread.deleteLater()
        self._test_thread = None
        self._test_worker = None


# ----------------------------- Applications tab ---------------------------

class ApplicationsTab(QWidget):
    # Emitted whenever the table selection changes, with the selected
    # application's id (or None if nothing is selected). Used by tabs
    # that want to mirror the selection -- the Interview tab's
    # right-pane readout is the current consumer.
    applicationSelected = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        log.debug("Constructing ApplicationsTab")
        self._scan_thread: QThread | None = None
        self._scan_worker: ScanWorker | None = None
        self._research_thread: QThread | None = None
        self._research_worker: ResearchWorker | None = None

        layout = QVBoxLayout(self)
        # Match the global 12px outer margin / 8px inter-row spacing.
        # Qt's defaults are ~11px / 6px, which feels cramped on hi-DPI.
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # --- breakdown summary (sits directly above the filter box) ------
        # A one-line status breakdown so the user sees the shape of
        # their pipeline at a glance without scanning the table. The
        # counts reflect *all* applications in the database, not the
        # currently-filtered view -- this is a portfolio summary, so
        # hiding rejected/ghosted rows or typing a filter shouldn't
        # change the totals.
        self.breakdown_label = QLabel("")
        self.breakdown_label.setTextFormat(Qt.RichText)
        self.breakdown_label.setStyleSheet(
            "padding: 4px 2px; color: #333;"
        )
        layout.addWidget(self.breakdown_label)

        # --- top toolbar --------------------------------------------------
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        toolbar.addWidget(QLabel("Filter:"))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(
            "Type to filter across all columns (case-insensitive)…"
        )
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._on_filter_changed)
        toolbar.addWidget(self.filter_edit, 1)

        self.hide_rejected_check = QCheckBox("Hide rejected & ghosted")
        self.hide_rejected_check.toggled.connect(self._on_hide_rejected_toggled)
        toolbar.addWidget(self.hide_rejected_check)

        # Visual gap between filter controls and action buttons -- the
        # action group should feel like a discrete cluster.
        toolbar.addSpacing(8)

        self.scan_btn = QPushButton("Scan Directories")
        self.scan_btn.clicked.connect(self._scan)
        toolbar.addWidget(self.scan_btn)

        self.research_btn = QPushButton("Research Companies")
        # Mark the most-used action as the default so the global
        # stylesheet renders it as the accent-colored primary button.
        self.research_btn.setDefault(True)
        self.research_btn.clicked.connect(self._research)
        toolbar.addWidget(self.research_btn)

        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_btn)

        # Per-row delete -- removes the selected application and its
        # notes/timeline/scanned-file rows (the source CV/cover letter
        # files on disk are not touched).
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setToolTip(
            "Delete the currently selected application and its "
            "notes/timeline/research data. The source files on disk "
            "are not touched."
        )
        self.delete_btn.setProperty("destructive", True)
        self.delete_btn.clicked.connect(self._delete_selected_application)
        self.delete_btn.setEnabled(False)
        toolbar.addWidget(self.delete_btn)

        # The Clear button is hidden by default; it only appears when
        # debug mode is enabled.
        self.clear_btn = QPushButton("Clear All")
        self.clear_btn.setProperty("destructive", True)
        self.clear_btn.setToolTip(
            "Remove all applications, notes, timeline entries, "
            "and scanned-file caches.\nDirectories and settings are preserved."
        )
        self.clear_btn.clicked.connect(self._clear_all)
        self.clear_btn.setVisible(False)
        toolbar.addWidget(self.clear_btn)

        layout.addLayout(toolbar)

        # --- splitter (table | detail panel) ------------------------------
        self.splitter = QSplitter(Qt.Horizontal)
        layout.addWidget(self.splitter, 1)

        # --- table --------------------------------------------------------
        self.model = ApplicationsModel(self)
        # Persist any user-entered date corrections back to the DB.
        # The model emits this when the user commits an edit; we don't
        # call set_date_override from the model itself so models.py
        # stays free of db dependencies.
        self.model.dateOverrideChanged.connect(self._on_date_override_changed)

        self.proxy = ApplicationsProxyModel(self)
        self.proxy.setSourceModel(self.model)

        self.table = QTableView(self)
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        # Allow editing -- but the model only marks the date column
        # editable, so other columns remain read-only in practice.
        # Triggers chosen to match user expectation: double-click (the
        # universal "edit" gesture) and EditKeyPressed (F2) work; a
        # single click does NOT enter edit mode, because that would
        # interfere with row selection on the rest of the table.
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.EditKeyPressed
        )
        self.table.setAlternatingRowColors(True)
        # Show row numbers down the left side. They display as
        # 1-indexed, and since QTableView feeds the proxy's row
        # number to headerData() they automatically track the
        # visible (sorted/filtered) order.
        self.table.verticalHeader().setVisible(True)
        self.table.verticalHeader().setDefaultAlignment(
            Qt.AlignRight | Qt.AlignVCenter
        )
        # Match the row height the rest of the table uses; without
        # this the row-number column can look slightly out of sync.
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        # Table appearance is set by the global stylesheet. No inline
        # override needed -- selection color, gridlines, and alternating
        # row tint all come from styles.py.

        # Date Created column gets a calendar-popup editor.
        self.table.setItemDelegateForColumn(
            DATE_COLUMN_INDEX, DateEditDelegate(self.table)
        )

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)   # user-resizable
        header.setStretchLastSection(True)
        header.setSectionsMovable(True)
        header.setHighlightSections(False)

        # Default column widths.
        for i, (_, _, width) in enumerate(COLUMNS):
            self.table.setColumnWidth(i, width)

        # Initial sort: Company A->Z. After this, whatever the user
        # clicks in the header takes over -- we don't re-apply this
        # on subsequent loads.
        company_col = next(
            i for i, (k, _, _) in enumerate(COLUMNS) if k == "company"
        )
        self.table.sortByColumn(company_col, Qt.AscendingOrder)

        self.table.doubleClicked.connect(self._on_double_clicked)
        # Right-click context menu lets the user delete a row without
        # finding the toolbar button.
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(
            self._on_table_context_menu
        )
        # Delete-key shortcut as a backup path: select a row, press
        # Delete. Same confirmation as the right-click action -- this
        # is purely an alternative gesture, not a no-confirm shortcut.
        # QShortcut scoped to the table so it doesn't fire while the
        # user is typing in the filter field or any text input.
        from PySide6.QtGui import QKeySequence, QShortcut
        delete_shortcut = QShortcut(QKeySequence.Delete, self.table)
        delete_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        delete_shortcut.activated.connect(self._delete_selected_application)
        self.splitter.addWidget(self.table)

        # --- side panel ---------------------------------------------------
        self.detail_panel = ApplicationDetailPanel(self)
        self.detail_panel.rejectedChanged.connect(
            self._on_panel_rejected_changed
        )
        self.detail_panel.researchUpdated.connect(
            self._on_panel_research_updated
        )
        self.splitter.addWidget(self.detail_panel)

        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([800, 460])

        # Selection signal must be wired AFTER the model is set.
        self.table.selectionModel().currentRowChanged.connect(
            self._on_current_row_changed
        )

        # --- status -------------------------------------------------------
        self.status_label = QLabel("Ready")
        self.status_label.setStyleSheet("color: #555;")
        layout.addWidget(self.status_label)

        self.refresh()
        self.update_debug_visibility()
        log.debug("ApplicationsTab construction complete")

    # -- public ----------------------------------------------------------

    def refresh(self) -> None:
        # Remember the currently selected app id so we can restore
        # selection after the model reset.
        selected_id = self._current_app_id()
        rows = db.get_applications()
        log.debug("Refreshed applications table: %d rows", len(rows))
        self.model.set_rows(rows)
        if selected_id is not None:
            self._select_app_id(selected_id)
        else:
            self.detail_panel.set_application(None)
        self._update_status_count()
        self._update_breakdown(rows)

    def _update_breakdown(self, rows: list) -> None:
        """Refresh the pipeline-breakdown line above the filter box.

        Counts reflect every application in ``rows`` (the full DB set
        passed from refresh), independent of the current filter or the
        Hide-rejected toggle -- it's a portfolio summary. The status
        flags aren't mutually exclusive in the schema (a row could be
        both interviewed and offered, say), so each count is an
        independent tally rather than a partition that sums to total.
        """
        total = len(rows)
        interviewed = sum(1 for r in rows if r.get("interview"))
        offered = sum(1 for r in rows if r.get("offered"))
        rejected = sum(1 for r in rows if r.get("rejected"))
        ghosted = sum(1 for r in rows if r.get("ghosted"))
        # Render with the count bolded so the numbers pop, separated by
        # a thin spacer. Color-code the two "negative" outcomes subtly
        # so the eye can find them, without making the line loud.
        self.breakdown_label.setText(
            f"<b>Applications:</b> {total}"
            f" &nbsp;·&nbsp; Interviewed: <b>{interviewed}</b>"
            f" &nbsp;·&nbsp; Offered: <b>{offered}</b>"
            f" &nbsp;·&nbsp; Rejected: <b>{rejected}</b>"
            f" &nbsp;·&nbsp; Ghosted: <b>{ghosted}</b>"
        )

    def update_debug_visibility(self) -> None:
        """Show/hide the Clear button based on the debug-enabled setting."""
        try:
            self.clear_btn.setVisible(db.get_debug_enabled())
        except Exception:
            self.clear_btn.setVisible(False)

    # -- selection helpers ------------------------------------------------

    def _current_app_id(self) -> int | None:
        sel = self.table.selectionModel()
        if sel is None:
            return None
        idx = sel.currentIndex()
        if not idx.isValid():
            return None
        src = self.proxy.mapToSource(idx)
        row = self.model.get_row(src.row())
        return row.get("id")

    def _select_app_id(self, app_id: int) -> None:
        for src_row in range(self.model.rowCount()):
            if self.model.get_row(src_row).get("id") == app_id:
                src_index = self.model.index(src_row, 0)
                proxy_index = self.proxy.mapFromSource(src_index)
                if proxy_index.isValid():
                    self.table.selectionModel().setCurrentIndex(
                        proxy_index,
                        QItemSelectionModel.ClearAndSelect
                        | QItemSelectionModel.Rows,
                    )
                    return
        # Row was filtered out -- clear the panel.
        self.detail_panel.set_application(None)

    def _on_current_row_changed(self, current, _previous) -> None:
        if not current.isValid():
            self.detail_panel.set_application(None)
            self.delete_btn.setEnabled(False)
            self.applicationSelected.emit(None)
            return
        src = self.proxy.mapToSource(current)
        row = self.model.get_row(src.row())
        app_id = row.get("id")
        self.detail_panel.set_application(app_id)
        self.delete_btn.setEnabled(True)
        self.applicationSelected.emit(app_id)

    def _on_panel_rejected_changed(self, app_id: int, _rejected: bool) -> None:
        # Refresh the row in the table to reflect new strikethrough state.
        # We don't want to drop the user's selection.
        self.refresh()

    def _on_panel_research_updated(self, _app_id: int) -> None:
        # Research data lives in the table too (Job Posting, Website,
        # Summary columns), so refresh to reflect the new values.
        self.refresh()

    def _on_date_override_changed(self, app_id: int, iso_value) -> None:
        """Persist a user-edited Date Created value.

        Connected to the model's ``dateOverrideChanged`` signal. We
        deliberately don't call ``self.refresh()`` here -- the model
        already updated its own row before emitting, so calling
        refresh would cause an extra round-trip and might steal
        focus from a follow-up edit on a different cell. The next
        natural refresh (after a Scan or Research run) will pick up
        the override from the DB anyway.
        """
        try:
            db.set_date_override(app_id, iso_value)
        except Exception:
            log.exception("Failed to persist date override")
            self._set_status(
                "Could not save the date change. See debug.log."
            )

    def _update_status_count(self) -> None:
        total = self.model.rowCount()
        visible = self.proxy.rowCount()
        if visible == total:
            self._set_status(f"{total} application(s)")
        else:
            self._set_status(f"{visible} of {total} application(s)")

    # -- filter / sort / open --------------------------------------------

    def _on_filter_changed(self, text: str) -> None:
        # Escape so users can search literal text (otherwise '.' etc. would be regex).
        pattern = QRegularExpression.escape(text)
        regex = QRegularExpression(pattern,
                                    QRegularExpression.CaseInsensitiveOption)
        self.proxy.setFilterRegularExpression(regex)
        self._update_status_count()

    def _on_hide_rejected_toggled(self, checked: bool) -> None:
        log.info("Hide rejected toggled: %s", checked)
        self.proxy.set_hide_rejected(checked)
        self._update_status_count()

    def _build_context_menu(self, target_row: int):
        """Build (without showing) the right-click menu for a row.

        Split out from ``_on_table_context_menu`` so unit tests can
        exercise the menu-population logic without needing a live
        windowing system to run ``QMenu.exec()``.

        Returns the QMenu, or ``None`` if no menu should be shown.
        """
        if target_row < 0:
            return None
        # Make sure the targeted row is selected -- avoids confusion
        # about which row a Delete will apply to. Newer PySide6
        # versions enforce strict enum scoping, so we have to spell
        # the flag class out rather than reach into the instance.
        from PySide6.QtCore import QItemSelectionModel
        self.table.selectionModel().setCurrentIndex(
            self.proxy.index(target_row, 0),
            QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows,
        )
        menu = QMenu(self)
        delete_action = menu.addAction("Delete…")
        delete_action.triggered.connect(self._delete_selected_application)
        return menu

    def _on_table_context_menu(self, pos) -> None:
        # Log every invocation so if the user reports "right-click does
        # nothing" we can see in debug.log whether the signal even
        # reached us. If this line never appears, the issue is upstream
        # of the slot (event filtering, stylesheet, wrong widget, etc.)
        log.info("Table right-click at %s,%s", pos.x(), pos.y())

        # Try the position the user clicked. If that's not a valid row
        # (e.g. they clicked below the last row), fall back to whatever
        # row is currently selected -- that way the menu still works
        # for users who right-click in slightly empty areas.
        index = self.table.indexAt(pos)
        target_row = index.row() if index.isValid() else -1
        if target_row < 0:
            sel = self.table.selectionModel().selectedRows()
            if sel:
                target_row = sel[0].row()
        if target_row < 0:
            log.info("Right-click had no target row; menu suppressed")
            return

        menu = self._build_context_menu(target_row)
        if menu is None:
            return

        # menu.exec() expects a global-screen QPoint. mapToGlobal on the
        # viewport gives us the right coordinates regardless of the
        # vertical-header (row-number) column width.
        global_pos = self.table.viewport().mapToGlobal(pos)
        log.debug("Showing context menu at global %s,%s",
                  global_pos.x(), global_pos.y())
        menu.exec(global_pos)

    def _delete_selected_application(self) -> None:
        app_id = self._current_app_id()
        if app_id is None:
            return
        row = None
        for i in range(self.model.rowCount()):
            r = self.model.get_row(i)
            if r.get("id") == app_id:
                row = r
                break
        # Build a friendly label for the confirm dialog.
        if row:
            company = row.get("company") or "(no company)"
            title = row.get("job_title") or "(no title)"
            label = f"{company} — {title}"
        else:
            label = f"id={app_id}"
        if QMessageBox.warning(
            self, "Delete Application",
            f"Delete this application?\n\n  {label}\n\n"
            "This removes the database record, its notes, timeline "
            "entries, and research data.\n\n"
            "The source files on disk are NOT deleted.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        try:
            db.delete_application(app_id)
        except Exception:
            log.exception("Delete application failed")
            QMessageBox.critical(
                self, "Delete Failed",
                "Could not delete the application. See debug.log for details.",
            )
            return
        log.info("User deleted application id=%d (%s)", app_id, label)
        # The selection is now invalid; clear the panel before refreshing
        # so the panel doesn't try to render a stale id.
        self.detail_panel.set_application(None)
        self.refresh()
        self._set_status(f"Deleted: {label}")

    def _clear_all(self) -> None:
        # Two-step confirmation because this is destructive.
        first = QMessageBox.warning(
            self, "Clear All Applications",
            "This will permanently remove ALL applications, notes, "
            "timeline entries, and the scanned-file cache.\n\n"
            "Configured directories and settings are preserved.\n\n"
            "Are you sure?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if first != QMessageBox.Yes:
            return
        second = QMessageBox.warning(
            self, "Clear All Applications",
            "Last chance — this cannot be undone.\n\n"
            "Click Yes to delete everything.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if second != QMessageBox.Yes:
            return
        try:
            count = db.clear_all_applications()
            self.refresh()
            self._set_status(f"Cleared {count} application(s).")
            log.info("User cleared all applications (count=%d)", count)
        except Exception:
            log.exception("Clear All failed")
            QMessageBox.critical(
                self, "Clear Failed",
                "Could not clear the data. See debug.log for details.",
            )

    def _on_double_clicked(self, proxy_index) -> None:
        if not proxy_index.isValid():
            return
        src_index = self.proxy.mapToSource(proxy_index)
        col_key = COLUMNS[src_index.column()][0]
        row_data = self.model.get_row(src_index.row())
        raw = row_data.get(col_key)

        if col_key == "rejected":
            app_id = row_data.get("id")
            if app_id is not None:
                new_value = not bool(raw)
                db.set_rejected(app_id, new_value)
                self.refresh()
            return

        if col_key in DOC_COLUMNS:
            if not raw:
                return
            app_id = row_data.get("id")
            self._open_artifact_with_relink(app_id, col_key, raw)
            return

    def _open_artifact_with_relink(
        self, app_id: Optional[int], column: str, raw_path: str,
    ) -> None:
        """Open an artifact file. If the path is stale, try to recover.

        Recovery: walk the configured scan directories looking for a
        file with the same basename. If exactly one match turns up,
        repoint the application row at it, refresh the table, then
        open the file. If multiple matches turn up, pick the first
        (deterministic os.walk order) and tell the user how many
        candidates were found and which one was chosen, so they can
        spot misrouting. If nothing matches, surface the original
        not-found message.

        This is shared with the side panel's link handler -- both
        flows funnel into here so behaviour is identical.
        """
        result = scanner.resolve_artifact_path(raw_path)
        if result.status == "exists":
            QDesktopServices.openUrl(QUrl.fromLocalFile(result.path))
            return
        if result.status == "no_roots":
            QMessageBox.warning(
                self, "File Not Found",
                f"The file no longer exists at:\n\n{raw_path}\n\n"
                "No scan directories are configured, so I can't search "
                "for it. Add a directory in Settings, then try again.",
            )
            return
        if result.status == "not_found":
            QMessageBox.warning(
                self, "File Not Found",
                f"The file no longer exists at:\n\n{raw_path}\n\n"
                "I also searched all configured scan directories and "
                "couldn't find a file with that name. Re-scan the "
                "directories or move the file back.",
            )
            return
        # status is "relinked" or "ambiguous" -- a recovery candidate
        # is in result.path; persist + refresh + open. The DB write
        # is gated on having a valid app_id (in practice it always
        # is for table clicks, but defence in depth).
        if app_id is not None:
            try:
                db.relink_artifact(app_id, column, result.path)
            except Exception:
                log.exception(
                    "Could not persist relinked path for app id=%s", app_id,
                )
            else:
                self.refresh()
        if result.status == "ambiguous":
            QMessageBox.information(
                self, "Multiple Matches",
                f"The file moved away from:\n\n{raw_path}\n\n"
                f"I found {len(result.all_hits)} files with that name "
                f"in your scan directories and picked the first one:\n\n"
                f"{result.path}\n\n"
                "Opening it now. If that's the wrong file, re-scan "
                "directories or move the right copy to a higher "
                "spot in the search order.",
            )
        else:
            log.info(
                "Relinked %s on app id=%s: %s -> %s",
                column, app_id, raw_path, result.path,
            )
        QDesktopServices.openUrl(QUrl.fromLocalFile(result.path))

    # -- scan -----------------------------------------------------------

    def _scan(self) -> None:
        dirs = db.get_directories()
        log.info("Scan button clicked; %d director(y/ies) configured", len(dirs))
        if not dirs:
            QMessageBox.information(
                self, "No Directories",
                "No directories are configured.\n\n"
                "Open the Settings tab and add at least one folder.",
            )
            return
        self._toggle_buttons(False)
        self._set_status("Scanning…")

        # Snapshot every existing application id before the scan
        # starts. After the scan completes we diff against the new
        # set to find the rows that actually came in -- the scanner
        # itself doesn't surface "new vs updated", and we don't want
        # to prompt the user about applications that already existed.
        try:
            self._pre_scan_app_ids = {
                a["id"] for a in db.get_applications()
            }
        except Exception:
            log.exception("Could not snapshot pre-scan app ids")
            self._pre_scan_app_ids = set()

        self._scan_thread = QThread(self)
        self._scan_worker = ScanWorker(dirs)
        self._scan_worker.moveToThread(self._scan_thread)
        self._scan_thread.started.connect(self._scan_worker.run)
        self._scan_worker.finished.connect(self._on_scan_finished)
        self._scan_worker.failed.connect(self._on_scan_failed)
        self._scan_worker.finished.connect(self._scan_thread.quit)
        self._scan_worker.failed.connect(self._scan_thread.quit)
        self._scan_thread.finished.connect(self._scan_thread.deleteLater)
        self._scan_thread.start()

    def _on_scan_finished(self, processed: int, skipped: int, unrecognised: int) -> None:
        try:
            self.refresh()
        except Exception:
            log.exception("refresh() failed after scan; re-enabling anyway")
        finally:
            self._toggle_buttons(True)
        self._set_status(
            f"Scan complete — {processed} new/updated, "
            f"{skipped} unchanged, {unrecognised} unrecognised filenames."
        )
        # After the table refreshes, look for any newly-added
        # application rows that match a pending_research entry from
        # the Compose tab. Each match prompts the user to attach the
        # staged JD + URL to the new application's Research panel.
        try:
            self._prompt_pending_research_for_new_apps()
        except Exception:
            log.exception("pending_research matching failed")

    def _prompt_pending_research_for_new_apps(self) -> None:
        """For each newly-scanned app, look for a matching staged JD.

        Iterates ids that didn't exist before this scan and asks the
        DB for a matching pending_research row. Each match yields a
        Yes/No prompt; on Yes we copy the JD into the application's
        research data, switch to Applications, focus the row, and
        switch the side panel to Research. On No, the pending row is
        left in place so the user can match it to a different app
        later.
        """
        new_ids = set()
        try:
            current = {a["id"] for a in db.get_applications()}
            new_ids = current - getattr(self, "_pre_scan_app_ids", set())
        except Exception:
            log.exception("Could not compute new-application id set")
            return
        if not new_ids:
            return
        log.info("%d new application(s) after scan; checking for "
                 "pending_research matches", len(new_ids))

        for app_id in new_ids:
            row = db.get_application(app_id)
            if not row:
                continue
            pending = db.find_pending_research_for(
                row.get("company"), row.get("job_title")
            )
            if not pending:
                continue
            self._attach_pending_to_application(app_id, row, pending)

    def _attach_pending_to_application(
        self, app_id: int, app_row: dict, pending: dict
    ) -> None:
        """Ask the user whether to attach a staged JD; do it on yes."""
        company = app_row.get("company") or "this application"
        title = app_row.get("job_title") or ""
        pending_url = pending.get("job_posting_url") or ""
        pending_text = pending.get("job_posting_text") or ""
        snippet = (pending_text[:200] + "…") if len(pending_text) > 200 else pending_text

        msg = (
            f"<p>A job description you pasted on the Compose tab "
            f"looks like it matches this newly-added application:</p>"
            f"<p><b>{company}</b>"
            f"{' — ' + title if title else ''}</p>"
            f"<p>Add the saved description and link to this "
            f"application's Research panel?</p>"
        )
        if pending_url:
            msg += f"<p><i>URL:</i> {pending_url}</p>"
        if snippet:
            msg += (
                f"<p><i>Description preview:</i><br>"
                f"<span style='color:#6b7280;'>{snippet}</span></p>"
            )

        choice = QMessageBox.question(
            self, "Attach Saved Job Description?", msg,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if choice != QMessageBox.Yes:
            log.info(
                "User declined to attach pending_research id=%d "
                "to app id=%d", pending["id"], app_id,
            )
            return

        # update_research uses COALESCE-on-NULL semantics now, so this
        # call won't blow away anything the user has already typed
        # into the Research panel for this application.
        try:
            db.update_research(
                app_id,
                pending_url or None,
                None,                         # no website to set
                None,                         # no summary
                pending_text or None,
                people_contacts=None,
            )
            db.delete_pending_research(pending["id"])
        except Exception:
            log.exception("Failed to attach pending_research")
            QMessageBox.critical(
                self, "Attach Failed",
                "Could not attach the staged data. See debug.log.",
            )
            return

        # Switch to Applications, select the row, switch side panel
        # to Research so the user immediately sees what got attached.
        self.window().focus_application_research(app_id)

    def _on_scan_failed(self, msg: str) -> None:
        try:
            self._toggle_buttons(True)
        finally:
            self._set_status(f"Scan failed: {msg}")
            QMessageBox.critical(self, "Scan Error", msg)

    # -- research -------------------------------------------------------

    def _research(self) -> None:
        pending = db.get_applications_needing_research()
        log.info("Research button clicked; %d apps pending", len(pending))
        if not pending:
            QMessageBox.information(
                self, "Nothing to Research",
                "All applications already have research data.",
            )
            return
        self._research_backend = self._describe_research_backend()
        self._toggle_buttons(False)
        self._set_status(
            f"Researching 0 of {len(pending)} via {self._research_backend}…"
        )

        self._research_thread = QThread(self)
        self._research_worker = ResearchWorker()
        self._research_worker.moveToThread(self._research_thread)
        self._research_thread.started.connect(self._research_worker.run)
        self._research_worker.progress.connect(self._on_research_progress)
        self._research_worker.finished.connect(self._on_research_finished)
        self._research_worker.failed.connect(self._on_research_failed)
        self._research_worker.finished.connect(self._research_thread.quit)
        self._research_worker.failed.connect(self._research_thread.quit)
        self._research_thread.finished.connect(self._research_thread.deleteLater)
        self._research_thread.start()

    def _describe_research_backend(self) -> str:
        """Return a short human label for which backend will be used."""
        creds = research_dispatch.get_llm_credentials_for("research")
        if creds:
            return llm_researcher.get_provider_label(
                creds["provider"], creds["model"],
            )
        return "web scraping"

    def _on_research_progress(self, current: int, total: int, label: str) -> None:
        backend = getattr(self, "_research_backend", "web scraping")
        self._set_status(
            f"Researching {current} of {total} via {backend}: {label}"
        )
        if current % 5 == 0:                    # refresh table periodically
            self.refresh()

    def _on_research_finished(self, wrote: int, empty: int) -> None:
        # Always re-enable the toolbar, even if the refresh below blows
        # up for some reason. Locking the user out of the toolbar after a
        # successful run was the bug we're guarding against here.
        try:
            self.refresh()
        except Exception:
            log.exception("refresh() failed after research; re-enabling anyway")
        finally:
            self._toggle_buttons(True)
        backend = getattr(self, "_research_backend", "web scraping")
        if empty == 0:
            msg = (
                f"Research complete via {backend} — "
                f"{wrote} record(s) updated."
            )
        else:
            msg = (
                f"Research complete via {backend} — "
                f"{wrote} record(s) updated, {empty} returned no data "
                "(those will retry on the next click)."
            )
        self._set_status(msg)

    def _on_research_failed(self, msg: str) -> None:
        try:
            self._toggle_buttons(True)
        finally:
            self._set_status(f"Research failed: {msg}")
            QMessageBox.critical(self, "Research Error", msg)

    # -- helpers --------------------------------------------------------

    def _toggle_buttons(self, enabled: bool) -> None:
        self.scan_btn.setEnabled(enabled)
        self.research_btn.setEnabled(enabled)
        self.refresh_btn.setEnabled(enabled)

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)


# ----------------------------- Settings tab -------------------------------

class SettingsTab(QWidget):
    directoriesChanged = Signal()
    debugToggled = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        log.debug("Constructing SettingsTab")
        self._test_thread: QThread | None = None
        self._test_worker: TestConnectionWorker | None = None

        # The Settings tab is getting long enough that a scroll area is
        # warranted on smaller screens.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll)

        page = QWidget()
        scroll.setWidget(page)
        layout = QVBoxLayout(page)
        # Match the rest of the app's outer-margin / spacing rhythm.
        # Qt default is 11px / 6px; 16/8 reads less cramped on hi-DPI.
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)

        # --- Data storage location --------------------------------------
        layout.addWidget(self._section_label("Data storage location"))
        layout.addWidget(QLabel(
            "<i>Where the tracker database (tracker.db) is kept. Point "
            "this at a network drive or synced folder to share one set "
            "of data between machines — e.g. a desktop and a laptop. "
            "Changes take effect after you restart the app.</i>"
        ))
        # The sequential-access caveat: SQLite over a network share is
        # safe when only one machine uses it at a time (the desktop/
        # laptop hand-off pattern), but concurrent access from two
        # machines at once can corrupt the file.
        storage_warn = QLabel(
            "<i>Use from one machine at a time. Don't run the app on "
            "two machines against the same network database "
            "simultaneously.</i>"
        )
        storage_warn.setWordWrap(True)
        storage_warn.setStyleSheet("color: #8a6d00;")
        layout.addWidget(storage_warn)

        storage_row = QHBoxLayout()
        self.storage_loc_edit = QLineEdit()
        self.storage_loc_edit.setReadOnly(True)
        self.storage_loc_edit.setPlaceholderText("Default app folder")
        storage_row.addWidget(self.storage_loc_edit, 1)

        self.storage_browse_btn = QPushButton("Change…")
        self.storage_browse_btn.clicked.connect(self._change_storage_location)
        storage_row.addWidget(self.storage_browse_btn)

        self.storage_reset_btn = QPushButton("Reset to Default")
        self.storage_reset_btn.clicked.connect(self._reset_storage_location)
        storage_row.addWidget(self.storage_reset_btn)
        layout.addLayout(storage_row)

        self.storage_current_label = QLabel("")
        self.storage_current_label.setWordWrap(True)
        self.storage_current_label.setStyleSheet("color: #555;")
        layout.addWidget(self.storage_current_label)

        layout.addSpacing(16)

        # --- Directories section ----------------------------------------
        layout.addWidget(self._section_label("Directories to scan"))
        layout.addWidget(QLabel(
            "Add folders that contain your CVs, cover letters, and fit "
            "assessments. Subfolders are scanned automatically."
        ))

        self.list_widget = QListWidget()
        self.list_widget.setMaximumHeight(150)
        layout.addWidget(self.list_widget)

        button_row = QHBoxLayout()
        self.add_btn = QPushButton("Add Directory…")
        self.add_btn.clicked.connect(self._add_directory)
        button_row.addWidget(self.add_btn)

        self.remove_btn = QPushButton("Remove Selected")
        self.remove_btn.clicked.connect(self._remove_directory)
        button_row.addWidget(self.remove_btn)

        button_row.addStretch(1)
        layout.addLayout(button_row)

        # --- Compose output directory -----------------------------------
        layout.addSpacing(16)
        layout.addWidget(self._section_label("Compose output folder"))
        layout.addWidget(QLabel(
            "<i>Where Generate MD on the Compose tab saves the markdown "
            "file by default. Leave blank to use the last-used folder. "
            "You can still pick a different location in the save dialog "
            "each time.</i>"
        ))

        out_row = QHBoxLayout()
        self.compose_output_edit = QLineEdit()
        self.compose_output_edit.setPlaceholderText(
            "Leave blank for Qt's default…"
        )
        self.compose_output_edit.setReadOnly(True)
        # Read-only because typed paths can be malformed in subtle
        # ways (trailing whitespace, mixed slashes, missing folder).
        # The Browse button writes through, the Clear button wipes it.
        out_row.addWidget(self.compose_output_edit, 1)

        self.compose_browse_btn = QPushButton("Browse…")
        self.compose_browse_btn.clicked.connect(self._pick_compose_output_dir)
        out_row.addWidget(self.compose_browse_btn)

        self.compose_clear_btn = QPushButton("Clear")
        self.compose_clear_btn.clicked.connect(self._clear_compose_output_dir)
        out_row.addWidget(self.compose_clear_btn)
        layout.addLayout(out_row)

        # --- Filename formats reference ---------------------------------
        layout.addSpacing(16)
        layout.addWidget(self._section_label("Recognised filename formats"))
        info = QLabel(
            "<b>CV:</b> "
            "<i>“J Doe CV - {Job Title} - {Company}.docx”</i> "
            "(also <i>“Doe CV - …”</i> or <i>“CV - …”</i>)<br>"
            "<b>Cover Letter:</b> "
            "<i>“J Doe Cover Letter - {Job Title} - {Company}.docx”</i> "
            "(also <i>“CL - …”</i>)<br>"
            "<b>Fit Assessment:</b> "
            "<i>“Fit Assessment - {Job Title} - {Company}.docx”</i><br>"
            "<b>Fit Assessment (no title):</b> "
            "<i>“Fit Assessment - {Company}.docx”</i><br>"
            "<br>"
            "Files matching the same <i>Company</i> and <i>Job Title</i> "
            "are merged into a single application row."
        )
        info.setWordWrap(True)
        info.setTextFormat(Qt.RichText)
        layout.addWidget(info)

        # --- Research source section ------------------------------------
        layout.addSpacing(16)
        sep_research = QFrame()
        sep_research.setFrameShape(QFrame.HLine)
        sep_research.setFrameShadow(QFrame.Sunken)
        layout.addWidget(sep_research)

        layout.addWidget(self._section_label("AI API keys"))
        layout.addWidget(QLabel(
            "Maintain a library of LLM API keys (Anthropic, OpenAI, "
            "Gemini, etc.) and assign them to specific use cases below. "
            "Each entry is one (provider, model, key) combination with "
            "a name of your choice -- e.g. <i>Personal Anthropic</i>, "
            "<i>Work OpenAI</i>."
        ))

        self.llm_keys_list = QListWidget()
        self.llm_keys_list.setMinimumHeight(100)
        self.llm_keys_list.itemDoubleClicked.connect(
            lambda _i: self._edit_llm_key()
        )
        self.llm_keys_list.itemSelectionChanged.connect(
            self._update_llm_key_buttons
        )
        layout.addWidget(self.llm_keys_list)

        keys_btn_row = QHBoxLayout()
        self.llm_keys_add_btn = QPushButton("Add…")
        self.llm_keys_add_btn.clicked.connect(self._add_llm_key)
        keys_btn_row.addWidget(self.llm_keys_add_btn)
        self.llm_keys_edit_btn = QPushButton("Edit…")
        self.llm_keys_edit_btn.clicked.connect(self._edit_llm_key)
        keys_btn_row.addWidget(self.llm_keys_edit_btn)
        self.llm_keys_delete_btn = QPushButton("Delete")
        self.llm_keys_delete_btn.setProperty("destructive", True)
        self.llm_keys_delete_btn.clicked.connect(self._delete_llm_key)
        keys_btn_row.addWidget(self.llm_keys_delete_btn)
        keys_btn_row.addStretch(1)
        layout.addLayout(keys_btn_row)

        privacy_note = QLabel(
            "<i>Keys are stored in your local tracker.db. They are never "
            "logged or transmitted anywhere except the provider's API. "
            "Keep your database file private.</i>"
        )
        privacy_note.setWordWrap(True)
        privacy_note.setStyleSheet("color: #888;")
        layout.addWidget(privacy_note)

        layout.addSpacing(16)
        layout.addWidget(self._section_label("Use cases"))
        layout.addWidget(QLabel(
            "Pick which key to use for each AI feature. The same key "
            "can power all three, or you can mix and match -- e.g. a "
            "powerful model for research, a cheap model for the title "
            "extractor, and a long-context model for interview guides."
        ))

        # Web-search caveat for the Research use case specifically.
        web_search_note = QLabel(
            "<i><b>Note for Research:</b> when you assign a Claude key, "
            "the call enables Anthropic's web_search tool so the model "
            "can look up current company info. Your org admin must "
            "enable web search at console.anthropic.com. ~$10 per 1,000 "
            "searches plus token costs. OpenAI / xAI / OpenRouter / "
            "Qwen don't support web search via standard chat APIs and "
            "rely on training data only; Perplexity Sonar models have "
            "search built in.</i>"
        )
        web_search_note.setWordWrap(True)
        web_search_note.setStyleSheet("color: #555;")
        layout.addWidget(web_search_note)

        # Build one row per use case. Each row: label, dropdown, hint.
        # Dropdowns are stored on self in a dict keyed by use-case key
        # so the refresh code can re-populate them.
        self._use_case_combos: dict[str, QComboBox] = {}
        for uc_key, uc_label, uc_hint in db.LLM_USE_CASES:
            uc_row = QHBoxLayout()
            label_w = QLabel(f"<b>{uc_label}:</b>")
            label_w.setMinimumWidth(180)
            uc_row.addWidget(label_w)
            combo = QComboBox()
            # Single connection now; refresh re-populates without
            # detaching, so we wrap the handler to read the current
            # combo's data when fired.
            combo.currentIndexChanged.connect(
                lambda _idx, k=uc_key: self._on_use_case_changed(k)
            )
            uc_row.addWidget(combo, 1)
            self._use_case_combos[uc_key] = combo
            layout.addLayout(uc_row)

            hint = QLabel(f"<i>{uc_hint}</i>")
            hint.setWordWrap(True)
            hint.setStyleSheet("color: #6b7280; padding-left: 188px;")
            layout.addWidget(hint)

        # --- LinkedIn enrichment ----------------------------------------
        # Optional li_at session cookie. When present and the LLM
        # returns a LinkedIn job URL (or the scraper happens to land
        # on one), we re-fetch the page authenticated to pull the
        # full "About the job" body and the "People you can reach
        # out to" widget. Both of those need a logged-in session;
        # neither the API web_search tool nor an unauthenticated
        # request can see them.
        layout.addSpacing(16)
        li_sep = QFrame()
        li_sep.setFrameShape(QFrame.HLine)
        li_sep.setStyleSheet("color: #ddd;")
        layout.addWidget(li_sep)

        layout.addWidget(self._section_label("LinkedIn enrichment (optional)"))

        li_intro = QLabel(
            "<i>Paste your LinkedIn <code>li_at</code> session cookie "
            "to unlock the full <b>About the job</b> body and the "
            "<b>People you can reach out to</b> widget. To copy the "
            "cookie: open LinkedIn in your browser, open DevTools "
            "(F12) → Application → Cookies → "
            "https://www.linkedin.com → click the row named "
            "<code>li_at</code> and copy the Value.</i>"
        )
        li_intro.setWordWrap(True)
        li_intro.setStyleSheet("color: #555;")
        layout.addWidget(li_intro)

        li_row = QHBoxLayout()
        li_label = QLabel("li_at:")
        li_row.addWidget(li_label)
        self.li_cookie_edit = QLineEdit()
        self.li_cookie_edit.setEchoMode(QLineEdit.Password)
        self.li_cookie_edit.setPlaceholderText(
            "Paste your li_at cookie value (leave empty to skip)…"
        )
        self.li_cookie_edit.editingFinished.connect(
            self._on_linkedin_cookie_changed
        )
        li_row.addWidget(self.li_cookie_edit, 1)

        self.li_show_btn = QToolButton()
        self.li_show_btn.setText("Show")
        self.li_show_btn.setCheckable(True)
        self.li_show_btn.toggled.connect(self._on_show_li_toggled)
        li_row.addWidget(self.li_show_btn)

        self.li_clear_btn = QToolButton()
        self.li_clear_btn.setText("Clear")
        self.li_clear_btn.setToolTip(
            "Remove the saved LinkedIn cookie. Wiped from tracker.db."
        )
        self.li_clear_btn.clicked.connect(self._clear_linkedin_cookie)
        li_row.addWidget(self.li_clear_btn)
        layout.addLayout(li_row)

        li_warn = QLabel(
            "<i>This cookie represents your active LinkedIn session "
            "— anyone with access to <code>tracker.db</code> can use "
            "it to act as you on LinkedIn until LinkedIn rotates the "
            "cookie (typically every 6–12 months, or on logout). The "
            "cookie is sent only to <code>linkedin.com</code> and is "
            "never logged. LinkedIn may rate-limit or temporarily "
            "challenge automated requests; if enrichment stops "
            "working, refresh the cookie or wait a few minutes.</i>"
        )
        li_warn.setWordWrap(True)
        li_warn.setStyleSheet("color: #888;")
        layout.addWidget(li_warn)

        # --- Debugging section ------------------------------------------
        layout.addSpacing(16)
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setFrameShadow(QFrame.Sunken)
        layout.addWidget(sep)

        layout.addWidget(self._section_label("Ghost threshold"))
        layout.addWidget(QLabel(
            "At startup, applications that haven't been rejected or "
            "offered, and haven't had any activity for this many days, "
            "get marked as Ghosted. The default is 56 days (8 weeks). "
            "Set higher to ghost less aggressively, lower to ghost "
            "sooner. Changes take effect the next time you launch."
        ))
        ghost_row = QHBoxLayout()
        ghost_row.addWidget(QLabel("Days without activity before ghosting:"))
        self.ghost_threshold_spin = QSpinBox()
        # 1..3650 = "one day" to "ten years"; anything outside that is
        # almost certainly a typo.
        self.ghost_threshold_spin.setMinimum(1)
        self.ghost_threshold_spin.setMaximum(3650)
        self.ghost_threshold_spin.setSuffix(" days")
        self.ghost_threshold_spin.setValue(db.get_ghost_threshold_days())
        self.ghost_threshold_spin.valueChanged.connect(
            self._on_ghost_threshold_changed
        )
        ghost_row.addWidget(self.ghost_threshold_spin)
        ghost_row.addStretch(1)
        layout.addLayout(ghost_row)

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.HLine)
        sep2.setFrameShadow(QFrame.Sunken)
        layout.addWidget(sep2)

        layout.addWidget(self._section_label("Debugging"))

        self.debug_checkbox = QCheckBox(
            "Enable verbose debug logging (writes detailed startup and "
            "operation events to the log file)"
        )
        self.debug_checkbox.setChecked(db.get_debug_enabled())
        self.debug_checkbox.stateChanged.connect(self._on_debug_toggled)
        layout.addWidget(self.debug_checkbox)

        debug_buttons = QHBoxLayout()
        self.open_log_btn = QPushButton("Open Debug Log")
        self.open_log_btn.clicked.connect(self._open_log_file)
        debug_buttons.addWidget(self.open_log_btn)

        self.open_wire_log_btn = QPushButton("Open Wire Log")
        self.open_wire_log_btn.setToolTip(
            "Detailed dump of every HTTP request, response, and LLM "
            "prompt/completion during research. Only written when "
            "verbose debug logging is on."
        )
        self.open_wire_log_btn.clicked.connect(self._open_wire_log)
        debug_buttons.addWidget(self.open_wire_log_btn)

        self.open_log_dir_btn = QPushButton("Open Log Folder")
        self.open_log_dir_btn.clicked.connect(self._open_log_folder)
        debug_buttons.addWidget(self.open_log_dir_btn)

        debug_buttons.addStretch(1)
        layout.addLayout(debug_buttons)

        log_path_label = QLabel(
            f"<i>Log file:</i> {logger.get_log_path()}<br>"
            f"<i>Wire log:</i> {logger.get_wire_log_path()}"
        )
        log_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        log_path_label.setWordWrap(True)
        layout.addWidget(log_path_label)

        layout.addSpacing(8)
        db_path_label = QLabel(
            f"<b>Database location:</b> <i>{db.get_db_path()}</i>"
        )
        db_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(db_path_label)

        layout.addStretch(1)

        self.refresh()
        log.debug("SettingsTab construction complete")

    def _section_label(self, text: str) -> QLabel:
        """A bold, accent-colored section heading.

        Settings has many vertically-stacked sections (Directories,
        Recognised filenames, Research source, LinkedIn, Debugging).
        Coloring the headings in the accent blue makes the structure
        scannable without adding more separators or whitespace.
        """
        label = QLabel(text)
        label.setStyleSheet(
            "QLabel { color: #1f3864; font-weight: 600; font-size: 11pt; }"
        )
        return label

    def refresh(self) -> None:
        self.list_widget.clear()
        for d in db.get_directories():
            self.list_widget.addItem(d)
        # Re-sync the checkbox in case the setting was changed elsewhere.
        try:
            self.debug_checkbox.blockSignals(True)
            self.debug_checkbox.setChecked(db.get_debug_enabled())
        finally:
            self.debug_checkbox.blockSignals(False)
        # Sync the ghost-threshold spinner. Block signals so an
        # in-process change doesn't fire valueChanged and feed back
        # into the DB.
        try:
            self.ghost_threshold_spin.blockSignals(True)
            self.ghost_threshold_spin.setValue(db.get_ghost_threshold_days())
        finally:
            self.ghost_threshold_spin.blockSignals(False)
        # Sync the compose output dir field.
        from compose_tab import OUTPUT_DIR_KEY
        self.compose_output_edit.setText(db.get_setting(OUTPUT_DIR_KEY, "") or "")
        # Sync the data-storage-location labels.
        self._refresh_storage_labels()
        # Sync the LLM controls from settings.
        self._load_llm_settings()

    # -- compose output dir ---------------------------------------------

    def _pick_compose_output_dir(self) -> None:
        from compose_tab import OUTPUT_DIR_KEY
        # Pre-fill with the existing setting if present, else home.
        start = db.get_setting(OUTPUT_DIR_KEY, "") or os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(
            self, "Choose Compose Output Folder", start
        )
        if not path:
            return
        log.info("Compose output dir set to: %s", path)
        db.set_setting(OUTPUT_DIR_KEY, path)
        self.compose_output_edit.setText(path)

    def _clear_compose_output_dir(self) -> None:
        from compose_tab import OUTPUT_DIR_KEY
        log.info("Compose output dir cleared")
        db.set_setting(OUTPUT_DIR_KEY, "")
        self.compose_output_edit.setText("")

    # -- data storage location ------------------------------------------

    def _change_storage_location(self) -> None:
        """Let the user move the database to a new folder (e.g. network drive).

        Flow:
          * Ask for a folder.
          * If a tracker.db already exists there, offer to USE it (just
            re-point; their other machine put it there).
          * If not, offer to COPY the current database into it
            (migrate, so data carries across).
          * Either way the change only takes effect after a restart.
        """
        start = str(db.get_db_dir())
        path = QFileDialog.getExistingDirectory(
            self, "Choose Data Storage Folder", start
        )
        if not path:
            return

        # Don't bother if they picked the folder it's already in.
        try:
            same = os.path.normcase(os.path.abspath(path)) == \
                   os.path.normcase(os.path.abspath(str(db.get_db_dir())))
        except Exception:
            same = False
        if same:
            QMessageBox.information(
                self, "No Change",
                "That's already the current data location.",
            )
            return

        if db.db_exists_in(path):
            # A DB is already there -- this is the "second machine
            # points at the network drive" case. Switch to it.
            resp = QMessageBox.question(
                self, "Use Existing Database",
                f"A tracker database already exists in:\n\n{path}\n\n"
                "Use that database? Your current data stays where it "
                "is (it won't be deleted), but the app will switch to "
                "the one in this folder after you restart.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if resp != QMessageBox.Yes:
                return
            try:
                db.set_db_dir(path)
            except Exception:
                QMessageBox.critical(
                    self, "Could Not Save",
                    "Failed to record the new location. See the log.",
                )
                return
        else:
            # No DB there yet -- migrate the current one across.
            resp = QMessageBox.question(
                self, "Move Data Here",
                f"Copy your current database into:\n\n{path}\n\n"
                "Your existing data will be carried across. The "
                "original file is left in place as a backup. The app "
                "will use the new location after you restart.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if resp != QMessageBox.Yes:
                return
            try:
                db.migrate_db_to(path)
                db.set_db_dir(path)
            except Exception as exc:
                log.exception("Could not migrate database")
                QMessageBox.critical(
                    self, "Could Not Move Data",
                    f"Failed to copy the database:\n\n{exc}\n\n"
                    "The location was not changed.",
                )
                return

        self._refresh_storage_labels()
        QMessageBox.information(
            self, "Restart Required",
            "The data location has been updated. Please close and "
            "reopen the app for the change to take effect.",
        )

    def _reset_storage_location(self) -> None:
        """Revert to the default per-machine app folder."""
        default_dir = str(db.get_app_dir())
        if os.path.normcase(os.path.abspath(str(db.get_db_dir()))) == \
           os.path.normcase(os.path.abspath(default_dir)):
            QMessageBox.information(
                self, "No Change",
                "The data is already in the default location.",
            )
            return
        resp = QMessageBox.question(
            self, "Reset to Default",
            "Switch back to the default local data folder?\n\n"
            "This only changes which database the app opens on next "
            "launch — it does not move or delete any data. If you want "
            "your network-drive data locally, copy tracker.db yourself "
            "first.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if resp != QMessageBox.Yes:
            return
        try:
            db.set_db_dir(None)
        except Exception:
            QMessageBox.critical(
                self, "Could Not Save",
                "Failed to reset the location. See the log.",
            )
            return
        self._refresh_storage_labels()
        QMessageBox.information(
            self, "Restart Required",
            "Reverted to the default location. Please close and reopen "
            "the app for the change to take effect.",
        )

    def _refresh_storage_labels(self) -> None:
        """Update the storage-location edit + the live current-path note."""
        configured = db.get_db_dir()
        default_dir = db.get_app_dir()
        is_default = os.path.normcase(os.path.abspath(str(configured))) == \
            os.path.normcase(os.path.abspath(str(default_dir)))
        # The edit box shows the configured directory, blank if default.
        self.storage_loc_edit.setText("" if is_default else str(configured))
        # The note shows where the DB is actually being read from *this*
        # session (which can differ from configured if a network path
        # was unavailable at launch and we fell back).
        active = db.get_db_path()
        note = f"Active database this session: {active}"
        if not is_default:
            note += (
                "  —  the configured location takes effect on next "
                "launch if it isn't already active."
            )
        self.storage_current_label.setText(note)

    # -- directories ----------------------------------------------------

    def _add_directory(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Select Directory")
        if path:
            log.info("User added directory: %s", path)
            db.add_directory(path)
            self.refresh()
            self.directoriesChanged.emit()

    def _remove_directory(self) -> None:
        item = self.list_widget.currentItem()
        if not item:
            return
        path = item.text()
        if QMessageBox.question(
            self, "Remove Directory",
            f"Stop scanning this directory?\n\n{path}",
        ) == QMessageBox.Yes:
            log.info("User removed directory: %s", path)
            db.remove_directory(path)
            self.refresh()
            self.directoriesChanged.emit()

    # -- LLM section ----------------------------------------------------

    def _load_llm_settings(self) -> None:
        """Populate the LLM widgets from saved settings."""
        self._reload_llm_keys_list()
        self._reload_use_case_combos()
        # LinkedIn cookie isn't gated on the LLM toggle -- it works
        # independently for the scrape backend too.
        self.li_cookie_edit.blockSignals(True)
        try:
            self.li_cookie_edit.setText(research_dispatch.get_linkedin_cookie())
        finally:
            self.li_cookie_edit.blockSignals(False)

    # --- Key library list ----------------------------------------------

    def _reload_llm_keys_list(self) -> None:
        """Repopulate the saved-keys list, preserving selection by id."""
        prev_id = self._selected_llm_key_id()
        self.llm_keys_list.blockSignals(True)
        try:
            self.llm_keys_list.clear()
            for entry in db.list_llm_keys():
                masked = self._mask_api_key(entry["api_key"])
                provider_label = llm_researcher.get_provider_label(
                    entry["provider"], entry["model"]
                )
                item = QListWidgetItem(
                    f"{entry['name']}  ·  {provider_label}  ·  {masked}"
                )
                item.setData(Qt.UserRole, entry["id"])
                item.setToolTip(
                    f"Provider: {entry['provider']}\n"
                    f"Model: {entry['model']}\n"
                    f"Key: {masked}"
                )
                self.llm_keys_list.addItem(item)
                if prev_id is not None and entry["id"] == prev_id:
                    self.llm_keys_list.setCurrentItem(item)
        finally:
            self.llm_keys_list.blockSignals(False)
        self._update_llm_key_buttons()

    @staticmethod
    def _mask_api_key(key: str) -> str:
        """Return a display-safe version of an API key.

        Show the first four characters (typical provider prefix:
        ``sk-`` for OpenAI, ``sk-ant-`` for Anthropic, etc.) and the
        last four, with bullets in between. Empty / very short keys
        get fully masked so we don't accidentally leak a usable
        substring.
        """
        if not key:
            return ""
        if len(key) <= 12:
            return "•" * len(key)
        return f"{key[:4]}{'•' * 8}{key[-4:]}"

    def _selected_llm_key_id(self) -> Optional[int]:
        item = self.llm_keys_list.currentItem()
        return None if item is None else item.data(Qt.UserRole)

    def _update_llm_key_buttons(self) -> None:
        has_selection = self._selected_llm_key_id() is not None
        self.llm_keys_edit_btn.setEnabled(has_selection)
        self.llm_keys_delete_btn.setEnabled(has_selection)

    def _add_llm_key(self) -> None:
        dlg = _LlmKeyDialog(self)
        if dlg.exec() == QDialog.Accepted:
            name, provider, model, key = dlg.values()
            try:
                new_id = db.add_llm_key(name, provider, model, key)
            except Exception as exc:
                log.exception("Could not add LLM key")
                QMessageBox.critical(self, "Could Not Save", str(exc))
                return
            self._reload_llm_keys_list()
            self._reload_use_case_combos()
            # Select the new entry.
            for i in range(self.llm_keys_list.count()):
                if self.llm_keys_list.item(i).data(Qt.UserRole) == new_id:
                    self.llm_keys_list.setCurrentRow(i)
                    break

    def _edit_llm_key(self) -> None:
        kid = self._selected_llm_key_id()
        if kid is None:
            return
        entry = db.get_llm_key(kid)
        if not entry:
            return
        dlg = _LlmKeyDialog(
            self,
            name=entry["name"], provider=entry["provider"],
            model=entry["model"], api_key=entry["api_key"],
        )
        if dlg.exec() == QDialog.Accepted:
            name, provider, model, key = dlg.values()
            try:
                db.update_llm_key(kid, name, provider, model, key)
            except Exception as exc:
                log.exception("Could not update LLM key")
                QMessageBox.critical(self, "Could Not Save", str(exc))
                return
            self._reload_llm_keys_list()
            self._reload_use_case_combos()

    def _delete_llm_key(self) -> None:
        kid = self._selected_llm_key_id()
        if kid is None:
            return
        entry = db.get_llm_key(kid)
        name = (entry or {}).get("name") or "this key"
        if QMessageBox.question(
            self, "Delete API Key",
            f"Delete the saved API key “{name}”?\n\n"
            "Any use case currently assigned to this key will be set "
            "back to (none).",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        log.info("User deleted LLM key id=%d (%r)", kid, name)
        db.delete_llm_key(kid)
        self._reload_llm_keys_list()
        self._reload_use_case_combos()

    # --- Use-case dropdowns --------------------------------------------

    def _reload_use_case_combos(self) -> None:
        """Repopulate each use-case combo with the current key library."""
        entries = db.list_llm_keys()
        for uc_key, _label, _hint in db.LLM_USE_CASES:
            combo = self._use_case_combos.get(uc_key)
            if combo is None:
                continue
            combo.blockSignals(True)
            try:
                combo.clear()
                # First item is "(none)" with no userData -- selecting
                # it clears the assignment.
                combo.addItem("(none)", None)
                for entry in entries:
                    label = (
                        f"{entry['name']}  ·  "
                        f"{llm_researcher.get_provider_label(entry['provider'], entry['model'])}"
                    )
                    combo.addItem(label, entry["id"])
                # Restore the saved assignment, falling back to (none).
                assigned = db.get_llm_key_for_use_case(uc_key)
                target_id = assigned["id"] if assigned else None
                for i in range(combo.count()):
                    if combo.itemData(i) == target_id:
                        combo.setCurrentIndex(i)
                        break
            finally:
                combo.blockSignals(False)

    def _on_use_case_changed(self, use_case: str) -> None:
        """Persist the dropdown selection back to the settings table."""
        combo = self._use_case_combos.get(use_case)
        if combo is None:
            return
        kid = combo.currentData()
        log.info("Use case %r -> key id=%s", use_case, kid)
        try:
            db.set_llm_key_for_use_case(use_case, kid)
        except Exception:
            log.exception("Could not update use-case assignment")

    # --- LinkedIn cookie handlers ----------------------------------------

    def _on_linkedin_cookie_changed(self) -> None:
        new_cookie = self.li_cookie_edit.text().strip()
        log.info(
            "User updated LinkedIn cookie (set=%s, length=%d)",
            bool(new_cookie),
            len(new_cookie),
        )
        research_dispatch.set_linkedin_cookie(new_cookie)

    def _on_show_li_toggled(self, shown: bool) -> None:
        self.li_cookie_edit.setEchoMode(
            QLineEdit.Normal if shown else QLineEdit.Password
        )
        self.li_show_btn.setText("Hide" if shown else "Show")

    def _clear_linkedin_cookie(self) -> None:
        if (not research_dispatch.get_linkedin_cookie().strip()
                and not self.li_cookie_edit.text().strip()):
            return
        if QMessageBox.question(
            self, "Clear LinkedIn Cookie",
            "Remove the saved LinkedIn cookie?\n\n"
            "Authenticated LinkedIn enrichment will stop until you "
            "paste a new one. You can also let LinkedIn invalidate "
            "the cookie naturally by logging out of your browser "
            "session.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        log.info("User cleared LinkedIn cookie")
        research_dispatch.set_linkedin_cookie("")
        self.li_cookie_edit.blockSignals(True)
        self.li_cookie_edit.clear()
        self.li_cookie_edit.blockSignals(False)

    def _test_llm_connection(self) -> None:
        # Test Connection now lives inside the per-key Add/Edit dialog
        # (a single test target makes more sense than a global one).
        # This stub remains so any stale signal connection doesn't
        # crash; it just routes to the dialog if a key is selected.
        if self._selected_llm_key_id() is not None:
            self._edit_llm_key()

    # -- debug section --------------------------------------------------

    def _on_debug_toggled(self, state: int) -> None:
        enabled = bool(state)
        log.info("User toggled debug logging: %s", enabled)
        try:
            db.set_debug_enabled(enabled)
            logger.set_verbose(enabled)
            self.debugToggled.emit(enabled)
        except Exception:
            log.exception("Failed to apply debug toggle")
            QMessageBox.warning(
                self, "Debug Toggle",
                "Could not save the debug setting. See the log for details.",
            )

    def _on_ghost_threshold_changed(self, value: int) -> None:
        """Persist the ghost threshold whenever the user adjusts the spinner.

        The spinner already enforces the >= 1 constraint via its
        minimum, so we don't expect ``ValueError`` from
        ``set_ghost_threshold_days`` -- but we catch it anyway in
        case Qt routes a stray value through here during teardown.
        The new value only takes effect on the *next* launch; we
        don't re-run the auto-ghost pass mid-session.
        """
        log.info("User set ghost threshold: %d days", value)
        try:
            db.set_ghost_threshold_days(value)
        except Exception:
            log.exception("Failed to save ghost threshold")

    def _open_log_file(self) -> None:
        path = logger.get_log_path()
        log.info("User opening debug log: %s", path)
        if not path.exists():
            QMessageBox.information(
                self, "No Log Yet",
                f"The debug log has not been created yet.\n\nExpected at:\n{path}",
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_wire_log(self) -> None:
        path = logger.get_wire_log_path()
        log.info("User opening wire log: %s", path)
        if not path.exists():
            QMessageBox.information(
                self, "No Wire Log Yet",
                "The wire log has not been written yet.\n\n"
                "Wire logging only happens when verbose debug mode is on "
                "AND research has been run since the last app restart.\n\n"
                f"Expected at:\n{path}",
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_log_folder(self) -> None:
        folder = logger.get_log_dir()
        log.info("User opening log folder: %s", folder)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


# ----------------------------- Main window --------------------------------

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        log.info("Constructing MainWindow")
        self.setWindowTitle("Job Application Tracker")
        self.resize(1320, 740)

        self.tabs = QTabWidget(self)
        # Object name lets the global stylesheet target this widget
        # specifically (#mainTabs in styles.py) -- distinguishes the
        # main strip from the side panel's QTabWidget so we can give
        # them different colours.
        self.tabs.setObjectName("mainTabs")
        log.debug("Building Applications tab")
        self.applications_tab = ApplicationsTab(self)
        log.debug("Building Expertise tab")
        from expertise_tab import ExpertiseTab
        self.expertise_tab = ExpertiseTab(self)
        log.debug("Building Reputation tab")
        from reputation_tab import ReputationTab
        self.reputation_tab = ReputationTab(self)
        log.debug("Building Resume tab")
        from resume_tab import ResumeTab
        self.resume_tab = ResumeTab(self)
        log.debug("Building Community tab")
        from community_tab import CommunityTab
        self.community_tab = CommunityTab(self)
        log.debug("Building Compose tab")
        from compose_tab import ComposeTab
        self.compose_tab = ComposeTab(self)
        # When Compose creates an application row from a JD, refresh
        # the table so the row appears immediately and select it so
        # the user can verify what was attached.
        self.compose_tab.applicationCreated.connect(
            self._on_application_created_from_compose
        )
        log.debug("Building Interview tab")
        from interview_tab import InterviewTab
        self.interview_tab = InterviewTab(self)
        # When the Interview tab generates a guide, refresh the table
        # so the new Interview Guide column lights up immediately.
        self.interview_tab.guideGenerated.connect(
            lambda _aid: self.applications_tab.refresh()
        )
        log.debug("Building Settings tab")
        self.settings_tab = SettingsTab(self)
        self.tabs.addTab(self.applications_tab, "Applications")
        self.tabs.addTab(self.compose_tab, "Compose")
        self.tabs.addTab(self.interview_tab, "Interview")
        self.tabs.addTab(self.expertise_tab, "Expertise")
        self.tabs.addTab(self.reputation_tab, "Reputation")
        self.tabs.addTab(self.resume_tab, "Resume")
        self.tabs.addTab(self.community_tab, "Community")
        self.tabs.addTab(self.settings_tab, "Settings")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.settings_tab.debugToggled.connect(
            lambda _: self.applications_tab.update_debug_visibility()
        )

        # Sync the Interview tab's selected-application readout when
        # the table selection changes. The InterviewTab itself doesn't
        # subscribe to model events; the MainWindow funnels selection
        # through here.
        self.applications_tab.applicationSelected.connect(
            self.interview_tab.set_application
        )
        self.setCentralWidget(self.tabs)

        self.setStatusBar(QStatusBar(self))
        self.statusBar().showMessage(f"Database: {db.get_db_path()}")
        log.info("MainWindow construction complete")

    def _on_tab_changed(self, index: int) -> None:
        if index == 0:
            self.applications_tab.refresh()
        elif index == 1:
            # Compose tab's Community section depends on the
            # accomplishment / volunteer lists managed on the
            # Community tab, so we refresh here to pick up adds /
            # edits / deletes the user just made.
            self.compose_tab.refresh()
        elif index == 2:
            # Interview tab. Sync the selected application before
            # refreshing so the right-pane readout reflects whatever
            # the user has selected on the Applications table.
            current_id = self.applications_tab._current_app_id()
            self.interview_tab.set_application(current_id)
            self.interview_tab.refresh()
        elif index == 3:
            self.expertise_tab.refresh()
        elif index == 4:
            self.reputation_tab.refresh()
        elif index == 5:
            self.resume_tab.refresh()
        elif index == 6:
            self.community_tab.refresh()
        elif index == 7:
            self.settings_tab.refresh()

    def focus_application_research(self, app_id: int) -> None:
        """Switch to Applications, select the given row, show Research.

        Used after a pending JD is attached to a freshly-scanned
        application -- the user gets dropped right onto the Research
        panel for the application they just confirmed, so they can
        see the attached data without having to navigate.
        """
        # Tab 0 is Applications. Switch first so the table refresh
        # (triggered by the tab change) finishes before we try to
        # select a row -- otherwise the row index might not exist
        # yet in the proxy.
        self.tabs.setCurrentIndex(0)
        try:
            self.applications_tab._select_app_id(app_id)
        except Exception:
            log.exception("Could not select app id=%d after attach", app_id)
            return
        # Switch the side panel to its Research tab. Tab indexes:
        # Details=0, Research=1, Notes=2, Timeline=3, Messages=4.
        try:
            panel = self.applications_tab.detail_panel
            for i in range(panel.tabs.count()):
                if panel.tabs.tabText(i) == "Research":
                    panel.tabs.setCurrentIndex(i)
                    break
        except Exception:
            log.exception("Could not switch side panel to Research")

    def _on_application_created_from_compose(self, app_id: int) -> None:
        """Refresh the table when Compose creates a new application row.

        We deliberately don't auto-switch tabs to Applications -- the
        user is in the middle of the Compose workflow, possibly about
        to do another generate or copy the markdown out. They can
        flip to Applications themselves when they're ready. We do
        refresh the underlying model so the new row is present in
        the table the moment they switch.
        """
        log.info("Compose created application id=%d; refreshing table", app_id)
        try:
            self.applications_tab.refresh()
        except Exception:
            log.exception(
                "Could not refresh Applications tab after Compose-create"
            )

    def _on_application_created_from_compose(self, app_id: int) -> None:
        """Refresh the Applications table after Compose creates a row.

        We don't auto-switch to the Applications tab -- the user is
        on Compose and a forced tab switch would surprise them. The
        confirmation dialog from Generate MD already tells them the
        row was added. Refresh just makes sure the table is current
        when they do switch over.
        """
        try:
            self.applications_tab.refresh()
        except Exception:
            log.exception(
                "Could not refresh Applications after Compose created "
                "row id=%d", app_id,
            )

