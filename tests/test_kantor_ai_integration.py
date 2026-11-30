"""Tests for unified Kantor AI integration (Sheets Papan Kerja, Raka/Sasa, Dashboard 3D, GUI)."""

from __future__ import annotations

import json
import logging
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from integrations.google_sheets import (
    KANTOR_HEADERS,
    KANTOR_WORKSHEET_NAME,
    GoogleSheetsClient,
    SheetProductRow,
)
from integrations.kantor_ai_agents import (
    GeminiJsonClient,
    KantorAiAgentRunner,
    sanitize_gemini_error,
)
from integrations.kantor_dashboard_server import KantorDashboardServer
from services.config_service import ConfigService


class _FakeAuthManager:
    def get_valid_credentials(self) -> object:
        return object()


class _FakeSheetsApi:
    """In-memory mock of Google Sheets API v4 for Papan Kerja tests."""

    def __init__(self) -> None:
        self.sheets: dict[str, list[list[Any]]] = {"Sheet1": [["Keyword", "Product Title"]]}
        self.sheet_ids: dict[str, int] = {"Sheet1": 0}
        self._next_id = 1

    def spreadsheets(self) -> "_FakeSheetsApi":
        return self

    def get(self, spreadsheetId: str, fields: str = "") -> "_FakeExec":
        payload = {
            "spreadsheetId": spreadsheetId,
            "properties": {"title": "Kantor AI"},
            "sheets": [
                {"properties": {"sheetId": sid, "title": title}}
                for title, sid in self.sheet_ids.items()
            ],
        }
        return _FakeExec(payload)

    def batchUpdate(self, spreadsheetId: str, body: dict[str, Any]) -> "_FakeExec":
        replies: list[dict[str, Any]] = []
        for req in body.get("requests") or []:
            if "addSheet" in req:
                title = req["addSheet"]["properties"]["title"]
                sid = self._next_id
                self._next_id += 1
                self.sheet_ids[title] = sid
                self.sheets.setdefault(title, [])
                replies.append({"addSheet": {"properties": {"sheetId": sid, "title": title}}})
        return _FakeExec({"replies": replies})

    def values(self) -> "_FakeValuesApi":
        return _FakeValuesApi(self)


class _FakeValuesApi:
    def __init__(self, root: _FakeSheetsApi) -> None:
        self._root = root

    @staticmethod
    def _parse_range(rng: str) -> tuple[str, str]:
        if "!" in rng:
            tab, cell_part = rng.split("!", 1)
            tab = tab.strip("'")
            return tab, cell_part
        return "Sheet1", rng

    def get(self, spreadsheetId: str, range: str) -> "_FakeExec":
        tab, _ = self._parse_range(range)
        return _FakeExec({"values": [list(r) for r in self._root.sheets.get(tab, [])]})

    def update(self, spreadsheetId: str, range: str, valueInputOption: str, body: dict[str, Any]) -> "_FakeExec":
        tab, _ = self._parse_range(range)
        vals = body.get("values") or []
        self._root.sheets[tab] = [list(r) for r in vals]
        return _FakeExec({})

    def append(self, spreadsheetId: str, range: str, valueInputOption: str, insertDataOption: str, body: dict[str, Any]) -> "_FakeExec":
        tab, _ = self._parse_range(range)
        rows = self._root.sheets.setdefault(tab, [])
        for r in body.get("values") or []:
            rows.append(list(r))
        return _FakeExec({"updates": {"updatedRange": f"'{tab}'!A2"}})

    def batchUpdate(self, spreadsheetId: str, body: dict[str, Any]) -> "_FakeExec":
        for item in body.get("data") or []:
            tab, cell_ref = self._parse_range(item["range"])
            col_letters = "".join(ch for ch in cell_ref if ch.isalpha())
            row_num = int("".join(ch for ch in cell_ref if ch.isdigit()))
            col_idx = 0
            for ch in col_letters:
                col_idx = col_idx * 26 + (ord(ch.upper()) - 64)
            col_idx -= 1
            rows = self._root.sheets.setdefault(tab, [])
            while len(rows) < row_num:
                rows.append([])
            row = rows[row_num - 1]
            while len(row) <= col_idx:
                row.append("")
            row[col_idx] = item["values"][0][0]
        return _FakeExec({})


