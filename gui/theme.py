"""Modern commercial Dark & Light QSS theme system for PySide6 Desktop GUI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from PySide6.QtWidgets import QApplication, QWidget

ThemeMode = Literal["dark", "light"]


@dataclass(frozen=True)
class ThemePalette:
    """Semantic color tokens for consistent styling across widgets and status pills."""

    mode: ThemeMode
    bg_shell: str
    bg_canvas: str
    bg_card: str
    bg_card_alt: str
    bg_input: str
    border_subtle: str
    border_focus: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent_primary: str
    accent_primary_hover: str
    accent_on_primary: str
    nav_active_bg: str
    nav_active_text: str
    badge_ok_bg: str
    badge_ok_text: str
    badge_warn_bg: str
    badge_warn_text: str
    badge_err_bg: str
    badge_err_text: str
    badge_neutral_bg: str
    badge_neutral_text: str


DARK_PALETTE = ThemePalette(
    mode="dark",
    bg_shell="#0B1917",
    bg_canvas="#0F211E",
    bg_card="#162D29",
    bg_card_alt="#1B3631",
    bg_input="#122622",
    border_subtle="#254640",
    border_focus="#5CE67E",
    text_primary="#F3F8F7",
    text_secondary="#B8CCC8",
    text_muted="#7E9994",
    accent_primary="#5CE67E",
    accent_primary_hover="#74EE92",
    accent_on_primary="#082015",
    nav_active_bg="#F3F8F7",
    nav_active_text="#0B1917",
    badge_ok_bg="#143B27",
    badge_ok_text="#5CE67E",
    badge_warn_bg="#3A2E14",
    badge_warn_text="#FBBF24",
    badge_err_bg="#3E1B21",
    badge_err_text="#FB7185",
    badge_neutral_bg="#1E3833",
    badge_neutral_text="#A7C0BC",
)

LIGHT_PALETTE = ThemePalette(
    mode="light",
    bg_shell="#0E221F",
    bg_canvas="#F4F7F6",
    bg_card="#FFFFFF",
    bg_card_alt="#EEF4F2",
    bg_input="#FFFFFF",
    border_subtle="#DCE6E3",
    border_focus="#16A34A",
    text_primary="#102320",
    text_secondary="#3F5954",
    text_muted="#6E8782",
    accent_primary="#16A34A",
    accent_primary_hover="#15803D",
    accent_on_primary="#FFFFFF",
    nav_active_bg="#D8F8DF",
    nav_active_text="#0B1917",
    badge_ok_bg="#DCFCE7",
    badge_ok_text="#15803D",
    badge_warn_bg="#FEF3C7",
    badge_warn_text="#B45309",
    badge_err_bg="#FFE4E6",
    badge_err_text="#BE123C",
    badge_neutral_bg="#E6EFEC",
    badge_neutral_text="#415A55",
)


def get_palette(mode: ThemeMode) -> ThemePalette:
    return DARK_PALETTE if mode == "dark" else LIGHT_PALETTE


def build_stylesheet(mode: ThemeMode = "dark") -> str:
    """Generate comprehensive QSS stylesheet for the chosen theme mode."""
    p = get_palette(mode)
    sidebar_text = "#B8CCC8"
    sidebar_muted = "#6E8E88"
    sidebar_hover = "#162E2A"

    return f"""
    QMainWindow, QWidget#RootContainer {{
        background-color: {p.bg_canvas};
        color: {p.text_primary};
        font-family: "Segoe UI", "Inter", sans-serif;
        font-size: 13px;
    }}

    QDialog {{
        background-color: {p.bg_canvas};
        color: {p.text_primary};
        font-family: "Segoe UI", "Inter", sans-serif;
        font-size: 13px;
    }}

    QCheckBox {{
        color: {p.text_primary};
        spacing: 8px;
        font-size: 13px;
        font-weight: 600;
    }}

    QCheckBox::indicator {{
        width: 18px;
        height: 18px;
        border-radius: 5px;
        border: 1px solid {p.border_subtle};
        background-color: {p.bg_input};
    }}

    QCheckBox::indicator:checked {{
        background-color: {p.accent_primary};
        border-color: {p.accent_primary};
    }}

    /* Sidebar */
    QFrame#SidebarFrame {{
        background-color: {p.bg_shell};
        border-right: 1px solid #1C3732;
    }}

    QLabel#BrandBadge {{
        background-color: #5CE67E;
        color: #082015;
        font-weight: 800;
        font-size: 15px;
        border-radius: 9px;
    }}

    QLabel#BrandTitle {{
        color: #F3F8F7;
        font-size: 15px;
        font-weight: 700;
    }}

    QLabel#BrandSubtitle {{
        color: {sidebar_muted};
        font-size: 11px;
    }}

    QLabel#SidebarSectionLabel {{
        color: {sidebar_muted};
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 0.8px;
        padding-left: 10px;
    }}

    QPushButton[navItem="true"] {{
        background-color: transparent;
        color: {sidebar_text};
        border: none;
        border-radius: 10px;
        padding: 10px 14px;
        text-align: left;
        font-size: 13px;
        font-weight: 600;
    }}

    QPushButton[navItem="true"]:hover {{
        background-color: {sidebar_hover};
        color: #FFFFFF;
    }}

    QPushButton[navItem="true"]:checked {{
        background-color: {p.nav_active_bg};
        color: {p.nav_active_text};
        font-weight: 700;
    }}

    QPushButton#ThemeSwitchButton {{
        background-color: #152C28;
        color: #D2E5E1;
        border: 1px solid #24453F;
        border-radius: 9px;
        padding: 8px 12px;
        font-size: 12px;
        font-weight: 600;
    }}

    QPushButton#ThemeSwitchButton:hover {{
        background-color: #1D3A35;
        border-color: #5CE67E;
    }}

    QLabel#SidebarFooterLabel {{
        color: {sidebar_muted};
        font-size: 11px;
    }}

    /* Top Header Bar */
    QFrame#HeaderBar {{
        background-color: {p.bg_card};
        border-bottom: 1px solid {p.border_subtle};
    }}

    QLabel#HeaderPageTitle {{
        color: {p.text_primary};
        font-size: 19px;
        font-weight: 700;
    }}

    QLabel#HeaderPageSubtitle {{
        color: {p.text_muted};
        font-size: 12px;
    }}

    /* Cards & Surfaces */
    QFrame[card="true"] {{
        background-color: {p.bg_card};
        border: 1px solid {p.border_subtle};
        border-radius: 14px;
    }}

    QFrame[cardAlt="true"] {{
        background-color: {p.bg_card_alt};
        border: 1px solid {p.border_subtle};
        border-radius: 14px;
    }}

    QLabel[role="cardLabel"] {{
        color: {p.text_muted};
        font-size: 12px;
        font-weight: 600;
    }}

    QLabel[role="kpiValue"] {{
        color: {p.text_primary};
        font-size: 28px;
        font-weight: 700;
    }}

    QLabel[role="kpiSubtext"] {{
        color: {p.text_secondary};
        font-size: 12px;
    }}

    QLabel[role="sectionTitle"] {{
        color: {p.text_primary};
        font-size: 15px;
        font-weight: 700;
    }}

    QLabel[role="mutedText"] {{
        color: {p.text_muted};
        font-size: 12px;
    }}

    /* Buttons */
    QPushButton[variant="primary"] {{
        background-color: {p.accent_primary};
        color: {p.accent_on_primary};
        border: none;
        border-radius: 10px;
        padding: 9px 18px;
        font-size: 13px;
        font-weight: 700;
    }}

    QPushButton[variant="primary"]:hover {{
        background-color: {p.accent_primary_hover};
    }}

    QPushButton[variant="primary"]:disabled {{
        background-color: {p.border_subtle};
        color: {p.text_muted};
    }}

    QPushButton[variant="secondary"] {{
        background-color: {p.bg_card_alt};
        color: {p.text_primary};
        border: 1px solid {p.border_subtle};
        border-radius: 10px;
        padding: 8px 15px;
        font-size: 12px;
        font-weight: 600;
    }}

    QPushButton[variant="secondary"]:hover {{
        border-color: {p.accent_primary};
    }}

    /* Inputs */
    QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {{
        background-color: {p.bg_input};
        color: {p.text_primary};
        border: 1px solid {p.border_subtle};
        border-radius: 9px;
        padding: 8px 12px;
        font-size: 13px;
    }}

    QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{
        border: 1px solid {p.border_focus};
    }}

    /* Progress Bar */
    QProgressBar {{
        background-color: {p.bg_input};
        border: 1px solid {p.border_subtle};
        border-radius: 8px;
        text-align: center;
        color: {p.text_primary};
        font-size: 11px;
        font-weight: 700;
        min-height: 18px;
    }}

    QProgressBar::chunk {{
        background-color: {p.accent_primary};
        border-radius: 7px;
    }}

    /* Tables */
    QTableWidget {{
        background-color: {p.bg_card};
        alternate-background-color: {p.bg_card_alt};
        color: {p.text_primary};
        border: 1px solid {p.border_subtle};
        border-radius: 12px;
        gridline-color: {p.border_subtle};
        selection-background-color: {p.badge_ok_bg};
        selection-color: {p.text_primary};
    }}

    QHeaderView::section {{
        background-color: {p.bg_card_alt};
        color: {p.text_secondary};
        border: none;
        border-bottom: 1px solid {p.border_subtle};
        padding: 10px 12px;
        font-size: 12px;
        font-weight: 700;
    }}

    QScrollArea {{
        border: none;
        background-color: transparent;
    }}

    QScrollArea > QWidget > QWidget {{
        background-color: transparent;
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px;
    }}

    QScrollBar::handle:vertical {{
        background: {p.border_subtle};
        border-radius: 4px;
        min-height: 24px;
    }}
    """


def format_pill_stylesheet(variant: str, mode: ThemeMode = "dark") -> str:
    """Return inline QSS for semantic status pills ('ok', 'warn', 'err', 'neutral')."""
    p = get_palette(mode)
    mapping = {
        "ok": (p.badge_ok_bg, p.badge_ok_text),
        "warn": (p.badge_warn_bg, p.badge_warn_text),
        "err": (p.badge_err_bg, p.badge_err_text),
        "neutral": (p.badge_neutral_bg, p.badge_neutral_text),
    }
    bg, fg = mapping.get(variant, (p.badge_neutral_bg, p.badge_neutral_text))
    return (
        f"background-color: {bg}; color: {fg}; border-radius: 11px; "
        f"padding: 4px 11px; font-size: 11px; font-weight: 700;"
    )


class ThemeManager:
    """Manages active application theme and notifies widgets requiring pill restyling."""

    def __init__(self, initial_mode: ThemeMode = "dark") -> None:
        self._mode: ThemeMode = initial_mode

    @property
    def mode(self) -> ThemeMode:
        return self._mode

    def apply(self, app_or_widget: QApplication | QWidget, mode: ThemeMode | None = None) -> None:
        if mode is not None:
            self._mode = mode
        stylesheet = build_stylesheet(self._mode)
        app_or_widget.setStyleSheet(stylesheet)

    def toggle(self, app_or_widget: QApplication | QWidget) -> ThemeMode:
        new_mode: ThemeMode = "light" if self._mode == "dark" else "dark"
        self.apply(app_or_widget, new_mode)
        return new_mode
