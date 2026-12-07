"""Service layer orchestrating Kantor AI workspace, Raka/Sasa agents, and Dashboard 3D CSV."""

from __future__ import annotations

import csv
import io
import logging
import threading
import time
from typing import Any, Callable

from integrations.kantor_ai_agents import (
    GeminiJsonClient,
    KantorAgentRunSummary,
    KantorAiAgentRunner,
)
from integrations.vino_agent import VinoAgentRunner, VinoRunSummary
from integrations.vino_flow_client import FlowSessionInfo, VinoFlowClient
from services.config_service import ConfigService
from services.google_service import GoogleService
from utils.exceptions import GoogleIntegrationError


class KantorAiService:
    """High-level service for Kantor AI automation inside the unified desktop app."""

    def __init__(
        self,
        config_service: ConfigService,
        google_service: GoogleService,
        logger: logging.Logger,
    ) -> None:
        self._config_service = config_service
        self._google_service = google_service
        self._logger = logger
        self._status_lock = threading.Lock()
        self._live_status: dict[str, Any] = {
            "active": False,
            "agent": "idle",
            "task": "",
            "agents": {},
            "updatedAt": 0.0,
        }

    def get_live_status(self) -> dict[str, Any]:
        """Return thread-safe snapshot of current agent activity for the 3D Dashboard."""
        with self._status_lock:
            snap = dict(self._live_status)
            snap["agents"] = dict(self._live_status.get("agents") or {})
            return snap

    def _set_live_status(self, *, active: bool, agent: str, task: str) -> None:
        with self._status_lock:
            agents = dict(self._live_status.get("agents") or {})
            if not active:
                if agent and agent != "idle":
                    agents.pop(agent, None)
                else:
                    agents.clear()
            elif agent and agent != "idle":
                if task:
                    agents[agent] = task
                else:
                    agents.pop(agent, None)
            primary_agent = next(iter(agents), "idle") if agents else (agent if active else "idle")
            primary_task = " · ".join(agents.values()) if agents else (task if active else "")
            self._live_status = {
                "active": bool(agents) or active,
                "agent": primary_agent,
                "task": primary_task,
                "agents": agents,
                "updatedAt": time.time(),
            }

    def ensure_workspace(self) -> dict[str, str]:
        """Ensure `Foto Produk`, `Siap Posting`, and `Papan Kerja` exist and sync unqueued rows."""
        ready, reason = self._google_service.is_ready_for_sync()
        if not ready:
            raise GoogleIntegrationError(reason)
        res = self._google_service.manager.ensure_kantor_ai_workspace()
        cfg = self._config_service.get_config()
        try:
            self._google_service.manager.sheets_client.sync_collector_sheet_to_kantor(
                cfg.google_spreadsheet_id
            )
        except Exception as exc:  # noqa: BLE001
            self._logger.warning(f"Backfill Sheet1 -> Papan Kerja dilewati: {exc}")
        return res

    def run_agents(
        self,
        *,
        max_calls: int = 100,
        delay_seconds: float = 1.5,
        on_progress: Callable[[str], None] | None = None,
    ) -> KantorAgentRunSummary:
        """Run Raka & Sasa on all pending `Riset` rows in `Papan Kerja`."""
        ready, reason = self._google_service.is_ready_for_sync()
        if not ready:
            raise GoogleIntegrationError(reason)

        cfg = self._config_service.get_config()
        if not cfg.gemini_api_key:
            raise GoogleIntegrationError(
                "Gemini API key belum diatur. Simpan API key di Pengaturan atau halaman Kantor AI."
            )

        gemini = GeminiJsonClient(
            api_key=cfg.gemini_api_key,
            preferred_model=cfg.gemini_model,
            logger=self._logger,
        )
        runner = KantorAiAgentRunner(
            sheets_client=self._google_service.manager.sheets_client,
            drive_client=self._google_service.manager.drive_client,
            gemini_client=gemini,
            logger=self._logger,
        )

        def _handle_agent_status(agent_name: str, msg: str) -> None:
            self._set_live_status(active=True, agent=agent_name, task=msg)

        def _handle_progress(msg: str) -> None:
            if on_progress is not None:
                on_progress(msg)

        self._set_live_status(active=True, agent="raka", task="Menarik antrean produk ke Papan Kerja...")
        try:
            try:
                self._google_service.manager.sheets_client.sync_collector_sheet_to_kantor(
                    cfg.google_spreadsheet_id
                )
            except Exception as exc:  # noqa: BLE001
                self._logger.warning(f"Backfill Sheet1 -> Papan Kerja dilewati: {exc}")
            return runner.process_pending_rows(
                cfg.google_spreadsheet_id,
                drive_folder_id=cfg.google_drive_folder_id,
                max_calls=max_calls,
                delay_seconds=delay_seconds,
                on_progress=_handle_progress,
                on_agent_status=_handle_agent_status,
            )
        finally:
            self._set_live_status(active=False, agent="raka", task="")
            self._set_live_status(active=False, agent="sasa", task="")

    def fetch_papan_kerja_csv(self) -> str:
        """Fetch `Papan Kerja` rows via OAuth Sheets API and serialize as RFC 4180 CSV."""
        ready, reason = self._google_service.is_ready_for_sync()
        if not ready:
            raise GoogleIntegrationError(reason)

        cfg = self._config_service.get_config()
        sheets_client = self._google_service.manager.sheets_client
        sheets_client.ensure_kantor_worksheet(cfg.google_spreadsheet_id)
        rows = sheets_client.read_kantor_rows(cfg.google_spreadsheet_id)

        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        for r in rows:
            writer.writerow(r)
        return buf.getvalue()

    def get_flow_client(self) -> VinoFlowClient:
        """Build a `VinoFlowClient` bound to the active persistent session directory."""
        cfg = self._config_service.get_config()
        return VinoFlowClient(
            session_root=cfg.session_dir,
            logger=self._logger,
            headless=bool(cfg.headless),
        )

    def get_flow_session_info(self) -> FlowSessionInfo:
        """Return whether a persistent Google Flow Chrome session is saved."""
        return self.get_flow_client().get_session_info()

    def login_google_flow(
        self, *, on_progress: Callable[[str], None] | None = None
    ) -> bool:
        """Open Chrome so the user can sign in once to Google Flow (saved persistently)."""
        return self.get_flow_client().login_interactive(on_progress=on_progress)

    def check_flow_credits(self) -> int | None:
        """Read remaining Google Flow credits using the saved Chrome session."""
        return self.get_flow_client().check_credits()

    def run_vino(
        self,
        *,
        use_google_flow: bool = True,
        fallback_to_ffmpeg: bool = False,
        max_videos: int = 10,
        on_progress: Callable[[str], None] | None = None,
    ) -> VinoRunSummary:
        """Run Agent Vino on all pending `Script` rows in `Papan Kerja`."""
        ready, reason = self._google_service.is_ready_for_sync()
        if not ready:
            raise GoogleIntegrationError(reason)

        cfg = self._config_service.get_config()
        output_root = cfg.screenshot_dir.parent
        flow_client = self.get_flow_client()
        runner = VinoAgentRunner(
            sheets_client=self._google_service.manager.sheets_client,
            drive_client=self._google_service.manager.drive_client,
            flow_client=flow_client,
            output_root=output_root,
            logger=self._logger,
        )

        def _handle_agent_status(agent_name: str, msg: str) -> None:
            self._set_live_status(active=True, agent=agent_name, task=msg)

        def _handle_progress(msg: str) -> None:
            if on_progress is not None:
                on_progress(msg)

        self._set_live_status(active=True, agent="vino", task="Vino menyiapkan produksi video...")
        try:
            return runner.process_pending_rows(
                cfg.google_spreadsheet_id,
                drive_folder_id=cfg.google_drive_folder_id,
                use_google_flow=use_google_flow,
                fallback_to_ffmpeg=fallback_to_ffmpeg,
                max_videos=max_videos,
                on_progress=_handle_progress,
                on_agent_status=_handle_agent_status,
            )
        finally:
            self._set_live_status(active=False, agent="vino", task="")

    def run_pipeline_one_by_one(
        self,
        *,
        on_progress: Callable[[str], None] | None = None,
    ) -> tuple[KantorAgentRunSummary, VinoRunSummary]:
        """Execute Raka -> Sasa -> Vino (Storyboard + Video) strictly 1 product at a time."""
        ready, reason = self._google_service.is_ready_for_sync()
        if not ready:
            raise GoogleIntegrationError(reason)

        cfg = self._config_service.get_config()
        if not cfg.gemini_api_key:
            raise GoogleIntegrationError(
                "Gemini API key belum diatur. Simpan API key di Pengaturan atau halaman Kantor AI."
            )

        self.ensure_workspace()
        sheets_client = self._google_service.manager.sheets_client
        drive_client = self._google_service.manager.drive_client
        gemini = GeminiJsonClient(
            api_key=cfg.gemini_api_key,
            preferred_model=cfg.gemini_model,
            logger=self._logger,
        )
        raka_sasa_runner = KantorAiAgentRunner(
            sheets_client=sheets_client,
            drive_client=drive_client,
            gemini_client=gemini,
            logger=self._logger,
        )
        vino_runner = VinoAgentRunner(
            sheets_client=sheets_client,
            drive_client=drive_client,
            flow_client=self.get_flow_client(),
            output_root=cfg.screenshot_dir.parent,
            logger=self._logger,
        )

        rows = sheets_client.read_kantor_rows(cfg.google_spreadsheet_id)
        if len(rows) < 2:
            return KantorAgentRunSummary(), VinoRunSummary()

        col_map = raka_sasa_runner._build_header_map(rows[0])
        rs_total = KantorAgentRunSummary()
        vino_total = VinoRunSummary()

        def _on_agent_status(agent_name: str, msg: str) -> None:
            self._set_live_status(active=bool(msg), agent=agent_name, task=msg)

        for row_num, raw_row in enumerate(rows[1:], start=2):
            status = raka_sasa_runner._cell(list(raw_row), col_map, "status").lower()
            link_video = raka_sasa_runner._cell(list(raw_row), col_map, "link video")
            if status in ("siap posting", "tayang") or link_video:
                continue

            if status == "riset":
                rs_res = raka_sasa_runner.process_pending_rows(
                    cfg.google_spreadsheet_id,
                    drive_folder_id=cfg.google_drive_folder_id,
                    generate_storyboard_image=False,
                    target_row_num=row_num,
                    on_progress=on_progress,
                    on_agent_status=_on_agent_status,
                )
                rs_total.total_riset_pending += rs_res.total_riset_pending
                rs_total.raka_completed += rs_res.raka_completed
                rs_total.sasa_completed += rs_res.sasa_completed
                rs_total.errors.extend(rs_res.errors)
                if rs_res.errors:
                    # Skip Vino for this row if Raka/Sasa failed; continue to next product
                    continue

            vino_res = vino_runner.process_pending_rows(
                cfg.google_spreadsheet_id,
                drive_folder_id=cfg.google_drive_folder_id,
                use_google_flow=True,
                fallback_to_ffmpeg=False,
                require_storyboard=True,
                target_row_num=row_num,
                on_progress=on_progress,
                on_agent_status=_on_agent_status,
            )
            vino_total.total_script_pending += vino_res.total_script_pending
            vino_total.videos_completed += vino_res.videos_completed
            vino_total.flow_generated += vino_res.flow_generated
            vino_total.ffmpeg_fallback_generated += vino_res.ffmpeg_fallback_generated
            vino_total.errors.extend(vino_res.errors)

        self._set_live_status(active=False, agent="idle", task="")
        return rs_total, vino_total
