"""Path resolution utilities supporting both development workspace and PyInstaller frozen EXE."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DATA_FOLDER_NAME = "ShopeeAffiliateCollector"


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller packaged executable."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_dir() -> Path:
    """Return read-only application bundle directory (or project root in development).

    WARNING: Never write mutable runtime data (database, sessions, tokens, logs, screenshots)
    into this directory.
    """
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent

    return Path(__file__).resolve().parents[1]


def get_resource_path(relative_path: str | Path = "") -> Path:
    """Resolve a read-only bundled resource path safely in both dev and frozen modes."""
    bundle_root = get_bundle_dir()
    if not relative_path:
        return bundle_root
    return (bundle_root / Path(relative_path)).resolve()


def get_user_data_dir(
    app_name: str = APP_DATA_FOLDER_NAME,
    ensure_exists: bool = True,
) -> Path:
    """Return writable user-specific application data directory.

    On Windows, resolves to `%LOCALAPPDATA%\\ShopeeAffiliateCollector`.
    Never points to `sys._MEIPASS` or the installation directory.
    """
    if not app_name or not app_name.strip():
        raise ValueError("app_name tidak boleh kosong.")

    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            base = Path(local_app_data)
        else:
            base = Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
        base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")

    target_dir = (base / app_name.strip()).resolve()

    # Safety guard: ensure runtime data directory never resolves inside sys._MEIPASS
    meipass = getattr(sys, "_MEIPASS", None)
    if is_frozen() and meipass:
        meipass_path = Path(meipass).resolve()
        if target_dir == meipass_path or meipass_path in target_dir.parents:
            raise RuntimeError(
                "Direktori data pengguna tidak boleh berada di dalam direktori sementara PyInstaller (_MEIPASS)."
            )

    if ensure_exists:
        target_dir.mkdir(parents=True, exist_ok=True)

    return target_dir
