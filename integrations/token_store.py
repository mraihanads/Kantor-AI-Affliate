"""OS-backed secure storage for Google OAuth tokens (Windows 10/11 DPAPI, fail-closed)."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import os
import sys
import tempfile
from pathlib import Path
from typing import Protocol

from browser.session_manager import apply_secure_permissions
from utils.exceptions import GoogleAuthError
from utils.paths import is_test_mode, validate_runtime_path_safety

ENCRYPTED_TOKEN_HEADER = b"SAC_DPAPI_V1:"


class TokenCipherBackend(Protocol):
    """Pluggable OS-backed encryption backend for token protection at rest."""

    def encrypt(self, plaintext: bytes, entropy: bytes) -> bytes:
        ...

    def decrypt(self, ciphertext: bytes, entropy: bytes) -> bytes:
        ...


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


class WindowsDpapiBackend:
    """Encrypts and decrypts OAuth tokens using Windows Data Protection API (`crypt32.dll`).

    Security properties on Windows 10 & Windows 11:
    - Protected at rest via Windows DPAPI, bound to the current Windows user's logon credentials.
    - Bound to the specific application installation / `--user-data-dir` via `pOptionalEntropy`.
    - Zero encryption keys stored in source code, `.env`, SQLite, or the PyInstaller executable.
    - Fails closed if OS protection is unavailable (never falls back to plaintext).
    - Note: Python immutable `str`/`bytes` objects in RAM cannot be deterministically zero-wiped.
    """

    _CRYPTPROTECT_UI_FORBIDDEN = 0x1

    def encrypt(self, plaintext: bytes, entropy: bytes) -> bytes:
        if sys.platform != "win32" or not hasattr(ctypes, "windll"):
            raise GoogleAuthError(
                "Penyimpanan token aman membutuhkan layanan kriptografi sistem operasi (Windows DPAPI)."
            )

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32

        in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
        in_blob = _DataBlob(len(plaintext), in_buf)

        ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
        ent_blob = _DataBlob(len(entropy), ent_buf)

        out_blob = _DataBlob()
        ok = crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            "ShopeeProductCollector_GoogleOAuth",
            ctypes.byref(ent_blob),
            None,
            None,
            self._CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not ok or not out_blob.pbData or out_blob.cbData <= 0:
            err_code = ctypes.GetLastError()
            raise GoogleAuthError(
                f"Gagal mengenkripsi token Google dengan secure storage Windows (kode OS: {err_code}). "
                "Token tidak disimpan demi keamanan."
            )

        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            # Best-effort zeroing of the unmanaged DPAPI output buffer before LocalFree;
            # returned Python `bytes` objects are immutable and governed by Python GC.
            if out_blob.pbData and out_blob.cbData > 0:
                try:
                    ctypes.memset(out_blob.pbData, 0, out_blob.cbData)
                except Exception:
                    pass
            kernel32.LocalFree(out_blob.pbData)

    def decrypt(self, ciphertext: bytes, entropy: bytes) -> bytes:
        if sys.platform != "win32" or not hasattr(ctypes, "windll"):
            raise GoogleAuthError(
                "Dekripsi token aman membutuhkan layanan kriptografi sistem operasi (Windows DPAPI)."
            )

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32

        in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
        in_blob = _DataBlob(len(ciphertext), in_buf)

        ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
        ent_blob = _DataBlob(len(entropy), ent_buf)

        out_blob = _DataBlob()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            ctypes.byref(ent_blob),
            None,
            None,
            self._CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not ok or not out_blob.pbData:
            err_code = ctypes.GetLastError()
            raise GoogleAuthError(
                f"Token OAuth lokal tidak dapat didekripsi oleh akun Windows ini (kode OS: {err_code}). "
                "Silakan login ulang ke akun Google."
            )

        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            # Best-effort zeroing of the unmanaged DPAPI output buffer before LocalFree;
            # returned Python `bytes` objects are immutable and governed by Python GC.
            if out_blob.pbData and out_blob.cbData > 0:
                try:
                    ctypes.memset(out_blob.pbData, 0, out_blob.cbData)
                except Exception:
                    pass
            kernel32.LocalFree(out_blob.pbData)


def derive_installation_entropy(token_path: Path) -> bytes:
    """Derive deterministic per-installation entropy so tokens cannot be copied across directories."""
    norm_target = os.path.normcase(str(Path(token_path).resolve()))
    digest = hashlib.sha256(f"sac-google-token-v1|{norm_target}".encode("utf-8")).digest()
    return digest


class SecureGoogleTokenStore:
    """Manages encrypted per-user, per-installation persistence of Google OAuth tokens.

    - Writes strictly encrypted `SAC_DPAPI_V1:<base64_dpapi_blob>` envelopes with restricted ACLs.
    - Fails closed if `backend.encrypt(...)` fails — NEVER writes plaintext tokens to disk.
    - Reads `SAC_DPAPI_V1:` envelopes natively (and can read pre-existing legacy JSON files
      read-only for backward compatibility without writing plaintext).
    """

    def __init__(
        self,
        token_path: Path,
        backend: TokenCipherBackend | None = None,
        *,
        test_mode: bool | None = None,
        allowed_root_dir: Path | None = None,
    ) -> None:
        self.test_mode = is_test_mode(test_mode)
        self.token_path = validate_runtime_path_safety(
            token_path,
            test_mode=self.test_mode,
            allowed_root_dir=allowed_root_dir,
            context="google_token_path",
        )
        self.backend: TokenCipherBackend = backend or WindowsDpapiBackend()
        self._entropy = derive_installation_entropy(self.token_path)

    def exists(self) -> bool:
        return self.token_path.exists() and self.token_path.is_file()

    def is_encrypted_on_disk(self) -> bool:
        if not self.exists():
            return False
        try:
            head = self.token_path.read_bytes()[: len(ENCRYPTED_TOKEN_HEADER)]
            return head == ENCRYPTED_TOKEN_HEADER
        except OSError:
            return False

    def save_token_json(self, serialized_json: str) -> None:
        """Encrypt `serialized_json` via OS secure storage and write atomically (never plaintext)."""
        if not isinstance(serialized_json, str) or not serialized_json.strip():
            raise GoogleAuthError("Data token OAuth kosong dan tidak dapat disimpan.")

        raw_plain = serialized_json.encode("utf-8")
        # Fail-closed: if encryption raises, no file is created or modified!
        encrypted_blob = self.backend.encrypt(raw_plain, self._entropy)
        if not encrypted_blob or raw_plain in encrypted_blob:
            raise GoogleAuthError(
                "Validasi enkripsi secure storage gagal. Token tidak disimpan demi keamanan."
            )

        envelope = ENCRYPTED_TOKEN_HEADER + base64.b64encode(encrypted_blob)
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        apply_secure_permissions(self.token_path.parent)

        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.token_path.parent),
            prefix=".tmp_gtok_",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(envelope)
            apply_secure_permissions(tmp_path)
            os.replace(tmp_path, self.token_path)
            apply_secure_permissions(self.token_path)
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            raise GoogleAuthError(
                "Gagal menulis berkas token OAuth terenkripsi ke penyimpanan lokal."
            ) from exc

    def load_token_json(self) -> str | None:
        """Load and decrypt stored OAuth token JSON string, returning `None` if absent."""
        if not self.exists():
            return None

        apply_secure_permissions(self.token_path)
        try:
            raw_bytes = self.token_path.read_bytes()
        except OSError as exc:
            raise GoogleAuthError("Berkas token OAuth lokal tidak dapat dibaca.") from exc

        if not raw_bytes or not raw_bytes.strip():
            return None

        if raw_bytes.startswith(ENCRYPTED_TOKEN_HEADER):
            encoded_part = raw_bytes[len(ENCRYPTED_TOKEN_HEADER) :].strip()
            try:
                cipher_bytes = base64.b64decode(encoded_part, validate=True)
            except Exception as exc:
                raise GoogleAuthError(
                    "Format token terenkripsi rusak atau telah dimodifikasi."
                ) from exc

            plain_bytes = self.backend.decrypt(cipher_bytes, self._entropy)
            try:
                return plain_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise GoogleAuthError("Hasil dekripsi token OAuth tidak valid.") from exc

        # Backward-compatible read for pre-existing legacy JSON token files without mutating disk
        stripped = raw_bytes.lstrip()
        if stripped.startswith(b"{"):
            try:
                return raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise GoogleAuthError("Berkas token OAuth lama rusak.") from exc

        raise GoogleAuthError("Format penyimpanan token OAuth tidak dikenali.")

    def delete_token(self) -> bool:
        """Best-effort overwrite and unlink of the DPAPI-encrypted local token file.

        At-rest confidentiality relies on Windows DPAPI (`SAC_DPAPI_V1:`), not physical media erasure:
        overwriting before `unlink()` is strictly best-effort and does not guarantee physical sector
        wiping on SSD wear leveling, NTFS journaling, or Volume Shadow Copy, nor RAM zero-wiping of
        immutable Python `str`/`bytes` objects.
        """
        if not self.exists():
            return False
        try:
            size = self.token_path.stat().st_size
            if 0 < size <= 65536:
                with self.token_path.open("r+b") as fh:
                    fh.write(b"\x00" * size)
                    fh.flush()
        except OSError:
            pass

        try:
            self.token_path.unlink(missing_ok=True)
            return True
        except OSError as exc:
            raise GoogleAuthError(
                "Gagal menghapus berkas token OAuth lokal saat memutuskan koneksi."
            ) from exc
