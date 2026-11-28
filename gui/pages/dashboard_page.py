"""Dashboard page displaying real-time database metrics, service health, and recent activity."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from database.db import ProductRecord
from gui.theme import ThemeMode, format_pill_stylesheet
from services.collector_service import CollectorService
from services.google_service import GoogleService
from services.session_service import SessionService


class MetricCard(QFrame):
    """Elevated KPI summary card used on the Dashboard."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self.setMinimumHeight(118)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(6)

        self.title_label = QLabel(title)
        self.title_label.setProperty("role", "cardLabel")

        self.value_label = QLabel("0")
        self.value_label.setProperty("role", "kpiValue")

        self.sub_label = QLabel("-")
        self.sub_label.setProperty("role", "kpiSubtext")
        self.sub_label.setWordWrap(True)

        layout.addWidget(self.title_label)
        layout.addWidget(self.value_label)
        layout.addStretch(1)
        layout.addWidget(self.sub_label)

    def set_metric(self, value_text: str, sub_text: str) -> None:
        self.value_label.setText(value_text)
        self.sub_label.setText(sub_text)


class ServiceStatusCard(QFrame):
    """Status card displaying Shopee Session or Google Integration readiness."""

    action_clicked = Signal()

    def __init__(
        self,
        title: str,
        button_label: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self.setMinimumHeight(132)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(8)

        top_row = QHBoxLayout()
        self.title_label = QLabel(title)
        self.title_label.setProperty("role", "sectionTitle")

        self.badge_label = QLabel("Checking")
        self.badge_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        top_row.addWidget(self.title_label)
        top_row.addStretch(1)
        top_row.addWidget(self.badge_label)

        self.detail_label = QLabel("-")
        self.detail_label.setProperty("role", "mutedText")
        self.detail_label.setWordWrap(True)

        bottom_row = QHBoxLayout()
        bottom_row.addStretch(1)
        self.action_btn = QPushButton(button_label)
        self.action_btn.setProperty("variant", "secondary")
        self.action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action_btn.clicked.connect(self.action_clicked.emit)
        bottom_row.addWidget(self.action_btn)

        layout.addLayout(top_row)
        layout.addWidget(self.detail_label)
        layout.addStretch(1)
        layout.addLayout(bottom_row)

    def update_status(
        self,
        badge_text: str,
        variant: str,
        detail_text: str,
        theme_mode: ThemeMode,
    ) -> None:
        self.badge_label.setText(badge_text)
        self.badge_label.setStyleSheet(format_pill_stylesheet(variant, theme_mode))
        self.detail_label.setText(detail_text)


class DashboardPage(QWidget):
    """Commercial-grade overview dashboard powered strictly by live SQLite & service states."""

    navigate_requested = Signal(str)

    def __init__(
        self,
        collector_service: CollectorService,
        session_service: SessionService,
        google_service: GoogleService,
        theme_mode: ThemeMode = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._collector_service = collector_service
        self._session_service = session_service
        self._google_service = google_service
        self._theme_mode: ThemeMode = theme_mode

        self._build_ui()
        self.refresh_dashboard()

    def _build_ui(self) -> None:
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        outer_layout.addWidget(scroll)

        container = QWidget()
        scroll.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(18)

        # 1. Top Banner / Quick Action Row
        hero_frame = QFrame()
        hero_frame.setProperty("cardAlt", True)
        hero_layout = QHBoxLayout(hero_frame)
        hero_layout.setContentsMargins(20, 16, 20, 16)

        hero_text_col = QVBoxLayout()
        hero_text_col.setSpacing(4)
        self.welcome_title = QLabel("Ringkasan Operasional Collector")
        self.welcome_title.setProperty("role", "sectionTitle")
        self.welcome_sub = QLabel(
            "Data di bawah dimuat langsung secara aktual dari database lokal dan status layanan aktif."
        )
        self.welcome_sub.setProperty("role", "mutedText")
        hero_text_col.addWidget(self.welcome_title)
        hero_text_col.addWidget(self.welcome_sub)

        self.refresh_btn = QPushButton("Muat Ulang Data")
        self.refresh_btn.setProperty("variant", "secondary")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.clicked.connect(self.refresh_dashboard)

        self.start_collect_btn = QPushButton("+ Mulai Collect Produk")
        self.start_collect_btn.setProperty("variant", "primary")
        self.start_collect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_collect_btn.clicked.connect(
            lambda: self.navigate_requested.emit("collector")
        )

        hero_layout.addLayout(hero_text_col, stretch=1)
        hero_layout.addWidget(self.refresh_btn)
        hero_layout.addSpacing(8)
        hero_layout.addWidget(self.start_collect_btn)
        root.addWidget(hero_frame)

        # 2. KPI Metrics Row (3 real DB cards)
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(14)

        self.total_products_card = MetricCard("Total Products")
        self.with_link_card = MetricCard("Products With Affiliate Link")
        self.pending_sync_card = MetricCard("Pending Google Sync")

        kpi_grid.addWidget(self.total_products_card, 0, 0)
        kpi_grid.addWidget(self.with_link_card, 0, 1)
        kpi_grid.addWidget(self.pending_sync_card, 0, 2)
        root.addLayout(kpi_grid)

        # 3. Shopee Session & Google Connection Status Cards
        status_grid = QGridLayout()
        status_grid.setSpacing(14)

        self.shopee_status_card = ServiceStatusCard(
            title="Shopee Session Status",
            button_label="Buka Shopee Session",
        )
        self.shopee_status_card.action_clicked.connect(
            lambda: self.navigate_requested.emit("session")
        )

        self.google_status_card = ServiceStatusCard(
            title="Google Connection Status",
            button_label="Buka Google Integration",
        )
        self.google_status_card.action_clicked.connect(
            lambda: self.navigate_requested.emit("google")
        )

        status_grid.addWidget(self.shopee_status_card, 0, 0)
        status_grid.addWidget(self.google_status_card, 0, 1)
        root.addLayout(status_grid)

        # 4. Recent Collection Activity Card
        recent_card = QFrame()
        recent_card.setProperty("card", True)
        recent_layout = QVBoxLayout(recent_card)
        recent_layout.setContentsMargins(18, 16, 18, 18)
        recent_layout.setSpacing(12)

        recent_header = QHBoxLayout()
        recent_title = QLabel("Recent Collection Activity")
        recent_title.setProperty("role", "sectionTitle")

        self.view_all_btn = QPushButton("Lihat Semua Produk")
        self.view_all_btn.setProperty("variant", "secondary")
        self.view_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view_all_btn.clicked.connect(
            lambda: self.navigate_requested.emit("products")
        )

        recent_header.addWidget(recent_title)
        recent_header.addStretch(1)
        recent_header.addWidget(self.view_all_btn)
        recent_layout.addLayout(recent_header)

        self.empty_activity_label = QLabel(
            "Belum ada produk yang dikumpulkan di database aplikasi. "
            "Klik '+ Mulai Collect Produk' untuk memulai pengumpulan pertama Anda."
        )
        self.empty_activity_label.setProperty("role", "mutedText")
        self.empty_activity_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_activity_label.setMinimumHeight(72)
        recent_layout.addWidget(self.empty_activity_label)

        self.recent_table = QTableWidget(0, 5)
        self.recent_table.setHorizontalHeaderLabels(
            [
                "Waktu",
                "Keyword",
                "Product Title",
                "Affiliate Link",
                "Google Sync",
            ]
        )
        self.recent_table.setAlternatingRowColors(True)
        self.recent_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.recent_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.recent_table.verticalHeader().setVisible(False)
        self.recent_table.setMinimumHeight(230)

        header = self.recent_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)

        recent_layout.addWidget(self.recent_table)
        root.addWidget(recent_card, stretch=1)

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        self.refresh_dashboard()

    def refresh_dashboard(self) -> None:
        """Query real SQLite records and local service statuses to populate dashboard cards."""
        all_products = self._collector_service.list_products()
        total_count = len(all_products)
        with_link_count = sum(
            1 for p in all_products if bool(p.affiliate_link and p.affiliate_link.strip())
        )
        unique_keywords = len({p.keyword.strip().lower() for p in all_products if p.keyword.strip()})

        session_report = self._session_service.get_status(verify_online=False)
        google_report = self._google_service.get_status(verify_live_connections=False)
        pending_sync_count = google_report.pending_sync_count
        synced_count = sum(1 for p in all_products if p.sheets_status == "synced")

        # Update KPI Cards (strictly real numbers)
        self.total_products_card.set_metric(
            str(total_count),
            f"{unique_keywords} kata kunci unik tersimpan"
            if total_count > 0
            else "Database siap digunakan",
        )

        link_pct = int(round((with_link_count / total_count) * 100)) if total_count > 0 else 0
        self.with_link_card.set_metric(
            str(with_link_count),
            f"{link_pct}% dari total produk memiliki short link"
            if total_count > 0
            else "Belum ada link terkumpul",
        )

        self.pending_sync_card.set_metric(
            str(pending_sync_count),
            f"{synced_count} produk telah tersinkron ke Google Sheets",
        )

        # Update Shopee Session Card
        has_local_session = (
            session_report.profile_exists
            if session_report.active_mode == "profile"
            else session_report.storage_state_exists
        )
        if "authenticated" in session_report.auth_status.lower() and "unauthenticated" not in session_report.auth_status.lower():
            shopee_variant = "ok"
        elif has_local_session:
            shopee_variant = "warn"
        else:
            shopee_variant = "err"

        self.shopee_status_card.update_status(
            badge_text=session_report.auth_status,
            variant=shopee_variant,
            detail_text=(
                f"Mode aktif: {session_report.active_mode}  •  "
                f"Terakhir diverifikasi: {session_report.last_verified_at}\n"
                f"{session_report.detail_message}"
            ),
            theme_mode=self._theme_mode,
        )

        # Update Google Integration Card
        g_auth = google_report.auth_status
        if g_auth.authenticated and google_report.spreadsheet_configured and google_report.drive_folder_configured:
            google_variant = "ok"
            google_badge = "Connected & Ready"
        elif g_auth.token_present or g_auth.credentials_file_valid:
            google_variant = "warn"
            google_badge = g_auth.status_label
        else:
            google_variant = "neutral"
            google_badge = g_auth.status_label

        self.google_status_card.update_status(
            badge_text=google_badge,
            variant=google_variant,
            detail_text=(
                f"OAuth: {g_auth.status_label}  •  "
                f"Sheets: {google_report.spreadsheet_display}  •  "
                f"Drive: {google_report.drive_folder_display}"
            ),
            theme_mode=self._theme_mode,
        )

        # Populate Recent Collection Activity Table (newest first)
        recent_items: list[ProductRecord] = list(reversed(all_products))[:15]
        if not recent_items:
            self.empty_activity_label.setVisible(True)
            self.recent_table.setVisible(False)
            self.recent_table.setRowCount(0)
            return

        self.empty_activity_label.setVisible(False)
        self.recent_table.setVisible(True)
        self.recent_table.setRowCount(len(recent_items))

        for row_idx, rec in enumerate(recent_items):
            self.recent_table.setItem(row_idx, 0, QTableWidgetItem(rec.collected_at))
            self.recent_table.setItem(row_idx, 1, QTableWidgetItem(rec.keyword))
            self.recent_table.setItem(row_idx, 2, QTableWidgetItem(rec.product_title))

            link_text = rec.affiliate_link if rec.affiliate_link else f"({rec.link_status})"
            self.recent_table.setItem(row_idx, 3, QTableWidgetItem(link_text))

            sync_text = f"Drive: {rec.drive_status} | Sheets: {rec.sheets_status}"
            self.recent_table.setItem(row_idx, 4, QTableWidgetItem(sync_text))
