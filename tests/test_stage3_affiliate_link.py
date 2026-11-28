"""Tests for Stage 3 AffiliateLinkCollector: URL validation, popup checks, and 1-to-1 association."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from browser.session_manager import SessionManager
from collector.affiliate_link_collector import AffiliateLinkCollector
from collector.product_normalizer import (
    CollectedProductItem,
    validate_affiliate_short_link,
)
from config import AppConfig
from database.db import ProductDatabase, ProductRecord
from utils.exceptions import (
    InvalidAffiliateLinkError,
    SessionExpiredError,
    VerificationGateError,
)
from utils.logger import setup_logger


class _FakeElement:
    def __init__(
        self,
        *,
        text: str = "",
        attrs: dict[str, str] | None = None,
        input_val: str = "",
        visible: bool = True,
        enabled: bool = True,
        children: dict[str, list["_FakeElement"]] | None = None,
        on_click: Any = None,
        wait_for_timeout_error: bool = False,
    ) -> None:
        self._text = text
        self._attrs = attrs or {}
        self._input_val = input_val
        self._visible = visible
        self._enabled = enabled
        self._children = children or {}
        self._on_click = on_click
        self._wait_timeout = wait_for_timeout_error
        self.clicked = False

    def is_visible(self) -> bool:
        return self._visible

    def is_enabled(self) -> bool:
        return self._enabled

    def inner_text(self, **_kwargs: Any) -> str:
        return self._text

    def input_value(self, **_kwargs: Any) -> str:
        return self._input_val

    def get_attribute(self, name: str) -> str | None:
        return self._attrs.get(name)

    def scroll_into_view_if_needed(self, **_kwargs: Any) -> None:
        return None

    def click(self, **_kwargs: Any) -> None:
        self.clicked = True
        if self._on_click is not None:
            self._on_click()

    def wait_for(self, state: str = "visible", **_kwargs: Any) -> None:
        if self._wait_timeout:
            raise PlaywrightTimeoutError("Timed out waiting for popup")
        if state == "hidden":
            self._visible = False

    def locator(self, selector: str) -> "_FakeLocatorList":
        for key, items in self._children.items():
            if key in selector or selector in key:
                return _FakeLocatorList(items)
        return _FakeLocatorList([])


class _FakeLocatorList:
    def __init__(self, elements: list[_FakeElement]) -> None:
        self._elements = elements

    def count(self) -> int:
        return len(self._elements)

    def nth(self, idx: int) -> _FakeElement:
        return self._elements[idx]

    @property
    def first(self) -> _FakeElement:
        if not self._elements:
            return _FakeElement(visible=False, wait_for_timeout_error=True)
        return self._elements[0]


class _FakeKeyboard:
    def press(self, _key: str) -> None:
        return None


class _FakeOfferPage:
    def __init__(
        self,
        url: str = "https://affiliate.shopee.co.id/offer/product_offer",
        checked_checkboxes: int = 0,
        popup_element: _FakeElement | None = None,
        has_captcha: bool = False,
    ) -> None:
        self.url = url
        self._checked_checkboxes = checked_checkboxes
        self._popup = popup_element
        self._has_captcha = has_captcha
        self.keyboard = _FakeKeyboard()

    def locator(self, selector: str) -> _FakeLocatorList:
        lower = selector.lower()
        if "input[type=\"password\"]" in lower:
            return _FakeLocatorList([])
        if "captcha" in lower:
            return _FakeLocatorList([_FakeElement()] if self._has_captcha else [])
        if "checkbox" in lower and "checked" in lower:
            return _FakeLocatorList([_FakeElement() for _ in range(self._checked_checkboxes)])
        if "dialog" in lower or "modal" in lower:
            if self._popup is not None:
                return _FakeLocatorList([self._popup])
            return _FakeLocatorList([])
        if selector == "body":
            return _FakeLocatorList([_FakeElement(text="Product Offer Page")])
        return _FakeLocatorList([])


def _build_collector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[AffiliateLinkCollector, ProductDatabase]:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "collector.db"))
    monkeypatch.setenv("SESSION_DIR", str(tmp_path / "session"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "logs" / "aff.log"))
    cfg = AppConfig.from_env(base_dir=tmp_path)
    cfg.validate()
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_aff", console_output=False)
    db = ProductDatabase(cfg.db_path)
    mgr = SessionManager(cfg, logger)
    return AffiliateLinkCollector(mgr, db, logger, action_timeout_ms=3000), db


def _make_card(title: str, item_id: str = "1001", include_bulk_btn: bool = False) -> _FakeElement:
    buttons = [_FakeElement(text="Buat Link")]
    if include_bulk_btn:
        buttons.insert(0, _FakeElement(text="Buat Link Massal"))

    return _FakeElement(
        text=title,
        attrs={"data-item-id": item_id},
        children={
            '[class*="product-title" i]': [_FakeElement(text=title)],
            "a[href]": [_FakeElement(attrs={"href": f"https://shopee.co.id/item-i.99.{item_id}"})],
            "button": buttons,
        },
    )


def test_affiliate_url_validation_rules() -> None:
    # Allowed official Shopee Affiliate short-link domains with valid single-segment code
    for valid_link in (
        "https://s.shopee.co.id/7f9AbCdEfG",
        "https://s.shopee.co.id/7f9AbCdEfG/",
        "https://s.shopee.co.id/7f9AbCdEfG?share_channel_code=1",
        "https://shope.ee/8zXyWvUtS",
        "https://shp.ee/9aBcDeFg",
        "https://id.shp.ee/4kLmNoPq",
    ):
        assert validate_affiliate_short_link(valid_link) == valid_link

    # Must strictly reject: plain product URLs, affiliate portal URLs, disallowed hosts,
    # host-only / multi-segment / reserved / malformed URLs
    for bad_link in (
        "",
        "   ",
        # Plain Shopee marketplace product URLs (R-01)
        "https://shopee.co.id/Sepatu-Pria-Sneakers-i.123456.7890123",
        "https://shopee.co.id/product/123456/7890123",
        "https://www.shopee.co.id/Tas-Wanita-i.999.8888",
        "https://mall.shopee.co.id/Jaket-Pria-i.111.2222",
        "https://shopee.co.id/abcd1234",
        # Shopee Affiliate portal URLs (R-01)
        "https://affiliate.shopee.co.id/offer/product_offer",
        "https://affiliate.shopee.co.id/offer/product_offer/7890123",
        "https://affiliate.shopee.co.id/offer/custom_link",
        "https://affiliate.shopee.co.id/7f9AbCdEfG",
        # Disallowed hosts & subdomain spoofing
        "https://bit.ly/3xyzAbCd",
        "https://evil.shp.ee/7f9AbCdEfG",
        "https://fake.shopee.co.id/7f9AbCdEfG",
        "https://s.shopee.co.id.evil.example/7f9AbCdEfG",
        "https://evil.com@s.shopee.co.id/7f9AbCdEfG",
        # Allowed host with non-shortlink / multi-segment / reserved / product paths
        "https://s.shopee.co.id/",
        "https://s.shopee.co.id/ab",
        "https://s.shopee.co.id/offer",
        "https://s.shopee.co.id/login",
        "https://s.shopee.co.id/product/123456/7890123",
        "https://s.shopee.co.id/offer/product_offer/7890123",
        "https://s.shopee.co.id/Item-i.123.456",
        "https://s.shopee.co.id/seg1/seg2",
        "https://s.shopee.co.id/----",
        # Malformed / non-HTTPS / custom port / whitespace / backslash
        "http://s.shopee.co.id/7f9AbCdEfG",
        "ftp://s.shopee.co.id/7f9AbCdEfG",
        "https://s.shopee.co.id:8443/7f9AbCdEfG",
        "https://s.shopee.co.id:notaport/7f9AbCdEfG",
        "https://s.shopee.co.id/bad space",
        "https://s.shopee.co.id/bad\\slash",
        "s.shopee.co.id/7f9AbCdEfG",
    ):
        with pytest.raises(InvalidAffiliateLinkError, match="."):
            validate_affiliate_short_link(bad_link)


def test_r01_regression_invalid_links_never_become_verified_or_manual_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ensure plain product & portal URLs are rejected in automated popup, manual dialog, and service layer."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from gui.dialogs.manual_affiliate_link_dialog import ManualAffiliateLinkDialog
    from services.collector_service import CollectorService, ManualLinkPromptPayload
    from services.config_service import ConfigService
    from services.google_service import GoogleService
    from services.session_service import SessionService

    aff_collector, db = _build_collector(tmp_path, monkeypatch)
    row_id = db.insert_product(
        ProductRecord(keyword="sepatu", product_title="Sepatu Uji R01", product_id="shopee:12:345")
    )
    item = CollectedProductItem(
        keyword="sepatu",
        product_title="Sepatu Uji R01",
        product_id="shopee:12:345",
        db_id=row_id,
    )
    cards_loc = _FakeLocatorList([_make_card("Sepatu Uji R01", item_id="345")])

    # 1. Automated popup containing plain product URL or affiliate portal URL MUST fail with 'invalid' (never 'verified')
    for non_short_url in (
        "https://shopee.co.id/Sepatu-Uji-R01-i.12.345",
        "https://shopee.co.id/product/12/345",
        "https://affiliate.shopee.co.id/offer/product_offer/345",
    ):
        popup_bad = _FakeElement(
            text=f"Link Penawaran Produk {non_short_url}",
            children={
                '[class*="product-title" i]': [_FakeElement(text="Sepatu Uji R01")],
                "input, textarea": [_FakeElement(input_val=non_short_url)],
            },
        )
        res = aff_collector.collect_link_for_product(
            _FakeOfferPage(popup_element=popup_bad), cards_loc, item
        )
        assert res.success is False
        assert res.short_link == ""
        assert res.link_status == "invalid"
        assert res.link_status not in {"verified", "manual_verified"}

    # 2. Even a valid short-link URL passing validator is NOT marked 'verified' if popup association is ambiguous
    mismatch_title_popup = _FakeElement(
        text="Link Penawaran Produk",
        children={
            '[class*="product-title" i]': [_FakeElement(text="Produk Lain Sama Sekali Berbeda")],
            "input, textarea": [_FakeElement(input_val="https://s.shopee.co.id/7f9AbCdEfG")],
        },
    )
    res_mismatch = aff_collector.collect_link_for_product(
        _FakeOfferPage(popup_element=mismatch_title_popup), cards_loc, item
    )
    assert res_mismatch.success is False
    assert res_mismatch.short_link == ""
    assert res_mismatch.link_status == "unverified"

    # 3. ManualAffiliateLinkDialog & CollectorService reject plain product & portal URLs (never 'manual_verified')
    app = QApplication.instance() or QApplication([])
    cfg_svc = ConfigService(user_data_dir=tmp_path / "udata_r01")
    logger = setup_logger(tmp_path / "logs" / "r01_svc.log", logger_name="test_r01_svc", console_output=False)
    sess_svc = SessionService(config_service=cfg_svc, logger=logger)
    goog_svc = GoogleService(config_service=cfg_svc, db=db, logger=logger)
    col_svc = CollectorService(
        config_service=cfg_svc,
        db=db,
        session_service=sess_svc,
        google_service=goog_svc,
        logger=logger,
    )

    emitted_manual: list[str] = []
    dlg = ManualAffiliateLinkDialog(
        payload=ManualLinkPromptPayload(
            index=1,
            total=1,
            product_title="Sepatu Uji R01",
            reason_message="Link tidak tersedia otomatis.",
            db_id=row_id,
            screenshot_path="",
            link_status="unavailable",
        ),
        validator_fn=col_svc.validate_manual_link_candidate,
    )
    dlg.link_confirmed.connect(emitted_manual.append)

    for rejected_manual in (
        "https://shopee.co.id/Sepatu-Uji-R01-i.12.345",
        "https://affiliate.shopee.co.id/offer/product_offer/345",
        "https://s.shopee.co.id/product/12/345",
        "http://s.shopee.co.id/7f9AbCdEfG",
    ):
        with pytest.raises(InvalidAffiliateLinkError):
            col_svc.submit_manual_link_decision(rejected_manual)

        dlg.link_input.setText(rejected_manual)
        app.processEvents()
        assert dlg.copy_btn.isEnabled() is False
        dlg._on_confirm_clicked()
        assert emitted_manual == []

    stored_rec = db.get_product_by_id(row_id)
    assert stored_rec is not None
    assert stored_rec.affiliate_link == ""
    assert stored_rec.link_status not in {"verified", "manual_verified"}
    dlg.close_silently()


def test_verified_single_product_popup_link_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    aff_collector, db = _build_collector(tmp_path, monkeypatch)
    row_id = db.insert_product(
        ProductRecord(keyword="jaket pria", product_title="Jaket Bomber Premium", product_id="shopee:99:501")
    )

    close_btn = _FakeElement(text="Tutup")
    popup = _FakeElement(
        text="Link Penawaran Produk",
        children={
            '[class*="product-title" i]': [_FakeElement(text="Jaket Bomber Premium")],
            "input, textarea": [_FakeElement(input_val="https://s.shopee.co.id/9ZaBcDeFgH")],
            'button[aria-label="Close"]:visible': [close_btn],
        },
    )
    card = _make_card("Jaket Bomber Premium", item_id="501", include_bulk_btn=True)
    cards_loc = _FakeLocatorList([card])
    page = _FakeOfferPage(popup_element=popup)

    item = CollectedProductItem(
        keyword="jaket pria",
        product_title="Jaket Bomber Premium",
        product_id="shopee:99:501",
        db_id=row_id,
    )
    res = aff_collector.collect_link_for_product(page, cards_loc, item)
    assert res.success is True
    assert res.link_status == "verified"
    assert res.short_link == "https://s.shopee.co.id/9ZaBcDeFgH"


def test_reject_link_association_on_multi_select_or_ambiguous_popup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    aff_collector, db = _build_collector(tmp_path, monkeypatch)

    item = CollectedProductItem(
        keyword="jaket pria",
        product_title="Jaket Parka",
        product_id="shopee:99:777",
    )
    cards_loc = _FakeLocatorList([_make_card("Jaket Parka", item_id="777")])

    # 1. Multiple checkboxes selected on page -> must NOT assume popup corresponds to one product
    page_checked = _FakeOfferPage(checked_checkboxes=2)
    res_checked = aff_collector.collect_link_for_product(page_checked, cards_loc, item)
    assert res_checked.success is False
    assert res_checked.link_status == "unverified"
    assert res_checked.short_link == ""

    # 2. Popup contains two distinct short links -> refuse association
    multi_link_popup = _FakeElement(
        text="Link Penawaran Produk",
        children={
            "input, textarea": [
                _FakeElement(input_val="https://s.shopee.co.id/linkOne111"),
                _FakeElement(input_val="https://s.shopee.co.id/linkTwo222"),
            ]
        },
    )
    res_multi = aff_collector.collect_link_for_product(
        _FakeOfferPage(popup_element=multi_link_popup), cards_loc, item
    )
    assert res_multi.success is False
    assert res_multi.link_status == "unverified"

    # 3. Link already assigned to another product in DB -> refuse stale association
    db.insert_product(
        ProductRecord(
            keyword="jaket pria",
            product_title="Produk Sebelumnya",
            affiliate_link="https://s.shopee.co.id/alreadyUsed99",
        )
    )
    stale_popup = _FakeElement(
        text="Link Penawaran Produk",
        children={
            "input, textarea": [_FakeElement(input_val="https://s.shopee.co.id/alreadyUsed99")]
        },
    )
    res_stale = aff_collector.collect_link_for_product(
        _FakeOfferPage(popup_element=stale_popup), cards_loc, item
    )
    assert res_stale.success is False
    assert res_stale.link_status == "unverified"


def test_empty_link_invalid_link_and_popup_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    aff_collector, _db = _build_collector(tmp_path, monkeypatch)
    item = CollectedProductItem(
        keyword="jaket pria",
        product_title="Jaket Hoodie",
        product_id="shopee:99:888",
    )
    cards_loc = _FakeLocatorList([_make_card("Jaket Hoodie", item_id="888")])

    # 1. Popup not found / timeout
    res_no_popup = aff_collector.collect_link_for_product(
        _FakeOfferPage(popup_element=None), cards_loc, item
    )
    assert res_no_popup.success is False
    assert res_no_popup.link_status == "unavailable"

    # 2. Empty link inside popup
    empty_popup = _FakeElement(
        text="Link Penawaran Produk",
        children={"input, textarea": [_FakeElement(input_val="   ")]},
    )
    res_empty = aff_collector.collect_link_for_product(
        _FakeOfferPage(popup_element=empty_popup), cards_loc, item
    )
    assert res_empty.success is False
    assert res_empty.link_status == "unavailable"

    # 3. Invalid non-Shopee URL inside popup
    bad_url_popup = _FakeElement(
        text="Link Penawaran Produk",
        children={"input, textarea": [_FakeElement(input_val="https://example.org/notshopee")]},
    )
    res_bad = aff_collector.collect_link_for_product(
        _FakeOfferPage(popup_element=bad_url_popup), cards_loc, item
    )
    assert res_bad.success is False
    assert res_bad.link_status == "invalid"


def test_affiliate_collector_halts_on_session_expired_or_captcha(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    aff_collector, _db = _build_collector(tmp_path, monkeypatch)
    item = CollectedProductItem(keyword="jaket", product_title="Jaket A", product_id="shopee:1:2")
    cards_loc = _FakeLocatorList([_make_card("Jaket A", item_id="2")])

    with pytest.raises(SessionExpiredError):
        aff_collector.collect_link_for_product(
            _FakeOfferPage(url="https://shopee.co.id/buyer/login"), cards_loc, item
        )

    with pytest.raises(VerificationGateError):
        aff_collector.collect_link_for_product(
            _FakeOfferPage(has_captcha=True), cards_loc, item
        )
