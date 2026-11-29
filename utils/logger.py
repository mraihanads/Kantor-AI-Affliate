"""Centralized logging configuration safe for both CLI and PyInstaller --windowed GUI."""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import Callable

from utils.paths import is_test_mode, validate_runtime_path_safety

_LOG_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"ya29\.[A-Za-z0-9\-_]+"), "[REDACTED]"),
    (re.compile(r"1//[A-Za-z0-9\-_]+"), "[REDACTED]"),
    (re.compile(r"GOCSPX-[A-Za-z0-9\-_]+"), "[REDACTED]"),
    (re.compile(r'("client_secret"\s*:\s*)"[^"]*"', re.IGNORECASE), r'\1"[REDACTED]"'),
    (re.compile(r'("refresh_token"\s*:\s*)"[^"]*"', re.IGNORECASE), r'\1"[REDACTED]"'),
    (re.compile(r'("access_token"\s*:\s*)"[^"]*"', re.IGNORECASE), r'\1"[REDACTED]"'),
    (re.compile(r'("token"\s*:\s*)"[^"]*"', re.IGNORECASE), r'\1"[REDACTED]"'),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(SPC_[A-Z0-9_]+\s*[=:]\s*)[^\s;,\"']+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r'("cookies"\s*:\s*)\[.*?\]', re.IGNORECASE | re.DOTALL), r"\1[REDACTED]"),
    (re.compile(r'("localStorage"\s*:\s*)\[.*?\]', re.IGNORECASE | re.DOTALL), r"\1[REDACTED]"),
    (re.compile(r'("password"\s*:\s*)"[^"]*"', re.IGNORECASE), r'\1"[REDACTED]"'),
)


def redact_sensitive_log_text(raw_text: object) -> str:
    """Scrub OAuth tokens, client secrets, cookies, and passwords before writing logs."""
    text = str(raw_text or "")
    for pattern, replacement in _LOG_REDACTION_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class SecretRedactingFilter(logging.Filter):
    """Defense-in-depth logging filter ensuring file and console logs never store raw secrets."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            scrubbed = redact_sensitive_log_text(rendered)
            if scrubbed != rendered:
                record.msg = scrubbed
                record.args = ()
        except Exception:
            pass
        return True


class CallbackLogHandler(logging.Handler):
    """Custom logging handler forwarding formatted log entries to a UI/service callback."""

    def __init__(
        self,
        callback: Callable[[str, str], None],
        level: int = logging.INFO,
    ) -> None:
        super().__init__(level=level)
        self._callback = callback
        self.addFilter(SecretRedactingFilter())
        self.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s [%(levelname)s] %(message)s",
                datefmt="%H:%M:%S",
            )
        )

    def emit(self, record: logging.LogRecord) -> None:
        try:
            formatted = self.format(record)
            self._callback(record.levelname, formatted)
        except Exception:
            self.handleError(record)


def _has_writable_stream(stream: object) -> bool:
    """Return True only when stream is non-None and provides a callable `write` method."""
    return stream is not None and callable(getattr(stream, "write", None))


def setup_logger(
    log_file: Path,
    level: str = "INFO",
    logger_name: str = "shopee_collector",
    console_output: bool = True,
    extra_handlers: list[logging.Handler] | None = None,
    *,
    test_mode: bool | None = None,
    allowed_root_dir: Path | None = None,
) -> logging.Logger:
    """Configure and return the application logger safely across CLI and --windowed EXE modes.

    Format conforms to:
        [INFO] Collector started
        [ERROR] Product processing failed
    """
    active_test_mode = is_test_mode(test_mode)
    target_log_file = (
        validate_runtime_path_safety(
            log_file,
            test_mode=active_test_mode,
            allowed_root_dir=allowed_root_dir,
            context="log_file",
        )
        if active_test_mode
        else Path(log_file)
    )
    target_log_file.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(logger_name)
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    logger.propagate = False

    # Avoid duplicate handlers if setup_logger is called multiple times
    if logger.handlers:
        for handler in list(logger.handlers):
            try:
                handler.close()
            except Exception:
                pass
            logger.removeHandler(handler)

    redactor = SecretRedactingFilter()
    file_formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    console_formatter = logging.Formatter(fmt="[%(levelname)s] %(message)s")

    file_handler = logging.FileHandler(target_log_file, mode="a", encoding="utf-8")
    file_handler.setLevel(numeric_level)
    file_handler.addFilter(redactor)
    file_handler.setFormatter(file_formatter)
    logger.addHandler(file_handler)

    # Guard against sys.stdout being None in PyInstaller --windowed / --noconsole builds
    if console_output and _has_writable_stream(sys.stdout):
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(numeric_level)
        console_handler.addFilter(redactor)
        console_handler.setFormatter(console_formatter)
        logger.addHandler(console_handler)

    if extra_handlers:
        for custom_handler in extra_handlers:
            logger.addHandler(custom_handler)

    return logger


def get_logger(logger_name: str = "shopee_collector") -> logging.Logger:
    """Return an initialized logger instance."""
    return logging.getLogger(logger_name)
