"""Session Management service wrapping SessionManager for non-CLI Desktop GUI usage."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable

from browser.session_manager import (
    AuthCheckResult,
    SessionManager,
    SessionStatusReport,
)
from config import AppConfig
from services.config_service import ConfigService


class SessionService:
    """Provides CLI-free Shopee Affiliate session operations with thread-safe login confirmation."""

    def __init__(
        self,
        config_service: ConfigService,
        logger: logging.Logger,
        session_manager: SessionManager | None = None,
    ) -> None:
        self._config_service = config_service
        self._logger = logger
        self._lock = threading.RLock()
        self._session_manager = session_manager or SessionManager(
            config=config_service.get_config(),
            logger=logger,
        )

        # Gate coordinating interactive manual browser login between worker thread and GUI main thread
        self._login_gate = threading.Event()
        self._login_confirmed = False

        self._config_service.add_change_listener(self._on_config_updated)

    def _on_config_updated(self, new_config: AppConfig) -> None:
        with self._lock:
            self._session_manager.refresh_config(new_config)

    @property
    def session_manager(self) -> SessionManager:
        with self._lock:
            return self._session_manager

    def get_status(self, verify_online: bool = False) -> SessionStatusReport:
        """Return safe session status report (never exposes cookies or session state)."""
        return self.session_manager.get_status(verify_online=verify_online)

    def has_usable_session(self) -> bool:
        return self.session_manager.has_usable_local_session()

    def set_active_mode(self, mode: str) -> SessionStatusReport:
        self.session_manager.set_active_mode(mode)
        return self.session_manager.get_status(verify_online=False)

    def import_storage_state(self, source_path: str | Path) -> SessionStatusReport:
        """Validate and import a local Playwright storage_state JSON file."""
        self.session_manager.import_storage_state(source_path)
        return self.session_manager.get_status(verify_online=False)

    def validate_import_source(self, source_path: str | Path) -> None:
        """Validate a candidate storage state file without writing or exposing its content."""
        self.session_manager.validate_import_source(source_path)

    def has_any_session_data(self) -> bool:
        """True when a browser profile or storage state exists locally (any mode)."""
        mgr = self.session_manager
        return mgr.has_profile_session() or mgr.has_storage_state()

    def validate_session(self) -> AuthCheckResult:
        """Verify the active local session against the Shopee Affiliate URL (blocking; run in a worker).

        Reuses `SessionManager.verify_live_session`; no product scraping is performed.
        """
        return self.session_manager.verify_live_session()

    def reset_session(self) -> SessionStatusReport:
        """Delete all local browser profile & storage state files safely."""
        self.complete_interactive_login(confirmed=False)
        self.session_manager.reset_session()
        return self.session_manager.get_status(verify_online=False)

    def run_interactive_profile_login(
        self,
        on_browser_ready: Callable[[str], None] | None = None,
        on_status_message: Callable[[str], None] | None = None,
    ) -> AuthCheckResult:
        """Open isolated browser profile in the calling worker thread and wait for GUI confirmation.

        Playwright Sync API remains strictly on the calling worker thread while the GUI thread
        unblocks completion via `complete_interactive_login(confirmed=True/False)`.
        """
        self._login_gate.clear()
        self._login_confirmed = False
        target_url = self._config_service.get_config().shopee_affiliate_url

        def _status_sink(msg: str) -> None:
            if on_status_message is not None and msg.strip():
                on_status_message(msg.strip())

        def _wait_for_gui_confirmation() -> bool:
            if on_browser_ready is not None:
                on_browser_ready(target_url)
            self._login_gate.wait()
            return self._login_confirmed

        return self.session_manager.configure_browser_profile_session(
            output_fn=_status_sink,
            confirm_callback=_wait_for_gui_confirmation,
        )

    def complete_interactive_login(self, confirmed: bool = True) -> None:
        """Unblock `run_interactive_profile_login` from the GUI thread after user finishes or cancels."""
        self._login_confirmed = bool(confirmed)
        self._login_gate.set()
