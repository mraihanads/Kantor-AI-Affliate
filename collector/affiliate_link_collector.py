"""Affiliate short link collector with strict 1-to-1 product correspondence verification."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from browser.session_manager import SessionManager
from collector.product_normalizer import (
    CollectedProductItem,
    clean_product_title,
    derive_product_id,
    validate_affiliate_short_link,
)
from database.db import ProductDatabase, normalize_title, normalize_url
from utils.exceptions import (
    AffiliateLinkUnavailableError,
    InvalidAffiliateLinkError,
    PlatformRestrictionError,
    PopupNotFoundError,
    SessionExpiredError,
    UnverifiedLinkAssociationError,
    VerificationGateError,
)

_URL_EXTRACTION_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)

_RESTRICTION_TEXT_PATTERNS = (
    "terlalu banyak permintaan",
    "too many requests",
    "aktivitas tidak wajar",
    "akses dibatasi",
    "access denied",
)


@dataclass(frozen=True)
class AffiliateLinkResult:
    """Outcome of attempting to obtain and verify a product's affiliate short link."""

    success: bool
    short_link: str
    link_status: str
    message: str


def check_runtime_security_and_restrictions(
    page: Any,
    session_manager: SessionManager,
) -> None:
    """Ensure session is authenticated and no CAPTCHA, OTP, or anti-automation block is active."""
    auth_check = session_manager.check_page_authentication(page)
    if auth_check.verification_blocked:
        raise VerificationGateError(auth_check.message)
    if not auth_check.authenticated:
        raise SessionExpiredError(auth_check.message)

    try:
        body_locator = page.locator("body")
        if body_locator.count() > 0:
            visible_sample = (body_locator.first.inner_text(timeout=2000) or "")[:2000].lower()
            for phrase in _RESTRICTION_TEXT_PATTERNS:
                if phrase in visible_sample:
                    raise PlatformRestrictionError(
                        f"Platform membatasi interaksi otomatis ('{phrase}'). Proses dihentikan."
                    )
    except (VerificationGateError, SessionExpiredError, PlatformRestrictionError):
        raise
    except Exception:
        pass


