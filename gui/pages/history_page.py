"""Minimalist Collection History ('Riwayat') page aggregating SQLite product batches."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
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
from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet
from services.collector_service import CollectorService

_MONTH_NAMES_ID = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "Mei",
    "Jun",
    "Jul",
    "Agu",
    "Sep",
    "Okt",
    "Nov",
    "Des",
)


@dataclass(frozen=True)
class CollectionHistoryEntry:
    """Concise summary of a single keyword collection run derived from SQLite records."""

    keyword: str
    total_products: int
    verified_links: int
    status_label: str
    status_variant: str
    raw_timestamp: str
    formatted_time: str


def format_human_timestamp(raw_ts: str) -> str:
    """Convert 'YYYY-MM-DD HH:MM:SS' into '26 Nov 2026, 11:45' safely."""
    cleaned = (raw_ts or "").strip()
    if not cleaned:
        return "-"
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(cleaned[:19], fmt)
            month_lbl = _MONTH_NAMES_ID[dt.month]
            return f"{dt.day:02d} {month_lbl} {dt.year}, {dt.strftime('%H:%M')}"
        except ValueError:
            continue
    return sanitize_gui_log_text(cleaned)


def _parse_timestamp_epoch(raw_ts: str) -> float | None:
    cleaned = (raw_ts or "").strip()
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(cleaned[:19], fmt).timestamp()
        except ValueError:
            continue
    return None


def build_collection_history_runs(
    records: list[ProductRecord],
    session_gap_seconds: int = 1800,
) -> list[CollectionHistoryEntry]:
    """Group product records into chronological collection runs (newest run first).

    Consecutive records sharing the same normalized keyword within `session_gap_seconds`
    are grouped into a single collection run without requiring extra SQLite tables.
    """
    if not records:
        return []

    # Sort oldest -> newest by ID/timestamp so contiguous batches group naturally
    chronological = sorted(
        records,
        key=lambda r: (r.id if r.id is not None else 0, r.collected_at or ""),
    )

    batches: list[list[ProductRecord]] = []
    for rec in chronological:
        kw_norm = (rec.keyword or "").strip().lower()
        rec_epoch = _parse_timestamp_epoch(rec.collected_at)
        if not batches:
            batches.append([rec])
            continue

        prev_batch = batches[-1]
        prev_rec = prev_batch[-1]
        prev_kw = (prev_rec.keyword or "").strip().lower()
        prev_epoch = _parse_timestamp_epoch(prev_rec.collected_at)

        same_keyword = kw_norm == prev_kw
        within_window = True
        if rec_epoch is not None and prev_epoch is not None:
            within_window = abs(rec_epoch - prev_epoch) <= session_gap_seconds

        if same_keyword and within_window:
            prev_batch.append(rec)
        else:
            batches.append([rec])

    entries: list[CollectionHistoryEntry] = []
    for batch in reversed(batches):
        latest = batch[-1]
        raw_kw = sanitize_gui_log_text((latest.keyword or "").strip()) or "Tanpa Keyword"
        total = len(batch)
        verified = sum(
            1
            for r in batch
            if (r.link_status or "").lower() in ("verified", "manual_verified")
            or bool((r.affiliate_link or "").strip())
        )
        cancelled = sum(
            1
            for r in batch
            if (r.collection_status or "").lower() in ("cancelled", "deselected")
        )
        pending = sum(
            1
            for r in batch
            if (r.collection_status or "").lower() == "pending"
            or (r.link_status or "").lower() == "pending"
        )
        failed = sum(
            1
            for r in batch
            if (r.collection_status or "").lower() in ("failed", "error")
        )

        if pending > 0:
            status_label, status_variant = "Proses", "warn"
        elif cancelled == total:
            status_label, status_variant = "Dibatalkan", "neutral"
        elif failed == total:
            status_label, status_variant = "Gagal", "err"
        elif verified == total and total > 0:
            status_label, status_variant = "Berhasil", "ok"
        elif verified > 0:
            status_label, status_variant = "Sebagian", "warn"
        else:
            status_label, status_variant = "Tanpa Link", "warn"

        raw_ts = (latest.collected_at or "").strip()
        entries.append(
            CollectionHistoryEntry(
                keyword=raw_kw,
                total_products=total,
                verified_links=verified,
                status_label=status_label,
                status_variant=status_variant,
                raw_timestamp=raw_ts,
                formatted_time=format_human_timestamp(raw_ts),
            )
        )

    return entries


class HistoryPage(QWidget):
    """Minimalist 'Riwayat' page showing past collection runs clearly."""

    navigate_requested = Signal(str)
    keyword_selected = Signal(str)

    def __init__(
        self,
        collector_service: CollectorService,
        theme_mode: ThemeMode = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._collector_service = collector_service
        self._theme_mode: ThemeMode = theme_mode
        self._all_entries: list[CollectionHistoryEntry] = []
        self._visible_entries: list[CollectionHistoryEntry] = []

        self._build_ui()
        self.refresh_history()

    @property
    def entries(self) -> list[CollectionHistoryEntry]:
        return list(self._visible_entries)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(16)

        card = QFrame()
        card.setProperty("card", True)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 18, 20, 18)
        card_layout.setSpacing(14)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(12)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("🔍  Cari riwayat keyword...")
        self.search_input.textChanged.connect(self._apply_search_filter)

        self.summary_badge = QLabel("0 sesi")
        self.refresh_btn = QPushButton("Muat Ulang")
        self.refresh_btn.setProperty("variant", "secondary")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.clicked.connect(self.refresh_history)

        top_bar.addWidget(self.search_input, stretch=1)
        top_bar.addWidget(self.summary_badge)
        top_bar.addWidget(self.refresh_btn)
        card_layout.addLayout(top_bar)

        # Empty State
        self.empty_frame = QFrame()
        self.empty_frame.setProperty("cardAlt", True)
        empty_layout = QVBoxLayout(self.empty_frame)
        empty_layout.setContentsMargins(24, 38, 24, 38)
        empty_layout.setSpacing(8)

        self.empty_title = QLabel("Belum Ada Riwayat Collection")
        self.empty_title.setProperty("role", "sectionTitle")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.empty_desc = QLabel(
            "Riwayat pencarian produk Anda akan tampil secara ringkas di halaman ini."
        )
        self.empty_desc.setProperty("role", "mutedText")
        self.empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_desc.setWordWrap(True)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.start_collect_btn = QPushButton("→ Mulai Collect Produk")
        self.start_collect_btn.setProperty("variant", "primary")
        self.start_collect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_collect_btn.clicked.connect(
            lambda: self.navigate_requested.emit("collector")
        )
        btn_row.addWidget(self.start_collect_btn)
        btn_row.addStretch(1)

        empty_layout.addStretch(1)
        empty_layout.addWidget(self.empty_title)
        empty_layout.addWidget(self.empty_desc)
        empty_layout.addSpacing(6)
        empty_layout.addLayout(btn_row)
        empty_layout.addStretch(1)
        card_layout.addWidget(self.empty_frame, stretch=1)

        # Clean 4-column History Table (Keyword, Jumlah Produk, Status Collection, Waktu Collection)
        self.history_table = QTableWidget(0, 4)
        self.history_table.setHorizontalHeaderLabels(
            [
                "Keyword",
                "Jumlah Produk",
                "Status Collection",
                "Waktu Collection",
            ]
        )
        self.history_table.setAlternatingRowColors(False)
        self.history_table.setShowGrid(False)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.verticalHeader().setDefaultSectionSize(50)

        header = self.history_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.history_table.setColumnWidth(2, 150)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)

        self.history_table.cellDoubleClicked.connect(self._on_row_double_clicked)
        card_layout.addWidget(self.history_table, stretch=1)

        hint_lbl = QLabel("Tip: Klik dua kali baris riwayat untuk melihat produk pada keyword tersebut.")
        hint_lbl.setProperty("role", "mutedText")
        card_layout.addWidget(hint_lbl)

        root.addWidget(card, stretch=1)
        self._style_badges()

    def _style_badges(self) -> None:
        self.summary_badge.setStyleSheet(format_pill_stylesheet("neutral", self._theme_mode))

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        self._style_badges()
        self._render_rows()

    @Slot()
    def refresh_history(self) -> None:
        """Load actual SQLite records and rebuild concise collection history runs."""
        records = self._collector_service.list_products()
        self._all_entries = build_collection_history_runs(records)
        self._apply_search_filter()

    @Slot()
    def _apply_search_filter(self) -> None:
        query = self.search_input.text().strip().lower()
        if query:
            self._visible_entries = [
                e for e in self._all_entries if query in e.keyword.lower()
            ]
        else:
            self._visible_entries = list(self._all_entries)
        self._render_rows()

    def _render_rows(self) -> None:
        total_runs = len(self._all_entries)
        shown_runs = len(self._visible_entries)
        if self.search_input.text().strip():
            self.summary_badge.setText(f"{shown_runs} / {total_runs} aktivitas")
        else:
            self.summary_badge.setText(f"{total_runs} aktivitas")

        if shown_runs == 0:
            self.history_table.setRowCount(0)
            self.history_table.setVisible(False)
            self.empty_frame.setVisible(True)
            if total_runs == 0:
                self.empty_title.setText("Belum Ada Riwayat Collection")
                self.empty_desc.setText(
                    "Riwayat pencarian produk Anda akan tampil secara ringkas di halaman ini."
                )
                self.start_collect_btn.setVisible(True)
            else:
                self.empty_title.setText("Riwayat Tidak Ditemukan")
                self.empty_desc.setText(
                    "Tidak ada kata kunci riwayat yang cocok dengan pencarian Anda."
                )
                self.start_collect_btn.setVisible(False)
            return

        self.empty_frame.setVisible(False)
        self.history_table.setVisible(True)
        self.history_table.setRowCount(shown_runs)

        for row_idx, entry in enumerate(self._visible_entries):
            kw_item = QTableWidgetItem(entry.keyword)
            self.history_table.setItem(row_idx, 0, kw_item)

            count_txt = f"{entry.total_products} produk"
            if entry.verified_links > 0:
                count_txt = f"{entry.total_products} produk ({entry.verified_links} link)"
            cnt_item = QTableWidgetItem(count_txt)
            cnt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.history_table.setItem(row_idx, 1, cnt_item)

            # Status pill widget inside cell
            pill_holder = QWidget()
            pill_layout = QHBoxLayout(pill_holder)
            pill_layout.setContentsMargins(6, 4, 6, 4)
            pill_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pill_lbl = QLabel(entry.status_label)
            pill_lbl.setStyleSheet(format_pill_stylesheet(entry.status_variant, self._theme_mode))
            pill_layout.addWidget(pill_lbl)
            self.history_table.setCellWidget(row_idx, 2, pill_holder)
            status_item = QTableWidgetItem(entry.status_label)
            status_item.setText("")
            status_item.setData(Qt.ItemDataRole.UserRole, entry.status_label)
            self.history_table.setItem(row_idx, 2, status_item)

            time_item = QTableWidgetItem(entry.formatted_time)
            time_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self.history_table.setItem(row_idx, 3, time_item)

    @Slot(int, int)
    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._visible_entries):
            self.keyword_selected.emit(self._visible_entries[row].keyword)
