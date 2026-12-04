"""Kantor AI page: Gemini API Key, Raka & Sasa agent runner, and Dashboard 3D launcher."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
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
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.kantor_ai_service import KantorAiService
from utils.exceptions import InvalidInputError


class _AgentWorker(QObject):
    """Background worker running Raka & Sasa without blocking the Qt event loop."""

    progress = Signal(str)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, kantor_service: KantorAiService) -> None:
        super().__init__()
        self._service = kantor_service

    def run(self) -> None:
        try:
            self._service.ensure_workspace()
            summary = self._service.run_agents(on_progress=self.progress.emit)
            self.finished.emit(summary)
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
        ws_btn_row.addWidget(self.goto_google_btn)
        ws_btn_row.addStretch(1)
        setup_layout.addLayout(ws_btn_row)

        root.addWidget(setup_card)

        # --- Card 2: Agent Raka & Sasa ---
        agent_card = QFrame()
        agent_card.setProperty("card", True)
        agent_layout = QVBoxLayout(agent_card)
        agent_layout.setContentsMargins(22, 18, 22, 18)
        agent_layout.setSpacing(12)

        agent_title = QLabel("2. Jalankan Agent AI (Raka → Sasa)")
        agent_title.setProperty("role", "sectionTitle")
        agent_desc = QLabel(
            "Raka menganalisis foto produk di Papan Kerja (Status 'Riset'), lalu Sasa menulis Script VO, "
            "Prompt Storyboard, Prompt Flow, dan Caption hingga Status berubah ke 'Script'."
        )
        agent_desc.setProperty("role", "mutedText")
        agent_desc.setWordWrap(True)

        agent_btn_row = QHBoxLayout()
        self.run_agents_btn = QPushButton("▶  Start AI (Raka & Sasa)")
        self.run_agents_btn.setProperty("variant", "primary")
        self.run_agents_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_agents_btn.clicked.connect(self._on_run_agents)
        agent_btn_row.addWidget(self.run_agents_btn)
        agent_btn_row.addStretch(1)

        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setMinimumHeight(130)
        self.log_output.setPlaceholderText("Log aktivitas Raka & Sasa akan tampil di sini...")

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

    def _on_agents_finished(self, summary: KantorAgentRunSummary) -> None:
        self.run_agents_btn.setEnabled(True)
        self._append_log(
            f"Selesai: Raka={summary.raka_completed}, Sasa={summary.sasa_completed}, "
            f"Sisa={summary.skipped_or_remaining}."
        )
        for err in summary.errors:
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

    def shutdown_worker_safely(self, wait_ms: int = 3000) -> None:
        if self._worker_thread is not None and self._worker_thread.isRunning():
            self._worker_thread.quit()
            self._worker_thread.wait(wait_ms)
        self._dashboard_server.stop()
