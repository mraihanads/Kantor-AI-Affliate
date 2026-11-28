"""MainWindow shell with left sidebar navigation, live status header, and stacked pages."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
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
from gui.pages.products_page import ProductsPage
from gui.pages.session_page import SessionPage
from gui.pages.settings_page import SettingsPage
from gui.theme import ThemeManager, ThemeMode, format_pill_stylesheet
from services.collector_service import CollectorService
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.session_service import SessionService


@dataclass(frozen=True)
class NavPageSpec:
    """Metadata describing a sidebar navigation page."""

    key: str
    nav_label: str
    header_title: str
    header_subtitle: str


NAV_PAGES: tuple[NavPageSpec, ...] = (
    NavPageSpec(
        key="dashboard",
        nav_label="Dashboard",
        header_title="Dashboard",
        header_subtitle="Ringkasan metrik koleksi produk, status sesi, dan sinkronisasi Google",
    ),
    NavPageSpec(
        key="collector",
        nav_label="Product Collector",
        header_title="Product Collector",
        header_subtitle="Cari penawaran Shopee Affiliate, tinjau screenshot, dan ambil short link",
    ),
    NavPageSpec(
        key="products",
        nav_label="Products & History",
        header_title="Products & History",
        header_subtitle="Riwayat produk terkumpul, preview screenshot, dan status sinkronisasi",
    ),
    NavPageSpec(
        key="session",
        nav_label="Shopee Session",
        header_title="Shopee Session",
        header_subtitle="Kelola profil browser terisolasi dan autentikasi Shopee Affiliate",
    ),
    NavPageSpec(
        key="google",
        nav_label="Google Integration",
        header_title="Google Integration",
        header_subtitle="Konfigurasi Google OAuth 2.0, Drive Folder, Spreadsheet, dan Retry Sync",
    ),
    NavPageSpec(
        key="settings",
        nav_label="Settings",
        header_title="Settings",
        header_subtitle="Pengaturan browser channel, mode headless, direktori data, dan live log",
    ),
)


class _PendingStagePage(QWidget):
    """Clean container placeholder for pages scheduled in Kelompok 4-7."""

    def __init__(self, title: str, stage_note: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)

        card = QFrame()
        card.setProperty("card", True)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(28, 28, 28, 28)
        card_layout.setSpacing(8)

        heading = QLabel(title)
        heading.setProperty("role", "sectionTitle")
        desc = QLabel(stage_note)
        desc.setProperty("role", "mutedText")
        desc.setWordWrap(True)

        card_layout.addWidget(heading)
        card_layout.addWidget(desc)
        card_layout.addStretch(1)
        outer.addWidget(card, stretch=1)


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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config_service = config_service
        self.session_service = session_service
        self.google_service = google_service
        self.collector_service = collector_service
        self.theme_manager = theme_manager or ThemeManager("dark")
        self.log_bridge = log_bridge

        self._page_specs: dict[str, NavPageSpec] = {spec.key: spec for spec in NAV_PAGES}
        self._page_indices: dict[str, int] = {}
        self._nav_buttons: dict[str, QPushButton] = {}
        self._current_page_key: str = "dashboard"
        self._runtime_state_text: str = "Idle"
        self._runtime_state_variant: str = "neutral"

        self.setWindowTitle(APP_TITLE)
        self.setMinimumSize(1060, 680)
        self.resize(1280, 820)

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

        # 1. Left Sidebar
        sidebar = QFrame(root)
        sidebar.setObjectName("SidebarFrame")
        sidebar.setFixedWidth(244)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(16, 20, 16, 18)
        sidebar_layout.setSpacing(6)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        brand_badge = QLabel("SA")
        brand_badge.setObjectName("BrandBadge")
        brand_badge.setFixedSize(36, 36)
        brand_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        brand_text_col = QVBoxLayout()
        brand_text_col.setSpacing(1)
        brand_title = QLabel("Shopee Collector")
        brand_title.setObjectName("BrandTitle")
        brand_sub = QLabel("Affiliate Desktop Suite")
        brand_sub.setObjectName("BrandSubtitle")
        brand_text_col.addWidget(brand_title)
        brand_text_col.addWidget(brand_sub)

        brand_row.addWidget(brand_badge)
        brand_row.addLayout(brand_text_col, stretch=1)
        sidebar_layout.addLayout(brand_row)
        sidebar_layout.addSpacing(18)

        nav_caption = QLabel("MENU UTAMA")
        nav_caption.setObjectName("SidebarSectionLabel")
        sidebar_layout.addWidget(nav_caption)
        sidebar_layout.addSpacing(4)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)

        for spec in NAV_PAGES:
            btn = QPushButton(spec.nav_label)
            btn.setProperty("navItem", True)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=spec.key: self.navigate_to(k))
            self._nav_group.addButton(btn)
            self._nav_buttons[spec.key] = btn
            sidebar_layout.addWidget(btn)

        sidebar_layout.addStretch(1)

        self.theme_btn = QPushButton("Light Mode")
        self.theme_btn.setObjectName("ThemeSwitchButton")
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_btn.clicked.connect(self.toggle_theme)
        sidebar_layout.addWidget(self.theme_btn)
        sidebar_layout.addSpacing(6)

        footer_lbl = QLabel(f"Version {APP_VERSION}  •  Windows Desktop")
        footer_lbl.setObjectName("SidebarFooterLabel")
        footer_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sidebar_layout.addWidget(footer_lbl)

        root_layout.addWidget(sidebar)

        # 2. Right Content Area (Header + Stacked Pages)
        right_panel = QWidget(root)
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        header_bar = QFrame(right_panel)
        header_bar.setObjectName("HeaderBar")
        header_bar.setMinimumHeight(74)
        header_layout = QHBoxLayout(header_bar)
        header_layout.setContentsMargins(24, 14, 24, 14)
        header_layout.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.header_title_label = QLabel("Dashboard")
        self.header_title_label.setObjectName("HeaderPageTitle")
        self.header_subtitle_label = QLabel("")
        self.header_subtitle_label.setObjectName("HeaderPageSubtitle")
        title_col.addWidget(self.header_title_label)
        title_col.addWidget(self.header_subtitle_label)

        self.runtime_pill = QLabel("Activity: Idle")
        self.shopee_pill = QLabel("Shopee: -")
        self.google_pill = QLabel("Google: -")

        header_layout.addLayout(title_col, stretch=1)
        header_layout.addWidget(self.runtime_pill)
        header_layout.addWidget(self.shopee_pill)
        header_layout.addWidget(self.google_pill)
        right_layout.addWidget(header_bar)

        self.page_stack = QStackedWidget(right_panel)
        right_layout.addWidget(self.page_stack, stretch=1)

        # Instantiate Dashboard (Kelompok 1) & CollectorPage (Kelompok 2)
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
        self.collector_page.collection_data_updated.connect(
            self._on_collection_data_updated
        )

        self.products_page = ProductsPage(
            collector_service=self.collector_service,
            theme_mode=self.theme_manager.mode,
            parent=self.page_stack,
        )
        self.products_page.navigate_requested.connect(self.navigate_to)

        self.session_page = SessionPage(
            session_service=self.session_service,
            theme_mode=self.theme_manager.mode,
            collector_busy_fn=lambda: self.collector_page.is_collecting,
            parent=self.page_stack,
        )
        self.session_page.session_changed.connect(self._on_session_changed)
        self.collector_page.set_session_busy_guard(lambda: self.session_page.is_busy)

        self.google_page = GooglePage(
            google_service=self.google_service,
            theme_mode=self.theme_manager.mode,
            collector_busy_fn=lambda: self.collector_page.is_collecting,
            parent=self.page_stack,
        )
        self.google_page.google_changed.connect(self._on_google_changed)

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

        initial_pages: dict[str, QWidget] = {
            "dashboard": self.dashboard_page,
            "collector": self.collector_page,
            "products": self.products_page,
            "session": self.session_page,
            "google": self.google_page,
            "settings": self.settings_page,
        }

        for spec in NAV_PAGES:
            idx = self.page_stack.addWidget(initial_pages[spec.key])
            self._page_indices[spec.key] = idx

        root_layout.addWidget(right_panel, stretch=1)
        self._update_theme_button_label()

    def _on_collection_data_updated(self) -> None:
        self.dashboard_page.refresh_dashboard()
        self.products_page.refresh_products()
        self.google_page.refresh_status()
        self.refresh_header_statuses()

    def _on_session_changed(self) -> None:
        self.dashboard_page.refresh_dashboard()
        self.collector_page.refresh_session_state()
        self.refresh_header_statuses()

    def _on_google_changed(self) -> None:
        self.dashboard_page.refresh_dashboard()
        self.refresh_header_statuses()

    def _on_settings_saved(self) -> None:
        self.dashboard_page.refresh_dashboard()
        self.collector_page.refresh_session_state()
        self.session_page.refresh_status()
        self.google_page.refresh_status()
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

        nav_btn = self._nav_buttons[page_key]
        if not nav_btn.isChecked():
            nav_btn.setChecked(True)

        spec = self._page_specs[page_key]
        self.header_title_label.setText(spec.header_title)
        self.header_subtitle_label.setText(spec.header_subtitle)

        if page_key == "dashboard":
            self.dashboard_page.refresh_dashboard()
        elif page_key == "products":
            self.products_page.refresh_products()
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
        """Update live operational status pill in the top header."""
        self._runtime_state_text = label
        self._runtime_state_variant = variant
        self.runtime_pill.setText(f"Activity: {label}")
        self.runtime_pill.setStyleSheet(
            format_pill_stylesheet(variant, self.theme_manager.mode)
        )

    def refresh_header_statuses(self) -> None:
        """Refresh Shopee, Google, and runtime status pills in the header from actual services."""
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
            s_label = "Shopee: Authenticated"
        elif has_sess:
            s_variant = "warn"
            s_label = "Shopee: Session Saved"
        else:
            s_variant = "err"
            s_label = "Shopee: Not Configured"
        self.shopee_pill.setText(s_label)
        self.shopee_pill.setStyleSheet(format_pill_stylesheet(s_variant, mode))

        g_rep = self.google_service.get_status(verify_live_connections=False)
        g_auth = g_rep.auth_status
        if g_auth.authenticated and g_rep.spreadsheet_configured and g_rep.drive_folder_configured:
            g_variant = "ok"
            g_label = "Google: Connected"
        elif g_auth.token_present or g_rep.auth_status.credentials_file_valid:
            g_variant = "warn"
            g_label = f"Google: {g_auth.status_label}"
        else:
            g_variant = "neutral"
            g_label = "Google: Not Configured"
        self.google_pill.setText(g_label)
        self.google_pill.setStyleSheet(format_pill_stylesheet(g_variant, mode))

    def _update_theme_button_label(self) -> None:
        if self.theme_manager.mode == "dark":
            self.theme_btn.setText("Light Mode")
        else:
            self.theme_btn.setText("Dark Mode")

    def apply_theme_mode(
        self, new_mode: ThemeMode, persist: bool = True
    ) -> ThemeMode:
        """Apply Dark or Light theme consistently across all pages and optionally persist it."""
        app = QApplication.instance()
        target = app if isinstance(app, QApplication) else self
        self.theme_manager.apply(target, new_mode)
        self._update_theme_button_label()
        self.dashboard_page.set_theme_mode(new_mode)
        self.collector_page.set_theme_mode(new_mode)
        self.products_page.set_theme_mode(new_mode)
        self.session_page.set_theme_mode(new_mode)
        self.google_page.set_theme_mode(new_mode)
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
        """Ensure background QThread worker stops cleanly before destroying MainWindow."""
        self.collector_page.shutdown_worker_safely(wait_ms=3000)
        self.session_page.shutdown_worker_safely()
        self.google_page.shutdown_worker_safely()
        self.settings_page.shutdown_worker_safely()
        super().closeEvent(event)
