"""Minimalist Shopee Affiliate Login & Session page with one-click browser login."""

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
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from browser.session_manager import AuthCheckResult, SessionStatusReport
from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet, make_shopee_bag_pixmap
from services.session_service import SessionService
from utils.exceptions import (
    CollectorNetworkError,
    CollectorTimeoutError,
    InvalidInputError,
    LoginRequiredError,
    SessionSecurityError,
)

_ORPHANED_THREADS: list[QThread] = []


def map_auth_result(result: AuthCheckResult) -> tuple[str, str, str]:
    """Map a real AuthCheckResult to (badge text, variant, message)."""
    label = (result.status_label or "").lower()
    message = sanitize_gui_log_text(result.message)
    if result.authenticated:
        return "Validation Success", "ok", message
    if result.verification_blocked:
        return "Verification Required", "err", message
    if "expired" in label or "login" in label:
        return "Authentication Expired", "err", message
    if "not configured" in label:
        return "Not Configured", "warn", message
    if "cancel" in label:
        return "Login Cancelled", "warn", message
    return "Validation Failed", "err", message


def classify_auth_status_variant(auth_status: str) -> str:
    low = (auth_status or "").lower()
    if "authenticated" in low and "unauthenticated" not in low:
        return "ok"
    if any(k in low for k in ("expired", "verification", "unauth", "not configured", "cancel")):
        return "err"
    return "warn"


class SessionTaskWorker(QObject):
    """Runs a blocking session task (interactive browser login / validate / remove) on a QThread."""

    browser_ready = Signal(str)
    status_message = Signal(str)
    task_succeeded = Signal(str, object)
    task_failed = Signal(str, str, str)
    worker_done = Signal()

    def __init__(self, kind: str, task_fn: Callable[[], Any]) -> None:
        super().__init__()
        self._kind = kind
        self._task_fn = task_fn

    @Slot()
    def run(self) -> None:
        try:
            result = self._task_fn()
            self.task_succeeded.emit(self._kind, result)
        except CollectorTimeoutError as exc:
            self.task_failed.emit(self._kind, "timeout", sanitize_gui_log_text(exc))
        except (CollectorNetworkError, LoginRequiredError, SessionSecurityError) as exc:
            self.task_failed.emit(self._kind, "failed", sanitize_gui_log_text(exc))
        except OSError:
            self.task_failed.emit(
                self._kind,
                "failed",
                "Operasi berkas sesi gagal (pastikan jendela browser sesi sebelumnya sudah ditutup).",
            )
        except Exception as exc:  # noqa: BLE001
            self.task_failed.emit(self._kind, "error", sanitize_gui_log_text(exc))
        finally:
            self.worker_done.emit()


