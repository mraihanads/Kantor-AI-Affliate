"""Google Integration management page: OAuth credentials, Connect, read-only Validation, Spreadsheet/Drive config, and Disconnect."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from integrations.google_auth import GoogleAuthStatus, sanitize_google_error
from integrations.google_manager import GoogleIntegrationStatusReport
from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet
from services.google_service import (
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
from utils.validator import (
    extract_or_validate_drive_folder_id,
    extract_or_validate_spreadsheet_id,
)

# Prevent Qt from destroying a running QThread if MainWindow closes while OAuth server/API call is active.
_ORPHANED_GOOGLE_THREADS: list[QThread] = []


def sanitize_google_ui_text(raw: object) -> str:
    """Apply both Google secret redaction and GUI log sanitization."""
    return sanitize_gui_log_text(sanitize_google_error(raw))


def classify_google_status_variant(label: str) -> str:
    low = (label or "").strip().lower()
    if low.startswith("connected") or low in ("valid", "configured", "ready"):
        return "ok"
    if any(
        marker in low
        for marker in (
            "expired",
            "failed",
            "invalid",
            "unknown error",
            "blocked",
        )
    ):
        return "err"
    if any(
        marker in low
        for marker in (
            "timeout",
            "connecting",
            "validating",
            "disconnecting",
            "waiting",
            "missing",
            "not connected",
            "not configured",
        )
    ):
        return "warn"
    return "neutral"


def _categorize_google_exception(exc: BaseException) -> str:
    if is_timeout_related_error(exc):
        return "timeout"
    cause = getattr(exc, "__cause__", None)
    if isinstance(cause, KeyboardInterrupt):
        return "cancelled"
    low = str(exc or "").lower()
    if "dibatalkan" in low or "cancelled" in low or "canceled" in low:
        return "cancelled"
    if isinstance(exc, (GoogleAuthError, GoogleIntegrationError, InvalidInputError, SessionSecurityError)):
        return "failed"
    return "unknown"


class GoogleTaskWorker(QObject):
    """Executes blocking Google OAuth / API validation / Disconnect tasks on a dedicated QThread."""

    task_succeeded = Signal(str, object)
    task_failed = Signal(str, str, str)  # (kind, category, sanitized_message)
    worker_done = Signal()

    def __init__(self, kind: str, task_fn: Callable[[], Any]) -> None:
        super().__init__()
        self._kind = kind
        self._task_fn = task_fn

    @Slot()
    def run(self) -> None:
        try:
            res = self._task_fn()
            self.task_succeeded.emit(self._kind, res)
        except Exception as exc:  # noqa: BLE001
            category = _categorize_google_exception(exc)
            safe_msg = sanitize_google_ui_text(exc)
            self.task_failed.emit(self._kind, category, safe_msg)
        finally:
            self.worker_done.emit()


class GooglePage(QWidget):
    """Desktop Google Integration page backed strictly by `GoogleService` and `ConfigService`.

    Never exposes `client_secret`, `access_token`, `refresh_token`, or raw JSON files.
    """

    google_changed = Signal()

    def __init__(
        self,
        google_service: GoogleService,
        theme_mode: ThemeMode = "dark",
        collector_busy_fn: Callable[[], bool] | None = None,
        file_picker: Callable[[], str] | None = None,
        confirm_fn: Callable[[str, str], bool] | None = None,
        oauth_open_browser: bool = True,
        oauth_timeout_seconds: int = 180,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._google_service = google_service
        self._theme_mode: ThemeMode = theme_mode
        self._collector_busy_fn = collector_busy_fn
        self._file_picker = file_picker or self._default_file_picker
        self._confirm_fn = confirm_fn or self._default_confirm
        self._oauth_open_browser = oauth_open_browser
        self._oauth_timeout_seconds = oauth_timeout_seconds

        self._thread: QThread | None = None
        self._worker: GoogleTaskWorker | None = None
        self._busy_kind: str | None = None
        self._last_validation_report: GoogleValidationReport | None = None
        self._transient_badge: tuple[str, str] | None = None
        self._feedback_variant: str = "neutral"

        self._build_ui()
        self.refresh_status()

    @property
    def is_busy(self) -> bool:
        return self._busy_kind is not None or self._thread is not None

    @property
    def activity_log_text(self) -> str:
        return self.activity_log.toPlainText()

    def _default_file_picker(self) -> str:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Pilih file OAuth 2.0 Desktop Credentials (google_credentials.json)",
            "",
            "Google OAuth Credentials (*.json);;Semua file (*)",
        )
        return path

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
        outer.addWidget(scroll)

        container = QWidget()
        scroll.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(24, 20, 24, 22)
        root.setSpacing(14)

        # 1. Connection Status & Actions Card
        status_card = QFrame()
        status_card.setProperty("card", True)
        sc_layout = QVBoxLayout(status_card)
        sc_layout.setContentsMargins(20, 16, 20, 16)
        sc_layout.setSpacing(12)

        head_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        sec_title = QLabel("Google Connection & OAuth Status")
        sec_title.setProperty("role", "sectionTitle")
        sec_sub = QLabel(
            "Kelola kredensial OAuth 2.0 Desktop App, koneksi Google Drive, dan Google Sheets secara aman. "
            "Token maupun client secret tidak pernah ditampilkan."
        )
        sec_sub.setProperty("role", "mutedText")
        sec_sub.setWordWrap(True)
        title_col.addWidget(sec_title)
        title_col.addWidget(sec_sub)

        self.connection_badge = QLabel("-")
        self.connection_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        head_row.addLayout(title_col, stretch=1)
        head_row.addWidget(self.connection_badge)
        sc_layout.addLayout(head_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        def _row(r: int, c: int, caption: str) -> QLabel:
            cap = QLabel(caption)
            cap.setProperty("role", "cardLabel")
            val = QLabel("-")
            val.setWordWrap(True)
            grid.addWidget(cap, r, c * 2, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(val, r, c * 2 + 1, Qt.AlignmentFlag.AlignTop)
            return val

        self.overall_status_value = _row(0, 0, "Google Connection Status")
        self.credential_status_value = _row(0, 1, "Credential Status")
        self.oauth_status_value = _row(1, 0, "OAuth Status")
        self.drive_status_value = _row(1, 1, "Google Drive Status")
        self.sheets_status_value = _row(2, 0, "Google Sheets Status")
        self.last_validation_value = _row(2, 1, "Last Validation")
        self.last_sync_value = _row(3, 0, "Last Sync")
        self.detail_note_value = _row(3, 1, "Validation Summary")
        sc_layout.addLayout(grid)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.import_cred_btn = self._make_btn(
            "Import Credentials", "secondary", self.import_credentials
        )
        self.connect_btn = self._make_btn(
            "Connect Google", "primary", self.connect_google
        )
        self.validate_btn = self._make_btn(
            "Validate Connection", "secondary", self.validate_connection
        )
        self.refresh_btn = self._make_btn(
            "Refresh Status", "secondary", self.refresh_status
        )
        self.disconnect_btn = self._make_btn(
            "Disconnect", "secondary", self.disconnect_google
        )

        for b in (
            self.import_cred_btn,
            self.connect_btn,
            self.validate_btn,
            self.refresh_btn,
            self.disconnect_btn,
        ):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        sc_layout.addLayout(btn_row)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setVisible(False)
        sc_layout.addWidget(self.feedback_label)

        root.addWidget(status_card)

        # 2. Target Configuration Card (Spreadsheet ID & Drive Folder ID)
        cfg_card = QFrame()
        cfg_card.setProperty("cardAlt", True)
        cfg_layout = QVBoxLayout(cfg_card)
        cfg_layout.setContentsMargins(20, 16, 20, 16)
        cfg_layout.setSpacing(12)

        cfg_title = QLabel("Target Spreadsheet & Drive Folder Configuration")
        cfg_title.setProperty("role", "sectionTitle")
        cfg_sub = QLabel(
            "Masukkan Spreadsheet ID (atau URL Google Sheets) dan Drive Folder ID target. "
            "Penyimpanan konfigurasi bersifat lokal dan tidak melakukan penulisan uji coba ke dokumen Anda."
        )
        cfg_sub.setProperty("role", "mutedText")
        cfg_sub.setWordWrap(True)
        cfg_layout.addWidget(cfg_title)
        cfg_layout.addWidget(cfg_sub)

        # --- Spreadsheet Target Row ---
        sheet_head = QHBoxLayout()
        sheet_lbl = QLabel("Google Spreadsheet Target")
        sheet_lbl.setProperty("role", "cardLabel")
        self.spreadsheet_status_badge = QLabel("Not Configured")
        sheet_head.addWidget(sheet_lbl)
        sheet_head.addStretch(1)
        sheet_head.addWidget(self.spreadsheet_status_badge)
        cfg_layout.addLayout(sheet_head)

        sheet_row = QHBoxLayout()
        sheet_row.setSpacing(10)
        self.spreadsheet_input = QLineEdit()
        self.spreadsheet_input.setPlaceholderText(
            "Contoh: 1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms atau URL Google Sheets"
        )
        self.spreadsheet_input.returnPressed.connect(self.save_spreadsheet_config)

        self.save_spreadsheet_btn = self._make_btn(
            "Save Spreadsheet", "primary", self.save_spreadsheet_config
        )
        self.clear_spreadsheet_btn = self._make_btn(
            "Clear Spreadsheet", "secondary", self.clear_spreadsheet_config
        )
        sheet_row.addWidget(self.spreadsheet_input, stretch=1)
        sheet_row.addWidget(self.save_spreadsheet_btn)
        sheet_row.addWidget(self.clear_spreadsheet_btn)
        cfg_layout.addLayout(sheet_row)

        # --- Drive Folder Target Row ---
        drive_head = QHBoxLayout()
        drive_lbl = QLabel("Google Drive Folder Target (Screenshot Upload)")
        drive_lbl.setProperty("role", "cardLabel")
        self.drive_folder_status_badge = QLabel("Not Configured")
        drive_head.addWidget(drive_lbl)
        drive_head.addStretch(1)
        drive_head.addWidget(self.drive_folder_status_badge)
        cfg_layout.addLayout(drive_head)

        drive_row = QHBoxLayout()
        drive_row.setSpacing(10)
        self.drive_folder_input = QLineEdit()
        self.drive_folder_input.setPlaceholderText(
            "Contoh: 1A2B3C4D5E6F7G8H9I0J atau URL Folder Google Drive"
        )
        self.drive_folder_input.returnPressed.connect(self.save_drive_folder_config)

        self.save_drive_btn = self._make_btn(
            "Save Drive Folder", "secondary", self.save_drive_folder_config
        )
        self.clear_drive_btn = self._make_btn(
            "Clear Drive Folder", "secondary", self.clear_drive_folder_config
        )
        drive_row.addWidget(self.drive_folder_input, stretch=1)
        drive_row.addWidget(self.save_drive_btn)
        drive_row.addWidget(self.clear_drive_btn)
        cfg_layout.addLayout(drive_row)

        root.addWidget(cfg_card)

        # 3. Google Integration Activity Log Card
        log_card = QFrame()
        log_card.setProperty("card", True)
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(20, 14, 20, 16)
        log_layout.setSpacing(8)

        log_title = QLabel("Aktivitas Integrasi Google")
        log_title.setProperty("role", "sectionTitle")
        self.activity_log = QPlainTextEdit()
        self.activity_log.setReadOnly(True)
        self.activity_log.setMaximumBlockCount(300)
        self.activity_log.setPlaceholderText(
            "Belum ada aktivitas integrasi Google pada sesi aplikasi ini."
        )
        self.activity_log.setMinimumHeight(115)

        log_layout.addWidget(log_title)
        log_layout.addWidget(self.activity_log, stretch=1)
        root.addWidget(log_card, stretch=1)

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

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.activity_log.appendPlainText(f"{stamp}  {sanitize_google_ui_text(message)}")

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
            return "Operasi Google lain masih berjalan. Mohon tunggu hingga selesai."
        if self._collector_busy_fn is not None and self._collector_busy_fn():
            return "Product Collector sedang berjalan. Tunggu atau batalkan proses tersebut terlebih dahulu."
        return ""

    def _update_controls_enabled(
        self, report: GoogleIntegrationStatusReport | None = None
    ) -> None:
        busy = self.is_busy
        for b in (
            self.import_cred_btn,
            self.connect_btn,
            self.validate_btn,
            self.refresh_btn,
            self.disconnect_btn,
            self.save_spreadsheet_btn,
            self.clear_spreadsheet_btn,
            self.save_drive_btn,
            self.clear_drive_btn,
        ):
            b.setEnabled(not busy)

        self.spreadsheet_input.setEnabled(not busy)
        self.drive_folder_input.setEnabled(not busy)

        if not busy and report is not None:
            self.clear_spreadsheet_btn.setEnabled(report.spreadsheet_configured)
            self.clear_drive_btn.setEnabled(report.drive_folder_configured)

    def _compute_credential_display(self, auth: GoogleAuthStatus) -> str:
        if not auth.credentials_file_present:
            return "Credentials Missing"
        if not auth.credentials_file_valid:
            return "Invalid Credentials File"
        perm = "Protected" if auth.permissions_protected else "Unverified ACL"
        return f"Valid OAuth Desktop ({perm})"

    def _compute_overall_status_from_report(
        self, report: GoogleIntegrationStatusReport
    ) -> str:
        if self._transient_badge is not None:
            return self._transient_badge[0]
        if self._last_validation_report is not None:
            return self._last_validation_report.overall_status

        auth = report.auth_status
        if not auth.credentials_file_present:
            return "Credentials Missing"
        if not auth.credentials_file_valid:
            return "Validation Failed"
        if not auth.token_present:
            return "Not Connected"
        if auth.expired and not auth.refreshable:
            return "Authentication Expired"
        if auth.authenticated or auth.refreshable:
            return "Connected"
        return "Not Connected"

    @Slot()
    def refresh_status(self) -> GoogleIntegrationStatusReport:
        """Read local Google OAuth, Drive, and Sheets status without making live API calls."""
        report = self._google_service.get_status(verify_live_connections=False)
        auth = report.auth_status

        overall = self._compute_overall_status_from_report(report)
        badge_variant = (
            self._transient_badge[1]
            if self._transient_badge is not None
            else classify_google_status_variant(overall)
        )
        self.connection_badge.setText(overall)
        self.connection_badge.setStyleSheet(
            format_pill_stylesheet(badge_variant, self._theme_mode)
        )

        self.overall_status_value.setText(overall)
        self.credential_status_value.setText(self._compute_credential_display(auth))

        if self._last_validation_report is not None and self._transient_badge is None:
            vrep = self._last_validation_report
            self.oauth_status_value.setText(sanitize_google_ui_text(vrep.oauth_status))
            self.drive_status_value.setText(sanitize_google_ui_text(vrep.drive_status))
            self.sheets_status_value.setText(sanitize_google_ui_text(vrep.sheets_status))
            self.detail_note_value.setText(sanitize_google_ui_text(vrep.detail_message))
        else:
            oauth_lbl = (
                "Authentication Expired"
                if (auth.expired and not auth.refreshable)
                else auth.status_label
            )
            self.oauth_status_value.setText(sanitize_google_ui_text(oauth_lbl))
            self.drive_status_value.setText(
                sanitize_google_ui_text(report.drive_connection_status)
            )
            self.sheets_status_value.setText(
                sanitize_google_ui_text(report.sheets_connection_status)
            )
            self.detail_note_value.setText(sanitize_google_ui_text(auth.detail_message))

        self.last_validation_value.setText(report.last_validated_at or "-")
        self.last_sync_value.setText(
            f"{report.last_sync_at or '-'}  •  Pending: {report.pending_sync_count} produk"
        )

        # Spreadsheet & Drive configuration pills (masked IDs, never full URLs)
        sheet_var = "ok" if report.spreadsheet_configured else "neutral"
        self.spreadsheet_status_badge.setText(report.spreadsheet_display)
        self.spreadsheet_status_badge.setStyleSheet(
            format_pill_stylesheet(sheet_var, self._theme_mode)
        )

        drive_var = "ok" if report.drive_folder_configured else "neutral"
        self.drive_folder_status_badge.setText(report.drive_folder_display)
        self.drive_folder_status_badge.setStyleSheet(
            format_pill_stylesheet(drive_var, self._theme_mode)
        )

        self._update_controls_enabled(report)
        return report

    # ------------------------------------------------------------------ Credential Import
    @Slot()
    def import_credentials(self) -> bool:
        """Select, strictly validate, confirm replacement if needed, and import OAuth Desktop JSON."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        chosen = (self._file_picker() or "").strip()
        if not chosen:
            self._log("Impor credentials dibatalkan: tidak ada file yang dipilih.")
            return False

        try:
            self._google_service.validate_import_credentials_source(chosen)
        except (GoogleAuthError, InvalidInputError, SessionSecurityError) as exc:
            safe = sanitize_google_ui_text(exc)
            self._set_feedback(f"File credentials ditolak: {safe}", "err")
            self._log(f"Impor credentials ditolak (validasi gagal): {safe}")
            return False
        except OSError:
            self._set_feedback("File credentials tidak dapat dibaca.", "err")
            self._log("Impor credentials ditolak: berkas tidak dapat dibaca.")
            return False
        except Exception as exc:  # noqa: BLE001
            safe = sanitize_google_ui_text(exc)
            self._set_feedback(f"File credentials ditolak: {safe}", "err")
            self._log(f"Impor credentials ditolak: {safe}")
            return False

        if self._google_service.has_credentials_file():
            confirmed = self._confirm_fn(
                "Ganti Credentials Google?",
                "File 'google_credentials.json' sudah tersedia di penyimpanan aplikasi. "
                "Mengganti file dengan Client OAuth berbeda juga akan membersihkan token login lama.\n\n"
                "Lanjutkan penggantian credentials?",
            )
            if not confirmed:
                self._set_feedback(
                    "Penggantian credentials dibatalkan. File lama tetap dipertahankan.",
                    "warn",
                )
                self._log("Impor credentials dibatalkan oleh admin pada konfirmasi overwrite.")
                return False

        try:
            self._google_service.import_credentials_file(chosen)
        except Exception as exc:  # noqa: BLE001
            safe = sanitize_google_ui_text(exc)
            self._set_feedback(f"Gagal mengimpor credentials: {safe}", "err")
            self._log(f"Impor credentials gagal: {safe}")
            return False

        self._last_validation_report = None
        self._transient_badge = None
        self.refresh_status()
        self._set_feedback(
            "File OAuth Desktop credentials berhasil diimpor secara aman. Klik 'Connect Google' untuk login.",
            "ok",
        )
        self._log("Credentials OAuth Desktop berhasil diimpor ke direktori aman aplikasi.")
        self.google_changed.emit()
        return True

    # ------------------------------------------------------------------ Connect OAuth
    @Slot()
    def connect_google(self) -> bool:
        """Run OAuth 2.0 Desktop browser flow asynchronously without freezing the GUI."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        pre_status = self._google_service.get_status(verify_live_connections=False).auth_status
        if not pre_status.credentials_file_present:
            self._last_validation_report = None
            self.refresh_status()
            self._set_feedback(
                "Credentials belum tersedia. Impor file 'google_credentials.json' terlebih dahulu.",
                "warn",
            )
            self._log("Connect Google dilewati: credentials belum diimpor.")
            return False

        if not pre_status.credentials_file_valid:
            self._last_validation_report = None
            self.refresh_status()
            self._set_feedback(
                f"File credentials tidak valid: {sanitize_google_ui_text(pre_status.detail_message)}",
                "err",
            )
            self._log("Connect Google ditolak: file credentials tidak valid.")
            return False

        self._last_validation_report = None
        self._transient_badge = ("Connecting...", "warn")
        self.refresh_status()
        self._set_feedback(
            "Menunggu penyelesaian otorisasi Google OAuth di browser...", "warn"
        )
        self._log("Memulai alur OAuth 2.0 Desktop App di thread terpisah...")

        open_br = self._oauth_open_browser
        timeout_s = self._oauth_timeout_seconds
        self._start_task(
            "connect",
            lambda: self._google_service.connect_account(
                open_browser=open_br,
                timeout_seconds=timeout_s,
            ),
        )
        return True

    # ------------------------------------------------------------------ Validate Connection
    @Slot()
    def validate_connection(self) -> bool:
        """Asynchronously validate OAuth, Google Drive API, and Google Sheets API (read-only)."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        self._transient_badge = ("Validating...", "warn")
        self.refresh_status()
        self._set_feedback(
            "Memvalidasi autentikasi OAuth, Google Drive API, dan Google Sheets API...",
            "warn",
        )
        self._log("Validasi koneksi Google (read-only) dimulai...")
        self._start_task("validate", self._google_service.validate_connection)
        return True

    # ------------------------------------------------------------------ Disconnect
    @Slot()
    def disconnect_google(self) -> bool:
        """Confirm with admin and remove local OAuth token without deleting credentials or data."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        if not self._google_service.has_token_file():
            self._set_feedback(
                "Akun Google saat ini belum terhubung (tidak ada token OAuth aktif).",
                "warn",
            )
            return False

        confirmed = self._confirm_fn(
            "Putuskan Koneksi Akun Google?",
            "Memutuskan koneksi akan menghapus token sesi OAuth lokal ('google_token.json') sehingga "
            "sinkronisasi otomatis ke Google Drive dan Sheets berhenti hingga Anda menghubungkan ulang akun.\n\n"
            "File 'google_credentials.json', konfigurasi Spreadsheet/Drive, database produk SQLite, "
            "screenshot, dan sesi Shopee TIDAK dihapus.\n\n"
            "Lanjutkan pemutusan koneksi?",
        )
        if not confirmed:
            self._set_feedback("Pemutusan koneksi dibatalkan.", "warn")
            self._log("Disconnect Google dibatalkan oleh admin.")
            return False

        self._transient_badge = ("Disconnecting...", "warn")
        self.refresh_status()
        self._log("Memutuskan sesi OAuth Google lokal...")
        self._start_task("disconnect", self._google_service.disconnect_account)
        return True

    # ------------------------------------------------------------------ Spreadsheet & Drive Config
    @Slot()
    def save_spreadsheet_config(self) -> bool:
        """Validate Spreadsheet ID/URL, confirm replacement if needed, and save to user config."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        raw_val = self.spreadsheet_input.text().strip()
        try:
            clean_id = extract_or_validate_spreadsheet_id(raw_val)
        except InvalidInputError as exc:
            safe = sanitize_google_ui_text(exc)
            self._set_feedback(safe, "err")
            self._log(f"Validasi Spreadsheet ID gagal: {safe}")
            return False

        existing_id = self._google_service.config_service.get_config().google_spreadsheet_id
        if existing_id and existing_id != clean_id:
            confirmed = self._confirm_fn(
                "Ganti Target Spreadsheet?",
                "Target Google Spreadsheet sudah dikonfigurasi sebelumnya. "
                "Mengganti target akan mengarahkan sinkronisasi berikutnya ke Spreadsheet baru.\n\n"
                "Simpan perubahan target Spreadsheet?",
            )
            if not confirmed:
                self._set_feedback(
                    "Perubahan target Spreadsheet dibatalkan.", "warn"
                )
                self._log("Penggantian Spreadsheet ID dibatalkan oleh admin.")
                return False

        try:
            self._google_service.configure_spreadsheet(clean_id)
        except Exception as exc:  # noqa: BLE001
            safe = sanitize_google_ui_text(exc)
            self._set_feedback(f"Gagal menyimpan Spreadsheet ID: {safe}", "err")
            return False

        self.spreadsheet_input.clear()
        self._last_validation_report = None
        self.refresh_status()
        self._set_feedback("Konfigurasi Spreadsheet ID berhasil disimpan.", "ok")
        self._log("Target Google Spreadsheet berhasil diperbarui.")
        self.google_changed.emit()
        return True

    @Slot()
    def clear_spreadsheet_config(self) -> bool:
        """Clear saved Spreadsheet ID after confirmation."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        existing_id = self._google_service.config_service.get_config().google_spreadsheet_id
        if not existing_id:
            self._set_feedback("Spreadsheet ID belum dikonfigurasi.", "warn")
            return False

        confirmed = self._confirm_fn(
            "Hapus Konfigurasi Spreadsheet?",
            "Menghapus konfigurasi Spreadsheet ID akan menonaktifkan sinkronisasi ke Google Sheets "
            "sampai Spreadsheet baru diatur kembali. File Spreadsheet di akun Google Anda tidak dihapus.\n\n"
            "Hapus konfigurasi Spreadsheet?",
        )
        if not confirmed:
            self._set_feedback("Penghapusan konfigurasi Spreadsheet dibatalkan.", "warn")
            return False

        self._google_service.clear_spreadsheet()
        self.spreadsheet_input.clear()
        self._last_validation_report = None
        self.refresh_status()
        self._set_feedback("Konfigurasi Spreadsheet ID berhasil dikosongkan.", "ok")
        self._log("Konfigurasi Google Spreadsheet dikosongkan.")
        self.google_changed.emit()
        return True

    @Slot()
    def save_drive_folder_config(self) -> bool:
        """Validate Drive Folder ID/URL, confirm replacement if needed, and save to user config."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        raw_val = self.drive_folder_input.text().strip()
        try:
            clean_id = extract_or_validate_drive_folder_id(raw_val)
        except InvalidInputError as exc:
            safe = sanitize_google_ui_text(exc)
            self._set_feedback(safe, "err")
            self._log(f"Validasi Drive Folder ID gagal: {safe}")
            return False

        existing_id = self._google_service.config_service.get_config().google_drive_folder_id
        if existing_id and existing_id != clean_id:
            confirmed = self._confirm_fn(
                "Ganti Target Folder Google Drive?",
                "Target Folder Google Drive sudah dikonfigurasi sebelumnya. "
                "Mengganti target akan mengarahkan upload screenshot berikutnya ke folder baru.\n\n"
                "Simpan perubahan target Drive Folder?",
            )
            if not confirmed:
                self._set_feedback("Perubahan Drive Folder dibatalkan.", "warn")
                return False

        self._google_service.configure_drive_folder(clean_id)
        self.drive_folder_input.clear()
        self._last_validation_report = None
        self.refresh_status()
        self._set_feedback("Konfigurasi Drive Folder ID berhasil disimpan.", "ok")
        self._log("Target Google Drive Folder berhasil diperbarui.")
        self.google_changed.emit()
        return True

    @Slot()
    def clear_drive_folder_config(self) -> bool:
        """Clear saved Drive Folder ID after confirmation."""
        reason = self._busy_guard_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        existing_id = self._google_service.config_service.get_config().google_drive_folder_id
        if not existing_id:
            self._set_feedback("Drive Folder ID belum dikonfigurasi.", "warn")
            return False

        confirmed = self._confirm_fn(
            "Hapus Konfigurasi Drive Folder?",
            "Menghapus konfigurasi Drive Folder ID akan menonaktifkan upload screenshot otomatis "
            "sampai Folder ID diatur kembali.\n\n"
            "Hapus konfigurasi Drive Folder?",
        )
        if not confirmed:
            self._set_feedback("Penghapusan konfigurasi Drive Folder dibatalkan.", "warn")
            return False

        self._google_service.clear_drive_folder()
        self.drive_folder_input.clear()
        self._last_validation_report = None
        self.refresh_status()
        self._set_feedback("Konfigurasi Drive Folder ID berhasil dikosongkan.", "ok")
        self._log("Konfigurasi Google Drive Folder dikosongkan.")
        self.google_changed.emit()
        return True

    # ------------------------------------------------------------------ Worker Management
    def _start_task(self, kind: str, task_fn: Callable[[], Any]) -> None:
        thread = QThread(self)
        worker = GoogleTaskWorker(kind, task_fn)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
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

    @Slot(str, object)
    def _on_task_succeeded(self, kind: str, result: object) -> None:
        self._transient_badge = None
        self._busy_kind = None

        if kind == "connect":
            auth_res: GoogleAuthStatus = result  # type: ignore[assignment]
            self._last_validation_report = None
            if auth_res.authenticated:
                self._set_feedback(
                    "Akun Google berhasil terhubung secara aman.", "ok"
                )
                self._log("OAuth Google berhasil: autentikasi terverifikasi aktif.")
            else:
                self._set_feedback(
                    f"Koneksi Google belum terautentikasi ({sanitize_google_ui_text(auth_res.status_label)}).",
                    "warn",
                )
                self._log(
                    f"OAuth selesai dengan status: {sanitize_google_ui_text(auth_res.status_label)}."
                )
        elif kind == "validate":
            vrep: GoogleValidationReport = result  # type: ignore[assignment]
            self._last_validation_report = vrep
            var = classify_google_status_variant(vrep.overall_status)
            self._set_feedback(
                f"Validasi selesai: {vrep.overall_status}.",
                "ok" if var == "ok" else var,
            )
            self._log(
                f"Hasil validasi — Overall: {vrep.overall_status} | "
                f"OAuth: {vrep.oauth_status} | Drive: {vrep.drive_status} | Sheets: {vrep.sheets_status}"
            )
        elif kind == "disconnect":
            self._last_validation_report = None
            self._set_feedback(
                "Koneksi akun Google berhasil diputuskan (credentials & data produk tetap aman).",
                "ok",
            )
            self._log("Disconnect Google selesai: token sesi lokal telah dibersihkan.")

        self.refresh_status()
        self.google_changed.emit()

    @Slot(str, str, str)
    def _on_task_failed(self, kind: str, category: str, message: str) -> None:
        safe = sanitize_google_ui_text(message)
        self._transient_badge = None
        self._busy_kind = None

        if kind == "connect":
            if category == "timeout":
                self._last_validation_report = GoogleValidationReport(
                    overall_status="Timeout",
                    oauth_status="Timeout",
                    drive_status="Not Connected",
                    sheets_status="Not Connected",
                    detail_message=safe,
                    validated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                )
                self._set_feedback(f"Waktu tunggu login OAuth habis: {safe}", "warn")
                self._log(f"OAuth Google timeout: {safe}")
            elif category == "cancelled":
                self._last_validation_report = None
                self._set_feedback("Login OAuth Google dibatalkan.", "warn")
                self._log(f"OAuth Google dibatalkan: {safe}")
            else:
                self._last_validation_report = GoogleValidationReport(
                    overall_status="Validation Failed" if category == "failed" else "Unknown Error",
                    oauth_status="Validation Failed" if category == "failed" else "Unknown Error",
                    drive_status="Not Connected",
                    sheets_status="Not Connected",
                    detail_message=safe,
                    validated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                )
                self._set_feedback(f"Koneksi Google gagal: {safe}", "err")
                self._log(f"OAuth Google gagal ({category}): {safe}")
        elif kind == "validate":
            overall = (
                "Timeout"
                if category == "timeout"
                else ("Unknown Error" if category == "unknown" else "Validation Failed")
            )
            self._last_validation_report = GoogleValidationReport(
                overall_status=overall,
                oauth_status=overall,
                drive_status=overall,
                sheets_status=overall,
                detail_message=safe,
                validated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )
            self._set_feedback(f"Validasi gagal ({overall}): {safe}", "err")
            self._log(f"Validasi Google gagal ({overall}): {safe}")
        else:
            self._set_feedback(f"Gagal memutuskan koneksi Google: {safe}", "err")
            self._log(f"Disconnect Google gagal: {safe}")

        self.refresh_status()
        self.google_changed.emit()

    @Slot()
    def _on_thread_cleaned_up(self) -> None:
        self._worker = None
        self._thread = None
        self._busy_kind = None
        self._update_controls_enabled()

    def shutdown_worker_safely(self, wait_ms: int = 5000) -> None:
        """Wait cleanly for any active Google worker; detach if still blocked so QThread never crashes."""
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
