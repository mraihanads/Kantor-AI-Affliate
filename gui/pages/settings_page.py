"""Desktop Settings & Maintenance page integrated with ConfigService, ThemeManager, and Services."""

from __future__ import annotations

import platform
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from config import AppConfig
from gui import APP_TITLE, APP_VERSION
from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet
from integrations.google_auth import sanitize_google_error
from services.config_service import ConfigService, StorageUsageSummary
from services.google_service import GoogleService
from services.session_service import SessionService
from utils.exceptions import InvalidInputError

_ORPHANED_SETTINGS_THREADS: list[QThread] = []


def _sanitize_settings_text(raw: object) -> str:
    return sanitize_gui_log_text(sanitize_google_error(raw))


def format_bytes_human(num_bytes: int) -> str:
    """Format byte count into clean human-readable KB / MB / GB text."""
    val = max(0, int(num_bytes))
    if val < 1024:
        return f"{val} B"
    if val < 1024 * 1024:
        return f"{val / 1024:.1f} KB"
    if val < 1024 * 1024 * 1024:
        return f"{val / (1024 * 1024):.2f} MB"
    return f"{val / (1024 * 1024 * 1024):.2f} GB"


class SettingsMaintenanceWorker(QObject):
    """Runs potentially slow recursive filesystem inspection/temp-cleanup off the GUI thread."""

    task_succeeded = Signal(str, object)
    task_failed = Signal(str, str)
    worker_done = Signal()

    def __init__(self, kind: str, fn: Callable[[], Any]) -> None:
        super().__init__()
        self._kind = kind
        self._fn = fn

    @Slot()
    def run(self) -> None:
        try:
            res = self._fn()
            self.task_succeeded.emit(self._kind, res)
        except Exception as exc:  # noqa: BLE001
            self.task_failed.emit(self._kind, _sanitize_settings_text(exc))
        finally:
            self.worker_done.emit()


