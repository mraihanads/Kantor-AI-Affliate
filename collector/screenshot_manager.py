"""Individual product card screenshot manager with non-overwriting PNG persistence."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from browser.session_manager import assert_not_session_artifact
from utils.paths import (
    assert_no_reparse_in_path_components,
    is_test_mode,
    validate_runtime_path_safety,
)
from utils.validator import slugify

PNG_MAGIC_BYTES = b"\x89PNG\r\n\x1a\n"
_PRODUCT_FILE_RE = re.compile(r"^product_(\d+)\.png$", re.IGNORECASE)


@dataclass(frozen=True)
class ScreenshotResult:
    """Outcome of capturing a product screenshot."""

    saved: bool
    path: str
    status: str
    error_message: str = ""


class ScreenshotManager:
    """Captures and persists individual PNG product screenshots safely.

    Directory structure:
        output/screenshots/<keyword_slug>/product_001.png

    Fallback policy:
        1. Primary: Playwright element screenshot on the visible product card container.
        2. Fallback: Clipped page viewport screenshot bounded to the product card/image coordinates
           if element-level capture fails due to scroll/container constraints.
        3. Never fabricates images; records status='failed' or 'unsupported' if capture fails.
    """

    def __init__(
        self,
        screenshot_root: Path,
        logger: logging.Logger,
        base_dir: Path | None = None,
        session_dir: Path | None = None,
        *,
        test_mode: bool | None = None,
        allowed_root_dir: Path | None = None,
    ) -> None:
        self.test_mode = is_test_mode(test_mode)
        if self.test_mode and allowed_root_dir is not None:
            assert_no_reparse_in_path_components(
                Path(allowed_root_dir),
                context="allowed_root_dir",
            )
            self.allowed_root_dir: Path | None = Path(allowed_root_dir).resolve()
        else:
            self.allowed_root_dir = (
                Path(allowed_root_dir).resolve() if allowed_root_dir is not None else None
            )
        self.screenshot_root = validate_runtime_path_safety(
            screenshot_root,
            test_mode=self.test_mode,
            allowed_root_dir=self.allowed_root_dir,
            check_existing_tree=self.test_mode,
            context="screenshot_dir",
        )
        self.logger = logger
        self.base_dir = (
            validate_runtime_path_safety(
                base_dir,
                test_mode=self.test_mode,
                allowed_root_dir=self.allowed_root_dir,
                context="base_dir",
            )
            if base_dir is not None
            else self.screenshot_root.parents[1]
        )
        self.session_dir = (
            validate_runtime_path_safety(
                session_dir,
                test_mode=self.test_mode,
                allowed_root_dir=self.allowed_root_dir,
                context="session_dir",
            )
            if session_dir is not None
            else None
        )
        self.screenshot_root.mkdir(parents=True, exist_ok=True)

    def get_keyword_directory(self, keyword: str) -> Path:
        """Return and ensure `output/screenshots/<keyword_slug>/` directory."""
        slug = slugify(keyword)
        raw_target = self.screenshot_root / slug
        if self.test_mode:
            target_dir = validate_runtime_path_safety(
                raw_target,
                test_mode=True,
                allowed_root_dir=self.allowed_root_dir or self.base_dir,
                context="keyword_screenshot_dir",
            )
        else:
            target_dir = raw_target.resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir

    def allocate_unique_path(self, keyword: str) -> Path:
        """Allocate the next unique `product_NNN.png` path without overwriting existing files."""
        kw_dir = self.get_keyword_directory(keyword)
        max_index = 0

        for existing in kw_dir.iterdir():
            if not existing.is_file():
                continue
            match = _PRODUCT_FILE_RE.match(existing.name)
            if match:
                idx = int(match.group(1))
                if idx > max_index:
                    max_index = idx

        next_index = max_index + 1
        while True:
            candidate = kw_dir / f"product_{next_index:03d}.png"
            if not candidate.exists():
                if self.session_dir is not None:
                    assert_not_session_artifact(candidate, self.session_dir)
                return candidate
            next_index += 1

    def format_display_path(self, file_path: Path) -> str:
        """Return clean workspace-relative forward-slash path when inside base_dir."""
        resolved = file_path.resolve()
        try:
            rel = resolved.relative_to(self.base_dir)
            return rel.as_posix()
        except ValueError:
            return resolved.as_posix()

    def _verify_png_file(self, file_path: Path) -> bool:
        """Verify that Playwright wrote a non-empty valid PNG file on disk."""
        if not file_path.exists() or not file_path.is_file():
            return False
        try:
            size = file_path.stat().st_size
            if size <= len(PNG_MAGIC_BYTES):
                return False
            with file_path.open("rb") as handle:
                header = handle.read(len(PNG_MAGIC_BYTES))
            return header == PNG_MAGIC_BYTES
        except OSError:
            return False

    def _cleanup_invalid_file(self, file_path: Path) -> None:
        if file_path.exists():
            try:
                file_path.unlink()
            except OSError:
                pass

    def capture_product(
        self,
        card_locator: Any,
        page: Any,
        keyword: str,
    ) -> ScreenshotResult:
        """Capture an individual product card screenshot or execute documented viewport clip fallback."""
        destination = self.allocate_unique_path(keyword)
        if destination.exists():
            return ScreenshotResult(
                saved=False,
                path="",
                status="failed",
                error_message="Target file screenshot sudah ada; pembatalan demi mencegah overwrite.",
            )

        # Primary: Element-level screenshot of the product card
        try:
            if card_locator is not None:
                try:
                    card_locator.scroll_into_view_if_needed(timeout=5000)
                except Exception:
                    pass

                box = card_locator.bounding_box()
                if box and box.get("width", 0) >= 16 and box.get("height", 0) >= 16:
                    card_locator.screenshot(path=str(destination), type="png")
                    if self._verify_png_file(destination):
                        rel_path = self.format_display_path(destination)
                        self.logger.info(f"Screenshot saved: {rel_path}")
                        return ScreenshotResult(
                            saved=True,
                            path=rel_path,
                            status="saved",
                        )
                    self._cleanup_invalid_file(destination)
        except Exception as primary_exc:
            self._cleanup_invalid_file(destination)
            self.logger.warning(
                f"Element screenshot gagal untuk '{keyword}', mencoba fallback clip viewport: {primary_exc}"
            )

        # Fallback: Clipped viewport screenshot around the card or its primary product image
        try:
            if page is not None and card_locator is not None:
                box = card_locator.bounding_box()
                if box and box.get("width", 0) >= 16 and box.get("height", 0) >= 16:
                    clip_rect = {
                        "x": max(0.0, float(box["x"])),
                        "y": max(0.0, float(box["y"])),
                        "width": float(box["width"]),
                        "height": float(box["height"]),
                    }
                    page.screenshot(path=str(destination), type="png", clip=clip_rect)
                    if self._verify_png_file(destination):
                        rel_path = self.format_display_path(destination)
                        self.logger.info(f"Screenshot saved (viewport clip fallback): {rel_path}")
                        return ScreenshotResult(
                            saved=True,
                            path=rel_path,
                            status="saved",
                        )
                    self._cleanup_invalid_file(destination)
                else:
                    self.logger.warning(
                        "Screenshot individual tidak didukung karena elemen kartu produk tidak memiliki dimensi visual."
                    )
                    return ScreenshotResult(
                        saved=False,
                        path="",
                        status="unsupported",
                        error_message="Elemen kartu produk tidak memiliki bounding box visual yang valid.",
                    )
        except Exception as fallback_exc:
            self._cleanup_invalid_file(destination)
            self.logger.error(f"Gagal mengambil screenshot produk: {fallback_exc}")
            return ScreenshotResult(
                saved=False,
                path="",
                status="failed",
                error_message=str(fallback_exc),
            )

        self._cleanup_invalid_file(destination)
        self.logger.error("Screenshot gagal: locator atau halaman tidak tersedia.")
        return ScreenshotResult(
            saved=False,
            path="",
            status="failed",
            error_message="Locator produk atau objek halaman tidak tersedia.",
        )
