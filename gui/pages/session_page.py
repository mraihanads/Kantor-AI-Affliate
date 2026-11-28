"""Shopee Session management page: status, import, async validation, and safe removal."""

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
    QVBoxLayout,
    QWidget,
)

from browser.session_manager import AuthCheckResult, SessionStatusReport
from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet
from services.session_service import SessionService
from utils.exceptions import (
    CollectorNetworkError,
    CollectorTimeoutError,
    InvalidInputError,
    LoginRequiredError,
    SessionSecurityError,
)

# Threads that outlived the page (validation still inside the browser) are parked here
# so Qt never destroys a running QThread.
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
    return "Validation Failed", "err", message


def classify_auth_status_variant(auth_status: str) -> str:
    low = (auth_status or "").lower()
    if "authenticated" in low and "unauthenticated" not in low:
        return "ok"
    if any(k in low for k in ("expired", "verification", "unauth", "not configured", "cancel")):
        return "err"
    return "warn"


class SessionTaskWorker(QObject):
    """Runs a blocking session task (validate / remove) on a dedicated QThread."""

    task_succeeded = Signal(str, object)
    task_failed = Signal(str, str, str)  # kind, category, sanitized message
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
                "Operasi berkas sesi gagal (berkas mungkin sedang digunakan oleh jendela browser lain).",
            )
        except Exception as exc:  # noqa: BLE001 - surfaced safely to the UI
            self.task_failed.emit(self._kind, "error", sanitize_gui_log_text(exc))
        finally:
            self.worker_done.emit()


