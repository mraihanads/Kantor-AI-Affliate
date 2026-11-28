"""Desktop and workspace configuration management service."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from config import (
    VALID_BROWSER_CHANNELS,
    VALID_LOG_LEVELS,
    VALID_SESSION_MODES,
    VALID_THEME_MODES,
    AppConfig,
    upsert_env_variable,
)
from utils.exceptions import InvalidInputError
from utils.paths import get_user_data_dir, is_frozen
from utils.validator import (
    extract_or_validate_drive_folder_id,
    extract_or_validate_spreadsheet_id,
    validate_product_count,
)

_SAFE_TEMP_PREFIXES = (".tmp_sess_", ".tmp_gcred_", ".tmp_gtok_", ".tmp_gmeta_")


@dataclass(frozen=True)
class StorageUsageSummary:
    """Safe, secret-free summary of local application storage footprint."""

    db_bytes: int
    screenshot_files: int
    screenshot_bytes: int
    log_bytes: int
    temp_files: int
    temp_bytes: int


def _safe_file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.exists() and path.is_file() else 0
    except OSError:
        return 0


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

    @staticmethod
    def is_packaged_environment() -> bool:
        return is_frozen()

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
        auto_sync_google: bool | None = None,
        max_products_per_keyword: int | None = None,
        default_target_products: int | None = None,
        max_scroll_attempts: int | None = None,
        navigation_timeout_ms: int | None = None,
        action_timeout_ms: int | None = None,
        log_level: str | None = None,
        theme_mode: str | None = None,
        screenshot_dir: str | Path | None = None,
    ) -> AppConfig:
        """Validate all candidate settings strictly before writing any key to `<user_data_dir>/.env`."""
        current_cfg = self.get_config()
        updates: dict[str, str] = {}

        if headless is not None:
            updates["HEADLESS"] = "true" if bool(headless) else "false"

        if browser_channel is not None:
            norm_ch = str(browser_channel).strip().lower()
            if norm_ch not in VALID_BROWSER_CHANNELS:
                raise InvalidInputError(
                    f"Browser channel tidak valid: '{browser_channel}'. Pilih dari {sorted(VALID_BROWSER_CHANNELS)}."
                )
            updates["BROWSER_CHANNEL"] = norm_ch

        if session_mode is not None:
            norm_mode = str(session_mode).strip().lower()
            if norm_mode not in VALID_SESSION_MODES:
                raise InvalidInputError(
                    f"Mode session tidak valid: '{session_mode}'. Pilih dari {sorted(VALID_SESSION_MODES)}."
                )
            updates["SESSION_MODE"] = norm_mode

        if cleanup_local_screenshots is not None:
            updates["CLEANUP_LOCAL_SCREENSHOTS"] = (
                "true" if bool(cleanup_local_screenshots) else "false"
            )

        if auto_sync_google is not None:
            updates["AUTO_SYNC_GOOGLE"] = "true" if bool(auto_sync_google) else "false"

        effective_max = current_cfg.max_products_per_keyword
        if max_products_per_keyword is not None:
            effective_max = validate_product_count(max_products_per_keyword, max_limit=5000)
            updates["MAX_PRODUCTS_PER_KEYWORD"] = str(effective_max)

        if default_target_products is not None:
            valid_target = validate_product_count(
                default_target_products, max_limit=effective_max
            )
            updates["DEFAULT_TARGET_PRODUCTS"] = str(valid_target)
        elif (
            max_products_per_keyword is not None
            and current_cfg.default_target_products > effective_max
        ):
            updates["DEFAULT_TARGET_PRODUCTS"] = str(effective_max)

        if max_scroll_attempts is not None:
            try:
                scroll_val = int(max_scroll_attempts)
            except (TypeError, ValueError) as exc:
                raise InvalidInputError("Max scroll attempts harus berupa angka bulat.") from exc
            if scroll_val < 1 or scroll_val > 100:
                raise InvalidInputError("Max scroll attempts harus berada di antara 1 dan 100.")
            updates["MAX_SCROLL_ATTEMPTS"] = str(scroll_val)

        if navigation_timeout_ms is not None:
            try:
                nav_ms = int(navigation_timeout_ms)
            except (TypeError, ValueError) as exc:
                raise InvalidInputError("Navigation timeout harus berupa angka bulat (ms).") from exc
            if nav_ms < 1000 or nav_ms > 300000:
                raise InvalidInputError("Navigation timeout harus di antara 1.000 ms dan 300.000 ms.")
            updates["NAVIGATION_TIMEOUT_MS"] = str(nav_ms)

        if action_timeout_ms is not None:
            try:
                act_ms = int(action_timeout_ms)
            except (TypeError, ValueError) as exc:
                raise InvalidInputError("Action timeout harus berupa angka bulat (ms).") from exc
            if act_ms < 1000 or act_ms > 180000:
                raise InvalidInputError("Action timeout harus di antara 1.000 ms dan 180.000 ms.")
            updates["ACTION_TIMEOUT_MS"] = str(act_ms)

        if log_level is not None:
            norm_lvl = str(log_level).strip().upper()
            if norm_lvl not in VALID_LOG_LEVELS:
                raise InvalidInputError(
                    f"Log level tidak valid: '{log_level}'. Pilih dari {sorted(VALID_LOG_LEVELS)}."
                )
            updates["LOG_LEVEL"] = norm_lvl

        if theme_mode is not None:
            norm_theme = str(theme_mode).strip().lower()
            if norm_theme not in VALID_THEME_MODES:
                raise InvalidInputError(
                    f"Theme mode tidak valid: '{theme_mode}'. Pilih dari {sorted(VALID_THEME_MODES)}."
                )
            updates["THEME_MODE"] = norm_theme

        if screenshot_dir is not None:
            raw_sdir = str(screenshot_dir).strip()
            if not raw_sdir:
                raise InvalidInputError("Path direktori screenshot tidak boleh kosong.")
            resolved_shot = Path(raw_sdir).expanduser().resolve()
            updates["SCREENSHOT_DIR"] = str(resolved_shot)

        if not updates:
            return current_cfg

        with self._lock:
            for key, val in updates.items():
                upsert_env_variable(
                    self._config.env_file_path,
                    key,
                    val,
                    update_os_environ=False,
                )
            updated_cfg = self.reload()

        if "LOG_LEVEL" in updates:
            numeric = getattr(logging, updated_cfg.log_level, logging.INFO)
            gui_logger = logging.getLogger("shopee_collector_gui")
            gui_logger.setLevel(numeric)
            for handler in gui_logger.handlers:
                handler.setLevel(numeric)

        return updated_cfg

    def _discover_safe_temp_files(self) -> list[Path]:
        """Locate only unmistakable leftover atomic/temp files; never touch DB, session, screenshots, or credentials."""
        cfg = self.get_config()
        candidates: list[Path] = []
        scan_dirs = {
            self._user_data_dir,
            cfg.session_dir,
            cfg.google_credentials_path.parent,
            cfg.log_dir,
        }
        for folder in scan_dirs:
            if not folder.exists() or not folder.is_dir():
                continue
            try:
                for entry in folder.iterdir():
                    if not entry.is_file():
                        continue
                    name = entry.name
                    if name.startswith(_SAFE_TEMP_PREFIXES) or name.lower().endswith(".tmp"):
                        candidates.append(entry)
            except OSError:
                continue
        return candidates

    def inspect_storage_usage(self) -> StorageUsageSummary:
        """Compute local disk usage across database, screenshots, logs, and temporary files."""
        cfg = self.get_config()
        db_bytes = _safe_file_size(cfg.db_path)
        db_bytes += _safe_file_size(Path(f"{cfg.db_path}-wal"))
        db_bytes += _safe_file_size(Path(f"{cfg.db_path}-shm"))

        shot_files = 0
        shot_bytes = 0
        if cfg.screenshot_dir.exists() and cfg.screenshot_dir.is_dir():
            try:
                for item in cfg.screenshot_dir.rglob("*.png"):
                    if item.is_file():
                        shot_files += 1
                        shot_bytes += _safe_file_size(item)
            except OSError:
                pass

        log_bytes = 0
        if cfg.log_dir.exists() and cfg.log_dir.is_dir():
            try:
                for item in cfg.log_dir.glob("*.log*"):
                    if item.is_file():
                        log_bytes += _safe_file_size(item)
            except OSError:
                pass

        temp_list = self._discover_safe_temp_files()
        temp_bytes = sum(_safe_file_size(p) for p in temp_list)

        return StorageUsageSummary(
            db_bytes=db_bytes,
            screenshot_files=shot_files,
            screenshot_bytes=shot_bytes,
            log_bytes=log_bytes,
            temp_files=len(temp_list),
            temp_bytes=temp_bytes,
        )

    def clear_temporary_files(self) -> int:
        """Delete only safe leftover temporary files (`.tmp_*` / `*.tmp`), returning removed count."""
        removed = 0
        for tmp_file in self._discover_safe_temp_files():
            try:
                tmp_file.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return removed
