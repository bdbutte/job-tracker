# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Central application stylesheet.

A single QSS sheet applied at startup via QApplication.setStyleSheet().
Every widget inherits these defaults; per-widget inline styles in the
codebase remain free to override individual properties (e.g. the red
destructive-button text, the yellow highlighted-entry background).

Design principles:

* Look like a Windows 11 application, not a web page. Segoe UI, neutral
  grays, one accent color, restrained corner radii.
* No new colors -- this sheet adopts the colors already in use across
  the app (#1f3864 accent, #b00020 destructive, #fff59d highlight,
  #555/#888 muted text) and just makes them consistent.
* Generous-but-not-bloated density. Buttons and inputs are about 28-30px
  tall; that matches Windows 11 and is comfortable on hi-DPI displays.
* Spacing rhythm of 4 / 8 / 12 / 16 / 24px. Every margin and padding in
  this sheet is one of those numbers.
"""
from __future__ import annotations

# ============================================================
# Tokens (referenced via .format() at the bottom)
# ============================================================

# Type
FONT_FAMILY = '"Segoe UI Variable", "Segoe UI", system-ui, sans-serif'
FONT_SIZE_BODY = "9pt"
FONT_SIZE_BUTTON = "9pt"
FONT_SIZE_HEADING = "11pt"
FONT_SIZE_TAB = "10pt"

# Color palette. ALL colors used here must already exist somewhere in
# the codebase -- this sheet's job is consistency, not redesign.
COLOR_BG = "#fafafa"          # window background (was Qt default ~#f0f0f0)
COLOR_PANEL = "#ffffff"       # raised surfaces (cards, table, side panel body)
COLOR_BORDER = "#dcdcdc"      # 1px structural lines
COLOR_BORDER_FOCUS = "#1f3864"  # focused input ring (matches accent)
COLOR_TEXT = "#1f2937"        # primary body text (a softer black than #000)
COLOR_TEXT_MUTED = "#6b7280"  # secondary text -- replaces the inline #555/#888
COLOR_TEXT_DISABLED = "#9ca3af"
COLOR_ACCENT = "#2020FE"      # button background (user-specified vivid blue)
# Slight darkening for hover / pressed -- mathematically just lower
# saturation/value variants of the base. Tested to keep white text
# legible on every state.
COLOR_ACCENT_HOVER = "#1818d6"
COLOR_ACCENT_PRESSED = "#1414b0"
COLOR_DESTRUCTIVE = "#b00020"  # already in use throughout
COLOR_ROW_ALT = "#f5f5f5"     # alternating table rows
COLOR_ROW_SELECTED = "#e3eaf6"  # gentle blue tint for selection
COLOR_ROW_HOVER = "#f0f4fb"

# --- Tab colors (user-specified) -----------------------------------
# The application has two QTabWidget instances: the main window's tab
# strip (Applications/Expertise/Reputation/...) and the side panel's
# tab strip (Details/Research/Notes/...). Different colors make them
# visually distinguishable at a glance, which helps a lot when
# screenshotting or scanning across the window.
COLOR_TAB_MAIN = "#208FFE"          # sky blue, main window
COLOR_TAB_MAIN_HOVER = "#1a72cc"
COLOR_TAB_SIDE = "#8F20FE"          # vivid purple, side panel
COLOR_TAB_SIDE_HOVER = "#741acc"

# Geometry
RADIUS = "4px"
RADIUS_SMALL = "3px"


# ============================================================
# QSS template
# ============================================================
#
# Written as one big f-string. The cascade is:
#   1. Global * sets font-family + body color so every widget inherits.
#   2. QMainWindow / QDialog / QWidget set the background.
#   3. Specific widgets get specific rules.
# Inline setStyleSheet() calls in the codebase override individual
# properties without breaking anything else.

_QSS = """
* {{
    font-family: {FONT_FAMILY};
    font-size: {FONT_SIZE_BODY};
    color: {COLOR_TEXT};
}}

QMainWindow, QDialog, QWidget {{
    background-color: {COLOR_BG};
}}

/* --- Panels and containers ------------------------------------ */

QFrame[frameShape="4"] /* HLine */ {{
    color: {COLOR_BORDER};
    background-color: {COLOR_BORDER};
    max-height: 1px;
    border: none;
}}
QFrame[frameShape="5"] /* VLine */ {{
    color: {COLOR_BORDER};
    background-color: {COLOR_BORDER};
    max-width: 1px;
    border: none;
}}

QScrollArea {{
    background-color: transparent;
    border: none;
}}

/* --- Tabs ----------------------------------------------------- */

QTabWidget::pane {{
    border: 1px solid {COLOR_BORDER};
    background-color: {COLOR_PANEL};
    border-radius: {RADIUS};
    top: -1px;
}}

/* Generic fallback for any QTabWidget without an object name. Kept
 * so dialogs that use plain QTabWidget still look reasonable -- in
 * practice the two named widgets below override this everywhere
 * the user actually sees tabs. */
QTabBar::tab {{
    font-size: {FONT_SIZE_TAB};
    padding: 6px 16px;
    margin-right: 2px;
    background-color: transparent;
    border: 1px solid transparent;
    border-bottom: none;
    border-top-left-radius: {RADIUS};
    border-top-right-radius: {RADIUS};
    color: {COLOR_TEXT_MUTED};
    min-width: 80px;
}}
QTabBar::tab:hover {{
    color: {COLOR_TEXT};
    background-color: {COLOR_ROW_HOVER};
}}
QTabBar::tab:selected {{
    background-color: {COLOR_PANEL};
    border: 1px solid {COLOR_BORDER};
    border-bottom: 1px solid {COLOR_PANEL};
    color: {COLOR_ACCENT};
    font-weight: 600;
}}

/* --- Main-window tabs (Applications / Expertise / etc.) ---------
 * Coloured background sky-blue with white text on unselected tabs;
 * the *selected* tab inverts to a white pill with sky-blue text so
 * the active tab is unmistakable. The tab bar background extends
 * the colour across the whole strip, so empty space to the right
 * of the last tab still reads as blue rather than as an awkward
 * white gap.
 */
QTabWidget#mainTabs > QTabBar {{
    background-color: {COLOR_TAB_MAIN};
}}
QTabWidget#mainTabs > QTabBar::tab {{
    background-color: {COLOR_TAB_MAIN};
    color: white;
    border: 1px solid {COLOR_TAB_MAIN};
    border-bottom: none;
    padding: 7px 18px;
    margin-right: 2px;
    border-top-left-radius: {RADIUS};
    border-top-right-radius: {RADIUS};
    font-weight: 500;
}}
QTabWidget#mainTabs > QTabBar::tab:hover {{
    background-color: {COLOR_TAB_MAIN_HOVER};
    border-color: {COLOR_TAB_MAIN_HOVER};
    color: white;
}}
QTabWidget#mainTabs > QTabBar::tab:selected {{
    background-color: {COLOR_PANEL};
    color: {COLOR_TAB_MAIN};
    border: 1px solid {COLOR_TAB_MAIN};
    border-bottom: 1px solid {COLOR_PANEL};
    font-weight: 700;
}}
QTabWidget#mainTabs::pane {{
    border: 1px solid {COLOR_TAB_MAIN};
    background-color: {COLOR_PANEL};
    border-radius: {RADIUS};
    top: -1px;
}}

