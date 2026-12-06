"""Official Google Drive API v3 client with automatic folder setup and safe PNG uploads."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from browser.session_manager import assert_not_session_artifact
from collector.screenshot_manager import PNG_MAGIC_BYTES
from integrations.google_auth import GoogleAuthManager, sanitize_google_error
from utils.exceptions import DriveUploadError, InvalidInputError, SessionSecurityError
from utils.validator import extract_or_validate_drive_folder_id, slugify

DEFAULT_DRIVE_FOLDER_NAME = "Shopee Product Collector"
DRIVE_FOLDER_MIME = "application/vnd.google-apps.folder"
DRIVE_SPREADSHEET_MIME = "application/vnd.google-apps.spreadsheet"
APP_IDENTIFIER_TAG = "shopee_product_collector"

_FORBIDDEN_FILENAME_KEYWORDS = (
    "credential",
    "token",
    "secret",
    "cookie",
    "storage_state",
    "session",
    ".env",
    ".db",
    ".log",
)


@dataclass(frozen=True)
class DriveFolderInfo:
    """Verified Google Drive destination folder metadata."""

    folder_id: str
    name: str
    created: bool = False


@dataclass(frozen=True)
class DriveUploadResult:
    """Result of uploading a PNG product screenshot to Google Drive."""

    file_id: str
    file_name: str
    web_view_link: str


def _escape_drive_query_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def assert_safe_screenshot_for_drive_upload(
    file_path: Path,
    screenshot_root: Path,
    session_dir: Path,
    credentials_dir: Path,
) -> Path:
    """Strictly enforce that ONLY genuine PNG screenshots inside `output/screenshots/` can be uploaded."""
    resolved_file = Path(file_path).resolve()
    resolved_screenshots = Path(screenshot_root).resolve()
    resolved_credentials = Path(credentials_dir).resolve()

    assert_not_session_artifact(resolved_file, session_dir)

    try:
        resolved_file.relative_to(resolved_credentials)
        raise SessionSecurityError(
            "Operasi ditolak demi keamanan: dilarang mengunggah file dari direktori credentials ke Google Drive."
        )
    except ValueError:
        pass

    lowered_name = resolved_file.name.lower()
    if any(marker in lowered_name for marker in _FORBIDDEN_FILENAME_KEYWORDS):
        raise SessionSecurityError(
            f"Operasi ditolak demi keamanan: nama file '{resolved_file.name}' dilarang diunggah ke Google Drive."
        )

    try:
        resolved_file.relative_to(resolved_screenshots)
    except ValueError as exc:
        raise SessionSecurityError(
            "Operasi ditolak: hanya file screenshot produk di dalam direktori 'output/screenshots/' yang diizinkan diunggah."
        ) from exc

    if resolved_file.suffix.lower() != ".png":
        raise DriveUploadError(
            f"Hanya file gambar berformat .png yang dapat diunggah (diterima: '{resolved_file.suffix}')."
        )

    if not resolved_file.exists() or not resolved_file.is_file():
        raise DriveUploadError(
            f"File screenshot lokal tidak ditemukan: '{resolved_file.name}'"
        )

    try:
        with resolved_file.open("rb") as handle:
            header = handle.read(len(PNG_MAGIC_BYTES))
        if header != PNG_MAGIC_BYTES:
            raise DriveUploadError(
                f"File '{resolved_file.name}' bukan berkas gambar PNG yang valid."
            )
    except OSError as exc:
        raise DriveUploadError(f"Gagal membaca file screenshot lokal: {exc}") from exc

    return resolved_file


class GoogleDriveClient:
    """Manages automatic Drive folder setup and PNG screenshot uploads via Drive API v3 (`drive.file`)."""

    def __init__(
        self,
        auth_manager: GoogleAuthManager,
        screenshot_root: Path,
        session_dir: Path,
        credentials_dir: Path,
        logger: logging.Logger,
        drive_service: Any | None = None,
    ) -> None:
        self.auth_manager = auth_manager
        self.screenshot_root = Path(screenshot_root).resolve()
        self.session_dir = Path(session_dir).resolve()
        self.credentials_dir = Path(credentials_dir).resolve()
        self.logger = logger
        self._injected_service = drive_service

    def _get_service(self) -> Any:
        if self._injected_service is not None:
            return self._injected_service
        creds = self.auth_manager.get_valid_credentials()
        try:
            from googleapiclient.discovery import build

            return build("drive", "v3", credentials=creds, cache_discovery=False)
        except Exception as exc:
            raise DriveUploadError(
                f"Gagal menginisialisasi Google Drive API client: {sanitize_google_error(exc)}"
            ) from exc

    def test_connection(self, folder_id: str) -> DriveFolderInfo:
        """Verify access to the configured Google Drive folder."""
        clean_folder_id = extract_or_validate_drive_folder_id(folder_id)
        service = self._get_service()
        try:
            meta = (
                service.files()
                .get(
                    fileId=clean_folder_id,
                    fields="id, name, mimeType, trashed",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Tes koneksi Google Drive gagal: {safe_err}")
            raise DriveUploadError(
                f"Gagal mengakses folder Google Drive: {safe_err}"
            ) from exc

        if meta.get("trashed"):
            raise DriveUploadError(
                f"Folder Google Drive '{meta.get('name', clean_folder_id)}' berada di Trash."
            )
        if meta.get("mimeType") != DRIVE_FOLDER_MIME:
            raise DriveUploadError(
                "ID Google Drive yang diberikan bukan sebuah folder."
            )

        folder_name = str(meta.get("name") or clean_folder_id)
        self.logger.info(f"Koneksi Google Drive berhasil ke folder: '{folder_name}'")
        return DriveFolderInfo(
            folder_id=clean_folder_id,
            name=folder_name,
            created=False,
        )

    def find_existing_app_folder(
        self, folder_name: str = DEFAULT_DRIVE_FOLDER_NAME
    ) -> DriveFolderInfo | None:
        """Find an existing non-trashed application folder in Google Drive to prevent duplicates."""
        clean_name = (folder_name or DEFAULT_DRIVE_FOLDER_NAME).strip()
        escaped = _escape_drive_query_literal(clean_name)
        query = (
            f"mimeType = '{DRIVE_FOLDER_MIME}' "
            f"and name = '{escaped}' "
            f"and trashed = false"
        )
        service = self._get_service()
        try:
            resp = (
                service.files()
                .list(
                    q=query,
                    fields="files(id, name, appProperties, trashed)",
                    pageSize=10,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            raise DriveUploadError(
                f"Gagal memeriksa folder aplikasi di Google Drive: {safe_err}"
            ) from exc

        candidates = [
            f
            for f in (resp.get("files") or [])
            if isinstance(f, dict) and not f.get("trashed") and f.get("id")
        ]
        if not candidates:
            return None

        # Prefer folder explicitly tagged by this application if multiple match
        tagged = next(
            (
                f
                for f in candidates
                if isinstance(f.get("appProperties"), dict)
                and f["appProperties"].get("app") == APP_IDENTIFIER_TAG
            ),
            candidates[0],
        )
        fid = str(tagged["id"]).strip()
        fname = str(tagged.get("name") or clean_name)
        return DriveFolderInfo(folder_id=fid, name=fname, created=False)

    def create_app_folder(
        self, folder_name: str = DEFAULT_DRIVE_FOLDER_NAME
    ) -> DriveFolderInfo:
        """Create a dedicated Google Drive folder for product screenshots."""
        clean_name = (folder_name or DEFAULT_DRIVE_FOLDER_NAME).strip()
        service = self._get_service()
        metadata = {
            "name": clean_name,
            "mimeType": DRIVE_FOLDER_MIME,
            "appProperties": {
                "app": APP_IDENTIFIER_TAG,
                "role": "screenshots_folder",
            },
        }
        try:
            created = (
                service.files()
                .create(
                    body=metadata,
                    fields="id, name",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Gagal membuat folder Google Drive otomatis: {safe_err}")
            raise DriveUploadError(
                f"Gagal membuat folder '{clean_name}' di Google Drive: {safe_err}"
            ) from exc

        fid = str(created.get("id") or "").strip()
        if not fid:
            raise DriveUploadError(
                "Google Drive tidak mengembalikan ID folder saat pembuatan otomatis."
            )
        fname = str(created.get("name") or clean_name)
        self.logger.info(f"Folder Google Drive dibuat otomatis: '{fname}'")
        return DriveFolderInfo(folder_id=fid, name=fname, created=True)

    def ensure_app_folder(
        self,
        configured_folder_id: str = "",
        folder_name: str = DEFAULT_DRIVE_FOLDER_NAME,
    ) -> DriveFolderInfo:
        """Reuse valid saved/existing Google Drive folder or create it automatically without duplicates."""
        candidate_id = (configured_folder_id or "").strip()
        if candidate_id:
            try:
                existing_configured = self.test_connection(candidate_id)
                return existing_configured
            except (DriveUploadError, InvalidInputError) as exc:
                self.logger.warning(
                    f"Folder Drive tersimpan tidak lagi dapat diakses ({sanitize_google_error(exc)}); "
                    "mencari atau menyiapkan folder otomatis..."
                )

        found = self.find_existing_app_folder(folder_name=folder_name)
        if found is not None:
            self.logger.info(
                f"Menggunakan folder Google Drive yang sudah tersedia: '{found.name}'"
            )
            return found

        return self.create_app_folder(folder_name=folder_name)

    def is_file_active(self, file_id: str) -> bool:
        """Check via Drive metadata that a file/spreadsheet exists and is not in Trash."""
        clean_id = (file_id or "").strip()
        if not clean_id:
            return False
        service = self._get_service()
        try:
            meta = (
                service.files()
                .get(
                    fileId=clean_id,
                    fields="id, trashed",
                    supportsAllDrives=True,
                )
                .execute()
            )
            return bool(meta.get("id")) and not bool(meta.get("trashed"))
        except Exception:
            return False

    def find_existing_spreadsheet_file(self, title: str) -> tuple[str, str] | None:
        """Find an existing non-trashed Google Spreadsheet created by this app in Drive."""
        clean_title = (title or "").strip()
        if not clean_title:
            return None
        escaped = _escape_drive_query_literal(clean_title)
        query = (
            f"mimeType = '{DRIVE_SPREADSHEET_MIME}' "
            f"and name = '{escaped}' "
            f"and trashed = false"
        )
        service = self._get_service()
        try:
            resp = (
                service.files()
                .list(
                    q=query,
                    fields="files(id, name, appProperties, trashed)",
                    pageSize=10,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
        except Exception:
            return None

        candidates = [
            f
            for f in (resp.get("files") or [])
            if isinstance(f, dict) and not f.get("trashed") and f.get("id")
        ]
        if not candidates:
            return None

        chosen = candidates[0]
        return str(chosen["id"]).strip(), str(chosen.get("name") or clean_title)

    def _file_exists_in_folder(self, service: Any, folder_id: str, filename: str) -> bool:
        escaped_name = _escape_drive_query_literal(filename)
        query = f"'{folder_id}' in parents and name = '{escaped_name}' and trashed = false"
        resp = (
            service.files()
            .list(
                q=query,
                fields="files(id, name)",
                pageSize=1,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        files = resp.get("files", [])
        return bool(files)

    def resolve_unique_remote_name(
        self,
        service: Any,
        folder_id: str,
        local_file: Path,
        keyword: str = "",
    ) -> str:
        """Build a unique PNG filename in the target Drive folder without overwriting existing files."""
        stem = local_file.stem
        kw_slug = slugify(keyword) if keyword.strip() else ""
        base_stem = f"{kw_slug}_{stem}" if kw_slug and not stem.startswith(kw_slug) else stem

        candidate = f"{base_stem}.png"
        suffix_idx = 2
        while self._file_exists_in_folder(service, folder_id, candidate):
            candidate = f"{base_stem}_{suffix_idx}.png"
            suffix_idx += 1
        return candidate

    def upload_screenshot(
        self,
        local_path: Path | str,
        folder_id: str,
        keyword: str = "",
    ) -> DriveUploadResult:
        """Validate and upload a single product PNG screenshot to Google Drive."""
        clean_folder_id = extract_or_validate_drive_folder_id(folder_id)
        safe_path = assert_safe_screenshot_for_drive_upload(
            file_path=Path(local_path),
            screenshot_root=self.screenshot_root,
            session_dir=self.session_dir,
            credentials_dir=self.credentials_dir,
        )

        service = self._get_service()

        try:
            from googleapiclient.http import MediaFileUpload

            unique_name = self.resolve_unique_remote_name(
                service=service,
                folder_id=clean_folder_id,
                local_file=safe_path,
                keyword=keyword,
            )
            file_metadata = {
                "name": unique_name,
                "parents": [clean_folder_id],
            }
            media = MediaFileUpload(
                str(safe_path),
                mimetype="image/png",
                resumable=False,
            )
            created = (
                service.files()
                .create(
                    body=file_metadata,
                    media_body=media,
                    fields="id, name, webViewLink",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(
                f"Gagal mengunggah screenshot '{safe_path.name}' ke Google Drive: {safe_err}"
            )
            raise DriveUploadError(
                f"Upload screenshot ke Google Drive gagal: {safe_err}"
            ) from exc

        file_id = str(created.get("id") or "").strip()
        if not file_id:
            self.logger.error("Google Drive API tidak mengembalikan file ID setelah upload.")
            raise DriveUploadError("Upload Google Drive gagal: file ID kosong.")

        web_link = str(created.get("webViewLink") or "").strip()
        if not web_link:
            web_link = f"https://drive.google.com/file/d/{file_id}/view"

        self.logger.info(f"Drive upload completed: {unique_name} (ID: {file_id})")
        return DriveUploadResult(
            file_id=file_id,
            file_name=str(created.get("name") or unique_name),
            web_view_link=web_link,
        )

    def ensure_subfolder(
        self, parent_folder_id: str, subfolder_name: str
    ) -> DriveFolderInfo:
        """Reuse or create a subfolder inside `parent_folder_id` (e.g. `Foto Produk`, `Siap Posting`)."""
        clean_parent = extract_or_validate_drive_folder_id(parent_folder_id)
        clean_name = (subfolder_name or "").strip()
        if not clean_name:
            raise InvalidInputError("Nama subfolder Google Drive tidak boleh kosong.")
        service = self._get_service()
        escaped_parent = _escape_drive_query_literal(clean_parent)
        escaped_name = _escape_drive_query_literal(clean_name)
        query = (
            f"'{escaped_parent}' in parents "
            f"and mimeType = '{DRIVE_FOLDER_MIME}' "
            f"and name = '{escaped_name}' "
            f"and trashed = false"
        )
        try:
            resp = (
                service.files()
                .list(
                    q=query,
                    fields="files(id, name, trashed)",
                    pageSize=5,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
            candidates = [
                f
                for f in (resp.get("files") or [])
                if isinstance(f, dict) and not f.get("trashed") and f.get("id")
            ]
            if candidates:
                fid = str(candidates[0]["id"]).strip()
                fname = str(candidates[0].get("name") or clean_name)
                return DriveFolderInfo(folder_id=fid, name=fname, created=False)

            created = (
                service.files()
                .create(
                    body={
                        "name": clean_name,
                        "mimeType": DRIVE_FOLDER_MIME,
                        "parents": [clean_parent],
                        "appProperties": {
                            "app": APP_IDENTIFIER_TAG,
                            "role": "kantor_ai_subfolder",
                        },
                    },
                    fields="id, name",
                    supportsAllDrives=True,
                )
                .execute()
            )
            fid = str(created.get("id") or "").strip()
            if not fid:
                raise DriveUploadError(
                    f"Google Drive tidak mengembalikan ID untuk subfolder '{clean_name}'."
                )
            return DriveFolderInfo(
                folder_id=fid,
                name=str(created.get("name") or clean_name),
                created=True,
            )
        except (DriveUploadError, InvalidInputError):
            raise
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            raise DriveUploadError(
                f"Gagal menyiapkan subfolder '{clean_name}' di Google Drive: {safe_err}"
            ) from exc

    def download_image_bytes(self, file_url_or_id: str) -> tuple[str, bytes]:
        """Download image bytes from a Google Drive link/ID (using OAuth) or direct HTTPS URL."""
        import io
        import re
        import urllib.request

        raw = (file_url_or_id or "").strip()
        if not raw:
            raise DriveUploadError("Link Foto Produk kosong.")

        m = re.search(r"/d/([-\w]{15,})", raw) or re.search(r"[?&]id=([-\w]{15,})", raw)
        file_id = m.group(1) if m else (raw if re.fullmatch(r"[-\w]{15,}", raw) else "")

        if file_id:
            service = self._get_service()
            try:
                from googleapiclient.http import MediaIoBaseDownload

                meta = (
                    service.files()
                    .get(fileId=file_id, fields="mimeType", supportsAllDrives=True)
                    .execute()
                )
                mime_type = str(meta.get("mimeType") or "image/png").split(";")[0].strip()
                if not mime_type.startswith("image/"):
                    raise DriveUploadError(
                        f"File Drive bukan gambar (mimeType={mime_type})."
                    )
                request = service.files().get_media(fileId=file_id, supportsAllDrives=True)
                buf = io.BytesIO()
                downloader = MediaIoBaseDownload(buf, request)
                done = False
                while not done:
                    _, done = downloader.next_chunk()
                return mime_type, buf.getvalue()
            except DriveUploadError:
                raise
            except Exception as exc:
                safe_err = sanitize_google_error(exc)
                raise DriveUploadError(
                    f"Gagal mengunduh gambar dari Google Drive: {safe_err}"
                ) from exc

        if raw.startswith("https://") or raw.startswith("http://"):
            try:
                req = urllib.request.Request(raw, headers={"User-Agent": "KantorAI/1.0"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    mime_type = str(resp.headers.get_content_type() or "image/png").split(";")[0].strip()
                    if not mime_type.startswith("image/"):
                        raise DriveUploadError(
                            f"URL Foto Produk bukan gambar ({mime_type})."
                        )
                    return mime_type, resp.read()
            except DriveUploadError:
                raise
            except Exception as exc:
                raise DriveUploadError(
                    f"Gagal mengunduh gambar dari URL: {sanitize_google_error(exc)}"
                ) from exc

        raise DriveUploadError("Format link Foto Produk tidak dikenali.")

    def upload_image_bytes(
        self,
        *,
        image_bytes: bytes,
        file_name: str,
        folder_id: str,
        mime_type: str = "image/png",
    ) -> DriveUploadResult:
        """Upload generated image bytes (e.g. Storyboard 2x2 grid) into a Google Drive folder."""
        import io

        clean_folder_id = extract_or_validate_drive_folder_id(folder_id)
        if not image_bytes:
            raise DriveUploadError("Data gambar kosong untuk diunggah ke Google Drive.")
        safe_name = (file_name or "storyboard.png").strip()
        service = self._get_service()
        try:
            from googleapiclient.http import MediaIoBaseUpload

            media = MediaIoBaseUpload(
                io.BytesIO(image_bytes),
                mimetype=mime_type or "image/png",
                resumable=False,
            )
            created = (
                service.files()
                .create(
                    body={"name": safe_name, "parents": [clean_folder_id]},
                    media_body=media,
                    fields="id, name, webViewLink",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            raise DriveUploadError(
                f"Gagal mengunggah gambar '{safe_name}' ke Google Drive: {safe_err}"
            ) from exc

        file_id = str(created.get("id") or "").strip()
        if not file_id:
            raise DriveUploadError("Upload gambar ke Google Drive gagal: file ID kosong.")
        web_link = str(created.get("webViewLink") or "").strip() or (
            f"https://drive.google.com/file/d/{file_id}/view"
        )
        return DriveUploadResult(
            file_id=file_id,
            file_name=str(created.get("name") or safe_name),
            web_view_link=web_link,
        )

    def upload_video_file(
        self,
        *,
        local_path: Path | str,
        file_name: str,
        folder_id: str,
        mime_type: str = "video/mp4",
    ) -> DriveUploadResult:
        """Upload a rendered MP4 video file into a Google Drive folder (e.g. `Siap Posting`)."""
        clean_folder_id = extract_or_validate_drive_folder_id(folder_id)
        video_path = Path(local_path).resolve()
        if not video_path.exists() or not video_path.is_file() or video_path.stat().st_size <= 0:
            raise DriveUploadError(f"File video tidak ditemukan atau kosong: {video_path}")
        if video_path.suffix.lower() not in {".mp4", ".mov", ".webm"}:
            raise DriveUploadError(f"Format video tidak didukung untuk upload Drive: {video_path.suffix}")
        safe_name = (file_name or video_path.name).strip()
        service = self._get_service()
        try:
            from googleapiclient.http import MediaFileUpload

            media = MediaFileUpload(
                str(video_path),
                mimetype=mime_type or "video/mp4",
                resumable=True,
            )
            created = (
                service.files()
                .create(
                    body={"name": safe_name, "parents": [clean_folder_id]},
                    media_body=media,
                    fields="id, name, webViewLink",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            raise DriveUploadError(
                f"Gagal mengunggah video '{safe_name}' ke Google Drive: {safe_err}"
            ) from exc

        file_id = str(created.get("id") or "").strip()
        if not file_id:
            raise DriveUploadError("Upload video ke Google Drive gagal: file ID kosong.")
        web_link = str(created.get("webViewLink") or "").strip() or (
            f"https://drive.google.com/file/d/{file_id}/view"
        )
        return DriveUploadResult(
            file_id=file_id,
            file_name=str(created.get("name") or safe_name),
            web_view_link=web_link,
        )