class AffiliateLinkCollector:
    """Collects Shopee Affiliate short links through permitted per-card UI interactions.

    Safety and verification guarantees:
    - Never clicks 'Buat Link Massal' or proceeds when checkboxes are multi-selected.
    - Requires a unique 1-to-1 match for the target product card before clicking 'Buat Link'.
    - Dynamically inspects the 'Link Penawaran Produk' (`.get-link-modal`) popup and waits for
      async short link generation inside `<textarea class="ant-input">`.
    - Rejects association if multiple distinct short links appear or if the link was already
      assigned to another product.
    - Validates every candidate link as a proper HTTPS Shopee URL.
    """

    def __init__(
        self,
        session_manager: SessionManager,
        db: ProductDatabase,
        logger: logging.Logger,
        action_timeout_ms: int = 15000,
    ) -> None:
        self.session_manager = session_manager
        self.db = db
        self.logger = logger
        self.action_timeout_ms = action_timeout_ms

    def _count_selected_checkboxes(self, page: Any) -> int:
        """Inspect page DOM for checked product selection checkboxes."""
        selectors = (
            '.product-offer-item .ant-checkbox-checked:visible, '
            'input[type="checkbox"]:checked:visible, '
            '[role="checkbox"][aria-checked="true"]:visible, '
            '.ant-checkbox-checked:visible, '
            '.shopee-checkbox--checked:visible'
        )
        try:
            return int(page.locator(selectors).count())
        except Exception:
            return 0

    def _extract_card_identity(self, card: Any) -> tuple[str, str]:
        """Extract (product_id, normalized_title) from a candidate product card."""
        explicit_id = ""
        for attr in ("data-item-id", "data-product-id", "data-itemid"):
            try:
                val = card.get_attribute(attr)
                if val and val.strip():
                    explicit_id = val.strip()
                    break
            except Exception:
                continue

        source_url = ""
        try:
            links = card.locator("a[href]")
            link_count = min(links.count(), 5)
            for idx in range(link_count):
                href = links.nth(idx).get_attribute("href") or ""
                if "/offer/product_offer/" in href or "-i." in href or "/product/" in href:
                    raw_href = href.strip()
                    if raw_href.startswith("/"):
                        raw_href = f"https://affiliate.shopee.co.id{raw_href}"
                    source_url = raw_href
                    break
        except Exception:
            source_url = ""

        prod_id = derive_product_id(explicit_id=explicit_id, source_url=source_url)

        title_text = ""
        title_selectors = (
            ".ItemCard__name",
            '[class*="ItemCard__name" i]',
            '[data-testid*="title" i]',
            '[class*="product-name" i]',
            '[class*="product-title" i]',
            '[class*="item-name" i]',
            '[class*="title" i]',
            "a[title]",
            "h3, h4, h2",
        )
        for sel in title_selectors:
            try:
                loc = card.locator(sel)
                if loc.count() > 0:
                    candidate = (
                        loc.first.get_attribute("title")
                        or loc.first.inner_text(timeout=1000)
                        or ""
                    )
                    cleaned = clean_product_title(candidate)
                    if len(cleaned) >= 2 and cleaned.lower() not in {"buat link", "get link"}:
                        title_text = cleaned
                        break
            except Exception:
                continue

        return prod_id, normalize_title(title_text)

    def _find_unique_matching_card(
        self,
        cards_locator: Any,
        item: CollectedProductItem,
    ) -> Any:
        """Find the exact single product card corresponding to `item`."""
        total = cards_locator.count()
        target_norm_title = normalize_title(item.product_title)
        id_matches: list[Any] = []
        title_matches: list[Any] = []

        for idx in range(total):
            card = cards_locator.nth(idx)
            try:
                if not card.is_visible():
                    continue
            except Exception:
                continue

            card_pid, card_norm_title = self._extract_card_identity(card)
            if item.product_id and card_pid and card_pid == item.product_id:
                id_matches.append(card)
            elif card_norm_title and card_norm_title == target_norm_title:
                title_matches.append(card)

        if len(id_matches) == 1:
            return id_matches[0]
        if len(id_matches) > 1:
            raise UnverifiedLinkAssociationError(
                f"Ditemukan {len(id_matches)} kartu dengan ID produk yang sama ('{item.product_id}'); "
                "asosiasi short link dibatalkan."
            )

        if len(title_matches) == 1:
            return title_matches[0]
        if len(title_matches) > 1:
            raise UnverifiedLinkAssociationError(
                f"Ditemukan {len(title_matches)} kartu produk dengan judul identik tanpa ID unik; "
                "asosiasi short link tidak dapat diverifikasi secara 1-ke-1."
            )

        raise AffiliateLinkUnavailableError(
            f"Kartu produk '{item.product_title}' tidak lagi ditemukan pada halaman saat ini."
        )

    def _find_single_card_link_button(self, card: Any) -> Any:
        """Locate the per-card 'Buat Link' trigger while excluding bulk action buttons."""
        try:
            specific_btn = card.locator("button.AffiliateItemCard__getlinkBtn")
            if (
                specific_btn.count() > 0
                and specific_btn.first.is_visible()
                and specific_btn.first.is_enabled()
            ):
                return specific_btn.first
        except Exception:
            pass

        candidates = card.locator('button, [role="button"], a[role="button"]')
        count = candidates.count()
        for idx in range(count):
            btn = candidates.nth(idx)
            try:
                if not btn.is_visible() or not btn.is_enabled():
                    continue
                label = clean_product_title(btn.inner_text(timeout=1000) or "").lower()
            except Exception:
                continue

            if "massal" in label or "bulk" in label:
                continue
            if any(
                phrase in label
                for phrase in ("buat link", "get link", "dapatkan link", "custom link")
            ):
                return btn

        raise AffiliateLinkUnavailableError(
            "Tombol 'Buat Link' per-produk tidak ditemukan atau tidak aktif pada kartu produk."
        )

    def _wait_for_offer_link_popup(self, page: Any) -> Any:
        """Wait for and return the visible 'Link Penawaran Produk' modal container."""
        popup_selector = (
            '.ant-modal.get-link-modal:visible, '
            '[role="dialog"]:visible, '
            '.ant-modal-content:visible, '
            '.ant-modal:visible, '
            '.shopee-modal:visible, '
            '.eds-modal:visible, '
            '[class*="modal-content" i]:visible, '
            '[class*="popup" i]:visible'
        )
        try:
            modal_loc = page.locator(popup_selector)
            modal_loc.first.wait_for(
                state="visible",
                timeout=min(self.action_timeout_ms, 8000),
            )
            return modal_loc.first
        except PlaywrightTimeoutError as exc:
            raise PopupNotFoundError(
                "Popup 'Link Penawaran Produk' tidak ditemukan atau timeout."
            ) from exc
        except PlaywrightError as exc:
            raise PopupNotFoundError(
                f"Gagal mengakses popup 'Link Penawaran Produk': {exc}"
            ) from exc

    def _extract_verified_link_from_popup(
        self,
        page: Any,
        popup: Any,
        item: CollectedProductItem,
    ) -> str:
        """Inspect popup DOM, wait briefly for async shortlink generation, and validate URL."""
        popup_text = ""
        try:
            popup_text = popup.inner_text(timeout=2000) or ""
        except Exception:
            popup_text = ""

        lowered_popup = popup_text.lower()
        if "link massal" in lowered_popup or "bulk link" in lowered_popup:
            raise UnverifiedLinkAssociationError(
                "Popup terdeteksi sebagai mode Link Massal; asosiasi ke satu produk ditolak."
            )

        # Verify popup product title if explicitly shown inside dialog
        try:
            popup_title_loc = popup.locator(
                '[data-testid*="product-title" i], [class*="product-title" i], [class*="product-name" i]'
            )
            if popup_title_loc.count() > 0:
                shown_title = normalize_title(
                    popup_title_loc.first.inner_text(timeout=1000) or ""
                )
                expected_title = normalize_title(item.product_title)
                if shown_title and expected_title and shown_title != expected_title:
                    if shown_title not in expected_title and expected_title not in shown_title:
                        raise UnverifiedLinkAssociationError(
                            "Judul produk di dalam popup tidak cocok dengan produk yang dipilih."
                        )
        except UnverifiedLinkAssociationError:
            raise
        except Exception:
            pass

        raw_urls: list[str] = []

        # Poll briefly (up to ~5s in real browser, instant in mocks) for async short link generation in textarea/input
        for poll_attempt in range(10):
            raw_urls.clear()
            try:
                fields = popup.locator("input, textarea")
                field_count = min(fields.count(), 10)
                for idx in range(field_count):
                    fld = fields.nth(idx)
                    try:
                        if not fld.is_visible():
                            continue
                        val = fld.input_value(timeout=1000) or fld.get_attribute("value") or ""
                        for match in _URL_EXTRACTION_RE.findall(val):
                            raw_urls.append(match.rstrip(".,;)"))
                    except Exception:
                        continue
            except Exception:
                pass

            if raw_urls:
                break

            if poll_attempt < 9:
                try:
                    if hasattr(page, "wait_for_timeout"):
                        page.wait_for_timeout(400)
                    else:
                        break
                except Exception:
                    break

        # Inspect visible text inside popup if no input/textarea carried the URL
        if not raw_urls:
            try:
                popup_text = popup.inner_text(timeout=1500) or popup_text
            except Exception:
                pass
            if popup_text:
                for match in _URL_EXTRACTION_RE.findall(popup_text):
                    raw_urls.append(match.rstrip(".,;)"))

        if not raw_urls:
            raise AffiliateLinkUnavailableError(
                "Tidak ada short link yang ditampilkan di dalam popup Link Penawaran Produk."
            )

        # Validate & deduplicate normalized candidate links
        validated_by_norm: dict[str, str] = {}
        last_validation_error: InvalidAffiliateLinkError | None = None

        for candidate in raw_urls:
            try:
                valid_url = validate_affiliate_short_link(candidate)
                norm = normalize_url(valid_url)
                if norm not in validated_by_norm:
                    validated_by_norm[norm] = valid_url
            except InvalidAffiliateLinkError as exc:
                last_validation_error = exc

        if not validated_by_norm:
            if last_validation_error is not None:
                raise last_validation_error
            raise InvalidAffiliateLinkError(
                "URL yang ditemukan pada popup bukan link affiliate Shopee yang valid."
            )

        if len(validated_by_norm) > 1:
            raise UnverifiedLinkAssociationError(
                f"Popup menampilkan {len(validated_by_norm)} short link berbeda; "
                "tidak dapat memverifikasi asosiasi ke satu produk."
            )

        chosen_link = next(iter(validated_by_norm.values()))

        # Ensure this link was not already bound to a different product record
        if self.db.is_affiliate_link_assigned_elsewhere(
            chosen_link, current_row_id=item.db_id
        ):
            raise UnverifiedLinkAssociationError(
                "Short link yang ditampilkan sudah terasosiasi dengan produk lain di database."
            )

        return chosen_link

    def _close_popup_safely(self, page: Any, popup: Any) -> None:
        """Close the Link Penawaran Produk popup cleanly so subsequent items start fresh."""
        close_selectors = (
            'button.ant-modal-close:visible',
            'button[aria-label="Close"]:visible',
            '[aria-label="Tutup"]:visible',
            '.ant-modal-close:visible',
            '.shopee-modal__close:visible',
            '.eds-modal__close:visible',
            'button:has-text("Tutup"):visible',
            'button:has-text("Selesai"):visible',
        )
        for sel in close_selectors:
            try:
                loc = popup.locator(sel)
                if loc.count() > 0 and loc.first.is_visible():
                    loc.first.click(timeout=2000)
                    popup.wait_for(state="hidden", timeout=3000)
                    if hasattr(page, "wait_for_timeout"):
                        page.wait_for_timeout(300)
                    return
            except Exception:
                continue

        try:
            page_close = page.locator(", ".join(close_selectors))
            if page_close.count() > 0 and page_close.first.is_visible():
                page_close.first.click(timeout=2000)
                popup.wait_for(state="hidden", timeout=3000)
                if hasattr(page, "wait_for_timeout"):
                    page.wait_for_timeout(300)
                return
        except Exception:
            pass

        try:
            page.keyboard.press("Escape")
            popup.wait_for(state="hidden", timeout=2000)
            if hasattr(page, "wait_for_timeout"):
                page.wait_for_timeout(300)
        except Exception:
            pass

    def collect_link_for_product(
        self,
        page: Any,
        cards_locator: Any,
        item: CollectedProductItem,
    ) -> AffiliateLinkResult:
        """Obtain and verify the affiliate short link for a single reviewed product.

        Raises SessionExpiredError, VerificationGateError, or PlatformRestrictionError
        immediately if security/auth boundaries are hit.
        """
        check_runtime_security_and_restrictions(page, self.session_manager)

        selected_count = self._count_selected_checkboxes(page)
        if selected_count > 0:
            msg = (
                f"Terdeteksi {selected_count} checkbox produk sedang terpilih di halaman. "
                "Pengambilan link otomatis dilewati untuk mencegah asosiasi link massal yang salah."
            )
            self.logger.warning(msg)
            return AffiliateLinkResult(
                success=False,
                short_link="",
                link_status="unverified",
                message=msg,
            )

        popup = None
        try:
            card = self._find_unique_matching_card(cards_locator, item)
            try:
                card.scroll_into_view_if_needed(timeout=4000)
                if hasattr(card, "hover"):
                    card.hover(timeout=2000)
            except Exception:
                pass

            link_btn = self._find_single_card_link_button(card)
            link_btn.click(timeout=self.action_timeout_ms)

            check_runtime_security_and_restrictions(page, self.session_manager)

            popup = self._wait_for_offer_link_popup(page)
            verified_link = self._extract_verified_link_from_popup(page, popup, item)

            self.logger.info(
                f"Affiliate short link berhasil diverifikasi untuk '{item.product_title}'."
            )
            return AffiliateLinkResult(
                success=True,
                short_link=verified_link,
                link_status="verified",
                message="Short link berhasil diperoleh dan diverifikasi.",
            )

        except (SessionExpiredError, VerificationGateError, PlatformRestrictionError):
            raise
        except UnverifiedLinkAssociationError as exc:
            self.logger.warning(f"Asosiasi link ditolak untuk '{item.product_title}': {exc}")
            return AffiliateLinkResult(
                success=False,
                short_link="",
                link_status="unverified",
                message=str(exc),
            )
        except InvalidAffiliateLinkError as exc:
            self.logger.warning(f"Link tidak valid untuk '{item.product_title}': {exc}")
            return AffiliateLinkResult(
                success=False,
                short_link="",
                link_status="invalid",
                message=str(exc),
            )
        except (PopupNotFoundError, AffiliateLinkUnavailableError) as exc:
            self.logger.warning(f"Link otomatis tidak tersedia untuk '{item.product_title}': {exc}")
            return AffiliateLinkResult(
                success=False,
                short_link="",
                link_status="unavailable",
                message=str(exc),
            )
        except Exception as exc:
            self.logger.error(f"Gagal memproses short link untuk '{item.product_title}': {exc}")
            return AffiliateLinkResult(
                success=False,
                short_link="",
                link_status="unavailable",
                message=f"Kendala teknis UI: {exc}",
            )
        finally:
            if popup is not None:
                self._close_popup_safely(page, popup)
