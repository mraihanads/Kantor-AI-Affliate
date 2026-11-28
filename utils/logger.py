"""Centralized logging configuration safe for both CLI and PyInstaller --windowed GUI."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Callable


class CallbackLogHandler(logging.Handler):
    """Custom logging handler forwarding formatted log entries to a UI/service callback."""

    def __init__(
        self,
        callback: Callable[[str, str], None],
        level: int = logging.INFO,
    ) -> None:
        super().__init__(level=level)
        self._callback = callback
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
) -> logging.Logger:
    """Configure and return the application logger safely across CLI and --windowed EXE modes.

    Format conforms to:
        [INFO] Collector started
        [ERROR] Product processing failed
    """
    log_file.parent.mkdir(parents=True, exist_ok=True)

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

    file_formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    console_formatter = logging.Formatter(fmt="[%(levelname)s] %(message)s")

    file_handler = logging.FileHandler(log_file, mode="a", encoding="utf-8")
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(file_formatter)
    logger.addHandler(file_handler)

    # Guard against sys.stdout being None in PyInstaller --windowed / --noconsole builds
    if console_output and _has_writable_stream(sys.stdout):
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(numeric_level)
        console_handler.setFormatter(console_formatter)
        logger.addHandler(console_handler)

    if extra_handlers:
        for custom_handler in extra_handlers:
            logger.addHandler(custom_handler)

    return logger


def get_logger(logger_name: str = "shopee_collector") -> logging.Logger:
    """Return an initialized logger instance."""
    return logging.getLogger(logger_name)
