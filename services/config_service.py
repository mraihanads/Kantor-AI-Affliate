"""Desktop and workspace configuration management service."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

from config import (
    VALID_BROWSER_CHANNELS,
    VALID_SESSION_MODES,
    AppConfig,
    upsert_env_variable,
)
from utils.exceptions import InvalidInputError
from utils.paths import get_user_data_dir
from utils.validator import (
    extract_or_validate_drive_folder_id,
    extract_or_validate_spreadsheet_id,
    validate_product_count,
)


class ConfigService:
    """Thread-safe configuration service managing `%LOCALAPPDATA%\\ShopeeAffiliateCollector` settings.

    Reads and writes strictly to `<user_data_dir>/.env` without polluting `os.environ`
    or touching developer workspace `.env` files.
    """

    def __init__(self, user_data_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._user_data_dir = (
            Path(user_data_dir).resolve()
            if user_data_dir is not None
            else get_user_data_dir(ensure_exists=True)
        )
        self._config = AppConfig.for_desktop(user_data_dir=self._user_data_dir)
        self._config.validate()
        self._listeners: list[Callable[[AppConfig], None]] = []

    @property
    def user_data_dir(self) -> Path:
        return self._user_data_dir

    @property
    def env_file_path(self) -> Path:
        return self._config.env_file_path

    def get_config(self) -> AppConfig:
        with self._lock:
            return self._config

    def add_change_listener(self, callback: Callable[[AppConfig], None]) -> None:
        """Register a listener notified whenever configuration values change."""
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def reload(self) -> AppConfig:
        """Reload configuration from `<user_data_dir>/.env` and notify listeners."""
        with self._lock:
            new_cfg = AppConfig.for_desktop(user_data_dir=self._user_data_dir)
            new_cfg.validate()
            self._config = new_cfg
            listeners = list(self._listeners)

        for listener in listeners:
            listener(new_cfg)
        return new_cfg

    def _write_key_and_reload(self, key: str, value: str) -> AppConfig:
        with self._lock:
            upsert_env_variable(
                self._config.env_file_path,
                key,
                value,
                update_os_environ=False,
            )
            return self.reload()

    def set_spreadsheet_id(self, raw_id_or_url: str) -> AppConfig:
        """Validate a Google Spreadsheet ID or full URL and persist to user `.env`."""
        clean_id = extract_or_validate_spreadsheet_id(raw_id_or_url)
        return self._write_key_and_reload("GOOGLE_SPREADSHEET_ID", clean_id)

    def clear_spreadsheet_id(self) -> AppConfig:
        """Clear configured Google Spreadsheet ID from user `.env`."""
        return self._write_key_and_reload("GOOGLE_SPREADSHEET_ID", "")

    def set_drive_folder_id(self, raw_id_or_url: str) -> AppConfig:
        """Validate a Google Drive Folder ID or full URL and persist to user `.env`."""
        clean_id = extract_or_validate_drive_folder_id(raw_id_or_url)
        return self._write_key_and_reload("GOOGLE_DRIVE_FOLDER_ID", clean_id)

    def clear_drive_folder_id(self) -> AppConfig:
        """Clear configured Google Drive Folder ID from user `.env`."""
        return self._write_key_and_reload("GOOGLE_DRIVE_FOLDER_ID", "")

    def update_settings(
        self,
        *,
        headless: bool | None = None,
        browser_channel: str | None = None,
        session_mode: str | None = None,
        cleanup_local_screenshots: bool | None = None,
        max_products_per_keyword: int | None = None,
        navigation_timeout_ms: int | None = None,
        action_timeout_ms: int | None = None,
        screenshot_dir: str | Path | None = None,
    ) -> AppConfig:
        """Validate and persist one or more runtime preferences into `<user_data_dir>/.env`."""
        updates: dict[str, str] = {}

        if headless is not None:
            updates["HEADLESS"] = "true" if headless else "false"

        if browser_channel is not None:
            norm_ch = browser_channel.strip().lower()
            if norm_ch not in VALID_BROWSER_CHANNELS:
                raise InvalidInputError(
                    f"Browser channel tidak valid: '{browser_channel}'. Pilih dari {sorted(VALID_BROWSER_CHANNELS)}."
                )
            updates["BROWSER_CHANNEL"] = norm_ch

        if session_mode is not None:
            norm_mode = session_mode.strip().lower()
            if norm_mode not in VALID_SESSION_MODES:
                raise InvalidInputError(
                    f"Mode session tidak valid: '{session_mode}'. Pilih dari {sorted(VALID_SESSION_MODES)}."
                )
            updates["SESSION_MODE"] = norm_mode

        if cleanup_local_screenshots is not None:
            updates["CLEANUP_LOCAL_SCREENSHOTS"] = (
                "true" if cleanup_local_screenshots else "false"
            )

        if max_products_per_keyword is not None:
            valid_max = validate_product_count(max_products_per_keyword, max_limit=5000)
            updates["MAX_PRODUCTS_PER_KEYWORD"] = str(valid_max)

        if navigation_timeout_ms is not None:
            if int(navigation_timeout_ms) < 1000:
                raise InvalidInputError("Navigation timeout minimal 1000 ms.")
            updates["NAVIGATION_TIMEOUT_MS"] = str(int(navigation_timeout_ms))

        if action_timeout_ms is not None:
            if int(action_timeout_ms) < 1000:
                raise InvalidInputError("Action timeout minimal 1000 ms.")
            updates["ACTION_TIMEOUT_MS"] = str(int(action_timeout_ms))

        if screenshot_dir is not None:
            resolved_shot = Path(str(screenshot_dir).strip()).expanduser().resolve()
            updates["SCREENSHOT_DIR"] = str(resolved_shot)

        with self._lock:
            for key, val in updates.items():
                upsert_env_variable(
                    self._config.env_file_path,
                    key,
                    val,
                    update_os_environ=False,
                )
            return self.reload()