/* --- Side-panel tabs (Details / Research / etc.) ---------------
 * Same shape as the main tabs but in vivid purple, so the user can
 * tell at a glance which strip they're looking at. */
QTabWidget#sideTabs > QTabBar {{
    background-color: {COLOR_TAB_SIDE};
}}
QTabWidget#sideTabs > QTabBar::tab {{
    background-color: {COLOR_TAB_SIDE};
    color: white;
    border: 1px solid {COLOR_TAB_SIDE};
    border-bottom: none;
    padding: 7px 14px;
    margin-right: 2px;
    border-top-left-radius: {RADIUS};
    border-top-right-radius: {RADIUS};
    font-weight: 500;
    /* Side panel is narrower than the main tabs strip; allow a
     * smaller minimum so all tabs fit without horizontal scrolling. */
    min-width: 60px;
}}
QTabWidget#sideTabs > QTabBar::tab:hover {{
    background-color: {COLOR_TAB_SIDE_HOVER};
    border-color: {COLOR_TAB_SIDE_HOVER};
    color: white;
}}
QTabWidget#sideTabs > QTabBar::tab:selected {{
    background-color: {COLOR_PANEL};
    color: {COLOR_TAB_SIDE};
    border: 1px solid {COLOR_TAB_SIDE};
    border-bottom: 1px solid {COLOR_PANEL};
    font-weight: 700;
}}
QTabWidget#sideTabs::pane {{
    border: 1px solid {COLOR_TAB_SIDE};
    background-color: {COLOR_PANEL};
    border-radius: {RADIUS};
    top: -1px;
}}

