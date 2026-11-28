"""Input, URL, and Google resource ID validators for CLI admin input and runtime data."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from utils.exceptions import InvalidInputError, InvalidURLError

_SHEETS_URL_PATTERN = re.compile(
    r"^https://docs\.google\.com/spreadsheets/(?:u/\d+/)?d/([a-zA-Z0-9-_]{15,})(?:/.*)?$"
)
_DRIVE_FOLDER_URL_PATTERN = re.compile(
    r"^https://drive\.google\.com/drive/(?:u/\d+/)?folders/([a-zA-Z0-9-_]{10,})(?:\?.*|/.*)?$"
)
_GOOGLE_RESOURCE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9-_]{10,128}$")
_SLUG_NON_ALNUM_PATTERN = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class KeywordTask:
    """Validated keyword and target product count."""

    keyword: str
    target_count: int

    @property
    def slug(self) -> str:
        return slugify(self.keyword)


@dataclass(frozen=True)
class CollectorJobInput:
    """Validated admin input ready for workflow execution."""

    tasks: list[KeywordTask]
    sheets_url: str
    drive_folder_url: str


def slugify(text: str, max_length: int = 50) -> str:
    """Convert arbitrary text into a clean lowercase underscore-separated slug."""
    cleaned = _SLUG_NON_ALNUM_PATTERN.sub("_", text.strip().lower()).strip("_")
    if not cleaned:
        return "item"
    return cleaned[:max_length].rstrip("_")


def parse_keywords(raw_input: str) -> list[str]:
    """Parse one or multiple comma/semicolon-separated keywords and remove duplicates."""
    if not raw_input or not raw_input.strip():
        raise InvalidInputError("Kata kunci produk tidak boleh kosong.")

    parts = re.split(r"[,;\n]+", raw_input)
    keywords: list[str] = []
    seen_lower: set[str] = set()

    for part in parts:
        cleaned = " ".join(part.strip().split())
        if not cleaned:
            continue
        if len(cleaned) < 2:
            raise InvalidInputError(
                f"Kata kunci terlalu pendek (minimal 2 karakter): '{cleaned}'"
            )
        if len(cleaned) > 100:
            raise InvalidInputError(
                f"Kata kunci terlalu panjang (maksimal 100 karakter): '{cleaned[:30]}...'"
            )
        lowered = cleaned.lower()
        if lowered not in seen_lower:
            seen_lower.add(lowered)
            keywords.append(cleaned)

    if not keywords:
        raise InvalidInputError("Masukkan minimal satu kata kunci produk yang valid.")

    return keywords


def validate_product_count(raw_value: str | int, max_limit: int = 500) -> int:
    """Validate target product count as a bounded positive integer."""
    if isinstance(raw_value, int):
        count = raw_value
    else:
        stripped = str(raw_value).strip()
        if not stripped:
            raise InvalidInputError("Jumlah produk tidak boleh kosong.")
        try:
            count = int(stripped)
        except ValueError as exc:
            raise InvalidInputError(
                f"Jumlah produk harus berupa angka bulat positif, diterima: '{raw_value}'"
            ) from exc

    if count < 1:
        raise InvalidInputError("Jumlah produk minimal adalah 1.")
    if count > max_limit:
        raise InvalidInputError(
            f"Jumlah produk melebihi batas maksimum ({max_limit}) per kata kunci."
        )
    return count


def validate_google_sheets_url(url: str) -> str:
    """Validate that a URL points to a Google Sheets document."""
    cleaned = url.strip()
    if not cleaned:
        raise InvalidURLError("Google Sheets URL tidak boleh kosong.")

    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or parsed.netloc != "docs.google.com":
        raise InvalidURLError(
            "Google Sheets URL harus dimulai dengan 'https://docs.google.com/spreadsheets/d/...'."
        )

    if not _SHEETS_URL_PATTERN.match(cleaned):
        raise InvalidURLError(
            "Format Google Sheets URL tidak valid. Contoh yang benar: "
            "https://docs.google.com/spreadsheets/d/<SPREADSHEET_ID>/edit"
        )
    return cleaned


def validate_google_drive_folder_url(url: str) -> str:
    """Validate that a URL points to a Google Drive folder."""
    cleaned = url.strip()
    if not cleaned:
        raise InvalidURLError("Google Drive Folder URL tidak boleh kosong.")

    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or parsed.netloc != "drive.google.com":
        raise InvalidURLError(
            "Google Drive Folder URL harus dimulai dengan 'https://drive.google.com/drive/folders/...'."
        )

    if not _DRIVE_FOLDER_URL_PATTERN.match(cleaned):
        raise InvalidURLError(
            "Format Google Drive Folder URL tidak valid. Contoh yang benar: "
            "https://drive.google.com/drive/folders/<FOLDER_ID>"
        )
    return cleaned


def extract_or_validate_spreadsheet_id(raw_value: str) -> str:
    """Extract Spreadsheet ID from a full Google Sheets URL or validate a raw Spreadsheet ID."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        raise InvalidInputError("Spreadsheet ID tidak boleh kosong.")

    url_match = _SHEETS_URL_PATTERN.match(cleaned)
    if url_match:
        return url_match.group(1)

    if len(cleaned) >= 15 and _GOOGLE_RESOURCE_ID_PATTERN.match(cleaned):
        return cleaned

    raise InvalidInputError(
        "Format Spreadsheet ID tidak valid. Masukkan Spreadsheet ID (contoh: 1BxiMVs0XRA5...) "
        "atau URL lengkap Google Sheets."
    )


def extract_or_validate_drive_folder_id(raw_value: str) -> str:
    """Extract Drive Folder ID from a full Google Drive Folder URL or validate a raw Folder ID."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        raise InvalidInputError("Drive Folder ID tidak boleh kosong.")

    url_match = _DRIVE_FOLDER_URL_PATTERN.match(cleaned)
    if url_match:
        return url_match.group(1)

    if len(cleaned) >= 10 and _GOOGLE_RESOURCE_ID_PATTERN.match(cleaned):
        return cleaned

    raise InvalidInputError(
        "Format Drive Folder ID tidak valid. Masukkan Folder ID atau URL lengkap folder Google Drive."
    )


def validate_https_url(url: str, field_name: str = "URL") -> str:
    """Validate generic HTTPS URL."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.netloc:
        raise InvalidURLError(f"{field_name} tidak valid (wajib HTTPS): '{url}'")
    return cleaned
