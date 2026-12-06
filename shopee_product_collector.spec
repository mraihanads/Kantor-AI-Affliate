# -*- mode: python ; coding: utf-8 -*-
"""Dedicated PyInstaller specification for Shopee Affiliate Product Collector (Windows --onedir --windowed).

Packaging Guarantees:
- Entry point: `app_gui.py` (CLI `main.py` remains untouched in source).
- Mode: `--onedir`, `--windowed` (`console=False`), `upx=False` (`--noupx`).
- User Data Isolation: Runtime data lives strictly in `%LOCALAPPDATA%\\ShopeeAffiliateCollector`.
- Strict Exclusions: Never bundles `.env`, `collector.db`, `credentials/`, `session/`,
  `storage_state.json`, browser profiles, `output/screenshots/`, `logs/`, `tests/`, or `.venv/`.
- Browser Strategy: Bundles Playwright's lightweight RPC driver (`node.exe` + `package/`) while
  relying on the existing `resolve_chromium_channel` architecture (installed Google Chrome or
  Microsoft Edge) without bundling 300+ MB browser binaries or personal browser profiles.
"""

from __future__ import annotations

from pathlib import Path

import playwright
from PyInstaller.utils.hooks import collect_data_files

PROJECT_ROOT = Path(SPECPATH).resolve()

# 1. Collect required read-only package data files (TLS CA certs + Google API discovery schemas)
datas: list[tuple[str, str]] = []
datas += collect_data_files("certifi")
datas += collect_data_files("httplib2")
datas += collect_data_files("googleapiclient")
datas += collect_data_files("imageio_ffmpeg")

# Optional read-only public OAuth Desktop client ID config (never personal tokens or workspace .env)
bundled_oauth_cfg = PROJECT_ROOT / "config" / "google_oauth_client.json"
if bundled_oauth_cfg.exists() and bundled_oauth_cfg.is_file():
    datas.append((str(bundled_oauth_cfg), "config"))

# Bundle Kantor AI 3D dashboard static assets
dashboard_assets_dir = PROJECT_ROOT / "dashboard_assets"
if dashboard_assets_dir.exists() and dashboard_assets_dir.is_dir():
    for asset_file in dashboard_assets_dir.iterdir():
        if asset_file.is_file():
            datas.append((str(asset_file), "dashboard_assets"))

# 2. Bundle Playwright's Node.js protocol driver WITHOUT any `.local-browsers` binaries or profiles
pw_driver_dir = Path(playwright.__file__).resolve().parent / "driver"
if pw_driver_dir.exists():
    for item in pw_driver_dir.rglob("*"):
        if not item.is_file():
            continue
        rel_parts = item.relative_to(pw_driver_dir).parts
        if ".local-browsers" in rel_parts:
            continue
        dest_parent = Path("playwright") / "driver" / item.relative_to(pw_driver_dir).parent
        datas.append((str(item), str(dest_parent)))

# 3. Explicit hidden imports for lazily loaded Google OAuth/API, Playwright, and core modules
hiddenimports: list[str] = [
    # Google OAuth 2.0 & REST APIs (loaded lazily inside integrations/*)
    "google.auth",
    "google.auth.exceptions",
    "google.auth.transport",
    "google.auth.transport.requests",
    "google.oauth2",
    "google.oauth2.credentials",
    "google_auth_oauthlib",
    "google_auth_oauthlib.flow",
    "google_auth_httplib2",
    "googleapiclient",
    "googleapiclient.discovery",
    "googleapiclient.discovery_cache",
    "googleapiclient.errors",
    "googleapiclient.http",
    "httplib2",
    "certifi",
    "requests",
    "requests_oauthlib",
    "oauthlib",
    "oauthlib.oauth2",
    "uritemplate",
    # Playwright Sync/Async API & greenlet runtime + Agent Vino (Google Flow & FFmpeg)
    "playwright",
    "playwright.sync_api",
    "playwright.async_api",
    "playwright._impl._driver",
    "playwright._impl._transport",
    "flow_provider",
    "imageio_ffmpeg",
    "PIL",
    "PIL.Image",
    "greenlet",
    "pyee",
    # Config & persistence
    "dotenv",
    "sqlite3",
]

# 4. Exclude unused heavy Qt modules, test frameworks, and unrelated host packages
excludes: list[str] = [
    # Unused Qt sub-frameworks (GUI uses strictly QtCore, QtGui, QtWidgets)
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtDesigner",
    "PySide6.QtUiTools",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSerialBus",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtXml",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtRemoteObjects",
    "PySide6.QtHttpServer",
    "PySide6.QtSpatialAudio",
    "PySide6.QtTextToSpeech",
    # Unrelated third-party / test packages in shared Python environment
    "pytest",
    "_pytest",
    "pytest_asyncio",
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "numpy",
    "pandas",
    "scipy",
    "sklearn",
    "matplotlib",
    "cv2",
    "PIL",
    "openpyxl",
    "IPython",
    "ipykernel",
    "jupyter",
    "jupyter_client",
    "jupyter_core",
    "jupyterlab",
    "notebook",
    "tornado",
    "zmq",
    "sqlalchemy",
    "fastapi",
    "starlette",
    "uvicorn",
    "pydantic",
    "selenium",
    "webdriver_manager",
    "lxml",
    "bs4",
    "pyquery",
]

a = Analysis(
    [str(PROJECT_ROOT / "app_gui.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# Safety guard: ensure zero workspace runtime/personal artifacts ever enter `a.datas`
_FORBIDDEN_WORKSPACE_PATHS = (
    (PROJECT_ROOT / ".env").resolve(),
    (PROJECT_ROOT / "collector.db").resolve(),
    (PROJECT_ROOT / "credentials").resolve(),
    (PROJECT_ROOT / "session").resolve(),
    (PROJECT_ROOT / "output").resolve(),
    (PROJECT_ROOT / "logs").resolve(),
    (PROJECT_ROOT / "tests").resolve(),
)


def _is_forbidden_workspace_source(src_str: str) -> bool:
    try:
        resolved = Path(src_str).resolve()
    except OSError:
        return False
    for forbidden in _FORBIDDEN_WORKSPACE_PATHS:
        if resolved == forbidden or forbidden in resolved.parents:
            return True
    name_low = resolved.name.lower()
    return name_low in {
        ".env",
        "collector.db",
        "google_credentials.json",
        "google_token.json",
        "storage_state.json",
        "session_meta.json",
        "google_meta.json",
    }


a.datas = [
    entry for entry in a.datas if not _is_forbidden_workspace_source(str(entry[1]))
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # Required for --onedir mode
    name="ShopeeAffiliateCollector",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,              # UPX strictly disabled
    console=False,          # --windowed mode (no console window)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,              # UPX strictly disabled
    upx_exclude=[],
    name="ShopeeAffiliateCollector",
)
