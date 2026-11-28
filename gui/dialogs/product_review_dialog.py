"""Product Review Dialog for selecting scraped products before affiliate short-link generation."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QCloseEvent, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from collector.product_normalizer import CollectedProductItem
from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet, get_palette
from services.collector_service import get_item_selection_key

_THUMB_SIZE = 72
_THUMB_BATCH_SIZE = 12


def load_scaled_thumbnail_pixmap(
    file_path: Path | None,
    box_size: int = _THUMB_SIZE,
) -> QPixmap | None:
    """Decode PNG thumbnail directly at scaled dimensions to keep UI responsive."""
    if file_path is None or not file_path.exists() or not file_path.is_file():
        return None

    reader = QImageReader(str(file_path))
    reader.setAutoTransform(True)
    orig_size = reader.size()
    if orig_size.isValid() and orig_size.width() > 0 and orig_size.height() > 0:
        scaled = orig_size.scaled(
            QSize(box_size, box_size),
            Qt.AspectRatioMode.KeepAspectRatio,
        )
        reader.setScaledSize(scaled)

    image = reader.read()
    if image.isNull():
        return None

    pixmap = QPixmap.fromImage(image)
    if pixmap.isNull():
        return None

    if pixmap.width() > box_size or pixmap.height() > box_size:
        pixmap = pixmap.scaled(
            box_size,
            box_size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return pixmap


class _ProductReviewItemRow(QFrame):
    """Single product row bound to a stable item selection key."""

    selection_toggled = Signal(str, bool)

    def __init__(
        self,
        selection_key: str,
        index_number: int,
        item: CollectedProductItem,
        theme_mode: ThemeMode,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.selection_key = selection_key
        self.item = item
        self._theme_mode: ThemeMode = theme_mode
        self._has_pixmap = False

        self.setProperty("cardAlt", True)

        row_layout = QHBoxLayout(self)
        row_layout.setContentsMargins(14, 12, 14, 12)
        row_layout.setSpacing(14)

        self.checkbox = QCheckBox()
        self.checkbox.setChecked(True)
        self.checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.checkbox.setToolTip("Centang produk ini untuk dibuatkan affiliate short link")
        self.checkbox.toggled.connect(
            lambda checked: self.selection_toggled.emit(self.selection_key, checked)
        )

        self.thumb_label = QLabel("Preview...")
        self.thumb_label.setFixedSize(_THUMB_SIZE, _THUMB_SIZE)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setWordWrap(True)

        info_col = QVBoxLayout()
        info_col.setSpacing(4)

        safe_title = sanitize_gui_log_text(item.product_title) or "(Tanpa Judul Produk)"
        self.title_label = QLabel(f"{index_number}. {safe_title}")
        self.title_label.setProperty("role", "sectionTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )

        meta_parts = [f"Keyword: {sanitize_gui_log_text(item.keyword) or '-'}"]
        if item.product_id and item.product_id.strip():
            meta_parts.append(f"Product ID: {sanitize_gui_log_text(item.product_id.strip())}")
        if item.collected_at and item.collected_at.strip():
            meta_parts.append(f"Collected: {sanitize_gui_log_text(item.collected_at.strip())}")

        self.meta_label = QLabel("  •  ".join(meta_parts))
        self.meta_label.setProperty("role", "mutedText")
        self.meta_label.setWordWrap(True)

        pills_row = QHBoxLayout()
        pills_row.setSpacing(8)
        self.screenshot_pill = QLabel("")
        self.link_pill = QLabel("")
        pills_row.addWidget(self.screenshot_pill)
        pills_row.addWidget(self.link_pill)
        pills_row.addStretch(1)

        info_col.addWidget(self.title_label)
        info_col.addWidget(self.meta_label)
        info_col.addLayout(pills_row)

        row_layout.addWidget(self.checkbox)
        row_layout.addWidget(self.thumb_label)
        row_layout.addLayout(info_col, stretch=1)

        self.apply_theme(theme_mode)

    def set_thumbnail_pixmap(self, pixmap: QPixmap | None) -> None:
        if pixmap is not None and not pixmap.isNull():
            self._has_pixmap = True
            self.thumb_label.setText("")
            self.thumb_label.setPixmap(pixmap)
        else:
            self._has_pixmap = False
            self.thumb_label.setPixmap(QPixmap())
            self.thumb_label.setText("No\nPreview")

    def apply_theme(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        p = get_palette(mode)
        self.thumb_label.setStyleSheet(
            f"background-color: {p.bg_input}; color: {p.text_muted}; "
            f"border: 1px solid {p.border_subtle}; border-radius: 9px; "
            f"font-size: 11px; font-weight: 600;"
        )

        ss_status = (self.item.screenshot_status or "pending").strip()
        ss_variant = "ok" if ss_status == "saved" else "warn"
        self.screenshot_pill.setText(f"Screenshot: {ss_status}")
        self.screenshot_pill.setStyleSheet(format_pill_stylesheet(ss_variant, mode))

        lk_status = (self.item.link_status or "pending").strip()
        self.link_pill.setText(f"Link: {lk_status}")
        self.link_pill.setStyleSheet(format_pill_stylesheet("neutral", mode))


class ProductReviewDialog(QDialog):
    """Non-blocking window-modal Product Review Dialog gating affiliate link generation.

    Uses stable item identity keys (`get_item_selection_key`) rather than list positions,
    and progressive batched thumbnail decoding so large product batches stay smooth.
    """

    review_approved = Signal(object)  # list[str] of selected stable keys
    review_cancelled = Signal()

    def __init__(
        self,
        items: list[CollectedProductItem],
        screenshot_resolver: Callable[[str], Path | None] | None = None,
        theme_mode: ThemeMode = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._items = list(items)
        self._screenshot_resolver = screenshot_resolver
        self._theme_mode: ThemeMode = theme_mode
        self._decision_emitted = False
        self._bulk_updating = False

        self._rows_by_key: dict[str, _ProductReviewItemRow] = {}
        self._ordered_keys: list[str] = []
        self._pending_thumb_index = 0

        self.setWindowTitle("Product Review — Shopee Affiliate Collector")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumSize(820, 540)
        self.resize(940, 650)

        self._build_ui()
        self._populate_rows()
        self._refresh_selection_counters()
        self._schedule_thumbnail_batch()

    @property
    def total_collected(self) -> int:
        return len(self._ordered_keys)

    @property
    def selected_count(self) -> int:
        return len(self.selected_keys())

    def selected_keys(self) -> list[str]:
        """Return stable identity keys for all currently checked products."""
        return [
            key
            for key in self._ordered_keys
            if self._rows_by_key[key].checkbox.isChecked()
        ]

    def is_key_selected(self, selection_key: str) -> bool:
        row = self._rows_by_key.get(selection_key)
        return bool(row is not None and row.checkbox.isChecked())

    def set_item_selected(self, selection_key: str, selected: bool) -> None:
        """Select or deselect a specific product using its stable identity key."""
        row = self._rows_by_key.get(selection_key)
        if row is None:
            raise KeyError(f"Selection key tidak ditemukan: '{selection_key}'")
        row.checkbox.setChecked(bool(selected))

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 20)
        root.setSpacing(14)

        # 1. Header Card
        header_card = QFrame()
        header_card.setProperty("card", True)
        header_layout = QVBoxLayout(header_card)
        header_layout.setContentsMargins(18, 16, 18, 16)
        header_layout.setSpacing(10)

        top_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(3)

        title_lbl = QLabel("Review Produk Sebelum Pembuatan Affiliate Link")
        title_lbl.setProperty("role", "sectionTitle")
        sub_lbl = QLabel(
            "Periksa produk dan screenshot di bawah. Hanya produk yang dicentang yang akan "
            "dibuatkan affiliate short link dan disinkronkan ke Google."
        )
        sub_lbl.setProperty("role", "mutedText")
        sub_lbl.setWordWrap(True)

        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        top_row.addLayout(title_col, stretch=1)
        header_layout.addLayout(top_row)

        controls_row = QHBoxLayout()
        controls_row.setSpacing(10)

        self.collected_count_label = QLabel("Collected: 0")
        self.selected_count_label = QLabel("Selected: 0 / 0")

        self.select_all_btn = QPushButton("Select All")
        self.select_all_btn.setProperty("variant", "secondary")
        self.select_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.select_all_btn.clicked.connect(self.select_all)

        self.deselect_all_btn = QPushButton("Deselect All")
        self.deselect_all_btn.setProperty("variant", "secondary")
        self.deselect_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.deselect_all_btn.clicked.connect(self.deselect_all)

        controls_row.addWidget(self.collected_count_label)
        controls_row.addWidget(self.selected_count_label)
        controls_row.addStretch(1)
        controls_row.addWidget(self.select_all_btn)
        controls_row.addWidget(self.deselect_all_btn)
        header_layout.addLayout(controls_row)

        root.addWidget(header_card)

        # 2. Scrollable Product List Card
        list_card = QFrame()
        list_card.setProperty("card", True)
        list_card_layout = QVBoxLayout(list_card)
        list_card_layout.setContentsMargins(12, 12, 12, 12)
        list_card_layout.setSpacing(0)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._rows_container = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_container)
        self._rows_layout.setContentsMargins(4, 4, 6, 4)
        self._rows_layout.setSpacing(10)
        self.scroll_area.setWidget(self._rows_container)

        list_card_layout.addWidget(self.scroll_area, stretch=1)
        root.addWidget(list_card, stretch=1)

        # 3. Footer Action Bar
        footer_row = QHBoxLayout()
        footer_row.setSpacing(10)

        self.selection_hint_label = QLabel(
            "Pilih minimal 1 produk untuk menyetujui pembuatan affiliate short link."
        )
        self.selection_hint_label.setVisible(False)

        self.cancel_btn = QPushButton("Cancel Review")
        self.cancel_btn.setProperty("variant", "secondary")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)

        self.approve_btn = QPushButton("Approve Selected")
        self.approve_btn.setProperty("variant", "primary")
        self.approve_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.approve_btn.clicked.connect(self._on_approve_clicked)

        footer_row.addWidget(self.selection_hint_label)
        footer_row.addStretch(1)
        footer_row.addWidget(self.cancel_btn)
        footer_row.addWidget(self.approve_btn)
        root.addLayout(footer_row)

        self._style_pills()

    def _populate_rows(self) -> None:
        used_keys: set[str] = set()
        for idx, item in enumerate(self._items, start=1):
            base_key = get_item_selection_key(item)
            unique_key = base_key if base_key not in used_keys else f"{base_key}#{idx}"
            used_keys.add(unique_key)

            row = _ProductReviewItemRow(
                selection_key=unique_key,
                index_number=idx,
                item=item,
                theme_mode=self._theme_mode,
                parent=self._rows_container,
            )
            row.selection_toggled.connect(self._on_row_selection_toggled)
            self._rows_by_key[unique_key] = row
            self._ordered_keys.append(unique_key)
            self._rows_layout.addWidget(row)

        self._rows_layout.addStretch(1)

    def _schedule_thumbnail_batch(self) -> None:
        if self._pending_thumb_index < len(self._ordered_keys):
            QTimer.singleShot(0, self._load_thumbnail_batch)

    @Slot()
    def _load_thumbnail_batch(self) -> None:
        if self._decision_emitted:
            return

        end_idx = min(
            self._pending_thumb_index + _THUMB_BATCH_SIZE,
            len(self._ordered_keys),
        )
        for pos in range(self._pending_thumb_index, end_idx):
            key = self._ordered_keys[pos]
            row = self._rows_by_key[key]
            resolved_path: Path | None = None
            if self._screenshot_resolver is not None and row.item.screenshot_path:
                resolved_path = self._screenshot_resolver(row.item.screenshot_path)
            elif row.item.screenshot_path:
                candidate = Path(row.item.screenshot_path)
                if candidate.exists():
                    resolved_path = candidate

            pixmap = load_scaled_thumbnail_pixmap(resolved_path, _THUMB_SIZE)
            row.set_thumbnail_pixmap(pixmap)

        self._pending_thumb_index = end_idx
        if self._pending_thumb_index < len(self._ordered_keys):
            QTimer.singleShot(0, self._load_thumbnail_batch)

    def flush_pending_thumbnails(self) -> None:
        """Load any remaining queued thumbnails immediately."""
        while self._pending_thumb_index < len(self._ordered_keys) and not self._decision_emitted:
            self._load_thumbnail_batch()

    def _style_pills(self) -> None:
        self.collected_count_label.setStyleSheet(
            format_pill_stylesheet("neutral", self._theme_mode)
        )
        sel_variant = "ok" if self.selected_count > 0 else "warn"
        self.selected_count_label.setStyleSheet(
            format_pill_stylesheet(sel_variant, self._theme_mode)
        )
        self.selection_hint_label.setStyleSheet(
            format_pill_stylesheet("warn", self._theme_mode)
        )

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        for row in self._rows_by_key.values():
            row.apply_theme(mode)
        self._style_pills()

    @Slot(str, bool)
    def _on_row_selection_toggled(self, _key: str, _checked: bool) -> None:
        if self._bulk_updating:
            return
        self._refresh_selection_counters()

    def _refresh_selection_counters(self) -> None:
        total = self.total_collected
        selected = self.selected_count

        self.collected_count_label.setText(f"Collected: {total}")
        self.selected_count_label.setText(f"Selected: {selected} / {total}")

        has_selection = selected > 0
        self.approve_btn.setEnabled(has_selection)
        self.approve_btn.setText(
            f"Approve Selected ({selected})" if has_selection else "Approve Selected"
        )
        self.selection_hint_label.setVisible(not has_selection)
        self.select_all_btn.setEnabled(selected < total)
        self.deselect_all_btn.setEnabled(selected > 0)
        self._style_pills()

    @Slot()
    def select_all(self) -> None:
        """Select every product item without triggering O(N^2) UI updates."""
        self._bulk_updating = True
        try:
            for row in self._rows_by_key.values():
                row.checkbox.setChecked(True)
        finally:
            self._bulk_updating = False
        self._refresh_selection_counters()

    @Slot()
    def deselect_all(self) -> None:
        """Deselect every product item cleanly."""
        self._bulk_updating = True
        try:
            for row in self._rows_by_key.values():
                row.checkbox.setChecked(False)
        finally:
            self._bulk_updating = False
        self._refresh_selection_counters()

    @Slot()
    def _on_approve_clicked(self) -> None:
        if self._decision_emitted:
            return
        chosen_keys = self.selected_keys()
        if not chosen_keys:
            self._refresh_selection_counters()
            return

        self._decision_emitted = True
        self.review_approved.emit(chosen_keys)
        super().accept()

    @Slot()
    def _on_cancel_clicked(self) -> None:
        self.reject()

    def reject(self) -> None:
        if not self._decision_emitted:
            self._decision_emitted = True
            self.review_cancelled.emit()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._decision_emitted:
            self._decision_emitted = True
            self.review_cancelled.emit()
        super().closeEvent(event)

    def close_silently(self) -> None:
        """Close dialog programmatically during external worker cancellation without re-emitting."""
        self._decision_emitted = True
        self.close()
