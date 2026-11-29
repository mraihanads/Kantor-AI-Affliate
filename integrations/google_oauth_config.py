"""Built-in / application-level Google OAuth 2.0 Desktop Public Client configuration resolver.

Allows end users to click 'Login Google' directly without manually hunting for or
importing a `google_credentials.json` file.

Per Google's OAuth 2.0 specification for Native Desktop Apps (RFC 8252):
- Desktop apps are treated as public clients using loopback redirect (`http://127.0.0.1:<port>/`)
  and PKCE (`S256` code challenge/verifier).
- Any Desktop `client_secret` issued by Google Cloud Console for an `installed` client type
  is non-confidential; security relies on PKCE + loopback redirect + minimal `drive.file` scope
  + OS-encrypted user token storage (DPAPI).
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from browser.session_manager import apply_secure_permissions
from utils.exceptions import GoogleAuthError, InvalidInputError, SessionSecurityError
from utils.paths import (
    assert_no_reparse_in_path_components,
    assert_not_production_path,
    assert_path_within_test_root,
    get_resource_path,
)

GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"

# Publisher / Administrator default Desktop OAuth Client ID (can be populated for packaged builds
# or supplied via bundled `config/google_oauth_client.json` / `GOOGLE_OAUTH_CLIENT_ID`).
DEFAULT_APP_OAUTH_CLIENT_ID = ""
DEFAULT_APP_OAUTH_CLIENT_SECRET = ""
BUNDLED_OAUTH_CONFIG_REL_PATH = "config/google_oauth_client.json"

_MAX_CREDENTIALS_FILE_BYTES = 1 * 1024 * 1024  # 1 MB ceiling


@dataclass(frozen=True)
class ResolvedOAuthClientConfig:
    """Validated OAuth 2.0 Desktop client configuration ready for `InstalledAppFlow.from_client_config`."""

    client_config: dict[str, Any]
    source: str  # 'app_config', 'bundled_resource', or 'credentials_file'
    client_id_present: bool = True


def build_installed_client_config(
    client_id: str,
    client_secret: str = "",
    project_id: str = "shopee-product-collector",
) -> dict[str, Any]:
    """Construct standard `installed` OAuth 2.0 Desktop client config dictionary."""
    clean_id = (client_id or "").strip()
    if not clean_id or len(clean_id) < 8:
        raise GoogleAuthError("OAuth Desktop Client ID tidak valid atau kosong.")
    return {
        "installed": {
            "client_id": clean_id,
            "project_id": (project_id or "shopee-product-collector").strip(),
            "auth_uri": GOOGLE_AUTH_URI,
            "token_uri": GOOGLE_TOKEN_URI,
            "client_secret": (client_secret or "").strip(),
            "redirect_uris": ["http://127.0.0.1", "http://localhost"],
        }
    }


def validate_oauth_client_json_bytes(
    raw_bytes: bytes,
    *,
    require_client_secret: bool = False,
) -> dict[str, Any]:
    """Validate OAuth 2.0 Desktop App client JSON bytes without exposing secrets."""
    if not raw_bytes or not raw_bytes.strip():
        raise GoogleAuthError("Konfigurasi OAuth client kosong.")
    if len(raw_bytes) > _MAX_CREDENTIALS_FILE_BYTES:
        raise GoogleAuthError("Ukuran konfigurasi OAuth melebihi batas wajar (1 MB).")

    try:
        raw_data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GoogleAuthError(
            "Konfigurasi OAuth client bukan berkas JSON UTF-8 yang valid."
        ) from exc

    if not isinstance(raw_data, dict):
        raise GoogleAuthError("Struktur konfigurasi OAuth client tidak valid.")

    if raw_data.get("type") == "service_account":
        raise GoogleAuthError(
            "File credentials bertipe Service Account ditolak. Gunakan OAuth 2.0 Desktop App."
        )

    if "api_key" in raw_data:
        raise GoogleAuthError(
            "Penggunaan API Key ditolak. Gunakan OAuth 2.0 Desktop App."
        )

    client_block = raw_data.get("installed") or raw_data.get("web")
    if not isinstance(client_block, dict):
        raise GoogleAuthError(
            "Format konfigurasi OAuth tidak sesuai OAuth 2.0 Desktop App (key 'installed' tidak ditemukan)."
        )

    required_keys = ["client_id", "auth_uri", "token_uri"]
    if require_client_secret:
        required_keys.append("client_secret")

    for required_key in required_keys:
        val = client_block.get(required_key)
        if not isinstance(val, str) or not val.strip():
            raise GoogleAuthError(
                f"Atribut wajib '{required_key}' tidak ditemukan atau kosong pada konfigurasi OAuth."
            )

    # Normalize missing client_secret to "" for pure PKCE public desktop clients
    normalized_block = dict(client_block)
    if not isinstance(normalized_block.get("client_secret"), str):
        normalized_block["client_secret"] = ""
    if "redirect_uris" not in normalized_block:
        normalized_block["redirect_uris"] = ["http://127.0.0.1", "http://localhost"]

    return {"installed": normalized_block}


def _validate_test_oauth_candidate_path(
    candidate: Path,
    *,
    allowed_root_dir: Path | None,
    context: str,
) -> Path:
    """Validate that a test-mode OAuth file path does not point to production or escape test root."""
    if allowed_root_dir is not None:
        return assert_path_within_test_root(
            candidate,
            allowed_root_dir,
            context=context,
        )
    assert_no_reparse_in_path_components(candidate, context=context)
    return assert_not_production_path(candidate, context=context)


def format_missing_oauth_config_message(
    *,
    test_mode: bool = False,
    test_root: Path | None = None,
    config_path: Path | None = None,
    credentials_path: Path | None = None,
) -> str:
    """Return an actionable, secret-free message explaining where OAuth client config is expected."""
    if not test_mode:
        return (
            "Konfigurasi OAuth Google aplikasi belum tersedia. "
            "Administrator perlu mengatur GOOGLE_OAUTH_CLIENT_ID pada konfigurasi aplikasi."
        )

    expected_cfg = (
        str(Path(config_path).resolve())
        if config_path is not None
        else (
            str((Path(test_root).resolve() / BUNDLED_OAUTH_CONFIG_REL_PATH).resolve())
            if test_root is not None
            else "<test_root>/config/google_oauth_client.json"
        )
    )
    expected_cred = (
        str(Path(credentials_path).resolve())
        if credentials_path is not None
        else (
            str((Path(test_root).resolve() / "credentials" / "google_credentials.json").resolve())
            if test_root is not None
            else "<test_root>/credentials/google_credentials.json"
        )
    )
    expected_env = (
        str((Path(test_root).resolve() / ".env").resolve())
        if test_root is not None
        else "<test_root>/.env"
    )
    return (
        "Konfigurasi OAuth Google khusus testing belum tersedia (Isolated Test Mode tidak memakai konfigurasi produksi). "
        f"Tempatkan OAuth Desktop Client khusus testing pada '{expected_cfg}', "
        f"atau '{expected_cred}', atau atur GOOGLE_OAUTH_CLIENT_ID pada '{expected_env}'."
    )


def provision_test_oauth_config(
    *,
    test_root: Path,
    source_json_path: str | Path | None = None,
    client_id: str = "",
    client_secret: str = "",
    destination_path: Path | None = None,
) -> Path:
    """Safely validate and write an isolated testing OAuth Desktop client JSON inside `test_root`.

    Strictly rejects remote/UNC paths, production AppData paths, and workspace production credential files.
    """
    raw_root = Path(test_root).expanduser()
    assert_no_reparse_in_path_components(raw_root, context="test_root")
    resolved_root = assert_not_production_path(raw_root, context="test_root")
    raw_target = (
        Path(destination_path).expanduser()
        if destination_path is not None
        else (raw_root / BUNDLED_OAUTH_CONFIG_REL_PATH)
    )
    target_path = assert_path_within_test_root(
        raw_target,
        raw_root,
        context="test_oauth_config_destination",
    )

    if source_json_path is not None and str(source_json_path).strip():
        raw_str = str(source_json_path).strip().strip('"').strip("'")
        parsed_url = urlparse(raw_str)
        if parsed_url.scheme in {"http", "https", "ftp", "sftp", "ws", "wss"} or raw_str.startswith("\\\\"):
            raise SessionSecurityError(
                "Hanya file konfigurasi OAuth testing lokal yang diizinkan (URL/jaringan eksternal ditolak)."
            )
        raw_src = Path(raw_str).expanduser()
        assert_no_reparse_in_path_components(raw_src, context="source_test_oauth_json")
        src_path = raw_src.resolve()
        assert_not_production_path(src_path, context="source_test_oauth_json")
        if not src_path.exists() or not src_path.is_file():
            raise InvalidInputError("File konfigurasi OAuth testing tidak ditemukan pada path yang dipilih.")
        if src_path.suffix.lower() != ".json":
            raise GoogleAuthError("File konfigurasi OAuth testing wajib berformat '.json'.")
        try:
            raw_bytes = src_path.read_bytes()
        except OSError as exc:
            raise GoogleAuthError("Gagal membaca file konfigurasi OAuth testing.") from exc
        normalized_cfg = validate_oauth_client_json_bytes(raw_bytes, require_client_secret=False)
    elif (client_id or "").strip():
        normalized_cfg = build_installed_client_config(
            client_id=client_id,
            client_secret=client_secret,
            project_id="shopee-product-collector-test",
        )
    else:
        raise InvalidInputError(
            "Berikan path file JSON OAuth testing atau GOOGLE_OAUTH_CLIENT_ID khusus testing."
        )

    payload = (json.dumps(normalized_cfg, indent=2) + "\n").encode("utf-8")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    apply_secure_permissions(target_path.parent)
    fd, tmp_name = tempfile.mkstemp(dir=str(target_path.parent), prefix=".tmp_gcfg_")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        apply_secure_permissions(tmp_path)
        os.replace(tmp_path, target_path)
        apply_secure_permissions(target_path)
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise GoogleAuthError("Gagal menyimpan konfigurasi OAuth testing secara aman.") from exc

    return target_path


def resolve_oauth_client_config(
    *,
    configured_client_id: str = "",
    configured_client_secret: str = "",
    credentials_path: Path | None = None,
    bundled_resource_path: Path | None = None,
    test_mode: bool = False,
    allowed_root_dir: Path | None = None,
) -> ResolvedOAuthClientConfig | None:
    """Resolve OAuth 2.0 Desktop client configuration automatically without user file selection.

    Resolution order (normal mode):
    1. Explicit `configured_client_id` (from `AppConfig` / `.env`).
    2. Application publisher constants (`DEFAULT_APP_OAUTH_CLIENT_ID`).
    3. Read-only bundled resource `config/google_oauth_client.json` inside application bundle.
    4. Pre-existing local `credentials_path` (`google_credentials.json`) inside user data dir.

    In `test_mode=True`:
    - Never falls back to production `DEFAULT_APP_OAUTH_CLIENT_ID` or production bundle resources.
    - Validates `bundled_resource_path` and `credentials_path` strictly inside `allowed_root_dir`
      and outside all production paths before reading.
    """
    # 1. Explicit AppConfig / env client_id
    if (configured_client_id or "").strip():
        cfg = build_installed_client_config(
            client_id=configured_client_id,
            client_secret=configured_client_secret,
        )
        return ResolvedOAuthClientConfig(client_config=cfg, source="app_config")

    # 2. Publisher constant (disabled in isolated test mode so production client ID is never used)
    if not test_mode and (DEFAULT_APP_OAUTH_CLIENT_ID or "").strip():
        cfg = build_installed_client_config(
            client_id=DEFAULT_APP_OAUTH_CLIENT_ID,
            client_secret=DEFAULT_APP_OAUTH_CLIENT_SECRET,
        )
        return ResolvedOAuthClientConfig(client_config=cfg, source="app_builtin")

    # 3. Bundled / isolated test OAuth config resource (`config/google_oauth_client.json`)
    if test_mode:
        if bundled_resource_path is not None:
            candidate_test_cfg = _validate_test_oauth_candidate_path(
                Path(bundled_resource_path),
                allowed_root_dir=allowed_root_dir,
                context="google_oauth_config_path",
            )
            if candidate_test_cfg.exists() and candidate_test_cfg.is_file():
                raw = candidate_test_cfg.read_bytes()
                parsed = validate_oauth_client_json_bytes(raw, require_client_secret=False)
                return ResolvedOAuthClientConfig(client_config=parsed, source="test_oauth_config")
    else:
        candidate_bundle = (
            Path(bundled_resource_path)
            if bundled_resource_path is not None
            else get_resource_path(BUNDLED_OAUTH_CONFIG_REL_PATH)
        )
        if candidate_bundle.exists() and candidate_bundle.is_file():
            raw = candidate_bundle.read_bytes()
            parsed = validate_oauth_client_json_bytes(raw, require_client_secret=False)
            return ResolvedOAuthClientConfig(client_config=parsed, source="bundled_resource")

    # 4. Pre-existing local `google_credentials.json` inside user's (or test's) credentials dir
    if credentials_path is not None:
        if test_mode:
            resolved_cred = _validate_test_oauth_candidate_path(
                Path(credentials_path),
                allowed_root_dir=allowed_root_dir,
                context="google_credentials_path",
            )
        else:
            resolved_cred = Path(credentials_path).resolve()
        if resolved_cred.exists() and resolved_cred.is_file():
            raw = resolved_cred.read_bytes()
            parsed = validate_oauth_client_json_bytes(raw, require_client_secret=False)
            return ResolvedOAuthClientConfig(
                client_config=parsed,
                source="test_credentials_file" if test_mode else "credentials_file",
            )

    return None
