"""Modern Minimalist MainWindow shell with 5-menu sidebar, status pill, and stacked views."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from gui import APP_TITLE, APP_VERSION
from gui.log_bridge import GuiLogBridgeHandler
from gui.pages.collector_page import CollectorPage
from gui.pages.dashboard_page import DashboardPage
from gui.pages.google_page import GooglePage
from gui.pages.history_page import HistoryPage
from gui.pages.kantor_ai_page import KantorAiPage
from gui.pages.products_page import ProductsPage
from gui.pages.session_page import SessionPage
from gui.pages.settings_page import SettingsPage
from gui.theme import (
    ThemeManager,
    ThemeMode,
    format_pill_stylesheet,
    make_nav_icon,
    make_shopee_bag_pixmap,
)
from services.collector_service import CollectorService
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.kantor_ai_service import KantorAiService
from services.session_service import SessionService


@dataclass(frozen=True)
class NavPageSpec:
    """Metadata describing a primary or embedded navigation page."""

    key: str
    nav_label: str
    header_title: str
    header_subtitle: str
    in_sidebar: bool = True


NAV_PAGES: tuple[NavPageSpec, ...] = (
    NavPageSpec(
        key="dashboard",
        nav_label="Dashboard",
        header_title="Dashboard",
        header_subtitle="Ringkasan dan akses cepat pengumpulan produk Shopee Affiliate",
        in_sidebar=True,
    ),
    NavPageSpec(
        key="collector",
        nav_label="Collect Produk",
        header_title="Collect Produk",
        header_subtitle="Kumpulkan produk dari Shopee Affiliate",
        in_sidebar=True,
    ),
    NavPageSpec(
        key="products",
        nav_label="Data Produk",
        header_title="Data Produk",
        header_subtitle="Daftar produk hasil pengumpulan",
        in_sidebar=True,
    ),
    NavPageSpec(
        key="history",
        nav_label="Riwayat",
        header_title="Riwayat",
        header_subtitle="Riwayat aktivitas pengumpulan produk",
        in_sidebar=True,
    ),
    NavPageSpec(
        key="settings",
        nav_label="Pengaturan",
        header_title="Pengaturan",
        header_subtitle="Pengaturan utama aplikasi",
        in_sidebar=True,
    ),
)

SUB_PAGES: tuple[NavPageSpec, ...] = (
    NavPageSpec(
        key="session",
        nav_label="Koneksi Shopee",
        header_title="Koneksi Shopee Affiliate",
        header_subtitle="Login ke akun Shopee Affiliate melalui browser tanpa konfigurasi manual",
        in_sidebar=False,
    ),
    NavPageSpec(
        key="google",
        nav_label="Integrasi Google",
        header_title="Integrasi Google (Drive & Sheets)",
        header_subtitle="Hubungkan akun Google untuk penyimpanan otomatis ke Drive dan Spreadsheet",
        in_sidebar=False,
    ),
    NavPageSpec(
        key="kantor_ai",
        nav_label="Kantor AI",
        header_title="Kantor AI (Raka, Sasa & 3D)",
        header_subtitle="Otomatisasi analisis produk, script UGC, dan Dashboard Kantor 3D",
        in_sidebar=False,
    ),
)


class MainWindow(QMainWindow):
    """Primary Windows Desktop GUI shell for Shopee Affiliate Product Collector."""

    def __init__(
        self,
        config_service: ConfigService,
        session_service: SessionService,
        google_service: GoogleService,
        collector_service: CollectorService,
        theme_manager: ThemeManager | None = None,
        log_bridge: GuiLogBridgeHandler | None = None,
        kantor_service: KantorAiService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config_service = config_service
        self.session_service = session_service
        self.google_service = google_service
        self.collector_service = collector_service
        self.kantor_service = kantor_service or KantorAiService(
            config_service=config_service,
            google_service=google_service,
            logger=google_service._logger,
        )
        self.theme_manager = theme_manager or ThemeManager("dark")
        self.log_bridge = log_bridge

        all_specs = (*NAV_PAGES, *SUB_PAGES)
        self._page_specs: dict[str, NavPageSpec] = {spec.key: spec for spec in all_specs}
        self._page_indices: dict[str, int] = {}
        self._nav_buttons: dict[str, QPushButton] = {}
        self._current_page_key: str = "dashboard"
        self._runtime_state_text: str = "Ready"
        self._runtime_state_variant: str = "ok"

        self.setWindowTitle("Shopee Product Collector" if APP_TITLE else "Shopee Product Collector")
        self.setWindowIcon(QIcon(make_shopee_bag_pixmap(32)))
        self.setMinimumSize(1060, 680)
        self.resize(1280, 800)

        self._build_shell()
        self.refresh_header_statuses()
        self.navigate_to("dashboard")

    @property
    def current_page_key(self) -> str:
        return self._current_page_key

    def _build_shell(self) -> None:
        root = QWidget(self)
        root.setObjectName("RootContainer")
        self.setCentralWidget(root)

        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. Minimalist Left Sidebar (5 items matching reference sketch)
        sidebar = QFrame(root)
        sidebar.setObjectName("SidebarFrame")
        sidebar.setFixedWidth(232)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(16, 22, 16, 18)
        sidebar_layout.setSpacing(6)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(12)
        brand_icon_lbl = QLabel()
        brand_icon_lbl.setFixedSize(42, 42)
        brand_icon_lbl.setPixmap(make_shopee_bag_pixmap(42))
        brand_icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        brand_text_col = QVBoxLayout()
        brand_text_col.setSpacing(1)
        brand_title = QLabel("Shopee Product\nCollector")
        brand_title.setObjectName("BrandTitle")
        brand_sub = QLabel("Affiliate Tool")
        brand_sub.setObjectName("BrandSubtitle")
        brand_text_col.addWidget(brand_title)
        brand_text_col.addWidget(brand_sub)

        brand_row.addWidget(brand_icon_lbl)
        brand_row.addLayout(brand_text_col, stretch=1)
        sidebar_layout.addLayout(brand_row)
        sidebar_layout.addSpacing(22)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)

        for spec in NAV_PAGES:
            btn = QPushButton(f"  {spec.nav_label}")
            btn.setProperty("navItem", True)
            btn.setCheckable(True)
            btn.setIconSize(QSize(18, 18))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=spec.key: self.navigate_to(k))
            self._nav_group.addButton(btn)
            self._nav_buttons[spec.key] = btn
            sidebar_layout.addWidget(btn)

        sidebar_layout.addStretch(1)

        self.kantor_ai_btn = QPushButton("🤖  Kantor AI ↗")
        self.kantor_ai_btn.setObjectName("ThemeSwitchButton")
        self.kantor_ai_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.kantor_ai_btn.clicked.connect(lambda: self.navigate_to("kantor_ai"))
        sidebar_layout.addWidget(self.kantor_ai_btn)
        sidebar_layout.addSpacing(6)

        self.theme_btn = QPushButton("Light Mode")
        self.theme_btn.setObjectName("ThemeSwitchButton")
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_btn.clicked.connect(self.toggle_theme)
        sidebar_layout.addWidget(self.theme_btn)
        sidebar_layout.addSpacing(8)

        version_row = QHBoxLayout()
        version_lbl = QLabel(f"v{APP_VERSION}")
        version_lbl.setObjectName("SidebarVersionBadge")
        version_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        version_row.addWidget(version_lbl)
        version_row.addStretch(1)
        sidebar_layout.addLayout(version_row)

        root_layout.addWidget(sidebar)

        # 2. Right Content Area (Isolated Test Banner + Clean Header + Stacked Pages)
        right_panel = QWidget(root)
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        is_isolated_test = bool(getattr(self.config_service, "is_test_mode", False))
        self.test_mode_banner = QFrame(right_panel)
        self.test_mode_banner.setObjectName("IsolatedTestModeBanner")
        banner_layout = QHBoxLayout(self.test_mode_banner)
        banner_layout.setContentsMargins(28, 8, 28, 8)
        banner_layout.setSpacing(8)
        self.test_mode_banner_label = QLabel(
            f"[ISOLATED TEST MODE]  Data terpisah di: {self.config_service.user_data_dir}  •  Data production tidak disentuh"
        )
        self.test_mode_banner_label.setWordWrap(True)
        banner_layout.addWidget(self.test_mode_banner_label, stretch=1)
        self.test_mode_banner.setVisible(is_isolated_test)
        self._style_test_mode_banner(self.theme_manager.mode)
        right_layout.addWidget(self.test_mode_banner)

        header_bar = QFrame(right_panel)
        header_bar.setObjectName("HeaderBar")
        header_bar.setMinimumHeight(78)
        header_layout = QHBoxLayout(header_bar)
        header_layout.setContentsMargins(28, 18, 28, 14)
        header_layout.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        self.header_title_label = QLabel("Dashboard")
        self.header_title_label.setObjectName("HeaderPageTitle")
        self.header_subtitle_label = QLabel("")
        self.header_subtitle_label.setObjectName("HeaderPageSubtitle")
        title_col.addWidget(self.header_title_label)
        title_col.addWidget(self.header_subtitle_label)

        self.runtime_pill = QLabel("● Ready")
        # Kept updated silently (hidden) so header stays minimalist like the sketch
        self.shopee_pill = QLabel("Shopee: -")
        self.shopee_pill.setVisible(False)
        self.google_pill = QLabel("Google: -")
        self.google_pill.setVisible(False)

        header_layout.addLayout(title_col, stretch=1)
        header_layout.addWidget(self.runtime_pill, alignment=Qt.AlignmentFlag.AlignVCenter)
        right_layout.addWidget(header_bar)

        self.page_stack = QStackedWidget(right_panel)
        right_layout.addWidget(self.page_stack, stretch=1)

        # Instantiate Primary Pages + Embedded Connection Views
        self.dashboard_page = DashboardPage(
            collector_service=self.collector_service,
            session_service=self.session_service,
            google_service=self.google_service,
            theme_mode=self.theme_manager.mode,
            parent=self.page_stack,
        )
        self.dashboard_page.navigate_requested.connect(self.navigate_to)

        self.collector_page = CollectorPage(
            config_service=self.config_service,
            collector_service=self.collector_service,
            log_bridge=self.log_bridge,
            theme_mode=self.theme_manager.mode,
            parent=self.page_stack,
        )
        self.collector_page.runtime_activity_changed.connect(self.set_runtime_activity)
        self.collector_page.collection_data_updated.connect(self._on_collection_data_updated)
        if hasattr(self.collector_page, "navigate_requested"):
            self.collector_page.navigate_requested.connect(self.navigate_to)

        self.products_page = ProductsPage(
            collector_service=self.collector_service,
            theme_mode=self.theme_manager.mode,
            parent=self.page_stack,
        )
        self.products_page.navigate_requested.connect(self.navigate_to)

        self.history_page = HistoryPage(
            collector_service=self.collector_service,
            theme_mode=self.theme_manager.mode,
            parent=self.page_stack,
        )
        self.history_page.navigate_requested.connect(self.navigate_to)
        self.history_page.keyword_selected.connect(self._on_history_keyword_selected)

        self.session_page = SessionPage(
            session_service=self.session_service,
            theme_mode=self.theme_manager.mode,
            collector_busy_fn=lambda: self.collector_page.is_collecting,
            parent=self.page_stack,
        )
        self.session_page.session_changed.connect(self._on_session_changed)
        if hasattr(self.session_page, "navigate_requested"):
            self.session_page.navigate_requested.connect(self.navigate_to)
        self.collector_page.set_session_busy_guard(lambda: self.session_page.is_busy)

        self.google_page = GooglePage(
            google_service=self.google_service,
            theme_mode=self.theme_manager.mode,
            collector_busy_fn=lambda: self.collector_page.is_collecting,
            parent=self.page_stack,
        )
        self.google_page.google_changed.connect(self._on_google_changed)
        if hasattr(self.google_page, "navigate_requested"):
            self.google_page.navigate_requested.connect(self.navigate_to)

        self.settings_page = SettingsPage(
            config_service=self.config_service,
            session_service=self.session_service,
            google_service=self.google_service,
            theme_mode=self.theme_manager.mode,
            collector_busy_fn=lambda: self.collector_page.is_collecting,
            parent=self.page_stack,
        )
        self.settings_page.navigate_requested.connect(self.navigate_to)
        self.settings_page.theme_change_requested.connect(
            lambda mode: self.apply_theme_mode(mode, persist=False)  # type: ignore[arg-type]
        )
        self.settings_page.settings_saved.connect(self._on_settings_saved)

        self.kantor_ai_page = KantorAiPage(
            config_service=self.config_service,
            google_service=self.google_service,
            kantor_service=self.kantor_service,
            theme_mode=self.theme_manager.mode,
            parent=self.page_stack,
        )
        self.kantor_ai_page.navigate_requested.connect(self.navigate_to)

        initial_pages: dict[str, QWidget] = {
            "dashboard": self.dashboard_page,
            "collector": self.collector_page,
            "products": self.products_page,
            "history": self.history_page,
            "settings": self.settings_page,
            "session": self.session_page,
            "google": self.google_page,
            "kantor_ai": self.kantor_ai_page,
        }

        for key, widget in initial_pages.items():
            idx = self.page_stack.addWidget(widget)
            self._page_indices[key] = idx

        root_layout.addWidget(right_panel, stretch=1)
        self._refresh_nav_icons()
        self._update_theme_button_label()

    def _refresh_nav_icons(self) -> None:
        for key, btn in self._nav_buttons.items():
            color = "#FFFFFF" if btn.isChecked() else "#9BA3B8"
            btn.setIcon(make_nav_icon(key, color_hex=color, size=18))

    def _on_history_keyword_selected(self, keyword: str) -> None:
        self.navigate_to("products")
        if hasattr(self.products_page, "filter_by_keyword"):
            self.products_page.filter_by_keyword(keyword)
        else:
            self.products_page.search_input.setText(keyword)
            self.products_page.apply_filters_now()

    def _on_collection_data_updated(self) -> None:
        self.dashboard_page.refresh_dashboard()
        self.products_page.refresh_products()
        self.history_page.refresh_history()
        self.google_page.refresh_status()
        self.refresh_header_statuses()
        self.kantor_ai_page.start_agents_if_idle()

    def _on_session_changed(self) -> None:
        self.dashboard_page.refresh_dashboard()
        self.collector_page.refresh_session_state()
        self.refresh_header_statuses()

    def _on_google_changed(self) -> None:
        self.dashboard_page.refresh_dashboard()
        self.kantor_ai_page.refresh_state()
        self.refresh_header_statuses()

    def _on_settings_saved(self) -> None:
        self.dashboard_page.refresh_dashboard()
        self.collector_page.refresh_session_state()
        self.session_page.refresh_status()
        self.google_page.refresh_status()
        self.kantor_ai_page.refresh_state()
        self.refresh_header_statuses()

    def set_page_widget(self, page_key: str, widget: QWidget) -> None:
        """Replace a stacked page widget cleanly while keeping its navigation index stable."""
        if page_key not in self._page_indices:
            raise KeyError(f"Page key tidak dikenal: '{page_key}'")
        idx = self._page_indices[page_key]
        old_widget = self.page_stack.widget(idx)
        self.page_stack.removeWidget(old_widget)
        old_widget.deleteLater()
        self.page_stack.insertWidget(idx, widget)
        if self._current_page_key == page_key:
            self.page_stack.setCurrentIndex(idx)

    def navigate_to(self, page_key: str) -> None:
        """Switch active page in QStackedWidget and synchronize sidebar & header."""
        if page_key not in self._page_indices:
            raise KeyError(f"Halaman navigasi tidak ditemukan: '{page_key}'")

        self._current_page_key = page_key
        self.page_stack.setCurrentIndex(self._page_indices[page_key])

        if page_key in self._nav_buttons:
            nav_btn = self._nav_buttons[page_key]
            if not nav_btn.isChecked():
                nav_btn.setChecked(True)
        else:
            # Sub-pages ('session', 'google') belong to Dashboard context
            dash_btn = self._nav_buttons.get("dashboard")
            if dash_btn is not None and not dash_btn.isChecked():
                dash_btn.setChecked(True)
        self._refresh_nav_icons()

        spec = self._page_specs[page_key]
        self.header_title_label.setText(spec.header_title)
        self.header_subtitle_label.setText(spec.header_subtitle)

        if page_key == "dashboard":
            self.dashboard_page.refresh_dashboard()
        elif page_key == "products":
            self.products_page.refresh_products()
        elif page_key == "history":
            self.history_page.refresh_history()
        elif page_key == "collector":
            self.collector_page.refresh_session_state()
        elif page_key == "session":
            self.session_page.refresh_status()
        elif page_key == "google":
            self.google_page.refresh_status()
        elif page_key == "settings":
            self.settings_page.refresh_from_services()
        self.refresh_header_statuses()

    def set_runtime_activity(self, label: str, variant: str = "neutral") -> None:
        """Update single minimalist status pill in the top-right header."""
        normalized = (label or "").strip()
        if normalized.lower() in ("idle", "ready", ""):
            display_label = "Ready"
            eff_variant = "ok"
        else:
            display_label = normalized
            eff_variant = variant

        self._runtime_state_text = display_label
        self._runtime_state_variant = eff_variant
        self.runtime_pill.setText(f"● {display_label}")
        self.runtime_pill.setStyleSheet(
            format_pill_stylesheet(eff_variant, self.theme_manager.mode)
        )

    def refresh_header_statuses(self) -> None:
        """Refresh runtime status pill (and silent service states) from actual services."""
        mode = self.theme_manager.mode
        self.set_runtime_activity(self._runtime_state_text, self._runtime_state_variant)

        s_rep = self.session_service.get_status(verify_online=False)
        has_sess = (
            s_rep.profile_exists
            if s_rep.active_mode == "profile"
            else s_rep.storage_state_exists
        )
        if "authenticated" in s_rep.auth_status.lower() and "unauthenticated" not in s_rep.auth_status.lower():
            s_variant = "ok"
            s_label = "Shopee: Terhubung"
        elif has_sess:
            s_variant = "warn"
            s_label = "Shopee: Sesi Tersimpan"
        else:
            s_variant = "err"
            s_label = "Shopee: Belum Login"
        self.shopee_pill.setText(s_label)
        self.shopee_pill.setStyleSheet(format_pill_stylesheet(s_variant, mode))

        g_rep = self.google_service.get_status(verify_live_connections=False)
        g_auth = g_rep.auth_status
        if g_auth.authenticated and g_rep.spreadsheet_configured and g_rep.drive_folder_configured:
            g_variant = "ok"
            g_label = "Google: Terhubung"
        elif g_auth.token_present or g_rep.auth_status.credentials_file_valid:
            g_variant = "warn"
            g_label = f"Google: {g_auth.status_label}"
        else:
            g_variant = "neutral"
            g_label = "Google: Belum Terhubung"
        self.google_pill.setText(g_label)
        self.google_pill.setStyleSheet(format_pill_stylesheet(g_variant, mode))

    def _style_test_mode_banner(self, mode: ThemeMode) -> None:
        if mode == "light":
            self.test_mode_banner.setStyleSheet(
                "#IsolatedTestModeBanner { background-color: #FEF3C7; border-bottom: 1px solid #F59E0B; }"
            )
            self.test_mode_banner_label.setStyleSheet(
                "color: #92400E; font-size: 12px; font-weight: 700; background: transparent;"
            )
        else:
            self.test_mode_banner.setStyleSheet(
                "#IsolatedTestModeBanner { background-color: #451A03; border-bottom: 1px solid #D97706; }"
            )
            self.test_mode_banner_label.setStyleSheet(
                "color: #FCD34D; font-size: 12px; font-weight: 700; background: transparent;"
            )

    def _update_theme_button_label(self) -> None:
        if self.theme_manager.mode == "dark":
            self.theme_btn.setText("☀  Light Mode")
        else:
            self.theme_btn.setText("🌙  Dark Mode")

    def apply_theme_mode(
        self, new_mode: ThemeMode, persist: bool = True
    ) -> ThemeMode:
        """Apply Dark or Light theme consistently across all pages and optionally persist it."""
        app = QApplication.instance()
        target = app if isinstance(app, QApplication) else self
        self.theme_manager.apply(target, new_mode)
        self._style_test_mode_banner(new_mode)
        self._update_theme_button_label()
        self._refresh_nav_icons()
        self.dashboard_page.set_theme_mode(new_mode)
        self.collector_page.set_theme_mode(new_mode)
        self.products_page.set_theme_mode(new_mode)
        self.history_page.set_theme_mode(new_mode)
        self.session_page.set_theme_mode(new_mode)
        self.google_page.set_theme_mode(new_mode)
        self.kantor_ai_page.set_theme_mode(new_mode)
        self.settings_page.set_theme_mode(new_mode)
        self.settings_page.sync_theme_selection(new_mode)
        self.refresh_header_statuses()

        if persist:
            try:
                self.config_service.update_settings(theme_mode=new_mode)
            except OSError:
                pass
        return new_mode

    def toggle_theme(self) -> None:
        """Switch between Dark Mode and Light Mode across the entire application."""
        next_mode: ThemeMode = "light" if self.theme_manager.mode == "dark" else "dark"
        self.apply_theme_mode(next_mode, persist=True)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Ensure background QThread workers stop cleanly before destroying MainWindow."""
        self.collector_page.shutdown_worker_safely(wait_ms=3000)
        self.session_page.shutdown_worker_safely()
        self.google_page.shutdown_worker_safely()
        self.kantor_ai_page.shutdown_worker_safely()
        self.settings_page.shutdown_worker_safely()
        super().closeEvent(event)