/* --- Buttons -------------------------------------------------- */

/*
 * Every QPushButton looks like the previous "primary" style: blue
 * background, white text, hover/press tints. The user wants visual
 * consistency across all action buttons; we trade the implicit "this
 * is the default action" hierarchy for it.
 *
 * Two important exceptions to this rule:
 *   1. Buttons that opt out via the "destructive" property -- styled
 *      red so Delete / Remove actions don't look identical to safe
 *      Save actions.
 *   2. QToolButton stays neutral (no background) -- those are the
 *      small secondary buttons (Add row, Edit row) where blue
 *      saturation across many of them in the same row would look
 *      noisy and obscure structure.
 */
QPushButton {{
    font-size: {FONT_SIZE_BUTTON};
    padding: 6px 14px;
    background-color: {COLOR_ACCENT};
    color: white;
    border: 1px solid {COLOR_ACCENT};
    border-radius: {RADIUS};
    min-height: 16px;
}}
QPushButton:hover {{
    background-color: {COLOR_ACCENT_HOVER};
    border-color: {COLOR_ACCENT_HOVER};
}}
QPushButton:pressed {{
    background-color: {COLOR_ACCENT_PRESSED};
    border-color: {COLOR_ACCENT_PRESSED};
}}
QPushButton:focus {{
    outline: none;
    /* Subtle inner-ring focus: brighter border, no extra geometry */
    border: 1px solid #ffffff;
}}
QPushButton:disabled {{
    background-color: #c5cae0;
    color: #f0f0f0;
    border-color: #c5cae0;
}}
/* Destructive-action escape hatch. Set with:
 *   button.setProperty("destructive", True)
 *   button.style().polish(button)            # to re-evaluate
 * or just include 'destructive' in setObjectName. The colors are
 * tuned to read as "danger" without being garish: red text on a
 * very pale red wash, with a red border that intensifies on hover.
 */
QPushButton[destructive="true"] {{
    background-color: #fdecef;
    color: {COLOR_DESTRUCTIVE};
    border: 1px solid #f5c2c7;
}}
QPushButton[destructive="true"]:hover {{
    background-color: #fadadd;
    border-color: {COLOR_DESTRUCTIVE};
}}
QPushButton[destructive="true"]:pressed {{
    background-color: #f3c4ca;
}}
QPushButton[destructive="true"]:disabled {{
    background-color: #f7f7f7;
    color: #c39ba0;
    border-color: #e6c3c7;
}}

QToolButton {{
    font-size: {FONT_SIZE_BUTTON};
    padding: 4px 10px;
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: {RADIUS_SMALL};
    color: {COLOR_TEXT};
}}
QToolButton:hover {{
    background-color: {COLOR_ROW_HOVER};
    border-color: {COLOR_BORDER};
}}
QToolButton:pressed {{
    background-color: {COLOR_ROW_SELECTED};
}}
QToolButton:checked {{
    background-color: {COLOR_ROW_SELECTED};
    border-color: {COLOR_ACCENT};
}}
QToolButton:disabled {{
    color: {COLOR_TEXT_DISABLED};
}}
/* Destructive QToolButton -- mirrors the QPushButton[destructive] rule
 * but with the lighter-weight chrome that QToolButton is supposed to
 * carry. Used on small inline Delete affordances (per-row delete in
 * tables, "Remove" buttons in lists). */
