"""Shopee Affiliate Product Collector through authorized Product Offer Web UI."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from browser.session_manager import SessionManager
from collector.affiliate_link_collector import check_runtime_security_and_restrictions
from collector.product_normalizer import (
    CollectedProductItem,
    clean_product_title,
    derive_product_id,
    normalize_keyword_input,
)
from collector.screenshot_manager import ScreenshotManager
from config import AppConfig
from database.db import ProductDatabase, ProductRecord, compute_dedup_keys
from utils.exceptions import (
    CollectorNetworkError,
    CollectorTimeoutError,
    DuplicateProductError,
    PlatformRestrictionError,
    ProductNotFoundError,
    SearchUnavailableError,
    SessionExpiredError,
    VerificationGateError,
)
from utils.validator import validate_product_count

# Candidate search input selectors inspected dynamically in DOM order (matches real Shopee Affiliate AntD SPA)
_SEARCH_INPUT_CANDIDATES = (
    '.custom-search-input input.ant-input',
    '.custom-search-input input',
    'input[placeholder*="Cari" i]',
    'input[placeholder*="Search" i]',
    'input[placeholder*=" produk" i]',
    'input[placeholder*="kata kunci" i]',
    'input[placeholder*="keyword" i]',
    '[role="searchbox"]',
    'input[type="search"]',
    '[class*="search" i] input[type="text"]',
    '[class*="search" i] input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"])',
)

# Candidate search trigger buttons inspected dynamically (clicks explicit 'Cari' button first)
_SEARCH_BUTTON_CANDIDATES = (
    '.custom-search-input .ant-input-group-addon div:has-text("Cari")',
    '.custom-search-input .ant-input-group-addon:has-text("Cari")',
    '.custom-search-input .ant-input-group-addon',
    'button:has-text("Cari")',
    'button:has-text("Search")',
    '[role="button"]:has-text("Cari")',
    '[aria-label*="Cari" i]',
    '[aria-label*="Search" i]',
    '[class*="search-btn" i]',
    '[class*="search" i] button',
)

# Candidate product card container groups inspected dynamically on the Product Offer page
_PRODUCT_CARD_SELECTOR_GROUPS = (
    '.product-offer-item',
    '[data-testid*="product-card" i], [data-testid*="offer-card" i], [data-sqe="item"]',
    '.AffiliateItemCard, .offer-product-card, .product-offer-card, [class*="ProductOfferItem" i], [class*="product-offer-item" i]',
    '[class*="offer-card" i], [class*="product-card" i], .product-card',
    '.ant-table-tbody tr, tbody tr',
    'article:has(img), li:has(img):has(button)',
)

_EMPTY_STATE_TEXT_PATTERNS = (
    "tidak ada produk",
    "produk tidak ditemukan",
    "hasil pencarian tidak ditemukan",
    "tidak ada hasil",
    "tidak menemukan hasil",
    "belum ada produk",
    "no products found",
    "no results found",
    "no data",
)

_UI_ACTION_NOISE = {
    "buat link",
    "buat link massal",
    "get link",
    "salin link",
    "pilih semua",
    "cari",
    "search",
}


@dataclass
class CollectionRunOutcome:
    """Aggregated outcome from searching and collecting product cards before link generation."""

    keyword: str
    target_count: int
    items: list[CollectedProductItem] = field(default_factory=list)
    inspected_count: int = 0
    duplicates_skipped: int = 0
    failed_cards: int = 0
    screenshot_failures: int = 0
    card_selector_used: str = ""


class ProductCollector:
    """Searches and collects product offers from https://affiliate.shopee.co.id/offer/product_offer.

    Operates exclusively on visible, permitted UI elements using the active Stage 2 session.
    Never calls undocumented APIs and never bypasses authentication, CAPTCHA, or OTP controls.
    """

    def __init__(
        self,
        config: AppConfig,
        db: ProductDatabase,
        session_manager: SessionManager,
        screenshot_manager: ScreenshotManager,
        logger: logging.Logger,
    ) -> None:
        self.config = config
        self.db = db
        self.session_manager = session_manager
        self.screenshot_manager = screenshot_manager
        self.logger = logger

    def open_product_offer_page(self, page: Any) -> None:
        """Navigate to the Shopee Affiliate Product Offer page and validate session access."""
        try:
            page.goto(self.config.shopee_affiliate_url, wait_until="domcontentloaded")
        except PlaywrightTimeoutError as exc:
            self.logger.error("Timeout saat membuka halaman Product Offer Shopee Affiliate.")
            raise CollectorTimeoutError(
                "Waktu tunggu habis saat membuka halaman Shopee Affiliate Product Offer."
            ) from exc
        except PlaywrightError as exc:
            self.logger.error("Kesalahan jaringan saat membuka halaman Product Offer.")
            raise CollectorNetworkError(
                "Gagal terhubung ke halaman Shopee Affiliate Product Offer."
            ) from exc

        check_runtime_security_and_restrictions(page, self.session_manager)

    def inspect_and_find_search_input(self, page: Any) -> Any:
        """Wait for SPA hydration and inspect live DOM to locate a visible product search input."""
        max_polls = max(1, min(40, self.config.navigation_timeout_ms // 500))

        for attempt in range(max_polls):
            check_runtime_security_and_restrictions(page, self.session_manager)

            for selector in _SEARCH_INPUT_CANDIDATES:
                try:
                    loc = page.locator(selector)
                    count = min(loc.count(), 8)
                    for idx in range(count):
                        candidate = loc.nth(idx)
                        if candidate.is_visible() and candidate.is_enabled():
                            return candidate
                except Exception:
                    continue

            if attempt + 1 < max_polls:
                try:
                    page.wait_for_timeout(500)
                except Exception:
                    break

        raise SearchUnavailableError(
            "Kolom pencarian produk tidak ditemukan atau tidak diizinkan pada tampilan halaman saat ini."
        )

    def _find_visible_search_button(self, page: Any) -> Any | None:
        """Locate the visible 'Cari' / 'Search' button in the search bar if present."""
        for btn_selector in _SEARCH_BUTTON_CANDIDATES:
            try:
                btn_loc = page.locator(btn_selector)
                count = min(btn_loc.count(), 4)
                for idx in range(count):
                    candidate = btn_loc.nth(idx)
                    if candidate.is_visible():
                        if hasattr(candidate, "is_enabled") and not candidate.is_enabled():
                            continue
                        return candidate
            except Exception:
                continue
        return None

    def _is_loading_spinner_active(self, page: Any) -> bool:
        try:
            return page.locator(".ant-spin-spinning:visible").count() > 0
        except Exception:
            return False

    def _peek_top_card_titles(self, page: Any, limit: int = 5) -> list[str]:
        """Read top visible `.ItemCard__name` titles to track feed updates accurately."""
        titles: list[str] = []
        try:
            loc = page.locator(".product-offer-item .ItemCard__name")
            count = min(loc.count(), limit)
            for idx in range(count):
                el = loc.nth(idx)
                if el.is_visible():
                    txt = clean_product_title(el.inner_text(timeout=800) or "")
                    if txt:
                        titles.append(txt)
        except Exception:
            pass
        return titles

    def _has_empty_state_message(self, page: Any) -> bool:
        try:
            body_text = (page.locator("body").first.inner_text(timeout=1000) or "").lower()
            return any(marker in body_text for marker in _EMPTY_STATE_TEXT_PATTERNS)
        except Exception:
            return False

    def _wait_for_initial_feed_settled(self, page: Any) -> list[str]:
        """Wait for initial recommended Product Offer feed to finish loading before searching.

        Prevents the initial recommendation response from arriving late and overwriting search results.
        """
        for _ in range(14):
            if not self._is_loading_spinner_active(page):
                snapshot = self._peek_top_card_titles(page, limit=5)
                if snapshot:
                    try:
                        page.wait_for_timeout(300)
                    except Exception:
                        pass
                    return self._peek_top_card_titles(page, limit=5)
            try:
                page.wait_for_timeout(400)
            except Exception:
                break
        return self._peek_top_card_titles(page, limit=5)

    @staticmethod
    def _titles_match_keyword_tokens(titles: list[str], keyword: str) -> bool:
        tokens = [tok for tok in keyword.lower().split() if len(tok) >= 3]
        if not tokens:
            tokens = keyword.lower().split()
        joined = " ".join(titles).lower()
        return any(tok in joined for tok in tokens)

    def submit_keyword_search(self, page: Any, keyword: str) -> None:
        """Wait for initial feed, fill keyword, click 'Cari' button, and verify results updated."""
        check_runtime_security_and_restrictions(page, self.session_manager)
        search_input = self.inspect_and_find_search_input(page)

        # 1. Let initial default recommendation feed settle so it cannot overwrite our search
        before_titles = self._wait_for_initial_feed_settled(page)

        # 2. Focus, clear, and fill the search input
        try:
            search_input.click(timeout=self.config.action_timeout_ms)
            search_input.fill("", timeout=self.config.action_timeout_ms)
            search_input.fill(keyword, timeout=self.config.action_timeout_ms)
            try:
                page.wait_for_timeout(200)
            except Exception:
                pass
        except PlaywrightTimeoutError as exc:
            raise CollectorTimeoutError(
                "Timeout saat mengisi kata kunci pada kolom pencarian."
            ) from exc
        except PlaywrightError as exc:
            raise PlatformRestrictionError(
                f"Interaksi input pencarian tidak dapat dilakukan pada halaman: {exc}"
            ) from exc

        # 3. Explicitly click the visible 'Cari' search button first (fallback to Enter if no button)
        search_btn = self._find_visible_search_button(page)
        if search_btn is not None:
            try:
                search_btn.click(timeout=self.config.action_timeout_ms)
                self.logger.info(f"Tombol 'Cari' diklik untuk keyword: '{keyword}'")
            except PlaywrightError:
                search_input.press("Enter", timeout=self.config.action_timeout_ms)
        else:
            try:
                search_input.press("Enter", timeout=self.config.action_timeout_ms)
            except PlaywrightError as exc:
                raise SearchUnavailableError(
                    f"Gagal menjalankan aksi pencarian untuk keyword '{keyword}': {exc}"
                ) from exc

        try:
            page.wait_for_load_state(
                "domcontentloaded", timeout=self.config.navigation_timeout_ms
            )
        except PlaywrightTimeoutError as exc:
            raise CollectorTimeoutError(
                f"Timeout saat menunggu hasil pencarian untuk keyword '{keyword}'."
            ) from exc

        # 4. Wait until loading spinner finishes AND product cards actually update from `before_titles`
        retried_trigger = False
        max_wait_polls = max(6, min(24, self.config.navigation_timeout_ms // 500))

        for poll_idx in range(max_wait_polls):
            try:
                page.wait_for_timeout(500)
            except Exception:
                break

            check_runtime_security_and_restrictions(page, self.session_manager)

            if self._is_loading_spinner_active(page):
                continue

            current_titles = self._peek_top_card_titles(page, limit=5)

            if not current_titles and self._has_empty_state_message(page):
                break

            if before_titles:
                if current_titles and current_titles != before_titles:
                    # Settle briefly so all cards/images in the new search grid finish rendering
                    try:
                        page.wait_for_timeout(500)
                    except Exception:
                        pass
                    break

                # If initial feed still hasn't changed after ~2.5s, re-trigger via Enter + Cari click
                if poll_idx == 4 and not retried_trigger:
                    retried_trigger = True
                    self.logger.info(
                        "Daftar produk belum berubah; mengulang pemicu pencarian (Enter + tombol Cari)..."
                    )
                    try:
                        search_input.click(timeout=3000)
                        search_input.fill(keyword, timeout=3000)
                        search_input.press("Enter", timeout=3000)
                        retry_btn = self._find_visible_search_button(page)
                        if retry_btn is not None:
                            retry_btn.click(timeout=3000)
                    except Exception:
                        pass
            else:
                if poll_idx >= 2:
                    break

        # 5. Consistency guard: never scrape stale initial recommendations if search failed to apply
        final_titles = self._peek_top_card_titles(page, limit=5)
        if (
            before_titles
            and final_titles
            and final_titles == before_titles
            and not self._titles_match_keyword_tokens(final_titles, keyword)
        ):
            raise CollectorTimeoutError(
                f"Hasil pencarian untuk '{keyword}' belum terbarui dari halaman rekomendasi awal. "
                "Silakan ulangi pencarian agar data produk tetap konsisten."
            )

        check_runtime_security_and_restrictions(page, self.session_manager)

    def discover_product_cards_locator(self, page: Any) -> tuple[Any, str]:
        """Inspect rendered DOM (with brief SPA settle wait) to identify visible product offer cards."""
        for attempt in range(8):
            for selector_group in _PRODUCT_CARD_SELECTOR_GROUPS:
                try:
                    loc = page.locator(selector_group)
                    total = loc.count()
                    if total == 0:
                        continue

                    visible_cards = 0
                    sample_limit = min(total, 10)
                    for idx in range(sample_limit):
                        item_loc = loc.nth(idx)
                        if item_loc.is_visible():
                            text = clean_product_title(item_loc.inner_text(timeout=1000) or "")
                            if len(text) >= 3:
                                visible_cards += 1
                    if visible_cards > 0:
                        return loc, selector_group
                except Exception:
                    continue

            if self._has_empty_state_message(page):
                raise ProductNotFoundError(
                    "Hasil pencarian kosong: tidak ditemukan produk yang sesuai."
                )

            if attempt < 7:
                try:
                    page.wait_for_timeout(500)
                except Exception:
                    break

        raise ProductNotFoundError(
            "Tidak ditemukan kartu produk yang dapat diakses pada halaman Product Offer."
        )

    def _extract_product_details_from_card(
        self, card: Any
    ) -> tuple[str, str, str]:
        """Extract (cleaned_title, product_id, source_url) from a visible product card."""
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
            anchors = card.locator("a[href]")
            anchor_count = min(anchors.count(), 6)
            for idx in range(anchor_count):
                href = anchors.nth(idx).get_attribute("href") or ""
                if (
                    "/offer/product_offer/" in href
                    or "-i." in href
                    or "/product/" in href
                    or "shopee.co.id" in href
                ):
                    raw_href = href.strip()
                    if raw_href.startswith("/"):
                        raw_href = f"https://affiliate.shopee.co.id{raw_href}"
                    source_url = raw_href
                    break
        except Exception:
            source_url = ""

        product_id = derive_product_id(explicit_id=explicit_id, source_url=source_url)

        title_selectors = (
            ".ItemCard__name",
            '[class*="ItemCard__name" i]',
            '[data-testid*="title" i]',
            '[class*="product-name" i]',
            '[class*="product-title" i]',
            '[class*="item-name" i]',
            '[class*="offer-name" i]',
            '[class*="title" i]',
            "a[title]",
            "h3, h4, h2",
        )
        for sel in title_selectors:
            try:
                sub = card.locator(sel)
                sub_count = min(sub.count(), 4)
                for idx in range(sub_count):
                    el = sub.nth(idx)
                    raw_candidate = (
                        el.get_attribute("title")
                        or el.inner_text(timeout=1000)
                        or ""
                    )
                    cleaned = clean_product_title(raw_candidate)
                    if (
                        len(cleaned) >= 3
                        and cleaned.lower() not in _UI_ACTION_NOISE
                        and not cleaned.lower().startswith("komisi ")
                    ):
                        return cleaned, product_id, source_url
            except Exception:
                continue

        # Fallback: inspect img[alt] if meaningful
        try:
            imgs = card.locator("img[alt]")
            if imgs.count() > 0:
                alt_text = clean_product_title(imgs.first.get_attribute("alt") or "")
                if len(alt_text) >= 4 and alt_text.lower() not in _UI_ACTION_NOISE:
                    return alt_text, product_id, source_url
        except Exception:
            pass

        return "", product_id, source_url

    def collect(
        self,
        page: Any,
        raw_keyword: str,
        raw_target_count: int | str,
        *,
        should_cancel: Callable[[], bool] | None = None,
        on_product_collected: Callable[[int, int, CollectedProductItem], None] | None = None,
    ) -> CollectionRunOutcome:
        """Execute Stage 3 search, product title extraction, screenshot capture, and DB persistence."""
        keyword = normalize_keyword_input(raw_keyword)
        target_count = validate_product_count(
            raw_target_count, max_limit=self.config.max_products_per_keyword
        )

        self.logger.info(f"Keyword: {keyword} | Target: {target_count}")

        current_url = (getattr(page, "url", "") or "").strip()
        if "affiliate.shopee.co.id/offer/product_offer" not in current_url.lower():
            self.open_product_offer_page(page)
        else:
            check_runtime_security_and_restrictions(page, self.session_manager)

        self.submit_keyword_search(page, keyword)

        outcome = CollectionRunOutcome(keyword=keyword, target_count=target_count)
        seen_batch_keys: set[str] = set()
        processed_card_indices: set[int] = set()

        for scroll_round in range(self.config.max_scroll_attempts):
            if should_cancel is not None and should_cancel():
                self.logger.info("Pengumpulan produk dihentikan secara kooperatif atas permintaan pengguna.")
                break

            check_runtime_security_and_restrictions(page, self.session_manager)
            cards_locator, selector_used = self.discover_product_cards_locator(page)
            outcome.card_selector_used = selector_used

            total_cards = cards_locator.count()
            newly_inspected_in_round = 0

            for idx in range(total_cards):
                if should_cancel is not None and should_cancel():
                    self.logger.info("Pengumpulan produk dihentikan secara kooperatif atas permintaan pengguna.")
                    break
                if len(outcome.items) >= target_count:
                    break
                if idx in processed_card_indices:
                    continue

                processed_card_indices.add(idx)
                newly_inspected_in_round += 1
                outcome.inspected_count += 1

                card = cards_locator.nth(idx)
                try:
                    if not card.is_visible():
                        continue
                except Exception:
                    outcome.failed_cards += 1
                    continue

                title, product_id, source_url = self._extract_product_details_from_card(card)
                if not title:
                    outcome.failed_cards += 1
                    continue

                candidate_keys = compute_dedup_keys(
                    product_title=title,
                    keyword=keyword,
                    source_url=source_url,
                    product_identifier=product_id or None,
                )

                # In-session or database duplicate check before taking screenshot
                if any(k in seen_batch_keys for k in candidate_keys) or self.db.is_duplicate(
                    product_title=title,
                    keyword=keyword,
                    source_url=source_url,
                    product_identifier=product_id or None,
                ):
                    outcome.duplicates_skipped += 1
                    self.logger.info(f"Produk duplikat dilewati: '{title}'")
                    continue

                # Capture individual product card screenshot
                shot_result = self.screenshot_manager.capture_product(
                    card_locator=card,
                    page=page,
                    keyword=keyword,
                )
                if not shot_result.saved:
                    outcome.screenshot_failures += 1

                item = CollectedProductItem(
                    keyword=keyword,
                    product_title=title,
                    product_id=product_id,
                    source_url=source_url,
                    screenshot_path=shot_result.path,
                    screenshot_status=shot_result.status,
                    affiliate_link="",
                    link_status="pending",
                    collection_status="collected",
                )

                # Persist collected product immediately in SQLite
                record = ProductRecord(
                    keyword=item.keyword,
                    product_title=item.product_title,
                    product_id=item.product_id,
                    screenshot_path=item.screenshot_path,
                    affiliate_link="",
                    collected_at=item.collected_at,
                    collection_status="collected",
                    link_status="pending",
                )
                try:
                    row_id = self.db.insert_product(
                        record,
                        source_url=item.source_url,
                        product_identifier=item.product_id or None,
                    )
                    item.db_id = row_id
                    seen_batch_keys.update(candidate_keys)
                    outcome.items.append(item)
                    if on_product_collected is not None:
                        on_product_collected(len(outcome.items), target_count, item)
                except DuplicateProductError:
                    outcome.duplicates_skipped += 1
                    self.logger.info(f"Produk duplikat dilewati saat insert DB: '{title}'")

            if len(outcome.items) >= target_count:
                break

            # Stop scrolling if no new DOM cards appeared in this round
            if newly_inspected_in_round == 0 or scroll_round + 1 >= self.config.max_scroll_attempts:
                break

            try:
                page.mouse.wheel(0, 900)
                page.wait_for_timeout(1000)
            except Exception:
                break

        self.logger.info(f"Products collected: {len(outcome.items)}")
        return outcome
