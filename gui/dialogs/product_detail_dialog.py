"""Product Detail Dialog displaying complete SQLite record metadata and safe actions."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from collector.product_normalizer import validate_affiliate_short_link
from database.db import ProductRecord
from gui.dialogs.product_review_dialog import load_scaled_thumbnail_pixmap
from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet, get_palette
from utils.exceptions import InvalidAffiliateLinkError, InvalidInputError

_DETAIL_THUMB_SIZE = 200


def classify_collection_status_variant(status: str) -> str:
    val = (status or "").strip().lower()
    if val in ("collected", "completed", "synced"):
        return "ok"
    if val in ("failed", "error"):
        return "err"
    if val in ("pending", "deselected"):
        return "warn"
    return "neutral"


def classify_link_status_variant(status: str) -> str:
    val = (status or "").strip().lower()
    if val in ("verified", "manual_verified"):
        return "ok"
    if val in ("unavailable", "pending"):
        return "warn"
    if val in ("failed", "invalid"):
        return "err"
    return "neutral"


class ProductDetailDialog(QDialog):
    """Window-modal dialog presenting full details of a stored product record safely.

    Never exposes session cookies, OAuth tokens, or client secrets. Missing fields
    are displayed cleanly as 'N/A'.
    """

    def __init__(
        self,
        record: ProductRecord,
        source_url: str = "",
        screenshot_resolver: Callable[[str], Path | None] | None = None,
        link_validator: Callable[[str | None], str] | None = None,
        url_opener: Callable[[QUrl], bool] | None = None,
        theme_mode: ThemeMode = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.record = record
        self.source_url = (source_url or "").strip()
        self._screenshot_resolver = screenshot_resolver
        self._link_validator = link_validator or validate_affiliate_short_link
        self._url_opener = url_opener or QDesktopServices.openUrl
        self._theme_mode: ThemeMode = theme_mode

        self._resolved_screenshot: Path | None = self._resolve_screenshot()
        self._valid_affiliate_link: str = ""
        self._link_validation_error: str = ""
        self._evaluate_affiliate_link()

        self._feedback_variant: str = "neutral"

        self.setWindowTitle("Product Detail — Shopee Affiliate Collector")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumSize(720, 520)
        self.resize(800, 580)

        self._build_ui()
        self._populate_thumbnail()
        self.set_theme_mode(theme_mode)

    def _resolve_screenshot(self) -> Path | None:
        raw_path = (self.record.screenshot_path or "").strip()
        if not raw_path:
            return None
        if self._screenshot_resolver is not None:
            return self._screenshot_resolver(raw_path)
        candidate = Path(raw_path)
        return candidate if candidate.exists() and candidate.is_file() else None

    def _evaluate_affiliate_link(self) -> None:
        raw = (self.record.affiliate_link or "").strip()
        if not raw:
            self._valid_affiliate_link = ""
            self._link_validation_error = ""
            return
        try:
            self._valid_affiliate_link = self._link_validator(raw)
            self._link_validation_error = ""
        except (InvalidAffiliateLinkError, InvalidInputError) as exc:
            self._valid_affiliate_link = ""
            self._link_validation_error = sanitize_gui_log_text(exc)

    @property
    def screenshot_status_text(self) -> str:
        raw_path = (self.record.screenshot_path or "").strip()
        if not raw_path:
            return "N/A"
        return "saved" if self._resolved_screenshot is not None else "missing"

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 20)
        root.setSpacing(14)

        # 1. Top Summary Card (Large Thumbnail + Title + Status Badges)
        top_card = QFrame()
        top_card.setProperty("card", True)
        top_layout = QHBoxLayout(top_card)
        top_layout.setContentsMargins(18, 16, 18, 16)
        top_layout.setSpacing(18)

        self.thumb_label = QLabel("No\nPreview")
        self.thumb_label.setFixedSize(_DETAIL_THUMB_SIZE, _DETAIL_THUMB_SIZE)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        summary_col = QVBoxLayout()
        summary_col.setSpacing(8)

        safe_title = sanitize_gui_log_text(self.record.product_title) or "N/A"
        self.title_label = QLabel(safe_title)
        self.title_label.setProperty("role", "sectionTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        pills_row = QHBoxLayout()
        pills_row.setSpacing(8)
        self.collection_pill = QLabel("")
        self.link_pill = QLabel("")
        self.screenshot_pill = QLabel("")
        pills_row.addWidget(self.collection_pill)
        pills_row.addWidget(self.link_pill)
        pills_row.addWidget(self.screenshot_pill)
        pills_row.addStretch(1)

        id_caption = f"Record ID: #{self.record.id}" if self.record.id is not None else "Record ID: N/A"
        self.record_id_label = QLabel(id_caption)
        self.record_id_label.setProperty("role", "mutedText")

        summary_col.addWidget(self.title_label)
        summary_col.addLayout(pills_row)
        summary_col.addWidget(self.record_id_label)
        summary_col.addStretch(1)

        top_layout.addWidget(self.thumb_label)
        top_layout.addLayout(summary_col, stretch=1)
        root.addWidget(top_card)

        # 2. Metadata Details Scroll Card
        meta_scroll = QScrollArea()
        meta_scroll.setWidgetResizable(True)
        meta_card = QFrame()
        meta_card.setProperty("cardAlt", True)
        meta_grid = QGridLayout(meta_card)
        meta_grid.setContentsMargins(18, 16, 18, 16)
        meta_grid.setHorizontalSpacing(18)
        meta_grid.setVerticalSpacing(10)
        meta_grid.setColumnStretch(1, 1)

        def _fmt(value: str | None) -> str:
            cleaned = sanitize_gui_log_text(value or "").strip()
            return cleaned if cleaned else "N/A"

        sync_summary = (
            f"Drive: {_fmt(self.record.drive_status)}  •  "
            f"Sheets: {_fmt(self.record.sheets_status)}"
        )

        fields: list[tuple[str, str, str]] = [
            ("keyword", "Keyword", _fmt(self.record.keyword)),
            ("product_id", "Product ID", _fmt(self.record.product_id)),
            ("source_url", "Source URL", _fmt(self.source_url)),
            ("affiliate_link", "Affiliate Link", _fmt(self.record.affiliate_link)),
            ("link_status", "Link Status", _fmt(self.record.link_status)),
            ("collection_status", "Collection Status", _fmt(self.record.collection_status or self.record.status)),
            ("screenshot_path", "Screenshot Path", _fmt(self.record.screenshot_path)),
            ("screenshot_status", "Screenshot Status", self.screenshot_status_text),
            ("collected_at", "Collected Timestamp", _fmt(self.record.collected_at)),
            ("google_sync", "Google Sync Status", sync_summary),
        ]

        self.field_value_labels: dict[str, QLabel] = {}
        for row_idx, (key, caption, val_text) in enumerate(fields):
            cap_lbl = QLabel(caption)
            cap_lbl.setProperty("role", "cardLabel")

            val_lbl = QLabel(val_text)
            val_lbl.setWordWrap(True)
            val_lbl.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            self.field_value_labels[key] = val_lbl

            meta_grid.addWidget(cap_lbl, row_idx, 0, Qt.AlignmentFlag.AlignTop)
            meta_grid.addWidget(val_lbl, row_idx, 1, Qt.AlignmentFlag.AlignTop)

        meta_scroll.setWidget(meta_card)
        root.addWidget(meta_scroll, stretch=1)

        # 3. Inline Feedback Banner (for copy/open confirmations or invalid link warning)
        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setVisible(False)
        root.addWidget(self.feedback_label)

        if self._link_validation_error:
            self._set_feedback(
                f"Affiliate link tersimpan tidak valid: {self._link_validation_error}",
                "err",
            )

        # 4. Action Buttons Row
        actions_row = QHBoxLayout()
        actions_row.setSpacing(10)

        self.copy_link_btn = QPushButton("Copy Affiliate Link")
        self.copy_link_btn.setProperty("variant", "secondary")
        self.copy_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_link_btn.setEnabled(bool(self._valid_affiliate_link))
        self.copy_link_btn.clicked.connect(self.copy_affiliate_link)

        self.open_link_btn = QPushButton("Open Affiliate Link")
        self.open_link_btn.setProperty("variant", "secondary")
        self.open_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_link_btn.setEnabled(bool(self._valid_affiliate_link))
        self.open_link_btn.clicked.connect(self.open_affiliate_link)

        self.open_screenshot_btn = QPushButton("Open Screenshot")
        self.open_screenshot_btn.setProperty("variant", "secondary")
        self.open_screenshot_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_screenshot_btn.setEnabled(self._resolved_screenshot is not None)
        self.open_screenshot_btn.clicked.connect(self.open_screenshot_file)

        self.close_btn = QPushButton("Close")
        self.close_btn.setProperty("variant", "primary")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.accept)

        actions_row.addWidget(self.copy_link_btn)
        actions_row.addWidget(self.open_link_btn)
        actions_row.addWidget(self.open_screenshot_btn)
        actions_row.addStretch(1)
        actions_row.addWidget(self.close_btn)
        root.addLayout(actions_row)

    def _populate_thumbnail(self) -> None:
        pixmap = load_scaled_thumbnail_pixmap(
            self._resolved_screenshot,
            _DETAIL_THUMB_SIZE,
        )
        if pixmap is not None and not pixmap.isNull():
            self.thumb_label.setText("")
            self.thumb_label.setPixmap(pixmap)
        else:
            self.thumb_label.setPixmap(QPixmap())
            self.thumb_label.setText("No\nPreview")

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        p = get_palette(mode)
        self.thumb_label.setStyleSheet(
            f"background-color: {p.bg_input}; color: {p.text_muted}; "
            f"border: 1px solid {p.border_subtle}; border-radius: 12px; "
            f"font-size: 12px; font-weight: 600;"
        )

        col_st = (self.record.collection_status or self.record.status or "N/A").strip()
        self.collection_pill.setText(f"Collection: {sanitize_gui_log_text(col_st)}")
        self.collection_pill.setStyleSheet(
            format_pill_stylesheet(classify_collection_status_variant(col_st), mode)
        )

        lk_st = (self.record.link_status or "N/A").strip()
        self.link_pill.setText(f"Link: {sanitize_gui_log_text(lk_st)}")
        self.link_pill.setStyleSheet(
            format_pill_stylesheet(classify_link_status_variant(lk_st), mode)
        )

        ss_st = self.screenshot_status_text
        ss_var = "ok" if ss_st == "saved" else ("warn" if ss_st == "missing" else "neutral")
        self.screenshot_pill.setText(f"Screenshot: {ss_st}")
        self.screenshot_pill.setStyleSheet(format_pill_stylesheet(ss_var, mode))

        self.feedback_label.setStyleSheet(
            format_pill_stylesheet(self._feedback_variant, mode)
        )

    def _set_feedback(self, message: str, variant: str) -> None:
        self._feedback_variant = variant
        if not message:
            self.feedback_label.setText("")
            self.feedback_label.setVisible(False)
            return
        self.feedback_label.setText(sanitize_gui_log_text(message))
        self.feedback_label.setStyleSheet(
            format_pill_stylesheet(variant, self._theme_mode)
        )
        self.feedback_label.setVisible(True)

    @Slot()
    def copy_affiliate_link(self) -> bool:
        """Copy validated affiliate short link to OS clipboard."""
        self._evaluate_affiliate_link()
        if not self._valid_affiliate_link:
            reason = self._link_validation_error or "Affiliate link belum tersedia untuk produk ini."
            self._set_feedback(reason, "err")
            self.copy_link_btn.setEnabled(False)
            return False

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._valid_affiliate_link)
        self._set_feedback("Affiliate link berhasil disalin ke clipboard.", "ok")
        return True

    @Slot()
    def open_affiliate_link(self) -> bool:
        """Open validated HTTPS Shopee Affiliate link in default browser."""
        self._evaluate_affiliate_link()
        if not self._valid_affiliate_link:
            reason = self._link_validation_error or "Affiliate link tidak tersedia atau tidak valid."
            self._set_feedback(reason, "err")
            self.open_link_btn.setEnabled(False)
            return False

        opened = bool(self._url_opener(QUrl(self._valid_affiliate_link)))
        if opened:
            self._set_feedback("Membuka affiliate link di browser default.", "ok")
        else:
            self._set_feedback("Gagal membuka affiliate link pada browser sistem.", "warn")
        return opened

    @Slot()
    def open_screenshot_file(self) -> bool:
        """Open local screenshot PNG in OS default viewer if the file exists."""
        self._resolved_screenshot = self._resolve_screenshot()
        if self._resolved_screenshot is None:
            self._set_feedback("File screenshot tidak ditemukan di penyimpanan lokal.", "warn")
            self.open_screenshot_btn.setEnabled(False)
            return False

        opened = bool(
            self._url_opener(QUrl.fromLocalFile(str(self._resolved_screenshot)))
        )
        if opened:
            self._set_feedback("Membuka file screenshot dengan aplikasi default.", "ok")
        else:
            self._set_feedback("Gagal membuka file screenshot.", "warn")
        return opened
