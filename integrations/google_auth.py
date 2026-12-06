"""Google OAuth 2.0 Desktop App authentication with PKCE, minimal scopes, and OS-encrypted tokens."""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from browser.session_manager import apply_secure_permissions
from integrations.google_oauth_config import (
    ResolvedOAuthClientConfig,
    format_missing_oauth_config_message,
    resolve_oauth_client_config,
    validate_oauth_client_json_bytes,
)
from integrations.token_store import SecureGoogleTokenStore, TokenCipherBackend
from utils.exceptions import GoogleAuthError, InvalidInputError, SessionSecurityError
from utils.paths import (
    IsolatedTestPathError,
    assert_no_reparse_in_path_components,
    assert_not_production_path,
    assert_path_within_test_root,
    is_reparse_point_or_symlink,
    is_test_mode,
    validate_runtime_path_safety,
)

# Minimal least-privilege OAuth scopes:
# - `drive.file`: Access ONLY folders & files created/opened by this app (never full user Drive!)
# - `spreadsheets`: Create & manage product rows in the app's Google Spreadsheet
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/spreadsheets",
]

GOOGLE_REVOKE_URI = "https://oauth2.googleapis.com/revoke"

# Patterns redacted from all exception and log messages so tokens/secrets never leak
_SECRET_REDACTION_PATTERNS = (
    re.compile(r"ya29\.[A-Za-z0-9\-_]+"),
    re.compile(r"1//[A-Za-z0-9\-_]+"),
    re.compile(r"GOCSPX-[A-Za-z0-9\-_]+"),
    re.compile(r'("client_secret"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r'("refresh_token"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r'("access_token"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r'("token"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r'("code_verifier"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
)


def sanitize_google_error(raw_message: object) -> str:
    """Redact any potential OAuth token, refresh token, code verifier, or secret from text."""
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
    oauth_source: str = ""
    token_encrypted: bool = False


@dataclass(frozen=True)
class DisconnectTokenResult:
    """Detailed outcome of local encrypted token removal and best-effort remote revocation."""

    local_removed: bool
    remote_attempted: bool
    remote_revoked: bool
    remote_note: str = ""


class GoogleAuthManager:
    """Manages OAuth 2.0 Desktop Public Client PKCE flow and OS-encrypted token lifecycle."""

    def __init__(
        self,
        credentials_path: Path,
        token_path: Path,
        logger: logging.Logger,
        scopes: list[str] | None = None,
        oauth_client_id: str = "",
        oauth_client_secret: str = "",
        bundled_oauth_path: Path | None = None,
        token_cipher_backend: TokenCipherBackend | None = None,
        test_mode: bool | None = None,
        allowed_root_dir: Path | None = None,
    ) -> None:
        _silence_google_library_loggers()
        self.test_mode = is_test_mode(test_mode)
        if self.test_mode and allowed_root_dir is not None:
            raw_root = Path(allowed_root_dir).expanduser()
            assert_no_reparse_in_path_components(raw_root, context="allowed_root_dir")
            self.allowed_root_dir = assert_not_production_path(raw_root, context="allowed_root_dir")
        else:
            self.allowed_root_dir = (
                Path(allowed_root_dir).resolve() if allowed_root_dir is not None else None
            )

        self.credentials_path = validate_runtime_path_safety(
            credentials_path,
            test_mode=self.test_mode,
            allowed_root_dir=self.allowed_root_dir,
            context="google_credentials_path",
        )
        self.token_path = validate_runtime_path_safety(
            token_path,
            test_mode=self.test_mode,
            allowed_root_dir=self.allowed_root_dir,
            context="google_token_path",
        )
        self.logger = logger
        self.scopes = list(scopes) if scopes is not None else list(GOOGLE_SCOPES)
        self.oauth_client_id = (oauth_client_id or "").strip()
        self.oauth_client_secret = (oauth_client_secret or "").strip()
        self.bundled_oauth_path = (
            validate_runtime_path_safety(
                bundled_oauth_path,
                test_mode=self.test_mode,
                allowed_root_dir=self.allowed_root_dir,
                context="google_oauth_config_path",
            )
            if bundled_oauth_path is not None
            else None
        )
        if self.test_mode:
            self._validate_test_paths()
        self._refresh_invalidated: bool = False
        self._force_next_consent: bool = False
        self.token_store = SecureGoogleTokenStore(
            token_path=self.token_path,
            backend=token_cipher_backend,
            test_mode=self.test_mode,
            allowed_root_dir=self.allowed_root_dir,
        )
        self._ensure_credentials_directory()

    def _validate_test_paths(self) -> None:
        validate_runtime_path_safety(
            self.credentials_path,
            test_mode=True,
            allowed_root_dir=self.allowed_root_dir,
            context="google_credentials_path",
        )
        validate_runtime_path_safety(
            self.token_path,
            test_mode=True,
            allowed_root_dir=self.allowed_root_dir,
            context="google_token_path",
        )
        if self.bundled_oauth_path is not None:
            validate_runtime_path_safety(
                self.bundled_oauth_path,
                test_mode=True,
                allowed_root_dir=self.allowed_root_dir,
                context="google_oauth_config_path",
            )

    def update_oauth_client_settings(
        self,
        oauth_client_id: str = "",
        oauth_client_secret: str = "",
        bundled_oauth_path: Path | None = None,
        credentials_path: Path | None = None,
        token_path: Path | None = None,
        test_mode: bool | None = None,
        allowed_root_dir: Path | None = None,
    ) -> None:
        self.oauth_client_id = (oauth_client_id or "").strip()
        self.oauth_client_secret = (oauth_client_secret or "").strip()
        if test_mode is not None:
            self.test_mode = is_test_mode(test_mode)
        if allowed_root_dir is not None:
            if self.test_mode:
                raw_root = Path(allowed_root_dir).expanduser()
                assert_no_reparse_in_path_components(raw_root, context="allowed_root_dir")
                self.allowed_root_dir = assert_not_production_path(raw_root, context="allowed_root_dir")
            else:
                self.allowed_root_dir = Path(allowed_root_dir).resolve()
        if bundled_oauth_path is not None:
            self.bundled_oauth_path = validate_runtime_path_safety(
                bundled_oauth_path,
                test_mode=self.test_mode,
                allowed_root_dir=self.allowed_root_dir,
                context="google_oauth_config_path",
            )
        if credentials_path is not None:
            self.credentials_path = validate_runtime_path_safety(
                credentials_path,
                test_mode=self.test_mode,
                allowed_root_dir=self.allowed_root_dir,
                context="google_credentials_path",
            )
        token_changed = False
        if token_path is not None:
            resolved_token = validate_runtime_path_safety(
                token_path,
                test_mode=self.test_mode,
                allowed_root_dir=self.allowed_root_dir,
                context="google_token_path",
            )
            if resolved_token != self.token_path:
                self.token_path = resolved_token
                self.token_store = SecureGoogleTokenStore(
                    token_path=self.token_path,
                    backend=self.token_store.backend,
                    test_mode=self.test_mode,
                    allowed_root_dir=self.allowed_root_dir,
                )
                token_changed = True
        if self.test_mode:
            self._validate_test_paths()
        if token_changed or credentials_path is not None:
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

    def get_oauth_config_diagnostic_message(self) -> str:
        """Return clear, secret-free guidance when OAuth Desktop client config is missing."""
        return format_missing_oauth_config_message(
            test_mode=self.test_mode,
            test_root=self.allowed_root_dir,
            config_path=self.bundled_oauth_path,
            credentials_path=self.credentials_path,
        )

    def resolve_client_config(self) -> ResolvedOAuthClientConfig:
        """Resolve built-in/configured OAuth Desktop client config without requiring user `.json` selection."""
        if self.test_mode:
            self._validate_test_paths()
        resolved = resolve_oauth_client_config(
            configured_client_id=self.oauth_client_id,
            configured_client_secret=self.oauth_client_secret,
            credentials_path=self.credentials_path,
            bundled_resource_path=self.bundled_oauth_path,
            test_mode=self.test_mode,
            allowed_root_dir=self.allowed_root_dir,
        )
        if resolved is None:
            raise GoogleAuthError(self.get_oauth_config_diagnostic_message())
        return resolved

    def has_oauth_client_ready(self) -> bool:
        try:
            return self.resolve_client_config() is not None
        except GoogleAuthError:
            return False

    # ------------------------------------------------------------------ Legacy file helpers (CLI / Stage 4 compat)
    def validate_credentials_file(self) -> None:
        """Verify `google_credentials.json` exists and matches OAuth 2.0 Desktop App schema."""
        if not self.credentials_path.exists() or not self.credentials_path.is_file():
            raise GoogleAuthError(
                f"File OAuth Desktop credentials belum ditemukan di '{self.credentials_path.name}'."
            )

        apply_secure_permissions(self.credentials_path)
        try:
            raw_bytes = self.credentials_path.read_bytes()
        except OSError as exc:
            raise GoogleAuthError("File 'google_credentials.json' tidak dapat dibaca.") from exc

        validate_oauth_client_json_bytes(raw_bytes, require_client_secret=True)

    def validate_import_credentials_source(
        self, source_file_raw: str | Path
    ) -> tuple[Path, bytes, dict[str, Any]]:
        raw_str = str(source_file_raw or "").strip().strip('"').strip("'")
        if not raw_str:
            raise InvalidInputError("Path file google_credentials.json tidak boleh kosong.")

        parsed = urlparse(raw_str)
        if parsed.scheme in {"http", "https", "ftp", "sftp", "ws", "wss"} or raw_str.startswith("\\\\"):
            raise SessionSecurityError(
                "Hanya file OAuth credentials lokal yang diizinkan (URL/jaringan eksternal ditolak)."
            )

        raw_candidate = Path(raw_str).expanduser()
        if self.test_mode:
            try:
                assert_no_reparse_in_path_components(
                    raw_candidate,
                    context="import_google_credentials",
                )
            except IsolatedTestPathError as exc:
                raise SessionSecurityError(str(exc)) from exc
        source_path = raw_candidate.resolve()
        if self.test_mode:
            assert_not_production_path(source_path, context="import_google_credentials")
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

        parsed_new = validate_oauth_client_json_bytes(raw_bytes, require_client_secret=True)
        return source_path, raw_bytes, parsed_new

    def import_credentials_file(self, source_file_raw: str | Path) -> None:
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

        if (
            previous_client_id
            and new_client_id
            and previous_client_id != new_client_id
            and self.token_store.exists()
        ):
            try:
                self.token_store.delete_token()
                self.logger.info(
                    "Client OAuth baru terdeteksi; token lama dibersihkan agar siap login ulang."
                )
            except GoogleAuthError:
                pass

        self.logger.info("File OAuth Desktop credentials berhasil diimpor dan diamankan.")

    # ------------------------------------------------------------------ Secure Token Persistence & Logout
    def _revoke_token_remote_best_effort(self, token_value: str) -> bool:
        """Attempt best-effort OAuth token revocation with Google without failing offline logout."""
        clean_tok = (token_value or "").strip()
        if not clean_tok:
            return False
        try:
            body = urllib.parse.urlencode({"token": clean_tok}).encode("utf-8")
            req = urllib.request.Request(
                GOOGLE_REVOKE_URI,
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                return 200 <= int(getattr(resp, "status", 200)) < 300
        except Exception:
            return False

    def disconnect_token_detailed(self, revoke_remote: bool = True) -> DisconnectTokenResult:
        """Attempt optional best-effort remote revocation and remove local DPAPI-encrypted token.

        Local removal always runs even when Google's revocation endpoint is offline or unreachable.
        """
        remote_attempted = False
        remote_revoked = False
        remote_note = ""

        if revoke_remote and self.token_store.exists():
            try:
                creds = self._load_raw_token_credentials()
                tok = self._extract_clean_token(
                    getattr(creds, "refresh_token", None)
                ) or self._extract_clean_token(getattr(creds, "token", None))
                if tok:
                    remote_attempted = True
                    remote_revoked = bool(self._revoke_token_remote_best_effort(tok))
                    remote_note = (
                        "revoked"
                        if remote_revoked
                        else "offline_or_unreachable"
                    )
                else:
                    remote_note = "no_readable_token"
            except Exception:
                remote_attempted = True
                remote_revoked = False
                remote_note = "offline_or_unreachable"

        removed = self.token_store.delete_token()
        self._refresh_invalidated = False
        self._force_next_consent = False

        if remote_attempted and not remote_revoked:
            self.logger.warning(
                "Pencabutan token OAuth ke server Google gagal atau offline; berkas token terenkripsi lokal tetap dihapus."
            )
        else:
            self.logger.info(
                "Koneksi OAuth Google diputuskan; berkas token terenkripsi lokal telah dihapus."
            )

        return DisconnectTokenResult(
            local_removed=removed,
            remote_attempted=remote_attempted,
            remote_revoked=remote_revoked,
            remote_note=remote_note,
        )

    def disconnect_token(self, revoke_remote: bool = False) -> bool:
        """Remove local DPAPI-encrypted OAuth token and optionally attempt remote revocation."""
        return self.disconnect_token_detailed(revoke_remote=revoke_remote).local_removed

    @staticmethod
    def _extract_clean_token(raw_value: object) -> str:
        if not isinstance(raw_value, str):
            return ""
        cleaned = raw_value.strip()
        if not cleaned or "[REDACTED]" in cleaned:
            return ""
        return cleaned

    @staticmethod
    def _client_ids_compatible(
        previous_creds: Any,
        resolved: ResolvedOAuthClientConfig,
    ) -> bool:
        prev_cid = str(getattr(previous_creds, "client_id", "") or "").strip()
        curr_cid = str(
            (resolved.client_config.get("installed") or {}).get("client_id") or ""
        ).strip()
        if prev_cid and curr_cid and prev_cid != curr_cid:
            return False
        return True

    @staticmethod
    def _is_permanent_refresh_rejection(exc: BaseException) -> bool:
        """Distinguish definitive OAuth grant rejection from transient network/transport errors."""
        low = str(exc or "").lower()
        rejection_markers = (
            "invalid_grant",
            "unauthorized_client",
            "invalid_client",
            "deleted_client",
            "invalid_request",
            "token has been expired or revoked",
            "revoked",
        )
        if any(marker in low for marker in rejection_markers):
            return True
        try:
            from google.auth.exceptions import RefreshError

            if isinstance(exc, RefreshError):
                return True
        except Exception:
            pass
        return False

    def _save_token_securely(self, creds: Any) -> None:
        """Validate completeness and encrypt OAuth token via `SecureGoogleTokenStore` (fail-closed)."""
        if creds is None:
            raise GoogleAuthError("Kredensial OAuth Google kosong dan tidak disimpan.")

        access_tok = self._extract_clean_token(getattr(creds, "token", None))
        refresh_tok = self._extract_clean_token(getattr(creds, "refresh_token", None))
        if not access_tok or not refresh_tok:
            raise GoogleAuthError(
                "Kredensial OAuth Google tidak lengkap (access/refresh token tidak valid); token lama tidak ditimpa."
            )

        serialized = creds.to_json()
        if not isinstance(serialized, str) or not serialized.strip():
            raise GoogleAuthError("Gagal menserialisasi token OAuth secara lokal.")

        try:
            parsed = json.loads(serialized)
        except json.JSONDecodeError as exc:
            raise GoogleAuthError("Format serialisasi token OAuth tidak valid.") from exc

        if not isinstance(parsed, dict):
            raise GoogleAuthError("Struktur serialisasi token OAuth tidak valid.")
        if not self._extract_clean_token(parsed.get("token")) or not self._extract_clean_token(
            parsed.get("refresh_token")
        ):
            raise GoogleAuthError(
                "Hasil serialisasi token OAuth kehilangan token wajib; penyimpanan dibatalkan."
            )

        self.token_store.save_token_json(serialized)

    def _load_raw_token_credentials(self) -> Any | None:
        """Load and decrypt saved OAuth user token without refreshing yet."""
        if not self.token_store.exists():
            return None

        try:
            decrypted_json = self.token_store.load_token_json()
            if not decrypted_json:
                return None
            info = json.loads(decrypted_json)
            if not isinstance(info, dict):
                return None

            # Reject incomplete/partial token payloads lacking a usable refresh_token
            if not self._extract_clean_token(info.get("refresh_token")):
                return None
            if not str(info.get("client_id") or "").strip():
                return None
            info.setdefault("client_secret", "")

            from google.oauth2.credentials import Credentials

            # Preserve the scopes stored in the token if present so refresh doesn't fail on scope mismatch
            stored_scopes = info.get("scopes")
            eff_scopes = stored_scopes if isinstance(stored_scopes, list) and stored_scopes else self.scopes
            return Credentials.from_authorized_user_info(info, eff_scopes)
        except Exception as exc:
            self.logger.warning(
                f"Token OAuth lokal tidak dapat dibaca atau tidak valid: {sanitize_google_error(exc)}"
            )
            return None

    def _verify_reusable_refresh_token(self, candidate_creds: Any) -> None:
        """Verify an existing refresh_token before reusing it when re-login omits `refresh_token`.

        Rejects definitive grant failures (`invalid_grant`, `RefreshError`, etc.).
        If verification cannot complete solely because the environment is offline (`TransportError`),
        allows reuse only if the stored token was not previously invalidated.
        """
        old_rt = self._extract_clean_token(getattr(candidate_creds, "refresh_token", None))
        if not old_rt:
            raise GoogleAuthError(
                "Refresh token lokal sebelumnya tidak tersedia. Silakan login Google ulang dengan persetujuan akses."
            )

        probe_creds = candidate_creds
        try:
            from google.oauth2.credentials import Credentials

            if isinstance(candidate_creds, Credentials):
                probe_creds = Credentials(
                    token=getattr(candidate_creds, "token", None),
                    refresh_token=old_rt,
                    token_uri=getattr(
                        candidate_creds,
                        "token_uri",
                        "https://oauth2.googleapis.com/token",
                    ),
                    client_id=getattr(candidate_creds, "client_id", None),
                    client_secret=getattr(candidate_creds, "client_secret", "") or "",
                    scopes=getattr(candidate_creds, "scopes", None),
                )
        except Exception:
            probe_creds = candidate_creds

        try:
            from google.auth.transport.requests import Request

            probe_creds.refresh(Request())
        except Exception as exc:
            if self._is_permanent_refresh_rejection(exc):
                self._refresh_invalidated = True
                self._force_next_consent = True
                self.logger.warning(
                    f"Refresh token Google sebelumnya ditolak server OAuth: {sanitize_google_error(exc)}"
                )
                raise GoogleAuthError(
                    "Google tidak mengirimkan refresh token baru dan refresh token sebelumnya sudah tidak valid/dicabut. "
                    "Klik 'Login Google' kembali untuk memberikan persetujuan ulang."
                ) from exc

            try:
                from google.auth.exceptions import TransportError

                is_transport = isinstance(exc, TransportError)
            except Exception:
                is_transport = False

            if is_transport or isinstance(exc, (ConnectionError, TimeoutError, OSError)):
                self.logger.warning(
                    "Pemeriksaan jaringan refresh token lama tidak dapat dijangkau; mempertahankan refresh token tersimpan."
                )
                return

            self._refresh_invalidated = True
            self._force_next_consent = True
            raise GoogleAuthError(
                f"Gagal memverifikasi refresh token lama saat login ulang: {sanitize_google_error(exc)}"
            ) from exc

    def _resolve_relogin_refresh_token(
        self,
        *,
        new_creds: Any,
        previous_creds: Any | None,
        resolved: ResolvedOAuthClientConfig,
    ) -> Any:
        """Preserve and verify a compatible previous refresh_token if Google omitted it on re-login."""
        new_rt = self._extract_clean_token(getattr(new_creds, "refresh_token", None))
        if new_rt:
            return new_creds

        if previous_creds is None or self._refresh_invalidated:
            self._force_next_consent = True
            raise GoogleAuthError(
                "Google tidak mengirimkan refresh token pada autentikasi ulang ini dan tidak ada refresh token lama yang dapat dipakai. "
                "Klik 'Login Google' kembali untuk meminta persetujuan akses."
            )

        old_rt = self._extract_clean_token(getattr(previous_creds, "refresh_token", None))
        if not old_rt:
            self._force_next_consent = True
            raise GoogleAuthError(
                "Refresh token Google tidak tersedia. Silakan klik 'Login Google' kembali untuk persetujuan akses."
            )

        if not self._client_ids_compatible(previous_creds, resolved):
            self._force_next_consent = True
            raise GoogleAuthError(
                "Konfigurasi client OAuth berubah dan login ulang tidak menghasilkan refresh token baru. "
                "Klik 'Login Google' kembali untuk memberikan persetujuan ulang."
            )

        # Verify previous refresh token before trusting it
        self._verify_reusable_refresh_token(previous_creds)

        try:
            new_creds.refresh_token = old_rt
        except Exception:
            from google.oauth2.credentials import Credentials

            new_creds = Credentials(
                token=self._extract_clean_token(getattr(new_creds, "token", None)),
                refresh_token=old_rt,
                token_uri=getattr(new_creds, "token_uri", "https://oauth2.googleapis.com/token"),
                client_id=getattr(new_creds, "client_id", None)
                or (resolved.client_config.get("installed") or {}).get("client_id"),
                client_secret=getattr(new_creds, "client_secret", None)
                or (resolved.client_config.get("installed") or {}).get("client_secret")
                or "",
                scopes=getattr(new_creds, "scopes", None) or self.scopes,
                expiry=getattr(new_creds, "expiry", None),
            )

        if not self._extract_clean_token(getattr(new_creds, "refresh_token", None)):
            self._force_next_consent = True
            raise GoogleAuthError("Gagal menggabungkan refresh token yang valid.")

        self.logger.info(
            "Google tidak mengirim refresh token baru pada login ulang; refresh token valid yang sudah tersimpan tetap dipertahankan."
        )
        return new_creds

    def get_valid_credentials(self) -> Any:
        """Return valid OAuth Credentials, refreshing automatically when expired and possible."""
        creds = self._load_raw_token_credentials()
        if creds is None:
            raise GoogleAuthError(
                "Akun Google belum terhubung atau token lokal tidak valid. Silakan klik 'Login Google' terlebih dahulu."
            )

        if getattr(creds, "valid", False) and not self._refresh_invalidated:
            return creds

        refresh_tok = self._extract_clean_token(getattr(creds, "refresh_token", None))
        if self._refresh_invalidated or not refresh_tok:
            raise GoogleAuthError(
                "Refresh token Google sudah tidak valid. Silakan klik 'Login Google' kembali untuk otorisasi ulang."
            )

        if getattr(creds, "expired", False) and refresh_tok:
            try:
                from google.auth.transport.requests import Request

                self.logger.info("Token OAuth Google kedaluwarsa; menjalankan refresh token otomatis...")
                creds.refresh(Request())
                self._save_token_securely(creds)
                self._refresh_invalidated = False
                self._force_next_consent = False
                self.logger.info("Refresh token OAuth Google berhasil dan disimpan terenkripsi.")
                return creds
            except GoogleAuthError:
                raise
            except Exception as exc:
                safe_err = sanitize_google_error(exc)
                if self._is_permanent_refresh_rejection(exc):
                    self._refresh_invalidated = True
                    self._force_next_consent = True
                self.logger.error(f"Gagal me-refresh token OAuth Google: {safe_err}")
                raise GoogleAuthError(
                    "Sesi login Google telah berakhir dan tidak dapat diperbarui otomatis. "
                    "Silakan klik 'Login Google' kembali."
                ) from exc

        raise GoogleAuthError(
            "Sesi Google tidak lagi aktif. Silakan klik 'Login Google' kembali."
        )

    def _build_pkce_installed_flow(self, resolved: ResolvedOAuthClientConfig) -> Any:
        """Construct `InstalledAppFlow` using PKCE (`S256`) and loopback redirect."""
        from google_auth_oauthlib.flow import InstalledAppFlow

        # Backward-compat with tests monkeypatching `from_client_secrets_file` when source is file
        if resolved.source in {"credentials_file", "test_credentials_file"} and self.credentials_path.exists():
            sig_file = inspect.signature(InstalledAppFlow.from_client_secrets_file)
            kwargs_file: dict[str, Any] = {"scopes": self.scopes}
            if "autogenerate_code_verifier" in sig_file.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_file.parameters.values()
            ):
                kwargs_file["autogenerate_code_verifier"] = True
            return InstalledAppFlow.from_client_secrets_file(
                str(self.credentials_path),
                **kwargs_file,
            )

        sig_cfg = inspect.signature(InstalledAppFlow.from_client_config)
        kwargs_cfg: dict[str, Any] = {"scopes": self.scopes}
        if "autogenerate_code_verifier" in sig_cfg.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_cfg.parameters.values()
        ):
            kwargs_cfg["autogenerate_code_verifier"] = True
        return InstalledAppFlow.from_client_config(
            resolved.client_config,
            **kwargs_cfg,
        )

    def _should_request_consent_prompt(
        self,
        *,
        previous_creds: Any | None,
        resolved: ResolvedOAuthClientConfig,
        force_consent: bool,
    ) -> bool:
        """Evaluate whether `prompt='consent'` is genuinely needed instead of forcing every login."""
        if force_consent or self._force_next_consent or self._refresh_invalidated:
            return True
        if previous_creds is None:
            return True
        if not self._extract_clean_token(getattr(previous_creds, "refresh_token", None)):
            return True
        if not self._client_ids_compatible(previous_creds, resolved):
            return True
        return False

    def connect_interactive(
        self,
        open_browser: bool = True,
        timeout_seconds: int | None = 180,
        force_consent: bool = False,
        url_opener: Any = None,
    ) -> GoogleAuthStatus:
        """Execute OAuth 2.0 Desktop PKCE flow in external system browser and encrypt token."""
        resolved = self.resolve_client_config()
        # Snapshot existing stored session before starting OAuth; failures must never damage valid sessions.
        previous_creds = self._load_raw_token_credentials()
        request_consent = self._should_request_consent_prompt(
            previous_creds=previous_creds,
            resolved=resolved,
            force_consent=force_consent,
        )

        self.logger.info(
            f"Memulai autentikasi Google OAuth 2.0 Desktop (PKCE, sumber={resolved.source}, "
            f"consent_prompt={'ya' if request_consent else 'tidak'})..."
        )

        try:
            from google_auth_oauthlib.flow import WSGITimeoutError as _OAuthWSGITimeoutError

            timeout_exc_types: tuple[type[BaseException], ...] = (
                TimeoutError,
                _OAuthWSGITimeoutError,
            )
        except ImportError:
            timeout_exc_types = (TimeoutError,)

        try:
            flow = self._build_pkce_installed_flow(resolved)

            server_kwargs: dict[str, Any] = {
                "port": 0,
                "open_browser": open_browser,
                "authorization_prompt_message": (
                    "\nSilakan selesaikan login dan persetujuan akses Google di browser yang terbuka..."
                ),
                "success_message": (
                    "Login Google Shopee Product Collector berhasil! Anda dapat menutup tab ini dan kembali ke aplikasi."
                ),
            }
            try:
                sig = inspect.signature(flow.run_local_server)
                has_var_kw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in sig.parameters.values()
                )
                if "host" in sig.parameters or has_var_kw:
                    server_kwargs["host"] = "127.0.0.1"
                if timeout_seconds is not None and (
                    "timeout_seconds" in sig.parameters or has_var_kw
                ):
                    server_kwargs["timeout_seconds"] = timeout_seconds
                if "access_type" in sig.parameters or has_var_kw:
                    server_kwargs["access_type"] = "offline"
                if request_consent and ("prompt" in sig.parameters or has_var_kw):
                    server_kwargs["prompt"] = "consent"
            except (TypeError, ValueError):
                if timeout_seconds is not None:
                    server_kwargs["timeout_seconds"] = timeout_seconds

            if url_opener is not None and open_browser:
                import webbrowser

                _orig_open = webbrowser.open
                _orig_open_new = webbrowser.open_new
                _orig_open_new_tab = webbrowser.open_new_tab
                _orig_get = webbrowser.get

                class _PlaywrightBrowserProxy:
                    def open(self, url: str, new: int = 0, autoraise: bool = True) -> bool:
                        url_opener(url)
                        return True

                    def open_new(self, url: str) -> bool:
                        url_opener(url)
                        return True

                    def open_new_tab(self, url: str) -> bool:
                        url_opener(url)
                        return True

                _proxy = _PlaywrightBrowserProxy()
                webbrowser.open = _proxy.open  # type: ignore[assignment]
                webbrowser.open_new = _proxy.open_new  # type: ignore[assignment]
                webbrowser.open_new_tab = _proxy.open_new_tab  # type: ignore[assignment]
                webbrowser.get = lambda using=None: _proxy  # type: ignore[assignment]
                try:
                    creds = flow.run_local_server(**server_kwargs)
                finally:
                    webbrowser.open = _orig_open  # type: ignore[assignment]
                    webbrowser.open_new = _orig_open_new  # type: ignore[assignment]
                    webbrowser.open_new_tab = _orig_open_new_tab  # type: ignore[assignment]
                    webbrowser.get = _orig_get  # type: ignore[assignment]
            else:
                creds = flow.run_local_server(**server_kwargs)
            if creds is None:
                raise GoogleAuthError(
                    "Login Google dibatalkan atau waktu tunggu habis sebelum persetujuan selesai."
                )

            access_tok = self._extract_clean_token(getattr(creds, "token", None))
            if not access_tok:
                raise GoogleAuthError(
                    "Autentikasi Google tidak mengembalikan access token yang valid. "
                    "Token lokal yang ada tetap dipertahankan."
                )

            final_creds = self._resolve_relogin_refresh_token(
                new_creds=creds,
                previous_creds=previous_creds,
                resolved=resolved,
            )

            self._save_token_securely(final_creds)
            self._refresh_invalidated = False
            self._force_next_consent = False
            self.logger.info(
                "Akun Google berhasil dihubungkan dan token disimpan terenkripsi secara lokal."
            )
            return self.get_status(attempt_refresh=False)
        except GoogleAuthError:
            raise
        except timeout_exc_types as exc:
            self.logger.warning("Waktu tunggu autentikasi OAuth Google habis (timeout).")
            raise GoogleAuthError(
                "Waktu tunggu login Google habis sebelum persetujuan diberikan di browser."
            ) from exc
        except KeyboardInterrupt as exc:
            self.logger.warning("Autentikasi OAuth Google dibatalkan oleh pengguna.")
            raise GoogleAuthError("Autentikasi OAuth Google dibatalkan.") from exc
        except AttributeError as exc:
            if "replace" in str(exc) or "authorization_response" in str(exc):
                self.logger.warning("Otorisasi OAuth Google ditutup atau tidak selesai.")
                raise GoogleAuthError(
                    "Login Google dibatalkan atau tab browser ditutup sebelum selesai."
                ) from exc
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Autentikasi OAuth Google gagal: {safe_err}")
            raise GoogleAuthError(
                f"Login akun Google tidak dapat dilanjutkan: {safe_err}"
            ) from exc
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            # Detect explicit user access_denied from OAuth callback
            if "access_denied" in safe_err.lower():
                self.logger.warning("Pengguna menolak/membatalkan persetujuan akses OAuth Google.")
                raise GoogleAuthError(
                    "Login Google dibatalkan: izin akses tidak disetujui oleh pengguna."
                ) from exc
            self.logger.error(f"Autentikasi OAuth Google gagal: {safe_err}")
            raise GoogleAuthError(
                f"Login akun Google tidak dapat dilanjutkan: {safe_err}"
            ) from exc

    def get_status(self, attempt_refresh: bool = True) -> GoogleAuthStatus:
        """Return safe status metadata for CLI/GUI without exposing credentials or tokens."""
        resolved: ResolvedOAuthClientConfig | None = None
        config_err = ""
        try:
            resolved = self.resolve_client_config()
        except GoogleAuthError as exc:
            config_err = str(exc)

        cred_file_exists = self.credentials_path.exists() and self.credentials_path.is_file()
        oauth_ready = resolved is not None
        oauth_source = resolved.source if resolved is not None else ""

        token_exists = self.token_store.exists()
        token_enc = self.token_store.is_encrypted_on_disk()
        secured = apply_secure_permissions(self.credentials_path.parent)
        if cred_file_exists:
            secured = apply_secure_permissions(self.credentials_path) and secured
        if token_exists:
            secured = apply_secure_permissions(self.token_path) and secured

        # Even if OAuth client config isn't set, if a valid token with client_id is already stored, inspect it
        if not oauth_ready and not token_exists:
            label = "Invalid Credentials File" if cred_file_exists and config_err else "Not Connected"
            detail = (
                config_err
                if (cred_file_exists and config_err)
                else "Klik 'Login Google' untuk menghubungkan Google Drive & Sheets."
            )
            return GoogleAuthStatus(
                credentials_file_present=cred_file_exists,
                credentials_file_valid=False,
                token_present=False,
                authenticated=False,
                expired=False,
                refreshable=False,
                permissions_protected=secured,
                status_label=label,
                detail_message=detail,
                oauth_source="",
                token_encrypted=False,
            )

        if not token_exists:
            return GoogleAuthStatus(
                credentials_file_present=oauth_ready or cred_file_exists,
                credentials_file_valid=oauth_ready,
                token_present=False,
                authenticated=False,
                expired=False,
                refreshable=False,
                permissions_protected=secured,
                status_label="Not Connected",
                detail_message="Belum terhubung ke Google. Klik 'Login Google' untuk masuk melalui browser.",
                oauth_source=oauth_source,
                token_encrypted=False,
            )

        raw_creds = self._load_raw_token_credentials()
        if raw_creds is None:
            return GoogleAuthStatus(
                credentials_file_present=oauth_ready or cred_file_exists,
                credentials_file_valid=oauth_ready or cred_file_exists,
                token_present=True,
                authenticated=False,
                expired=True,
                refreshable=False,
                permissions_protected=secured,
                status_label="Invalid Token",
                detail_message=(
                    "Sesi Google lokal rusak atau tidak dapat didekripsi. "
                    "Gunakan 'Hapus Sesi Rusak' lalu klik 'Login Google' kembali."
                ),
                oauth_source=oauth_source,
                token_encrypted=token_enc,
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
                    refreshable=bool(self._extract_clean_token(getattr(creds, "refresh_token", None))),
                    permissions_protected=secured,
                    status_label="Connected",
                    detail_message="Akun Google terhubung dan siap digunakan.",
                    oauth_source=oauth_source or "stored_token",
                    token_encrypted=self.token_store.is_encrypted_on_disk(),
                )
            except GoogleAuthError as exc:
                return GoogleAuthStatus(
                    credentials_file_present=oauth_ready or cred_file_exists,
                    credentials_file_valid=oauth_ready or cred_file_exists,
                    token_present=True,
                    authenticated=False,
                    expired=True,
                    refreshable=False,
                    permissions_protected=secured,
                    status_label="Expired / Re-auth Required",
                    detail_message=str(exc),
                    oauth_source=oauth_source,
                    token_encrypted=token_enc,
                )

        is_valid = bool(getattr(raw_creds, "valid", False)) and not self._refresh_invalidated
        is_expired = bool(getattr(raw_creds, "expired", False)) or self._refresh_invalidated
        has_refresh = bool(
            self._extract_clean_token(getattr(raw_creds, "refresh_token", None))
        ) and not self._refresh_invalidated
        if self._refresh_invalidated:
            label = "Expired / Re-auth Required"
            detail = "Refresh token Google sudah tidak valid. Silakan hapus sesi atau klik 'Login Google' kembali."
        elif is_valid:
            label = "Connected"
            detail = "Akun Google terhubung."
        elif has_refresh:
            label = "Expired (Refreshable)"
            detail = "Token kedaluwarsa; akan diperbarui otomatis saat digunakan."
        else:
            label = "Expired"
            detail = "Sesi Google telah berakhir; silakan klik 'Login Google' kembali."

        return GoogleAuthStatus(
            credentials_file_present=True,
            credentials_file_valid=True,
            token_present=True,
            authenticated=is_valid,
            expired=is_expired,
            refreshable=has_refresh,
            permissions_protected=secured,
            status_label=label,
            detail_message=detail,
            oauth_source=oauth_source or "stored_token",
            token_encrypted=token_enc,
        )
