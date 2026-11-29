"""Modern Minimalist Slate-Indigo Dark & Light theme, vector icons, and toggle switches."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QCheckBox, QWidget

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
    bg_shell="#11131F",
    bg_canvas="#161926",
    bg_card="#1E2235",
    bg_card_alt="#252A40",
    bg_input="#151826",
    border_subtle="#2B314B",
    border_focus="#6C63FF",
    text_primary="#F4F6FC",
    text_secondary="#B6BED3",
    text_muted="#7E88A2",
    accent_primary="#635BFF",
    accent_primary_hover="#756EFF",
    accent_on_primary="#FFFFFF",
    nav_active_bg="#5E56F8",
    nav_active_text="#FFFFFF",
    badge_ok_bg="#143829",
    badge_ok_text="#34D399",
    badge_warn_bg="#3B2A14",
    badge_warn_text="#FBBF24",
    badge_err_bg="#3C1B24",
    badge_err_text="#F87171",
    badge_neutral_bg="#252A3F",
    badge_neutral_text="#9BA3B8",
)

LIGHT_PALETTE = ThemePalette(
    mode="light",
    bg_shell="#151828",
    bg_canvas="#F4F6FB",
    bg_card="#FFFFFF",
    bg_card_alt="#EEF1F8",
    bg_input="#FFFFFF",
    border_subtle="#DCE2F0",
    border_focus="#5E56F8",
    text_primary="#141826",
    text_secondary="#465068",
    text_muted="#727D96",
    accent_primary="#5E56F8",
    accent_primary_hover="#4E46E5",
    accent_on_primary="#FFFFFF",
    nav_active_bg="#5E56F8",
    nav_active_text="#FFFFFF",
    badge_ok_bg="#DCFCE7",
    badge_ok_text="#15803D",
    badge_warn_bg="#FEF3C7",
    badge_warn_text="#B45309",
    badge_err_bg="#FFE4E6",
    badge_err_text="#BE123C",
    badge_neutral_bg="#E6EAF4",
    badge_neutral_text="#4A556E",
)


def get_palette(mode: ThemeMode) -> ThemePalette:
    return DARK_PALETTE if mode == "dark" else LIGHT_PALETTE


def build_stylesheet(mode: ThemeMode = "dark") -> str:
    """Generate Modern Minimalist Dashboard QSS stylesheet for Dark or Light mode."""
    p = get_palette(mode)
    sidebar_text = "#B6BED3"
    sidebar_muted = "#79839E"
    sidebar_hover = "#1D2236"
    sidebar_border = "#20253A"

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

    QLabel {{
        background-color: transparent;
        color: {p.text_primary};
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
        border-right: 1px solid {sidebar_border};
    }}

    QLabel#BrandTitle {{
        color: #F4F6FC;
        font-size: 15px;
        font-weight: 700;
    }}

    QLabel#BrandSubtitle {{
        color: {sidebar_muted};
        font-size: 11px;
        font-weight: 500;
    }}

    QPushButton[navItem="true"] {{
        background-color: transparent;
        color: {sidebar_text};
        border: none;
        border-radius: 10px;
        padding: 11px 14px;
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
        background-color: #1A1E30;
        color: #CBD2E6;
        border: 1px solid #2A304A;
        border-radius: 9px;
        padding: 7px 12px;
        font-size: 12px;
        font-weight: 600;
    }}

    QPushButton#ThemeSwitchButton:hover {{
        background-color: #232840;
        border-color: {p.accent_primary};
        color: #FFFFFF;
    }}

    QLabel#SidebarVersionBadge {{
        background-color: #1B1F32;
        color: {sidebar_muted};
        border: 1px solid #272D45;
        border-radius: 10px;
        padding: 4px 12px;
        font-size: 11px;
        font-weight: 600;
    }}

    /* Top Header Bar */
    QFrame#HeaderBar {{
        background-color: {p.bg_canvas};
        border-bottom: 1px solid {p.border_subtle};
    }}

    QLabel#HeaderPageTitle {{
        color: {p.text_primary};
        font-size: 22px;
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
        border-radius: 12px;
    }}

    QFrame#HeroCollectCard {{
        background-color: qlineargradient(
            x1: 0, y1: 0, x2: 1, y2: 1,
            stop: 0 #5C54F9,
            stop: 1 #7C4DFF
        );
        border: 1px solid #7B74FF;
        border-radius: 16px;
    }}

    QLabel#HeroCollectTitle {{
        color: #FFFFFF;
        font-size: 18px;
        font-weight: 700;
        background: transparent;
    }}

    QLabel#HeroCollectSubtitle {{
        color: #E4E2FF;
        font-size: 12px;
        background: transparent;
    }}

    QPushButton#HeroCollectButton {{
        background-color: #FFFFFF;
        color: #1A1D2E;
        border: none;
        border-radius: 11px;
        padding: 11px 22px;
        font-size: 13px;
        font-weight: 700;
    }}

    QPushButton#HeroCollectButton:hover {{
        background-color: #F0EFFF;
    }}

    QLabel[role="cardLabel"] {{
        color: {p.text_secondary};
        font-size: 12px;
        font-weight: 600;
    }}

    QLabel[role="kpiValue"] {{
        color: {p.text_primary};
        font-size: 26px;
        font-weight: 700;
    }}

    QLabel[role="kpiSubtext"] {{
        color: {p.text_muted};
        font-size: 11px;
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
        padding: 10px 18px;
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

    QPushButton[variant="secondary"]:disabled {{
        color: {p.text_muted};
        background-color: {p.bg_card};
    }}

    QPushButton[variant="ghost"] {{
        background-color: transparent;
        color: {p.accent_primary};
        border: none;
        padding: 4px 8px;
        font-size: 12px;
        font-weight: 700;
    }}

    QPushButton[variant="ghost"]:hover {{
        color: {p.accent_primary_hover};
    }}

    QPushButton[variant="pageActive"] {{
        background-color: {p.accent_primary};
        color: #FFFFFF;
        border: none;
        border-radius: 8px;
        padding: 5px 11px;
        font-size: 12px;
        font-weight: 700;
        min-width: 16px;
    }}

    QPushButton[variant="pageInactive"] {{
        background-color: transparent;
        color: {p.text_secondary};
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 5px 11px;
        font-size: 12px;
        font-weight: 600;
        min-width: 16px;
    }}

    QPushButton[variant="pageInactive"]:hover {{
        background-color: {p.bg_card_alt};
        border-color: {p.border_subtle};
    }}

    /* Inputs */
    QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {{
        background-color: {p.bg_input};
        color: {p.text_primary};
        border: 1px solid {p.border_subtle};
        border-radius: 10px;
        padding: 9px 12px;
        font-size: 13px;
    }}

    QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{
        border: 1px solid {p.border_focus};
    }}

    QSpinBox[noSpinButtons="true"]::up-button,
    QSpinBox[noSpinButtons="true"]::down-button {{
        subcontrol-origin: border;
        width: 0px;
        height: 0px;
        border: none;
        margin: 0px;
        padding: 0px;
    }}

    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}

    QComboBox QAbstractItemView {{
        background-color: {p.bg_card};
        color: {p.text_primary};
        border: 1px solid {p.border_subtle};
        selection-background-color: {p.accent_primary};
        selection-color: #FFFFFF;
    }}

    /* Progress Bar */
    QProgressBar {{
        background-color: {p.bg_input};
        border: 1px solid {p.border_subtle};
        border-radius: 7px;
        text-align: center;
        color: {p.text_primary};
        font-size: 11px;
        font-weight: 700;
        min-height: 14px;
        max-height: 16px;
    }}

    QProgressBar::chunk {{
        background-color: {p.accent_primary};
        border-radius: 6px;
    }}

    /* Tables */
    QTableWidget {{
        background-color: {p.bg_card};
        alternate-background-color: {p.bg_card_alt};
        color: {p.text_primary};
        border: 1px solid {p.border_subtle};
        border-radius: 12px;
        gridline-color: {p.border_subtle};
        selection-background-color: {p.bg_card_alt};
        selection-color: {p.text_primary};
    }}

    QTableWidget::item {{
        padding: 6px 10px;
        border-bottom: 1px solid {p.border_subtle};
    }}

    QHeaderView::section {{
        background-color: {p.bg_card};
        color: {p.text_muted};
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

    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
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


# ------------------------------------------------------------------ Modern Toggle Switch


class ToggleSwitch(QCheckBox):
    """Pill-shaped modern toggle switch inheriting QCheckBox for 100% signal/API compatibility."""

    def __init__(
        self,
        text: str = "",
        theme_mode: ThemeMode = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._theme_mode: ThemeMode = theme_mode
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(46, 26)

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(46, 26)

    def hitButton(self, pos) -> bool:  # type: ignore[override]
        return self.rect().contains(pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled() and self.rect().contains(event.pos()):
            self.toggle()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = get_palette(self._theme_mode)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        track_rect = QRectF(1.0, 2.0, 44.0, 22.0)
        if not self.isEnabled():
            track_color = QColor(p.border_subtle)
            knob_color = QColor(p.text_muted)
        elif self.isChecked():
            track_color = QColor(p.accent_primary)
            knob_color = QColor("#FFFFFF")
        else:
            track_color = QColor("#2D334D" if self._theme_mode == "dark" else "#CBD5E1")
            knob_color = QColor("#E2E8F0" if self._theme_mode == "dark" else "#FFFFFF")

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(track_color))
        painter.drawRoundedRect(track_rect, 11.0, 11.0)

        knob_x = 24.0 if self.isChecked() else 4.0
        knob_rect = QRectF(knob_x, 5.0, 16.0, 16.0)
        painter.setBrush(QBrush(knob_color))
        painter.drawEllipse(knob_rect)
        painter.end()


# ------------------------------------------------------------------ Crisp Vector Icon Builders


def make_shopee_bag_pixmap(size: int = 42) -> QPixmap:
    """Render crisp orange Shopee-style shopping bag badge with handle and 'S'."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = float(size)
    # Handle arc at top
    handle_pen = QPen(QColor("#FF6533"), max(2.2, s * 0.065))
    handle_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(handle_pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(
        QRectF(s * 0.31, s * 0.06, s * 0.38, s * 0.32),
        0 * 16,
        180 * 16,
    )

    # Bag body
    grad = QLinearGradient(0, s * 0.18, 0, s * 0.95)
    grad.setColorAt(0.0, QColor("#FF6B35"))
    grad.setColorAt(1.0, QColor("#EE4D2D"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(grad))
    painter.drawRoundedRect(
        QRectF(s * 0.10, s * 0.20, s * 0.80, s * 0.74),
        s * 0.20,
        s * 0.20,
    )

    # Vector 'S' emblem (font-independent so it renders crisply on every display/DPI)
    s_pen = QPen(QColor("#FFFFFF"), max(2.4, s * 0.085))
    s_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    s_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(s_pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    s_path = QPainterPath()
    s_path.moveTo(s * 0.60, s * 0.39)
    s_path.cubicTo(s * 0.56, s * 0.31, s * 0.38, s * 0.31, s * 0.38, s * 0.42)
    s_path.cubicTo(s * 0.38, s * 0.51, s * 0.62, s * 0.52, s * 0.62, s * 0.64)
    s_path.cubicTo(s * 0.62, s * 0.75, s * 0.42, s * 0.75, s * 0.37, s * 0.66)
    painter.drawPath(s_path)
    painter.end()
    return pix


def make_google_g_pixmap(size: int = 42) -> QPixmap:
    """Render clean circular white badge with multi-color Google 'G'."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = float(size)
    painter.setPen(QPen(QColor("#E2E8F0"), 1.0))
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawEllipse(QRectF(s * 0.06, s * 0.06, s * 0.88, s * 0.88))

    ring = QRectF(s * 0.24, s * 0.24, s * 0.52, s * 0.52)
    stroke = max(3.2, s * 0.115)

    def _arc(color: str, start_deg: int, span_deg: int) -> None:
        pen = QPen(QColor(color), stroke)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(pen)
        painter.drawArc(ring, start_deg * 16, span_deg * 16)

    painter.setBrush(Qt.BrushStyle.NoBrush)
    _arc("#EA4335", 45, 95)    # Top red
    _arc("#FBBC05", 140, 80)   # Left yellow
    _arc("#34A853", 220, 95)   # Bottom green
    _arc("#4285F4", 315, 50)   # Lower-right blue

    # Horizontal bar of G
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#4285F4"))
    painter.drawRect(QRectF(s * 0.50, s * 0.455, s * 0.30, stroke * 0.88))

    painter.end()
    return pix


def make_kpi_badge_pixmap(kind: str, size: int = 44) -> QPixmap:
    """Render rounded square KPI icon badge ('total', 'success', 'process', 'failed', 'cart')."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = float(size)
    bg_map = {
        "total": ("#312E81", "#818CF8"),
        "success": ("#14532D", "#4ADE80"),
        "process": ("#583715", "#FBBF24"),
        "failed": ("#5B1B26", "#F87171"),
        "cart": ("#766DFB", "#FFFFFF"),
        "search": ("#272C44", "#8F98B5"),
    }
    bg_hex, fg_hex = bg_map.get(kind, ("#272C44", "#FFFFFF"))

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(bg_hex))
    painter.drawRoundedRect(QRectF(0, 0, s, s), s * 0.26, s * 0.26)

    pen = QPen(QColor(fg_hex), max(2.0, s * 0.055))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "total":
        # Isometric 3D box
        cx, cy = s * 0.50, s * 0.50
        r = s * 0.23
        top = QPointF(cx, cy - r)
        right = QPointF(cx + r * 0.92, cy - r * 0.45)
        bottom = QPointF(cx, cy + r)
        left = QPointF(cx - r * 0.92, cy - r * 0.45)
        mid = QPointF(cx, cy + r * 0.08)
        b_right = QPointF(cx + r * 0.92, cy + r * 0.48)
        b_left = QPointF(cx - r * 0.92, cy + r * 0.48)
        path = QPainterPath()
        path.moveTo(top)
        path.lineTo(right)
        path.lineTo(b_right)
        path.lineTo(bottom)
        path.lineTo(b_left)
        path.lineTo(left)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(left, mid)
        painter.drawLine(right, mid)
        painter.drawLine(mid, bottom)
    elif kind == "success":
        path = QPainterPath()
        path.moveTo(s * 0.30, s * 0.52)
        path.lineTo(s * 0.44, s * 0.66)
        path.lineTo(s * 0.71, s * 0.36)
        painter.drawPath(path)
    elif kind == "process":
        painter.drawEllipse(QRectF(s * 0.25, s * 0.25, s * 0.50, s * 0.50))
        painter.drawLine(QPointF(s * 0.50, s * 0.36), QPointF(s * 0.50, s * 0.51))
        painter.drawLine(QPointF(s * 0.50, s * 0.51), QPointF(s * 0.61, s * 0.57))
    elif kind == "failed":
        painter.drawLine(QPointF(s * 0.34, s * 0.34), QPointF(s * 0.66, s * 0.66))
        painter.drawLine(QPointF(s * 0.66, s * 0.34), QPointF(s * 0.34, s * 0.66))
    elif kind == "cart":
        path = QPainterPath()
        path.moveTo(s * 0.24, s * 0.30)
        path.lineTo(s * 0.33, s * 0.30)
        path.lineTo(s * 0.40, s * 0.59)
        path.lineTo(s * 0.68, s * 0.59)
        path.lineTo(s * 0.74, s * 0.38)
        path.lineTo(s * 0.36, s * 0.38)
        painter.drawPath(path)
        painter.setBrush(QColor(fg_hex))
        painter.drawEllipse(QPointF(s * 0.43, s * 0.70), s * 0.045, s * 0.045)
        painter.drawEllipse(QPointF(s * 0.65, s * 0.70), s * 0.045, s * 0.045)
    elif kind == "search":
        painter.drawEllipse(QRectF(s * 0.27, s * 0.27, s * 0.36, s * 0.36))
        painter.drawLine(QPointF(s * 0.58, s * 0.58), QPointF(s * 0.73, s * 0.73))

    painter.end()
    return pix


def make_nav_icon(kind: str, color_hex: str = "#B6BED3", size: int = 20) -> QIcon:
    """Create crisp vector sidebar navigation icon."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = float(size)
    pen = QPen(QColor(color_hex), 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "dashboard":
        path = QPainterPath()
        path.moveTo(s * 0.16, s * 0.48)
        path.lineTo(s * 0.50, s * 0.18)
        path.lineTo(s * 0.84, s * 0.48)
        painter.drawPath(path)
        painter.drawRoundedRect(QRectF(s * 0.25, s * 0.44, s * 0.50, s * 0.38), 2.0, 2.0)
    elif kind == "collector":
        painter.drawEllipse(QRectF(s * 0.18, s * 0.18, s * 0.48, s * 0.48))
        painter.drawLine(QPointF(s * 0.59, s * 0.59), QPointF(s * 0.82, s * 0.82))
    elif kind == "products":
        cx, cy = s * 0.50, s * 0.50
        r = s * 0.34
        top = QPointF(cx, cy - r)
        right = QPointF(cx + r * 0.90, cy - r * 0.45)
        bottom = QPointF(cx, cy + r)
        left = QPointF(cx - r * 0.90, cy - r * 0.45)
        mid = QPointF(cx, cy + r * 0.06)
        b_right = QPointF(cx + r * 0.90, cy + r * 0.46)
        b_left = QPointF(cx - r * 0.90, cy + r * 0.46)
        path = QPainterPath()
        path.moveTo(top)
        path.lineTo(right)
        path.lineTo(b_right)
        path.lineTo(bottom)
        path.lineTo(b_left)
        path.lineTo(left)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(left, mid)
        painter.drawLine(right, mid)
        painter.drawLine(mid, bottom)
    elif kind == "history":
        painter.drawEllipse(QRectF(s * 0.16, s * 0.16, s * 0.68, s * 0.68))
        painter.drawLine(QPointF(s * 0.50, s * 0.31), QPointF(s * 0.50, s * 0.51))
        painter.drawLine(QPointF(s * 0.50, s * 0.51), QPointF(s * 0.66, s * 0.60))
    elif kind == "settings":
        painter.drawEllipse(QRectF(s * 0.33, s * 0.33, s * 0.34, s * 0.34))
        painter.drawEllipse(QRectF(s * 0.18, s * 0.18, s * 0.64, s * 0.64))

    painter.end()
    return QIcon(pix)
