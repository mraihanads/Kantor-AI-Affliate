"""Tests for Stage 3 ScreenshotManager: unique naming, PNG persistence, fallbacks, and errors."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from collector.screenshot_manager import PNG_MAGIC_BYTES, ScreenshotManager
from utils.exceptions import SessionSecurityError
from utils.logger import setup_logger

# Minimal valid 1x1 PNG binary payload for mock Playwright screenshot callbacks
SAMPLE_VALID_PNG = (
    PNG_MAGIC_BYTES
    + b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    + b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _MockCardLocator:
    def __init__(
        self,
        box: dict[str, float] | None = None,
        fail_screenshot: bool = False,
        write_corrupt_bytes: bool = False,
    ) -> None:
        self._box = box if box is not None else {"x": 10, "y": 20, "width": 220, "height": 320}
        self._fail = fail_screenshot
        self._corrupt = write_corrupt_bytes

    def scroll_into_view_if_needed(self, **_kwargs: Any) -> None:
        return None

    def bounding_box(self) -> dict[str, float] | None:
        return self._box

    def screenshot(self, path: str, type: str = "png") -> bytes:
        assert type == "png"
        if self._fail:
            raise RuntimeError("Element detached from DOM")
        payload = b"NOT_A_PNG" if self._corrupt else SAMPLE_VALID_PNG
        Path(path).write_bytes(payload)
        return payload


class _MockPage:
    def __init__(self, fail_clip: bool = False) -> None:
        self._fail_clip = fail_clip
        self.last_clip: dict[str, float] | None = None

    def screenshot(self, path: str, type: str = "png", clip: dict[str, float] | None = None) -> bytes:
        assert type == "png"
        if self._fail_clip:
            raise RuntimeError("Viewport screenshot failed")
        self.last_clip = clip
        Path(path).write_bytes(SAMPLE_VALID_PNG)
        return SAMPLE_VALID_PNG


def _make_manager(tmp_path: Path) -> ScreenshotManager:
    logger = setup_logger(
        tmp_path / "logs" / "shot.log",
        level="INFO",
        logger_name="test_shot_mgr",
        console_output=False,
    )
    session_dir = tmp_path / "session"
    session_dir.mkdir(parents=True, exist_ok=True)
    return ScreenshotManager(
        screenshot_root=tmp_path / "output" / "screenshots",
        logger=logger,
        base_dir=tmp_path,
        session_dir=session_dir,
    )


def test_screenshot_unique_naming_never_overwrites(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    kw_dir = mgr.get_keyword_directory("Jaket Pria")
    assert kw_dir.name == "jaket_pria"

    # Pre-create product_001.png and product_003.png to ensure existing files are never overwritten
    existing_1 = kw_dir / "product_001.png"
    existing_3 = kw_dir / "product_003.png"
    existing_1.write_bytes(b"ORIGINAL_1")
    existing_3.write_bytes(b"ORIGINAL_3")

    res = mgr.capture_product(_MockCardLocator(), _MockPage(), "Jaket Pria")
    assert res.saved is True
    assert res.status == "saved"
    assert res.path == "output/screenshots/jaket_pria/product_004.png"

    # Verify original files were untouched
    assert existing_1.read_bytes() == b"ORIGINAL_1"
    assert existing_3.read_bytes() == b"ORIGINAL_3"
    assert (tmp_path / res.path).read_bytes() == SAMPLE_VALID_PNG


def test_screenshot_fallback_to_viewport_clip(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    failing_card = _MockCardLocator(fail_screenshot=True)
    page = _MockPage(fail_clip=False)

    res = mgr.capture_product(failing_card, page, "Sneakers")
    assert res.saved is True
    assert res.status == "saved"
    assert res.path == "output/screenshots/sneakers/product_001.png"
    assert page.last_clip == {"x": 10.0, "y": 20.0, "width": 220.0, "height": 320.0}


def test_screenshot_errors_and_unsupported_card_do_not_fabricate_files(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)

    # 1. Zero-size bounding box -> unsupported, no file left on disk
    zero_box_card = _MockCardLocator(box={"x": 0, "y": 0, "width": 0, "height": 0})
    res_unsupported = mgr.capture_product(zero_box_card, _MockPage(), "Tas Wanita")
    assert res_unsupported.saved is False
    assert res_unsupported.status == "unsupported"
    assert res_unsupported.path == ""
    assert list(mgr.get_keyword_directory("Tas Wanita").glob("*.png")) == []

    # 2. Both primary and fallback fail -> status='failed', no fabricated file
    both_fail_res = mgr.capture_product(
        _MockCardLocator(fail_screenshot=True),
        _MockPage(fail_clip=True),
        "Parfum Pria",
    )
    assert both_fail_res.saved is False
    assert both_fail_res.status == "failed"
    assert both_fail_res.path == ""
    assert list(mgr.get_keyword_directory("Parfum Pria").glob("*.png")) == []


def test_screenshot_rejects_session_directory_target(tmp_path: Path) -> None:
    logger = setup_logger(
        tmp_path / "logs" / "sec.log",
        level="INFO",
        logger_name="test_shot_sec",
        console_output=False,
    )
    session_dir = tmp_path / "session"
    session_dir.mkdir(parents=True, exist_ok=True)
    bad_mgr = ScreenshotManager(
        screenshot_root=session_dir / "screenshots",
        logger=logger,
        base_dir=tmp_path,
        session_dir=session_dir,
    )
    with pytest.raises(SessionSecurityError):
        bad_mgr.allocate_unique_path("jaket")
