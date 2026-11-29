"""Collector orchestration service wrapping existing Stage 3 & Stage 4 engines for GUI workers."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from browser.session import BrowserSession
from collector.affiliate_link_collector import AffiliateLinkCollector
from collector.product_collector import ProductCollector
from collector.product_normalizer import (
    CollectedProductItem,
    normalize_keyword_input,
    validate_affiliate_short_link,
)
from collector.screenshot_manager import ScreenshotManager
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import sanitize_google_error
from integrations.google_manager import GoogleSyncSummary
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.session_service import SessionService
from utils.exceptions import (
    GoogleIntegrationError,
    InvalidInputError,
    LoginRequiredError,
    ProductNotFoundError,
    SessionExpiredError,
    VerificationGateError,
)
from utils.logger import redact_sensitive_log_text
from utils.validator import validate_product_count


def get_item_selection_key(item: CollectedProductItem) -> str:
    """Return a stable, non-positional identity key for a collected product item."""
    if item.db_id is not None:
        return f"db:{item.db_id}"
    if item.product_id and item.product_id.strip():
        return f"pid:{item.product_id.strip()}"
    if item.source_url and item.source_url.strip():
        return f"url:{item.source_url.strip()}"
    return f"title:{item.keyword.strip().lower()}:{item.product_title.strip().lower()}"


@dataclass(frozen=True)
class ManualLinkPromptPayload:
    """Payload sent to UI when automated short-link extraction fails for a specific product."""

    index: int
    total: int
    product_title: str
    reason_message: str
    db_id: int | None = None
    screenshot_path: str = ""
    link_status: str = "unavailable"


@dataclass
class CollectorCallbacks:
    """Optional event hooks allowing a GUI worker thread to communicate with the UI thread."""

    on_stage_changed: Callable[[str], None] | None = None
    on_item_collected: Callable[[int, int, CollectedProductItem], None] | None = None
    on_review_required: Callable[[list[CollectedProductItem]], None] | None = None
    on_manual_link_required: Callable[[ManualLinkPromptPayload], None] | None = None
    on_item_link_processed: Callable[[int, int, CollectedProductItem], None] | None = None


@dataclass(frozen=True)
class ProductFilterCriteria:
    """Filter, search, and pagination criteria for the Products & History GUI page."""

    search_query: str = ""
    keyword: str = ""
    collection_status: str = ""
    link_status: str = ""
    has_affiliate_link: bool | None = None
    page: int = 1
    page_size: int = 25
    newest_first: bool = True


@dataclass(frozen=True)
class ProductQueryPage:
    """Paginated query result returned to GUI table views without exposing SQLite internals."""

    records: list[ProductRecord]
    total_matching: int
    total_in_db: int
    page: int
    page_size: int
    total_pages: int


@dataclass
class CollectorRunResult:
    """Structured result of a complete CollectorService execution."""

    keyword: str
    target: int
    inspected: int = 0
    collected: int = 0
    selected_for_links: int = 0
    deselected_count: int = 0
    screenshots_saved: int = 0
    links_verified: int = 0
    links_unavailable: int = 0
    duplicates_skipped: int = 0
    failed_items: int = 0
    review_status: str = "Completed"
    items: list[CollectedProductItem] = field(default_factory=list)
    records: list[ProductRecord] = field(default_factory=list)
    google_sync: GoogleSyncSummary | None = None
    google_sync_note: str = ""


class CollectorService:
    """Executes product search, screenshot capture, review gate, link collection, and Google sync.

    Architecture & Threading Rules:
    - Reuses `BrowserSession`, `ProductCollector`, `ScreenshotManager`, `AffiliateLinkCollector`,
      and `GoogleService` without duplicating DOM scraping logic.
    - `run_collection(...)` MUST be called inside a single worker thread so Playwright Sync API
      creates, uses, and closes its `BrowserContext` on that exact same thread.
    - When `callbacks.on_review_required` is supplied, the worker thread keeps `offer_page` open
      and waits on `_review_event` (`threading.Event`) until the UI thread calls
      `submit_review_decision(approved=True/False, selected_keys=...)`.
    """

    def __init__(
        self,
        config_service: ConfigService,
        db: ProductDatabase,
        session_service: SessionService,
        google_service: GoogleService,
        logger: logging.Logger,
        browser_session_cls: type[BrowserSession] = BrowserSession,
    ) -> None:
        self._config_service = config_service
        self._db = db
        self._session_service = session_service
        self._google_service = google_service
        self._logger = logger
        self._browser_session_cls = browser_session_cls

        self._state_lock = threading.Lock()
        self._is_running = False
        self._cancel_requested = False

        self._review_event = threading.Event()
        self._review_approved = False
        self._selected_review_keys: set[str] | None = None

        self._manual_link_event = threading.Event()
        self._manual_link_value: str | None = None

    @property
    def is_running(self) -> bool:
        with self._state_lock:
            return self._is_running

    def request_cancel(self) -> None:
        """Request cooperative cancellation and unblock any waiting review/manual gates."""
        with self._state_lock:
            self._cancel_requested = True
            self._review_approved = False
            self._selected_review_keys = None
            self._manual_link_value = None
        self._review_event.set()
        self._manual_link_event.set()

    def submit_review_decision(
        self,
        approved: bool,
        selected_keys: Iterable[str] | None = None,
    ) -> None:
        """Called by UI thread to approve selected product keys or cancel review.

        Args:
            approved: True to proceed with affiliate link generation, False to reject/cancel.
            selected_keys: Optional iterable of stable product keys (`get_item_selection_key`).
                When `None` and `approved=True`, all collected items are approved (backwards-compatible).
                When empty iterable is passed, `approved` is automatically treated as False.
        """
        normalized_keys: set[str] | None = None
        if selected_keys is not None:
            normalized_keys = {str(k).strip() for k in selected_keys if str(k).strip()}

        effective_approved = bool(approved) and (
            normalized_keys is None or len(normalized_keys) > 0
        )

        with self._state_lock:
            self._review_approved = effective_approved
            self._selected_review_keys = normalized_keys
        self._review_event.set()

    def submit_manual_link_decision(self, manual_short_link: str | None) -> None:
        """Called by UI thread to provide a validated manual short link or `None` to skip."""
        cleaned = (manual_short_link or "").strip()
        if cleaned:
            cleaned = validate_affiliate_short_link(cleaned)
        with self._state_lock:
            self._manual_link_value = cleaned or None
        self._manual_link_event.set()

    def validate_manual_link_candidate(
        self, raw_link: str, current_db_id: int | None = None
    ) -> str:
        """Validate a candidate manual link from UI before unblocking the worker gate."""
        valid = validate_affiliate_short_link(raw_link)
        if self._db.is_affiliate_link_assigned_elsewhere(valid, current_row_id=current_db_id):
            raise InvalidInputError(
                "Short link tersebut sudah terasosiasi dengan produk lain di database."
            )
        return valid

    def list_products(
        self,
        keyword: str | None = None,
        status: str | None = None,
    ) -> list[ProductRecord]:
        """List stored products from SQLite for GUI history/table views."""
        return self._db.list_products(keyword=keyword, status=status)

    def query_products_page(
        self,
        criteria: ProductFilterCriteria | None = None,
    ) -> ProductQueryPage:
        """Execute parameterized search, filter, and pagination for Products & History page."""
        crit = criteria or ProductFilterCriteria()
        page_size = max(1, int(crit.page_size))
        requested_page = max(1, int(crit.page))
        offset = (requested_page - 1) * page_size

        total_in_db = self._db.count_products()
        records, total_matching = self._db.query_products(
            search_query=crit.search_query,
            keyword_filter=crit.keyword,
            collection_status_filter=crit.collection_status,
            link_status_filter=crit.link_status,
            has_affiliate_link=crit.has_affiliate_link,
            newest_first=crit.newest_first,
            limit=page_size,
            offset=offset,
        )

        total_pages = max(1, (total_matching + page_size - 1) // page_size)
        # If current page exceeded total_pages after filter narrowed results, clamp cleanly
        if requested_page > total_pages and total_matching > 0:
            requested_page = total_pages
            offset = (requested_page - 1) * page_size
            records, total_matching = self._db.query_products(
                search_query=crit.search_query,
                keyword_filter=crit.keyword,
                collection_status_filter=crit.collection_status,
                link_status_filter=crit.link_status,
                has_affiliate_link=crit.has_affiliate_link,
                newest_first=crit.newest_first,
                limit=page_size,
                offset=offset,
            )

        return ProductQueryPage(
            records=records,
            total_matching=total_matching,
            total_in_db=total_in_db,
            page=requested_page,
            page_size=page_size,
            total_pages=total_pages,
        )

    def get_product_filter_options(self) -> dict[str, list[str]]:
        """Return actual distinct filter dropdown values from SQLite."""
        return self._db.get_distinct_filter_options()

    def get_product_detail(
        self, product_row_id: int
    ) -> tuple[ProductRecord | None, str]:
        """Fetch a single product record and its stored source URL (if available)."""
        record = self._db.get_product_by_id(int(product_row_id))
        if record is None:
            return None, ""
        source_url = self._db.get_stored_source_url(int(product_row_id))
        return record, source_url

    def has_usable_session(self) -> bool:
        """Whether a usable local Shopee session exists for the active session mode."""
        return self._session_service.has_usable_session()

    @staticmethod
    def validate_stored_affiliate_link(raw_link: str | None) -> str:
        """Verify an affiliate link is a safe, valid HTTPS Shopee URL before copying or opening."""
        return validate_affiliate_short_link(raw_link)

    def resolve_screenshot_path(self, screenshot_path: str) -> Path | None:
        """Resolve stored relative or absolute screenshot path against current user data dir."""
        cleaned = (screenshot_path or "").strip()
        if not cleaned:
            return None
        candidate = Path(cleaned)
        if not candidate.is_absolute():
            candidate = (self._config_service.get_config().base_dir / candidate).resolve()
        else:
            candidate = candidate.resolve()
        return candidate if candidate.exists() else None

    def _is_cancelled(self) -> bool:
        with self._state_lock:
            return self._cancel_requested

    @staticmethod
    def _emit_stage(callbacks: CollectorCallbacks | None, message: str) -> None:
        if callbacks is not None and callbacks.on_stage_changed is not None:
            callbacks.on_stage_changed(message)

    def run_collection(
        self,
        raw_keyword: str,
        raw_target_count: int | str,
        callbacks: CollectorCallbacks | None = None,
        auto_approve_review: bool = False,
        auto_sync_google: bool = True,
    ) -> CollectorRunResult:
        """Run complete collection workflow on the calling thread."""
        with self._state_lock:
            if self._is_running:
                raise RuntimeError("Proses Collector sedang berjalan.")
            self._is_running = True
            self._cancel_requested = False
            self._review_approved = False
            self._selected_review_keys = None
            self._manual_link_value = None
            self._review_event.clear()
            self._manual_link_event.clear()

        try:
            config = self._config_service.get_config()
            keyword = normalize_keyword_input(raw_keyword)
            target_count = validate_product_count(
                raw_target_count,
                max_limit=config.max_products_per_keyword,
            )

            session_mgr = self._session_service.session_manager
            session_mgr.ensure_ready_or_raise()

            result = CollectorRunResult(keyword=keyword, target=target_count)
            self._logger.info("Collector started")
            self._emit_stage(
                callbacks,
                "Membuka sesi browser & memverifikasi akses Shopee Affiliate...",
            )

            screenshot_mgr = ScreenshotManager(
                screenshot_root=config.screenshot_dir,
                logger=self._logger,
                base_dir=config.base_dir,
                session_dir=config.session_dir,
                test_mode=config.test_mode,
                allowed_root_dir=config.base_dir if config.test_mode else None,
            )
            product_collector = ProductCollector(
                config=config,
                db=self._db,
                session_manager=session_mgr,
                screenshot_manager=screenshot_mgr,
                logger=self._logger,
            )
            link_collector = AffiliateLinkCollector(
                session_manager=session_mgr,
                db=self._db,
                logger=self._logger,
                action_timeout_ms=config.action_timeout_ms,
            )

            selected_items: list[CollectedProductItem] = []
            phase1_items: list[CollectedProductItem] = []
            review_approved_committed = False

            def _track_collected_item(
                cur_idx: int, tot_target: int, col_item: CollectedProductItem
            ) -> None:
                phase1_items.append(col_item)
                if callbacks is not None and callbacks.on_item_collected is not None:
                    callbacks.on_item_collected(cur_idx, tot_target, col_item)

            with self._browser_session_cls(config, session_mgr, self._logger) as runtime:
                offer_page = runtime.verify_shopee_offer_access()

                if self._is_cancelled():
                    result.review_status = "Cancelled"
                    return result

                self._emit_stage(
                    callbacks,
                    f"Mencari produk untuk '{keyword}' (target: {target_count})...",
                )
                outcome = product_collector.collect(
                    page=offer_page,
                    raw_keyword=keyword,
                    raw_target_count=target_count,
                    should_cancel=self._is_cancelled,
                    on_product_collected=_track_collected_item,
                )

                result.inspected = outcome.inspected_count
                result.collected = len(outcome.items)
                result.duplicates_skipped = outcome.duplicates_skipped
                result.failed_items = outcome.failed_cards
                result.screenshots_saved = sum(
                    1 for item in outcome.items if item.screenshot_status == "saved"
                )
                result.items = list(outcome.items)

                if self._is_cancelled():
                    result.review_status = "Cancelled"
                    for item in outcome.items:
                        item.collection_status = "cancelled"
                        item.link_status = "cancelled"
                        if item.db_id is not None:
                            self._db.update_product(
                                item.db_id,
                                collection_status="cancelled",
                                link_status="cancelled",
                                drive_status="skipped",
                                sheets_status="skipped",
                            )
                    collected_ids = [it.db_id for it in outcome.items if it.db_id is not None]
                    result.records = self._db.get_products_by_ids(collected_ids)
                    return result

                if not outcome.items:
                    result.review_status = "No New Products"
                    return result

                # Review Gate (pauses worker thread while keeping `offer_page` open on this thread)
                selected_keys_snapshot: set[str] | None = None
                if self._is_cancelled():
                    approved = False
                    was_cancelled_externally = True
                elif auto_approve_review:
                    approved = True
                    was_cancelled_externally = False
                elif callbacks is not None and callbacks.on_review_required is not None:
                    self._review_event.clear()
                    self._emit_stage(
                        callbacks,
                        "Menunggu konfirmasi Product Review dari pengguna...",
                    )
                    # Pass shallow copies so UI inspection cannot mutate engine state
                    review_copies = [
                        CollectedProductItem(**vars(it)) for it in outcome.items
                    ]
                    callbacks.on_review_required(review_copies)
                    self._review_event.wait()
                    with self._state_lock:
                        was_cancelled_externally = self._cancel_requested
                        approved = self._review_approved and not self._cancel_requested
                        selected_keys_snapshot = (
                            set(self._selected_review_keys)
                            if self._selected_review_keys is not None
                            else None
                        )
                else:
                    approved = False
                    was_cancelled_externally = False

                if not approved:
                    result.review_status = (
                        "Cancelled" if was_cancelled_externally else "Cancelled by Admin"
                    )
                    for item in outcome.items:
                        item.collection_status = "cancelled"
                        item.link_status = "cancelled"
                        if item.db_id is not None:
                            self._db.update_product(
                                item.db_id,
                                collection_status="cancelled",
                                link_status="cancelled",
                                drive_status="skipped",
                                sheets_status="skipped",
                            )
                    self._logger.info(
                        "Pembuatan link affiliate dibatalkan pada tahap Product Review."
                    )
                    collected_ids = [it.db_id for it in outcome.items if it.db_id is not None]
                    result.records = self._db.get_products_by_ids(collected_ids)
                    return result

                # Filter strictly to admin-selected products
                for item in outcome.items:
                    key = get_item_selection_key(item)
                    if selected_keys_snapshot is None or key in selected_keys_snapshot:
                        selected_items.append(item)
                    else:
                        item.link_status = "cancelled"
                        item.collection_status = "deselected"
                        result.deselected_count += 1
                        if item.db_id is not None:
                            self._db.update_product(
                                item.db_id,
                                collection_status="deselected",
                                link_status="cancelled",
                                drive_status="skipped",
                                sheets_status="skipped",
                            )

                result.selected_for_links = len(selected_items)
                if not selected_items:
                    result.review_status = "Cancelled by Admin"
                    collected_ids = [it.db_id for it in outcome.items if it.db_id is not None]
                    result.records = self._db.get_products_by_ids(collected_ids)
                    return result

                result.review_status = "Approved"
                review_approved_committed = True
                self._logger.info(
                    f"Product Review disetujui: {len(selected_items)} dipilih, "
                    f"{result.deselected_count} dilewati."
                )

                cards_locator, _ = product_collector.discover_product_cards_locator(offer_page)
                total_selected = len(selected_items)

                for idx, item in enumerate(selected_items, start=1):
                    if self._is_cancelled():
                        result.review_status = "Cancelled"
                        item.collection_status = "cancelled"
                        item.link_status = "cancelled"
                        if item.db_id is not None:
                            self._db.update_product(
                                item.db_id,
                                collection_status="cancelled",
                                link_status="cancelled",
                                drive_status="skipped",
                                sheets_status="skipped",
                            )
                        continue

                    self._emit_stage(
                        callbacks,
                        f"Mengambil short link affiliate ({idx}/{total_selected}): {item.product_title[:45]}...",
                    )
                    link_res = link_collector.collect_link_for_product(
                        page=offer_page,
                        cards_locator=cards_locator,
                        item=item,
                    )

                    if link_res.success and link_res.short_link:
                        item.affiliate_link = link_res.short_link
                        item.link_status = "verified"
                        if item.db_id is not None:
                            self._db.update_product(
                                item.db_id,
                                affiliate_link=link_res.short_link,
                                link_status="verified",
                                collection_status="collected",
                            )
                        result.links_verified += 1
                    else:
                        manual_link: str | None = None
                        if (
                            not self._is_cancelled()
                            and callbacks is not None
                            and callbacks.on_manual_link_required is not None
                        ):
                            self._manual_link_event.clear()
                            with self._state_lock:
                                self._manual_link_value = None
                            callbacks.on_manual_link_required(
                                ManualLinkPromptPayload(
                                    index=idx,
                                    total=total_selected,
                                    product_title=item.product_title,
                                    reason_message=link_res.message,
                                    db_id=item.db_id,
                                    screenshot_path=item.screenshot_path,
                                    link_status=link_res.link_status,
                                )
                            )
                            self._manual_link_event.wait()
                            with self._state_lock:
                                candidate = self._manual_link_value
                            if (
                                not self._is_cancelled()
                                and candidate
                                and not self._db.is_affiliate_link_assigned_elsewhere(
                                    candidate, current_row_id=item.db_id
                                )
                            ):
                                manual_link = candidate

                        if manual_link:
                            item.affiliate_link = manual_link
                            item.link_status = "manual_verified"
                            if item.db_id is not None:
                                self._db.update_product(
                                    item.db_id,
                                    affiliate_link=manual_link,
                                    link_status="manual_verified",
                                    collection_status="collected",
                                )
                            result.links_verified += 1
                        else:
                            was_cancelled_now = self._is_cancelled()
                            item.link_status = (
                                "cancelled" if was_cancelled_now else link_res.link_status
                            )
                            if was_cancelled_now:
                                item.collection_status = "cancelled"
                            if item.db_id is not None:
                                if was_cancelled_now:
                                    self._db.update_product(
                                        item.db_id,
                                        affiliate_link="",
                                        collection_status="cancelled",
                                        link_status="cancelled",
                                        drive_status="skipped",
                                        sheets_status="skipped",
                                    )
                                else:
                                    self._db.update_product(
                                        item.db_id,
                                        affiliate_link="",
                                        link_status=item.link_status,
                                        collection_status="collected",
                                    )
                            result.links_unavailable += 1

                    if callbacks is not None and callbacks.on_item_link_processed is not None:
                        callbacks.on_item_link_processed(idx, total_selected, item)

            # BrowserSession is now closed cleanly; sync ONLY approved/selected items to Google
            selected_ids = [item.db_id for item in selected_items if item.db_id is not None]
            selected_records = self._db.get_products_by_ids(selected_ids)

            if auto_sync_google and not self._is_cancelled() and selected_records:
                ready_for_google, not_ready_reason = self._google_service.is_ready_for_sync()
                if ready_for_google:
                    self._emit_stage(
                        callbacks,
                        "Mengunggah screenshot ke Google Drive & mencatat ke Google Sheets...",
                    )
                    try:
                        sync_summary = self._google_service.sync_products(
                            selected_records,
                            is_retry=False,
                        )
                        result.google_sync = sync_summary
                    except GoogleIntegrationError as exc:
                        safe_err = sanitize_google_error(exc)
                        self._logger.error(f"Sinkronisasi Google mengalami kendala: {safe_err}")
                        result.google_sync_note = f"Pending / Retry Available ({safe_err})"
                else:
                    result.google_sync_note = f"Pending ({not_ready_reason})"

            if self._is_cancelled():
                result.review_status = "Cancelled"

            result.records = self._db.get_products_by_ids(selected_ids)
            self._emit_stage(callbacks, "Proses selesai.")
            return result
        except Exception as exc:
            # Reconcile in-flight SQLite records so aborted runs never leave
            # unreviewed items in sync queues or stuck `link_status='pending'`.
            if not review_approved_committed:
                for it in phase1_items:
                    if it.db_id is not None:
                        try:
                            self._db.update_product(
                                it.db_id,
                                affiliate_link="",
                                collection_status="cancelled",
                                link_status="cancelled",
                                drive_status="skipped",
                                sheets_status="skipped",
                            )
                        except Exception:
                            pass
            else:
                cancelled_now = self._is_cancelled()
                for it in selected_items:
                    if it.db_id is not None and it.link_status == "pending":
                        try:
                            if cancelled_now:
                                self._db.update_product(
                                    it.db_id,
                                    affiliate_link="",
                                    collection_status="cancelled",
                                    link_status="cancelled",
                                    drive_status="skipped",
                                    sheets_status="skipped",
                                )
                            else:
                                self._db.update_product(
                                    it.db_id,
                                    affiliate_link="",
                                    link_status="unavailable",
                                    collection_status="collected",
                                )
                        except Exception:
                            pass

            safe_exc = redact_sensitive_log_text(exc)
            if isinstance(exc, VerificationGateError):
                self._logger.error(
                    f"Collector dihentikan tanpa bypass (proteksi verifikasi/CAPTCHA/OTP): {safe_exc}"
                )
            elif isinstance(exc, (LoginRequiredError, SessionExpiredError)):
                self._logger.error(
                    f"Collector dihentikan karena sesi autentikasi tidak valid/kedaluwarsa: {safe_exc}"
                )
            elif isinstance(exc, ProductNotFoundError):
                self._logger.warning(f"Hasil pencarian kosong: {safe_exc}")
            else:
                self._logger.error(
                    f"Collector berhenti karena kendala operasional: {safe_exc}"
                )
            raise
        finally:
            with self._state_lock:
                self._is_running = False