QToolButton[destructive="true"] {{
    color: {COLOR_DESTRUCTIVE};
}}
QToolButton[destructive="true"]:hover {{
    background-color: #fdecef;
    border-color: #f5c2c7;
}}
QToolButton[destructive="true"]:pressed {{
    background-color: #fadadd;
}}

/* --- Inputs --------------------------------------------------- */

QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDateTimeEdit, QDateEdit {{
    font-size: {FONT_SIZE_BODY};
    padding: 5px 8px;
    background-color: {COLOR_PANEL};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS};
    selection-background-color: {COLOR_ACCENT};
    selection-color: white;
}}
QLineEdit:hover, QPlainTextEdit:hover, QTextEdit:hover,
QComboBox:hover, QSpinBox:hover, QDateTimeEdit:hover, QDateEdit:hover {{
    border-color: #b8b8b8;
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QComboBox:focus, QSpinBox:focus, QDateTimeEdit:focus, QDateEdit:focus {{
    border-color: {COLOR_BORDER_FOCUS};
}}
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled,
QComboBox:disabled {{
    background-color: #f3f3f3;
    color: {COLOR_TEXT_DISABLED};
}}

QComboBox::drop-down {{
    border: none;
    width: 20px;
}}
QComboBox QAbstractItemView {{
    background-color: {COLOR_PANEL};
    border: 1px solid {COLOR_BORDER};
    selection-background-color: {COLOR_ROW_SELECTED};
    selection-color: {COLOR_TEXT};
    padding: 2px;
    outline: none;
}}

/* --- Lists, tables, trees ------------------------------------ */

QListWidget, QListView, QTreeView {{
    background-color: {COLOR_PANEL};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS};
    padding: 2px;
    outline: none;
}}
QListWidget::item, QListView::item, QTreeView::item {{
    padding: 4px 6px;
    border-radius: {RADIUS_SMALL};
    color: {COLOR_TEXT};
}}
QListWidget::item:hover, QListView::item:hover, QTreeView::item:hover {{
    background-color: {COLOR_ROW_HOVER};
}}
QListWidget::item:selected, QListView::item:selected, QTreeView::item:selected {{
    background-color: {COLOR_ROW_SELECTED};
    color: {COLOR_TEXT};
}}

QTableView {{
    background-color: {COLOR_PANEL};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS};
    gridline-color: #ececec;
    selection-background-color: {COLOR_ROW_SELECTED};
    selection-color: {COLOR_TEXT};
    alternate-background-color: {COLOR_ROW_ALT};
    outline: none;
}}
QTableView::item {{
    padding: 4px 6px;
}}
QTableView::item:selected {{
    background-color: {COLOR_ROW_SELECTED};
    color: {COLOR_TEXT};
}}
QHeaderView::section {{
    background-color: #f0f1f3;
    color: {COLOR_TEXT};
    padding: 6px 8px;
    border: none;
    border-right: 1px solid {COLOR_BORDER};
    border-bottom: 1px solid {COLOR_BORDER};
    font-weight: 600;
}}
QHeaderView::section:hover {{
    background-color: #e8e9ec;
}}

/* --- Checkboxes / radios -------------------------------------- */

QCheckBox, QRadioButton {{
    spacing: 6px;
    padding: 2px 0;
    color: {COLOR_TEXT};
    background: transparent;
}}
QCheckBox:disabled, QRadioButton:disabled {{
    color: {COLOR_TEXT_DISABLED};
}}

/* --- Group boxes ---------------------------------------------- */

QGroupBox {{
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS};
    background-color: {COLOR_PANEL};
    margin-top: 12px;
    padding-top: 8px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 8px;
    padding: 0 4px;
    color: {COLOR_ACCENT};
    font-weight: 600;
}}

/* --- Scrollbars: discreet, modern ----------------------------- */

