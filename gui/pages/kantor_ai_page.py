"""Kantor AI page: Gemini API Key, Raka & Sasa agent runner, and Dashboard 3D launcher."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from gui.theme import ThemeMode, format_pill_stylesheet
from integrations.kantor_ai_agents import KantorAgentRunSummary, sanitize_gemini_error
from integrations.kantor_dashboard_server import KantorDashboardServer
from integrations.vino_agent import VinoRunSummary
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.kantor_ai_service import KantorAiService
from utils.exceptions import InvalidInputError


class _AgentWorker(QObject):
    """Background worker running full pipeline (Raka -> Sasa -> Vino) without blocking the Qt event loop."""

    progress = Signal(str)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, kantor_service: KantorAiService) -> None:
        super().__init__()
        self._service = kantor_service

    def run(self) -> None:
        import threading

        try:
            self._service.ensure_workspace()
            vino_box: dict[str, Any] = {"summary": None, "error": None}

            def _run_vino_parallel() -> None:
                try:
                    vino_box["summary"] = self._service.run_vino(
                        use_google_flow=True,
                        fallback_to_ffmpeg=False,
                        on_progress=self.progress.emit,
                    )
                except Exception as exc:  # noqa: BLE001
                    vino_box["error"] = exc

            vino_thread = threading.Thread(
                target=_run_vino_parallel, name="kantor-vino-parallel", daemon=True
            )
            vino_thread.start()

            raka_sasa = self._service.run_agents(on_progress=self.progress.emit)
            vino_thread.join()

            if vino_box["error"] is not None:
                raise vino_box["error"]
            vino_first: VinoRunSummary = vino_box["summary"] or VinoRunSummary()

            # Second pass for any new `Script` rows produced by Sasa during the parallel run
            vino_second = self._service.run_vino(
                use_google_flow=True,
                fallback_to_ffmpeg=False,
                on_progress=self.progress.emit,
            )
            vino_total = VinoRunSummary(
                total_script_pending=vino_first.total_script_pending + vino_second.total_script_pending,
                videos_completed=vino_first.videos_completed + vino_second.videos_completed,
                flow_generated=vino_first.flow_generated + vino_second.flow_generated,
                ffmpeg_fallback_generated=(
                    vino_first.ffmpeg_fallback_generated + vino_second.ffmpeg_fallback_generated
                ),
                skipped_or_remaining=vino_second.skipped_or_remaining,
                errors=list(vino_first.errors) + list(vino_second.errors),
            )
            self.finished.emit((raka_sasa, vino_total))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(sanitize_gemini_error(exc))


class _VinoWorker(QObject):
    """Background worker running Agent Vino (Google Flow + FFmpeg) off the UI thread."""

    progress = Signal(str)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, kantor_service: KantorAiService, *, use_google_flow: bool) -> None:
        super().__init__()
        self._service = kantor_service
        self._use_google_flow = use_google_flow

    def run(self) -> None:
        try:
            summary = self._service.run_vino(
                use_google_flow=self._use_google_flow,
                fallback_to_ffmpeg=True,
                on_progress=self.progress.emit,
            )
            self.finished.emit(summary)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(sanitize_gemini_error(exc))


class _FlowLoginWorker(QObject):
    """Background worker opening Chrome once to save Google Flow login session."""

    progress = Signal(str)
    finished = Signal(bool)
    failed = Signal(str)

    def __init__(self, kantor_service: KantorAiService) -> None:
        super().__init__()
        self._service = kantor_service

    def run(self) -> None:
        try:
            ok = self._service.login_google_flow(on_progress=self.progress.emit)
            self.finished.emit(bool(ok))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(sanitize_gemini_error(exc))


class KantorAiPage(QWidget):
    """Unified Kantor AI automation & 3D Dashboard page."""

    navigate_requested = Signal(str)
    _start_ai_from_web = Signal()

    def __init__(
        self,
        config_service: ConfigService,
        google_service: GoogleService,
        kantor_service: KantorAiService,
        theme_mode: ThemeMode = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config_service = config_service
        self._google_service = google_service
        self._kantor_service = kantor_service
        self._theme_mode: ThemeMode = theme_mode
        self._worker_thread: QThread | None = None
        self._worker: _AgentWorker | None = None
        self._vino_thread: QThread | None = None
        self._vino_worker: QObject | None = None
        self._start_ai_from_web.connect(self._on_web_start_ai)
        self._dashboard_server = KantorDashboardServer(
            csv_provider=self._kantor_service.fetch_papan_kerja_csv,
            status_provider=self._kantor_service.get_live_status,
            start_ai_handler=self._trigger_start_from_web,
        )

        self._build_ui()
        self.refresh_state()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        body = QWidget()
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(28, 22, 28, 26)
        root.setSpacing(16)

        # --- Card 1: Koneksi & Gemini API Key ---
        setup_card = QFrame()
        setup_card.setProperty("card", True)
        setup_layout = QVBoxLayout(setup_card)
        setup_layout.setContentsMargins(22, 18, 22, 18)
        setup_layout.setSpacing(12)

        head_row = QHBoxLayout()
        title_lbl = QLabel("1. Workspace Kantor AI & Gemini API Key")
        title_lbl.setProperty("role", "sectionTitle")
        self.workspace_badge = QLabel("Memeriksa...")
        head_row.addWidget(title_lbl)
        head_row.addStretch(1)
        head_row.addWidget(self.workspace_badge)
        setup_layout.addLayout(head_row)

        desc_lbl = QLabel(
            "Login Google di menu Google otomatis menyiapkan folder Foto Produk, Siap Posting, dan tab Papan Kerja. "
            "Masukkan Gemini API key (aistudio.google.com) untuk menjalankan Raka & Sasa."
        )
        desc_lbl.setProperty("role", "mutedText")
        desc_lbl.setWordWrap(True)
        setup_layout.addWidget(desc_lbl)

        key_row = QHBoxLayout()
        key_row.setSpacing(10)
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setPlaceholderText("Tempel Gemini API key (AIza...)")
        self.save_key_btn = QPushButton("Simpan Key")
        self.save_key_btn.setProperty("variant", "secondary")
        self.save_key_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_key_btn.clicked.connect(self._on_save_api_key)
        key_row.addWidget(self.api_key_input, stretch=1)
        key_row.addWidget(self.save_key_btn)
        setup_layout.addLayout(key_row)

        ws_btn_row = QHBoxLayout()
        self.goto_google_btn = QPushButton("Pengaturan Akun Google ↗")
        self.goto_google_btn.setProperty("variant", "ghost")
        self.goto_google_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.goto_google_btn.clicked.connect(
            lambda: self.navigate_requested.emit("google")
        )
        self.check_credits_btn = QPushButton("Cek Kredit Flow")
        self.check_credits_btn.setProperty("variant", "ghost")
        self.check_credits_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_credits_btn.clicked.connect(self._on_check_flow_credits)
        self.flow_badge = QLabel("Flow: Memeriksa...")
        ws_btn_row.addWidget(self.goto_google_btn)
        ws_btn_row.addWidget(self.check_credits_btn)
        ws_btn_row.addStretch(1)
        ws_btn_row.addWidget(self.flow_badge)
        setup_layout.addLayout(ws_btn_row)

        root.addWidget(setup_card)

        # --- Card 2: Satu Tombol Start AI (Raka -> Sasa -> Vino) ---
        agent_card = QFrame()
        agent_card.setProperty("card", True)
        agent_layout = QVBoxLayout(agent_card)
        agent_layout.setContentsMargins(22, 18, 22, 18)
        agent_layout.setSpacing(12)

        agent_title = QLabel("2. Jalankan Agent AI (Raka → Sasa → Vino)")
        agent_title.setProperty("role", "sectionTitle")
        agent_desc = QLabel(
            "Satu klik untuk menjalankan seluruh tim AI: Raka meriset produk, Sasa menulis script & storyboard, "
            "lalu Vino menghasilkan video MP4 (Google Flow / FFmpeg) dan mengunggahnya ke Drive 'Siap Posting'."
        )
        agent_desc.setProperty("role", "mutedText")
        agent_desc.setWordWrap(True)

        agent_btn_row = QHBoxLayout()
        self.run_agents_btn = QPushButton("▶  Start AI")
        self.run_agents_btn.setProperty("variant", "primary")
        self.run_agents_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_agents_btn.clicked.connect(self._on_run_agents)
        agent_btn_row.addWidget(self.run_agents_btn)
        agent_btn_row.addStretch(1)

        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setMinimumHeight(140)
        self.log_output.setPlaceholderText("Log aktivitas Raka, Sasa & Vino akan tampil di sini...")

        agent_layout.addWidget(agent_title)
        agent_layout.addWidget(agent_desc)
        agent_layout.addLayout(agent_btn_row)
        agent_layout.addWidget(self.log_output)
        root.addWidget(agent_card)

        # --- Card 3: Dashboard Kantor 3D ---
        dash_card = QFrame()
        dash_card.setProperty("card", True)
        dash_layout = QHBoxLayout(dash_card)
        dash_layout.setContentsMargins(22, 18, 22, 18)
        dash_layout.setSpacing(14)

        dash_text = QVBoxLayout()
        dash_title = QLabel("3. Dashboard Kantor 3D")
        dash_title.setProperty("role", "sectionTitle")
        dash_desc = QLabel(
            "Pantau progres Raka, Sasa, Vino, dan Putri secara visual di browser tanpa perlu publish CSV manual."
        )
        dash_desc.setProperty("role", "mutedText")
        dash_desc.setWordWrap(True)
        dash_text.addWidget(dash_title)
        dash_text.addWidget(dash_desc)

        self.open_dashboard_btn = QPushButton("Buka Dashboard 3D ↗")
        self.open_dashboard_btn.setProperty("variant", "primary")
        self.open_dashboard_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_dashboard_btn.clicked.connect(self._on_open_dashboard)

        dash_layout.addLayout(dash_text, stretch=1)
        dash_layout.addWidget(self.open_dashboard_btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(dash_card)

        root.addStretch(1)

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        self.refresh_state()

    def refresh_state(self) -> None:
        cfg = self._config_service.get_config()
        if cfg.gemini_api_key and self.api_key_input.text() != cfg.gemini_api_key:
            self.api_key_input.setText(cfg.gemini_api_key)
        ready, _ = self._google_service.is_ready_for_sync()
        if ready and cfg.gemini_api_key:
            self.workspace_badge.setText("Siap")
            self.workspace_badge.setStyleSheet(format_pill_stylesheet("ok", self._theme_mode))
        elif ready:
            self.workspace_badge.setText("Butuh Gemini Key")
            self.workspace_badge.setStyleSheet(format_pill_stylesheet("warn", self._theme_mode))
        else:
            self.workspace_badge.setText("Hubungkan Google dulu")
            self.workspace_badge.setStyleSheet(format_pill_stylesheet("neutral", self._theme_mode))

        try:
            flow_info = self._kantor_service.get_flow_session_info()
            if flow_info.session_saved:
                self.flow_badge.setText("Flow: Sesi Tersimpan")
                self.flow_badge.setStyleSheet(format_pill_stylesheet("ok", self._theme_mode))
            else:
                self.flow_badge.setText("Flow: Ikut Login Google")
                self.flow_badge.setStyleSheet(format_pill_stylesheet("warn", self._theme_mode))
        except Exception:  # noqa: BLE001
            self.flow_badge.setText("Flow: Belum Login")
            self.flow_badge.setStyleSheet(format_pill_stylesheet("neutral", self._theme_mode))

    def _append_log(self, msg: str) -> None:
        self.log_output.append(msg)

    def _on_save_api_key(self) -> None:
        raw = self.api_key_input.text().strip()
        try:
            self._config_service.set_gemini_api_key(raw)
            self._append_log("Gemini API key berhasil disimpan.")
            self.refresh_state()
        except InvalidInputError as exc:
            self._append_log(f"Error: {exc}")

    def _on_ensure_workspace(self) -> None:
        try:
            res = self._kantor_service.ensure_workspace()
            self._append_log(
                f"Workspace Kantor AI siap (tab: {res.get('papan_kerja_tab', 'Papan Kerja')})."
            )
            self.refresh_state()
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"Gagal menyiapkan workspace: {sanitize_gemini_error(exc)}")

    def _trigger_start_from_web(self) -> bool:
        if self._worker_thread is not None and self._worker_thread.isRunning():
            return False
        ready, _ = self._google_service.is_ready_for_sync()
        if not ready or not self._config_service.get_config().gemini_api_key:
            return False
        self._start_ai_from_web.emit()
        return True

    def _on_web_start_ai(self) -> None:
        self.start_agents_if_idle()

    def start_agents_if_idle(self) -> bool:
        """Auto-start Raka & Sasa if Google + Gemini API key are ready and no run is active."""
        if self._worker_thread is not None and self._worker_thread.isRunning():
            return False
        ready, _ = self._google_service.is_ready_for_sync()
        if not ready or not self._config_service.get_config().gemini_api_key:
            return False
        self._on_run_agents()
        return True

    def _on_run_agents(self) -> None:
        if self._worker_thread is not None and self._worker_thread.isRunning():
            return
        self.run_agents_btn.setEnabled(False)
        self._append_log("Memulai Raka & Sasa...")

        thread = QThread(self)
        worker = _AgentWorker(self._kantor_service)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._append_log)
        worker.finished.connect(self._on_agents_finished)
        worker.failed.connect(self._on_agents_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._cleanup_worker)

        self._worker_thread = thread
        self._worker = worker
        thread.start()

    def _on_agents_finished(self, result: object) -> None:
        self.run_agents_btn.setEnabled(True)
        if isinstance(result, tuple) and len(result) == 2:
            raka_sasa, vino = result
            self._append_log(
                f"Selesai: Raka={raka_sasa.raka_completed}, Sasa={raka_sasa.sasa_completed}, "
                f"Vino={vino.videos_completed} (Flow={vino.flow_generated}, FFmpeg={vino.ffmpeg_fallback_generated})."
            )
            for err in list(raka_sasa.errors) + list(vino.errors):
                self._append_log(f"Peringatan: {err}")
        elif isinstance(result, KantorAgentRunSummary):
            self._append_log(
                f"Selesai: Raka={result.raka_completed}, Sasa={result.sasa_completed}, "
                f"Sisa={result.skipped_or_remaining}."
            )
            for err in result.errors:
                self._append_log(f"Peringatan: {err}")

    def _on_agents_failed(self, err: str) -> None:
        self.run_agents_btn.setEnabled(True)
        self._append_log(f"Gagal menjalankan agent: {err}")

    def _cleanup_worker(self) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        if self._worker_thread is not None:
            self._worker_thread.deleteLater()
            self._worker_thread = None

    def _on_open_dashboard(self) -> None:
        try:
            url = self._dashboard_server.start()
            QDesktopServices.openUrl(QUrl(url))
            self._append_log(f"Dashboard 3D dibuka di browser: {url}")
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"Gagal membuka Dashboard 3D: {sanitize_gemini_error(exc)}")

    def _on_login_flow(self) -> None:
        if self._vino_thread is not None and self._vino_thread.isRunning():
            return
        self.login_flow_btn.setEnabled(False)
        self.run_vino_btn.setEnabled(False)
        self._append_log("Membuka browser untuk login Google Flow (sekali saja)...")

        thread = QThread(self)
        worker = _FlowLoginWorker(self._kantor_service)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._append_log)
        worker.finished.connect(self._on_flow_login_finished)
        worker.failed.connect(self._on_flow_login_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._cleanup_vino_worker)

        self._vino_thread = thread
        self._vino_worker = worker
        thread.start()

    def _on_flow_login_finished(self, ok: bool) -> None:
        self.login_flow_btn.setEnabled(True)
        self.run_vino_btn.setEnabled(True)
        if ok:
            self._append_log("Sesi Google Flow berhasil disimpan! Ke depannya tidak perlu login lagi.")
        else:
            self._append_log("Login Google Flow belum selesai/terdeteksi. Coba klik lagi bila perlu.")
        self.refresh_state()

    def _on_flow_login_failed(self, err: str) -> None:
        self.login_flow_btn.setEnabled(True)
        self.run_vino_btn.setEnabled(True)
        self._append_log(f"Gagal login Google Flow: {err}")
        self.refresh_state()

    def _on_check_flow_credits(self) -> None:
        try:
            credits_val = self._kantor_service.check_flow_credits()
            if credits_val is None:
                self._append_log("Saldo kredit Google Flow belum terbaca (cek di halaman Flow).")
            else:
                self._append_log(f"Sisa kredit Google Flow: {credits_val}")
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"Cek kredit Flow: {sanitize_gemini_error(exc)}")

    def _on_run_vino(self) -> None:
        if self._vino_thread is not None and self._vino_thread.isRunning():
            return
        self.run_vino_btn.setEnabled(False)
        self.login_flow_btn.setEnabled(False)
        use_flow = bool(self.use_flow_checkbox.isChecked())
        self._append_log("Memulai Agent Vino (Video Generator)...")

        thread = QThread(self)
        worker = _VinoWorker(self._kantor_service, use_google_flow=use_flow)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._append_log)
        worker.finished.connect(self._on_vino_finished)
        worker.failed.connect(self._on_vino_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._cleanup_vino_worker)

        self._vino_thread = thread
        self._vino_worker = worker
        thread.start()

    def _on_vino_finished(self, summary: VinoRunSummary) -> None:
        self.run_vino_btn.setEnabled(True)
        self.login_flow_btn.setEnabled(True)
        self._append_log(
            f"Vino selesai: Total Video={summary.videos_completed} "
            f"(Flow={summary.flow_generated}, FFmpeg={summary.ffmpeg_fallback_generated}), "
            f"Sisa={summary.skipped_or_remaining}."
        )
        for err in summary.errors:
            self._append_log(f"Peringatan Vino: {err}")

    def _on_vino_failed(self, err: str) -> None:
        self.run_vino_btn.setEnabled(True)
        self.login_flow_btn.setEnabled(True)
        self._append_log(f"Gagal menjalankan Vino: {err}")

    def _cleanup_vino_worker(self) -> None:
        if self._vino_worker is not None:
            self._vino_worker.deleteLater()
            self._vino_worker = None
        if self._vino_thread is not None:
            self._vino_thread.deleteLater()
            self._vino_thread = None

    def shutdown_worker_safely(self, wait_ms: int = 3000) -> None:
        if self._worker_thread is not None and self._worker_thread.isRunning():
            self._worker_thread.quit()
            self._worker_thread.wait(wait_ms)
        if self._vino_thread is not None and self._vino_thread.isRunning():
            self._vino_thread.quit()
            self._vino_thread.wait(wait_ms)
        self._dashboard_server.stop()
