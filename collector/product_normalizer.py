"""Normalization and validation helpers for collected Shopee Affiliate products."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlparse

from database.db import extract_product_identifier
from utils.exceptions import InvalidAffiliateLinkError, InvalidInputError

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad]")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")

ALLOWED_AFFILIATE_DOMAINS = frozenset(
    {
        "s.shopee.co.id",
        "shope.ee",
        "shp.ee",
        "id.shp.ee",
    }
)

_SHORT_LINK_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{3,63}$")
_RESERVED_NON_SHORTLINK_SEGMENTS = frozenset(
    {
        "offer",
        "offers",
        "product",
        "products",
        "buyer",
        "seller",
        "search",
        "login",
        "signin",
        "verify",
        "cart",
        "checkout",
        "help",
        "portal",
        "api",
        "universal-link",
    }
)


@dataclass
class CollectedProductItem:
    """In-memory representation of a product across search, screenshot, review, and link stages."""

    keyword: str
    product_title: str
    product_id: str = ""
    source_url: str = ""
    screenshot_path: str = ""
    screenshot_status: str = "pending"
    affiliate_link: str = ""
    link_status: str = "pending"
    collection_status: str = "collected"
    collected_at: str = field(
        default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    )
    db_id: int | None = None
    card_dom_key: str = ""


def normalize_keyword_input(raw_keyword: str) -> str:
    """Validate and normalize a single product search keyword."""
    if raw_keyword is None:
        raise InvalidInputError("Keyword produk tidak boleh kosong.")
    cleaned = _ZERO_WIDTH_RE.sub("", raw_keyword)
    cleaned = _CONTROL_CHARS_RE.sub(" ", cleaned)
    cleaned = " ".join(cleaned.strip().split())
    if not cleaned:
        raise InvalidInputError("Keyword produk tidak boleh kosong.")
    if len(cleaned) < 2:
        raise InvalidInputError("Keyword produk minimal terdiri dari 2 karakter.")
    if len(cleaned) > 100:
        raise InvalidInputError("Keyword produk maksimal 100 karakter.")
    return cleaned


def clean_product_title(raw_title: str) -> str:
    """Normalize visible product title text while preserving meaningful characters."""
    if not raw_title:
        return ""
    cleaned = _ZERO_WIDTH_RE.sub("", raw_title)
    cleaned = _CONTROL_CHARS_RE.sub(" ", cleaned)
    cleaned = " ".join(cleaned.strip().split())
    return cleaned


def derive_product_id(
    explicit_id: str | None = None,
    source_url: str | None = None,
) -> str:
    """Resolve a canonical product identifier from DOM attributes or product URL if verifiable."""
    if explicit_id and explicit_id.strip():
        raw_id = explicit_id.strip()
        if raw_id.startswith("shopee:"):
            return raw_id
        return f"item:{raw_id}"

    extracted = extract_product_identifier(source_url)
    if extracted:
        return extracted

    return ""


def is_allowed_affiliate_host(hostname: str) -> bool:
    """Check whether hostname belongs strictly to an official Shopee Affiliate short-link domain."""
    host = (hostname or "").strip().lower()
    if not host:
        return False
    return host in ALLOWED_AFFILIATE_DOMAINS


def validate_affiliate_short_link(raw_link: str | None) -> str:
    """Validate an affiliate short link as a genuine HTTPS Shopee Affiliate shortener URL.

    Rejects plain marketplace product URLs (`shopee.co.id/...-i...`, `/product/...`),
    affiliate portal URLs (`affiliate.shopee.co.id/...`), disallowed subdomains,
    userinfo/port spoofing, multi-segment routes, and malformed paths.

    Raises:
        InvalidAffiliateLinkError: If empty, malformed, non-HTTPS, or not a valid short link.
    """
    if raw_link is None or not raw_link.strip():
        raise InvalidAffiliateLinkError("Link affiliate kosong.")

    cleaned = raw_link.strip()
    if (
        any(ch.isspace() for ch in cleaned)
        or "\\" in cleaned
        or _CONTROL_CHARS_RE.search(cleaned) is not None
    ):
        raise InvalidAffiliateLinkError(
            "Link affiliate tidak valid karena mengandung spasi atau karakter terlarang."
        )

    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise InvalidAffiliateLinkError(
            f"Format URL affiliate tidak valid: '{cleaned}'"
        ) from exc

    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise InvalidAffiliateLinkError(
            f"Link affiliate wajib menggunakan protokol HTTPS yang valid: '{cleaned}'"
        )

    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise InvalidAffiliateLinkError(
            "Link affiliate tidak valid (kredensial/userinfo pada URL ditolak)."
        )

    if port not in (None, 443):
        raise InvalidAffiliateLinkError(
            "Link affiliate wajib menggunakan port HTTPS standar."
        )

    hostname = (parsed.hostname or "").lower()
    if not is_allowed_affiliate_host(hostname):
        raise InvalidAffiliateLinkError(
            f"Domain '{hostname}' bukan domain short link resmi Shopee Affiliate "
            "(gunakan short link seperti https://s.shopee.co.id/... atau https://shope.ee/...)."
        )

    if extract_product_identifier(cleaned) is not None:
        raise InvalidAffiliateLinkError(
            "URL halaman produk biasa atau portal penawaran Shopee bukan merupakan affiliate short link."
        )

    trimmed_path = parsed.path.strip("/")
    if not trimmed_path or "/" in trimmed_path:
        raise InvalidAffiliateLinkError(
            "Link affiliate wajib berupa URL short link satu segmen kode yang valid."
        )

    if (
        trimmed_path.lower() in _RESERVED_NON_SHORTLINK_SEGMENTS
        or _SHORT_LINK_CODE_RE.fullmatch(trimmed_path) is None
    ):
        raise InvalidAffiliateLinkError(
            "Link affiliate tidak memiliki kode shortlink resmi yang valid."
        )

    return cleaned