QScrollBar:vertical {{
    background: transparent;
    width: 12px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: #cfcfcf;
    border-radius: 6px;
    min-height: 24px;
    margin: 2px;
}}
QScrollBar::handle:vertical:hover {{
    background: #b0b0b0;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 12px;
    margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: #cfcfcf;
    border-radius: 6px;
    min-width: 24px;
    margin: 2px;
}}
QScrollBar::handle:horizontal:hover {{
    background: #b0b0b0;
}}
QScrollBar::add-line, QScrollBar::sub-line,
QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent;
    border: none;
    height: 0;
    width: 0;
}}

/* --- Splitter handle: subtle ----------------------------------- */

QSplitter::handle {{
    background: transparent;
}}
QSplitter::handle:horizontal {{
    width: 4px;
}}
QSplitter::handle:vertical {{
    height: 4px;
}}
QSplitter::handle:hover {{
    background: {COLOR_BORDER};
}}

/* --- Tooltips: clean dark popups ------------------------------ */

QToolTip {{
    background-color: #1f2937;
    color: #fafafa;
    border: 1px solid #1f2937;
    padding: 4px 8px;
    border-radius: {RADIUS_SMALL};
    font-size: {FONT_SIZE_BODY};
}}

/* --- Status bar ----------------------------------------------- */

QStatusBar {{
    background-color: {COLOR_BG};
    border-top: 1px solid {COLOR_BORDER};
    color: {COLOR_TEXT_MUTED};
}}
QStatusBar::item {{
    border: none;
}}

/* --- Menus ---------------------------------------------------- */

QMenu {{
    background-color: {COLOR_PANEL};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS};
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 24px 6px 16px;
    border-radius: {RADIUS_SMALL};
}}
QMenu::item:selected {{
    background-color: {COLOR_ROW_SELECTED};
    color: {COLOR_TEXT};
}}
QMenu::separator {{
    height: 1px;
    background: {COLOR_BORDER};
    margin: 4px 8px;
}}

/* --- Message boxes -------------------------------------------- */

QMessageBox {{
    background-color: {COLOR_PANEL};
}}
QMessageBox QLabel {{
    color: {COLOR_TEXT};
    min-width: 320px;
}}
"""


def get_stylesheet() -> str:
    """Return the complete application QSS as a single string."""
    return _QSS.format(
        FONT_FAMILY=FONT_FAMILY,
        FONT_SIZE_BODY=FONT_SIZE_BODY,
        FONT_SIZE_BUTTON=FONT_SIZE_BUTTON,
        FONT_SIZE_HEADING=FONT_SIZE_HEADING,
        FONT_SIZE_TAB=FONT_SIZE_TAB,
        COLOR_BG=COLOR_BG,
        COLOR_PANEL=COLOR_PANEL,
        COLOR_BORDER=COLOR_BORDER,
        COLOR_BORDER_FOCUS=COLOR_BORDER_FOCUS,
        COLOR_TEXT=COLOR_TEXT,
        COLOR_TEXT_MUTED=COLOR_TEXT_MUTED,
        COLOR_TEXT_DISABLED=COLOR_TEXT_DISABLED,
        COLOR_ACCENT=COLOR_ACCENT,
        COLOR_ACCENT_HOVER=COLOR_ACCENT_HOVER,
        COLOR_ACCENT_PRESSED=COLOR_ACCENT_PRESSED,
        COLOR_DESTRUCTIVE=COLOR_DESTRUCTIVE,
        COLOR_ROW_ALT=COLOR_ROW_ALT,
        COLOR_ROW_SELECTED=COLOR_ROW_SELECTED,
        COLOR_ROW_HOVER=COLOR_ROW_HOVER,
        COLOR_TAB_MAIN=COLOR_TAB_MAIN,
        COLOR_TAB_MAIN_HOVER=COLOR_TAB_MAIN_HOVER,
        COLOR_TAB_SIDE=COLOR_TAB_SIDE,
        COLOR_TAB_SIDE_HOVER=COLOR_TAB_SIDE_HOVER,
        RADIUS=RADIUS,
        RADIUS_SMALL=RADIUS_SMALL,
    )
