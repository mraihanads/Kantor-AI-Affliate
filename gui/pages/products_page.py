"""Products & History GUI page for browsing, searching, filtering, and inspecting SQLite records."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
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

_TABLE_THUMB_SIZE = 48
_THUMB_LOAD_BATCH = 12
_DEFAULT_PAGE_SIZE = 25


class ProductsPage(QWidget):
    """Desktop Products & History page backed strictly by `CollectorService` SQLite queries."""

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
        root.setContentsMargins(24, 20, 24, 22)
        root.setSpacing(14)

        # 1. Top Filter & Search Card
        filter_card = QFrame()
        filter_card.setProperty("card", True)
        filter_layout = QVBoxLayout(filter_card)
        filter_layout.setContentsMargins(20, 16, 20, 16)
        filter_layout.setSpacing(12)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        sec_title = QLabel("Riwayat Produk & Hasil Pengumpulan")
        sec_title.setProperty("role", "sectionTitle")
        sec_sub = QLabel(
            "Cari, filter, tinjau detail screenshot, dan salin affiliate short link dari database lokal."
        )
        sec_sub.setProperty("role", "mutedText")
        title_col.addWidget(sec_title)
        title_col.addWidget(sec_sub)

        self.count_badge = QLabel("Total: 0 produk")
        self.loading_badge = QLabel("Memuat data...")
        self.loading_badge.setVisible(False)

        self.clear_filters_btn = QPushButton("Clear Filters")
        self.clear_filters_btn.setProperty("variant", "secondary")
        self.clear_filters_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_filters_btn.clicked.connect(self.clear_filters)

        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.setProperty("variant", "primary")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.clicked.connect(self.refresh_products)

        top_bar.addLayout(title_col, stretch=1)
        top_bar.addWidget(self.loading_badge)
        top_bar.addWidget(self.count_badge)
        top_bar.addWidget(self.clear_filters_btn)
        top_bar.addWidget(self.refresh_btn)
        filter_layout.addLayout(top_bar)

        controls_grid = QGridLayout()
        controls_grid.setHorizontalSpacing(10)
        controls_grid.setVerticalSpacing(8)
        controls_grid.setColumnStretch(0, 4)
        controls_grid.setColumnStretch(1, 2)
        controls_grid.setColumnStretch(2, 2)
        controls_grid.setColumnStretch(3, 2)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "Cari berdasarkan Product Title, Product ID, atau Keyword..."
        )
        self.search_input.textChanged.connect(lambda _t: self._search_debounce.start())
        self.search_input.returnPressed.connect(self.apply_filters_now)

        self.keyword_combo = QComboBox()
        self.keyword_combo.addItem("Semua Keyword", "")
        self.keyword_combo.currentIndexChanged.connect(self._on_filters_changed)

        self.collection_status_combo = QComboBox()
        self.collection_status_combo.addItem("Semua Collection Status", "")
        self.collection_status_combo.currentIndexChanged.connect(self._on_filters_changed)

        self.link_status_combo = QComboBox()
        self.link_status_combo.addItem("Semua Link Status", "")
        self.link_status_combo.currentIndexChanged.connect(self._on_filters_changed)

        controls_grid.addWidget(self.search_input, 0, 0)
        controls_grid.addWidget(self.keyword_combo, 0, 1)
        controls_grid.addWidget(self.collection_status_combo, 0, 2)
        controls_grid.addWidget(self.link_status_combo, 0, 3)

        extra_filter_row = QHBoxLayout()
        extra_filter_row.setSpacing(14)

        self.has_link_checkbox = QCheckBox("Hanya tampilkan produk yang memiliki Affiliate Link")
        self.has_link_checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.has_link_checkbox.toggled.connect(self._on_filters_changed)

        self.feedback_label = QLabel("")
        self.feedback_label.setVisible(False)

        extra_filter_row.addWidget(self.has_link_checkbox)
        extra_filter_row.addStretch(1)
        extra_filter_row.addWidget(self.feedback_label)

        filter_layout.addLayout(controls_grid)
        filter_layout.addLayout(extra_filter_row)
        root.addWidget(filter_card)

        # 2. Main Table & Empty State Card
        table_card = QFrame()
        table_card.setProperty("card", True)
        table_layout = QVBoxLayout(table_card)
        table_layout.setContentsMargins(18, 16, 18, 16)
        table_layout.setSpacing(12)

        # Action toolbar for selected row
        action_bar = QHBoxLayout()
        action_bar.setSpacing(8)

        self.selection_info_label = QLabel(
            "Klik satu baris untuk aksi cepat, atau klik dua kali baris untuk membuka Detail Produk."
        )
        self.selection_info_label.setProperty("role", "mutedText")
        self.selection_info_label.setWordWrap(True)

        self.detail_btn = QPushButton("Detail Produk")
        self.detail_btn.setProperty("variant", "secondary")
        self.detail_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.detail_btn.setEnabled(False)
        self.detail_btn.clicked.connect(self.open_selected_product_detail)

        self.copy_link_btn = QPushButton("Copy Affiliate Link")
        self.copy_link_btn.setProperty("variant", "secondary")
        self.copy_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_link_btn.setEnabled(False)
        self.copy_link_btn.clicked.connect(self.copy_selected_affiliate_link)

        self.open_link_btn = QPushButton("Open Affiliate Link")
        self.open_link_btn.setProperty("variant", "secondary")
        self.open_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_link_btn.setEnabled(False)
        self.open_link_btn.clicked.connect(self.open_selected_affiliate_link)

        self.open_screenshot_btn = QPushButton("Open Screenshot")
        self.open_screenshot_btn.setProperty("variant", "secondary")
        self.open_screenshot_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_screenshot_btn.setEnabled(False)
        self.open_screenshot_btn.clicked.connect(self.open_selected_screenshot)

        action_bar.addWidget(self.selection_info_label, stretch=1)
        action_bar.addWidget(self.detail_btn)
        action_bar.addWidget(self.copy_link_btn)
        action_bar.addWidget(self.open_link_btn)
        action_bar.addWidget(self.open_screenshot_btn)
        table_layout.addLayout(action_bar)

        # Empty State Frame (shown when DB empty or filter matches 0 rows)
        self.empty_state_frame = QFrame()
        self.empty_state_frame.setProperty("cardAlt", True)
        empty_layout = QVBoxLayout(self.empty_state_frame)
        empty_layout.setContentsMargins(28, 36, 28, 36)
        empty_layout.setSpacing(10)

        self.empty_title_label = QLabel("Belum Ada Produk Tersimpan")
        self.empty_title_label.setProperty("role", "sectionTitle")
        self.empty_title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.empty_desc_label = QLabel(
            "Database lokal belum memiliki riwayat produk. Mulai sesi pengumpulan di halaman Product Collector."
        )
        self.empty_desc_label.setProperty("role", "mutedText")
        self.empty_desc_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_desc_label.setWordWrap(True)

        empty_btn_row = QHBoxLayout()
        empty_btn_row.addStretch(1)
        self.empty_action_btn = QPushButton("+ Mulai Collect Produk")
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
        table_layout.addWidget(self.empty_state_frame, stretch=1)

        # Data Table (9 comfortable desktop columns)
        self.products_table = QTableWidget(0, 9)
        self.products_table.setHorizontalHeaderLabels(
            [
                "Preview",
                "Product Title",
                "Keyword",
                "Product ID",
                "Collection",
                "Link Status",
                "Affiliate Link",
                "Screenshot",
                "Collected Date",
            ]
        )
        self.products_table.setAlternatingRowColors(True)
        self.products_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.products_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.products_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.products_table.setIconSize(QSize(_TABLE_THUMB_SIZE, _TABLE_THUMB_SIZE))
        self.products_table.verticalHeader().setVisible(False)
        self.products_table.verticalHeader().setDefaultSectionSize(60)

        header = self.products_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.products_table.setColumnWidth(0, 68)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Interactive)
        self.products_table.setColumnWidth(6, 200)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)

        self.products_table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.products_table.cellDoubleClicked.connect(self._on_table_row_double_clicked)
        table_layout.addWidget(self.products_table, stretch=1)

        # Pagination Footer
        page_bar = QHBoxLayout()
        page_bar.setSpacing(10)

        self.page_info_label = QLabel("Halaman 1 / 1  •  0 produk")
        self.page_info_label.setProperty("role", "mutedText")

        page_size_lbl = QLabel("Baris / halaman:")
        page_size_lbl.setProperty("role", "mutedText")
        self.page_size_combo = QComboBox()
        for sz in (15, 25, 50, 100):
            self.page_size_combo.addItem(str(sz), sz)
        self.page_size_combo.setCurrentIndex(1)  # 25 default
        self.page_size_combo.currentIndexChanged.connect(self._on_page_size_changed)

        self.prev_page_btn = QPushButton("← Prev")
        self.prev_page_btn.setProperty("variant", "secondary")
        self.prev_page_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_page_btn.clicked.connect(self.previous_page)

        self.next_page_btn = QPushButton("Next →")
        self.next_page_btn.setProperty("variant", "secondary")
        self.next_page_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_page_btn.clicked.connect(self.next_page)

        page_bar.addWidget(self.page_info_label)
        page_bar.addStretch(1)
        page_bar.addWidget(page_size_lbl)
        page_bar.addWidget(self.page_size_combo)
        page_bar.addWidget(self.prev_page_btn)
        page_bar.addWidget(self.next_page_btn)
        table_layout.addLayout(page_bar)

        root.addWidget(table_card, stretch=1)
        self._style_pills()

    def _style_pills(self) -> None:
        self.count_badge.setStyleSheet(
            format_pill_stylesheet("neutral", self._theme_mode)
        )
        self.loading_badge.setStyleSheet(
            format_pill_stylesheet("warn", self._theme_mode)
        )
        self.feedback_label.setStyleSheet(
            format_pill_stylesheet(self._feedback_variant, self._theme_mode)
        )

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        self._style_pills()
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

    def _sync_filter_dropdown_options(self) -> None:
        """Populate dropdown options dynamically from actual SQLite distinct values."""
        options = self._collector_service.get_product_filter_options()

        def _repopulate(
            combo: QComboBox,
            all_label: str,
            values: list[str],
            defaults: tuple[str, ...] = (),
        ) -> None:
            current_val = str(combo.currentData() or "")
            merged = list(dict.fromkeys([*defaults, *values]))
            combo.blockSignals(True)
            try:
                combo.clear()
                combo.addItem(all_label, "")
                restored_idx = 0
                for idx, val in enumerate(merged, start=1):
                    combo.addItem(val, val)
                    if val.lower() == current_val.lower() and current_val != "":
                        restored_idx = idx
                combo.setCurrentIndex(restored_idx)
            finally:
                combo.blockSignals(False)

        _repopulate(self.keyword_combo, "Semua Keyword", options.get("keywords", []))
        _repopulate(
            self.collection_status_combo,
            "Semua Collection Status",
            options.get("collection_statuses", []),
            defaults=("collected", "deselected", "pending", "failed"),
        )
        _repopulate(
            self.link_status_combo,
            "Semua Link Status",
            options.get("link_statuses", []),
            defaults=("verified", "manual_verified", "unavailable", "pending", "cancelled"),
        )

    def current_filter_criteria(self) -> ProductFilterCriteria:
        has_link: bool | None = True if self.has_link_checkbox.isChecked() else None
        return ProductFilterCriteria(
            search_query=self.search_input.text().strip(),
            keyword=str(self.keyword_combo.currentData() or ""),
            collection_status=str(self.collection_status_combo.currentData() or ""),
            link_status=str(self.link_status_combo.currentData() or ""),
            has_affiliate_link=has_link,
            page=self._current_page,
            page_size=self._page_size,
            newest_first=True,
        )

    def has_active_filters(self) -> bool:
        crit = self.current_filter_criteria()
        return bool(
            crit.search_query
            or crit.keyword
            or crit.collection_status
            or crit.link_status
            or crit.has_affiliate_link
        )

    @Slot()
    def apply_filters_now(self) -> None:
        """Stop search debounce timer and apply current search/filter immediately."""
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
    def _on_page_size_changed(self) -> None:
        if self._suppress_filter_signals:
            return
        chosen = self.page_size_combo.currentData()
        if isinstance(chosen, int) and chosen > 0:
            self._page_size = chosen
            self._current_page = 1
            self._run_query_and_render()

    @Slot()
    def clear_filters(self) -> None:
        """Reset search input and all filter controls back to unfiltered defaults."""
        if self._search_debounce.isActive():
            self._search_debounce.stop()

        self._suppress_filter_signals = True
        try:
            self.search_input.clear()
            self.keyword_combo.setCurrentIndex(0)
            self.collection_status_combo.setCurrentIndex(0)
            self.link_status_combo.setCurrentIndex(0)
            self.has_link_checkbox.setChecked(False)
            self._current_page = 1
        finally:
            self._suppress_filter_signals = False

        self._set_feedback("", "neutral")
        self.refresh_products()

    @Slot()
    def refresh_products(self) -> None:
        """Reload distinct filter options and re-query actual SQLite records."""
        self.loading_badge.setVisible(True)
        try:
            self._sync_filter_dropdown_options()
            self._run_query_and_render()
        finally:
            self.loading_badge.setVisible(False)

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

    def _run_query_and_render(self) -> None:
        criteria = self.current_filter_criteria()
        page_data = self._collector_service.query_products_page(criteria)
        self._last_query_page = page_data
        self._current_page = page_data.page
        self._row_records = list(page_data.records)

        if self.has_active_filters():
            self.count_badge.setText(
                f"Hasil: {page_data.total_matching} / {page_data.total_in_db} produk"
            )
        else:
            self.count_badge.setText(f"Total: {page_data.total_in_db} produk")

        self.page_info_label.setText(
            f"Halaman {page_data.page} / {page_data.total_pages}  •  "
            f"Menampilkan {len(page_data.records)} dari {page_data.total_matching} produk"
        )
        self.prev_page_btn.setEnabled(page_data.page > 1)
        self.next_page_btn.setEnabled(page_data.page < page_data.total_pages)
        self.clear_filters_btn.setEnabled(self.has_active_filters())

        if page_data.total_matching == 0:
            self.products_table.setRowCount(0)
            self.products_table.setVisible(False)
            self.empty_state_frame.setVisible(True)
            if page_data.total_in_db == 0:
                self.empty_title_label.setText("Belum Ada Produk Tersimpan")
                self.empty_desc_label.setText(
                    "Database lokal belum memiliki riwayat produk. "
                    "Buka halaman Product Collector untuk mulai mengumpulkan produk Shopee Affiliate."
                )
                self.empty_action_btn.setText("+ Mulai Collect Produk")
            else:
                self.empty_title_label.setText("Tidak Ada Produk yang Cocok")
                self.empty_desc_label.setText(
                    "Tidak ditemukan produk yang sesuai dengan kata kunci pencarian atau filter yang dipilih."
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

        self.products_table.setRowCount(len(records))
        for row_idx, rec in enumerate(records):
            # Col 0: Thumbnail placeholder (populated asynchronously in small batches)
            thumb_item = QTableWidgetItem("...")
            thumb_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if rec.id is not None:
                thumb_item.setData(Qt.ItemDataRole.UserRole, int(rec.id))
            self.products_table.setItem(row_idx, 0, thumb_item)

            # Col 1: Product Title + full tooltip
            safe_title = sanitize_gui_log_text(rec.product_title) or "N/A"
            title_item = QTableWidgetItem(safe_title)
            tooltip_lines = [safe_title]
            if rec.product_id:
                tooltip_lines.append(f"Product ID: {sanitize_gui_log_text(rec.product_id)}")
            if rec.affiliate_link:
                tooltip_lines.append(f"Link: {sanitize_gui_log_text(rec.affiliate_link)}")
            title_item.setToolTip("\n".join(tooltip_lines))
            self.products_table.setItem(row_idx, 1, title_item)

            # Col 2: Keyword
            kw_item = QTableWidgetItem(sanitize_gui_log_text(rec.keyword) or "N/A")
            self.products_table.setItem(row_idx, 2, kw_item)

            # Col 3: Product ID
            pid_text = sanitize_gui_log_text(rec.product_id).strip() or "N/A"
            pid_item = QTableWidgetItem(pid_text)
            pid_item.setToolTip(pid_text)
            self.products_table.setItem(row_idx, 3, pid_item)

            # Col 4: Collection Status
            col_status = sanitize_gui_log_text(rec.collection_status or rec.status or "N/A")
            col_item = QTableWidgetItem(col_status)
            col_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.products_table.setItem(row_idx, 4, col_item)

            # Col 5: Affiliate Link Status
            lk_status = sanitize_gui_log_text(rec.link_status or "N/A")
            lk_status_item = QTableWidgetItem(lk_status)
            lk_status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.products_table.setItem(row_idx, 5, lk_status_item)

            # Col 6: Affiliate Link
            aff_text = sanitize_gui_log_text(rec.affiliate_link).strip() or "N/A"
            aff_item = QTableWidgetItem(aff_text)
            aff_item.setToolTip(aff_text)
            self.products_table.setItem(row_idx, 6, aff_item)

            # Col 7: Screenshot Status (verified against local disk existence)
            ss_state = self._resolve_row_screenshot_status(rec)
            ss_item = QTableWidgetItem(ss_state)
            ss_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if rec.screenshot_path:
                ss_item.setToolTip(sanitize_gui_log_text(rec.screenshot_path))
            self.products_table.setItem(row_idx, 7, ss_item)

            # Col 8: Collected Date
            dt_item = QTableWidgetItem(sanitize_gui_log_text(rec.collected_at) or "N/A")
            self.products_table.setItem(row_idx, 8, dt_item)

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
            cell_item = self.products_table.item(row_idx, 0)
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
        """Immediately finish decoding any queued row thumbnails."""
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
            self.selection_info_label.setText(
                "Klik satu baris untuk aksi cepat, atau klik dua kali baris untuk membuka Detail Produk."
            )
            return

        safe_title = sanitize_gui_log_text(rec.product_title)[:65]
        self.selection_info_label.setText(f"Dipilih: {safe_title}")
        self.detail_btn.setEnabled(True)

        link_valid = self._is_valid_affiliate_link(rec.affiliate_link)
        self.copy_link_btn.setEnabled(link_valid)
        self.open_link_btn.setEnabled(link_valid)

        has_screenshot = bool(
            rec.screenshot_path
            and self._collector_service.resolve_screenshot_path(rec.screenshot_path) is not None
        )
        self.open_screenshot_btn.setEnabled(has_screenshot)

    @Slot(int, int)
    def _on_table_row_double_clicked(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._row_records):
            self.products_table.selectRow(row)
            self.open_selected_product_detail()

    @Slot()
    def open_selected_product_detail(self) -> ProductDetailDialog | None:
        """Open non-blocking ProductDetailDialog for the currently selected table row."""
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

    @Slot()
    def copy_selected_affiliate_link(self) -> bool:
        """Validate and copy the selected product's affiliate short link to clipboard."""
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
        self._set_feedback("Affiliate link berhasil disalin ke clipboard.", "ok")
        return True

    @Slot()
    def open_selected_affiliate_link(self) -> bool:
        """Validate and open the selected product's affiliate link in the default browser."""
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
            self._set_feedback("Membuka affiliate link di browser default.", "ok")
        else:
            self._set_feedback("Gagal membuka affiliate link pada browser sistem.", "warn")
        return opened

    @Slot()
    def open_selected_screenshot(self) -> bool:
        """Open the selected product's screenshot file via the OS default viewer."""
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
            self._set_feedback("File screenshot tidak tersedia di disk.", "warn")
            self._update_action_buttons_state()
            return False

        opened = bool(self._url_opener(QUrl.fromLocalFile(str(resolved))))
        if opened:
            self._set_feedback("Membuka screenshot produk.", "ok")
        else:
            self._set_feedback("Gagal membuka file screenshot.", "warn")
        return opened

    @Slot()
    def _on_empty_action_clicked(self) -> None:
        if self._last_query_page is not None and self._last_query_page.total_in_db == 0:
            self.navigate_requested.emit("collector")
        else:
            self.clear_filters()
