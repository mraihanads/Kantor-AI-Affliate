"""Managed Playwright Chromium runtime session for Collector workflow execution."""

from __future__ import annotations

import logging
from types import TracebackType

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from browser.session_manager import (
    SessionManager,
    _describe_playwright_launch_error,
    _summarize_playwright_error,
    apply_secure_permissions,
    build_chromium_launch_kwargs,
)
from config import AppConfig
from utils.exceptions import (
    CollectorNetworkError,
    CollectorTimeoutError,
    SessionExpiredError,
    VerificationGateError,
)


class BrowserSession:
    """Context manager providing an authenticated Playwright BrowserContext for Collector tasks.

    Automatically uses either the dedicated application browser profile (`profile`)
    or the local Playwright storage state (`storage_state`), resolves bundled Chromium
    or locally installed Chrome/Edge channel automatically, enforces configured timeouts,
    and aborts cleanly if authentication is expired or blocked by verification gates.
    """

    def __init__(
        self,
        config: AppConfig,
        session_manager: SessionManager,
        logger: logging.Logger,
    ) -> None:
        self.config = config
        self.session_manager = session_manager
        self.logger = logger
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None

    @property
    def context(self) -> BrowserContext:
        if self._context is None:
            raise RuntimeError(
                "BrowserSession belum diinisialisasi. Gunakan blok 'with BrowserSession(...)'."
            )
        return self._context

    def __enter__(self) -> "BrowserSession":
        self.session_manager.ensure_ready_or_raise()
        active_mode = self.session_manager.get_active_mode()
        self.logger.info(
            f"Mempersiapkan sesi browser Playwright (mode: {active_mode}, headless: {self.config.headless})"
        )

        try:
            self._playwright = sync_playwright().start()
            if active_mode == "profile":
                apply_secure_permissions(self.config.browser_profile_dir)
                launch_kwargs = build_chromium_launch_kwargs(
                    self._playwright,
                    preferred_channel=self.config.browser_channel,
                    logger=self.logger,
                    user_data_dir=str(self.config.browser_profile_dir),
                    headless=self.config.headless,
                    viewport={"width": 1366, "height": 820},
                )
                self._context = self._playwright.chromium.launch_persistent_context(
                    **launch_kwargs
                )
            else:
                apply_secure_permissions(self.config.storage_state_path)
                launch_kwargs = build_chromium_launch_kwargs(
                    self._playwright,
                    preferred_channel=self.config.browser_channel,
                    logger=self.logger,
                    headless=self.config.headless,
                )
                self._browser = self._playwright.chromium.launch(**launch_kwargs)
                self._context = self._browser.new_context(
                    storage_state=str(self.config.storage_state_path),
                    viewport={"width": 1366, "height": 820},
                )

            self._context.set_default_navigation_timeout(
                self.config.navigation_timeout_ms
            )
            self._context.set_default_timeout(self.config.action_timeout_ms)
            return self
        except Exception as exc:
            self._cleanup()
            if isinstance(exc, (SessionExpiredError, VerificationGateError)):
                raise
            reason = _summarize_playwright_error(exc)
            friendly_msg = _describe_playwright_launch_error(exc)
            self.logger.error(f"Gagal memulai sesi browser Chromium [{reason}]: {friendly_msg}")
            raise CollectorNetworkError(friendly_msg) from exc

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._cleanup()

    def _cleanup(self) -> None:
        if self._context is not None:
            try:
                self._context.close()
            except PlaywrightError:
                pass
            self._context = None

        if self._browser is not None:
            try:
                self._browser.close()
            except PlaywrightError:
                pass
            self._browser = None

        if self._playwright is not None:
            try:
                self._playwright.stop()
            except PlaywrightError:
                pass
            self._playwright = None

    def new_page(self) -> Page:
        """Return an existing blank page or open a new tab in the active context."""
        if self.context.pages and self.context.pages[0].url == "about:blank":
            return self.context.pages[0]
        return self.context.new_page()

    def verify_shopee_offer_access(self, page: Page | None = None) -> Page:
        """Navigate to Shopee Affiliate Product Offer URL and verify valid authentication.

        Stops immediately without bypassing if login is expired or verification is triggered.
        """
        target_page = page or self.new_page()
        try:
            target_page.goto(
                self.config.shopee_affiliate_url, wait_until="domcontentloaded"
            )
        except PlaywrightTimeoutError as exc:
            self.logger.error("Timeout saat mengakses halaman Shopee Affiliate Product Offer.")
            raise CollectorTimeoutError(
                "Timeout saat membuka halaman Shopee Affiliate."
            ) from exc
        except PlaywrightError as exc:
            self.logger.error("Kesalahan jaringan saat mengakses Shopee Affiliate.")
            raise CollectorNetworkError(
                "Gagal mengakses halaman Shopee Affiliate."
            ) from exc

        check = self.session_manager.check_page_authentication(target_page)
        if check.verification_blocked:
            self.logger.error("Proses dihentikan: verifikasi keamanan / CAPTCHA / OTP diperlukan.")
            raise VerificationGateError(check.message)
        if not check.authenticated:
            self.logger.error("Proses dihentikan: sesi Shopee Affiliate kedaluwarsa. Autentikasi diperlukan.")
            raise SessionExpiredError(check.message)

        self.logger.info("Autentikasi Shopee Affiliate terverifikasi aktif.")
        return target_page

    def verify_google_access(self, url: str, service_label: str, page: Page | None = None) -> Page:
        """Navigate to Google Sheets or Drive URL and confirm session is not redirected to login."""
        target_page = page or self.context.new_page()
        try:
            target_page.goto(url, wait_until="domcontentloaded")
        except PlaywrightTimeoutError as exc:
            self.logger.error(f"Timeout saat mengakses {service_label}.")
            raise CollectorTimeoutError(f"Timeout saat membuka {service_label}.") from exc
        except PlaywrightError as exc:
            self.logger.error(f"Kesalahan jaringan saat mengakses {service_label}.")
            raise CollectorNetworkError(f"Gagal mengakses {service_label}.") from exc

        check = self.session_manager.check_page_authentication(target_page)
        if check.verification_blocked:
            self.logger.error(f"Proses dihentikan: verifikasi akun diperlukan pada {service_label}.")
            raise VerificationGateError(check.message)
        if not check.authenticated:
            self.logger.error(f"Proses dihentikan: sesi {service_label} kedaluwarsa. Autentikasi diperlukan.")
            raise SessionExpiredError(
                f"Sesi {service_label} kedaluwarsa atau belum memiliki akses login. Autentikasi diperlukan."
            )

        self.logger.info(f"Autentikasi {service_label} terverifikasi aktif.")
        return target_page
