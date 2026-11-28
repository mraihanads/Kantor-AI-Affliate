"""Tests for Stage 3 ProductCollector, DB migration, review cancellation, and CLI integration."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

import main as main_module
from browser.session_manager import SessionManager
from collector.product_collector import ProductCollector
from collector.product_normalizer import clean_product_title, normalize_keyword_input
from collector.screenshot_manager import ScreenshotManager
from config import AppConfig
from database.db import ProductDatabase, ProductRecord
from tests.test_stage3_screenshot_manager import SAMPLE_VALID_PNG
from utils.cli import (
    Stage3CollectorSummary,
    collect_stage3_collector_input,
    format_stage3_summary,
)
from utils.exceptions import (
    CollectorTimeoutError,
    DatabaseOperationError,
    InvalidInputError,
    ProductNotFoundError,
    SearchUnavailableError,
    SessionExpiredError,
    VerificationGateError,
)
from utils.logger import setup_logger


class _MockSearchBox:
    def __init__(self) -> None:
        self.filled_value = ""
        self.pressed_enter = False

    def is_visible(self) -> bool:
        return True

    def is_enabled(self) -> bool:
        return True

    def click(self, **_kwargs: Any) -> None:
        return None

    def fill(self, value: str, **_kwargs: Any) -> None:
        self.filled_value = value

    def press(self, key: str, **_kwargs: Any) -> None:
        if key == "Enter":
            self.pressed_enter = True


class _MockOfferCard:
    def __init__(self, title: str, shop_id: int, item_id: int, short_link: str = "") -> None:
        self.title = title
        self.shop_id = shop_id
        self.item_id = item_id
        self.short_link = short_link
        self._page_ref: "_MockProductOfferPage | None" = None

    def is_visible(self) -> bool:
        return True

    def get_attribute(self, name: str) -> str | None:
        if name == "data-item-id":
            return f"shopee:{self.shop_id}:{self.item_id}"
        return None

    def inner_text(self, **_kwargs: Any) -> str:
        return f"{self.title}\nKomisi 10%\nBuat Link"

    def scroll_into_view_if_needed(self, **_kwargs: Any) -> None:
        return None

    def bounding_box(self) -> dict[str, float]:
        return {"x": 10, "y": 10, "width": 240, "height": 340}

    def screenshot(self, path: str, type: str = "png") -> bytes:
        assert type == "png"
        Path(path).write_bytes(SAMPLE_VALID_PNG)
        return SAMPLE_VALID_PNG

    def locator(self, selector: str) -> Any:
        if "title" in selector.lower() or "product-name" in selector.lower():
            return _SimpleList([_TextEl(self.title)])
        if "a[href]" in selector:
            return _SimpleList(
                [_AttrEl({"href": f"https://shopee.co.id/item-i.{self.shop_id}.{self.item_id}"})]
            )
        if "button" in selector:
            return _SimpleList([_CardButtonEl("Buat Link", self)])
        return _SimpleList([])


class _TextEl:
    def __init__(self, text: str, visible: bool = True) -> None:
        self._text = text
        self._visible = visible

    def is_visible(self) -> bool:
        return self._visible

    def get_attribute(self, _name: str) -> str | None:
        return None

    def inner_text(self, **_kwargs: Any) -> str:
        return self._text


class _AttrEl:
    def __init__(self, attrs: dict[str, str]) -> None:
        self._attrs = attrs

    def get_attribute(self, name: str) -> str | None:
        return self._attrs.get(name)

    def inner_text(self, **_kwargs: Any) -> str:
        return ""


class _CardButtonEl:
    def __init__(self, label: str, card: _MockOfferCard) -> None:
        self._label = label
        self._card = card

    def is_visible(self) -> bool:
        return True

    def is_enabled(self) -> bool:
        return True

    def inner_text(self, **_kwargs: Any) -> str:
        return self._label

    def click(self, **_kwargs: Any) -> None:
        if self._card._page_ref is not None:
            self._card._page_ref.active_popup_card = self._card


class _MockPopupEl:
    def __init__(self, page: "_MockProductOfferPage") -> None:
        self._page = page

    def is_visible(self) -> bool:
        return self._page.active_popup_card is not None

    def wait_for(self, state: str = "visible", **_kwargs: Any) -> None:
        if state == "hidden":
            self._page.active_popup_card = None

    def inner_text(self, **_kwargs: Any) -> str:
        return "Link Penawaran Produk"

    def locator(self, selector: str) -> Any:
        card = self._page.active_popup_card
        if card is None:
            return _SimpleList([])
        if "input, textarea" in selector:
            return _SimpleList([_PopupInputEl(card.short_link)])
        if "close" in selector.lower() or "tutup" in selector.lower():
            return _SimpleList([_PopupCloseEl(self._page)])
        return _SimpleList([])


class _PopupInputEl:
    def __init__(self, val: str) -> None:
        self._val = val

    def is_visible(self) -> bool:
        return True

    def input_value(self, **_kwargs: Any) -> str:
        return self._val

    def get_attribute(self, _name: str) -> str | None:
        return self._val


class _PopupCloseEl:
    def __init__(self, page: "_MockProductOfferPage") -> None:
        self._page = page

    def is_visible(self) -> bool:
        return True

    def click(self, **_kwargs: Any) -> None:
        self._page.active_popup_card = None


class _SimpleList:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def count(self) -> int:
        return len(self._items)

    def nth(self, idx: int) -> Any:
        return self._items[idx]

    @property
    def first(self) -> Any:
        return self._items[0]


class _MockMouse:
    def wheel(self, _dx: float, _dy: float) -> None:
        return None


class _MockKeyboard:
    def press(self, _key: str) -> None:
        return None


class _MockProductOfferPage:
    def __init__(
        self,
        cards: list[_MockOfferCard],
        has_search_input: bool = True,
        url: str = "https://affiliate.shopee.co.id/offer/product_offer",
        redirect_to: str | None = None,
        empty_message: str = "Tidak ada produk ditemukan",
    ) -> None:
        self.url = url
        self.redirect_to = redirect_to
        self.cards = cards
        for c in self.cards:
            c._page_ref = self
        self.search_box = _MockSearchBox()
        self.has_search_input = has_search_input
        self.empty_message = empty_message
        self.active_popup_card: _MockOfferCard | None = None
        self.mouse = _MockMouse()
        self.keyboard = _MockKeyboard()

    def goto(self, url: str, **_kwargs: Any) -> None:
        self.url = self.redirect_to if self.redirect_to is not None else url

    def wait_for_load_state(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def wait_for_timeout(self, _ms: int) -> None:
        return None

    def locator(self, selector: str) -> Any:
        lower = selector.lower()
        if "password" in lower or "captcha" in lower or "checkbox" in lower:
            return _SimpleList([])
        if 'placeholder*="cari"' in lower:
            return _SimpleList([self.search_box] if self.has_search_input else [])
        if "product-offer-item" in lower:
            return _SimpleList(self.cards)
        if "dialog" in lower or "modal" in lower:
            if self.active_popup_card is not None and self.active_popup_card.short_link:
                return _SimpleList([_MockPopupEl(self)])
            return _SimpleList([])
        if selector == "body":
            txt = "Product Offer" if self.cards else self.empty_message
            return _SimpleList([_TextEl(txt)])
        return _SimpleList([])


def _setup_stage3_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[AppConfig, ProductDatabase, SessionManager, ScreenshotManager, Any]:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "collector.db"))
    monkeypatch.setenv("SESSION_DIR", str(tmp_path / "session"))
    monkeypatch.setenv("STORAGE_STATE_PATH", str(tmp_path / "session" / "storage_state.json"))
    monkeypatch.setenv("SCREENSHOT_DIR", str(tmp_path / "output" / "screenshots"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "logs" / "stage3.log"))
    monkeypatch.setenv("MAX_PRODUCTS_PER_KEYWORD", "50")
    monkeypatch.setenv("MAX_SCROLL_ATTEMPTS", "2")

    cfg = AppConfig.from_env(base_dir=tmp_path)
    cfg.validate()
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_s3", console_output=False)
    db = ProductDatabase(cfg.db_path)
    mgr = SessionManager(cfg, logger)

    # Seed valid local storage state so pre-flight session check passes
    state_src = tmp_path / "seed_state.json"
    state_src.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "sid", "value": "val", "domain": ".shopee.co.id", "path": "/"}
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    mgr.import_storage_state(state_src)

    shot_mgr = ScreenshotManager(
        screenshot_root=cfg.screenshot_dir,
        logger=logger,
        base_dir=cfg.base_dir,
        session_dir=cfg.session_dir,
    )
    return cfg, db, mgr, shot_mgr, logger


def test_keyword_and_title_normalization_and_validation() -> None:
    assert normalize_keyword_input("  jaket\u200b   pria  ") == "jaket pria"
    assert clean_product_title("  Jaket\nBoxy\u200b   Pria\tOriginal ") == "Jaket Boxy Pria Original"

    with pytest.raises(InvalidInputError):
        normalize_keyword_input("")
    with pytest.raises(InvalidInputError):
        normalize_keyword_input("a")

    # Test Stage 3 CLI input validation & cancellation ([2] Batal)
    inputs_cancel = iter(["", "jaket pria", "0", "999", "10", "2"])
    outputs: list[str] = []
    res = collect_stage3_collector_input(
        max_products_per_keyword=50,
        input_fn=lambda _: next(inputs_cancel),
        output_fn=outputs.append,
    )
    assert res is None
    joined = "\n".join(outputs)
    assert "COLLECTOR CONFIGURATION" in joined
    assert "[VALIDASI GAGAL]" in joined


def test_safe_migration_preserves_existing_stage1_database(tmp_path: Path) -> None:
    legacy_db_path = tmp_path / "collector.db"
    conn = sqlite3.connect(legacy_db_path)
    conn.execute(
        """
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword TEXT NOT NULL,
            product_title TEXT NOT NULL,
            affiliate_link TEXT DEFAULT '',
            screenshot_path TEXT DEFAULT '',
            screenshot_drive_link TEXT DEFAULT '',
            collected_at TEXT NOT NULL,
            status TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        INSERT INTO products (keyword, product_title, affiliate_link, collected_at, status)
        VALUES ('jaket lama', 'Jaket Vintage Stage 1', 'https://s.shopee.co.id/old123', '2026-11-27 10:00:00', 'success');
        """
    )
    conn.commit()
    conn.close()

    # Initialize upgraded Stage 3 ProductDatabase over existing file
    db = ProductDatabase(legacy_db_path)
    existing = db.get_product_by_id(1)
    assert existing is not None
    assert existing.product_title == "Jaket Vintage Stage 1"
    assert existing.collection_status == "success"
    assert existing.link_status == "verified"


def test_product_collector_search_deduplication_and_target_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db, mgr, shot_mgr, logger = _setup_stage3_env(tmp_path, monkeypatch)

    # Pre-insert one known product in DB to verify duplicate skipping
    db.insert_product(
        ProductRecord(
            keyword="jaket pria",
            product_title="Jaket Pria Duplikat DB",
            product_id="shopee:10:101",
        )
    )

    cards = [
        _MockOfferCard("Jaket Pria Duplikat DB", shop_id=10, item_id=101),
        _MockOfferCard("Jaket Pria Model A", shop_id=10, item_id=102),
        _MockOfferCard("Jaket Pria Model B", shop_id=10, item_id=103),
        _MockOfferCard("Jaket Pria Model C", shop_id=10, item_id=104),
    ]
    mock_page = _MockProductOfferPage(cards=cards)

    collector = ProductCollector(cfg, db, mgr, shot_mgr, logger)
    outcome = collector.collect(mock_page, "jaket pria", 2)

    assert mock_page.search_box.filled_value == "jaket pria"
    assert len(outcome.items) == 2  # Stopped strictly at target=2
    assert outcome.duplicates_skipped == 1
    assert outcome.items[0].product_title == "Jaket Pria Model A"
    assert outcome.items[0].screenshot_status == "saved"
    assert outcome.items[1].product_title == "Jaket Pria Model B"
    assert db.count_products(keyword="jaket pria") == 3


def test_empty_results_search_unavailable_and_auth_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db, mgr, shot_mgr, logger = _setup_stage3_env(tmp_path, monkeypatch)
    collector = ProductCollector(cfg, db, mgr, shot_mgr, logger)

    # Empty search results
    with pytest.raises(ProductNotFoundError):
        collector.collect(_MockProductOfferPage(cards=[]), "produk langka", 5)

    # Search input missing on UI
    with pytest.raises(SearchUnavailableError):
        collector.collect(
            _MockProductOfferPage(cards=[], has_search_input=False), "jaket", 5
        )

    # Expired session redirect
    with pytest.raises(SessionExpiredError):
        collector.collect(
            _MockProductOfferPage(
                cards=[],
                url="about:blank",
                redirect_to="https://shopee.co.id/buyer/login",
            ),
            "jaket",
            5,
        )

    # CAPTCHA gate URL
    with pytest.raises(VerificationGateError):
        collector.collect(
            _MockProductOfferPage(
                cards=[],
                url="about:blank",
                redirect_to="https://affiliate.shopee.co.id/verify/captcha",
            ),
            "jaket",
            5,
        )

    # Search timeout -> CollectorTimeoutError
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    class _TimeoutOfferPage(_MockProductOfferPage):
        def wait_for_load_state(self, *_args: Any, **_kwargs: Any) -> None:
            raise PlaywrightTimeoutError("Search results timed out")

    with pytest.raises(CollectorTimeoutError):
        collector.collect(_TimeoutOfferPage(cards=[]), "jaket", 5)

    # Database failure -> DatabaseOperationError when path is an invalid directory
    bad_dir_as_db = tmp_path / "dir_not_file.db"
    bad_dir_as_db.mkdir()
    with pytest.raises(DatabaseOperationError):
        ProductDatabase(bad_dir_as_db)


def test_cli_review_cancellation_prevents_link_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db, mgr, _shot_mgr, logger = _setup_stage3_env(tmp_path, monkeypatch)
    cards = [
        _MockOfferCard(
            "Jaket Pria Review Cancel",
            shop_id=22,
            item_id=301,
            short_link="https://s.shopee.co.id/shouldNeverBeFetched",
        )
    ]
    mock_page = _MockProductOfferPage(cards=cards)

    class _MockRuntime:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> "_MockRuntime":
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return mock_page

    monkeypatch.setattr(main_module, "BrowserSession", _MockRuntime)

    # Admin enters: keyword="jaket pria", target="1", [1] Mulai, then Proceed? -> "N"
    admin_inputs = iter(["jaket pria", "1", "1", "N"])
    outputs: list[str] = []

    code = main_module.execute_collector_flow(
        config=cfg,
        db=db,
        session_manager=mgr,
        logger=logger,
        input_fn=lambda _: next(admin_inputs),
        output_fn=outputs.append,
    )
    assert code == 0
    full_out = "\n".join(outputs)
    assert "PRODUCT REVIEW" in full_out
    assert "Cancelled by Admin" in full_out

    stored = db.list_products(keyword="jaket pria")
    assert len(stored) == 1
    assert stored[0].affiliate_link == ""
    assert stored[0].link_status == "cancelled"


def test_cli_end_to_end_approved_review_and_manual_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db, mgr, _shot_mgr, logger = _setup_stage3_env(tmp_path, monkeypatch)
    cards = [
        _MockOfferCard(
            "Jaket Otomatis Sukses",
            shop_id=55,
            item_id=901,
            short_link="https://s.shopee.co.id/autoVerifiedLink1",
        ),
        _MockOfferCard(
            "Jaket Fallback Manual",
            shop_id=55,
            item_id=902,
            short_link="",  # Simulates unavailable popup -> triggers manual fallback prompt
        ),
    ]
    mock_page = _MockProductOfferPage(cards=cards)

    class _MockRuntime:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> "_MockRuntime":
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return mock_page

    monkeypatch.setattr(main_module, "BrowserSession", _MockRuntime)

    # Flow:
    # keyword="jaket pria", target="2", [1] Mulai
    # Product Review Proceed? -> "Y"
    # Item 1 -> auto verified!
    # Item 2 -> popup unavailable -> manual link entered -> confirm "Y"
    admin_inputs = iter(
        [
            "jaket pria",
            "2",
            "1",
            "Y",
            "https://shope.ee/manualConfirmed2",
            "Y",
        ]
    )
    outputs: list[str] = []

    code = main_module.execute_collector_flow(
        config=cfg,
        db=db,
        session_manager=mgr,
        logger=logger,
        input_fn=lambda _: next(admin_inputs),
        output_fn=outputs.append,
    )
    assert code == 0

    stored = db.list_products(keyword="jaket pria")
    assert len(stored) == 2
    assert stored[0].affiliate_link == "https://s.shopee.co.id/autoVerifiedLink1"
    assert stored[0].link_status == "verified"
    assert stored[1].affiliate_link == "https://shope.ee/manualConfirmed2"
    assert stored[1].link_status == "manual_verified"

    summary_txt = format_stage3_summary(
        Stage3CollectorSummary(
            keyword="jaket pria",
            target=2,
            inspected=2,
            collected=2,
            screenshots_saved=2,
            links_verified=2,
        )
    )
    assert "COLLECTOR SUMMARY" in summary_txt


def test_search_clicks_cari_button_and_blocks_stale_default_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db, mgr, shot_mgr, logger = _setup_stage3_env(tmp_path, monkeypatch)
    collector = ProductCollector(cfg, db, mgr, shot_mgr, logger)

    default_cards = [
        _MockOfferCard("Mykonos - California Blue Extrait de Parfum", shop_id=1, item_id=1),
        _MockOfferCard("DRITTORONZIO Work Jaket Boxy", shop_id=1, item_id=2),
    ]
    tas_cards = [
        _MockOfferCard("Tas Wanita Selempang Kulit Premium", shop_id=9, item_id=901),
        _MockOfferCard("Shoulder Bag Tas Wanita Korea", shop_id=9, item_id=902),
    ]

    class _SearchButtonDrivenPage(_MockProductOfferPage):
        def __init__(self, update_on_cari_click: bool) -> None:
            super().__init__(cards=list(default_cards))
            self.cari_clicked = False
            self._update_on_click = update_on_cari_click

        def locator(self, selector: str) -> Any:
            if ".product-offer-item .ItemCard__name" in selector:
                return _SimpleList([_TextEl(c.title, visible=True) for c in self.cards])
            if "ant-input-group-addon" in selector:
                page_ref = self

                class _CariBtn:
                    def is_visible(self) -> bool:
                        return True

                    def is_enabled(self) -> bool:
                        return True

                    def click(self, **_kw: Any) -> None:
                        page_ref.cari_clicked = True
                        if page_ref._update_on_click:
                            page_ref.cards = list(tas_cards)
                            for c in page_ref.cards:
                                c._page_ref = page_ref

                return _SimpleList([_CariBtn()])
            return super().locator(selector)

    # 1. Clicking 'Cari' button updates cards from default Mykonos feed to 'tas wanita'
    good_page = _SearchButtonDrivenPage(update_on_cari_click=True)
    outcome = collector.collect(good_page, "tas wanita", 2)
    assert good_page.cari_clicked is True
    assert [it.product_title for it in outcome.items] == [
        "Tas Wanita Selempang Kulit Premium",
        "Shoulder Bag Tas Wanita Korea",
    ]

    # 2. Stale default feed (search never updated from Mykonos) -> raises CollectorTimeoutError instead of scraping wrong products
    stale_page = _SearchButtonDrivenPage(update_on_cari_click=False)
    with pytest.raises(CollectorTimeoutError):
        collector.collect(stale_page, "tas wanita", 2)
