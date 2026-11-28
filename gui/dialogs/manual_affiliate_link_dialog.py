"""Manual Affiliate Link Dialog when automated Shopee short-link capture is unavailable."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.dialogs.product_review_dialog import load_scaled_thumbnail_pixmap
from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet, get_palette
from services.collector_service import ManualLinkPromptPayload
from utils.exceptions import InvalidAffiliateLinkError, InvalidInputError

_MANUAL_THUMB_SIZE = 76


class ManualAffiliateLinkDialog(QDialog):
    """Window-modal dialog allowing the admin to input a verified Shopee Affiliate short link.

    Never assumes a link is valid merely because Confirm is clicked: `Confirm` strictly
    runs `validator_fn` and blocks submission if the URL is empty, malformed, not HTTPS
    Shopee Affiliate short-link format, or already assigned to another product.
    """

    link_confirmed = Signal(str)  # Validated HTTPS Shopee Affiliate short link
    link_cancelled = Signal()

    def __init__(
        self,
        payload: ManualLinkPromptPayload,
        validator_fn: Callable[[str, int | None], str],
        screenshot_resolver: Callable[[str], Path | None] | None = None,
        theme_mode: ThemeMode = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._payload = payload
        self._validator_fn = validator_fn
        self._screenshot_resolver = screenshot_resolver
        self._theme_mode: ThemeMode = theme_mode

        self._decision_emitted = False
        self._validated_link: str = ""
        self._feedback_variant: str = "neutral"

        self.setWindowTitle("Manual Affiliate Link — Shopee Affiliate Collector")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumSize(600, 410)
        self.resize(660, 440)

        self._build_ui()
        self._load_thumbnail()
        self.set_theme_mode(theme_mode)

    @property
    def validated_link(self) -> str:
        return self._validated_link

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 20)
        root.setSpacing(14)

        # 1. Header Row
        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)

        heading = QLabel("Input Manual Affiliate Short Link")
        heading.setProperty("role", "sectionTitle")
        sub = QLabel(
            "Pengambilan short link otomatis tidak tersedia untuk produk ini. "
            "Tempelkan short link resmi Shopee Affiliate atau batalkan untuk melewati."
        )
        sub.setProperty("role", "mutedText")
        sub.setWordWrap(True)

        title_col.addWidget(heading)
        title_col.addWidget(sub)

        self.progress_pill = QLabel(f"Produk {self._payload.index} / {self._payload.total}")
        self.progress_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)

        header_row.addLayout(title_col, stretch=1)
        header_row.addWidget(self.progress_pill)
        root.addLayout(header_row)

        # 2. Product Context Card
        product_card = QFrame()
        product_card.setProperty("cardAlt", True)
        prod_layout = QHBoxLayout(product_card)
        prod_layout.setContentsMargins(16, 14, 16, 14)
        prod_layout.setSpacing(14)

        self.thumb_label = QLabel("No\nPreview")
        self.thumb_label.setFixedSize(_MANUAL_THUMB_SIZE, _MANUAL_THUMB_SIZE)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        prod_info_col = QVBoxLayout()
        prod_info_col.setSpacing(5)

        safe_title = sanitize_gui_log_text(self._payload.product_title) or "(Tanpa Judul Produk)"
        self.product_title_label = QLabel(safe_title)
        self.product_title_label.setProperty("role", "sectionTitle")
        self.product_title_label.setWordWrap(True)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        safe_status = sanitize_gui_log_text(self._payload.link_status or "unavailable")
        self.link_status_pill = QLabel(f"Status Link: {safe_status}")
        status_row.addWidget(self.link_status_pill)
        status_row.addStretch(1)

        safe_reason = sanitize_gui_log_text(self._payload.reason_message) or (
            "Short link tidak dapat diambil otomatis dari antarmuka Shopee Affiliate."
        )
        self.reason_label = QLabel(safe_reason)
        self.reason_label.setProperty("role", "mutedText")
        self.reason_label.setWordWrap(True)

        prod_info_col.addWidget(self.product_title_label)
        prod_info_col.addLayout(status_row)
        prod_info_col.addWidget(self.reason_label)

        prod_layout.addWidget(self.thumb_label)
        prod_layout.addLayout(prod_info_col, stretch=1)
        root.addWidget(product_card)

        # 3. Link Input & Copy Card
        input_card = QFrame()
        input_card.setProperty("card", True)
        input_layout = QVBoxLayout(input_card)
        input_layout.setContentsMargins(16, 14, 16, 14)
        input_layout.setSpacing(10)

        input_label = QLabel("Shopee Affiliate Short Link (HTTPS)")
        input_label.setProperty("role", "cardLabel")

        entry_row = QHBoxLayout()
        entry_row.setSpacing(10)

        self.link_input = QLineEdit()
        self.link_input.setPlaceholderText("Contoh: https://s.shopee.co.id/xxxxxxxxxx")
        self.link_input.textChanged.connect(self._on_link_text_changed)
        self.link_input.returnPressed.connect(self._on_confirm_clicked)

        self.copy_btn = QPushButton("Copy Link")
        self.copy_btn.setProperty("variant", "secondary")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setEnabled(False)
        self.copy_btn.clicked.connect(self.copy_validated_link)

        entry_row.addWidget(self.link_input, stretch=1)
        entry_row.addWidget(self.copy_btn)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setVisible(False)

        input_layout.addWidget(input_label)
        input_layout.addLayout(entry_row)
        input_layout.addWidget(self.feedback_label)
        root.addWidget(input_card)

        root.addStretch(1)

        # 4. Footer Buttons
        footer_row = QHBoxLayout()
        footer_row.setSpacing(10)
        footer_row.addStretch(1)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("variant", "secondary")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)

        self.confirm_btn = QPushButton("Confirm")
        self.confirm_btn.setProperty("variant", "primary")
        self.confirm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_btn.clicked.connect(self._on_confirm_clicked)

        footer_row.addWidget(self.cancel_btn)
        footer_row.addWidget(self.confirm_btn)
        root.addLayout(footer_row)

    def _load_thumbnail(self) -> None:
        raw_path = (self._payload.screenshot_path or "").strip()
        if not raw_path:
            return
        resolved: Path | None = None
        if self._screenshot_resolver is not None:
            resolved = self._screenshot_resolver(raw_path)
        else:
            candidate = Path(raw_path)
            if candidate.exists():
                resolved = candidate

        pixmap = load_scaled_thumbnail_pixmap(resolved, _MANUAL_THUMB_SIZE)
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
            f"border: 1px solid {p.border_subtle}; border-radius: 9px; "
            f"font-size: 11px; font-weight: 600;"
        )
        self.progress_pill.setStyleSheet(format_pill_stylesheet("neutral", mode))
        self.link_status_pill.setStyleSheet(format_pill_stylesheet("warn", mode))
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

    @Slot(str)
    def _on_link_text_changed(self, raw_text: str) -> None:
        stripped = (raw_text or "").strip()
        if not stripped:
            self._validated_link = ""
            self.copy_btn.setEnabled(False)
            self._set_feedback("", "neutral")
            return

        try:
            valid = self._validator_fn(stripped, self._payload.db_id)
            self._validated_link = valid
            self.copy_btn.setEnabled(True)
            self._set_feedback("Short link valid dan siap dikonfirmasi.", "ok")
        except (InvalidInputError, InvalidAffiliateLinkError) as exc:
            self._validated_link = ""
            self.copy_btn.setEnabled(False)
            self._set_feedback(str(exc), "err")

    @Slot()
    def copy_validated_link(self) -> bool:
        """Copy the validated short link to the OS clipboard when valid."""
        if not self._validated_link:
            self.copy_btn.setEnabled(False)
            return False

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._validated_link)
        self._set_feedback("Short link berhasil disalin ke clipboard.", "ok")
        return True

    @Slot()
    def _on_confirm_clicked(self) -> None:
        """Validate explicitly before accepting; never assume link is valid on click."""
        if self._decision_emitted:
            return

        raw_candidate = self.link_input.text()
        try:
            valid_link = self._validator_fn(raw_candidate, self._payload.db_id)
        except (InvalidInputError, InvalidAffiliateLinkError) as exc:
            self._validated_link = ""
            self.copy_btn.setEnabled(False)
            self._set_feedback(str(exc), "err")
            return

        self._validated_link = valid_link
        self.copy_btn.setEnabled(True)
        self._decision_emitted = True
        self.link_confirmed.emit(valid_link)
        super().accept()

    @Slot()
    def _on_cancel_clicked(self) -> None:
        self.reject()

    def reject(self) -> None:
        if not self._decision_emitted:
            self._decision_emitted = True
            self.link_cancelled.emit()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._decision_emitted:
            self._decision_emitted = True
            self.link_cancelled.emit()
        super().closeEvent(event)

    def close_silently(self) -> None:
        """Close dialog programmatically during external worker cancellation without re-emitting."""
        self._decision_emitted = True
        self.close()