class _FakeExec:
    def __init__(self, result: dict[str, Any]) -> None:
        self._result = result

    def execute(self) -> dict[str, Any]:
        return self._result


class _FakeDriveClient:
    def download_image_bytes(self, file_url_or_id: str) -> tuple[str, bytes]:
        return "image/png", b"\x89PNG\r\n\x1a\nfakepng"

    def ensure_subfolder(self, parent_folder_id: str, subfolder_name: str) -> Any:
        from integrations.google_drive import DriveFolderInfo

        return DriveFolderInfo(folder_id="1SbFolder1234567890", name=subfolder_name, created=True)

    def upload_image_bytes(self, *, image_bytes: bytes, file_name: str, folder_id: str, mime_type: str = "image/png") -> Any:
        from integrations.google_drive import DriveUploadResult

        return DriveUploadResult(
            file_id="1SbImg1234567890",
            file_name=file_name,
            web_view_link="https://drive.google.com/file/d/1SbImg1234567890/view",
        )


def test_sanitize_gemini_error_redacts_api_key() -> None:
    raw = "Error calling Gemini with key AIzaSyD1234567890abcdefGHIJK"
    cleaned = sanitize_gemini_error(raw)
    assert "AIzaSyD" not in cleaned
    assert "[REDACTED_GEMINI_KEY]" in cleaned


def test_config_service_persists_gemini_api_key(tmp_path: Path) -> None:
    test_dir = tmp_path / "isolated"
    cfg_svc = ConfigService(test_data_dir=test_dir, test_mode=True)
    updated = cfg_svc.set_gemini_api_key("AIzaSyTestKey123456789012345")
    assert updated.gemini_api_key == "AIzaSyTestKey123456789012345"