class SessionPage(QWidget):
    """Simplified Shopee Affiliate Login & Session page (zero manual cookie handling needed)."""

    session_changed = Signal()
    navigate_requested = Signal(str)

    def __init__(
        self,
        session_service: SessionService,
        theme_mode: ThemeMode = "dark",
        collector_busy_fn: Callable[[], bool] | None = None,
        file_picker: Callable[[], str] | None = None,
        confirm_fn: Callable[[str, str], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._session_service = session_service
        self._theme_mode: ThemeMode = theme_mode
        self._collector_busy_fn = collector_busy_fn
        self._file_picker = file_picker or self._default_file_picker
        self._confirm_fn = confirm_fn or self._default_confirm

        self._thread: QThread | None = None
        self._worker: SessionTaskWorker | None = None
        self._busy_kind: str | None = None
        self._awaiting_login_confirm: bool = False
        self._validation_state: tuple[str, str, str] = (
            "Belum Divalidasi",
            "neutral",
            "Klik 'Login Shopee via Browser' untuk masuk ke akun Anda, atau 'Cek Koneksi' untuk memeriksa sesi.",
        )
        self._feedback_variant = "neutral"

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
            "Pilih file sesi Playwright (.json)",
            "",
            "File Sesi JSON (*.json);;Semua file (*)",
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

        page_body = QWidget()
        scroll.setWidget(page_body)

        body_row = QHBoxLayout(page_body)
        body_row.setContentsMargins(28, 20, 28, 26)

        center_wrap = QWidget()
        center_wrap.setMaximumWidth(780)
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

        # 1. Primary Shopee Login Card
        main_card = QFrame()
        main_card.setProperty("card", True)
        mc = QVBoxLayout(main_card)
        mc.setContentsMargins(24, 22, 24, 22)
        mc.setSpacing(16)

        head = QHBoxLayout()
        head.setSpacing(14)
        bag_lbl = QLabel()
        bag_lbl.setFixedSize(46, 46)
        bag_lbl.setPixmap(make_shopee_bag_pixmap(46))
        bag_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        t = QLabel("Login Akun Shopee Affiliate")
        t.setProperty("role", "sectionTitle")
        s = QLabel(
            "Masuk langsung melalui jendela browser seperti biasa tanpa perlu menyalin cookie secara manual."
        )
        s.setProperty("role", "mutedText")
        s.setWordWrap(True)
        title_col.addWidget(t)
        title_col.addWidget(s)

        self.status_badge = QLabel("-")
        self.status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        head.addWidget(bag_lbl, alignment=Qt.AlignmentFlag.AlignTop)
        head.addLayout(title_col, stretch=1)
        head.addWidget(self.status_badge, alignment=Qt.AlignmentFlag.AlignTop)
        mc.addLayout(head)

        # Interactive Browser Login Confirmation Banner (shown while browser is open)
        self.login_prompt_frame = QFrame()
        self.login_prompt_frame.setProperty("cardAlt", True)
        self.login_prompt_frame.setVisible(False)
        lp_layout = QVBoxLayout(self.login_prompt_frame)
        lp_layout.setContentsMargins(16, 14, 16, 14)
        lp_layout.setSpacing(10)

        self.login_prompt_label = QLabel(
            "Jendela browser telah dibuka. Silakan login ke akun Shopee Affiliate Anda di browser tersebut, "
            "lalu klik tombol 'Selesai Login' di bawah."
        )
        self.login_prompt_label.setWordWrap(True)

        lp_btns = QHBoxLayout()
        lp_btns.setSpacing(10)
        self.confirm_login_btn = self._make_button(
            "✔  Saya Sudah Selesai Login",
            "primary",
            self.confirm_interactive_login,
        )
        self.cancel_login_btn = self._make_button(
            "Batal",
            "secondary",
            self.cancel_interactive_login,
        )
        lp_btns.addWidget(self.confirm_login_btn)
        lp_btns.addWidget(self.cancel_login_btn)
        lp_btns.addStretch(1)

        lp_layout.addWidget(self.login_prompt_label)
        lp_layout.addLayout(lp_btns)
        mc.addWidget(self.login_prompt_frame)

        # Primary & Secondary Action Buttons
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.browser_login_btn = self._make_button(
            "🌐  Login Shopee via Browser",
            "primary",
            self.start_interactive_login,
        )
        self.browser_login_btn.setMinimumHeight(42)

        self.validate_btn = self._make_button(
            "Cek Koneksi",
            "secondary",
            self.validate_session,
        )
        self.validate_btn.setMinimumHeight(42)

        self.remove_btn = self._make_button(
            "Logout / Hapus Sesi",
            "secondary",
            self.remove_session,
        )
        self.remove_btn.setMinimumHeight(42)

        self.refresh_btn = self._make_button(
            "↻",
            "secondary",
            self.refresh_status,
        )
        self.refresh_btn.setFixedSize(42, 42)
        self.refresh_btn.setToolTip("Muat ulang status sesi")

        actions.addWidget(self.browser_login_btn, stretch=2)
        actions.addWidget(self.validate_btn)
        actions.addWidget(self.remove_btn)
        actions.addWidget(self.refresh_btn)
        mc.addLayout(actions)

        # Validation / Connection Summary Box
        val_card = QFrame()
        val_card.setProperty("cardAlt", True)
        vc = QVBoxLayout(val_card)
        vc.setContentsMargins(16, 12, 16, 12)
        vc.setSpacing(6)
        vh = QHBoxLayout()
        vt = QLabel("Status Pemeriksaan")
        vt.setProperty("role", "cardLabel")
        self.validation_badge = QLabel("-")
        self.validation_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vh.addWidget(vt)
        vh.addStretch(1)
        vh.addWidget(self.validation_badge)
        self.validation_message = QLabel("")
        self.validation_message.setProperty("role", "mutedText")
        self.validation_message.setWordWrap(True)
        vc.addLayout(vh)
        vc.addWidget(self.validation_message)
        mc.addWidget(val_card)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setVisible(False)
        mc.addWidget(self.feedback_label)

        # Collapsed Optional Advanced Section (Import .json & Diagnostics)
        adv_toggle_row = QHBoxLayout()
        self.toggle_advanced_btn = QPushButton("Opsi Lanjutan (Impor File Sesi) ▾")
        self.toggle_advanced_btn.setProperty("variant", "ghost")
        self.toggle_advanced_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_advanced_btn.clicked.connect(self._toggle_advanced)
        adv_toggle_row.addWidget(self.toggle_advanced_btn)
        adv_toggle_row.addStretch(1)
        mc.addLayout(adv_toggle_row)

        self.advanced_frame = QFrame()
        self.advanced_frame.setProperty("cardAlt", True)
        self.advanced_frame.setVisible(False)
        adv_layout = QVBoxLayout(self.advanced_frame)
        adv_layout.setContentsMargins(16, 14, 16, 14)
        adv_layout.setSpacing(12)

        imp_row = QHBoxLayout()
        imp_desc = QLabel("Impor file sesi Playwright (.json) yang sudah diekspor sebelumnya:")
        imp_desc.setProperty("role", "mutedText")
        imp_desc.setWordWrap(True)
        self.import_btn = self._make_button(
            "Impor File Sesi (.json)",
            "secondary",
            self.import_session,
        )
        imp_row.addWidget(imp_desc, stretch=1)
        imp_row.addWidget(self.import_btn)
        adv_layout.addLayout(imp_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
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

        self.auth_value = _row(0, 0, "Authentication")
        self.mode_value = _row(0, 1, "Mode Aktif")
        self.profile_value = _row(1, 0, "Browser Profile")
        self.storage_value = _row(1, 1, "Storage State File")
        self.permission_value = _row(2, 0, "File Permission")
        self.location_value = _row(2, 1, "Lokasi Penyimpanan")
        self.updated_value = _row(3, 0, "Terakhir Diperbarui")
        self.validated_value = _row(3, 1, "Validasi Terakhir")
        adv_layout.addLayout(grid)

        self.activity_log = QPlainTextEdit()
        self.activity_log.setReadOnly(True)
        self.activity_log.setMaximumBlockCount(300)
        self.activity_log.setPlaceholderText("Riwayat aktivitas sesi...")
        self.activity_log.setMinimumHeight(96)
        adv_layout.addWidget(self.activity_log)

        mc.addWidget(self.advanced_frame)
        root.addWidget(main_card)
        root.addStretch(1)

    def _make_button(self, text: str, variant: str, slot: Callable[..., Any]) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("variant", variant)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _checked=False: slot())
        return btn

    @Slot()
    def _toggle_advanced(self) -> None:
        vis = not self.advanced_frame.isVisible()
        self.advanced_frame.setVisible(vis)
        self.toggle_advanced_btn.setText(
            "Sembunyikan Opsi Lanjutan ▴"
            if vis
            else "Opsi Lanjutan (Impor File Sesi) ▾"
        )

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        self.refresh_status()
        self._apply_validation_state(*self._validation_state)
        self._set_feedback(self.feedback_label.text(), self._feedback_variant)

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.activity_log.appendPlainText(f"{stamp}  {sanitize_gui_log_text(message)}")

    def _set_feedback(self, message: str, variant: str = "ok") -> None:
        self._feedback_variant = variant
        if not message:
            self.feedback_label.setText("")
            self.feedback_label.setVisible(False)
            return
        self.feedback_label.setText(sanitize_gui_log_text(message))
        self.feedback_label.setStyleSheet(format_pill_stylesheet(variant, self._theme_mode))
        self.feedback_label.setVisible(True)

    def _apply_validation_state(self, badge: str, variant: str, message: str) -> None:
        self._validation_state = (badge, variant, message)
        self.validation_badge.setText(badge)
        self.validation_badge.setStyleSheet(format_pill_stylesheet(variant, self._theme_mode))
        self.validation_message.setText(sanitize_gui_log_text(message))

    def _reset_validation_state(self) -> None:
        self._apply_validation_state(
            "Belum Divalidasi",
            "neutral",
            "Klik 'Login Shopee via Browser' untuk masuk ke akun Anda, atau 'Cek Koneksi' untuk memeriksa sesi.",
        )

    def _external_busy_reason(self) -> str:
        if self.is_busy:
            return "Operasi sesi lain masih berjalan. Tunggu hingga selesai."
        if self._collector_busy_fn is not None and self._collector_busy_fn():
            return "Collect Produk sedang berjalan. Selesaikan atau batalkan proses tersebut terlebih dahulu."
        return ""

    def _update_button_states(self) -> None:
        busy = self.is_busy
        for b in (
            self.browser_login_btn,
            self.import_btn,
            self.validate_btn,
            self.refresh_btn,
            self.remove_btn,
        ):
            b.setEnabled(not busy)
        self.login_prompt_frame.setVisible(busy and self._busy_kind == "login")
        self.confirm_login_btn.setEnabled(self._awaiting_login_confirm)
        self.cancel_login_btn.setEnabled(busy and self._busy_kind == "login")

    @Slot()
    def refresh_status(self) -> SessionStatusReport:
        report = self._session_service.get_status(verify_online=False)
        has_local = report.profile_exists or report.storage_state_exists

        self.status_badge.setText(report.auth_status)
        self.status_badge.setStyleSheet(
            format_pill_stylesheet(
                classify_auth_status_variant(report.auth_status), self._theme_mode
            )
        )
        self.auth_value.setText(sanitize_gui_log_text(report.auth_status))
        self.mode_value.setText(
            "Browser Profile"
            if report.active_mode == "profile"
            else "Storage State (file)"
        )
        self.profile_value.setText(
            "Tersedia" if report.profile_exists else "Tidak ditemukan"
        )
        self.storage_value.setText(
            "Tersedia" if report.storage_state_exists else "Tidak ditemukan"
        )
        self.permission_value.setText(
            "Terlindungi" if report.permissions_secured else "Tidak terverifikasi"
        )
        self.location_value.setText(
            "Folder session terisolasi aplikasi (terlindungi)"
            if has_local
            else "Folder session terisolasi aplikasi (kosong)"
        )
        self.updated_value.setText(report.last_updated_at or "-")
        self.validated_value.setText(report.last_verified_at or "-")

        if self._validation_state[0] == "Belum Divalidasi":
            self._reset_validation_state()
        else:
            self._apply_validation_state(*self._validation_state)
        self._update_button_states()
        return report

    # ------------------------------------------------------------------ One-Click Interactive Browser Login
    @Slot()
    def start_interactive_login(self) -> bool:
        """Open isolated browser window so user can log into Shopee Affiliate directly."""
        reason = self._external_busy_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        self._awaiting_login_confirm = False
        self._apply_validation_state(
            "Membuka Browser...",
            "warn",
            "Membuka jendela browser Shopee Affiliate. Silakan login seperti biasa lalu klik 'Saya Sudah Selesai Login'.",
        )
        self._set_feedback("", "neutral")
        self._log("Memulai login interaktif Shopee melalui browser terisolasi...")

        thread = QThread(self)
        worker_holder: dict[str, SessionTaskWorker] = {}

        def _task() -> AuthCheckResult:
            w = worker_holder.get("w")
            self._session_service.set_active_mode("profile")
            return self._session_service.run_interactive_profile_login(
                on_browser_ready=lambda url: w.browser_ready.emit(url) if w else None,
                on_status_message=lambda msg: w.status_message.emit(msg) if w else None,
            )

        worker = SessionTaskWorker("login", _task)
        worker_holder["w"] = worker
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.browser_ready.connect(self._on_login_browser_ready)
        worker.status_message.connect(self._on_login_status_message)
        worker.task_succeeded.connect(self._on_task_succeeded)
        worker.task_failed.connect(self._on_task_failed)
        worker.worker_done.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_thread_cleaned_up)

        self._busy_kind = "login"
        self._worker = worker
        self._thread = thread
        self._update_button_states()
        thread.start()
        return True

    @Slot(str)
    def _on_login_browser_ready(self, _target_url: str) -> None:
        self._awaiting_login_confirm = True
        self._apply_validation_state(
            "Menunggu Login...",
            "warn",
            "Silakan selesaikan login di jendela browser, lalu klik 'Saya Sudah Selesai Login'.",
        )
        self._update_button_states()

    @Slot(str)
    def _on_login_status_message(self, msg: str) -> None:
        self._log(msg)

    @Slot()
    def confirm_interactive_login(self) -> None:
        if not self.is_busy or self._busy_kind != "login":
            return
        self._awaiting_login_confirm = False
        self._update_button_states()
        self._apply_validation_state(
            "Memverifikasi...",
            "warn",
            "Memeriksa status login dan menyimpan sesi secara aman...",
        )
        self._session_service.complete_interactive_login(confirmed=True)

    @Slot()
    def cancel_interactive_login(self) -> None:
        if not self.is_busy or self._busy_kind != "login":
            return
        self._awaiting_login_confirm = False
        self._update_button_states()
        self._session_service.complete_interactive_login(confirmed=False)

    # ------------------------------------------------------------------ Optional JSON Import
    @Slot()
    def import_session(self) -> bool:
        reason = self._external_busy_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        chosen = (self._file_picker() or "").strip()
        if not chosen:
            self._log("Impor sesi dibatalkan: tidak ada file dipilih.")
            return False

        try:
            self._session_service.validate_import_source(chosen)
        except (InvalidInputError, SessionSecurityError) as exc:
            msg = sanitize_gui_log_text(exc)
            self._set_feedback(f"File ditolak: {msg}", "err")
            self._log(f"Impor ditolak (validasi file gagal): {msg}")
            return False
        except OSError:
            self._set_feedback("File tidak dapat dibaca.", "err")
            self._log("Impor ditolak: file tidak dapat dibaca.")
            return False
        except Exception as exc:  # noqa: BLE001
            msg = sanitize_gui_log_text(exc)
            self._set_feedback(f"File ditolak: {msg}", "err")
            self._log(f"Impor ditolak: {msg}")
            return False

        if self._session_service.has_any_session_data():
            ok = self._confirm_fn(
                "Ganti Sesi yang Ada?",
                "Sesi lokal sudah tersedia. Mengimpor file ini akan menimpa storage state yang ada "
                "dan mengaktifkan mode 'Storage State'. Browser profile yang ada tidak dihapus.\n\n"
                "Lanjutkan impor?",
            )
            if not ok:
                self._set_feedback("Impor dibatalkan. Sesi yang ada tidak diubah.", "warn")
                self._log("Impor dibatalkan oleh admin pada konfirmasi overwrite.")
                return False

        try:
            self._session_service.import_storage_state(chosen)
        except (InvalidInputError, SessionSecurityError) as exc:
            msg = sanitize_gui_log_text(exc)
            self._set_feedback(f"Impor gagal: {msg}", "err")
            self._log(f"Impor gagal: {msg}")
            return False
        except OSError:
            self._set_feedback("Impor gagal: berkas sesi tidak dapat ditulis.", "err")
            self._log("Impor gagal: berkas sesi tidak dapat ditulis.")
            return False
        except Exception as exc:  # noqa: BLE001
            msg = sanitize_gui_log_text(exc)
            self._set_feedback(f"Impor gagal: {msg}", "err")
            self._log(f"Impor gagal: {msg}")
            return False

        self._reset_validation_state()
        self.refresh_status()
        self._set_feedback(
            "Sesi berhasil diimpor. Klik 'Cek Koneksi' untuk memverifikasi.", "ok"
        )
        self._log("Sesi berhasil diimpor ke penyimpanan aman aplikasi (isi tidak ditampilkan).")
        self.session_changed.emit()
        return True

    # ------------------------------------------------------------------ Validate & Remove
    @Slot()
    def validate_session(self) -> bool:
        reason = self._external_busy_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        if not self._session_service.has_usable_session():
            self._apply_validation_state(
                "Not Configured",
                "warn",
                "Belum ada sesi login. Klik 'Login Shopee via Browser' terlebih dahulu.",
            )
            self._set_feedback("Tidak ada sesi lokal untuk divalidasi.", "warn")
            self._log("Validasi dilewati: sesi lokal belum tersedia.")
            return False

        self._apply_validation_state(
            "Validating...",
            "warn",
            "Memeriksa koneksi terhadap Shopee Affiliate. Mohon tunggu...",
        )
        self._set_feedback("", "neutral")
        self._log("Validasi sesi dimulai (membuka browser terisolasi).")
        self._start_task("validate", self._session_service.validate_session)
        return True

    @Slot()
    def remove_session(self) -> bool:
        reason = self._external_busy_reason()
        if reason:
            self._set_feedback(reason, "warn")
            return False

        if not self._session_service.has_any_session_data():
            self._set_feedback("Tidak ada sesi lokal yang perlu dihapus.", "warn")
            return False

        ok = self._confirm_fn(
            "Hapus Sesi Shopee?",
            "Sesi login lokal Shopee akan dihapus dari aplikasi ini. "
            "Data produk, screenshot, dan pengaturan Google TIDAK dihapus.\n\n"
            "Lanjutkan logout?",
        )
        if not ok:
            self._set_feedback("Penghapusan dibatalkan. Sesi tidak diubah.", "warn")
            self._log("Penghapusan sesi dibatalkan oleh pengguna.")
            return False

        self._log("Menghapus data sesi lokal...")
        self._start_task("remove", self._session_service.reset_session)
        return True

    def _start_task(self, kind: str, task_fn: Callable[[], Any]) -> None:
        thread = QThread(self)
        worker = SessionTaskWorker(kind, task_fn)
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
        self._update_button_states()
        thread.start()

    @Slot(str, object)
    def _on_task_succeeded(self, kind: str, result: object) -> None:
        self._awaiting_login_confirm = False
        if kind in ("validate", "login"):
            badge, variant, message = map_auth_result(result)  # type: ignore[arg-type]
            raw_label = sanitize_gui_log_text(getattr(result, "status_label", "") or "")
            detail_suffix = (
                f" ({raw_label})"
                if raw_label and raw_label.lower() != badge.lower()
                else ""
            )
            self._apply_validation_state(badge, variant, message)
            if kind == "login" and variant == "ok":
                self._set_feedback("✔ Login Shopee Affiliate berhasil disimpan.", "ok")
            elif kind == "login" and "Cancel" in badge:
                self._set_feedback("Login Shopee dibatalkan.", "warn")
            else:
                self._set_feedback(
                    f"Pemeriksaan selesai: {badge}.",
                    "ok" if variant == "ok" else variant,
                )
            self._log(f"Hasil {kind}: {badge}{detail_suffix}.")
        elif kind == "remove":
            self._reset_validation_state()
            self._set_feedback("Sesi lokal berhasil dihapus.", "ok")
            self._log("Sesi lokal berhasil dihapus (data produk & Google tetap aman).")
        self._busy_kind = None
        self.refresh_status()
        self.session_changed.emit()

    @Slot(str, str, str)
    def _on_task_failed(self, kind: str, category: str, message: str) -> None:
        safe = sanitize_gui_log_text(message)
        self._awaiting_login_confirm = False
        if kind in ("validate", "login"):
            if category == "timeout":
                self._apply_validation_state("Validation Timeout", "warn", safe)
            elif category == "error":
                self._apply_validation_state("Unknown Error", "err", safe)
            else:
                self._apply_validation_state("Validation Failed", "err", safe)
            self._set_feedback(
                "Login tidak berhasil." if kind == "login" else "Validasi tidak berhasil.",
                "err",
            )
            self._log(f"{kind.capitalize()} gagal ({category}): {safe}")
        else:
            self._set_feedback(f"Penghapusan sesi gagal: {safe}", "err")
            self._log(f"Penghapusan sesi gagal: {safe}")
        self._busy_kind = None
        self.refresh_status()
        self.session_changed.emit()

    @Slot()
    def _on_thread_cleaned_up(self) -> None:
        self._worker = None
        self._thread = None
        self._busy_kind = None
        self._awaiting_login_confirm = False
        self._update_button_states()

    def shutdown_worker_safely(self, wait_ms: int = 8000) -> None:
        if self._busy_kind == "login":
            self._session_service.complete_interactive_login(confirmed=False)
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
        _ORPHANED_THREADS.append(thread)

        def _release(t: QThread = thread) -> None:
            if t in _ORPHANED_THREADS:
                _ORPHANED_THREADS.remove(t)

        thread.finished.connect(_release)
