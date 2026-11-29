"""Minimalist 'Data Produk' page with thumbnail preview, inline Salin Link, simple filter, and pagination."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from database.db import ProductRecord
from gui.dialogs.product_detail_dialog import ProductDetailDialog
from gui.dialogs.product_review_dialog import load_scaled_thumbnail_pixmap
from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet
from services.collector_service import (
    CollectorService,
    ProductFilterCriteria,
    ProductQueryPage,
)
from utils.exceptions import InvalidAffiliateLinkError, InvalidInputError

_TABLE_THUMB_SIZE = 50
_THUMB_LOAD_BATCH = 12
_DEFAULT_PAGE_SIZE = 15


def _format_row_status(rec: ProductRecord) -> tuple[str, str]:
    col = (rec.collection_status or "").strip().lower()
    lk = (rec.link_status or "").strip().lower()
    if col in ("cancelled", "deselected"):
        return "Dibatalkan", "neutral"
    if col in ("failed", "error"):
        return "Gagal", "err"
    if lk == "verified":
        return "✔ Verified", "ok"
    if lk == "manual_verified":
        return "✔ Manual", "ok"
    if lk == "pending" or col == "pending":
        return "Proses", "warn"
    return "Tanpa Link", "warn"


class ProductsPage(QWidget):
    """Minimalist 'Data Produk' table page backed strictly by `CollectorService` SQLite queries."""

    navigate_requested = Signal(str)

    def __init__(
        self,
        collector_service: CollectorService,
        theme_mode: ThemeMode = "dark",
        url_opener: Callable[[QUrl], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._collector_service = collector_service
        self._theme_mode: ThemeMode = theme_mode
        self._url_opener = url_opener or QDesktopServices.openUrl

        self._current_page: int = 1
        self._page_size: int = _DEFAULT_PAGE_SIZE
        self._last_query_page: ProductQueryPage | None = None
        self._row_records: list[ProductRecord] = []
        self._row_copy_buttons: list[QPushButton] = []

        self._thumb_generation: int = 0
        self._pending_thumb_row: int = 0
        self._suppress_filter_signals: bool = False
        self._feedback_variant: str = "neutral"

        self.active_detail_dialog: ProductDetailDialog | None = None

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(180)
        self._search_debounce.timeout.connect(self._on_filters_changed)

        self._build_ui()
        self.refresh_products()

    @property
    def current_records(self) -> list[ProductRecord]:
        return list(self._row_records)

    def selected_record(self) -> ProductRecord | None:
        row = self.products_table.currentRow()
        if 0 <= row < len(self._row_records):
            return self._row_records[row]
        return None

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(14)

        # Single Minimalist Container Card matching reference sketch
        card = QFrame()
        card.setProperty("card", True)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 18, 20, 16)
        card_layout.setSpacing(14)

        # 1. Simple Top Search & Single Filter Row
        top_row = QHBoxLayout()
        top_row.setSpacing(12)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("🔍  Cari produk...")
        self.search_input.setMinimumHeight(40)
        self.search_input.textChanged.connect(lambda _t: self._search_debounce.start())
        self.search_input.returnPressed.connect(self.apply_filters_now)

        self.status_filter_combo = QComboBox()
        self.status_filter_combo.setMinimumHeight(40)
        self.status_filter_combo.setMinimumWidth(195)
        self.status_filter_combo.addItem("Filter: Semua", "all")
        self.status_filter_combo.addItem("Filter: Verified (Ada Link)", "has_link")
        self.status_filter_combo.addItem("Filter: Manual Link", "manual_verified")
        self.status_filter_combo.addItem("Filter: Tanpa Link", "no_link")
        self.status_filter_combo.addItem("Filter: Dibatalkan", "deselected")
        self.status_filter_combo.currentIndexChanged.connect(self._on_filters_changed)

        self.clear_filters_btn = QPushButton("Reset")
        self.clear_filters_btn.setProperty("variant", "secondary")
        self.clear_filters_btn.setMinimumHeight(40)
        self.clear_filters_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_filters_btn.setVisible(False)
        self.clear_filters_btn.clicked.connect(self.clear_filters)

        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setProperty("variant", "secondary")
        self.refresh_btn.setToolTip("Muat ulang daftar produk")
        self.refresh_btn.setFixedSize(40, 40)
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.clicked.connect(self.refresh_products)

        self.count_badge = QLabel("Total: 0 produk")
        self.feedback_label = QLabel("")
        self.feedback_label.setVisible(False)

        top_row.addWidget(self.search_input, stretch=1)
        top_row.addWidget(self.feedback_label)
        top_row.addWidget(self.count_badge)
        top_row.addWidget(self.status_filter_combo)
        top_row.addWidget(self.clear_filters_btn)
        top_row.addWidget(self.refresh_btn)
        card_layout.addLayout(top_row)

        # 2. Empty State Frame
        self.empty_state_frame = QFrame()
        self.empty_state_frame.setProperty("cardAlt", True)
        empty_layout = QVBoxLayout(self.empty_state_frame)
        empty_layout.setContentsMargins(28, 38, 28, 38)
        empty_layout.setSpacing(10)

        self.empty_title_label = QLabel("Belum Ada Produk Tersimpan")
        self.empty_title_label.setProperty("role", "sectionTitle")
        self.empty_title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.empty_desc_label = QLabel(
            "Belum ada produk hasil pengumpulan. Mulai kumpulkan produk dari halaman Collect Produk."
        )
        self.empty_desc_label.setProperty("role", "mutedText")
        self.empty_desc_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_desc_label.setWordWrap(True)

        empty_btn_row = QHBoxLayout()
        empty_btn_row.addStretch(1)
        self.empty_action_btn = QPushButton("→ Mulai Collect Produk")
        self.empty_action_btn.setProperty("variant", "primary")
        self.empty_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_action_btn.clicked.connect(self._on_empty_action_clicked)
        empty_btn_row.addWidget(self.empty_action_btn)
        empty_btn_row.addStretch(1)

        empty_layout.addStretch(1)
        empty_layout.addWidget(self.empty_title_label)
        empty_layout.addWidget(self.empty_desc_label)
        empty_layout.addSpacing(4)
        empty_layout.addLayout(empty_btn_row)
        empty_layout.addStretch(1)
        card_layout.addWidget(self.empty_state_frame, stretch=1)

        # 3. Clean 5-Column Product Table (No, Produk, Screenshot, Link Affiliate, Status)
        self.products_table = QTableWidget(0, 5)
        self.products_table.setHorizontalHeaderLabels(
            [
                "No",
                "Produk",
                "Screenshot",
                "Link Affiliate",
                "Status",
            ]
        )
        self.products_table.setAlternatingRowColors(False)
        self.products_table.setShowGrid(False)
        self.products_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.products_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.products_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.products_table.setIconSize(QSize(_TABLE_THUMB_SIZE, _TABLE_THUMB_SIZE))
        self.products_table.verticalHeader().setVisible(False)
        self.products_table.verticalHeader().setDefaultSectionSize(64)

        header = self.products_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.products_table.setColumnWidth(0, 54)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.products_table.setColumnWidth(2, 108)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.products_table.setColumnWidth(3, 165)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.products_table.setColumnWidth(4, 136)

        self.products_table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.products_table.cellDoubleClicked.connect(self._on_table_row_double_clicked)
        card_layout.addWidget(self.products_table, stretch=1)

        # 4. Subtle Footer: Secondary Row Actions (Left) + Numbered Pagination (Right)
        footer_bar = QHBoxLayout()
        footer_bar.setSpacing(8)

        self.detail_btn = QPushButton("Detail Produk")
        self.detail_btn.setProperty("variant", "secondary")
        self.detail_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.detail_btn.setEnabled(False)
        self.detail_btn.clicked.connect(self.open_selected_product_detail)

        self.copy_link_btn = QPushButton("Salin Link")
        self.copy_link_btn.setProperty("variant", "secondary")
        self.copy_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_link_btn.setEnabled(False)
        self.copy_link_btn.clicked.connect(self.copy_selected_affiliate_link)

        self.open_link_btn = QPushButton("Buka Link")
        self.open_link_btn.setProperty("variant", "secondary")
        self.open_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_link_btn.setEnabled(False)
        self.open_link_btn.clicked.connect(self.open_selected_affiliate_link)

        self.open_screenshot_btn = QPushButton("Buka Gambar")
        self.open_screenshot_btn.setProperty("variant", "secondary")
        self.open_screenshot_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_screenshot_btn.setEnabled(False)
        self.open_screenshot_btn.clicked.connect(self.open_selected_screenshot)

        self.page_info_label = QLabel("Halaman 1 / 1")
        self.page_info_label.setProperty("role", "mutedText")

        self.prev_page_btn = QPushButton("‹")
        self.prev_page_btn.setProperty("variant", "pageInactive")
        self.prev_page_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_page_btn.clicked.connect(self.previous_page)

        self.page_numbers_container = QWidget()
        self.page_numbers_layout = QHBoxLayout(self.page_numbers_container)
        self.page_numbers_layout.setContentsMargins(0, 0, 0, 0)
        self.page_numbers_layout.setSpacing(4)

        self.next_page_btn = QPushButton("›")
        self.next_page_btn.setProperty("variant", "pageInactive")
        self.next_page_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_page_btn.clicked.connect(self.next_page)

        footer_bar.addWidget(self.detail_btn)
        footer_bar.addWidget(self.copy_link_btn)
        footer_bar.addWidget(self.open_link_btn)
        footer_bar.addWidget(self.open_screenshot_btn)
        footer_bar.addStretch(1)
        footer_bar.addWidget(self.page_info_label)
        footer_bar.addSpacing(6)
        footer_bar.addWidget(self.prev_page_btn)
        footer_bar.addWidget(self.page_numbers_container)
        footer_bar.addWidget(self.next_page_btn)
        card_layout.addLayout(footer_bar)

        root.addWidget(card, stretch=1)
        self._style_pills()

    def _style_pills(self) -> None:
        self.count_badge.setStyleSheet(
            format_pill_stylesheet("neutral", self._theme_mode)
        )
        self.feedback_label.setStyleSheet(
            format_pill_stylesheet(self._feedback_variant, self._theme_mode)
        )

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        self._style_pills()
        self._run_query_and_render()
        if self.active_detail_dialog is not None:
            self.active_detail_dialog.set_theme_mode(mode)

    def _set_feedback(self, message: str, variant: str = "ok") -> None:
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

    def filter_by_keyword(self, keyword: str) -> None:
        """Apply search filter for a specific keyword (used when clicking a History entry)."""
        self._suppress_filter_signals = True
        try:
            self.status_filter_combo.setCurrentIndex(0)
            self.search_input.setText(keyword)
            self._current_page = 1
        finally:
            self._suppress_filter_signals = False
        self.apply_filters_now()

    def current_filter_criteria(self) -> ProductFilterCriteria:
        mode = str(self.status_filter_combo.currentData() or "all")
        col_status = ""
        lk_status = ""
        has_link: bool | None = None

        if mode == "has_link":
            has_link = True
        elif mode == "no_link":
            has_link = False
        elif mode == "manual_verified":
            lk_status = "manual_verified"
        elif mode == "deselected":
            col_status = "deselected"

        return ProductFilterCriteria(
            search_query=self.search_input.text().strip(),
            keyword="",
            collection_status=col_status,
            link_status=lk_status,
            has_affiliate_link=has_link,
            page=self._current_page,
            page_size=self._page_size,
            newest_first=True,
        )

    def has_active_filters(self) -> bool:
        return bool(
            self.search_input.text().strip()
            or str(self.status_filter_combo.currentData() or "all") != "all"
        )

    @Slot()
    def apply_filters_now(self) -> None:
        if self._search_debounce.isActive():
            self._search_debounce.stop()
        self._current_page = 1
        self._run_query_and_render()

    @Slot()
    def _on_filters_changed(self) -> None:
        if self._suppress_filter_signals:
            return
        self._current_page = 1
        self._run_query_and_render()

    @Slot()
    def clear_filters(self) -> None:
        if self._search_debounce.isActive():
            self._search_debounce.stop()
        self._suppress_filter_signals = True
        try:
            self.search_input.clear()
            self.status_filter_combo.setCurrentIndex(0)
            self._current_page = 1
        finally:
            self._suppress_filter_signals = False
        self._set_feedback("", "neutral")
        self.refresh_products()

    @Slot()
    def refresh_products(self) -> None:
        self._run_query_and_render()

    @Slot()
    def previous_page(self) -> None:
        if self._current_page > 1:
            self._current_page -= 1
            self._run_query_and_render()

    @Slot()
    def next_page(self) -> None:
        if (
            self._last_query_page is not None
            and self._current_page < self._last_query_page.total_pages
        ):
            self._current_page += 1
            self._run_query_and_render()

    def go_to_page(self, target_page: int) -> None:
        if self._last_query_page is None:
            return
        clamped = max(1, min(target_page, self._last_query_page.total_pages))
        if clamped != self._current_page:
            self._current_page = clamped
            self._run_query_and_render()

    def _rebuild_page_number_buttons(self, current: int, total_pages: int) -> None:
        while self.page_numbers_layout.count() > 0:
            item = self.page_numbers_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()

        # Show up to 5 compact page buttons around current page
        start_p = max(1, current - 2)
        end_p = min(total_pages, start_p + 4)
        start_p = max(1, end_p - 4)

        for p_num in range(start_p, end_p + 1):
            btn = QPushButton(str(p_num))
            btn.setProperty(
                "variant", "pageActive" if p_num == current else "pageInactive"
            )
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, n=p_num: self.go_to_page(n))
            self.page_numbers_layout.addWidget(btn)

    def _run_query_and_render(self) -> None:
        criteria = self.current_filter_criteria()
        page_data = self._collector_service.query_products_page(criteria)
        self._last_query_page = page_data
        self._current_page = page_data.page
        self._row_records = list(page_data.records)

        active_flt = self.has_active_filters()
        self.clear_filters_btn.setVisible(active_flt)
        self.clear_filters_btn.setEnabled(active_flt)

        if active_flt:
            self.count_badge.setText(
                f"Hasil: {page_data.total_matching} / {page_data.total_in_db} produk"
            )
        else:
            self.count_badge.setText(f"Total: {page_data.total_in_db} produk")

        self.page_info_label.setText(
            f"Hal {page_data.page} / {page_data.total_pages}"
        )
        self.prev_page_btn.setEnabled(page_data.page > 1)
        self.next_page_btn.setEnabled(page_data.page < page_data.total_pages)
        self._rebuild_page_number_buttons(page_data.page, page_data.total_pages)

        if page_data.total_matching == 0:
            self._row_copy_buttons.clear()
            self.products_table.setRowCount(0)
            self.products_table.setVisible(False)
            self.empty_state_frame.setVisible(True)
            if page_data.total_in_db == 0:
                self.empty_title_label.setText("Belum Ada Produk Tersimpan")
                self.empty_desc_label.setText(
                    "Belum ada produk hasil pengumpulan. Buka halaman Collect Produk untuk memulai."
                )
                self.empty_action_btn.setText("→ Mulai Collect Produk")
            else:
                self.empty_title_label.setText("Tidak Ada Produk yang Cocok")
                self.empty_desc_label.setText(
                    "Tidak ditemukan produk yang sesuai dengan kata kunci pencarian atau filter."
                )
                self.empty_action_btn.setText("Reset Filter")
            self._update_action_buttons_state()
            return

        self.empty_state_frame.setVisible(False)
        self.products_table.setVisible(True)
        self._populate_table_rows(page_data.records)
        self._update_action_buttons_state()

    def _populate_table_rows(self, records: list[ProductRecord]) -> None:
        self._thumb_generation += 1
        current_gen = self._thumb_generation
        self._pending_thumb_row = 0
        self._row_copy_buttons = []

        base_no = (self._current_page - 1) * self._page_size
        self.products_table.setRowCount(len(records))

        for row_idx, rec in enumerate(records):
            # Col 0: No
            no_item = QTableWidgetItem(str(base_no + row_idx + 1))
            no_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if rec.id is not None:
                no_item.setData(Qt.ItemDataRole.UserRole, int(rec.id))
            self.products_table.setItem(row_idx, 0, no_item)

            # Col 1: Produk (Product Title + helpful tooltip)
            safe_title = sanitize_gui_log_text(rec.product_title) or "N/A"
            title_item = QTableWidgetItem(safe_title)
            tooltip_lines = [safe_title]
            if rec.keyword:
                tooltip_lines.append(f"Keyword: {sanitize_gui_log_text(rec.keyword)}")
            if rec.product_id:
                tooltip_lines.append(f"Product ID: {sanitize_gui_log_text(rec.product_id)}")
            if rec.affiliate_link:
                tooltip_lines.append(f"Link: {sanitize_gui_log_text(rec.affiliate_link)}")
            title_item.setToolTip("\n".join(tooltip_lines))
            self.products_table.setItem(row_idx, 1, title_item)

            # Col 2: Screenshot Thumbnail
            ss_state = self._resolve_row_screenshot_status(rec)
            thumb_item = QTableWidgetItem("...")
            thumb_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            thumb_item.setData(Qt.ItemDataRole.UserRole, ss_state)
            if rec.screenshot_path:
                thumb_item.setToolTip(sanitize_gui_log_text(rec.screenshot_path))
            self.products_table.setItem(row_idx, 2, thumb_item)

            # Col 3: Inline 'Salin Link' Button
            link_valid = self._is_valid_affiliate_link(rec.affiliate_link)
            btn_holder = QWidget()
            btn_layout = QHBoxLayout(btn_holder)
            btn_layout.setContentsMargins(8, 8, 8, 8)
            btn_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

            row_copy_btn = QPushButton("🔗 Salin Link" if link_valid else "Tidak Tersedia")
            row_copy_btn.setProperty("variant", "secondary")
            row_copy_btn.setEnabled(link_valid)
            if link_valid:
                row_copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                row_copy_btn.setToolTip(sanitize_gui_log_text(rec.affiliate_link))
            row_copy_btn.clicked.connect(
                lambda _c=False, r=row_idx: self.copy_row_affiliate_link(r)
            )
            btn_layout.addWidget(row_copy_btn)
            self.products_table.setCellWidget(row_idx, 3, btn_holder)
            self._row_copy_buttons.append(row_copy_btn)

            link_item = QTableWidgetItem("")
            link_item.setData(
                Qt.ItemDataRole.UserRole, sanitize_gui_log_text(rec.affiliate_link)
            )
            self.products_table.setItem(row_idx, 3, link_item)

            # Col 4: Status Pill
            st_text, st_var = _format_row_status(rec)
            pill_holder = QWidget()
            pill_layout = QHBoxLayout(pill_holder)
            pill_layout.setContentsMargins(6, 8, 6, 8)
            pill_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pill_lbl = QLabel(st_text)
            pill_lbl.setStyleSheet(format_pill_stylesheet(st_var, self._theme_mode))
            pill_layout.addWidget(pill_lbl)
            self.products_table.setCellWidget(row_idx, 4, pill_holder)

            st_item = QTableWidgetItem("")
            st_item.setData(Qt.ItemDataRole.UserRole, st_text)
            self.products_table.setItem(row_idx, 4, st_item)

        if records:
            QTimer.singleShot(
                0,
                lambda gen=current_gen: self._load_thumbnail_batch(gen),
            )

    def _resolve_row_screenshot_status(self, rec: ProductRecord) -> str:
        raw = (rec.screenshot_path or "").strip()
        if not raw:
            return "N/A"
        resolved = self._collector_service.resolve_screenshot_path(raw)
        return "saved" if resolved is not None else "missing"

    def _load_thumbnail_batch(self, generation: int) -> None:
        if generation != self._thumb_generation:
            return

        total_rows = len(self._row_records)
        end_row = min(self._pending_thumb_row + _THUMB_LOAD_BATCH, total_rows)

        for row_idx in range(self._pending_thumb_row, end_row):
            rec = self._row_records[row_idx]
            cell_item = self.products_table.item(row_idx, 2)
            if cell_item is None:
                continue

            resolved: Path | None = None
            if rec.screenshot_path:
                resolved = self._collector_service.resolve_screenshot_path(
                    rec.screenshot_path
                )
            pixmap = load_scaled_thumbnail_pixmap(resolved, _TABLE_THUMB_SIZE)
            if pixmap is not None and not pixmap.isNull():
                cell_item.setText("")
                cell_item.setIcon(QIcon(pixmap))
            else:
                cell_item.setIcon(QIcon())
                cell_item.setText("No Img")

        self._pending_thumb_row = end_row
        if self._pending_thumb_row < total_rows:
            QTimer.singleShot(
                0,
                lambda gen=generation: self._load_thumbnail_batch(gen),
            )

    def flush_pending_thumbnails(self) -> None:
        gen = self._thumb_generation
        while self._pending_thumb_row < len(self._row_records):
            self._load_thumbnail_batch(gen)

    def _is_valid_affiliate_link(self, raw_link: str) -> bool:
        cleaned = (raw_link or "").strip()
        if not cleaned:
            return False
        try:
            self._collector_service.validate_stored_affiliate_link(cleaned)
            return True
        except (InvalidAffiliateLinkError, InvalidInputError):
            return False

    @Slot()
    def _on_table_selection_changed(self) -> None:
        self._update_action_buttons_state()

    def _update_action_buttons_state(self) -> None:
        rec = self.selected_record()
        if rec is None:
            self.detail_btn.setEnabled(False)
            self.copy_link_btn.setEnabled(False)
            self.open_link_btn.setEnabled(False)
            self.open_screenshot_btn.setEnabled(False)
            return

        self.detail_btn.setEnabled(True)
        link_valid = self._is_valid_affiliate_link(rec.affiliate_link)
        self.copy_link_btn.setEnabled(link_valid)
        self.open_link_btn.setEnabled(link_valid)

        has_screenshot = bool(
            rec.screenshot_path
            and self._collector_service.resolve_screenshot_path(rec.screenshot_path)
            is not None
        )
        self.open_screenshot_btn.setEnabled(has_screenshot)

    @Slot(int, int)
    def _on_table_row_double_clicked(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._row_records):
            self.products_table.selectRow(row)
            self.open_selected_product_detail()

    @Slot()
    def open_selected_product_detail(self) -> ProductDetailDialog | None:
        rec = self.selected_record()
        if rec is None:
            return None

        fresh_rec = rec
        source_url = ""
        if rec.id is not None:
            loaded_rec, loaded_src = self._collector_service.get_product_detail(rec.id)
            if loaded_rec is not None:
                fresh_rec = loaded_rec
                source_url = loaded_src

        if self.active_detail_dialog is not None:
            old_dlg = self.active_detail_dialog
            self.active_detail_dialog = None
            old_dlg.close()
            old_dlg.deleteLater()

        parent_win = self.window() if isinstance(self.window(), QWidget) else self
        dlg = ProductDetailDialog(
            record=fresh_rec,
            source_url=source_url,
            screenshot_resolver=self._collector_service.resolve_screenshot_path,
            link_validator=self._collector_service.validate_stored_affiliate_link,
            url_opener=self._url_opener,
            theme_mode=self._theme_mode,
            parent=parent_win,
        )
        dlg.finished.connect(self._on_detail_dialog_finished)
        self.active_detail_dialog = dlg
        dlg.open()
        return dlg

    @Slot(int)
    def _on_detail_dialog_finished(self, _result: int) -> None:
        dlg = self.active_detail_dialog
        self.active_detail_dialog = None
        if dlg is not None:
            dlg.deleteLater()

    def copy_row_affiliate_link(self, row_index: int) -> bool:
        """Validate and copy a specific row's affiliate link directly via its inline button."""
        if not (0 <= row_index < len(self._row_records)):
            return False
        self.products_table.selectRow(row_index)
        return self.copy_selected_affiliate_link()

    @Slot()
    def copy_selected_affiliate_link(self) -> bool:
        rec = self.selected_record()
        if rec is None:
            self._set_feedback("Pilih produk terlebih dahulu.", "warn")
            return False

        try:
            valid_link = self._collector_service.validate_stored_affiliate_link(
                rec.affiliate_link
            )
        except (InvalidAffiliateLinkError, InvalidInputError) as exc:
            self._set_feedback(str(exc), "err")
            self._update_action_buttons_state()
            return False

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(valid_link)
        self._set_feedback("✔ Link affiliate berhasil disalin", "ok")
        return True

    @Slot()
    def open_selected_affiliate_link(self) -> bool:
        rec = self.selected_record()
        if rec is None:
            self._set_feedback("Pilih produk terlebih dahulu.", "warn")
            return False

        try:
            valid_link = self._collector_service.validate_stored_affiliate_link(
                rec.affiliate_link
            )
        except (InvalidAffiliateLinkError, InvalidInputError) as exc:
            self._set_feedback(str(exc), "err")
            self._update_action_buttons_state()
            return False

        opened = bool(self._url_opener(QUrl(valid_link)))
        if opened:
            self._set_feedback("Membuka link affiliate di browser...", "ok")
        else:
            self._set_feedback("Gagal membuka link affiliate di browser.", "err")
        return opened

    @Slot()
    def open_selected_screenshot(self) -> bool:
        rec = self.selected_record()
        if rec is None:
            self._set_feedback("Pilih produk terlebih dahulu.", "warn")
            return False

        resolved = (
            self._collector_service.resolve_screenshot_path(rec.screenshot_path)
            if rec.screenshot_path
            else None
        )
        if resolved is None:
            self._set_feedback(
                "File screenshot tidak ditemukan di penyimpanan lokal.", "err"
            )
            self._update_action_buttons_state()
            return False

        opened = bool(self._url_opener(QUrl.fromLocalFile(str(resolved))))
        if opened:
            self._set_feedback("Membuka file screenshot...", "ok")
        else:
            self._set_feedback("Gagal membuka file screenshot.", "err")
        return opened

    @Slot()
    def _on_empty_action_clicked(self) -> None:
        if self.has_active_filters():
            self.clear_filters()
        else:
            self.navigate_requested.emit("collector")
