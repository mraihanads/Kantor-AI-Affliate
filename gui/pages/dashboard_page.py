"""Modern Minimalist Dashboard page displaying connections, concise KPIs, recent runs, and primary CTA."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gui.pages.history_page import CollectionHistoryEntry, build_collection_history_runs
from gui.theme import (
    ThemeMode,
    format_pill_stylesheet,
    make_google_g_pixmap,
    make_kpi_badge_pixmap,
    make_shopee_bag_pixmap,
)
from services.collector_service import CollectorService
from services.google_service import GoogleService
from services.session_service import SessionService


class MetricCard(QFrame):
    """Compact horizontal KPI card with rounded icon badge and bold metric count."""

    def __init__(
        self,
        title: str,
        icon_kind: str = "total",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self.setMinimumHeight(92)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(14)

        self.icon_label = QLabel()
        self.icon_label.setFixedSize(44, 44)
        self.icon_label.setPixmap(make_kpi_badge_pixmap(icon_kind, 44))
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)

        self.title_label = QLabel(title)
        self.title_label.setProperty("role", "cardLabel")

        self.value_label = QLabel("0")
        self.value_label.setProperty("role", "kpiValue")

        self.sub_label = QLabel("")
        self.sub_label.setProperty("role", "kpiSubtext")
        self.sub_label.setVisible(False)

        text_col.addWidget(self.title_label)
        text_col.addWidget(self.value_label)
        layout.addWidget(self.icon_label, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(text_col, stretch=1)

    def set_metric(self, value_text: str, sub_text: str = "") -> None:
        self.value_label.setText(value_text)
        self.sub_label.setText(sub_text)


class ServiceStatusCard(QFrame):
    """Clean connection card for Shopee Affiliate or Google (Drive & Sheets)."""

    action_clicked = Signal()

    def __init__(
        self,
        title: str,
        button_label: str,
        brand_pixmap: QPixmap,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self.setMinimumHeight(96)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)

        self.brand_icon = QLabel()
        self.brand_icon.setFixedSize(44, 44)
        self.brand_icon.setPixmap(brand_pixmap)
        self.brand_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

        mid_col = QVBoxLayout()
        mid_col.setSpacing(6)
        self.title_label = QLabel(title)
        self.title_label.setProperty("role", "sectionTitle")

        badge_row = QHBoxLayout()
        badge_row.setContentsMargins(0, 0, 0, 0)
        badge_row.setSpacing(8)
        self.badge_label = QLabel("Memeriksa...")
        self.badge_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_label = QLabel("")
        self.detail_label.setProperty("role", "mutedText")
        self.detail_label.setVisible(False)
        badge_row.addWidget(self.badge_label)
        badge_row.addStretch(1)

        mid_col.addWidget(self.title_label)
        mid_col.addLayout(badge_row)

        self.action_btn = QPushButton(button_label)
        self.action_btn.setProperty("variant", "secondary")
        self.action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action_btn.clicked.connect(self.action_clicked.emit)

        layout.addWidget(self.brand_icon, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(mid_col, stretch=1)
        layout.addWidget(self.action_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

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
        self.setToolTip(detail_text)


class _RecentActivityRow(QFrame):
    """Single compact collection activity item inside 'Aktivitas Terakhir'."""

    def __init__(
        self,
        entry: CollectionHistoryEntry,
        theme_mode: ThemeMode,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("cardAlt", True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(12)

        icon_lbl = QLabel()
        icon_lbl.setFixedSize(36, 36)
        icon_lbl.setPixmap(make_kpi_badge_pixmap("search", 36))
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        info_col = QVBoxLayout()
        info_col.setSpacing(3)
        kw_lbl = QLabel(entry.keyword)
        kw_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")

        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 0)
        sub_row.setSpacing(6)
        cnt_lbl = QLabel(f"{entry.total_products} produk  •")
        cnt_lbl.setProperty("role", "mutedText")
        status_lbl = QLabel(entry.status_label)
        status_lbl.setStyleSheet(format_pill_stylesheet(entry.status_variant, theme_mode))
        sub_row.addWidget(cnt_lbl)
        sub_row.addWidget(status_lbl)
        sub_row.addStretch(1)

        info_col.addWidget(kw_lbl)
        info_col.addLayout(sub_row)

        time_lbl = QLabel(entry.formatted_time)
        time_lbl.setProperty("role", "mutedText")
        time_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        layout.addWidget(icon_lbl, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(info_col, stretch=1)
        layout.addWidget(time_lbl, alignment=Qt.AlignmentFlag.AlignVCenter)


class DashboardPage(QWidget):
    """Minimalist home dashboard powered strictly by real SQLite & service states."""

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
        self._recent_entries: list[CollectionHistoryEntry] = []

        self._build_ui()
        self.refresh_dashboard()

    @property
    def recent_entries(self) -> list[CollectionHistoryEntry]:
        return list(self._recent_entries)

    def _build_ui(self) -> None:
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer_layout.addWidget(scroll)

        container = QWidget()
        container.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        scroll.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(24, 20, 24, 24)
        root.setSpacing(16)

        # 1. Top Row: Shopee Affiliate & Google Connection Cards
        conn_grid = QGridLayout()
        conn_grid.setSpacing(16)
        conn_grid.setColumnStretch(0, 1)
        conn_grid.setColumnStretch(1, 1)

        self.shopee_status_card = ServiceStatusCard(
            title="Shopee Affiliate",
            button_label="Login / Kelola ↗",
            brand_pixmap=make_shopee_bag_pixmap(44),
        )
        self.shopee_status_card.action_clicked.connect(
            lambda: self.navigate_requested.emit("session")
        )

        self.google_status_card = ServiceStatusCard(
            title="Google (Drive, Sheets & Flow)",
            button_label="Login / Setup ↗",
            brand_pixmap=make_google_g_pixmap(44),
        )
        self.google_status_card.action_clicked.connect(
            lambda: self.navigate_requested.emit("google")
        )

        conn_grid.addWidget(self.shopee_status_card, 0, 0)
        conn_grid.addWidget(self.google_status_card, 0, 1)
        root.addLayout(conn_grid)

        # 2. Middle Row: 4 Concise KPI Cards (Total Produk, Berhasil, Proses, Gagal)
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(16)
        for col in range(4):
            kpi_grid.setColumnStretch(col, 1)

        self.total_products_card = MetricCard("Total Produk", icon_kind="total")
        self.with_link_card = MetricCard("Berhasil", icon_kind="success")
        self.success_products_card = self.with_link_card
        self.process_products_card = MetricCard("Proses", icon_kind="process")
        self.failed_products_card = MetricCard("Gagal", icon_kind="failed")
        # Kept updated silently for non-UI callers
        self.pending_sync_card = MetricCard("Pending Sync", icon_kind="process")
        self.pending_sync_card.setVisible(False)

        kpi_grid.addWidget(self.total_products_card, 0, 0)
        kpi_grid.addWidget(self.with_link_card, 0, 1)
        kpi_grid.addWidget(self.process_products_card, 0, 2)
        kpi_grid.addWidget(self.failed_products_card, 0, 3)
        root.addLayout(kpi_grid)

        # 3. Bottom Row: Aktivitas Terakhir (Left) + Mulai Collect Produk Hero CTA (Right)
        bottom_grid = QGridLayout()
        bottom_grid.setSpacing(16)
        bottom_grid.setColumnStretch(0, 6)
        bottom_grid.setColumnStretch(1, 5)

        # --- Left: Aktivitas Terakhir ---
        recent_card = QFrame()
        recent_card.setProperty("card", True)
        recent_card.setMinimumHeight(210)
        recent_layout = QVBoxLayout(recent_card)
        recent_layout.setContentsMargins(20, 18, 20, 16)
        recent_layout.setSpacing(12)

        recent_head = QHBoxLayout()
        recent_title = QLabel("Aktivitas Terakhir")
        recent_title.setProperty("role", "sectionTitle")
        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setProperty("variant", "secondary")
        self.refresh_btn.setToolTip("Muat ulang ringkasan dashboard")
        self.refresh_btn.setFixedWidth(36)
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.clicked.connect(self.refresh_dashboard)
        recent_head.addWidget(recent_title)
        recent_head.addStretch(1)
        recent_head.addWidget(self.refresh_btn)
        recent_layout.addLayout(recent_head)

        self.empty_activity_label = QLabel(
            "Belum ada aktivitas pengumpulan produk.\nKlik 'Collect Sekarang' di sebelah kanan untuk memulai."
        )
        self.empty_activity_label.setProperty("role", "mutedText")
        self.empty_activity_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_activity_label.setWordWrap(True)
        self.empty_activity_label.setMinimumHeight(88)
        recent_layout.addWidget(self.empty_activity_label)

        self.recent_list_container = QWidget()
        self.recent_list_layout = QVBoxLayout(self.recent_list_container)
        self.recent_list_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_list_layout.setSpacing(8)
        recent_layout.addWidget(self.recent_list_container)
        recent_layout.addStretch(1)

        recent_footer = QHBoxLayout()
        self.view_all_btn = QPushButton("Data Produk")
        self.view_all_btn.setProperty("variant", "ghost")
        self.view_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view_all_btn.clicked.connect(
            lambda: self.navigate_requested.emit("products")
        )

        self.view_history_btn = QPushButton("Lihat Semua Riwayat →")
        self.view_history_btn.setProperty("variant", "ghost")
        self.view_history_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view_history_btn.clicked.connect(
            lambda: self.navigate_requested.emit("history")
        )
        recent_footer.addWidget(self.view_all_btn)
        recent_footer.addStretch(1)
        recent_footer.addWidget(self.view_history_btn)
        recent_layout.addLayout(recent_footer)

        # --- Right: Purple Gradient Hero CTA Card ---
        hero_card = QFrame()
        hero_card.setObjectName("HeroCollectCard")
        hero_card.setMinimumHeight(210)
        hero_layout = QVBoxLayout(hero_card)
        hero_layout.setContentsMargins(24, 22, 24, 22)
        hero_layout.setSpacing(12)

        hero_top = QHBoxLayout()
        hero_top.setSpacing(16)

        cart_badge = QLabel()
        cart_badge.setFixedSize(54, 54)
        cart_badge.setPixmap(make_kpi_badge_pixmap("cart", 54))
        cart_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        hero_text_col = QVBoxLayout()
        hero_text_col.setSpacing(4)
        self.welcome_title = QLabel("Mulai Collect Produk")
        self.welcome_title.setObjectName("HeroCollectTitle")
        self.welcome_sub = QLabel(
            "Cari produk, ambil screenshot, dan buat link affiliate"
        )
        self.welcome_sub.setObjectName("HeroCollectSubtitle")
        self.welcome_sub.setWordWrap(True)
        hero_text_col.addWidget(self.welcome_title)
        hero_text_col.addWidget(self.welcome_sub)

        hero_top.addWidget(cart_badge, alignment=Qt.AlignmentFlag.AlignTop)
        hero_top.addLayout(hero_text_col, stretch=1)
        hero_layout.addLayout(hero_top)
        hero_layout.addStretch(1)

        cta_row = QHBoxLayout()
        cta_row.addStretch(1)
        self.start_collect_btn = QPushButton("→   Collect Sekarang")
        self.start_collect_btn.setObjectName("HeroCollectButton")
        self.start_collect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_collect_btn.setMinimumWidth(220)
        self.start_collect_btn.clicked.connect(
            lambda: self.navigate_requested.emit("collector")
        )
        cta_row.addWidget(self.start_collect_btn)
        cta_row.addStretch(1)
        hero_layout.addLayout(cta_row)

        kantor_row = QHBoxLayout()
        kantor_row.addStretch(1)
        self.open_kantor_ai_btn = QPushButton("🤖  Buka Kantor ↗")
        self.open_kantor_ai_btn.setProperty("variant", "secondary")
        self.open_kantor_ai_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_kantor_ai_btn.setMinimumWidth(220)
        self.open_kantor_ai_btn.setMinimumHeight(40)
        self.open_kantor_ai_btn.clicked.connect(
            lambda: self.navigate_requested.emit("kantor_ai")
        )
        kantor_row.addWidget(self.open_kantor_ai_btn)
        kantor_row.addStretch(1)
        hero_layout.addLayout(kantor_row)
        hero_layout.addStretch(1)

        bottom_grid.addWidget(recent_card, 0, 0)
        bottom_grid.addWidget(hero_card, 0, 1)
        root.addLayout(bottom_grid)
        root.addStretch(1)

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        self.refresh_dashboard()

    def _clear_recent_widgets(self) -> None:
        while self.recent_list_layout.count() > 0:
            item = self.recent_list_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

    def refresh_dashboard(self) -> None:
        """Query real SQLite records and local service statuses to populate dashboard cards."""
        all_products = self._collector_service.list_products()
        total_count = len(all_products)
        with_link_count = sum(
            1
            for p in all_products
            if bool(p.affiliate_link and p.affiliate_link.strip())
            or (p.link_status or "").lower() in ("verified", "manual_verified")
        )
        process_count = sum(
            1
            for p in all_products
            if (p.collection_status or "").lower() == "pending"
            or (p.link_status or "").lower() == "pending"
        )
        failed_count = sum(
            1
            for p in all_products
            if (p.collection_status or "").lower() in ("failed", "error")
            or (
                (p.collection_status or "").lower() == "collected"
                and not bool(p.affiliate_link and p.affiliate_link.strip())
                and (p.link_status or "").lower()
                in ("unavailable", "invalid", "unverified", "failed")
            )
        )

        session_report = self._session_service.get_status(verify_online=False)
        google_report = self._google_service.get_status(verify_live_connections=False)

        self.total_products_card.set_metric(str(total_count))
        self.with_link_card.set_metric(str(with_link_count))
        self.process_products_card.set_metric(str(process_count))
        self.failed_products_card.set_metric(str(failed_count))
        self.pending_sync_card.set_metric(str(google_report.pending_sync_count))

        # 1. Shopee Affiliate Connection Card
        has_local_session = (
            session_report.profile_exists
            if session_report.active_mode == "profile"
            else session_report.storage_state_exists
        )
        auth_low = (session_report.auth_status or "").lower()
        if "authenticated" in auth_low and "unauthenticated" not in auth_low:
            shopee_badge = "✔  Terhubung"
            shopee_variant = "ok"
        elif has_local_session:
            shopee_badge = "●  Sesi Tersimpan"
            shopee_variant = "warn"
        else:
            shopee_badge = "Belum Terhubung"
            shopee_variant = "neutral"

        self.shopee_status_card.update_status(
            badge_text=shopee_badge,
            variant=shopee_variant,
            detail_text=session_report.detail_message,
            theme_mode=self._theme_mode,
        )

        # 2. Google (Drive & Sheets) Connection Card
        g_auth = google_report.auth_status
        g_logged_in = bool(
            g_auth.authenticated
            or (g_auth.token_present and g_auth.refreshable and not (g_auth.expired and not g_auth.refreshable))
        )
        if g_auth.status_label in ("Invalid Token", "Expired / Re-auth Required", "Expired"):
            g_logged_in = False

        if (
            g_logged_in
            and google_report.spreadsheet_configured
            and google_report.drive_folder_configured
        ):
            google_badge = "✔  Terhubung"
            google_variant = "ok"
        elif g_logged_in:
            google_badge = "●  Selesaikan Setup"
            google_variant = "warn"
        elif g_auth.status_label == "Invalid Token" and g_auth.token_present:
            google_badge = "●  Sesi Rusak"
            google_variant = "err"
        elif g_auth.token_present and g_auth.status_label in ("Expired / Re-auth Required", "Expired"):
            google_badge = "●  Sesi Berakhir"
            google_variant = "warn"
        else:
            google_badge = "Belum Terhubung"
            google_variant = "neutral"

        self.google_status_card.update_status(
            badge_text=google_badge,
            variant=google_variant,
            detail_text=g_auth.detail_message,
            theme_mode=self._theme_mode,
        )

        # 3. Recent Collection Runs (up to 3 latest runs)
        runs = build_collection_history_runs(all_products)
        self._recent_entries = runs[:3]
        self._clear_recent_widgets()

        if not self._recent_entries:
            self.empty_activity_label.setVisible(True)
            self.recent_list_container.setVisible(False)
        else:
            self.empty_activity_label.setVisible(False)
            self.recent_list_container.setVisible(True)
            for entry in self._recent_entries:
                row_widget = _RecentActivityRow(entry, self._theme_mode, self.recent_list_container)
                self.recent_list_layout.addWidget(row_widget)
