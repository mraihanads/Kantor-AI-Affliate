"""Secure local Session Management for Playwright Chromium profile and storage state."""

from __future__ import annotations

import getpass
import json
import logging
import os
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Playwright, TimeoutError as PlaywrightTimeoutError, sync_playwright

from config import AppConfig, VALID_SESSION_MODES
from utils.logger import redact_sensitive_log_text
from utils.paths import (
    IsolatedTestPathError,
    assert_directory_tree_no_reparse_points,
    assert_no_reparse_in_path_components,
    assert_not_production_path,
    assert_path_within_test_root,
    is_frozen,
    is_reparse_point_or_symlink,
)
from utils.exceptions import (
    CollectorNetworkError,
    CollectorTimeoutError,
    InvalidInputError,
    LoginRequiredError,
    SessionExpiredError,
    SessionSecurityError,
    VerificationGateError,
)

_MAX_STORAGE_STATE_BYTES = 10 * 1024 * 1024  # 10 MB safety ceiling

# Common local Chromium-based browser executable locations for automatic fallback
_CHROME_PATHS_WINDOWS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)
_MSEDGE_PATHS_WINDOWS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)

# URL markers indicating unauthenticated login pages
_LOGIN_URL_MARKERS = (
    "/login",
    "/signin",
    "/buyer/login",
    "accounts.shopee",
    "passport.shopee",
    "accounts.google.com/v3/signin",
    "accounts.google.com/servicelogin",
)

# URL markers indicating anti-bot / CAPTCHA / OTP verification gates (MUST NEVER BYPASS)
_VERIFICATION_URL_MARKERS = (
    "/verify/captcha",
    "/verify/traffic",
    "/verify/ivar",
    "/verify/otp",
    "/security_check",
    " challenge",
)


@dataclass(frozen=True)
class AuthCheckResult:
    """Read-only result of checking authentication status on a target page."""

    authenticated: bool
    verification_blocked: bool
    status_label: str
    message: str


@dataclass(frozen=True)
class SessionStatusReport:
    """Safe, redacted summary of local session artifacts and authentication status."""

    active_mode: str
    profile_exists: bool
    storage_state_exists: bool
    permissions_secured: bool
    target_url: str
    headless_configured: bool
    last_updated_at: str
    last_verified_at: str
    auth_status: str
    detail_message: str


