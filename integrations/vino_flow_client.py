"""Google Flow automation client for Agent Vino powered by google-flow-skill."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from utils.exceptions import GoogleIntegrationError, LoginRequiredError


class GoogleFlowSessionError(LoginRequiredError):
    """Raised when Google Flow Chrome session is missing or expired."""


class GoogleFlowGenerationError(GoogleIntegrationError):
    """Raised when Google Flow video generation or download fails."""


@dataclass(frozen=True)
class FlowSessionInfo:
    """Status summary of the persistent Google Flow Chrome profile."""

    profile_dir: Path
    session_saved: bool
    message: str


@dataclass(frozen=True)
class FlowVideoResult:
    """Result of a single Google Flow video clip generation."""

    output_path: Path
    prompt: str
    model: str
    ratio: str


class VinoFlowClient:
    """Manages persistent Google Flow login, credit checks, and Veo video generation."""

    FLOW_URL = "https://flow.google.com"
    FLOW_LOGIN_URL = (
        "https://accounts.google.com/v3/signin/identifier"
        "?continue=https://flow.google.com/&flowName=GlifWebSignIn&flowEntry=ServiceLogin"
    )
    _AUTH_MARKER = ".flow_auth_verified"

    def __init__(
        self,
        session_root: Path,
        *,
        logger: logging.Logger | None = None,
        headless: bool = False,
        login_fn: Callable[[Callable[[str], None] | None], bool] | None = None,
        credits_fn: Callable[[], int | None] | None = None,
        generate_clip_fn: Callable[..., Path] | None = None,
        generate_image_fn: Callable[..., Path] | None = None,
    ) -> None:
        self.session_root = Path(session_root).resolve()
        self.flow_home = self.session_root / "flow_home"
        self.profile_dir = self.session_root / "flow_profile"
        self.logger = logger or logging.getLogger(__name__)
        self.headless = headless
        self._login_fn = login_fn
        self._credits_fn = credits_fn
        self._generate_clip_fn = generate_clip_fn
        self._generate_image_fn = generate_image_fn

    def _configure_env(self) -> None:
        """Point google-flow-skill to the app's persistent session directory."""
        self.flow_home.mkdir(parents=True, exist_ok=True)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        os.environ["FLOW_HOME"] = str(self.flow_home)
        os.environ["FLOW_CHROME_PROFILE"] = str(self.profile_dir)
        os.environ["FLOW_HEADLESS"] = "true" if self.headless else "false"

    @staticmethod
    def _patch_flow_selectors() -> None:
        """Extend google-flow-skill's Spanish-only selectors to also support English & Indonesian UI."""
        try:
            from flow_provider import canvas, configure, download, project, prompt

            project.SEL_NEW_PROJECT = (
                'button:has-text("New project"), '
                'button:has-text("Proyek baru"), '
                'button:has-text("Proyecto nuevo"), '
                'button:has-text("Try it now"), '
                'button[aria-label*="New project" i], '
                'button[aria-label*="royecto nuevo" i]'
            )
            configure.IMAGE_MODELS = ["Nano Banana Pro", "Nano Banana 2.1", "Nano Banana 2", "Nano Banana 2 Lite"]
            configure.SEL_MODEL_IMG = {m: m for m in configure.IMAGE_MODELS}
            configure.VIDEO_MODELS = [
                "Omni 1.2 Flash",
                "Omni 1.1 Flash",
                "Veo 3.1 - Quality",
                "Veo 3.1 - Fast",
                "Veo 3.1 - Lite",
            ]
            configure.SEL_MODEL_VID = {m: m for m in configure.VIDEO_MODELS}

            _orig_select_model = configure._select_model

            async def _patched_select_model(page: Any, model: str) -> None:
                try:
                    await _orig_select_model(page, model)
                except RuntimeError:
                    if "omni" in model.lower():
                        alt = "Omni 1.1 Flash" if "1.2" in model else "Omni 1.2 Flash"
                        await _orig_select_model(page, alt)
                    else:
                        raise

            configure._select_model = _patched_select_model

            async def _patcheable_click_option(page: Any, option: tuple[str, str], label: str) -> None:
                icon, text = option
                # Close any lingering model-picker menu without closing the main settings panel
                if await page.locator('[role="menuitem"]').count() > 0:
                    await page.keyboard.press("Escape")
                    await page.wait_for_timeout(300)

                if label == "aspect ratio":
                    # Check if aspect ratio is already selected on a dropdown button (e.g. "9:16\narrow_drop_down")
                    ratio_dd = page.locator(
                        'div.cdk-overlay-container button:has-text("arrow_drop_down")'
                    )
                    for idx in range(await ratio_dd.count()):
                        btn = ratio_dd.nth(idx)
                        btn_txt = (await btn.inner_text()).strip()
                        if ":" in btn_txt:
                            if text in btn_txt:
                                return
                            await btn.click(force=True)
                            await page.wait_for_timeout(600)
                            for opt_sel in (
                                f'[role="menuitem"]:has-text("{text}")',
                                f'[role="option"]:has-text("{text}")',
                                f'div.cdk-overlay-container button:has-text("{text}")',
                            ):
                                opt = page.locator(opt_sel)
                                if await opt.count() > 0 and await opt.first.is_visible():
                                    await opt.first.click(force=True)
                                    await page.wait_for_timeout(500)
                                    return
                            break

                extra_terms: list[str] = [icon, text]
                if text == "9:16":
                    extra_terms.extend(["Portrait", "Vertical", "9:16"])
                elif text == "16:9":
                    extra_terms.extend(["Landscape", "Horizontal", "16:9"])
                for term in extra_terms:
                    for sel in (
                        f'[role="radio"]:has-text("{term}")',
                        f'div.cdk-overlay-container button:has-text("{term}")',
                        f'button:has-text("{term}")',
                    ):
                        loc = page.locator(sel)
                        cnt = await loc.count()
                        for idx in range(cnt):
                            item = loc.nth(idx)
                            try:
                                if await item.is_visible():
                                    await item.click(force=True)
                                    await page.wait_for_timeout(500)
                                    return
                            except Exception:
                                continue
                overlay_btns = await page.evaluate(
                    """() => [...document.querySelectorAll('div.cdk-overlay-container [role="radio"], div.cdk-overlay-container button')]
                        .map(e => (e.innerText || '').trim()).filter(Boolean)"""
                )
                raise RuntimeError(
                    f"Opsi {label} ('{icon}'/'{text}') tidak ditemukan. Isi panel: {overlay_btns}"
                )

            configure._click_option = _patcheable_click_option

            configure.SEL_CONFIG_BTN = (
                'flow-base-prompt-box button[aria-label*="Settings trigger" i], '
                'flow-base-prompt-box button[aria-label*="onfiguraci" i], '
                'flow-base-prompt-box button:has-text("Video"), '
                'flow-base-prompt-box button:has-text("Image"), '
                'flow-base-prompt-box button:has-text("Imagen")'
            )
            configure.SEL_MODEL_BTN = (
                'button[aria-label*="familia de modelos" i], '
                'button[aria-label*="model" i]'
            )
            canvas.SEL_ADD_MENU = (
                'button[aria-label*="Add ingredients to the prompt box" i], '
                'button[aria-label*="ingredientes al cuadro" i], '
                'flow-base-prompt-box button:has(mat-icon:has-text("add"))'
            )
            canvas.SEL_UPLOAD = (
                'div.cdk-overlay-container button:has-text("Upload image"), '
                'div.cdk-overlay-container button:has-text("Upload media"), '
                'div.cdk-overlay-container button:has-text("Upload file"), '
                'div.cdk-overlay-container button:has-text("Cargar contenido multimedia"), '
                'div.cdk-overlay-container button:has(mat-icon:text-is("upload"))'
            )
            canvas.SEL_SLOT_START = (
                f'{canvas.SEL_FRAME_BAR} button:has-text("Start"), '
                f'{canvas.SEL_FRAME_BAR} button:has-text("Iniciar"), '
                f'{canvas.SEL_FRAME_BAR} button:has-text("Mulai")'
            )
            canvas.SEL_SLOT_END = (
                f'{canvas.SEL_FRAME_BAR} button:has-text("End"), '
                f'{canvas.SEL_FRAME_BAR} button:has-text("Finalizar"), '
                f'{canvas.SEL_FRAME_BAR} button:has-text("Akhir")'
            )
            canvas.SEL_FRAME_DIALOG = (
                '[role="dialog"]:has(input[aria-label*="Search" i]), '
                '[role="dialog"]:has(input[aria-label*="Cari" i]), '
                '[role="dialog"]:has(input[aria-label*="Buscar" i]), '
                '[role="dialog"]:has(img)'
            )
            prompt.SEL_SUBMIT = (
                'button[aria-label*="Start generation" i], '
                'button[aria-label*="niciar generaci" i], '
                'flow-base-prompt-box button:has(mat-icon:has-text("arrow_forward"))'
            )
            download.SEL_HOTBAR_MENU = (
                'flow-tile-container button[aria-label*="opciones" i], '
                'flow-tile-container button[aria-label*="options" i], '
                'flow-tile-container button[aria-label*="more" i], '
                'flow-tile-container button:has(mat-icon:has-text("more_vert"))'
            )

            async def _patched_open_tile_menu(page: Any, asset_id: str) -> None:
                from flow_provider.browser import close_overlays

                await close_overlays(page)
                tile = page.locator(download._tile_for(asset_id))
                if await tile.count() == 0 and "/video/" in asset_id:
                    tile = page.locator("flow-tile-container:has(flow-video-tile)")
                if await tile.count() == 0:
                    # Fallback to newest tile on canvas if Angular refreshed the signed URL
                    tile = page.locator(download.SEL_TILE)
                if await tile.count() == 0:
                    raise RuntimeError("Could not find that result on Flow's canvas.")
                try:
                    await tile.first.scroll_into_view_if_needed(timeout=8000)
                except Exception:
                    pass
                box = await tile.first.bounding_box()
                if box:
                    await page.mouse.move(
                        box["x"] + box["width"] / 2,
                        box["y"] + box["height"] / 2,
                    )
                try:
                    await tile.first.hover(force=True, timeout=8000)
                except Exception:
                    pass
                await page.wait_for_timeout(1200)

                menu_sel = (
                    'button[aria-label*="opciones" i], '
                    'button[aria-label*="options" i], '
                    'button[aria-label*="more" i], '
                    'button:has(mat-icon:has-text("more_vert"))'
                )
                menu = tile.first.locator(menu_sel)
                if await menu.count() == 0:
                    menu = page.locator(download.SEL_HOTBAR_MENU)
                if await menu.count() == 0:
                    try:
                        await tile.first.click(button="right", force=True, timeout=8000)
                        await page.wait_for_timeout(1000)
                        if await page.locator(download.SEL_DL_ITEM).count() > 0:
                            return
                    except Exception:
                        pass
                if await menu.count() == 0:
                    raise RuntimeError("The result's options menu never appeared on hover.")
                await menu.first.click(force=True, timeout=8000)
                await page.wait_for_timeout(1200)

            download._open_tile_menu = _patched_open_tile_menu

            async def _patched_find_resolution(page: Any, resolution: str) -> Any:
                order = [resolution] + [
                    r for r in ("720p", "1080p", "1K", "2K", "360p", "Original")
                    if r != resolution
                ]
                for res in order:
                    loc = page.locator(f'[role="menuitem"]:has-text("{res}")')
                    for i in range(await loc.count()):
                        item = loc.nth(i)
                        try:
                            if not await item.is_visible() or not await item.is_enabled():
                                continue
                            disabled_attr = await item.get_attribute("disabled")
                            aria_disabled = await item.get_attribute("aria-disabled")
                            if disabled_attr is not None or aria_disabled == "true":
                                continue
                            text = await item.inner_text()
                            if "Upgrade" in text:
                                continue
                            if "GIF" in text and resolution != "270p":
                                continue
                            return item
                        except Exception:
                            continue
                return None

            download._find_resolution = _patched_find_resolution

            async def _patched_download_asset(
                asset_id: str, output_path: str, resolution: str = "720p"
            ) -> str:
                import shutil
                from flow_provider.browser import close_overlays, get_page

                page = await get_page()
                await download._open_tile_menu(page, asset_id)

                dl = page.locator(download.SEL_DL_ITEM)
                if await dl.count() == 0:
                    await page.keyboard.press("Escape")
                    raise RuntimeError("The result's menu has no download option.")

                dest = Path(output_path).resolve()
                dest.parent.mkdir(parents=True, exist_ok=True)

                # First hover/click Download to see if a resolution submenu opens (don't wrap in 180s wait yet)
                await dl.first.hover(force=True)
                await page.wait_for_timeout(800)
                target = await _patched_find_resolution(page, resolution)
                if target is not None:
                    async with page.expect_download(timeout=60_000) as info:
                        await target.click(force=True)
                else:
                    async with page.expect_download(timeout=60_000) as info:
                        await dl.first.click(force=True)
                        await page.wait_for_timeout(1200)
                        target2 = await _patched_find_resolution(page, resolution)
                        if target2 is not None:
                            await target2.click(force=True)

                download_obj = await info.value
                tmp_path = await download_obj.path()
                if tmp_path is None:
                    reason = await download_obj.failure()
                    raise RuntimeError(f"The download failed: {reason}")
                shutil.copyfile(tmp_path, dest)
                await close_overlays(page)
                return str(dest)

            download.download_asset = _patched_download_asset
        except Exception:
            pass

    @staticmethod
    async def _dismiss_cookie_banner(page: Any) -> None:
        """Dismiss Google's bottom cookie consent bar if it covers flow-base-prompt-box."""
        for sel in (
            'button:has-text("Agree")',
            'button:has-text("No thanks")',
            'button:has-text("Setuju")',
            'button:has-text("Acepto")',
        ):
            try:
                btn = page.locator(sel)
                if await btn.count() > 0 and await btn.first.is_visible():
                    await btn.first.click()
                    await page.wait_for_timeout(600)
                    return
            except Exception:
                pass

    @staticmethod
    async def _minimize_browser_window(page: Any) -> None:
        """Keep Chrome visible with a clean 1280x740 window so the bottom prompt bar is never clipped."""
        try:
            await page.set_viewport_size({"width": 1280, "height": 720})
        except Exception:
            pass
        try:
            cdp = await page.context.new_cdp_session(page)
            win = await cdp.send("Browser.getWindowForTarget")
            win_id = win.get("windowId")
            if win_id is not None:
                await cdp.send(
                    "Browser.setWindowBounds",
                    {
                        "windowId": win_id,
                        "bounds": {
                            "left": 40,
                            "top": 30,
                            "width": 1280,
                            "height": 740,
                            "windowState": "normal",
                        },
                    },
                )
            await cdp.detach()
        except Exception:
            pass

    def has_saved_session(self) -> bool:
        """Return True only if a verified persistent Google Flow Chrome profile exists."""
        if not self.profile_dir.exists():
            return False
        if (self.profile_dir / self._AUTH_MARKER).exists():
            return True
        default_dir = self.profile_dir / "Default"
        if default_dir.exists() and (default_dir / "Preferences").exists() and not any(
            self.profile_dir.glob(".flow_unverified*")
        ):
            return True
        return False

    def _mark_verified(self) -> None:
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        (self.profile_dir / self._AUTH_MARKER).write_text("ok", encoding="utf-8")

    def get_session_info(self) -> FlowSessionInfo:
        saved = self.has_saved_session()
        msg = (
            "Sesi Google Flow tersimpan (siap dipakai tanpa login ulang)."
            if saved
            else "Belum login Google Flow. Klik 'Login Google Flow' sekali saja."
        )
        return FlowSessionInfo(
            profile_dir=self.profile_dir,
            session_saved=saved,
            message=msg,
        )

    def clear_session(self) -> None:
        """Delete saved Google Flow Chrome profile and cached API session."""
        api_cache = self.profile_dir.parent / "api_session.json"
        if api_cache.exists():
            api_cache.unlink(missing_ok=True)
        if self.profile_dir.exists():
            shutil.rmtree(self.profile_dir, ignore_errors=True)

    def login_interactive(
        self,
        *,
        timeout_seconds: int = 240,
        on_progress: Callable[[str], None] | None = None,
    ) -> bool:
        """Open Chrome to flow.google.com and persist the Google session once signed in."""
        if self._login_fn is not None:
            return self._login_fn(on_progress)

        self._configure_env()

        async def _run_login() -> bool:
            from playwright.async_api import async_playwright

            if on_progress:
                on_progress("Membuka Chrome untuk login Google Flow...")
            async with async_playwright() as p:
                ctx = await p.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    headless=False,
                    channel="chrome",
                    args=["--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1280, "height": 900},
                )
                try:
                    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                    await page.goto(self.FLOW_LOGIN_URL, wait_until="domcontentloaded")
                    polls = max(1, timeout_seconds // 3)
                    logged = False
                    for idx in range(polls):
                        try:
                            await page.wait_for_timeout(3000)
                        except Exception:
                            if on_progress:
                                on_progress("Browser ditutup sebelum login Google Flow selesai.")
                            return False
                        url = page.url or ""
                        ready = False
                        try:
                            ready = (
                                await page.locator(
                                    'button:has-text("New project"), '
                                    'button:has-text("Proyecto nuevo"), '
                                    'button:has-text("Proyek baru"), '
                                    "flow-user-tier-chip"
                                ).count()
                                > 0
                            )
                        except Exception:
                            ready = False
                        if ready and "accounts.google" not in url and "/about" not in url:
                            logged = True
                            self._mark_verified()
                            unverified = self.profile_dir / ".flow_unverified"
                            unverified.unlink(missing_ok=True)
                            if on_progress:
                                on_progress("Login Google Flow terdeteksi! Menyimpan sesi...")
                            await page.wait_for_timeout(3000)
                            break
                        if idx % 5 == 0 and on_progress:
                            on_progress("Menunggu login Google di browser Chrome...")
                    if not logged:
                        (self.profile_dir / ".flow_unverified").write_text("pending", encoding="utf-8")
                    return logged
                finally:
                    try:
                        await ctx.close()
                    except Exception:
                        pass

        return asyncio.run(_run_login())

    def run_unified_google_login(
        self,
        oauth_runner: Callable[[Callable[[str], None]], Any],
        *,
        flow_check_seconds: int = 180,
        on_progress: Callable[[str], None] | None = None,
    ) -> tuple[Any, bool]:
        """Run Google OAuth (Drive/Sheets) and Google Flow session capture in ONE Chrome window."""
        self._configure_env()

        async def _run_unified() -> tuple[Any, bool]:
            from playwright.async_api import async_playwright

            loop = asyncio.get_running_loop()
            url_queue: asyncio.Queue[str] = asyncio.Queue()

            def _url_opener(url: str) -> None:
                loop.call_soon_threadsafe(url_queue.put_nowait, url)

            async with async_playwright() as p:
                ctx = await p.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    headless=False,
                    channel="chrome",
                    args=["--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1280, "height": 900},
                )
                try:
                    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                    oauth_task = asyncio.create_task(
                        asyncio.to_thread(oauth_runner, _url_opener)
                    )
                    while not oauth_task.done():
                        try:
                            auth_url = await asyncio.wait_for(url_queue.get(), timeout=0.5)
                            if auth_url:
                                if on_progress:
                                    on_progress("Membuka login Google (Drive, Sheets & Flow)...")
                                await page.goto(auth_url, wait_until="domcontentloaded")
                        except asyncio.TimeoutError:
                            continue

                    oauth_result = await oauth_task
                    flow_saved = False
                    if getattr(oauth_result, "authenticated", False):
                        try:
                            if on_progress:
                                on_progress("Memeriksa & menyimpan sesi Google Flow...")
                            await page.goto(self.FLOW_URL, wait_until="domcontentloaded")
                            await page.wait_for_timeout(3000)
                            if "/about" in (page.url or ""):
                                await page.goto(self.FLOW_LOGIN_URL, wait_until="domcontentloaded")

                            polls = max(1, flow_check_seconds // 3)
                            for _ in range(polls):
                                try:
                                    await page.wait_for_timeout(3000)
                                except Exception:
                                    break
                                cur_url = page.url or ""
                                if "/about" in cur_url:
                                    await page.goto(self.FLOW_LOGIN_URL, wait_until="domcontentloaded")
                                    continue
                                ready = (
                                    await page.locator(
                                        'button:has-text("New project"), '
                                        'button:has-text("Proyecto nuevo"), '
                                        'button:has-text("Proyek baru"), '
                                        "flow-user-tier-chip"
                                    ).count()
                                    > 0
                                )
                                if ready and "accounts.google" not in cur_url and "/about" not in cur_url:
                                    flow_saved = True
                                    self._mark_verified()
                                    (self.profile_dir / ".flow_unverified").unlink(missing_ok=True)
                                    await page.wait_for_timeout(2000)
                                    break
                        except Exception as exc:  # noqa: BLE001
                            self.logger.warning(f"Capture sesi Flow setelah OAuth dilewati: {exc}")
                    if not flow_saved:
                        (self.profile_dir / ".flow_unverified").write_text("pending", encoding="utf-8")
                    return oauth_result, flow_saved
                finally:
                    try:
                        await ctx.close()
                    except Exception:
                        pass

        return asyncio.run(_run_unified())

    def check_credits(self) -> int | None:
        """Read remaining Google Flow credits using the saved Chrome session."""
        if self._credits_fn is not None:
            return self._credits_fn()
        if not self.has_saved_session():
            raise GoogleFlowSessionError(
                "Sesi Google Flow belum ada. Silakan login Google Flow terlebih dahulu."
            )
        self._configure_env()

        async def _run_credits() -> int | None:
            import re
            import flow_provider as flow

            await flow.startup()
            try:
                page = await flow.get_page()
                await self._minimize_browser_window(page)
                await page.goto(self.FLOW_URL, wait_until="domcontentloaded")

                # Wait until Angular finishes "Loading..." and project button / tier chip appears (up to 20s)
                for _ in range(20):
                    await page.wait_for_timeout(1000)
                    still_loading = False
                    try:
                        still_loading = await page.locator('text="Loading..."').count() > 0
                    except Exception:
                        pass
                    has_workspace = (
                        await page.locator(
                            'flow-user-tier-chip, button:has-text("New project"), '
                            'button:has-text("Proyek baru"), button:has-text("Proyecto nuevo")'
                        ).count()
                        > 0
                    )
                    if has_workspace and not still_loading:
                        break

                # Click profile / tier chip (`div.header-user-button` is Flow's Angular wrapper around the avatar)
                profile_sel = (
                    'div.header-user-button, flow-user-tier-chip, '
                    '[aria-label*="Account details"], [aria-label*="Google Account"], '
                    '[aria-label*="Akun Google"], [aria-label*="Detail akun"], '
                    '[aria-label*="Detalles de la cuenta"]'
                )
                chip = page.locator(profile_sel)
                clicked = False
                if await chip.count() > 0:
                    await chip.first.click(force=True)
                    clicked = True
                else:
                    # Fallback: click the rightmost avatar icon in the top bar (y < 90px)
                    clicked = await page.evaluate(
                        """() => {
                            const cands = [...document.querySelectorAll('a, button, [role="button"]')];
                            let best = null;
                            let bestRight = -1;
                            for (const el of cands) {
                                const r = el.getBoundingClientRect();
                                if (r.width < 22 || r.height < 22 || r.width > 120) continue;
                                if (r.top < 0 || r.bottom > 95) continue;
                                const label = (el.getAttribute('aria-label') || '').toLowerCase();
                                if (label.includes('help') || label.includes('bantuan') || label.includes('apps')) continue;
                                if (r.right > bestRight) {
                                    bestRight = r.right;
                                    best = el;
                                }
                            }
                            if (best) {
                                best.click();
                                return true;
                            }
                            return false;
                        }"""
                    )

                if clicked:
                    # Poll up to 6s for the credit menu text to finish loading
                    for _ in range(12):
                        await page.wait_for_timeout(500)
                        dialog_text = await page.evaluate(
                            """() => {
                                const dlg = document.querySelector('div[role="dialog"], div.cdk-overlay-container');
                                return dlg ? (dlg.innerText || '') : '';
                            }"""
                        )
                        if dialog_text:
                            m = re.search(
                                r"(\d[\d,\.]*)\s*(?:google\s+flow\s+|ai\s+)?(?:kredit|cr[eé]ditos?|credits?)|"
                                r"(?:google\s+flow\s+|ai\s+)?(?:kredit|cr[eé]ditos?|credits?)\s*[:\-]?\s*(\d[\d,\.]*)",
                                dialog_text,
                                re.IGNORECASE | re.MULTILINE,
                            )
                            if m:
                                num_str = (m.group(1) or m.group(2) or "").replace(",", "").replace(".", "")
                                if num_str.isdigit():
                                    return int(num_str)

                        texts = await page.evaluate(
                            """() => {
                                const out = [];
                                for (const e of document.querySelectorAll('*')) {
                                    const t = (e.innerText || '').trim();
                                    if (!t || t.length > 140) continue;
                                    if (/kredit|cr[eé]dito|credit/i.test(t) && e.children.length <= 4) out.push(t);
                                }
                                return [...new Set(out)];
                            }"""
                        )
                        for t in texts:
                            m = re.search(
                                r"(\d[\d,\.]*)\s*(?:google\s+flow\s+|ai\s+)?(?:kredit|cr[eé]ditos?|credits?)|"
                                r"(?:google\s+flow\s+|ai\s+)?(?:kredit|cr[eé]ditos?|credits?)\s*[:\-]?\s*(\d[\d,\.]*)",
                                t,
                                re.IGNORECASE,
                            )
                            if m:
                                num_str = (m.group(1) or m.group(2) or "").replace(",", "").replace(".", "")
                                if num_str.isdigit():
                                    return int(num_str)

                return await flow.read_credits()
            finally:
                await flow.shutdown()

        return asyncio.run(_run_credits())

    def generate_video_clip(
        self,
        *,
        prompt: str,
        output_path: Path,
        start_frame: Path | None = None,
        end_frame: Path | None = None,
        refs: list[Path] | None = None,
        ratio: str = "9:16",
        model: str = "Veo 3.1 - Lite",
        resolution: str = "720p",
        duration: int | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> FlowVideoResult:
        """Generate a single video clip in Google Flow and download it to `output_path`."""
        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            raise GoogleFlowGenerationError("Prompt video Google Flow tidak boleh kosong.")

        out_file = Path(output_path).resolve()
        out_file.parent.mkdir(parents=True, exist_ok=True)

        if self._generate_clip_fn is not None:
            saved = Path(
                self._generate_clip_fn(
                    prompt=clean_prompt,
                    output_path=out_file,
                    start_frame=start_frame,
                    end_frame=end_frame,
                    refs=refs,
                    ratio=ratio,
                    model=model,
                    resolution=resolution,
                    duration=duration,
                    on_progress=on_progress,
                )
            )
            return FlowVideoResult(
                output_path=saved,
                prompt=clean_prompt,
                model=model,
                ratio=ratio,
            )

        if not self.has_saved_session():
            raise GoogleFlowSessionError(
                "Sesi Google Flow belum ada. Silakan klik 'Login Google Flow' terlebih dahulu."
            )

        self._configure_env()

        async def _run_generate() -> Path:
            import flow_provider as flow

            self._patch_flow_selectors()
            if on_progress:
                on_progress("Membuka Google Flow dengan sesi tersimpan...")
            await flow.startup()
            try:
                page = await flow.get_page()
                await self._minimize_browser_window(page)
                await page.goto(self.FLOW_URL, wait_until="domcontentloaded")
                # Wait until Angular finishes "Loading..." (up to 20s)
                for _ in range(20):
                    await page.wait_for_timeout(1000)
                    if "accounts.google" in (page.url or ""):
                        raise GoogleFlowSessionError(
                            "Sesi Google Flow kedaluwarsa. Silakan login ulang Google via menu Google."
                        )
                    still_loading = await page.locator('text="Loading..."').count() > 0
                    if not still_loading:
                        break

                if on_progress:
                    on_progress("Membuat proyek baru di Google Flow...")
                await flow.create_project()
                await self._dismiss_cookie_banner(page)

                has_frames = bool(
                    (start_frame is not None and Path(start_frame).exists())
                    or (end_frame is not None and Path(end_frame).exists())
                )
                valid_refs = [Path(r) for r in (refs or []) if Path(r).exists()]
                if has_frames:
                    mode = "frames"
                elif valid_refs:
                    mode = "ingredients"
                else:
                    mode = "text"

                frame_ids: dict[str, str] = {}
                if mode == "frames":
                    # Switch to ingredients first so the upload button is available
                    await flow.select_video_mode(
                        mode="ingredients",
                        model=model,
                        aspect_ratio=ratio,
                        count=1,
                        duration=duration,
                    )
                    if start_frame is not None and Path(start_frame).exists():
                        if on_progress:
                            on_progress(f"Mengunggah frame awal: {Path(start_frame).name}...")
                        frame_ids["start"] = await flow.upload_media(str(start_frame))
                    if end_frame is not None and Path(end_frame).exists():
                        frame_ids["end"] = await flow.upload_media(str(end_frame))

                await flow.select_video_mode(
                    mode=mode,
                    model=model,
                    aspect_ratio=ratio,
                    count=1,
                    duration=duration,
                )
                if mode == "frames":
                    if "start" in frame_ids:
                        await flow.upload_frame(frame_ids["start"], "start")
                    if "end" in frame_ids:
                        await flow.upload_frame(frame_ids["end"], "end")
                elif mode == "ingredients":
                    for ref_path in valid_refs:
                        if on_progress:
                            on_progress(f"Mengunggah Storyboard referensi: {ref_path.name}...")
                        await flow.upload_media(str(ref_path))

                before = await flow.snapshot_assets()
                if on_progress:
                    on_progress(f"Mengirim prompt ke {model} ({ratio})...")
                await flow.submit_prompt(clean_prompt)
                await page.wait_for_timeout(4000)
                # Verify generation actually started (tile rendering > 0 or new asset appeared); if not, retry Start generation once
                prog = await page.evaluate(
                    "() => ({running: [...document.querySelectorAll('flow-tile-container')].filter(t => (t.innerText||'').includes('%')).length, total: document.querySelectorAll('flow-tile-container').length})"
                )
                if prog.get("running", 0) == 0 and prog.get("total", 0) <= len(before):
                    submit_btn = page.locator(
                        'button[aria-label*="Start generation" i], flow-base-prompt-box button:has(mat-icon:has-text("arrow_forward"))'
                    )
                    if await submit_btn.count() > 0 and await submit_btn.first.is_visible():
                        await submit_btn.first.click(force=True)
                        await page.wait_for_timeout(3000)

                if on_progress:
                    on_progress("Menunggu Google Flow selesai merender video...")
                fresh = await flow.wait_for_new_assets(
                    before, expected=1, is_video=True, timeout_ms=600_000
                )
                video_assets = [
                    a for a in (fresh or [])
                    if a.get("kind") == "video" or "/video/" in str(a.get("id", ""))
                ]
                if not video_assets:
                    raise GoogleFlowGenerationError(
                        "Google Flow tidak mengembalikan aset video baru."
                    )

                ids = [a["id"] for a in video_assets]
                if on_progress:
                    on_progress("Mengunduh hasil video MP4 dari Google Flow...")
                saved_list = await flow.download_assets(
                    ids, str(out_file), resolution=resolution
                )
                if not saved_list:
                    raise GoogleFlowGenerationError(
                        "Gagal mengunduh file video hasil Google Flow."
                    )
                saved_file = Path(saved_list[0]).resolve()
                head = saved_file.read_bytes()[:12]
                if head.startswith(b"\xff\xd8\xff") or head.startswith(b"\x89PNG"):
                    raise GoogleFlowGenerationError(
                        "File yang terunduh ternyata gambar (bukan video MP4)."
                    )
                return saved_file
            finally:
                await flow.shutdown()

        try:
            saved_path = asyncio.run(_run_generate())
        except (GoogleFlowSessionError, GoogleFlowGenerationError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise GoogleFlowGenerationError(
                f"Gagal generate video di Google Flow: {exc}"
            ) from exc

        return FlowVideoResult(
            output_path=saved_path,
            prompt=clean_prompt,
            model=model,
            ratio=ratio,
        )

    def generate_storyboard_image(
        self,
        *,
        prompt: str,
        output_path: Path,
        ref_image: Path | None = None,
        ratio: str = "16:9",
        model: str = "Nano Banana 2 Lite",
        resolution: str = "1K",
        on_progress: Callable[[str], None] | None = None,
    ) -> Path:
        """Generate a clean Storyboard image via Google Flow (Nano Banana 2, 0 credits)."""
        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            raise GoogleFlowGenerationError("Prompt storyboard Google Flow tidak boleh kosong.")

        out_file = Path(output_path).resolve()
        out_file.parent.mkdir(parents=True, exist_ok=True)

        if self._generate_image_fn is not None:
            return Path(
                self._generate_image_fn(
                    prompt=clean_prompt,
                    output_path=out_file,
                    ref_image=ref_image,
                    ratio=ratio,
                    model=model,
                    resolution=resolution,
                    on_progress=on_progress,
                )
            ).resolve()

        if not self.has_saved_session():
            raise GoogleFlowSessionError(
                "Sesi Google Flow belum ada. Silakan login Google terlebih dahulu."
            )

        self._configure_env()

        async def _run_image() -> Path:
            import flow_provider as flow

            self._patch_flow_selectors()
            if on_progress:
                on_progress("Membuka Google Flow (Nano Banana 2, 0 kredit) untuk Storyboard...")
            await flow.startup()
            try:
                page = await flow.get_page()
                await self._minimize_browser_window(page)
                await page.goto(self.FLOW_URL, wait_until="domcontentloaded")
                for _ in range(20):
                    await page.wait_for_timeout(1000)
                    if "accounts.google" in (page.url or ""):
                        raise GoogleFlowSessionError(
                            "Sesi Google Flow kedaluwarsa. Silakan login ulang Google."
                        )
                    if await page.locator('text="Loading..."').count() == 0:
                        break

                await flow.create_project()
                await self._dismiss_cookie_banner(page)
                try:
                    await flow.select_image_mode(aspect_ratio=ratio, count=1, model=model)
                except Exception as cfg_exc:
                    btns = await page.evaluate(
                        """() => [...document.querySelectorAll('flow-base-prompt-box button')].map(b => ({
                            text: (b.innerText || '').trim(),
                            aria: b.getAttribute('aria-label') || ''
                        }))"""
                    )
                    raise GoogleFlowGenerationError(
                        f"{cfg_exc} | PromptBox buttons: {btns}"
                    ) from cfg_exc
                exclude_ids: set[str] = {a["id"] for a in await flow.snapshot_assets()}
                min_expected_total = len(exclude_ids) + 1
                if ref_image is not None and Path(ref_image).exists():
                    if on_progress:
                        on_progress("Mengunggah Foto Produk sebagai referensi Storyboard...")
                    uploaded_id = await flow.upload_media(str(ref_image))
                    if uploaded_id:
                        exclude_ids.add(uploaded_id)
                    after_upload = await flow.snapshot_assets()
                    for a in after_upload:
                        exclude_ids.add(a["id"])
                    min_expected_total = max(min_expected_total, len(after_upload) + 1)

                before = await flow.snapshot_assets()
                if on_progress:
                    on_progress(f"Membuat gambar Storyboard bersih ({model})...")
                await flow.submit_prompt(clean_prompt)
                await page.wait_for_timeout(4000)
                prog = await page.evaluate(
                    "() => ({running: [...document.querySelectorAll('flow-tile-container')].filter(t => (t.innerText||'').includes('%')).length, total: document.querySelectorAll('flow-tile-container').length})"
                )
                if prog.get("running", 0) == 0 and prog.get("total", 0) < min_expected_total:
                    submit_btn = page.locator(
                        'button[aria-label*="Start generation" i], flow-base-prompt-box button:has(mat-icon:has-text("arrow_forward"))'
                    )
                    if await submit_btn.count() > 0 and await submit_btn.first.is_visible():
                        await submit_btn.first.click(force=True)
                        await page.wait_for_timeout(3000)

                # Wait specifically for a newly generated image (never return the uploaded reference image)
                fresh: list[dict[str, Any]] = []
                for _ in range(120):
                    current = await flow.snapshot_assets()
                    candidates = [
                        a for a in current
                        if a.get("id") not in exclude_ids and a.get("ready")
                    ]
                    if candidates and len(current) >= min_expected_total:
                        fresh = candidates[:1]
                        break
                    await page.wait_for_timeout(2000)
                if not fresh:
                    raise GoogleFlowGenerationError(
                        "Google Flow tidak mengembalikan gambar Storyboard baru (hanya foto referensi)."
                    )
                ids = [a["id"] for a in fresh]
                saved_list = await flow.download_assets(
                    ids, str(out_file), resolution=resolution
                )
                if not saved_list:
                    raise GoogleFlowGenerationError(
                        "Gagal mengunduh gambar Storyboard dari Google Flow."
                    )
                return Path(saved_list[0]).resolve()
            finally:
                await flow.shutdown()

        try:
            return asyncio.run(_run_image())
        except (GoogleFlowSessionError, GoogleFlowGenerationError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise GoogleFlowGenerationError(
                f"Gagal membuat gambar Storyboard di Google Flow: {exc}"
            ) from exc