def test_queue_products_to_kantor_creates_tab_and_runs_raka_sasa() -> None:
    logger = logging.getLogger("test_kantor_ai")
    fake_api = _FakeSheetsApi()
    sheets = GoogleSheetsClient(
        auth_manager=_FakeAuthManager(),  # type: ignore[arg-type]
        logger=logger,
        sheets_service=fake_api,
    )
    sheet_id = "1AbCdEfGhIjKlMnOpQrStUvWxYz123456"

    added = sheets.queue_products_to_kantor(
        sheet_id,
        [
            SheetProductRow(
                keyword="lampu tidur",
                product_title="Lampu Tidur Sensor Gerak USB",
                affiliate_link="https://s.shopee.co.id/abc123",
                screenshot_link="https://drive.google.com/file/d/1234567890abcdefghij/view",
                collected_timestamp="2026-11-30 10:00:00",
                status="completed",
            ),
            # Duplicate link should be skipped
            SheetProductRow(
                keyword="lampu tidur",
                product_title="Lampu Tidur Sensor Gerak USB",
                affiliate_link="https://s.shopee.co.id/abc123",
                screenshot_link="https://drive.google.com/file/d/1234567890abcdefghij/view",
                collected_timestamp="2026-11-30 10:01:00",
                status="completed",
            ),
        ],
    )
    assert added == 1
    assert KANTOR_WORKSHEET_NAME in fake_api.sheets
    rows = fake_api.sheets[KANTOR_WORKSHEET_NAME]
    assert rows[0] == KANTOR_HEADERS
    assert rows[1][0] == "vid001"
    assert rows[1][KANTOR_HEADERS.index("Status")] == "Riset"

    call_count = {"n": 0}

    def _fake_gemini_post(_url: str, _headers: dict[str, str], _body: dict[str, Any]) -> tuple[int, str]:
        import base64

        call_count["n"] += 1
        if call_count["n"] == 1:
            payload = {
                "harga": 35000,
                "komisi": "12%",
                "terjual": "2RB+",
                "keunggulan": ["Sensor gerak otomatis", "Isi ulang USB", "Tempel magnet"],
                "targetPembeli": "Penghuni kamar yang butuh lampu malam praktis.",
                "skorVideo": 5,
                "catatan": "Produk cocok untuk demo POV.",
            }
            return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})
        if call_count["n"] == 2:
            payload = {
                "vo": "Guys, buat kalian yang sering bangun malam, cek lampu sensor gerak USB ini.",
                "breakdown": "Scene 1: Tangan pegang lampu | LAMPU PINTAR\nScene 2: Tempel magnet | PRAKTIS\nScene 3: Cas USB | HEMAT\nScene 4: Beauty shot | CEK KERANJANG",
                "promptStoryboard": "16:9 landscape 2x2 grid edge-to-edge zero borders...",
                "promptI2V": "Start: Scene 1 | Range: Scene 1-4 | Duration: 10s...",
                "caption": "Lampu tidur otomatis tanpa bor! Cek keranjang kuning #lamputidur #shopeevideo #fyp #racunshopee",
                "catatanVino": "Pakai foto asli sebagai frame awal.",
            }
            return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})
        b64_png = base64.b64encode(b"\x89PNG\r\n\x1a\nstoryboard").decode("ascii")
        return 200, json.dumps({"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64_png}}]}}]})

    gemini = GeminiJsonClient(
        api_key="AIzaSyFakeKey123456789012345",
        logger=logger,
        request_fn=_fake_gemini_post,
    )
    runner = KantorAiAgentRunner(
        sheets_client=sheets,
        drive_client=_FakeDriveClient(),  # type: ignore[arg-type]
        gemini_client=gemini,
        logger=logger,
    )
    summary = runner.process_pending_rows(
        sheet_id,
        drive_folder_id="1RootFolder1234567890",
        delay_seconds=0.0,
    )
    assert summary.raka_completed == 1
    assert summary.sasa_completed == 1
    assert summary.errors == []

    updated_row = fake_api.sheets[KANTOR_WORKSHEET_NAME][1]
    assert str(updated_row[KANTOR_HEADERS.index("Harga")]) == "35000"
    assert updated_row[KANTOR_HEADERS.index("Komisi")] == "12%"
    assert updated_row[KANTOR_HEADERS.index("Script")].startswith("Guys, buat kalian")
    assert updated_row[KANTOR_HEADERS.index("Storyboard")] == "https://drive.google.com/file/d/1SbImg1234567890/view"
    assert updated_row[KANTOR_HEADERS.index("Status")] == "Script"


def test_kantor_dashboard_server_serves_config_and_csv(tmp_path: Path) -> None:
    assets = tmp_path / "dashboard_assets"
    assets.mkdir()
    (assets / "index.html").write_text("<html><body>Kantor 3D</body></html>", encoding="utf-8")

    server = KantorDashboardServer(
        csv_provider=lambda: "ID,Produk,Status\nvid001,Lampu,Script\n",
        status_provider=lambda: {"active": True, "agent": "sasa", "task": "Sasa menulis script vid001..."},
        assets_dir=assets,
    )
    try:
        url = server.start()
        assert url.startswith("http://127.0.0.1:")
        base = url.rsplit("/", 1)[0]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/config.js", timeout=5) as r:
            cfg_js = r.read().decode("utf-8")
            assert "/api/kantor-data.csv" in cfg_js
        with opener.open(f"{base}/api/kantor-data.csv", timeout=5) as r:
            csv_body = r.read().decode("utf-8-sig")
            assert "vid001,Lampu,Script" in csv_body
        with opener.open(f"{base}/api/agent-status.json", timeout=5) as r:
            st = json.loads(r.read().decode("utf-8"))
            assert st["active"] is True
            assert st["agent"] == "sasa"
    finally:
        server.stop()
