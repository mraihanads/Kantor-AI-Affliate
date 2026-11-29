"""Path resolution utilities supporting both development workspace and PyInstaller frozen EXE."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

APP_DATA_FOLDER_NAME = "ShopeeAffiliateCollector"
APP_DATA_TEST_FOLDER_NAME = "ShopeeAffiliateCollector_Test"
TEST_MODE_ENV_VAR = "SHOPEE_COLLECTOR_TEST_MODE"
TEST_DATA_DIR_ENV_VAR = "SHOPEE_COLLECTOR_TEST_DATA_DIR"


class IsolatedTestPathError(ValueError):
    """Raised when an isolated test runtime path resolves to or escapes into a production location."""


def is_test_mode(explicit: bool | None = None) -> bool:
    """Return True when isolated test mode is explicitly enabled via flag or environment.

    Fails closed if `SHOPEE_COLLECTOR_TEST_DATA_DIR` is set without `SHOPEE_COLLECTOR_TEST_MODE=1`,
    or if `--test-mode` conflicts with an explicitly falsy `SHOPEE_COLLECTOR_TEST_MODE`.
    """
    raw_mode = os.environ.get(TEST_MODE_ENV_VAR, "").strip().lower()
    raw_test_dir = os.environ.get(TEST_DATA_DIR_ENV_VAR, "").strip()

    if explicit is True:
        if raw_mode in {"0", "false", "no", "n", "off"}:
            raise ValueError(
                f"Konfigurasi test mode ambigu: mode test diaktifkan saat {TEST_MODE_ENV_VAR}='{os.environ.get(TEST_MODE_ENV_VAR)}'."
            )
        return True
    if explicit is False:
        return False

    if raw_mode in {"1", "true", "yes", "y", "on"}:
        return True
    if raw_mode in {"", "0", "false", "no", "n", "off"}:
        if raw_test_dir:
            raise ValueError(
                f"Konfigurasi test mode ambigu: {TEST_DATA_DIR_ENV_VAR} diset tanpa {TEST_MODE_ENV_VAR}=1."
            )
        return False
    raise ValueError(
        f"Nilai {TEST_MODE_ENV_VAR} tidak valid: '{os.environ.get(TEST_MODE_ENV_VAR)}'."
    )


def is_reparse_point_or_symlink(path: Path) -> bool:
    """Return True if `path` itself is a symlink or Windows NTFS reparse point / junction."""
    candidate = Path(path)
    try:
        if candidate.is_symlink() or os.path.islink(candidate):
            return True
    except OSError:
        return True

    is_junc_fn = getattr(candidate, "is_junction", None)
    if callable(is_junc_fn):
        try:
            if is_junc_fn():
                return True
        except OSError:
            return True

    try:
        st = os.lstat(candidate)
    except FileNotFoundError:
        return False
    except OSError:
        return True

    if stat.S_ISLNK(st.st_mode):
        return True
    if os.name == "nt":
        file_attrs = getattr(st, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        if file_attrs & reparse_flag:
            return True
    return False


def _resolve_local_data_base() -> Path:
    """Return OS-specific user-local application data root directory."""
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            return Path(local_app_data)
        return Path.home() / "AppData" / "Local"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    return Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")


def _is_same_or_child(candidate: Path, parent: Path) -> bool:
    """Return True if `candidate` equals `parent` or resides inside `parent`."""
    try:
        res_cand = Path(candidate).resolve()
        res_parent = Path(parent).resolve()
    except OSError:
        return False
    return res_cand == res_parent or res_parent in res_cand.parents


def get_production_user_data_dir(
    app_name: str = APP_DATA_FOLDER_NAME,
    ensure_exists: bool = False,
) -> Path:
    """Return the production user data directory (`%LOCALAPPDATA%\\ShopeeAffiliateCollector` on Windows)."""
    if not app_name or not app_name.strip():
        raise ValueError("app_name tidak boleh kosong.")

    target_dir = (_resolve_local_data_base() / app_name.strip()).resolve()
    if ensure_exists:
        target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def get_workspace_production_paths(workspace_dir: Path | None = None) -> tuple[Path, ...]:
    """Return workspace-level paths that must never be touched by isolated test mode."""
    root = Path(workspace_dir).resolve() if workspace_dir is not None else Path(__file__).resolve().parents[1]
    return (
        (root / ".env").resolve(),
        (root / "collector.db").resolve(),
        (root / "collector.db-wal").resolve(),
        (root / "collector.db-shm").resolve(),
        (root / "credentials").resolve(),
        (root / "session").resolve(),
        (root / "logs").resolve(),
        (root / "output").resolve(),
        (root / "config").resolve(),
    )


def assert_not_production_path(
    target_path: Path,
    *,
    production_user_data_dir: Path | None = None,
    production_workspace_dir: Path | None = None,
    context: str = "runtime path",
) -> Path:
    """Fail closed if `target_path` points to production AppData or workspace production artifacts."""
    resolved = Path(target_path).resolve()
    prod_appdata = (
        Path(production_user_data_dir).resolve()
        if production_user_data_dir is not None
        else get_production_user_data_dir(ensure_exists=False)
    )
    if _is_same_or_child(resolved, prod_appdata):
        raise IsolatedTestPathError(
            f"Isolasi test mode gagal ({context}): path '{resolved}' mengarah ke direktori data produksi '{prod_appdata}'."
        )

    ws_root = (
        Path(production_workspace_dir).resolve()
        if production_workspace_dir is not None
        else Path(__file__).resolve().parents[1]
    )
    if resolved == ws_root:
        raise IsolatedTestPathError(
            f"Isolasi test mode gagal ({context}): root data test tidak boleh sama dengan root workspace '{ws_root}'."
        )

    for forbidden in get_workspace_production_paths(ws_root):
        if _is_same_or_child(resolved, forbidden):
            raise IsolatedTestPathError(
                f"Isolasi test mode gagal ({context}): path '{resolved}' mengarah ke artefak workspace produksi '{forbidden}'."
            )

    return resolved


def assert_no_reparse_in_path_components(
    raw_path: Path,
    *,
    base_dir: Path | None = None,
    context: str = "runtime path",
) -> None:
    """Reject symlinks/NTFS junctions on any path component BEFORE `.resolve()` or `..` collapsing."""
    raw = Path(raw_path).expanduser()

    def _scan_uncollapsed(path_obj: Path, initial_anchor: Path | None = None) -> None:
        parts = path_obj.parts
        if not parts:
            return
        if path_obj.is_absolute():
            cur = Path(parts[0])
            start_idx = 1
        elif initial_anchor is not None:
            cur = initial_anchor
            start_idx = 0
        else:
            cur = Path(os.path.abspath(Path.cwd()))
            start_idx = 0
        for part in parts[start_idx:]:
            if part in ("", "."):
                continue
            if part == "..":
                cur = cur.parent
                continue
            cur = cur / part
            if is_reparse_point_or_symlink(cur):
                raise IsolatedTestPathError(
                    f"Isolasi test mode gagal ({context}): symlink/junction tidak diizinkan pada '{cur}'."
                )

    if base_dir is not None and not raw.is_absolute():
        raw_base = Path(base_dir).expanduser()
        _scan_uncollapsed(raw_base)
        abs_base = Path(os.path.abspath(raw_base))
        _scan_uncollapsed(raw, initial_anchor=abs_base)
        joined = abs_base / raw
    else:
        _scan_uncollapsed(raw)
        joined = raw if raw.is_absolute() else (Path(os.path.abspath(Path.cwd())) / raw)

    # Also walk lexically normalized components from drive/root to catch parent reparse points
    norm_abs = Path(os.path.abspath(joined))
    if norm_abs.anchor:
        cur = Path(norm_abs.anchor)
        for part in norm_abs.parts[1:]:
            cur = cur / part
            if is_reparse_point_or_symlink(cur):
                raise IsolatedTestPathError(
                    f"Isolasi test mode gagal ({context}): symlink/junction tidak diizinkan pada '{cur}'."
                )
    elif is_reparse_point_or_symlink(norm_abs):
        raise IsolatedTestPathError(
            f"Isolasi test mode gagal ({context}): symlink/junction tidak diizinkan pada '{norm_abs}'."
        )


def assert_path_within_test_root(
    target_path: Path,
    test_root: Path,
    *,
    production_user_data_dir: Path | None = None,
    production_workspace_dir: Path | None = None,
    context: str = "runtime path",
) -> Path:
    """Ensure `target_path` is neither a production path, a symlink/junction escape, nor outside `test_root`."""
    raw_root = Path(test_root).expanduser()
    assert_no_reparse_in_path_components(raw_root, context="test_root")

    resolved_root = assert_not_production_path(
        raw_root,
        production_user_data_dir=production_user_data_dir,
        production_workspace_dir=production_workspace_dir,
        context="test_root",
    )

    raw_target = Path(target_path).expanduser()
    # Inspect raw path components before full resolution or `..` collapsing
    assert_no_reparse_in_path_components(
        raw_target,
        base_dir=raw_root,
        context=context,
    )
    effective_raw = (
        raw_target
        if raw_target.is_absolute()
        else (Path(os.path.abspath(raw_root)) / raw_target)
    )

    resolved_target = assert_not_production_path(
        effective_raw,
        production_user_data_dir=production_user_data_dir,
        production_workspace_dir=production_workspace_dir,
        context=context,
    )
    if not _is_same_or_child(resolved_target, resolved_root):
        raise IsolatedTestPathError(
            f"Isolasi test mode gagal ({context}): path '{resolved_target}' harus berada di dalam direktori test '{resolved_root}'."
        )
    return resolved_target


def validate_runtime_path_safety(
    target_path: str | Path,
    *,
    test_mode: bool | None = None,
    allowed_root_dir: Path | None = None,
    base_dir: Path | None = None,
    check_existing_tree: bool = False,
    context: str = "runtime path",
) -> Path:
    """Validate and resolve a runtime path, enforcing isolated test-root & non-reparse guards when in test mode."""
    raw_target = Path(target_path).expanduser()
    active_test_mode = is_test_mode(test_mode)
    if not active_test_mode:
        effective = (
            (Path(base_dir).expanduser() / raw_target)
            if (not raw_target.is_absolute() and base_dir is not None)
            else raw_target
        )
        return effective.resolve()

    effective_root = (
        Path(allowed_root_dir).expanduser()
        if allowed_root_dir is not None
        else get_test_user_data_dir(ensure_exists=False)
    )
    rel_base = base_dir if base_dir is not None else effective_root
    if not raw_target.is_absolute():
        assert_no_reparse_in_path_components(
            raw_target,
            base_dir=rel_base,
            context=context,
        )
        candidate = Path(os.path.abspath(Path(rel_base).expanduser())) / raw_target
    else:
        candidate = raw_target

    resolved = assert_path_within_test_root(
        candidate,
        effective_root,
        context=context,
    )
    if check_existing_tree:
        assert_directory_tree_no_reparse_points(resolved, context=context)
    return resolved


def assert_directory_tree_no_reparse_points(
    directory: Path,
    *,
    context: str = "directory",
) -> None:
    """Reject any symlink or NTFS junction inside an existing directory tree before traversal or deletion."""
    root = Path(directory)
    if not root.exists() and not is_reparse_point_or_symlink(root):
        return
    if is_reparse_point_or_symlink(root):
        raise IsolatedTestPathError(
            f"Operasi ditolak ({context}): symlink/junction terdeteksi pada '{root}'."
        )
    if not root.is_dir():
        return

    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    entry_path = Path(entry.path)
                    if is_reparse_point_or_symlink(entry_path):
                        raise IsolatedTestPathError(
                            f"Operasi ditolak ({context}): symlink/junction terdeteksi pada '{entry_path}'."
                        )
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry_path)
        except IsolatedTestPathError:
            raise
        except OSError as exc:
            raise IsolatedTestPathError(
                f"Gagal memverifikasi integritas direktori ({context}) pada '{current}': {exc}"
            ) from exc


def get_test_user_data_dir(
    test_data_dir: str | Path | None = None,
    ensure_exists: bool = True,
) -> Path:
    """Return isolated user data directory for test mode, never pointing to production data or `_MEIPASS`."""
    raw_override = (
        str(test_data_dir).strip()
        if test_data_dir is not None and str(test_data_dir).strip()
        else os.environ.get(TEST_DATA_DIR_ENV_VAR, "").strip()
    )
    if raw_override:
        raw_target = Path(raw_override).expanduser()
    else:
        raw_target = _resolve_local_data_base() / APP_DATA_TEST_FOLDER_NAME

    assert_no_reparse_in_path_components(raw_target, context="test_data_dir")

    target_dir = raw_target.resolve()

    meipass = getattr(sys, "_MEIPASS", None)
    if is_frozen() and meipass:
        meipass_path = Path(meipass).resolve()
        if _is_same_or_child(target_dir, meipass_path):
            raise RuntimeError(
                "Direktori data test tidak boleh berada di dalam direktori sementara PyInstaller (_MEIPASS)."
            )

    assert_not_production_path(target_dir, context="test_data_dir")

    if ensure_exists:
        target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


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
    *,
    test_mode: bool | None = None,
    test_data_dir: str | Path | None = None,
) -> Path:
    """Return writable user-specific application data directory.

    On Windows, resolves to `%LOCALAPPDATA%\\ShopeeAffiliateCollector` in normal mode,
    or `%LOCALAPPDATA%\\ShopeeAffiliateCollector_Test` (or `SHOPEE_COLLECTOR_TEST_DATA_DIR`)
    when isolated test mode is active.
    Never points to `sys._MEIPASS` or the installation directory.
    """
    if not app_name or not app_name.strip():
        raise ValueError("app_name tidak boleh kosong.")

    if is_test_mode(test_mode):
        return get_test_user_data_dir(
            test_data_dir=test_data_dir,
            ensure_exists=ensure_exists,
        )

    target_dir = (_resolve_local_data_base() / app_name.strip()).resolve()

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
