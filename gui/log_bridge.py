"""Thread-safe, secret-redacting bridge between Python logging and PySide6 Qt signals."""

from __future__ import annotations

import logging
import re
from datetime import datetime

from PySide6.QtCore import QObject, Signal

from integrations.google_auth import sanitize_google_error

# Additional Shopee session/cookie patterns redacted before any log reaches GUI widgets
_COOKIE_AND_SECRET_PATTERNS = (
    re.compile(r"(SPC_[A-Z0-9_]+\s*[=:]\s*)[^\s;,\"']+", re.IGNORECASE),
    re.compile(r'("cookies"\s*:\s*)\[.*?\]', re.IGNORECASE | re.DOTALL),
    re.compile(r'("localStorage"\s*:\s*)\[.*?\]', re.IGNORECASE | re.DOTALL),
    re.compile(r'("password"\s*:\s*)"[^"]*"', re.IGNORECASE),
)


def sanitize_gui_log_text(raw_text: object) -> str:
    """Scrub OAuth tokens, client secrets, cookies, and session payloads from log messages."""
    text = sanitize_google_error(raw_text)
    for pat in _COOKIE_AND_SECRET_PATTERNS:
        text = pat.sub(r"\1[REDACTED]", text)
    return text


class QtLogSignalEmitter(QObject):
    """QObject signal carrier ensuring cross-thread logs arrive on the GUI main thread."""

    log_received = Signal(str, str, str)  # (timestamp_hhmmss, level_name, sanitized_message)


class GuiLogBridgeHandler(logging.Handler):
    """Logging handler that sanitizes records and emits them over `QtLogSignalEmitter`."""

    def __init__(self, level: int = logging.INFO) -> None:
        super().__init__(level=level)
        self.emitter = QtLogSignalEmitter()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
            raw_msg = record.getMessage()
            safe_msg = sanitize_gui_log_text(raw_msg)
            self.emitter.log_received.emit(ts, record.levelname.upper(), safe_msg)
        except Exception:
            self.handleError(record)


def attach_gui_log_bridge(logger: logging.Logger) -> GuiLogBridgeHandler:
    """Idempotently attach a single `GuiLogBridgeHandler` to `logger` without duplicates."""
    for existing in logger.handlers:
        if isinstance(existing, GuiLogBridgeHandler):
            return existing

    bridge = GuiLogBridgeHandler(level=logger.level or logging.INFO)
    logger.addHandler(bridge)
    return bridge
