"""Lightweight localhost HTTP server for the bundled Kantor 3D dashboard."""

from __future__ import annotations

import json
import logging
import mimetypes
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable


def resolve_dashboard_assets_dir() -> Path:
    """Resolve bundled `dashboard_assets/` directory in source or PyInstaller frozen mode."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidate = Path(getattr(sys, "_MEIPASS")) / "dashboard_assets"
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent.parent / "dashboard_assets"


class KantorDashboardServer:
    """Serves the 3D Kantor AI dashboard and live OAuth-backed `/api/kantor-data.csv` on localhost."""

    def __init__(
        self,
        csv_provider: Callable[[], str],
        status_provider: Callable[[], dict[str, Any]] | None = None,
        start_ai_handler: Callable[[], bool] | None = None,
        assets_dir: Path | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._csv_provider = csv_provider
        self._status_provider = status_provider
        self._start_ai_handler = start_ai_handler
        self._assets_dir = (assets_dir or resolve_dashboard_assets_dir()).resolve()
        self._logger = logger or logging.getLogger(__name__)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def port(self) -> int:
        if self._server is None:
            return 0
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        if self._server is None:
            return ""
        return f"http://127.0.0.1:{self.port}/index.html"

    def start(self) -> str:
        """Start localhost server if not already running and return the dashboard URL."""
        with self._lock:
            if self._server is not None:
                return self.url

            assets_dir = self._assets_dir
            csv_provider = self._csv_provider
            status_provider = self._status_provider
            start_ai_handler = self._start_ai_handler
            logger = self._logger

            class _Handler(BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                    return

                def do_POST(self) -> None:  # noqa: N802
                    path_only = self.path.split("?", 1)[0]
                    if path_only == "/api/start-ai":
                        started = False
                        if start_ai_handler is not None:
                            try:
                                started = bool(start_ai_handler())
                            except Exception:
                                started = False
                        body = json.dumps({"started": started}).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_error(404)

                def do_GET(self) -> None:  # noqa: N802
                    path_only = self.path.split("?", 1)[0]
                    if path_only in ("/", ""):
                        path_only = "/index.html"

                    if path_only == "/config.js":
                        body = (
                            "window.KANTOR_CONFIG = {\n"
                            "  sheetCsvUrl: '/api/kantor-data.csv',\n"
                            "  refreshMinutes: 1\n"
                            "};\n"
                        ).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/javascript; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if path_only == "/api/agent-status.json":
                        payload = (
                            status_provider()
                            if status_provider is not None
                            else {"active": False, "agent": "idle", "task": "", "updatedAt": 0.0}
                        )
                        body = json.dumps(payload).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if path_only == "/api/kantor-data.csv":
                        try:
                            csv_text = csv_provider()
                            body = csv_text.encode("utf-8-sig")
                            self.send_response(200)
                            self.send_header("Content-Type", "text/csv; charset=utf-8")
                            self.send_header("Cache-Control", "no-store")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(f"Gagal memuat CSV Kantor AI untuk dashboard: {exc}")
                            err = str(exc).encode("utf-8")
                            self.send_response(503)
                            self.send_header("Content-Type", "text/plain; charset=utf-8")
                            self.send_header("Content-Length", str(len(err)))
                            self.end_headers()
                            self.wfile.write(err)
                        return

                    rel = path_only.lstrip("/")
                    target = (assets_dir / rel).resolve()
                    try:
                        target.relative_to(assets_dir)
                    except ValueError:
                        self.send_error(403)
                        return

                    if not target.exists() or not target.is_file():
                        self.send_error(404)
                        return

                    mime, _ = mimetypes.guess_type(str(target))
                    data = target.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

            self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name="kantor-dashboard-http",
                daemon=True,
            )
            self._thread.start()
            return self.url

    def stop(self) -> None:
        """Stop localhost server cleanly."""
        with self._lock:
            if self._server is not None:
                self._server.shutdown()
                self._server.server_close()
                self._server = None
            self._thread = None
