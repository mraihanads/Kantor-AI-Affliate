"""Configuration loader, validator, and non-destructive .env updater."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

from dotenv import dotenv_values, load_dotenv

from utils.paths import (
    TEST_DATA_DIR_ENV_VAR,
    TEST_MODE_ENV_VAR,
    IsolatedTestPathError,
    assert_directory_tree_no_reparse_points,
    assert_no_reparse_in_path_components,
    assert_not_production_path,
    assert_path_within_test_root,
    get_test_user_data_dir,
    get_user_data_dir,
    is_frozen,
    is_test_mode,
)

BASE_DIR = Path(__file__).resolve().parent
if not is_frozen():
    _pre_test_mode_env = os.environ.get(TEST_MODE_ENV_VAR)
    _pre_test_dir_env = os.environ.get(TEST_DATA_DIR_ENV_VAR)
    load_dotenv(BASE_DIR / ".env")
    # Workspace .env must never silently activate or redirect isolated test mode
    if _pre_test_mode_env is None and TEST_MODE_ENV_VAR in os.environ:
        del os.environ[TEST_MODE_ENV_VAR]
    if _pre_test_dir_env is None and TEST_DATA_DIR_ENV_VAR in os.environ:
        del os.environ[TEST_DATA_DIR_ENV_VAR]

DEFAULT_SHOPEE_OFFER_URL = "https://affiliate.shopee.co.id/offer/product_offer"
VALID_SESSION_MODES = {"profile", "storage_state"}
VALID_BROWSER_CHANNELS = {"auto", "chromium", "chrome", "msedge"}
VALID_THEME_MODES = {"dark", "light"}
VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}

_SHEETS_ID_IN_URL_RE = re.compile(
    r"^https://docs\.google\.com/spreadsheets/(?:u/\d+/)?d/([a-zA-Z0-9-_]{15,})(?:/.*)?$"
)
_DRIVE_ID_IN_URL_RE = re.compile(
    r"^https://drive\.google\.com/drive/(?:u/\d+/)?folders/([a-zA-Z0-9-_]{10,})(?:\?.*|/.*)?$"
)


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    raise ValueError(f"Nilai boolean tidak valid pada konfigurasi: '{value}'")


def _parse_positive_int(value: str | None, default: int, field_name: str) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        parsed = int(value.strip())
    except ValueError as exc:
        raise ValueError(
            f"{field_name} harus berupa angka bulat positif, diterima: '{value}'"
        ) from exc
    if parsed <= 0:
        raise ValueError(f"{field_name} harus lebih besar dari 0, diterima: {parsed}")
    return parsed


def _resolve_path(raw_path: str, base_dir: Path = BASE_DIR) -> Path:
    path = Path(raw_path)
    if not path.is_absolute():
        return (base_dir / path).resolve()
    return path.resolve()


def _resolve_config_path(
    raw_path: str,
    raw_base_dir: Path,
    resolved_base: Path,
    *,
    test_mode: bool,
    context: str,
) -> Path:
    """Resolve a configured path, validating raw components against symlinks/junctions BEFORE `.resolve()` in test mode."""
    if test_mode:
        candidate = Path(raw_path).expanduser()
        assert_no_reparse_in_path_components(
            candidate,
            base_dir=raw_base_dir,
            context=context,
        )
    return _resolve_path(raw_path, resolved_base)


def _normalize_google_id(raw_val: str | None, url_pattern: re.Pattern[str]) -> str:
    if not raw_val:
        return ""
    cleaned = raw_val.strip()
    if not cleaned:
        return ""
    match = url_pattern.match(cleaned)
    if match:
        return match.group(1)
    return cleaned


def upsert_env_variable(
    env_path: Path,
    key: str,
    value: str,
    update_os_environ: bool = True,
) -> None:
    """Safely update or append a single key in `.env` without overwriting other keys or comments."""
    if "\n" in value or "\r" in value:
        raise ValueError("Nilai konfigurasi tidak boleh mengandung karakter baris baru.")

    if update_os_environ:
        os.environ[key] = value
    key_pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")

    if env_path.exists():
        raw_text = env_path.read_text(encoding="utf-8")
        lines = raw_text.splitlines()
        replaced = False
        updated_lines: list[str] = []
        for line in lines:
            if not replaced and key_pattern.match(line):
                updated_lines.append(f"{key}={value}")
                replaced = True
            else:
                updated_lines.append(line)
        if not replaced:
            if updated_lines and updated_lines[-1].strip() != "":
                updated_lines.append("")
            updated_lines.append(f"{key}={value}")
        env_path.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
    else:
        env_path.parent.mkdir(parents=True, exist_ok=True)
        env_path.write_text(f"{key}={value}\n", encoding="utf-8")


@dataclass(frozen=True)
class AppConfig:
    """Centralized application configuration loaded from environment or Desktop user data dir."""

    base_dir: Path
    headless: bool
    browser_channel: str
    session_dir: Path
    browser_profile_dir: Path
    storage_state_path: Path
    session_meta_path: Path
    default_session_mode: str
    navigation_timeout_ms: int
    action_timeout_ms: int
    shopee_affiliate_url: str
    google_credentials_path: Path
    google_token_path: Path
    google_spreadsheet_id: str
    google_drive_folder_id: str
    db_path: Path
    screenshot_dir: Path
    cleanup_local_screenshots: bool
    log_dir: Path
    log_file: Path
    log_level: str
    max_products_per_keyword: int
    max_scroll_attempts: int
    theme_mode: str = "dark"
    default_target_products: int = 5
    auto_sync_google: bool = True
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_config_path: Path | None = None
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    test_mode: bool = False

    @property
    def browser_user_data_dir(self) -> Path:
        """Alias for dedicated Chromium profile directory."""
        return self.browser_profile_dir

    @property
    def env_file_path(self) -> Path:
        return (self.base_dir / ".env").resolve()

    @property
    def google_meta_path(self) -> Path:
        return (self.google_credentials_path.parent / "google_meta.json").resolve()

    def runtime_paths_summary(self) -> dict[str, str]:
        """Return safe, secret-free mapping of all resolved runtime data paths."""
        summary: dict[str, str] = {
            "test_mode": str(self.test_mode),
            "base_dir": str(self.base_dir),
            "env_file_path": str(self.env_file_path),
            "db_path": str(self.db_path),
            "google_credentials_path": str(self.google_credentials_path),
            "google_token_path": str(self.google_token_path),
            "google_meta_path": str(self.google_meta_path),
            "session_dir": str(self.session_dir),
            "browser_profile_dir": str(self.browser_profile_dir),
            "storage_state_path": str(self.storage_state_path),
            "session_meta_path": str(self.session_meta_path),
            "screenshot_dir": str(self.screenshot_dir),
            "log_dir": str(self.log_dir),
            "log_file": str(self.log_file),
        }
        if self.google_oauth_config_path is not None:
            summary["google_oauth_config_path"] = str(self.google_oauth_config_path)
        return summary

    @classmethod
    def _from_mapping(
        cls,
        source: Mapping[str, str | None],
        base_dir: Path,
        default_db_rel: str = "collector.db",
        *,
        test_mode: bool = False,
    ) -> "AppConfig":
        source = {
            str(k).lstrip("\ufeff"): v
            for k, v in source.items()
            if k is not None
        }
        raw_base = Path(base_dir).expanduser()
        if test_mode:
            assert_no_reparse_in_path_components(raw_base, context="base_dir")
        resolved_base = raw_base.resolve()
        headless = _parse_bool(source.get("HEADLESS"), default=False)
        browser_channel = (source.get("BROWSER_CHANNEL") or "auto").strip().lower() or "auto"
        session_dir = _resolve_config_path(
            source.get("SESSION_DIR") or "session",
            raw_base,
            resolved_base,
            test_mode=test_mode,
            context="session_dir",
        )

        profile_raw = (
            source.get("BROWSER_PROFILE_DIR")
            or source.get("BROWSER_USER_DATA_DIR")
            or "session/browser_profile"
        )
        browser_profile_dir = _resolve_config_path(
            profile_raw,
            raw_base,
            resolved_base,
            test_mode=test_mode,
            context="browser_profile_dir",
        )
        storage_state_path = _resolve_config_path(
            source.get("STORAGE_STATE_PATH") or "session/storage_state.json",
            raw_base,
            resolved_base,
            test_mode=test_mode,
            context="storage_state_path",
        )
        session_meta_path = (session_dir / "session_meta.json").resolve()
        default_session_mode = (source.get("SESSION_MODE") or "profile").strip().lower()

        navigation_timeout_ms = _parse_positive_int(
            source.get("NAVIGATION_TIMEOUT_MS"), 30000, "NAVIGATION_TIMEOUT_MS"
        )
        action_timeout_ms = _parse_positive_int(
            source.get("ACTION_TIMEOUT_MS"), 15000, "ACTION_TIMEOUT_MS"
        )
        shopee_affiliate_url = (
            source.get("SHOPEE_AFFILIATE_URL") or DEFAULT_SHOPEE_OFFER_URL
        ).strip()

        google_credentials_path = _resolve_config_path(
            source.get("GOOGLE_CREDENTIALS_PATH") or "credentials/google_credentials.json",
            raw_base,
            resolved_base,
            test_mode=test_mode,
            context="google_credentials_path",
        )
        google_token_path = _resolve_config_path(
            source.get("GOOGLE_TOKEN_PATH") or "credentials/google_token.json",
            raw_base,
            resolved_base,
            test_mode=test_mode,
            context="google_token_path",
        )
        google_oauth_config_path = (
            _resolve_config_path(
                source.get("GOOGLE_OAUTH_CONFIG_PATH") or "config/google_oauth_client.json",
                raw_base,
                resolved_base,
                test_mode=True,
                context="google_oauth_config_path",
            )
            if test_mode
            else None
        )
        google_spreadsheet_id = _normalize_google_id(
            source.get("GOOGLE_SPREADSHEET_ID"), _SHEETS_ID_IN_URL_RE
        )
        google_drive_folder_id = _normalize_google_id(
            source.get("GOOGLE_DRIVE_FOLDER_ID"), _DRIVE_ID_IN_URL_RE
        )

        db_path = _resolve_config_path(
            source.get("DB_PATH") or default_db_rel,
            raw_base,
            resolved_base,
            test_mode=test_mode,
            context="db_path",
        )
        screenshot_dir = _resolve_config_path(
            source.get("SCREENSHOT_DIR") or "output/screenshots",
            raw_base,
            resolved_base,
            test_mode=test_mode,
            context="screenshot_dir",
        )
        cleanup_local_screenshots = _parse_bool(
            source.get("CLEANUP_LOCAL_SCREENSHOTS"), default=False
        )
        log_dir = _resolve_config_path(
            source.get("LOG_DIR") or "logs",
            raw_base,
            resolved_base,
            test_mode=test_mode,
            context="log_dir",
        )
        log_file = _resolve_config_path(
            source.get("LOG_FILE") or "logs/collector.log",
            raw_base,
            resolved_base,
            test_mode=test_mode,
            context="log_file",
        )
        log_level = (source.get("LOG_LEVEL") or "INFO").strip().upper()
        max_products_per_keyword = _parse_positive_int(
            source.get("MAX_PRODUCTS_PER_KEYWORD"), 500, "MAX_PRODUCTS_PER_KEYWORD"
        )
        max_scroll_attempts = _parse_positive_int(
            source.get("MAX_SCROLL_ATTEMPTS"), 15, "MAX_SCROLL_ATTEMPTS"
        )
        theme_raw = (source.get("THEME_MODE") or "dark").strip().lower() or "dark"
        theme_mode = theme_raw if theme_raw in VALID_THEME_MODES else "dark"
        default_target_raw = _parse_positive_int(
            source.get("DEFAULT_TARGET_PRODUCTS"), 5, "DEFAULT_TARGET_PRODUCTS"
        )
        default_target_products = min(default_target_raw, max_products_per_keyword)
        auto_sync_google = _parse_bool(source.get("AUTO_SYNC_GOOGLE"), default=True)
        google_oauth_client_id = (source.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip()
        google_oauth_client_secret = (source.get("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip()
        gemini_api_key = (source.get("GEMINI_API_KEY") or "").strip()
        gemini_model = (source.get("GEMINI_MODEL") or "gemini-3.8-flash").strip() or "gemini-3.8-flash"

        return cls(
            base_dir=resolved_base,
            headless=headless,
            browser_channel=browser_channel,
            session_dir=session_dir,
            browser_profile_dir=browser_profile_dir,
            storage_state_path=storage_state_path,
            session_meta_path=session_meta_path,
            default_session_mode=default_session_mode,
            navigation_timeout_ms=navigation_timeout_ms,
            action_timeout_ms=action_timeout_ms,
            shopee_affiliate_url=shopee_affiliate_url,
            google_credentials_path=google_credentials_path,
            google_token_path=google_token_path,
            google_spreadsheet_id=google_spreadsheet_id,
            google_drive_folder_id=google_drive_folder_id,
            db_path=db_path,
            screenshot_dir=screenshot_dir,
            cleanup_local_screenshots=cleanup_local_screenshots,
            log_dir=log_dir,
            log_file=log_file,
            log_level=log_level,
            max_products_per_keyword=max_products_per_keyword,
            max_scroll_attempts=max_scroll_attempts,
            theme_mode=theme_mode,
            default_target_products=default_target_products,
            auto_sync_google=auto_sync_google,
            google_oauth_client_id=google_oauth_client_id,
            google_oauth_client_secret=google_oauth_client_secret,
            google_oauth_config_path=google_oauth_config_path,
            gemini_api_key=gemini_api_key,
            gemini_model=gemini_model,
            test_mode=test_mode,
        )

    @classmethod
    def from_env(
        cls,
        base_dir: Path = BASE_DIR,
        *,
        test_mode: bool | None = None,
        test_data_dir: str | Path | None = None,
    ) -> "AppConfig":
        """Load configuration from `os.environ` or strictly isolated test data directory."""
        has_explicit_test_dir = test_data_dir is not None and bool(str(test_data_dir).strip())
        if test_mode is False and has_explicit_test_dir:
            raise ValueError(
                "Konfigurasi ambigu: test_data_dir tidak boleh diberikan saat test_mode=False."
            )
        active_test_mode = is_test_mode(True if has_explicit_test_dir else test_mode)
        if active_test_mode:
            data_root = get_test_user_data_dir(
                test_data_dir=test_data_dir,
                ensure_exists=True,
            )
            test_env_file = data_root / ".env"
            file_values = dotenv_values(test_env_file) if test_env_file.exists() else {}
            return cls._from_mapping(
                file_values,
                base_dir=data_root,
                default_db_rel="data/collector.db",
                test_mode=True,
            )
        return cls._from_mapping(
            os.environ,
            base_dir=base_dir,
            default_db_rel="collector.db",
            test_mode=False,
        )

    @classmethod
    def for_desktop(
        cls,
        user_data_dir: Path | None = None,
        *,
        test_mode: bool | None = None,
        test_data_dir: str | Path | None = None,
    ) -> "AppConfig":
        """Load isolated Desktop configuration stored inside `%LOCALAPPDATA%\\ShopeeAffiliateCollector`
        or an isolated test data directory when `test_mode` is enabled.

        Reads settings solely from `<user_data_dir>/.env` so developer workspace `.env`
        values, databases, or credentials are never mixed into the Desktop app.
        """
        has_explicit_test_dir = test_data_dir is not None and bool(str(test_data_dir).strip())
        if test_mode is False and has_explicit_test_dir:
            raise ValueError(
                "Konfigurasi ambigu: test_data_dir tidak boleh diberikan saat test_mode=False."
            )
        active_test_mode = is_test_mode(True if has_explicit_test_dir else test_mode)
        if user_data_dir is not None and has_explicit_test_dir:
            raw_u = Path(user_data_dir).expanduser()
            raw_t = Path(str(test_data_dir).strip()).expanduser()
            if active_test_mode:
                assert_no_reparse_in_path_components(raw_u, context="user_data_dir")
                assert_no_reparse_in_path_components(raw_t, context="test_data_dir")
            if raw_u.resolve() != raw_t.resolve():
                raise ValueError(
                    "Konfigurasi ambigu: user_data_dir dan test_data_dir mengarah ke direktori yang berbeda."
                )

        if user_data_dir is not None:
            raw_data_root = Path(user_data_dir).expanduser()
            if active_test_mode:
                assert_no_reparse_in_path_components(raw_data_root, context="user_data_dir")
                data_root = assert_not_production_path(raw_data_root, context="user_data_dir")
            else:
                data_root = raw_data_root.resolve()
        elif active_test_mode:
            data_root = get_test_user_data_dir(
                test_data_dir=test_data_dir,
                ensure_exists=True,
            )
        else:
            data_root = get_user_data_dir(ensure_exists=True)

        data_root.mkdir(parents=True, exist_ok=True)
        desktop_env_file = data_root / ".env"
        file_values = dotenv_values(desktop_env_file) if desktop_env_file.exists() else {}
        return cls._from_mapping(
            file_values,
            base_dir=data_root,
            default_db_rel="data/collector.db",
            test_mode=active_test_mode,
        )

    def validate_test_isolation(self) -> None:
        """Verify that every runtime path stays strictly inside `base_dir` and away from production."""
        resolved_base = assert_not_production_path(self.base_dir, context="base_dir")
        guarded_paths: list[tuple[str, Path]] = [
            ("env_file_path", self.env_file_path),
            ("db_path", self.db_path),
            ("session_dir", self.session_dir),
            ("browser_profile_dir", self.browser_profile_dir),
            ("storage_state_path", self.storage_state_path),
            ("session_meta_path", self.session_meta_path),
            ("google_credentials_path", self.google_credentials_path),
            ("google_token_path", self.google_token_path),
            ("google_meta_path", self.google_meta_path),
            ("screenshot_dir", self.screenshot_dir),
            ("log_dir", self.log_dir),
            ("log_file", self.log_file),
        ]
        if self.google_oauth_config_path is not None:
            guarded_paths.append(("google_oauth_config_path", self.google_oauth_config_path))

        for label, path_val in guarded_paths:
            assert_path_within_test_root(path_val, resolved_base, context=label)

        # Verify existing runtime subdirectories contain zero symlink/junction escapes
        for tree_label, tree_dir in (
            ("session_dir", self.session_dir),
            ("credentials_dir", self.google_credentials_path.parent),
            ("token_dir", self.google_token_path.parent),
            ("screenshot_dir", self.screenshot_dir),
            ("log_dir", self.log_dir),
            ("db_dir", self.db_path.parent),
        ):
            assert_directory_tree_no_reparse_points(tree_dir, context=tree_label)
        if self.google_oauth_config_path is not None:
            assert_directory_tree_no_reparse_points(
                self.google_oauth_config_path.parent,
                context="google_oauth_config_dir",
            )

    def ensure_directories(self) -> None:
        """Ensure required runtime directories exist."""
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.google_credentials_path.parent.mkdir(parents=True, exist_ok=True)
        self.google_token_path.parent.mkdir(parents=True, exist_ok=True)
        if self.google_oauth_config_path is not None:
            self.google_oauth_config_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def validate(self) -> None:
        """Validate configuration values and ensure runtime directories are ready."""
        if self.test_mode:
            self.validate_test_isolation()
        valid_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if self.log_level not in valid_levels:
            raise ValueError(
                f"LOG_LEVEL tidak valid: '{self.log_level}'. Gunakan salah satu dari {sorted(valid_levels)}."
            )

        if self.default_session_mode not in VALID_SESSION_MODES:
            raise ValueError(
                f"SESSION_MODE tidak valid: '{self.default_session_mode}'. "
                f"Gunakan salah satu dari {sorted(VALID_SESSION_MODES)}."
            )

        if self.browser_channel not in VALID_BROWSER_CHANNELS:
            raise ValueError(
                f"BROWSER_CHANNEL tidak valid: '{self.browser_channel}'. "
                f"Gunakan salah satu dari {sorted(VALID_BROWSER_CHANNELS)}."
            )

        if self.theme_mode not in VALID_THEME_MODES:
            raise ValueError(
                f"THEME_MODE tidak valid: '{self.theme_mode}'. "
                f"Gunakan salah satu dari {sorted(VALID_THEME_MODES)}."
            )

        if self.default_target_products < 1 or self.default_target_products > self.max_products_per_keyword:
            raise ValueError(
                f"DEFAULT_TARGET_PRODUCTS harus di antara 1 dan {self.max_products_per_keyword}."
            )

        parsed_url = urlparse(self.shopee_affiliate_url)
        if parsed_url.scheme != "https" or not parsed_url.netloc:
            raise ValueError(
                f"SHOPEE_AFFILIATE_URL harus berupa URL HTTPS yang valid: '{self.shopee_affiliate_url}'"
            )

        self.ensure_directories()
