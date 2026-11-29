"""Modern Minimalist Google Integration page: 1-Click Login Google & Automatic Drive/Sheets Setup.

Eliminates manual `.json` credential selection and manual Drive/Spreadsheet URL entry.
Presents 3 intuitive states:
1. Disconnected: 'Google Belum Terhubung' + primary 'Login Google' button.
2. Partial Setup: OAuth connected, granular Drive/Spreadsheet setup indicators + 'Selesaikan Setup'.
3. Connected & Ready: 'Google Connected', 'Google Drive Ready' (folder name),
   'Google Sheets Ready' (spreadsheet name), 'Cek Koneksi', 'Sinkronkan Produk Tertunda',
   and 'Putuskan Akun Google'.
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet, make_google_g_pixmap
from integrations.google_auth import sanitize_google_error
from integrations.google_manager import (
    GoogleAutoSetupResult,
    GoogleIntegrationStatusReport,
    GoogleSyncSummary,
)
from services.google_service import (
    GoogleConnectAndSetupOutcome,
    GoogleService,
    GoogleValidationReport,
    is_timeout_related_error,
)
from utils.exceptions import (
    GoogleAuthError,
    GoogleIntegrationError,
    InvalidInputError,
    SessionSecurityError,
)

_ORPHANED_GOOGLE_THREADS: list[QThread] = []


def sanitize_google_ui_text(raw: object) -> str:
    """Redact any OAuth tokens, refresh tokens, client secrets, or cookies before UI display."""
    return sanitize_gui_log_text(sanitize_google_error(raw))


def _categorize_google_exception(exc: BaseException) -> str:
    if is_timeout_related_error(exc):
        return "timeout"
    cause = getattr(exc, "__cause__", None)
    if isinstance(cause, KeyboardInterrupt):
        return "cancelled"
    low = str(exc or "").lower()
    if any(
        marker in low
        for marker in ("dibatalkan", "cancelled", "canceled", "access_denied", "ditolak")
    ):
        return "cancelled"
    if isinstance(
        exc,
        (
            GoogleAuthError,
            GoogleIntegrationError,
            InvalidInputError,
            SessionSecurityError,
        ),
    ):
        return "failed"
    return "unknown"


class GoogleTaskWorker(QObject):
    """Executes OAuth Login + Auto Setup, Setup Retry, Validation, Pending Sync, or Logout on QThread."""

    stage_changed = Signal(str)
    task_succeeded = Signal(str, object)
    task_failed = Signal(str, str, str)
    worker_done = Signal()

    def __init__(self, kind: str, task_fn: Callable[[Callable[[str], None]], Any]) -> None:
        super().__init__()
        self._kind = kind
        self._task_fn = task_fn

    @Slot()
    def run(self) -> None:
        try:
            res = self._task_fn(lambda msg: self.stage_changed.emit(sanitize_google_ui_text(msg)))
            self.task_succeeded.emit(self._kind, res)
        except Exception as exc:  # noqa: BLE001
            category = _categorize_google_exception(exc)
            safe_msg = sanitize_google_ui_text(exc)
            self.task_failed.emit(self._kind, category, safe_msg)
        finally:
            self.worker_done.emit()


class GooglePage(QWidget):
    """Zero-JSON, Zero-URL Google Integration page with automatic Drive & Spreadsheet setup."""

    google_changed = Signal()
    navigate_requested = Signal(str)

    def __init__(
        self,
        google_service: GoogleService,
        theme_mode: ThemeMode = "dark",
        collector_busy_fn: Callable[[], bool] | None = None,
        confirm_fn: Callable[[str, str], bool] | None = None,
        oauth_open_browser: bool = True,
        oauth_timeout_seconds: int = 180,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._google_service = google_service
        self._theme_mode: ThemeMode = theme_mode
        self._collector_busy_fn = collector_busy_fn
        self._confirm_fn = confirm_fn or self._default_confirm
        self._oauth_open_browser = oauth_open_browser
        self._oauth_timeout_seconds = oauth_timeout_seconds

        self._thread: QThread | None = None
        self._worker: GoogleTaskWorker | None = None
        self._busy_kind: str | None = None
        self._ui_state: str = "disconnected"  # 'disconnected' | 'setup_incomplete' | 'ready'
        self._last_setup_error: str = ""
        self._last_validation_report: GoogleValidationReport | None = None
        self._transient_badge: tuple[str, str] | None = None
        self._feedback_variant: str = "neutral"

        self._build_ui()
        self.refresh_status()

    @property
    def is_busy(self) -> bool:
        return self._busy_kind is not None or self._thread is not None

    @property
    def ui_state(self) -> str:
        """Current visual state: `'disconnected'`, `'setup_incomplete'`, or `'ready'`."""
        return self._ui_state

    def _default_confirm(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(
            self,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        page_body = QWidget()
        scroll.setWidget(page_body)

        body_row = QHBoxLayout(page_body)
        body_row.setContentsMargins(28, 20, 28, 26)

        center_wrap = QWidget()
        center_wrap.setMaximumWidth(760)
        root = QVBoxLayout(center_wrap)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        body_row.addWidget(center_wrap, stretch=1)
        body_row.addStretch(1)

        # Back link to Dashboard
        nav_row = QHBoxLayout()
        self.back_btn = QPushButton("←  Kembali ke Dashboard")
        self.back_btn.setProperty("variant", "ghost")
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_btn.clicked.connect(
            lambda: self.navigate_requested.emit("dashboard")
        )
        nav_row.addWidget(self.back_btn)
        nav_row.addStretch(1)
        root.addLayout(nav_row)

        # Main Card Container
        main_card = QFrame()
        main_card.setProperty("card", True)
        card_layout = QVBoxLayout(main_card)
        card_layout.setContentsMargins(26, 24, 26, 24)
        card_layout.setSpacing(18)

        # Shared Top Brand Header
        head_row = QHBoxLayout()
        head_row.setSpacing(14)

        g_icon = QLabel()
        g_icon.setFixedSize(48, 48)
        g_icon.setPixmap(make_google_g_pixmap(48))
        g_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        self.header_title = QLabel("Google Drive & Google Sheets")
        self.header_title.setProperty("role", "sectionTitle")
        self.header_subtitle = QLabel(
            "Penyimpanan otomatis data produk dan screenshot hasil collection."
        )
        self.header_subtitle.setProperty("role", "mutedText")
        self.header_subtitle.setWordWrap(True)
        title_col.addWidget(self.header_title)
        title_col.addWidget(self.header_subtitle)

        self.connection_badge = QLabel("Google Belum Terhubung")
        self.connection_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        head_row.addWidget(g_icon, alignment=Qt.AlignmentFlag.AlignTop)
        head_row.addLayout(title_col, stretch=1)
        head_row.addWidget(self.connection_badge, alignment=Qt.AlignmentFlag.AlignTop)
        card_layout.addLayout(head_row)

        # Live Progress Banner (visible only while worker is running)
        self.progress_banner = QFrame()
        self.progress_banner.setProperty("cardAlt", True)
        self.progress_banner.setVisible(False)
        prog_layout = QHBoxLayout(self.progress_banner)
        prog_layout.setContentsMargins(16, 12, 16, 12)
        self.progress_stage_label = QLabel("Memproses koneksi Google...")
        self.progress_stage_label.setWordWrap(True)
        prog_layout.addWidget(self.progress_stage_label, stretch=1)
        card_layout.addWidget(self.progress_banner)

        # ==================================================================
        # STATE 1: BELUM TERHUBUNG (Disconnected)
        # ==================================================================
        self.disconnected_frame = QFrame()
        self.disconnected_frame.setProperty("cardAlt", True)
        disc_layout = QVBoxLayout(self.disconnected_frame)
        disc_layout.setContentsMargins(22, 22, 22, 22)
        disc_layout.setSpacing(14)

        self.disconnected_desc_label = QLabel(
            "Hubungkan akun Google Anda untuk mencadangkan data produk ke Google Sheets "
            "dan mengunggah screenshot produk ke Google Drive secara otomatis.\n\n"
            "Cukup klik tombol di bawah, pilih akun Google di browser, lalu izinkan akses — "
            "folder Google Drive dan Spreadsheet akan dibuat otomatis untuk Anda."
        )
        self.disconnected_desc_label.setProperty("role", "mutedText")
        self.disconnected_desc_label.setWordWrap(True)

        disc_btn_row = QHBoxLayout()
        disc_btn_row.setSpacing(10)
        self.connect_btn = self._make_btn(
            "Login Google",
            "primary",
            self.connect_google,
        )
        self.connect_btn.setMinimumHeight(44)
        self.connect_btn.setMinimumWidth(200)
        self.clear_corrupt_btn = self._make_btn(
            "Hapus Sesi Rusak",
            "secondary",
            self.clear_corrupt_session,
        )
        self.clear_corrupt_btn.setMinimumHeight(44)
        self.clear_corrupt_btn.setVisible(False)
        disc_btn_row.addWidget(self.connect_btn)
        disc_btn_row.addWidget(self.clear_corrupt_btn)
        disc_btn_row.addStretch(1)

        self.corrupt_session_banner = QLabel("")
        self.corrupt_session_banner.setWordWrap(True)
        self.corrupt_session_banner.setVisible(False)

        disc_layout.addWidget(self.disconnected_desc_label)
        disc_layout.addWidget(self.corrupt_session_banner)
        disc_layout.addLayout(disc_btn_row)
        card_layout.addWidget(self.disconnected_frame)

        # ==================================================================
        # STATE 2: OAUTH BERHASIL TETAPI SETUP BELUM SELESAI (Setup Incomplete)
        # ==================================================================
        self.setup_incomplete_frame = QFrame()
        self.setup_incomplete_frame.setProperty("cardAlt", True)
        self.setup_incomplete_frame.setVisible(False)
        inc_layout = QVBoxLayout(self.setup_incomplete_frame)
        inc_layout.setContentsMargins(20, 18, 20, 18)
        inc_layout.setSpacing(12)

        inc_title = QLabel("Login Google Berhasil — Persiapan Penyimpanan Belum Selesai")
        inc_title.setStyleSheet("font-size: 14px; font-weight: 700;")
        inc_layout.addWidget(inc_title)

        # Indicators for Login, Drive Setup, Spreadsheet Setup
        self.inc_login_row, self.inc_login_badge = self._make_indicator_row(
            "Status Login Google", "✔ Terhubung"
        )
        self.inc_drive_row, self.inc_drive_badge = self._make_indicator_row(
            "Setup Folder Google Drive", "Belum Selesai"
        )
        self.inc_sheets_row, self.inc_sheets_badge = self._make_indicator_row(
            "Setup Google Spreadsheet", "Belum Selesai"
        )
        inc_layout.addWidget(self.inc_login_row)
        inc_layout.addWidget(self.inc_drive_row)
        inc_layout.addWidget(self.inc_sheets_row)

        self.setup_error_label = QLabel("")
        self.setup_error_label.setWordWrap(True)
        self.setup_error_label.setVisible(False)
        inc_layout.addWidget(self.setup_error_label)

        inc_btns = QHBoxLayout()
        inc_btns.setSpacing(10)
        self.complete_setup_btn = self._make_btn(
            "Selesaikan Setup",
            "primary",
            self.complete_auto_setup,
        )
        self.complete_setup_btn.setMinimumHeight(42)
        self.incomplete_disconnect_btn = self._make_btn(
            "Putuskan Akun Google",
            "secondary",
            self.disconnect_google,
        )
        self.incomplete_disconnect_btn.setMinimumHeight(42)
        inc_btns.addWidget(self.complete_setup_btn)
        inc_btns.addWidget(self.incomplete_disconnect_btn)
        inc_btns.addStretch(1)
        inc_layout.addLayout(inc_btns)
        card_layout.addWidget(self.setup_incomplete_frame)

        # ==================================================================
        # STATE 3: TERHUBUNG & SETUP BERHASIL (Connected & Ready)
        # ==================================================================
        self.ready_frame = QFrame()
        self.ready_frame.setVisible(False)
        ready_layout = QVBoxLayout(self.ready_frame)
        ready_layout.setContentsMargins(0, 0, 0, 0)
        ready_layout.setSpacing(14)

        # Drive Ready Card
        drive_box = QFrame()
        drive_box.setProperty("cardAlt", True)
        drive_box_layout = QHBoxLayout(drive_box)
        drive_box_layout.setContentsMargins(18, 14, 18, 14)
        drive_col = QVBoxLayout()
        drive_col.setSpacing(3)
        drive_cap = QLabel("Folder Google Drive (Screenshot Produk)")
        drive_cap.setProperty("role", "cardLabel")
        self.drive_folder_name_label = QLabel("-")
        self.drive_folder_name_label.setStyleSheet("font-size: 14px; font-weight: 700;")
        drive_col.addWidget(drive_cap)
        drive_col.addWidget(self.drive_folder_name_label)
        self.drive_ready_badge = QLabel("Google Drive Ready")
        drive_box_layout.addLayout(drive_col, stretch=1)
        drive_box_layout.addWidget(
            self.drive_ready_badge, alignment=Qt.AlignmentFlag.AlignVCenter
        )
        ready_layout.addWidget(drive_box)

        # Spreadsheet Ready Card
        sheets_box = QFrame()
        sheets_box.setProperty("cardAlt", True)
        sheets_box_layout = QHBoxLayout(sheets_box)
        sheets_box_layout.setContentsMargins(18, 14, 18, 14)
        sheets_col = QVBoxLayout()
        sheets_col.setSpacing(3)
        sheets_cap = QLabel("Google Spreadsheet (Data Produk & Affiliate Link)")
        sheets_cap.setProperty("role", "cardLabel")
        self.spreadsheet_name_label = QLabel("-")
        self.spreadsheet_name_label.setStyleSheet("font-size: 14px; font-weight: 700;")
        sheets_col.addWidget(sheets_cap)
        sheets_col.addWidget(self.spreadsheet_name_label)
        self.sheets_ready_badge = QLabel("Google Sheets Ready")
        sheets_box_layout.addLayout(sheets_col, stretch=1)
        sheets_box_layout.addWidget(
            self.sheets_ready_badge, alignment=Qt.AlignmentFlag.AlignVCenter
        )
        ready_layout.addWidget(sheets_box)

        self.sync_summary_label = QLabel("Sinkronisasi terakhir: -")
        self.sync_summary_label.setProperty("role", "mutedText")
        ready_layout.addWidget(self.sync_summary_label)

        ready_btns = QHBoxLayout()
        ready_btns.setSpacing(10)
        self.validate_btn = self._make_btn(
            "Cek Koneksi",
            "secondary",
            self.validate_connection,
        )
        self.retry_sync_btn = self._make_btn(
            "Sinkronkan Produk Tertunda",
            "primary",
            self.retry_pending_sync,
        )
        self.disconnect_btn = self._make_btn(
            "Putuskan Akun Google",
            "secondary",
            self.disconnect_google,
        )
        for b in (self.validate_btn, self.retry_sync_btn, self.disconnect_btn):
            b.setMinimumHeight(42)
            ready_btns.addWidget(b)
        ready_btns.addStretch(1)
        ready_layout.addLayout(ready_btns)

        card_layout.addWidget(self.ready_frame)

        # Shared Feedback Pill
        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setVisible(False)
        card_layout.addWidget(self.feedback_label)

        root.addWidget(main_card)
        root.addStretch(1)

    @staticmethod
    def _make_indicator_row(caption: str, initial_badge: str) -> tuple[QWidget, QLabel]:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 2, 0, 2)
        lbl = QLabel(caption)
        lbl.setProperty("role", "cardLabel")
        badge = QLabel(initial_badge)
        row.addWidget(lbl)
        row.addStretch(1)
        row.addWidget(badge)
        return holder, badge

    def _make_btn(
        self, text: str, variant: str, slot: Callable[..., Any]
    ) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("variant", variant)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _checked=False: slot())
        return btn

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        self.refresh_status()
        self._set_feedback(self.feedback_label.text(), self._feedback_variant)

    def _set_feedback(self, message: str, variant: str = "ok") -> None:
        self._feedback_variant = variant
        if not message:
            self.feedback_label.setText("")
            self.feedback_label.setVisible(False)
            return
        self.feedback_label.setText(sanitize_google_ui_text(message))
        self.feedback_label.setStyleSheet(
            format_pill_stylesheet(variant, self._theme_mode)
        )
        self.feedback_label.setVisible(True)

    def _busy_guard_reason(self) -> str:
        if self.is_busy:
            return "Proses koneksi Google sedang berjalan. Mohon tunggu hingga selesai."
        if self._collector_busy_fn is not None and self._collector_busy_fn():
            return "Collect Produk sedang berjalan. Tunggu atau batalkan proses tersebut terlebih dahulu."
        return ""

    def _update_controls_enabled(
        self, report: GoogleIntegrationStatusReport | None = None
    ) -> None:
        busy = self.is_busy
        self.progress_banner.setVisible(busy)
        for b in (
            self.connect_btn,
            self.clear_corrupt_btn,
            self.complete_setup_btn,
            self.incomplete_disconnect_btn,
            self.validate_btn,
            self.retry_sync_btn,
            self.disconnect_btn,
        ):
            b.setEnabled(not busy)

        if not busy and report is not None:
            self.retry_sync_btn.setEnabled(report.pending_sync_count > 0)

    @Slot()
    def refresh_status(self) -> GoogleIntegrationStatusReport:
        """Read local Google auth, Drive folder, and Spreadsheet state without live network calls."""
        report = self._google_service.get_status(verify_live_connections=False)
        auth = report.auth_status

        is_logged_in = bool(
            auth.authenticated
            or (auth.token_present and auth.refreshable and not (auth.expired and not auth.refreshable))
        )
        if auth.status_label in ("Invalid Token", "Expired / Re-auth Required", "Expired"):
            is_logged_in = False

        drive_ok = report.drive_folder_configured
        sheets_ok = report.spreadsheet_configured

        if not is_logged_in:
            self._ui_state = "disconnected"
        elif drive_ok and sheets_ok:
            self._ui_state = "ready"
        else:
            self._ui_state = "setup_incomplete"

        self.disconnected_frame.setVisible(self._ui_state == "disconnected")
        self.setup_incomplete_frame.setVisible(self._ui_state == "setup_incomplete")
        self.ready_frame.setVisible(self._ui_state == "ready")

        # Top connection badge
        if self._transient_badge is not None:
            top_txt, top_var = self._transient_badge
        elif self._ui_state == "ready":
            if self._last_validation_report is not None and self._last_validation_report.overall_status != "Connected":
                top_txt = self._last_validation_report.overall_status
                top_var = "warn" if top_txt == "Timeout" else "err"
            else:
                top_txt, top_var = "✔  Google Connected", "ok"
        elif self._ui_state == "setup_incomplete":
            top_txt, top_var = "●  Setup Belum Selesai", "warn"
        else:
            if auth.status_label == "Invalid Token" and auth.token_present:
                top_txt, top_var = "Sesi Google Rusak", "err"
            elif auth.expired and auth.token_present:
                top_txt, top_var = "Sesi Google Berakhir", "warn"
            else:
                top_txt, top_var = "Google Belum Terhubung", "neutral"

        self.connection_badge.setText(top_txt)
        self.connection_badge.setStyleSheet(
            format_pill_stylesheet(top_var, self._theme_mode)
        )

        # Populate State 1 (Disconnected / Recovery for corrupt or expired local token)
        show_corrupt_recovery = self._ui_state == "disconnected" and bool(auth.token_present)
        show_test_oauth_missing = (
            self._ui_state == "disconnected"
            and not auth.token_present
            and self._google_service.is_test_mode
            and not self._google_service.has_oauth_client_ready()
        )
        self.clear_corrupt_btn.setVisible(show_corrupt_recovery)
        if show_corrupt_recovery:
            if auth.status_label == "Invalid Token":
                banner_msg = (
                    "Sesi Google lokal rusak atau tidak dapat didekripsi sehingga tidak dapat digunakan. "
                    "Klik 'Hapus Sesi Rusak' untuk membersihkan sesi invalid lalu login kembali."
                )
                banner_var = "err"
            else:
                banner_msg = (
                    "Sesi login Google lokal telah berakhir dan tidak dapat diperbarui otomatis. "
                    "Hapus sesi lama atau klik 'Login Google' untuk masuk kembali."
                )
                banner_var = "warn"
            self.corrupt_session_banner.setText(banner_msg)
            self.corrupt_session_banner.setStyleSheet(
                format_pill_stylesheet(banner_var, self._theme_mode)
            )
            self.corrupt_session_banner.setVisible(True)
        elif show_test_oauth_missing:
            self.corrupt_session_banner.setText(
                sanitize_google_ui_text(
                    self._google_service.get_missing_oauth_config_message()
                )
            )
            self.corrupt_session_banner.setStyleSheet(
                format_pill_stylesheet("warn", self._theme_mode)
            )
            self.corrupt_session_banner.setVisible(True)
        else:
            self.corrupt_session_banner.setText("")
            self.corrupt_session_banner.setVisible(False)

        # Populate State 2 (Setup Incomplete)
        if self._ui_state == "setup_incomplete":
            self.inc_login_badge.setText("✔ Login Berhasil")
            self.inc_login_badge.setStyleSheet(
                format_pill_stylesheet("ok", self._theme_mode)
            )
            if drive_ok:
                self.inc_drive_badge.setText(
                    f"✔ Siap ({sanitize_google_ui_text(report.drive_folder_name)})"
                )
                self.inc_drive_badge.setStyleSheet(
                    format_pill_stylesheet("ok", self._theme_mode)
                )
            else:
                self.inc_drive_badge.setText(
                    "✕ Gagal" if self._last_setup_error else "⏳ Belum Disiapkan"
                )
                self.inc_drive_badge.setStyleSheet(
                    format_pill_stylesheet(
                        "err" if self._last_setup_error else "warn",
                        self._theme_mode,
                    )
                )

            if sheets_ok:
                self.inc_sheets_badge.setText(
                    f"✔ Siap ({sanitize_google_ui_text(report.spreadsheet_title)})"
                )
                self.inc_sheets_badge.setStyleSheet(
                    format_pill_stylesheet("ok", self._theme_mode)
                )
            else:
                self.inc_sheets_badge.setText(
                    "✕ Gagal" if self._last_setup_error else "⏳ Belum Disiapkan"
                )
                self.inc_sheets_badge.setStyleSheet(
                    format_pill_stylesheet(
                        "err" if self._last_setup_error else "warn",
                        self._theme_mode,
                    )
                )

            if self._last_setup_error:
                self.setup_error_label.setText(
                    sanitize_google_ui_text(self._last_setup_error)
                )
                self.setup_error_label.setStyleSheet(
                    format_pill_stylesheet("err", self._theme_mode)
                )
                self.setup_error_label.setVisible(True)
            else:
                self.setup_error_label.setVisible(False)

        # Populate State 3 (Connected & Ready)
        if self._ui_state == "ready":
            self.drive_folder_name_label.setText(
                sanitize_google_ui_text(report.drive_folder_name)
                or "Shopee Product Collector"
            )
            self.spreadsheet_name_label.setText(
                sanitize_google_ui_text(report.spreadsheet_title)
                or "Shopee Affiliate Product Collection"
            )

            vrep = self._last_validation_report
            drive_bad = vrep is not None and any(
                k in vrep.drive_status.lower() for k in ("fail", "timeout", "error")
            )
            sheets_bad = vrep is not None and any(
                k in vrep.sheets_status.lower() for k in ("fail", "timeout", "error")
            )

            self.drive_ready_badge.setText(
                "✕ Perlu Cek Drive" if drive_bad else "✔ Google Drive Ready"
            )
            self.drive_ready_badge.setStyleSheet(
                format_pill_stylesheet("err" if drive_bad else "ok", self._theme_mode)
            )

            self.sheets_ready_badge.setText(
                "✕ Perlu Cek Sheets" if sheets_bad else "✔ Google Sheets Ready"
            )
            self.sheets_ready_badge.setStyleSheet(
                format_pill_stylesheet("err" if sheets_bad else "ok", self._theme_mode)
            )

            self.sync_summary_label.setText(
                f"Sinkronisasi terakhir: {report.last_sync_at or '-'}   •   "
                f"Produk tertunda: {report.pending_sync_count}"
            )

        self._update_controls_enabled(report)
        return report

    # ------------------------------------------------------------------ Actions
    @Slot()
    def connect_google(self) -> bool:
        """Start 1-Click Google OAuth browser login + automatic Drive & Spreadsheet setup."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        if not self._google_service.has_oauth_client_ready():
            msg = (
                self._google_service.get_missing_oauth_config_message()
                if self._google_service.is_test_mode
                else "Konfigurasi OAuth Google aplikasi belum tersedia pada instalasi ini."
            )
            self._set_feedback(msg, "err")
            return False

        self._last_validation_report = None
        self._last_setup_error = ""
        self._transient_badge = ("Menghubungkan...", "warn")
        self.progress_stage_label.setText(
            "Membuka browser untuk login Google... Silakan pilih akun dan izinkan akses."
        )
        self._set_feedback("", "neutral")
        self.refresh_status()

        open_br = self._oauth_open_browser
        timeout_s = self._oauth_timeout_seconds
        self._start_task(
            "connect_and_setup",
            lambda on_stage: self._google_service.connect_and_auto_setup(
                open_browser=open_br,
                timeout_seconds=timeout_s,
                on_stage=on_stage,
            ),
        )
        return True

    @Slot()
    def complete_auto_setup(self) -> bool:
        """Complete or retry automatic Drive folder & Spreadsheet provisioning."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        self._last_setup_error = ""
        self._transient_badge = ("Menyiapkan...", "warn")
        self.progress_stage_label.setText(
            "Menyiapkan folder Google Drive dan Google Spreadsheet otomatis..."
        )
        self._set_feedback("", "neutral")
        self.refresh_status()

        self._start_task(
            "auto_setup",
            lambda on_stage: self._google_service.run_auto_setup(on_stage=on_stage),
        )
        return True

    @Slot()
    def validate_connection(self) -> bool:
        """Check live connectivity to OAuth, Google Drive folder, and Google Spreadsheet."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        self._transient_badge = ("Memeriksa...", "warn")
        self.progress_stage_label.setText(
            "Memeriksa akses ke Google Drive dan Google Spreadsheet..."
        )
        self._set_feedback("", "neutral")
        self.refresh_status()

        self._start_task(
            "validate",
            lambda _on_stage: self._google_service.validate_connection(),
        )
        return True

    @Slot()
    def retry_pending_sync(self) -> bool:
        """Synchronize unsynced local products to Google Drive & Google Sheets."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        ready, not_ready_msg = self._google_service.is_ready_for_sync()
        if not ready:
            self._set_feedback(sanitize_google_ui_text(not_ready_msg), "warn")
            return False

        self._transient_badge = ("Menyinkronkan...", "warn")
        self.progress_stage_label.setText(
            "Mengunggah screenshot ke Drive dan mencatat produk ke Spreadsheet..."
        )
        self._set_feedback("", "neutral")
        self.refresh_status()

        self._start_task(
            "retry_sync",
            lambda _on_stage: self._google_service.retry_pending_sync(),
        )
        return True

    @Slot()
    def clear_corrupt_session(self) -> bool:
        """Delete unreadable/corrupt local Google token without deleting local products, screenshots, or Shopee data."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        if not self._google_service.has_token_file():
            self.refresh_status()
            self._set_feedback("Tidak ada sesi Google lokal yang perlu dibersihkan.", "neutral")
            return False

        try:
            self._google_service.clear_corrupt_session()
            self._last_validation_report = None
            self._last_setup_error = ""
            self.refresh_status()
            self.google_changed.emit()
            self._set_feedback(
                "✔ Sesi Google yang rusak berhasil dihapus. Data lokal dan Shopee tetap aman — silakan klik 'Login Google' untuk masuk kembali.",
                "ok",
            )
            return True
        except Exception as exc:  # noqa: BLE001
            self._set_feedback(
                f"Gagal menghapus sesi Google rusak: {sanitize_google_ui_text(exc)}",
                "err",
            )
            return False

    @Slot()
    def disconnect_google(self) -> bool:
        """Confirm with user and revoke/delete local Google OAuth token cleanly."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        if not self._google_service.has_token_file():
            self._set_feedback("Akun Google saat ini belum terhubung.", "warn")
            return False

        confirmed = self._confirm_fn(
            "Putuskan Akun Google?",
            "Memutuskan koneksi akan menghapus sesi login Google dan membersihkan konfigurasi "
            "ID Drive/Spreadsheet dari komputer ini hingga Anda login kembali.\n\n"
            "Data produk lokal, pending sync, screenshot di komputer, data Shopee, serta file yang sudah "
            "tersimpan di Google Drive & Google Sheets Anda TIDAK dihapus.\n\n"
            "Putuskan koneksi sekarang?",
        )
        if not confirmed:
            self._set_feedback("Pemutusan akun Google dibatalkan.", "neutral")
            return False

        self._transient_badge = ("Memutuskan...", "warn")
        self.progress_stage_label.setText("Menghapus sesi login Google dan membersihkan metadata lokal...")
        self.refresh_status()

        self._start_task(
            "disconnect",
            lambda _on_stage: self._google_service.disconnect_account(revoke_remote=True),
        )
        return True

    # ------------------------------------------------------------------ Worker Lifecycle
    def _start_task(
        self,
        kind: str,
        task_fn: Callable[[Callable[[str], None]], Any],
    ) -> None:
        thread = QThread(self)
        worker = GoogleTaskWorker(kind, task_fn)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.stage_changed.connect(self._on_worker_stage_changed)
        worker.task_succeeded.connect(self._on_task_succeeded)
        worker.task_failed.connect(self._on_task_failed)
        worker.worker_done.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_thread_cleaned_up)

        self._busy_kind = kind
        self._worker = worker
        self._thread = thread
        self._update_controls_enabled()
        thread.start()

    @Slot(str)
    def _on_worker_stage_changed(self, stage_msg: str) -> None:
        self.progress_stage_label.setText(stage_msg)

    @Slot(str, object)
    def _on_task_succeeded(self, kind: str, result: object) -> None:
        self._transient_badge = None
        self._busy_kind = None

        if kind == "connect_and_setup":
            outcome: GoogleConnectAndSetupOutcome = result  # type: ignore[assignment]
            self._last_validation_report = None
            if not outcome.auth_status.authenticated:
                self._set_feedback(
                    f"Login Google belum selesai ({sanitize_google_ui_text(outcome.auth_status.status_label)}).",
                    "warn",
                )
            elif outcome.auto_setup.success:
                self._last_setup_error = ""
                self._set_feedback(
                    "✔ Google terhubung! Folder Drive dan Spreadsheet siap digunakan.",
                    "ok",
                )
            else:
                self._last_setup_error = outcome.auto_setup.error_message
                self._set_feedback(
                    "Login Google berhasil, namun persiapan otomatis belum selesai. Klik 'Selesaikan Setup'.",
                    "warn",
                )
        elif kind == "auto_setup":
            setup_res: GoogleAutoSetupResult = result  # type: ignore[assignment]
            self._last_validation_report = None
            if setup_res.success:
                self._last_setup_error = ""
                self._set_feedback(
                    "✔ Folder Google Drive dan Spreadsheet berhasil disiapkan.",
                    "ok",
                )
            else:
                self._last_setup_error = setup_res.error_message
                self._set_feedback(
                    sanitize_google_ui_text(setup_res.error_message),
                    "err",
                )
        elif kind == "validate":
            vrep: GoogleValidationReport = result  # type: ignore[assignment]
            self._last_validation_report = vrep
            if vrep.overall_status == "Connected":
                self._set_feedback(
                    "✔ Koneksi Google Drive dan Google Sheets aktif dan siap digunakan.",
                    "ok",
                )
            else:
                self._set_feedback(
                    f"Pemeriksaan koneksi: {sanitize_google_ui_text(vrep.detail_message)}",
                    "warn" if vrep.overall_status == "Timeout" else "err",
                )
        elif kind == "retry_sync":
            sync_sum: GoogleSyncSummary = result  # type: ignore[assignment]
            if sync_sum.total_candidates == 0:
                self._set_feedback(
                    "Seluruh produk lokal sudah tersinkronisasi.", "ok"
                )
            elif sync_sum.drive_failed == 0 and sync_sum.sheets_failed == 0:
                self._set_feedback(
                    f"✔ Sinkronisasi berhasil: {sync_sum.drive_uploaded} gambar ke Drive, "
                    f"{sync_sum.sheets_written} baris ke Sheets.",
                    "ok",
                )
            else:
                self._set_feedback(
                    f"Sinkronisasi selesai sebagian (Berhasil Sheets: {sync_sum.sheets_written}, "
                    f"Gagal Drive: {sync_sum.drive_failed}, Gagal Sheets: {sync_sum.sheets_failed}).",
                    "warn",
                )
        elif kind == "disconnect":
            rep: GoogleIntegrationStatusReport | None = (
                result if isinstance(result, GoogleIntegrationStatusReport) else None
            )
            self._last_validation_report = None
            self._last_setup_error = ""
            disc_msg = (
                rep.disconnect_message
                if rep is not None and rep.disconnect_message
                else "Akun Google berhasil diputuskan dari aplikasi ini."
            )
            disc_var = "warn" if (rep is not None and rep.remote_revoked is False) else "ok"
            self._set_feedback(disc_msg, disc_var)

        self.refresh_status()
        self.google_changed.emit()

    @Slot(str, str, str)
    def _on_task_failed(self, kind: str, category: str, message: str) -> None:
        safe = sanitize_google_ui_text(message)
        self._transient_badge = None
        self._busy_kind = None

        if kind == "connect_and_setup":
            if category == "cancelled":
                self._set_feedback("Login Google dibatalkan oleh pengguna.", "warn")
            elif category == "timeout":
                self._set_feedback(
                    "Waktu tunggu login Google di browser habis. Silakan coba kembali.",
                    "warn",
                )
            else:
                self._set_feedback(f"Login Google gagal: {safe}", "err")
        elif kind == "auto_setup":
            self._last_setup_error = safe
            self._set_feedback(safe, "err")
        elif kind == "validate":
            self._set_feedback(f"Pemeriksaan koneksi gagal: {safe}", "err")
        elif kind == "retry_sync":
            self._set_feedback(f"Sinkronisasi tertunda gagal: {safe}", "err")
        else:
            self._set_feedback(f"Gagal memutuskan akun Google: {safe}", "err")

        self.refresh_status()
        self.google_changed.emit()

    @Slot()
    def _on_thread_cleaned_up(self) -> None:
        self._worker = None
        self._thread = None
        self._busy_kind = None
        self._update_controls_enabled()

    def shutdown_worker_safely(self, wait_ms: int = 5000) -> None:
        thread = self._thread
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
        _ORPHANED_GOOGLE_THREADS.append(thread)

        def _release(t: QThread = thread) -> None:
            if t in _ORPHANED_GOOGLE_THREADS:
                _ORPHANED_GOOGLE_THREADS.remove(t)

        thread.finished.connect(_release)