class SettingsPage(QWidget):
    """Comprehensive Desktop Settings page backed strictly by `ConfigService`.

    Sections:
      A. General Settings (app metadata, environment, safe path displays & Open Folder)
      B. Collector Settings (default target, max products, scroll attempts, channel, headless, timeouts, log level)
      C. Session Settings (default session mode + concise status without duplicating Group 5)
      D. Google Settings (auto-sync & local screenshot cleanup preferences + concise status without duplicating Group 6)
      E. Appearance (Dark Mode / Light Mode persisted via ConfigService)
      F. Data & Maintenance (storage usage, Open DB/Screenshot/Log folders, safe temporary file cleanup)
    """

    theme_change_requested = Signal(str)
    navigate_requested = Signal(str)
    settings_saved = Signal()

    def __init__(
        self,
        config_service: ConfigService,
        session_service: SessionService,
        google_service: GoogleService,
        theme_mode: ThemeMode = "dark",
        collector_busy_fn: Callable[[], bool] | None = None,
        folder_opener: Callable[[Path], bool] | None = None,
        confirm_fn: Callable[[str, str], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config_service = config_service
        self._session_service = session_service
        self._google_service = google_service
        self._theme_mode: ThemeMode = theme_mode
        self._collector_busy_fn = collector_busy_fn
        self._folder_opener = folder_opener or self._default_open_folder
        self._confirm_fn = confirm_fn or self._default_confirm

        self._loading_form = False
        self._dirty = False
        self._badge_state: tuple[str, str] = ("Saved", "ok")
        self._feedback_variant: str = "neutral"

        self._maint_thread: QThread | None = None
        self._maint_worker: SettingsMaintenanceWorker | None = None
        self._pending_reinspect: bool = False

        self._build_ui()
        self.load_from_config()
        self.refresh_external_summaries()

    @property
    def has_unsaved_changes(self) -> bool:
        return self._dirty

    @property
    def is_maintenance_busy(self) -> bool:
        return self._maint_thread is not None

    @staticmethod
    def _default_open_folder(folder_path: Path) -> bool:
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder_path))))

    def _default_confirm(self, title: str, text: str) -> bool:
        ans = QMessageBox.question(
            self,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return ans == QMessageBox.StandardButton.Yes

    # ------------------------------------------------------------------ UI Construction
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        scroll.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(24, 20, 24, 24)
        root.setSpacing(14)

        # Top Bar: Save / Reset Changes / Status Badge
        top_card = QFrame()
        top_card.setProperty("card", True)
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(20, 16, 20, 16)
        top_layout.setSpacing(10)

        bar_row = QHBoxLayout()
        bar_row.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        h_title = QLabel("Pengaturan Aplikasi & Preferensi Operasional")
        h_title.setProperty("role", "sectionTitle")
        h_sub = QLabel(
            "Seluruh perubahan disimpan secara terisolasi pada direktori data pengguna aplikasi."
        )
        h_sub.setProperty("role", "mutedText")
        h_sub.setWordWrap(True)
        title_col.addWidget(h_title)
        title_col.addWidget(h_sub)

        self.status_badge = QLabel("Saved")
        self.status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.reset_changes_btn = self._make_btn(
            "Reset Changes", "secondary", self.reset_unsaved_changes
        )
        self.save_btn = self._make_btn("Save Settings", "primary", self.save_settings)

        bar_row.addLayout(title_col, stretch=1)
        bar_row.addWidget(self.status_badge)
        bar_row.addWidget(self.reset_changes_btn)
        bar_row.addWidget(self.save_btn)
        top_layout.addLayout(bar_row)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setVisible(False)
        top_layout.addWidget(self.feedback_label)
        root.addWidget(top_card)

        # Section A — General Settings
        gen_card = QFrame()
        gen_card.setProperty("card", True)
        gen_layout = QVBoxLayout(gen_card)
        gen_layout.setContentsMargins(20, 16, 20, 16)
        gen_layout.setSpacing(10)

        gen_title = QLabel("A. General & Application Environment")
        gen_title.setProperty("role", "sectionTitle")
        gen_layout.addWidget(gen_title)

        gen_grid = QGridLayout()
        gen_grid.setHorizontalSpacing(16)
        gen_grid.setVerticalSpacing(8)
        gen_grid.setColumnStretch(1, 1)

        self.app_info_value = self._add_info_row(gen_grid, 0, "Application")
        self.env_info_value = self._add_info_row(gen_grid, 1, "Runtime Environment")
        self.user_data_path_value, self.open_user_data_btn = self._add_path_row(
            gen_grid, 2, "User Data Directory", self.open_user_data_folder
        )
        self.db_path_value, self.open_db_parent_btn = self._add_path_row(
            gen_grid, 3, "SQLite Database Path", self.open_database_folder
        )
        self.screenshot_dir_value, self.open_screenshots_top_btn = self._add_path_row(
            gen_grid, 4, "Screenshots Directory", self.open_screenshot_folder
        )
        self.log_dir_value, self.open_logs_top_btn = self._add_path_row(
            gen_grid, 5, "Logs Directory", self.open_log_folder
        )
        gen_layout.addLayout(gen_grid)
        root.addWidget(gen_card)

        # Section B — Collector Settings
        col_card = QFrame()
        col_card.setProperty("card", True)
        col_layout = QVBoxLayout(col_card)
        col_layout.setContentsMargins(20, 16, 20, 16)
        col_layout.setSpacing(12)

        col_title = QLabel("B. Collector Settings")
        col_title.setProperty("role", "sectionTitle")
        col_sub = QLabel(
            "Atur parameter default pengumpulan produk, browser Playwright, dan batas waktu operasi."
        )
        col_sub.setProperty("role", "mutedText")
        col_sub.setWordWrap(True)
        col_layout.addWidget(col_title)
        col_layout.addWidget(col_sub)

        col_grid = QGridLayout()
        col_grid.setHorizontalSpacing(18)
        col_grid.setVerticalSpacing(10)
        col_grid.setColumnStretch(1, 1)
        col_grid.setColumnStretch(3, 1)

        self.default_target_spin = QSpinBox()
        self.default_target_spin.setRange(1, 5000)
        self.default_target_spin.valueChanged.connect(self._mark_dirty)

        self.max_products_spin = QSpinBox()
        self.max_products_spin.setRange(1, 5000)
        self.max_products_spin.valueChanged.connect(self._mark_dirty)

        self.max_scroll_spin = QSpinBox()
        self.max_scroll_spin.setRange(1, 100)
        self.max_scroll_spin.valueChanged.connect(self._mark_dirty)

        self.browser_channel_combo = QComboBox()
        for ch_key, ch_label in (
            ("auto", "Auto (Chromium / Chrome / Edge Fallback)"),
            ("chrome", "Google Chrome Lokal"),
            ("msedge", "Microsoft Edge Lokal"),
            ("chromium", "Playwright Bundled Chromium"),
        ):
            self.browser_channel_combo.addItem(ch_label, ch_key)
        self.browser_channel_combo.currentIndexChanged.connect(self._mark_dirty)

        self.nav_timeout_spin = QSpinBox()
        self.nav_timeout_spin.setRange(1000, 300000)
        self.nav_timeout_spin.setSingleStep(1000)
        self.nav_timeout_spin.setSuffix(" ms")
        self.nav_timeout_spin.valueChanged.connect(self._mark_dirty)

        self.action_timeout_spin = QSpinBox()
        self.action_timeout_spin.setRange(1000, 180000)
        self.action_timeout_spin.setSingleStep(1000)
        self.action_timeout_spin.setSuffix(" ms")
        self.action_timeout_spin.valueChanged.connect(self._mark_dirty)

        self.log_level_combo = QComboBox()
        for lvl in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            self.log_level_combo.addItem(lvl, lvl)
        self.log_level_combo.currentIndexChanged.connect(self._mark_dirty)

        self._place_form_control(col_grid, 0, 0, "Default Jumlah Produk", self.default_target_spin)
        self._place_form_control(col_grid, 0, 1, "Maksimum Produk / Keyword", self.max_products_spin)
        self._place_form_control(col_grid, 1, 0, "Maksimum Scroll Pencarian", self.max_scroll_spin)
        self._place_form_control(col_grid, 1, 1, "Browser Channel", self.browser_channel_combo)
        self._place_form_control(col_grid, 2, 0, "Navigation Timeout", self.nav_timeout_spin)
        self._place_form_control(col_grid, 2, 1, "Action Timeout", self.action_timeout_spin)
        self._place_form_control(col_grid, 3, 0, "Log Level", self.log_level_combo)

        col_layout.addLayout(col_grid)

        self.headless_checkbox = QCheckBox(
            "Aktifkan Browser Headless Mode saat menjalankan Collector dan Validasi Sesi"
        )
        self.headless_checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.headless_checkbox.toggled.connect(self._mark_dirty)
        col_layout.addWidget(self.headless_checkbox)
        root.addWidget(col_card)

        # Middle Split Row: Section C (Session) + Section E (Appearance)
        mid_grid = QGridLayout()
        mid_grid.setSpacing(14)
        mid_grid.setColumnStretch(0, 6)
        mid_grid.setColumnStretch(1, 5)

        # Section C — Session Settings
        sess_card = QFrame()
        sess_card.setProperty("cardAlt", True)
        sess_layout = QVBoxLayout(sess_card)
        sess_layout.setContentsMargins(20, 16, 20, 16)
        sess_layout.setSpacing(10)

        sess_title = QLabel("C. Shopee Session Preferences")
        sess_title.setProperty("role", "sectionTitle")
        sess_layout.addWidget(sess_title)

        sess_mode_lbl = QLabel("Default Session Mode")
        sess_mode_lbl.setProperty("role", "cardLabel")
        self.session_mode_combo = QComboBox()
        self.session_mode_combo.addItem("Browser Profile Terisolasi (profile)", "profile")
        self.session_mode_combo.addItem("Storage State File (storage_state)", "storage_state")
        self.session_mode_combo.currentIndexChanged.connect(self._mark_dirty)

        self.session_summary_label = QLabel("-")
        self.session_summary_label.setProperty("role", "mutedText")
        self.session_summary_label.setWordWrap(True)

        sess_btn_row = QHBoxLayout()
        sess_btn_row.addStretch(1)
        self.goto_session_btn = self._make_btn(
            "Buka Shopee Session →",
            "secondary",
            lambda: self.navigate_requested.emit("session"),
        )
        sess_btn_row.addWidget(self.goto_session_btn)

        sess_layout.addWidget(sess_mode_lbl)
        sess_layout.addWidget(self.session_mode_combo)
        sess_layout.addWidget(self.session_summary_label)
        sess_layout.addStretch(1)
        sess_layout.addLayout(sess_btn_row)

        # Section E — Appearance
        app_card = QFrame()
        app_card.setProperty("cardAlt", True)
        app_layout = QVBoxLayout(app_card)
        app_layout.setContentsMargins(20, 16, 20, 16)
        app_layout.setSpacing(10)

        app_title = QLabel("E. Appearance & Theme")
        app_title.setProperty("role", "sectionTitle")
        app_desc = QLabel(
            "Pilih tampilan antarmuka aplikasi. Pilihan tema disimpan permanen ke profil pengguna."
        )
        app_desc.setProperty("role", "mutedText")
        app_desc.setWordWrap(True)

        theme_lbl = QLabel("Application Theme")
        theme_lbl.setProperty("role", "cardLabel")
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Dark Mode (Default)", "dark")
        self.theme_combo.addItem("Light Mode", "light")
        self.theme_combo.currentIndexChanged.connect(self._mark_dirty)

        app_layout.addWidget(app_title)
        app_layout.addWidget(app_desc)
        app_layout.addWidget(theme_lbl)
        app_layout.addWidget(self.theme_combo)
        app_layout.addStretch(1)

        mid_grid.addWidget(sess_card, 0, 0)
        mid_grid.addWidget(app_card, 0, 1)
        root.addLayout(mid_grid)

        # Section D — Google Settings
        goog_card = QFrame()
        goog_card.setProperty("card", True)
        goog_layout = QVBoxLayout(goog_card)
        goog_layout.setContentsMargins(20, 16, 20, 16)
        goog_layout.setSpacing(10)

        goog_head = QHBoxLayout()
        goog_title = QLabel("D. Google Sync Preferences")
        goog_title.setProperty("role", "sectionTitle")
        self.goto_google_btn = self._make_btn(
            "Buka Google Integration →",
            "secondary",
            lambda: self.navigate_requested.emit("google"),
        )
        goog_head.addWidget(goog_title)
        goog_head.addStretch(1)
        goog_head.addWidget(self.goto_google_btn)
        goog_layout.addLayout(goog_head)

        self.auto_sync_google_checkbox = QCheckBox(
            "Jalankan sinkronisasi otomatis ke Google Drive & Google Sheets seusai pengumpulan produk"
        )
        self.auto_sync_google_checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auto_sync_google_checkbox.toggled.connect(self._mark_dirty)

        self.cleanup_screenshots_checkbox = QCheckBox(
            "Hapus file screenshot lokal secara otomatis hanya setelah berhasil diunggah ke Drive & dicatat di Sheets"
        )
        self.cleanup_screenshots_checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cleanup_screenshots_checkbox.toggled.connect(self._mark_dirty)

        self.google_summary_label = QLabel("-")
        self.google_summary_label.setProperty("role", "mutedText")
        self.google_summary_label.setWordWrap(True)

        goog_layout.addWidget(self.auto_sync_google_checkbox)
        goog_layout.addWidget(self.cleanup_screenshots_checkbox)
        goog_layout.addWidget(self.google_summary_label)
        root.addWidget(goog_card)

        # Section F — Data & Maintenance
        maint_card = QFrame()
        maint_card.setProperty("card", True)
        maint_layout = QVBoxLayout(maint_card)
        maint_layout.setContentsMargins(20, 16, 20, 16)
        maint_layout.setSpacing(10)

        maint_title = QLabel("F. Data & Safe Maintenance")
        maint_title.setProperty("role", "sectionTitle")
        maint_sub = QLabel(
            "Buka direktori kerja lokal atau bersihkan berkas sementara (.tmp) sisa penulisan atomik "
            "tanpa menyentuh database, screenshot, sesi, maupun kredensial."
        )
        maint_sub.setProperty("role", "mutedText")
        maint_sub.setWordWrap(True)

        self.storage_usage_label = QLabel("Menghitung penggunaan penyimpanan lokal...")
        self.storage_usage_label.setProperty("role", "cardLabel")
        self.storage_usage_label.setWordWrap(True)

        maint_btns = QHBoxLayout()
        maint_btns.setSpacing(10)
        self.open_db_folder_btn = self._make_btn(
            "Open Database Folder", "secondary", self.open_database_folder
        )
        self.open_screenshot_folder_btn = self._make_btn(
            "Open Screenshot Folder", "secondary", self.open_screenshot_folder
        )
        self.open_log_folder_btn = self._make_btn(
            "Open Log Folder", "secondary", self.open_log_folder
        )
        self.refresh_storage_btn = self._make_btn(
            "Refresh Storage Info", "secondary", self.refresh_storage_usage
        )
        self.clear_temp_btn = self._make_btn(
            "Clear Temporary Files", "secondary", self.clear_temporary_files
        )

        for b in (
            self.open_db_folder_btn,
            self.open_screenshot_folder_btn,
            self.open_log_folder_btn,
            self.refresh_storage_btn,
            self.clear_temp_btn,
        ):
            maint_btns.addWidget(b)
        maint_btns.addStretch(1)

        maint_layout.addWidget(maint_title)
        maint_layout.addWidget(maint_sub)
        maint_layout.addWidget(self.storage_usage_label)
        maint_layout.addLayout(maint_btns)
        root.addWidget(maint_card)

        self._apply_badge("Saved", "ok")

    @staticmethod
    def _add_info_row(grid: QGridLayout, row: int, caption: str) -> QLabel:
        cap = QLabel(caption)
        cap.setProperty("role", "cardLabel")
        val = QLabel("-")
        val.setWordWrap(True)
        val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(cap, row, 0, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(val, row, 1, 1, 2, Qt.AlignmentFlag.AlignVCenter)
        return val

    def _add_path_row(
        self,
        grid: QGridLayout,
        row: int,
        caption: str,
        open_slot: Callable[[], bool],
    ) -> tuple[QLabel, QPushButton]:
        cap = QLabel(caption)
        cap.setProperty("role", "cardLabel")
        val = QLabel("-")
        val.setWordWrap(True)
        val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        btn = self._make_btn("Open Folder", "secondary", open_slot)
        grid.addWidget(cap, row, 0, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(val, row, 1, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(btn, row, 2, Qt.AlignmentFlag.AlignVCenter)
        return val, btn

    @staticmethod
    def _place_form_control(
        grid: QGridLayout,
        row: int,
        col_pair: int,
        label_text: str,
        widget: QWidget,
    ) -> None:
        lbl = QLabel(label_text)
        lbl.setProperty("role", "cardLabel")
        grid.addWidget(lbl, row, col_pair * 2, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(widget, row, col_pair * 2 + 1, Qt.AlignmentFlag.AlignVCenter)

    def _make_btn(
        self, text: str, variant: str, slot: Callable[..., Any]
    ) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("variant", variant)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _checked=False: slot())
        return btn

    # ------------------------------------------------------------------ Styling & State
    def _apply_badge(self, text: str, variant: str) -> None:
        self._badge_state = (text, variant)
        self.status_badge.setText(text)
        self.status_badge.setStyleSheet(
            format_pill_stylesheet(variant, self._theme_mode)
        )

    def _set_feedback(self, message: str, variant: str = "ok") -> None:
        self._feedback_variant = variant
        if not message:
            self.feedback_label.setText("")
            self.feedback_label.setVisible(False)
            return
        self.feedback_label.setText(_sanitize_settings_text(message))
        self.feedback_label.setStyleSheet(
            format_pill_stylesheet(variant, self._theme_mode)
        )
        self.feedback_label.setVisible(True)

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        lbl, var = self._badge_state
        self._apply_badge(lbl, var)
        self._set_feedback(self.feedback_label.text(), self._feedback_variant)

    def sync_theme_selection(self, mode: ThemeMode) -> None:
        """Keep Appearance combo synchronized when user toggles theme via Sidebar."""
        was_loading = self._loading_form
        self._loading_form = True
        try:
            idx = self.theme_combo.findData(mode)
            if idx >= 0:
                self.theme_combo.setCurrentIndex(idx)
        finally:
            self._loading_form = was_loading

    @Slot()
    def _mark_dirty(self) -> None:
        if self._loading_form:
            return
        self._dirty = True
        self._apply_badge("Unsaved Changes", "warn")
        self.reset_changes_btn.setEnabled(True)

    # ------------------------------------------------------------------ Load / Save / Reset
    def refresh_from_services(self) -> None:
        """Refresh general paths, external summaries, and storage info without discarding unsaved edits."""
        if not self._dirty:
            self.load_from_config()
        else:
            self._populate_general_paths(self._config_service.get_config())
        self.refresh_external_summaries()
        self.refresh_storage_usage()

    def _populate_general_paths(self, cfg: AppConfig) -> None:
        env_kind = (
            "Packaged Executable (PyInstaller Frozen)"
            if ConfigService.is_packaged_environment()
            else "Development Workspace"
        )
        self.app_info_value.setText(f"{APP_TITLE}  •  Version {APP_VERSION}")
        self.env_info_value.setText(
            f"{env_kind}  •  Python {platform.python_version()} ({platform.system()})"
        )
        self.user_data_path_value.setText(str(self._config_service.user_data_dir))
        self.db_path_value.setText(str(cfg.db_path))
        self.screenshot_dir_value.setText(str(cfg.screenshot_dir))
        self.log_dir_value.setText(str(cfg.log_dir))

    def load_from_config(self) -> None:
        """Populate all form controls from the current persisted `ConfigService` snapshot."""
        cfg = self._config_service.get_config()
        self._loading_form = True
        try:
            self._populate_general_paths(cfg)
            self.default_target_spin.setValue(cfg.default_target_products)
            self.max_products_spin.setValue(cfg.max_products_per_keyword)
            self.max_scroll_spin.setValue(cfg.max_scroll_attempts)

            ch_idx = self.browser_channel_combo.findData(cfg.browser_channel)
            self.browser_channel_combo.setCurrentIndex(max(0, ch_idx))

            self.nav_timeout_spin.setValue(cfg.navigation_timeout_ms)
            self.action_timeout_spin.setValue(cfg.action_timeout_ms)

            lvl_idx = self.log_level_combo.findData(cfg.log_level)
            self.log_level_combo.setCurrentIndex(max(0, lvl_idx))

            self.headless_checkbox.setChecked(cfg.headless)

            sm_idx = self.session_mode_combo.findData(cfg.default_session_mode)
            self.session_mode_combo.setCurrentIndex(max(0, sm_idx))

            th_idx = self.theme_combo.findData(cfg.theme_mode)
            self.theme_combo.setCurrentIndex(max(0, th_idx))

            self.auto_sync_google_checkbox.setChecked(cfg.auto_sync_google)
            self.cleanup_screenshots_checkbox.setChecked(cfg.cleanup_local_screenshots)
        finally:
            self._loading_form = False

        self._dirty = False
        self.reset_changes_btn.setEnabled(False)
        self._apply_badge("Saved", "ok")

    def refresh_external_summaries(self) -> None:
        """Show concise non-sensitive status summaries from SessionService and GoogleService."""
        s_rep = self._session_service.get_status(verify_online=False)
        self.session_summary_label.setText(
            f"Status Sesi Saat Ini: {_sanitize_settings_text(s_rep.auth_status)}  •  "
            f"Mode Aktif: {_sanitize_settings_text(s_rep.active_mode)}. "
            "Impor, validasi, dan penghapusan sesi dikelola di halaman Shopee Session."
        )

        g_rep = self._google_service.get_status(verify_live_connections=False)
        sheet_state = "Configured" if g_rep.spreadsheet_configured else "Not Configured"
        drive_state = "Configured" if g_rep.drive_folder_configured else "Not Configured"
        self.google_summary_label.setText(
            f"Ringkasan Google: OAuth {_sanitize_settings_text(g_rep.auth_status.status_label)}  •  "
            f"Spreadsheet: {sheet_state}  •  Drive Folder: {drive_state}  •  "
            f"Pending Sync: {g_rep.pending_sync_count} produk."
        )

    def collect_form_payload(self) -> dict[str, Any]:
        return {
            "default_target_products": int(self.default_target_spin.value()),
            "max_products_per_keyword": int(self.max_products_spin.value()),
            "max_scroll_attempts": int(self.max_scroll_spin.value()),
            "browser_channel": str(self.browser_channel_combo.currentData() or "auto"),
            "navigation_timeout_ms": int(self.nav_timeout_spin.value()),
            "action_timeout_ms": int(self.action_timeout_spin.value()),
            "log_level": str(self.log_level_combo.currentData() or "INFO"),
            "headless": bool(self.headless_checkbox.isChecked()),
            "session_mode": str(self.session_mode_combo.currentData() or "profile"),
            "theme_mode": str(self.theme_combo.currentData() or "dark"),
            "auto_sync_google": bool(self.auto_sync_google_checkbox.isChecked()),
            "cleanup_local_screenshots": bool(
                self.cleanup_screenshots_checkbox.isChecked()
            ),
        }

    @Slot()
    def save_settings(self, **overrides: Any) -> bool:
        """Validate all form inputs strictly and persist via `ConfigService.update_settings`."""
        if self._collector_busy_fn is not None and self._collector_busy_fn():
            self._set_feedback(
                "Product Collector sedang berjalan. Tunggu hingga selesai sebelum menyimpan perubahan konfigurasi.",
                "warn",
            )
            return False

        payload = self.collect_form_payload()
        payload.update(overrides)

        if int(payload["default_target_products"]) > int(payload["max_products_per_keyword"]):
            msg = (
                f"Default Jumlah Produk ({payload['default_target_products']}) tidak boleh melebihi "
                f"Maksimum Produk / Keyword ({payload['max_products_per_keyword']})."
            )
            self._apply_badge("Validation Error", "err")
            self._set_feedback(msg, "err")
            return False

        prev_session_mode = self._config_service.get_config().default_session_mode
        try:
            updated_cfg = self._config_service.update_settings(**payload)
            if updated_cfg.default_session_mode != prev_session_mode:
                self._session_service.set_active_mode(updated_cfg.default_session_mode)
        except InvalidInputError as exc:
            safe = _sanitize_settings_text(exc)
            self._apply_badge("Validation Error", "err")
            self._set_feedback(safe, "err")
            return False
        except OSError:
            self._apply_badge("Save Failed", "err")
            self._set_feedback(
                "Gagal menyimpan pengaturan ke berkas konfigurasi pengguna (akses disk ditolak atau penuh).",
                "err",
            )
            return False
        except Exception as exc:  # noqa: BLE001
            safe = _sanitize_settings_text(exc)
            self._apply_badge("Save Failed", "err")
            self._set_feedback(f"Gagal menyimpan pengaturan: {safe}", "err")
            return False

        self.load_from_config()
        self.refresh_external_summaries()
        if updated_cfg.theme_mode != self._theme_mode:
            self.theme_change_requested.emit(updated_cfg.theme_mode)
        self._set_feedback("Pengaturan aplikasi berhasil disimpan.", "ok")
        self.settings_saved.emit()
        return True

    @Slot()
    def reset_unsaved_changes(self) -> None:
        """Discard unsaved form edits by reloading persisted values from ConfigService."""
        self.load_from_config()
        self._set_feedback(
            "Perubahan form yang belum disimpan telah dikembalikan ke konfigurasi tersimpan.",
            "neutral",
        )

    # ------------------------------------------------------------------ Open Folder Actions
    def _open_directory_safely(self, target_dir: Path, label: str) -> bool:
        try:
            resolved = Path(target_dir).resolve()
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError:
            self._set_feedback(
                f"Direktori {label} tidak dapat diakses pada sistem berkas lokal.",
                "err",
            )
            return False

        try:
            opened = bool(self._folder_opener(resolved))
        except Exception as exc:  # noqa: BLE001
            self._set_feedback(
                f"Gagal membuka {label}: {_sanitize_settings_text(exc)}",
                "err",
            )
            return False

        if opened:
            self._set_feedback(f"Membuka {label} di File Explorer.", "ok")
        else:
            self._set_feedback(f"Sistem gagal membuka {label}.", "warn")
        return opened

    @Slot()
    def open_user_data_folder(self) -> bool:
        return self._open_directory_safely(
            self._config_service.user_data_dir, "User Data Directory"
        )

    @Slot()
    def open_database_folder(self) -> bool:
        return self._open_directory_safely(
            self._config_service.get_config().db_path.parent, "Database Folder"
        )

    @Slot()
    def open_screenshot_folder(self) -> bool:
        return self._open_directory_safely(
            self._config_service.get_config().screenshot_dir, "Screenshot Folder"
        )

    @Slot()
    def open_log_folder(self) -> bool:
        return self._open_directory_safely(
            self._config_service.get_config().log_dir, "Log Folder"
        )

    # ------------------------------------------------------------------ Storage & Temp Cleanup Worker
    @Slot()
    def refresh_storage_usage(self) -> bool:
        if self.is_maintenance_busy:
            self._pending_reinspect = True
            return False
        self._pending_reinspect = False
        self._start_maintenance_worker("inspect", self._config_service.inspect_storage_usage)
        return True

    @Slot()
    def clear_temporary_files(self) -> bool:
        if self.is_maintenance_busy:
            self._set_feedback("Operasi pemeliharaan sedang berjalan.", "warn")
            return False

        confirmed = self._confirm_fn(
            "Bersihkan Berkas Sementara (.tmp)?",
            "Tindakan ini hanya menghapus berkas sementara sisa penulisan atomik (.tmp).\n\n"
            "Database produk, screenshot, sesi Shopee, kredensial Google, dan token OAuth "
            "TIDAK akan dihapus.\n\nLanjutkan pembersihan?",
        )
        if not confirmed:
            self._set_feedback("Pembersihan berkas sementara dibatalkan.", "neutral")
            return False

        def _clean_and_inspect() -> tuple[int, StorageUsageSummary]:
            removed = self._config_service.clear_temporary_files()
            summary = self._config_service.inspect_storage_usage()
            return removed, summary

        self._start_maintenance_worker("clear_temp", _clean_and_inspect)
        return True

    def _start_maintenance_worker(self, kind: str, fn: Callable[[], Any]) -> None:
        thread = QThread(self)
        worker = SettingsMaintenanceWorker(kind, fn)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.task_succeeded.connect(self._on_maintenance_succeeded)
        worker.task_failed.connect(self._on_maintenance_failed)
        worker.worker_done.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_maintenance_cleaned_up)

        self._maint_worker = worker
        self._maint_thread = thread
        self.refresh_storage_btn.setEnabled(False)
        self.clear_temp_btn.setEnabled(False)
        thread.start()

    def _render_storage_summary(self, usage: StorageUsageSummary) -> None:
        self.storage_usage_label.setText(
            f"SQLite Database: {format_bytes_human(usage.db_bytes)}  •  "
            f"Screenshots: {usage.screenshot_files} file ({format_bytes_human(usage.screenshot_bytes)})  •  "
            f"Logs: {format_bytes_human(usage.log_bytes)}  •  "
            f"Temporary (.tmp): {usage.temp_files} file ({format_bytes_human(usage.temp_bytes)})"
        )

    @Slot(str, object)
    def _on_maintenance_succeeded(self, kind: str, payload: object) -> None:
        if kind == "inspect":
            usage: StorageUsageSummary = payload  # type: ignore[assignment]
            self._render_storage_summary(usage)
        elif kind == "clear_temp":
            removed, usage = payload  # type: ignore[misc]
            self._render_storage_summary(usage)
            self._set_feedback(
                f"Pembersihan selesai: {removed} berkas sementara berhasil dihapus.",
                "ok",
            )

    @Slot(str, str)
    def _on_maintenance_failed(self, _kind: str, error_msg: str) -> None:
        self._set_feedback(f"Operasi pemeliharaan gagal: {error_msg}", "err")

    @Slot()
    def _on_maintenance_cleaned_up(self) -> None:
        self._maint_worker = None
        self._maint_thread = None
        self.refresh_storage_btn.setEnabled(True)
        self.clear_temp_btn.setEnabled(True)
        if self._pending_reinspect:
            self._pending_reinspect = False
            self.refresh_storage_usage()

    def shutdown_worker_safely(self, wait_ms: int = 3000) -> None:
        """Ensure background filesystem worker exits cleanly before window teardown."""
        self._pending_reinspect = False
        thread = self._maint_thread
        if thread is None:
            return
        try:
            running = thread.isRunning()
        except RuntimeError:
            return
        if not running:
            return
        thread.quit()
        if thread.wait(wait_ms):
            return

        thread.setParent(None)
        _ORPHANED_SETTINGS_THREADS.append(thread)

        def _release(t: QThread = thread) -> None:
            if t in _ORPHANED_SETTINGS_THREADS:
                _ORPHANED_SETTINGS_THREADS.remove(t)

        thread.finished.connect(_release)
