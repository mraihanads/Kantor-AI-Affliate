"""Google OAuth 2.0 Desktop App authentication, credential import, token persistence, and refresh."""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from browser.session_manager import apply_secure_permissions
from utils.exceptions import GoogleAuthError, InvalidInputError, SessionSecurityError

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

_MAX_CREDENTIALS_FILE_BYTES = 1 * 1024 * 1024  # 1 MB ceiling for OAuth client JSON

# Patterns redacted from all exception and log messages so tokens/secrets never leak
_SECRET_REDACTION_PATTERNS = (
    re.compile(r"ya29\.[A-Za-z0-9\-_]+"),
    re.compile(r"1//[A-Za-z0-9\-_]+"),
    re.compile(r"GOCSPX-[A-Za-z0-9\-_]+"),
    re.compile(r'("client_secret"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r'("refresh_token"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r'("access_token"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r'("token"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
)


def sanitize_google_error(raw_message: object) -> str:
    """Redact any potential OAuth token, refresh token, or client secret from text."""
    text = str(raw_message or "")
    for pattern in _SECRET_REDACTION_PATTERNS:
        if pattern.groups >= 1:
            text = pattern.sub(r'\1"[REDACTED]"', text)
        else:
            text = pattern.sub("[REDACTED]", text)
    return text


def _silence_google_library_loggers() -> None:
    """Prevent third-party HTTP/OAuth libraries from writing headers or tokens to debug logs."""
    for noisy_name in (
        "googleapiclient.discovery_cache",
        "googleapiclient.discovery",
        "google.auth.transport.requests",
        "urllib3.connectionpool",
        "oauthlib",
        "requests_oauthlib",
    ):
        logging.getLogger(noisy_name).setLevel(logging.WARNING)


def validate_oauth_client_json_bytes(raw_bytes: bytes) -> dict[str, Any]:
    """Validate OAuth 2.0 Desktop App client JSON bytes without exposing client_secret."""
    if not raw_bytes or not raw_bytes.strip():
        raise GoogleAuthError("File credentials OAuth kosong.")
    if len(raw_bytes) > _MAX_CREDENTIALS_FILE_BYTES:
        raise GoogleAuthError("Ukuran file credentials OAuth melebihi batas wajar (1 MB).")

    try:
        raw_data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GoogleAuthError(
            "File 'google_credentials.json' bukan berkas JSON UTF-8 yang valid."
        ) from exc

    if not isinstance(raw_data, dict):
        raise GoogleAuthError("Struktur 'google_credentials.json' tidak valid.")

    if raw_data.get("type") == "service_account":
        raise GoogleAuthError(
            "File credentials bertipe Service Account. Aplikasi mewajibkan OAuth 2.0 Desktop App credentials."
        )

    if "api_key" in raw_data:
        raise GoogleAuthError(
            "Penggunaan API Key ditolak. Gunakan OAuth 2.0 Desktop App credentials."
        )

    client_block = raw_data.get("installed") or raw_data.get("web")
    if not isinstance(client_block, dict):
        raise GoogleAuthError(
            "Format 'google_credentials.json' tidak sesuai OAuth 2.0 Desktop App (key 'installed' tidak ditemukan)."
        )

    for required_key in ("client_id", "client_secret", "auth_uri", "token_uri"):
        val = client_block.get(required_key)
        if not isinstance(val, str) or not val.strip():
            raise GoogleAuthError(
                f"Atribut wajib '{required_key}' tidak ditemukan atau kosong pada file credentials OAuth."
            )

    return raw_data


@dataclass(frozen=True)
class GoogleAuthStatus:
    """Safe, secret-free summary of Google OAuth Desktop authentication state."""

    credentials_file_present: bool
    credentials_file_valid: bool
    token_present: bool
    authenticated: bool
    expired: bool
    refreshable: bool
    permissions_protected: bool
    status_label: str
    detail_message: str


class GoogleAuthManager:
    """Manages OAuth 2.0 Desktop App credentials and local token lifecycle securely."""

    def __init__(
        self,
        credentials_path: Path,
        token_path: Path,
        logger: logging.Logger,
        scopes: list[str] | None = None,
    ) -> None:
        _silence_google_library_loggers()
        self.credentials_path = Path(credentials_path).resolve()
        self.token_path = Path(token_path).resolve()
        self.logger = logger
        self.scopes = list(scopes) if scopes is not None else list(GOOGLE_SCOPES)
        self._ensure_credentials_directory()

    def _ensure_credentials_directory(self) -> None:
        cred_dir = self.credentials_path.parent
        cred_dir.mkdir(parents=True, exist_ok=True)
        apply_secure_permissions(cred_dir)

        token_dir = self.token_path.parent
        token_dir.mkdir(parents=True, exist_ok=True)
        apply_secure_permissions(token_dir)

        if self.credentials_path.exists():
            apply_secure_permissions(self.credentials_path)
        if self.token_path.exists():
            apply_secure_permissions(self.token_path)

    def _atomic_write_secure_file(self, destination: Path, payload: bytes, prefix: str) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(destination.parent), prefix=prefix)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
            apply_secure_permissions(tmp_path)
            os.replace(tmp_path, destination)
            apply_secure_permissions(destination)
        except Exception as exc:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise GoogleAuthError(
                f"Gagal menyimpan berkas OAuth secara aman: {sanitize_google_error(exc)}"
            ) from exc

    def validate_credentials_file(self) -> None:
        """Verify `google_credentials.json` exists and matches OAuth 2.0 Desktop App schema.

        Never logs or outputs client_id or client_secret values.
        """
        if not self.credentials_path.exists() or not self.credentials_path.is_file():
            raise GoogleAuthError(
                "File OAuth Desktop credentials belum ditemukan di "
                f"'{self.credentials_path.name}'. Simpan atau impor file OAuth 2.0 Desktop App dari "
                "Google Cloud Console."
            )

        apply_secure_permissions(self.credentials_path)
        try:
            raw_bytes = self.credentials_path.read_bytes()
        except OSError as exc:
            raise GoogleAuthError("File 'google_credentials.json' tidak dapat dibaca.") from exc

        validate_oauth_client_json_bytes(raw_bytes)

    def validate_import_credentials_source(
        self, source_file_raw: str | Path
    ) -> tuple[Path, bytes, dict[str, Any]]:
        """Validate a candidate local `google_credentials.json` file WITHOUT writing to disk.

        Never logs or exposes `client_id` or `client_secret`.
        """
        raw_str = str(source_file_raw or "").strip().strip('"').strip("'")
        if not raw_str:
            raise InvalidInputError("Path file google_credentials.json tidak boleh kosong.")

        parsed = urlparse(raw_str)
        if parsed.scheme in {"http", "https", "ftp", "sftp", "ws", "wss"} or raw_str.startswith("\\\\"):
            raise SessionSecurityError(
                "Hanya file OAuth credentials lokal yang diizinkan (URL/jaringan eksternal ditolak)."
            )

        source_path = Path(raw_str).expanduser().resolve()
        if not source_path.exists() or not source_path.is_file():
            raise InvalidInputError("File credentials lokal tidak ditemukan pada path yang dipilih.")

        if source_path.suffix.lower() != ".json":
            raise GoogleAuthError(
                "File credentials OAuth wajib berformat '.json' (OAuth 2.0 Desktop App)."
            )

        try:
            raw_bytes = source_path.read_bytes()
        except OSError as exc:
            raise GoogleAuthError("Gagal membaca file credentials yang dipilih.") from exc

        parsed_new = validate_oauth_client_json_bytes(raw_bytes)
        return source_path, raw_bytes, parsed_new

    def import_credentials_file(self, source_file_raw: str | Path) -> None:
        """Validate and import a local `google_credentials.json` file into the app's credentials folder.

        Never logs client_id or client_secret. Clears any stale OAuth token if the imported
        OAuth client_id differs from the previous client_id.
        """
        source_path, raw_bytes, parsed_new = self.validate_import_credentials_source(
            source_file_raw
        )
        new_block = parsed_new.get("installed") or parsed_new.get("web") or {}
        new_client_id = str(new_block.get("client_id") or "")

        previous_client_id = ""
        if self.credentials_path.exists() and self.credentials_path.is_file():
            try:
                old_data = json.loads(self.credentials_path.read_text(encoding="utf-8"))
                old_block = old_data.get("installed") or old_data.get("web") or {}
                previous_client_id = str(old_block.get("client_id") or "")
            except Exception:
                previous_client_id = ""

        if source_path != self.credentials_path:
            self._atomic_write_secure_file(
                self.credentials_path,
                raw_bytes,
                prefix=".tmp_gcred_",
            )
        else:
            apply_secure_permissions(self.credentials_path)

        # If switching to a different OAuth Client ID, remove incompatible old token safely
        if (
            previous_client_id
            and new_client_id
            and previous_client_id != new_client_id
            and self.token_path.exists()
        ):
            try:
                self.token_path.unlink()
                self.logger.info(
                    "Client OAuth baru terdeteksi; token lama dibersihkan agar siap login ulang."
                )
            except OSError:
                pass

        self.logger.info("File OAuth Desktop credentials berhasil diimpor dan diamankan.")

    def disconnect_token(self) -> bool:
        """Safely remove local OAuth token (`google_token.json`) while keeping `google_credentials.json` intact."""
        removed = False
        if self.token_path.exists():
            try:
                self.token_path.unlink()
                removed = True
            except OSError as exc:
                raise GoogleAuthError(
                    "Gagal menghapus file token OAuth lokal saat memutuskan koneksi."
                ) from exc
        self.logger.info(
            "Koneksi OAuth Google diputuskan; token lokal dibersihkan tanpa menghapus file credentials."
        )
        return removed

    def _save_token_securely(self, creds: Any) -> None:
        """Atomically write OAuth token JSON to disk with strict OS file permissions."""
        serialized = creds.to_json()
        if not isinstance(serialized, str) or not serialized.strip():
            raise GoogleAuthError("Gagal menserialisasi token OAuth secara lokal.")

        self._atomic_write_secure_file(
            self.token_path,
            serialized.encode("utf-8"),
            prefix=".tmp_gtok_",
        )

    def _load_raw_token_credentials(self) -> Any | None:
        """Load saved OAuth user token without refreshing yet."""
        if not self.token_path.exists() or not self.token_path.is_file():
            return None

        apply_secure_permissions(self.token_path)
        try:
            from google.oauth2.credentials import Credentials

            return Credentials.from_authorized_user_file(
                str(self.token_path), self.scopes
            )
        except Exception as exc:
            self.logger.warning(
                f"File token OAuth lokal tidak dapat dibaca atau rusak: {sanitize_google_error(exc)}"
            )
            return None

    def get_valid_credentials(self) -> Any:
        """Return valid OAuth Credentials, refreshing automatically when expired and possible."""
        creds = self._load_raw_token_credentials()
        if creds is None:
            raise GoogleAuthError(
                "Akun Google belum terhubung. Silakan pilih 'Connect Google Account' pada konfigurasi Google."
            )

        if getattr(creds, "valid", False):
            return creds

        if getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
            try:
                from google.auth.transport.requests import Request

                self.logger.info("Token OAuth Google kedaluwarsa; menjalankan refresh token otomatis...")
                creds.refresh(Request())
                self._save_token_securely(creds)
                self.logger.info("Refresh token OAuth Google berhasil.")
                return creds
            except Exception as exc:
                safe_err = sanitize_google_error(exc)
                self.logger.error(f"Gagal me-refresh token OAuth Google: {safe_err}")
                raise GoogleAuthError(
                    "Sesi OAuth Google telah kedaluwarsa dan tidak dapat di-refresh secara otomatis. "
                    "Silakan hubungkan ulang melalui 'Connect Google Account'."
                ) from exc

        raise GoogleAuthError(
            "Token OAuth Google tidak lagi valid dan tidak memiliki refresh token. "
            "Silakan jalankan 'Connect Google Account' kembali."
        )

    def connect_interactive(
        self,
        open_browser: bool = True,
        timeout_seconds: int | None = 180,
    ) -> GoogleAuthStatus:
        """Execute OAuth 2.0 Desktop consent flow in browser with bounded timeout and store token locally."""
        self.validate_credentials_file()
        self.logger.info("Memulai alur autentikasi Google OAuth 2.0 Desktop App...")

        try:
            from google_auth_oauthlib.flow import InstalledAppFlow

            flow = InstalledAppFlow.from_client_secrets_file(
                str(self.credentials_path),
                scopes=self.scopes,
            )

            server_kwargs: dict[str, Any] = {
                "port": 0,
                "open_browser": open_browser,
                "authorization_prompt_message": (
                    "\nSilakan selesaikan login dan persetujuan akses Google di browser yang terbuka..."
                ),
                "success_message": (
                    "Autentikasi Google Shopee Affiliate Collector berhasil! Anda dapat menutup tab ini."
                ),
            }
            if timeout_seconds is not None:
                try:
                    sig = inspect.signature(flow.run_local_server)
                    if "timeout_seconds" in sig.parameters or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD
                        for p in sig.parameters.values()
                    ):
                        server_kwargs["timeout_seconds"] = timeout_seconds
                except (TypeError, ValueError):
                    server_kwargs["timeout_seconds"] = timeout_seconds

            creds = flow.run_local_server(**server_kwargs)
            if creds is None:
                raise GoogleAuthError(
                    "Autentikasi Google dibatalkan atau waktu tunggu habis sebelum otorisasi selesai."
                )

            self._save_token_securely(creds)
            self.logger.info("Akun Google berhasil dihubungkan dan token disimpan secara lokal.")
            return self.get_status(attempt_refresh=False)
        except GoogleAuthError:
            raise
        except TimeoutError as exc:
            self.logger.warning("Waktu tunggu autentikasi OAuth Google habis (timeout).")
            raise GoogleAuthError(
                "Waktu tunggu login OAuth Google habis sebelum persetujuan diberikan di browser."
            ) from exc
        except KeyboardInterrupt as exc:
            self.logger.warning("Autentikasi OAuth Google dibatalkan oleh pengguna.")
            raise GoogleAuthError("Autentikasi OAuth Google dibatalkan.") from exc
        except AttributeError as exc:
            # google-auth-oauthlib local WSGI callback raises AttributeError if socket times out with no redirect
            if "replace" in str(exc) or "authorization_response" in str(exc):
                self.logger.warning("Otorisasi OAuth Google tidak selesai dalam batas waktu tunggu.")
                raise GoogleAuthError(
                    "Waktu tunggu login OAuth Google habis atau tab browser ditutup sebelum selesai."
                ) from exc
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Autentikasi OAuth Google gagal: {safe_err}")
            raise GoogleAuthError(
                f"Autentikasi akun Google tidak dapat dilanjutkan: {safe_err}"
            ) from exc
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Autentikasi OAuth Google gagal: {safe_err}")
            raise GoogleAuthError(
                f"Autentikasi akun Google tidak dapat dilanjutkan: {safe_err}"
            ) from exc

    def get_status(self, attempt_refresh: bool = True) -> GoogleAuthStatus:
        """Return safe status metadata for CLI/GUI without exposing credentials or tokens."""
        cred_exists = self.credentials_path.exists() and self.credentials_path.is_file()
        cred_valid = False
        cred_err = ""

        if cred_exists:
            try:
                self.validate_credentials_file()
                cred_valid = True
            except GoogleAuthError as exc:
                cred_err = str(exc)

        token_exists = self.token_path.exists() and self.token_path.is_file()
        secured = apply_secure_permissions(self.credentials_path.parent)
        if cred_exists:
            secured = apply_secure_permissions(self.credentials_path) and secured
        if token_exists:
            secured = apply_secure_permissions(self.token_path) and secured

        if not cred_exists:
            return GoogleAuthStatus(
                credentials_file_present=False,
                credentials_file_valid=False,
                token_present=token_exists,
                authenticated=False,
                expired=False,
                refreshable=False,
                permissions_protected=secured,
                status_label="Credentials Missing",
                detail_message=(
                    "Impor atau simpan file OAuth Desktop ke 'google_credentials.json'."
                ),
            )

        if not cred_valid:
            return GoogleAuthStatus(
                credentials_file_present=True,
                credentials_file_valid=False,
                token_present=token_exists,
                authenticated=False,
                expired=False,
                refreshable=False,
                permissions_protected=secured,
                status_label="Invalid Credentials File",
                detail_message=cred_err,
            )

        if not token_exists:
            return GoogleAuthStatus(
                credentials_file_present=True,
                credentials_file_valid=True,
                token_present=False,
                authenticated=False,
                expired=False,
                refreshable=False,
                permissions_protected=secured,
                status_label="Not Connected",
                detail_message="Belum login OAuth. Jalankan 'Connect Google Account'.",
            )

        if attempt_refresh:
            try:
                creds = self.get_valid_credentials()
                return GoogleAuthStatus(
                    credentials_file_present=True,
                    credentials_file_valid=True,
                    token_present=True,
                    authenticated=bool(getattr(creds, "valid", False)),
                    expired=False,
                    refreshable=bool(getattr(creds, "refresh_token", None)),
                    permissions_protected=secured,
                    status_label="Connected",
                    detail_message="Token OAuth Google aktif dan siap digunakan.",
                )
            except GoogleAuthError as exc:
                return GoogleAuthStatus(
                    credentials_file_present=True,
                    credentials_file_valid=True,
                    token_present=True,
                    authenticated=False,
                    expired=True,
                    refreshable=False,
                    permissions_protected=secured,
                    status_label="Expired / Re-auth Required",
                    detail_message=str(exc),
                )

        raw_creds = self._load_raw_token_credentials()
        if raw_creds is None:
            return GoogleAuthStatus(
                credentials_file_present=True,
                credentials_file_valid=True,
                token_present=True,
                authenticated=False,
                expired=True,
                refreshable=False,
                permissions_protected=secured,
                status_label="Invalid Token",
                detail_message="File token OAuth tidak valid; silakan hubungkan ulang akun Google.",
            )

        is_valid = bool(getattr(raw_creds, "valid", False))
        is_expired = bool(getattr(raw_creds, "expired", False))
        has_refresh = bool(getattr(raw_creds, "refresh_token", None))
        label = (
            "Connected"
            if is_valid
            else ("Expired (Refreshable)" if has_refresh else "Expired")
        )
        return GoogleAuthStatus(
            credentials_file_present=True,
            credentials_file_valid=True,
            token_present=True,
            authenticated=is_valid,
            expired=is_expired,
            refreshable=has_refresh,
            permissions_protected=secured,
            status_label=label,
            detail_message=(
                "Token OAuth aktif."
                if is_valid
                else "Token kedaluwarsa; akan di-refresh otomatis saat digunakan."
            ),
        )
