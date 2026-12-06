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
            configure.SEL_CONFIG_BTN = (
                'flow-base-prompt-box button[aria-label*="onfiguraci" i], '
                'flow-base-prompt-box button[aria-label*="etting" i], '
                'flow-base-prompt-box button[aria-label*="onfig" i], '
                'flow-base-prompt-box button[aria-label*="etelan" i], '
                'flow-base-prompt-box button:has(mat-icon:has-text("tune")), '
                'flow-base-prompt-box button:has(mat-icon:has-text("settings")), '
                'flow-base-prompt-box button[aria-haspopup="menu"], '
                'flow-base-prompt-box button[aria-haspopup="dialog"]'
            )
            configure.SEL_MODEL_BTN = (
                'button[aria-label*="familia de modelos" i], '
                'button[aria-label*="model" i]'
            )
            canvas.SEL_ADD_MENU = (
                'button[aria-label*="ingredientes al cuadro" i], '
                'button[aria-label*="Add" i][aria-label*="prompt" i], '
                'button[aria-label*="ingredients" i], '
                'flow-base-prompt-box button:has(mat-icon:has-text("add"))'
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
            prompt.SEL_SUBMIT = (
                'button[aria-label*="niciar generaci" i], '
                'button[aria-label*="Generate" i], '
                'button[aria-label*="Create" i], '
                'flow-base-prompt-box button[type="submit"], '
                'flow-base-prompt-box button:has(mat-icon:has-text("arrow_forward"))'
            )
            download.SEL_HOTBAR_MENU = (
                'flow-tile-container button[aria-label*="opciones" i], '
                'flow-tile-container button[aria-label*="options" i], '
                'flow-tile-container button[aria-label*="more" i], '
                'flow-tile-container button:has(mat-icon:has-text("more_vert"))'
            )
        except Exception:
            pass

    @staticmethod
    async def _minimize_browser_window(page: Any) -> None:
        """Move Chrome off-screen via CDP so it stays invisible while Angular overlays still render."""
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
                            "left": -2400,
                            "top": 50,
                            "width": 1280,
                            "height": 900,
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
        ratio: str = "9:16",
        model: str = "Veo 3.1 - Lite",
        resolution: str = "720p",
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
                    ratio=ratio,
                    model=model,
                    resolution=resolution,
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

                has_frames = bool(
                    (start_frame is not None and Path(start_frame).exists())
                    or (end_frame is not None and Path(end_frame).exists())
                )
                mode = "frames" if has_frames else "text"
                frame_ids: dict[str, str] = {}
                if has_frames:
                    # Switch to ingredients first so the upload button is available
                    await flow.select_video_mode(
                        mode="ingredients",
                        model=model,
                        aspect_ratio=ratio,
                        count=1,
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
                )
                if "start" in frame_ids:
                    await flow.upload_frame(frame_ids["start"], "start")
                if "end" in frame_ids:
                    await flow.upload_frame(frame_ids["end"], "end")

                before = await flow.snapshot_assets()
                if on_progress:
                    on_progress(f"Mengirim prompt ke {model} ({ratio})...")
                await flow.submit_prompt(clean_prompt)

                if on_progress:
                    on_progress("Menunggu Google Flow selesai merender video...")
                fresh = await flow.wait_for_new_assets(
                    before, expected=1, is_video=True, timeout_ms=600_000
                )
                if not fresh:
                    raise GoogleFlowGenerationError(
                        "Google Flow tidak mengembalikan aset video baru."
                    )

                ids = [a["id"] for a in fresh]
                if on_progress:
                    on_progress("Mengunduh hasil video MP4 dari Google Flow...")
                saved_list = await flow.download_assets(
                    ids, str(out_file), resolution=resolution
                )
                if not saved_list:
                    raise GoogleFlowGenerationError(
                        "Gagal mengunduh file video hasil Google Flow."
                    )
                return Path(saved_list[0]).resolve()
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
        ratio: str = "9:16",
        model: str = "Nano Banana 2",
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
                await flow.select_image_mode(aspect_ratio=ratio, count=1, model=model)
                if ref_image is not None and Path(ref_image).exists():
                    if on_progress:
                        on_progress(f"Mengunggah Foto Produk sebagai referensi Storyboard...")
                    await flow.upload_media(str(ref_image))

                before = await flow.snapshot_assets()
                if on_progress:
                    on_progress(f"Membuat gambar Storyboard bersih ({model})...")
                await flow.submit_prompt(clean_prompt)
                fresh = await flow.wait_for_new_assets(
                    before, expected=1, is_video=False, timeout_ms=240_000
                )
                if not fresh:
                    raise GoogleFlowGenerationError(
                        "Google Flow tidak mengembalikan gambar Storyboard baru."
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
