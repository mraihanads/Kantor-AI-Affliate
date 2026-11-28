"""Automated tests for Phase B Kelompok 1: MainWindow, Sidebar Navigation, Theme, and Dashboard."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app_gui import create_main_window
from database.db import ProductDatabase, ProductRecord
from gui.theme import ThemeManager


def _get_qapp() -> QApplication:
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return QApplication([])


def test_main_window_opens_resizes_and_toggles_theme(tmp_path: Path) -> None:
    app = _get_qapp()
    theme = ThemeManager("dark")
    theme.apply(app, "dark")

    user_dir = tmp_path / "GuiUserData"
    window = create_main_window(user_data_dir=user_dir, theme_manager=theme)
    window.show()
    app.processEvents()

    assert window.isVisible() is True
    assert window.minimumWidth() >= 1000
    assert window.minimumHeight() >= 650

    window.resize(1360, 860)
    app.processEvents()
    assert window.width() == 1360
    assert window.height() == 860

    # Verify Dark Mode default -> toggle to Light Mode -> toggle back to Dark Mode
    assert window.theme_manager.mode == "dark"
    window.toggle_theme()
    assert window.theme_manager.mode == "light"
    window.toggle_theme()
    assert window.theme_manager.mode == "dark"

    window.close()


def test_sidebar_navigation_switches_all_six_pages(tmp_path: Path) -> None:
    app = _get_qapp()
    window = create_main_window(user_data_dir=tmp_path / "NavUserData")
    window.show()
    app.processEvents()

    expected_pages = [
        ("dashboard", "Dashboard"),
        ("collector", "Product Collector"),
        ("products", "Products & History"),
        ("session", "Shopee Session"),
        ("google", "Google Integration"),
        ("settings", "Settings"),
    ]

    for page_key, expected_header in expected_pages:
        btn = window._nav_buttons[page_key]
        btn.click()
        app.processEvents()

        assert window.current_page_key == page_key
        assert btn.isChecked() is True
        assert window.header_title_label.text() == expected_header

    window.close()


def test_dashboard_uses_strictly_real_database_and_service_data(tmp_path: Path) -> None:
    app = _get_qapp()
    user_dir = tmp_path / "DashboardRealData"
    window = create_main_window(user_data_dir=user_dir)
    window.show()
    app.processEvents()

    dash = window.dashboard_page

    # 1. Empty database: MUST show 0 (never dummy numbers!)
    assert dash.total_products_card.value_label.text() == "0"
    assert dash.with_link_card.value_label.text() == "0"
    assert dash.pending_sync_card.value_label.text() == "0"
    assert dash.recent_table.rowCount() == 0

    # 2. Insert real rows into the Desktop SQLite DB and refresh Dashboard
    db = ProductDatabase(window.config_service.get_config().db_path)
    db.insert_product(
        ProductRecord(
            keyword="sepatu",
            product_title="Sepatu Sneakers Putih",
            affiliate_link="https://s.shopee.co.id/sneakerReal01",
            collection_status="collected",
            link_status="verified",
        )
    )
    db.insert_product(
        ProductRecord(
            keyword="tas wanita",
            product_title="Tas Bahu Kulit",
            affiliate_link="",
            collection_status="collected",
            link_status="unavailable",
        )
    )

    dash.refresh_dashboard()
    app.processEvents()

    assert dash.total_products_card.value_label.text() == "2"
    assert dash.with_link_card.value_label.text() == "1"
    assert dash.pending_sync_card.value_label.text() == "2"
    assert dash.recent_table.rowCount() == 2
    # Newest item appears at row 0
    assert dash.recent_table.item(0, 2).text() == "Tas Bahu Kulit"
    assert dash.recent_table.item(1, 2).text() == "Sepatu Sneakers Putih"

    # 3. Quick navigation buttons from Dashboard route to target pages
    dash.start_collect_btn.click()
    app.processEvents()
    assert window.current_page_key == "collector"

    window.navigate_to("dashboard")
    dash.shopee_status_card.action_btn.click()
    app.processEvents()
    assert window.current_page_key == "session"

    window.navigate_to("dashboard")
    dash.google_status_card.action_btn.click()
    app.processEvents()
    assert window.current_page_key == "google"

    window.close()