def _has_local_chrome() -> bool:
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        candidates = list(_CHROME_PATHS_WINDOWS)
        if local_app_data:
            candidates.append(str(Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        return any(Path(p).exists() for p in candidates)
    return shutil.which("google-chrome") is not None or Path("/Applications/Google Chrome.app").exists()


def _has_local_msedge() -> bool:
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        candidates = list(_MSEDGE_PATHS_WINDOWS)
        if local_app_data:
            candidates.append(str(Path(local_app_data) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
        return any(Path(p).exists() for p in candidates)
    return shutil.which("microsoft-edge") is not None


def resolve_chromium_channel(
    pw: Playwright,
    preferred_channel: str = "auto",
    logger: logging.Logger | None = None,
) -> str | None:
    """Resolve Playwright Chromium launch channel.

    Returns:
        None to use Playwright's bundled Chromium binary, or 'chrome'/'msedge'
        when falling back to an installed system Chromium-based browser.
    """
    pref = (preferred_channel or "auto").strip().lower()
    if pref == "chromium":
        return None
    if pref in {"chrome", "msedge"}:
        return pref

    # pref == 'auto': check if bundled Playwright Chromium is already installed
    try:
        bundled_exec = Path(pw.chromium.executable_path)
        if bundled_exec.exists():
            return None
    except Exception:
        pass

    if _has_local_chrome():
        if logger is not None:
            logger.info(
                "Menggunakan browser lokal berbasis Chromium (Google Chrome) dengan profil terisolasi aplikasi."
            )
        return "chrome"

    if _has_local_msedge():
        if logger is not None:
            logger.info(
                "Menggunakan browser lokal berbasis Chromium (Microsoft Edge) dengan profil terisolasi aplikasi."
            )
        return "msedge"

    return None


def build_chromium_launch_kwargs(
    pw: Playwright,
    preferred_channel: str = "auto",
    logger: logging.Logger | None = None,
    **extra_kwargs: Any,
) -> dict[str, Any]:
    """Construct keyword arguments for `pw.chromium.launch` or `launch_persistent_context`."""
    kwargs = dict(extra_kwargs)
    channel = resolve_chromium_channel(pw, preferred_channel=preferred_channel, logger=logger)
    if channel is not None:
        kwargs["channel"] = channel
    return kwargs


def _summarize_playwright_error(exc: Exception) -> str:
    """Extract a concise, secret-redacted first-line diagnostic reason from a Playwright exception."""
    raw = str(exc or "").strip()
    if not raw:
        return type(exc).__name__
    first_line = raw.split("Call log:")[0].strip().splitlines()[0].strip()
    scrubbed = " ".join(redact_sensitive_log_text(first_line).split())
    if len(scrubbed) > 200:
        scrubbed = scrubbed[:197] + "..."
    return scrubbed or type(exc).__name__


def _describe_playwright_launch_error(exc: Exception) -> str:
    """Produce a safe, user-friendly explanation for browser launch errors without leaking state."""
    raw = str(exc).lower()
    if (
        "executable doesn't exist" in raw
        or "playwright install" in raw
        or "chromium distribution" in raw
        or "no chromium-based browser found" in raw
    ):
        if is_frozen():
            return (
                "Browser berbasis Chromium belum ditemukan pada komputer ini. "
                "Silakan instal Google Chrome atau Microsoft Edge terlebih dahulu lalu coba kembali."
            )
        return (
            "Browser Chromium belum ditemukan. Instal Google Chrome / Microsoft Edge atau jalankan: "
            "python -m playwright install chromium"
        )
    if "processsingleton" in raw or "profile appears to be in use" in raw or "user data directory is already in use" in raw:
        return (
            "Profil browser aplikasi sedang digunakan oleh jendela browser lain yang masih terbuka. "
            "Tutup jendela browser tersebut terlebih dahulu lalu coba kembali."
        )
    return "Gagal membuka atau mengakses browser Chromium. Pastikan instalasi browser tersedia dan profil tidak terkunci."


def _describe_playwright_navigation_error(exc: Exception) -> str:
    """Produce a safe, accurate explanation for page navigation / network failures after browser launch."""
    raw = str(exc).lower()
    if any(
        token in raw
        for token in (
            "err_name_not_resolved",
            "err_internet_disconnected",
            "err_address_unreachable",
            "err_network_changed",
            "err_connection_timed_out",
            "err_timed_out",
            "err_dns_",
        )
    ):
        return (
            "Browser berhasil dibuka, tetapi koneksi jaringan atau DNS ke alamat tujuan gagal. "
            "Periksa sambungan internet Anda lalu coba kembali."
        )
    if any(
        token in raw
        for token in (
            "err_connection_refused",
            "err_connection_reset",
            "err_connection_closed",
            "err_cert_",
            "err_ssl_",
        )
    ):
        return (
            "Browser berhasil dibuka, tetapi koneksi ke server tujuan ditolak atau terputus."
        )
    if "target page, context or browser has been closed" in raw or "browser has been closed" in raw:
        return "Jendela browser tertutup sebelum pemuatan halaman verifikasi selesai."
    return "Browser berhasil dibuka, tetapi gagal memuat halaman verifikasi karena kendala jaringan."


def apply_secure_permissions(target_path: Path) -> bool:
    """Apply restrictive OS permissions so only the current user can access session files.

    Returns True if OS-level permission tightening succeeded cleanly.
    """
    if not target_path.exists():
        return False

    try:
        if os.name == "nt":
            os.chmod(target_path, stat.S_IREAD | stat.S_IWRITE)
            username = os.environ.get("USERNAME") or getpass.getuser()
            if username:
                grant_spec = f"{username}:(OI)(CI)F" if target_path.is_dir() else f"{username}:(F)"
                no_window_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                proc = subprocess.run(
                    [
                        "icacls",
                        str(target_path),
                        "/inheritance:r",
                        "/grant:r",
                        grant_spec,
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    creationflags=no_window_flag,
                )
                return proc.returncode == 0
            return True
        else:
            mode = 0o700 if target_path.is_dir() else 0o600
            os.chmod(target_path, mode)
            return True
    except OSError:
        return False


def assert_not_session_artifact(file_path: Path, session_dir: Path) -> None:
    """Prevent session files or storage state from ever being uploaded or exported externally."""
    resolved_file = file_path.resolve()
    resolved_session_dir = session_dir.resolve()

    try:
        resolved_file.relative_to(resolved_session_dir)
        is_inside_session = True
    except ValueError:
        is_inside_session = False

    lower_name = resolved_file.name.lower()
    if (
        is_inside_session
        or "storage_state" in lower_name
        or lower_name.endswith(".cookies.json")
        or lower_name == "session_meta.json"
    ):
        raise SessionSecurityError(
            "Operasi ditolak demi keamanan: file session atau storage state dilarang "
            "diunggah atau diekspor ke layanan eksternal."
        )


def validate_storage_state_structure(raw_bytes: bytes) -> dict[str, object]:
    """Validate Playwright storage_state JSON structure without exposing or mutating values.

    Never logs, displays, or alters cookie/token values.
    """
    if not raw_bytes or not raw_bytes.strip():
        raise InvalidInputError("File storage state kosong.")
    if len(raw_bytes) > _MAX_STORAGE_STATE_BYTES:
        raise InvalidInputError("Ukuran file storage state melebihi batas aman (10 MB).")

    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidInputError(
            "File storage state bukan berkas JSON UTF-8 yang valid."
        ) from exc

    if not isinstance(parsed, dict):
        raise InvalidInputError(
            "Format storage state tidak valid: struktur utama harus berupa objek JSON."
        )

    cookies = parsed.get("cookies", [])
    origins = parsed.get("origins", [])

    if not isinstance(cookies, list):
        raise InvalidInputError(
            "Format storage state tidak valid: field 'cookies' harus berupa list."
        )
    if not isinstance(origins, list):
        raise InvalidInputError(
            "Format storage state tidak valid: field 'origins' harus berupa list."
        )

    required_cookie_fields = {"name", "value", "domain", "path"}
    for idx, cookie in enumerate(cookies):
        if not isinstance(cookie, dict):
            raise InvalidInputError(
                f"Format storage state tidak valid: entri cookie ke-{idx + 1} bukan objek."
            )
        missing = required_cookie_fields - set(cookie.keys())
        if missing:
            raise InvalidInputError(
                f"Format storage state tidak valid: entri cookie ke-{idx + 1} kehilangan atribut wajib."
            )
        for field in required_cookie_fields:
            if not isinstance(cookie[field], str):
                raise InvalidInputError(
                    f"Format storage state tidak valid: atribut '{field}' pada entri ke-{idx + 1} harus bertipe string."
                )

    for idx, origin_entry in enumerate(origins):
        if not isinstance(origin_entry, dict):
            raise InvalidInputError(
                f"Format storage state tidak valid: entri origin ke-{idx + 1} bukan objek."
            )
        if not isinstance(origin_entry.get("origin"), str) or not isinstance(
            origin_entry.get("localStorage", []), list
        ):
            raise InvalidInputError(
                f"Format storage state tidak valid: struktur origin ke-{idx + 1} tidak sesuai standar Playwright."
            )

    if not cookies and not origins:
        raise InvalidInputError(
            "File storage state tidak memiliki data sesi (cookies maupun origins kosong)."
        )

    # Return unmodified structure (never manipulate cookies)
    return parsed


def inspect_url_and_dom_auth(
    current_url: str, has_password_field: bool = False, has_captcha_gate: bool = False
) -> AuthCheckResult:
    """Evaluate authentication status purely from URL and safe boolean DOM indicators."""
    lowered_url = (current_url or "").strip().lower()

    if not lowered_url or lowered_url == "about:blank":
        return AuthCheckResult(
            authenticated=False,
            verification_blocked=False,
            status_label="Unauthenticated",
            message="Halaman target belum dimuat. Autentikasi diperlukan.",
        )

    if has_captcha_gate or any(marker in lowered_url for marker in _VERIFICATION_URL_MARKERS):
        return AuthCheckResult(
            authenticated=False,
            verification_blocked=True,
            status_label="Verification Required",
            message=(
                "Proteksi verifikasi platform (CAPTCHA / OTP / Security Check) terdeteksi. "
                "Proses dihentikan tanpa bypass. Silakan lakukan autentikasi manual."
            ),
        )

    if has_password_field or any(marker in lowered_url for marker in _LOGIN_URL_MARKERS):
        return AuthCheckResult(
            authenticated=False,
            verification_blocked=False,
            status_label="Expired / Login Required",
            message="Sesi kedaluwarsa atau belum login. Autentikasi diperlukan.",
        )

    parsed = urlparse(lowered_url)
    if "affiliate.shopee.co.id" in parsed.netloc:
        return AuthCheckResult(
            authenticated=True,
            verification_blocked=False,
            status_label="Authenticated",
            message="Sesi Shopee Affiliate valid dan aktif.",
        )

    if parsed.netloc in {"docs.google.com", "drive.google.com"}:
        return AuthCheckResult(
            authenticated=True,
            verification_blocked=False,
            status_label="Authenticated",
            message="Sesi layanan Google valid dan aktif.",
        )

    return AuthCheckResult(
        authenticated=False,
        verification_blocked=False,
        status_label="Unverified Redirect",
        message="Halaman dialihkan ke luar domain target yang diizinkan. Autentikasi diperlukan.",
    )


def _is_entry_reparse(entry: os.DirEntry[str], entry_path: Path) -> bool:
    """Detect symlink/junction on a `DirEntry` and its `Path` immediately before acting on it."""
    try:
        if entry.is_symlink():
            return True
    except OSError:
        return True
    entry_junc = getattr(entry, "is_junction", None)
    if callable(entry_junc):
        try:
            if entry_junc():
                return True
        except OSError:
            return True
    return is_reparse_point_or_symlink(entry_path)


def _safe_unlink_no_follow(target_file: Path, *, context: str = "file") -> None:
    """Re-verify non-reparse status immediately before unlinking a single file."""
    if is_reparse_point_or_symlink(target_file):
        raise SessionSecurityError(
            f"Operasi hapus ditolak ({context}): symlink/junction terdeteksi pada '{target_file}'."
        )
    target_file.unlink(missing_ok=True)


def _safe_rmtree_no_follow(target_dir: Path, *, context: str = "directory") -> None:
    """Recursively delete `target_dir` without ever traversing symlinks or NTFS junctions.

    Note: On Windows CPython, `os.unlink`/`os.rmdir` do not accept `dir_fd`, so this helper
    re-checks `is_reparse_point_or_symlink` immediately before every scan, unlink, and rmdir
    to narrow the TOCTOU window as far as user-space Python allows.
    """
    root = Path(target_dir)
    if not root.exists() and not is_reparse_point_or_symlink(root):
        return
    try:
        assert_no_reparse_in_path_components(root, context=context)
        assert_directory_tree_no_reparse_points(root, context=context)
    except IsolatedTestPathError as exc:
        raise SessionSecurityError(str(exc)) from exc

    if is_reparse_point_or_symlink(root):
        raise SessionSecurityError(
            f"Operasi hapus ditolak ({context}): symlink/junction terdeteksi pada '{root}'."
        )
    if not root.is_dir():
        return

    def _delete_children(folder: Path) -> None:
        if is_reparse_point_or_symlink(folder):
            raise SessionSecurityError(
                f"Operasi hapus ditolak ({context}): symlink/junction terdeteksi pada '{folder}'."
            )
        with os.scandir(folder) as it:
            entries = list(it)
        for entry in entries:
            entry_path = Path(entry.path)
            if _is_entry_reparse(entry, entry_path):
                raise SessionSecurityError(
                    f"Operasi hapus ditolak ({context}): symlink/junction terdeteksi pada '{entry_path}'."
                )
            if entry.is_dir(follow_symlinks=False):
                _delete_children(entry_path)
                if is_reparse_point_or_symlink(entry_path):
                    raise SessionSecurityError(
                        f"Operasi hapus ditolak ({context}): symlink/junction terdeteksi pada '{entry_path}'."
                    )
                entry_path.rmdir()
            else:
                _safe_unlink_no_follow(entry_path, context=context)

    _delete_children(root)
    if is_reparse_point_or_symlink(root):
        raise SessionSecurityError(
            f"Operasi hapus ditolak ({context}): symlink/junction terdeteksi pada '{root}'."
        )
    root.rmdir()


class SessionManager:
    """Manages local Chromium profile sessions and Playwright storage state securely."""

    def __init__(self, config: AppConfig, logger: logging.Logger) -> None:
        self.config = config
        self.logger = logger
        self.test_mode = bool(getattr(config, "test_mode", False))
        self.allowed_root_dir = (
            Path(config.base_dir).resolve() if self.test_mode else None
        )
        self.session_dir = config.session_dir
        self.browser_profile_dir = config.browser_profile_dir
        self.storage_state_path = config.storage_state_path
        self.meta_path = config.session_meta_path
        if self.test_mode:
            self._validate_session_paths()
        self._ensure_session_root()

    def _validate_session_paths(self) -> None:
        if not self.test_mode:
            return
        if self.allowed_root_dir is not None:
            assert_path_within_test_root(
                self.session_dir,
                self.allowed_root_dir,
                context="session_dir",
            )
            assert_path_within_test_root(
                self.browser_profile_dir,
                self.allowed_root_dir,
                context="browser_profile_dir",
            )
            assert_path_within_test_root(
                self.storage_state_path,
                self.allowed_root_dir,
                context="storage_state_path",
            )
            assert_path_within_test_root(
                self.meta_path,
                self.allowed_root_dir,
                context="session_meta_path",
            )
        else:
            assert_not_production_path(self.session_dir, context="session_dir")
            assert_not_production_path(
                self.browser_profile_dir, context="browser_profile_dir"
            )
            assert_not_production_path(
                self.storage_state_path, context="storage_state_path"
            )
            assert_not_production_path(self.meta_path, context="session_meta_path")

        assert_directory_tree_no_reparse_points(self.session_dir, context="session_dir")
        if self.browser_profile_dir.exists():
            assert_directory_tree_no_reparse_points(
                self.browser_profile_dir, context="browser_profile_dir"
            )

    def refresh_config(self, new_config: AppConfig) -> None:
        """Synchronize session paths and runtime preferences when AppConfig reloads."""
        self.config = new_config
        self.test_mode = bool(getattr(new_config, "test_mode", False))
        self.allowed_root_dir = (
            Path(new_config.base_dir).resolve() if self.test_mode else None
        )
        self.session_dir = new_config.session_dir
        self.browser_profile_dir = new_config.browser_profile_dir
        self.storage_state_path = new_config.storage_state_path
        self.meta_path = new_config.session_meta_path
        if self.test_mode:
            self._validate_session_paths()
        self._ensure_session_root()

    def _ensure_session_root(self) -> None:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        gitkeep = self.session_dir / ".gitkeep"
        if not gitkeep.exists():
            gitkeep.write_text("", encoding="utf-8")
        apply_secure_permissions(self.session_dir)

    def _read_metadata(self) -> dict[str, str]:
        if not self.meta_path.exists():
            return {}
        try:
            data = json.loads(self.meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _write_metadata(
        self,
        *,
        mode: str | None = None,
        auth_status: str | None = None,
        verified: bool = False,
    ) -> None:
        """Persist non-sensitive operational metadata only (never cookies or tokens)."""
        current = self._read_metadata()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if mode is not None:
            if mode not in VALID_SESSION_MODES:
                raise ValueError(f"Mode session tidak dikenal: {mode}")
            current["active_mode"] = mode
            current["updated_at"] = now_str

        if auth_status is not None:
            current["auth_status"] = auth_status

        if verified:
            current["last_verified_at"] = now_str

        self._atomic_write_bytes(
            self.meta_path,
            json.dumps(current, indent=2).encode("utf-8"),
        )

    def _atomic_write_bytes(self, destination: Path, payload: bytes) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(self.session_dir), prefix=".tmp_sess_")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
            apply_secure_permissions(tmp_path)
            os.replace(tmp_path, destination)
            apply_secure_permissions(destination)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def get_active_mode(self) -> str:
        meta = self._read_metadata()
        mode = meta.get("active_mode", "").strip().lower()
        if mode in VALID_SESSION_MODES:
            return mode
        return self.config.default_session_mode

    def has_profile_session(self) -> bool:
        if not self.browser_profile_dir.exists() or not self.browser_profile_dir.is_dir():
            return False
        return any(self.browser_profile_dir.iterdir())

    def has_storage_state(self) -> bool:
        return (
            self.storage_state_path.exists()
            and self.storage_state_path.is_file()
            and self.storage_state_path.stat().st_size > 2
        )

    def has_usable_local_session(self) -> bool:
        mode = self.get_active_mode()
        if mode == "storage_state":
            return self.has_storage_state()
        return self.has_profile_session()

    def set_active_mode(self, mode: str) -> None:
        normalized = mode.strip().lower()
        if normalized not in VALID_SESSION_MODES:
            raise InvalidInputError(f"Mode session tidak valid: '{mode}'")
        self._write_metadata(mode=normalized)
        self.logger.info(f"Mode session lokal diatur ke: {normalized}")

    def validate_import_source(self, source_file_raw: str | Path) -> tuple[Path, bytes]:
        """Validate a candidate storage state file WITHOUT writing anything.

        Returns the resolved source path and raw bytes (never logged or displayed).
        """
        raw_str = str(source_file_raw).strip().strip('"').strip("'")
        if not raw_str:
            raise InvalidInputError("Path file storage state tidak boleh kosong.")

        parsed = urlparse(raw_str)
        if parsed.scheme in {"http", "https", "ftp", "sftp", "ws", "wss"} or raw_str.startswith("\\\\"):
            raise SessionSecurityError(
                "Hanya file Playwright storage state lokal yang diizinkan (URL/jaringan eksternal ditolak)."
            )

        raw_candidate = Path(raw_str).expanduser()
        if self.test_mode:
            try:
                assert_no_reparse_in_path_components(
                    raw_candidate,
                    context="import_storage_state",
                )
            except IsolatedTestPathError as exc:
                raise SessionSecurityError(str(exc)) from exc
        source_path = raw_candidate.resolve()
        if self.test_mode:
            assert_not_production_path(source_path, context="import_storage_state")
        if not source_path.exists() or not source_path.is_file():
            raise InvalidInputError("File storage state lokal tidak ditemukan pada path yang diberikan.")

        raw_bytes = source_path.read_bytes()
        # Validate structure strictly without mutating or logging values
        validate_storage_state_structure(raw_bytes)
        return source_path, raw_bytes

    def import_storage_state(self, source_file_raw: str | Path) -> None:
        """Validate and copy a local Playwright storage state file into session/storage_state.json."""
        source_path, raw_bytes = self.validate_import_source(source_file_raw)

        if source_path != self.storage_state_path.resolve():
            self._atomic_write_bytes(self.storage_state_path, raw_bytes)
        else:
            apply_secure_permissions(self.storage_state_path)

        self._write_metadata(
            mode="storage_state",
            auth_status="Imported (Belum Diverifikasi Online)",
        )
        self.logger.info("Local Playwright storage state berhasil diimpor secara aman.")

    def configure_browser_profile_session(
        self,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
        confirm_callback: Callable[[], bool] | None = None,
    ) -> AuthCheckResult:
        """Launch dedicated Chromium profile in visible mode for manual login by admin.

        Args:
            input_fn: CLI input prompt function (used when `confirm_callback` is None).
            output_fn: Status message sink.
            confirm_callback: Optional non-CLI confirmation callback returning True to save/verify
                or False to cancel (used by Desktop GUI / SessionService).
        """
        self.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        apply_secure_permissions(self.browser_profile_dir)

        output_fn("\nMembuka profil browser khusus aplikasi (mode non-headless)...")
        output_fn(f"Target URL: {self.config.shopee_affiliate_url}")
        output_fn(
            "Silakan lakukan login manual pada Shopee Affiliate di jendela browser yang terbuka.\n"
            "Setelah selesai login, biarkan browser tetap terbuka (atau tutup browser), lalu kembali ke terminal ini."
        )
        output_fn("CATATAN: Jangan menutup paksa terminal. Sistem tidak melakukan bypass CAPTCHA/OTP.")

        self.logger.info("Memulai konfigurasi profil browser interaktif (non-headless).")
        window_closed_by_user = False

        try:
            with sync_playwright() as pw:
                launch_kwargs = build_chromium_launch_kwargs(
                    pw,
                    preferred_channel=self.config.browser_channel,
                    logger=self.logger,
                    user_data_dir=str(self.browser_profile_dir),
                    headless=False,
                    viewport={"width": 1366, "height": 820},
                    args=["--disable-blink-features=AutomationControlled"],
                )
                context = pw.chromium.launch_persistent_context(**launch_kwargs)
                context.set_default_navigation_timeout(self.config.navigation_timeout_ms)
                context.set_default_timeout(self.config.action_timeout_ms)

                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto(self.config.shopee_affiliate_url, wait_until="domcontentloaded")

                    if confirm_callback is not None:
                        confirmed = bool(confirm_callback())
                    else:
                        user_reply = input_fn(
                            "\nTekan [ENTER] setelah selesai login manual di browser (atau ketik 'batal' untuk membatalkan): "
                        ).strip().lower()
                        confirmed = user_reply not in {"batal", "cancel", "n", "no"}

                    if not confirmed:
                        self.logger.info("Konfigurasi profil browser dibatalkan oleh admin.")
                        return AuthCheckResult(
                            authenticated=False,
                            verification_blocked=False,
                            status_label="Cancelled",
                            message="Konfigurasi sesi dibatalkan oleh admin.",
                        )

                    try:
                        active_page = context.pages[0] if context.pages else context.new_page()
                        active_page.goto(
                            self.config.shopee_affiliate_url, wait_until="domcontentloaded"
                        )
                        check_result = self.check_page_authentication(active_page)

                        if check_result.authenticated:
                            state_dict = context.storage_state()
                            self._atomic_write_bytes(
                                self.storage_state_path,
                                json.dumps(state_dict).encode("utf-8"),
                            )
                    except PlaywrightError as inner_exc:
                        if "closed" in str(inner_exc).lower():
                            window_closed_by_user = True
                            check_result = AuthCheckResult(
                                authenticated=False,
                                verification_blocked=False,
                                status_label="Saved (Pending Verification)",
                                message="Profil browser disimpan setelah jendela ditutup.",
                            )
                        else:
                            raise

                    if not window_closed_by_user:
                        self._write_metadata(
                            mode="profile",
                            auth_status=check_result.status_label,
                            verified=True,
                        )
                        apply_secure_permissions(self.browser_profile_dir)
                        self.logger.info(
                            f"Konfigurasi profil browser selesai. Status autentikasi: {check_result.status_label}"
                        )
                        return check_result
                finally:
                    try:
                        context.close()
                    except PlaywrightError:
                        pass
        except PlaywrightTimeoutError as exc:
            self.logger.error("Timeout saat memuat halaman pada konfigurasi sesi browser.")
            raise CollectorTimeoutError(
                "Waktu tunggu habis saat membuka halaman Shopee Affiliate."
            ) from exc
        except PlaywrightError as exc:
            reason = _summarize_playwright_error(exc)
            friendly_msg = _describe_playwright_launch_error(exc)
            self.logger.error(
                f"Gagal menjalankan browser Playwright pada konfigurasi sesi [{reason}]: {friendly_msg}"
            )
            raise CollectorNetworkError(friendly_msg) from exc

        # If user manually closed the browser window before pressing ENTER, profile data is already on disk
        self._write_metadata(
            mode="profile",
            auth_status="Profile Saved",
            verified=False,
        )
        apply_secure_permissions(self.browser_profile_dir)
        self.logger.info("Jendela browser ditutup oleh admin; memverifikasi sesi profil yang tersimpan...")
        return self.verify_live_session()

    def check_page_authentication(self, page: Page) -> AuthCheckResult:
        """Inspect a live Playwright page without bypassing any security or login controls."""
        current_url = page.url
        has_password_field = False
        has_captcha_gate = False

        try:
            has_password_field = page.locator('input[type="password"]:visible').count() > 0
        except PlaywrightError:
            has_password_field = False

        try:
            captcha_selectors = (
                'iframe[src*="captcha"], '
                'iframe[src*="recaptcha"], '
                '[class*="captcha" i]:visible, '
                'text=/verifikasi keamanan|masukkan kode otp|verify you are human/i'
            )
            has_captcha_gate = page.locator(captcha_selectors).count() > 0
        except PlaywrightError:
            has_captcha_gate = False

        return inspect_url_and_dom_auth(
            current_url=current_url,
            has_password_field=has_password_field,
            has_captcha_gate=has_captcha_gate,
        )

    def verify_live_session(self) -> AuthCheckResult:
        """Open Chromium using the active local session and verify access to target URL."""
        active_mode = self.get_active_mode()
        if not self.has_usable_local_session():
            result = AuthCheckResult(
                authenticated=False,
                verification_blocked=False,
                status_label="Not Configured",
                message=(
                    f"Belum ada data session lokal untuk mode '{active_mode}'. "
                    "Autentikasi diperlukan melalui Session Configuration."
                ),
            )
            self._write_metadata(auth_status=result.status_label, verified=True)
            return result

        self.logger.info(
            f"Memverifikasi status sesi secara langsung (mode: {active_mode}, headless: {self.config.headless})..."
        )
        target_host = urlparse(self.config.shopee_affiliate_url).netloc or "target"

        try:
            with sync_playwright() as pw:
                try:
                    if active_mode == "profile":
                        launch_kwargs = build_chromium_launch_kwargs(
                            pw,
                            preferred_channel=self.config.browser_channel,
                            logger=self.logger,
                            user_data_dir=str(self.browser_profile_dir),
                            headless=self.config.headless,
                            viewport={"width": 1366, "height": 820},
                        )
                        context = pw.chromium.launch_persistent_context(**launch_kwargs)
                        browser = None
                    else:
                        launch_kwargs = build_chromium_launch_kwargs(
                            pw,
                            preferred_channel=self.config.browser_channel,
                            logger=self.logger,
                            headless=self.config.headless,
                        )
                        browser = pw.chromium.launch(**launch_kwargs)
                        context = browser.new_context(
                            storage_state=str(self.storage_state_path),
                            viewport={"width": 1366, "height": 820},
                        )

                    resolved_ch = str(launch_kwargs.get("channel") or "chromium")
                    self.logger.info(
                        f"Browser Playwright berhasil diluncurkan (channel: {resolved_ch}, mode: {active_mode})."
                    )
                except PlaywrightTimeoutError as exc:
                    self.logger.error("Timeout saat meluncurkan proses browser Playwright.")
                    raise CollectorTimeoutError(
                        "Waktu tunggu habis saat meluncurkan browser Chromium."
                    ) from exc
                except PlaywrightError as exc:
                    reason = _summarize_playwright_error(exc)
                    friendly_msg = _describe_playwright_launch_error(exc)
                    self.logger.error(
                        f"Gagal meluncurkan browser Playwright [{reason}]: {friendly_msg}"
                    )
                    raise CollectorNetworkError(friendly_msg) from exc

                context.set_default_navigation_timeout(self.config.navigation_timeout_ms)
                context.set_default_timeout(self.config.action_timeout_ms)

                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    try:
                        response = page.goto(
                            self.config.shopee_affiliate_url, wait_until="domcontentloaded"
                        )
                    except PlaywrightTimeoutError as exc:
                        self.logger.error(
                            f"Timeout ({self.config.navigation_timeout_ms} ms) saat memuat halaman verifikasi sesi (host: {target_host})."
                        )
                        raise CollectorTimeoutError(
                            f"Koneksi timeout ({self.config.navigation_timeout_ms} ms) saat memverifikasi sesi pada {target_host}."
                        ) from exc
                    except PlaywrightError as exc:
                        reason = _summarize_playwright_error(exc)
                        nav_msg = _describe_playwright_navigation_error(exc)
                        self.logger.error(
                            f"Kesalahan navigasi jaringan saat memverifikasi sesi [{reason}]: {nav_msg}"
                        )
                        raise CollectorNetworkError(nav_msg) from exc

                    loaded_host = urlparse(page.url or "").netloc or "blank"
                    http_status = getattr(response, "status", None)
                    status_str = str(http_status) if http_status is not None else "n/a"
                    self.logger.info(
                        f"Navigasi halaman verifikasi selesai (host: {loaded_host}, http_status: {status_str})."
                    )

                    result = self.check_page_authentication(page)
                    self._write_metadata(auth_status=result.status_label, verified=True)
                    self.logger.info(f"Hasil verifikasi sesi: {result.status_label}")
                    return result
                finally:
                    try:
                        context.close()
                    except PlaywrightError:
                        pass
                    if browser is not None:
                        try:
                            browser.close()
                        except PlaywrightError:
                            pass
        except PlaywrightError as exc:
            reason = _summarize_playwright_error(exc)
            friendly_msg = _describe_playwright_launch_error(exc)
            self.logger.error(f"Gagal menginisialisasi driver Playwright [{reason}]: {friendly_msg}")
            raise CollectorNetworkError(friendly_msg) from exc

    def get_status(self, verify_online: bool = False) -> SessionStatusReport:
        """Build a safe status report without exposing any session state content."""
        if verify_online:
            live_result = self.verify_live_session()
            detail_msg = live_result.message
        else:
            detail_msg = (
                "Sesi lokal tersedia."
                if self.has_usable_local_session()
                else "Sesi lokal belum tersedia. Autentikasi diperlukan."
            )

        meta = self._read_metadata()
        active_mode = self.get_active_mode()
        profile_exists = self.has_profile_session()
        state_exists = self.has_storage_state()
        secured = apply_secure_permissions(self.session_dir)
        if state_exists:
            secured = apply_secure_permissions(self.storage_state_path) and secured

        default_auth_label = "Available (Unverified)" if (profile_exists or state_exists) else "Not Configured"

        return SessionStatusReport(
            active_mode=active_mode,
            profile_exists=profile_exists,
            storage_state_exists=state_exists,
            permissions_secured=secured,
            target_url=self.config.shopee_affiliate_url,
            headless_configured=self.config.headless,
            last_updated_at=meta.get("updated_at", "-"),
            last_verified_at=meta.get("last_verified_at", "-"),
            auth_status=meta.get("auth_status", default_auth_label),
            detail_message=detail_msg,
        )

    def reset_session(self) -> None:
        """Delete local browser profile, storage state, and session metadata cleanly without following symlinks/junctions."""
        if self.test_mode:
            self._validate_session_paths()

        try:
            assert_no_reparse_in_path_components(self.session_dir, context="session_dir")
            assert_directory_tree_no_reparse_points(self.session_dir, context="session_dir")
        except IsolatedTestPathError as exc:
            raise SessionSecurityError(str(exc)) from exc

        if self.browser_profile_dir.exists() or is_reparse_point_or_symlink(self.browser_profile_dir):
            _safe_rmtree_no_follow(self.browser_profile_dir, context="browser_profile_dir")

        if self.storage_state_path.exists() or is_reparse_point_or_symlink(self.storage_state_path):
            _safe_unlink_no_follow(self.storage_state_path, context="storage_state_path")

        if self.meta_path.exists() or is_reparse_point_or_symlink(self.meta_path):
            _safe_unlink_no_follow(self.meta_path, context="session_meta_path")

        # Clean up any leftover files inside session/ except .gitkeep
        if is_reparse_point_or_symlink(self.session_dir):
            raise SessionSecurityError(
                f"Operasi hapus ditolak: symlink/junction terdeteksi pada '{self.session_dir}'."
            )
        if self.session_dir.exists():
            with os.scandir(self.session_dir) as it:
                leftover_entries = list(it)
            for entry in leftover_entries:
                if entry.name == ".gitkeep":
                    continue
                child = Path(entry.path)
                if _is_entry_reparse(entry, child):
                    raise SessionSecurityError(
                        f"Operasi hapus ditolak: symlink/junction terdeteksi pada '{child}'."
                    )
                if entry.is_dir(follow_symlinks=False):
                    _safe_rmtree_no_follow(child, context="session_child_dir")
                else:
                    _safe_unlink_no_follow(child, context="session_child_file")

        self._ensure_session_root()
        self.logger.info("Seluruh data sesi lokal berhasil di-reset.")

    def ensure_ready_or_raise(self) -> None:
        """Verify local session exists before launching Collector workflow."""
        if not self.has_usable_local_session():
            raise LoginRequiredError(
                "Sesi browser belum tersedia. Autentikasi diperlukan: silakan atur sesi terlebih dahulu "
                "melalui menu [2] Session Configuration."
            )