class SessionPage(QWidget):
    """Shopee Session page backed strictly by `SessionService` (no session content is ever shown)."""

    session_changed = Signal()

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
        self._validation_state: tuple[str, str, str] = (
            "Belum Divalidasi",
            "neutral",
            "Klik 'Validate Session' untuk memeriksa sesi terhadap Shopee Affiliate.",
        )
        self._feedback_variant = "neutral"

        self._build_ui()
        self.refresh_status()

    # ------------------------------------------------------------------ properties
    @property
    def is_busy(self) -> bool:
        return self._busy_kind is not None or self._thread is not None

    @property
    def activity_log_text(self) -> str:
        return self.activity_log.toPlainText()

    # ------------------------------------------------------------------ defaults
    def _default_file_picker(self) -> str:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Pilih file Playwright storage state (.json)",
            "",
            "Playwright storage state (*.json);;Semua file (*)",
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

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 22)
        root.setSpacing(14)

        # Status card
        status_card = QFrame()
        status_card.setProperty("card", True)
        sc = QVBoxLayout(status_card)
        sc.setContentsMargins(20, 16, 20, 16)
        sc.setSpacing(12)

        head = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        t = QLabel("Status Sesi Shopee Affiliate")
        t.setProperty("role", "sectionTitle")
        s = QLabel(
            "Kelola sesi lokal terisolasi. Isi cookie, token, dan storage state tidak pernah ditampilkan."
        )
        s.setProperty("role", "mutedText")
        s.setWordWrap(True)
        title_col.addWidget(t)
        title_col.addWidget(s)
        self.status_badge = QLabel("-")
        self.status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addLayout(title_col, stretch=1)
        head.addWidget(self.status_badge)
        sc.addLayout(head)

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

        self.auth_value = _row(0, 0, "Authentication")
        self.mode_value = _row(0, 1, "Mode Aktif")
        self.profile_value = _row(1, 0, "Browser Profile")
        self.storage_value = _row(1, 1, "Storage State File")
        self.permission_value = _row(2, 0, "File Permission")
        self.location_value = _row(2, 1, "Lokasi Penyimpanan")
        self.updated_value = _row(3, 0, "Terakhir Diperbarui")
        self.validated_value = _row(3, 1, "Validasi Terakhir")
        sc.addLayout(grid)
        root.addWidget(status_card)

        # Validation result card
        val_card = QFrame()
        val_card.setProperty("cardAlt", True)
        vc = QVBoxLayout(val_card)
        vc.setContentsMargins(20, 14, 20, 14)
        vc.setSpacing(8)
        vh = QHBoxLayout()
        vt = QLabel("Hasil Validasi")
        vt.setProperty("role", "sectionTitle")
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
        root.addWidget(val_card)

        # Actions
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.import_btn = self._make_button("Import Session", "secondary", self.import_session)
        self.validate_btn = self._make_button("Validate Session", "primary", self.validate_session)
        self.refresh_btn = self._make_button("Refresh Status", "secondary", self.refresh_status)
        self.remove_btn = self._make_button("Remove Session", "secondary", self.remove_session)
        for b in (self.import_btn, self.validate_btn, self.refresh_btn, self.remove_btn):
            actions.addWidget(b)
        actions.addStretch(1)
        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setVisible(False)
        actions.addWidget(self.feedback_label, stretch=1)
        root.addLayout(actions)

        # Activity log
        log_card = QFrame()
        log_card.setProperty("card", True)
        lc = QVBoxLayout(log_card)
        lc.setContentsMargins(20, 14, 20, 16)
        lc.setSpacing(8)
        lt = QLabel("Aktivitas Sesi")
        lt.setProperty("role", "sectionTitle")
        self.activity_log = QPlainTextEdit()
        self.activity_log.setReadOnly(True)
        self.activity_log.setMaximumBlockCount(300)
        self.activity_log.setPlaceholderText("Belum ada aktivitas sesi pada sesi aplikasi ini.")
        self.activity_log.setMinimumHeight(120)
        lc.addWidget(lt)
        lc.addWidget(self.activity_log, stretch=1)
        root.addWidget(log_card, stretch=1)

    def _make_button(self, text: str, variant: str, slot: Callable[..., Any]) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("variant", variant)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _checked=False: slot())
        return btn

    # ------------------------------------------------------------------ helpers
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
            "Klik 'Validate Session' untuk memeriksa sesi terhadap Shopee Affiliate.",
        )

    def _external_busy_reason(self) -> str:
        if self.is_busy:
            return "Operasi sesi lain masih berjalan. Tunggu hingga selesai."
        if self._collector_busy_fn is not None and self._collector_busy_fn():
            return "Product Collector sedang berjalan. Selesaikan atau batalkan proses tersebut terlebih dahulu."
        return ""

    def _update_button_states(self) -> None:
        busy = self.is_busy
        for b in (self.import_btn, self.validate_btn, self.refresh_btn, self.remove_btn):
            b.setEnabled(not busy)

    # ------------------------------------------------------------------ status
    @Slot()
    def refresh_status(self) -> SessionStatusReport:
        report = self._session_service.get_status(verify_online=False)
        has_local = report.profile_exists or report.storage_state_exists

        self.status_badge.setText(report.auth_status)
        self.status_badge.setStyleSheet(
            format_pill_stylesheet(classify_auth_status_variant(report.auth_status), self._theme_mode)
        )
        self.auth_value.setText(sanitize_gui_log_text(report.auth_status))
        self.mode_value.setText(
            "Browser Profile" if report.active_mode == "profile" else "Storage State (file)"
        )
        self.profile_value.setText("Tersedia" if report.profile_exists else "Tidak ditemukan")
        self.storage_value.setText("Tersedia" if report.storage_state_exists else "Tidak ditemukan")
        self.permission_value.setText("Terlindungi" if report.permissions_secured else "Tidak terverifikasi")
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

    # ------------------------------------------------------------------ import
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
        self._set_feedback("Sesi berhasil diimpor. Jalankan 'Validate Session' untuk memverifikasi.", "ok")
        self._log("Sesi berhasil diimpor ke penyimpanan aman aplikasi (isi tidak ditampilkan).")
        self.session_changed.emit()
        return True

    # ------------------------------------------------------------------ validate / remove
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
                "Belum ada data sesi lokal. Impor sesi terlebih dahulu.",
            )
            self._set_feedback("Tidak ada sesi lokal untuk divalidasi.", "warn")
            self._log("Validasi dilewati: sesi lokal belum tersedia.")
            return False

        self._apply_validation_state(
            "Validating...", "warn", "Memeriksa sesi terhadap Shopee Affiliate. Mohon tunggu..."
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
            "Browser profile, storage state, dan metadata sesi lokal akan dihapus permanen. "
            "Database produk, screenshot, kredensial Google, dan konfigurasi lain TIDAK dihapus.\n\n"
            "Anda perlu mengimpor atau login ulang untuk memakai Collector. Lanjutkan?",
        )
        if not ok:
            self._set_feedback("Penghapusan dibatalkan. Sesi tidak diubah.", "warn")
            self._log("Penghapusan sesi dibatalkan oleh admin.")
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
        if kind == "validate":
            badge, variant, message = map_auth_result(result)  # type: ignore[arg-type]
            raw_label = sanitize_gui_log_text(getattr(result, "status_label", "") or "")
            detail_suffix = (
                f" ({raw_label})"
                if raw_label and raw_label.lower() != badge.lower()
                else ""
            )
            self._apply_validation_state(badge, variant, message)
            self._set_feedback(f"Validasi selesai: {badge}.", "ok" if variant == "ok" else variant)
            self._log(f"Hasil validasi: {badge}{detail_suffix}.")
        elif kind == "remove":
            self._reset_validation_state()
            self._set_feedback("Sesi lokal berhasil dihapus.", "ok")
            self._log("Sesi lokal berhasil dihapus (database, screenshot, dan kredensial Google tidak disentuh).")
        self._busy_kind = None
        self.refresh_status()
        self.session_changed.emit()

    @Slot(str, str, str)
    def _on_task_failed(self, kind: str, category: str, message: str) -> None:
        safe = sanitize_gui_log_text(message)
        if kind == "validate":
            if category == "timeout":
                self._apply_validation_state("Validation Timeout", "warn", safe)
            elif category == "error":
                self._apply_validation_state("Unknown Error", "err", safe)
            else:
                self._apply_validation_state("Validation Failed", "err", safe)
            self._set_feedback("Validasi tidak berhasil.", "err")
            self._log(f"Validasi gagal ({category}): {safe}")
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
        self._update_button_states()

    def shutdown_worker_safely(self, wait_ms: int = 8000) -> None:
        """Wait for an active session task; never let Qt destroy a running QThread."""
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
        # Still inside a browser call: detach so the page can close without destroying the thread.
        thread.setParent(None)
        _ORPHANED_THREADS.append(thread)

        def _release(t: QThread = thread) -> None:
            if t in _ORPHANED_THREADS:
                _ORPHANED_THREADS.remove(t)

        thread.finished.connect(_release)
