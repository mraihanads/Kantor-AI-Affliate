"""Tests for Agent Vino (Google Flow client, Storyboard crop, FFmpeg merge, and GUI)."""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Any

from PIL import Image

from integrations.google_drive import DriveFolderInfo, DriveUploadResult
from integrations.google_sheets import KANTOR_HEADERS
from integrations.video_editor import (
    create_ken_burns_clip,
    crop_storyboard_grid,
    merge_video_clips,
    resolve_ffmpeg_executable,
    write_srt_from_script,
)
from integrations.vino_agent import VinoAgentRunner
from integrations.vino_flow_client import VinoFlowClient


def _make_png_bytes(width: int = 160, height: int = 90, color: tuple[int, int, int] = (220, 80, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


class _FakeSheetsClient:
    def __init__(self, rows: list[list[str]]) -> None:
        self.rows = [list(r) for r in rows]
        self.updates: list[tuple[int, dict[str, Any]]] = []

    def ensure_kantor_worksheet(self, spreadsheet_id: str) -> None:
        return None

    def read_kantor_rows(self, spreadsheet_id: str) -> list[list[str]]:
        return [list(r) for r in self.rows]

    def update_kantor_cells(
        self,
        spreadsheet_id: str,
        row_num: int,
        updates: dict[str, Any],
        col_map: dict[str, int],
    ) -> None:
        self.updates.append((row_num, dict(updates)))
        row = self.rows[row_num - 1]
        for k, v in updates.items():
            idx = col_map[k.lower()]
            while len(row) <= idx:
                row.append("")
            row[idx] = str(v)


class _FakeDriveClient:
    def __init__(self, grid_bytes: bytes) -> None:
        self.grid_bytes = grid_bytes
        self.uploaded_videos: list[tuple[str, str, str]] = []
        self.uploaded_images: list[tuple[str, str, str]] = []

    def download_image_bytes(self, url_or_id: str) -> tuple[str, bytes]:
        return "image/png", self.grid_bytes

    def ensure_subfolder(self, parent_folder_id: str, subfolder_name: str) -> DriveFolderInfo:
        return DriveFolderInfo(
            folder_id=f"sub_{subfolder_name.lower().replace(' ', '_')}",
            name=subfolder_name,
            created=False,
        )

    def upload_image_bytes(
        self,
        *,
        image_bytes: bytes,
        file_name: str,
        folder_id: str,
        mime_type: str = "image/png",
    ) -> DriveUploadResult:
        assert len(image_bytes) > 0
        self.uploaded_images.append((file_name, folder_id, mime_type))
        return DriveUploadResult(
            file_id="sb_file_999",
            file_name=file_name,
            web_view_link="https://drive.google.com/file/d/sb_file_999/view",
        )

    def upload_video_file(
        self,
        *,
        local_path: Path | str,
        file_name: str,
        folder_id: str,
        mime_type: str = "video/mp4",
    ) -> DriveUploadResult:
        p = Path(local_path)
        assert p.exists() and p.stat().st_size > 0
        self.uploaded_videos.append((file_name, folder_id, mime_type))
        return DriveUploadResult(
            file_id="vid_file_123",
            file_name=file_name,
            web_view_link="https://drive.google.com/file/d/vid_file_123/view",
        )


def test_vino_flow_client_session_and_mocked_generate(tmp_path: Path) -> None:
    session_root = tmp_path / "session"

    def _fake_login(on_progress: Any) -> bool:
        (session_root / "flow_profile" / "Default").mkdir(parents=True, exist_ok=True)
        (session_root / "flow_profile" / "Default" / "Preferences").write_text("{}", encoding="utf-8")
        return True

    def _fake_generate(**kwargs: Any) -> Path:
        out = Path(kwargs["output_path"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        return out

    client = VinoFlowClient(
        session_root=session_root,
        login_fn=_fake_login,
        credits_fn=lambda: 850,
        generate_clip_fn=_fake_generate,
    )
    assert client.has_saved_session() is False
    assert client.login_interactive() is True
    assert client.has_saved_session() is True
    assert client.get_session_info().session_saved is True
    assert client.check_credits() == 850

    res = client.generate_video_clip(
        prompt="Showcase skincare bottle in bright warm lighting",
        output_path=tmp_path / "out" / "clip.mp4",
    )
    assert res.output_path.exists()


def test_video_editor_crop_ken_burns_srt_and_merge(tmp_path: Path) -> None:
    exe = resolve_ffmpeg_executable()
    assert Path(exe).exists()

    grid_path = tmp_path / "grid.png"
    grid_path.write_bytes(_make_png_bytes(320, 180))

    frames = crop_storyboard_grid(grid_path, tmp_path / "frames", prefix="test")
    assert len(frames) == 4
    assert all(f.exists() for f in frames)

    clip1 = create_ken_burns_clip(frames[0], tmp_path / "c1.mp4", duration_sec=0.8, width=360, height=640, fps=15)
    clip2 = create_ken_burns_clip(frames[1], tmp_path / "c2.mp4", duration_sec=0.8, width=360, height=640, fps=15)
    merged = merge_video_clips([clip1, clip2], tmp_path / "final.mp4")
    assert merged.exists() and merged.stat().st_size > 1000

    srt = write_srt_from_script("Cek produk ini sekarang di keranjang kuning ya kak!", tmp_path / "sub.srt")
    assert srt is not None and "-->" in srt.read_text(encoding="utf-8")


def test_vino_agent_runner_google_flow_mode_and_sheets_update(tmp_path: Path) -> None:
    row = [""] * len(KANTOR_HEADERS)
    idx_map = {h.lower(): i for i, h in enumerate(KANTOR_HEADERS)}
    row[idx_map["id"]] = "vid001"
    row[idx_map["produk"]] = "Serum Wajah Glowing"
    row[idx_map["script"]] = "Kulit kusam? Pakai serum ini tiap pagi, cek keranjang kuning!"
    row[idx_map["storyboard"]] = "https://drive.google.com/file/d/sb001/view"
    row[idx_map["prompt flow"]] = "Scene 1: Hand holding serum bottle\nScene 2: Dropper close up"
    row[idx_map["status"]] = "Script"

    sheets = _FakeSheetsClient([list(KANTOR_HEADERS), row])
    drive = _FakeDriveClient(_make_png_bytes(320, 180))

    session_root = tmp_path / "session"
    (session_root / "flow_profile" / "Default").mkdir(parents=True, exist_ok=True)
    (session_root / "flow_profile" / "Default" / "Preferences").write_text("{}", encoding="utf-8")

    # Use real FFmpeg clips inside the fake Flow generator so merge_video_clips produces a valid MP4
    def _fake_flow_clip(**kwargs: Any) -> Path:
        ref = kwargs.get("start_frame") or (kwargs.get("refs") or [None])[0]
        return create_ken_burns_clip(
            ref,
            kwargs["output_path"],
            duration_sec=0.6,
            width=360,
            height=640,
            fps=15,
        )

    flow_client = VinoFlowClient(session_root=session_root, generate_clip_fn=_fake_flow_clip)
    runner = VinoAgentRunner(
        sheets_client=sheets,  # type: ignore[arg-type]
        drive_client=drive,  # type: ignore[arg-type]
        flow_client=flow_client,
        output_root=tmp_path / "output",
        logger=logging.getLogger("test_vino"),
    )

    summary = runner.process_pending_rows(
        "sheet_123",
        drive_folder_id="folder_root_123",
        use_google_flow=True,
        fallback_to_ffmpeg=True,
    )
    assert summary.total_script_pending == 1
    assert summary.videos_completed == 1
    assert summary.flow_generated == 1
    assert summary.errors == []
    assert drive.uploaded_videos == [("vid001_final.mp4", "sub_siap_posting", "video/mp4")]
    assert sheets.updates[-1][1]["status"] == "Siap Posting"
    assert "drive.google.com" in sheets.updates[-1][1]["link video"]


def test_vino_agent_runner_ffmpeg_fallback_when_flow_not_logged_in(tmp_path: Path) -> None:
    row = [""] * len(KANTOR_HEADERS)
    idx_map = {h.lower(): i for i, h in enumerate(KANTOR_HEADERS)}
    row[idx_map["id"]] = "vid002"
    row[idx_map["produk"]] = "Tas Selempang Mini"
    row[idx_map["script"]] = "Tas simpel muat banyak, buruan cek keranjang kuning!"
    row[idx_map["storyboard"]] = "https://drive.google.com/file/d/sb002/view"
    row[idx_map["foto produk"]] = "https://drive.google.com/file/d/foto002/view"
    row[idx_map["status"]] = "Script"

    sheets = _FakeSheetsClient([list(KANTOR_HEADERS), row])
    drive = _FakeDriveClient(_make_png_bytes(320, 180))
    flow_client = VinoFlowClient(session_root=tmp_path / "empty_session")

    runner = VinoAgentRunner(
        sheets_client=sheets,  # type: ignore[arg-type]
        drive_client=drive,  # type: ignore[arg-type]
        flow_client=flow_client,
        output_root=tmp_path / "output",
        logger=logging.getLogger("test_vino_fallback"),
    )

    summary = runner.process_pending_rows(
        "sheet_123",
        drive_folder_id="folder_root_123",
        use_google_flow=True,
        fallback_to_ffmpeg=True,
    )
    assert summary.videos_completed == 1
    assert summary.ffmpeg_fallback_generated == 1
    assert summary.flow_generated == 0
    assert drive.uploaded_videos[0][0] == "vid002_final.mp4"


def test_vino_agent_runner_generates_mandatory_storyboard_via_flow_when_missing(tmp_path: Path) -> None:
    row = [""] * len(KANTOR_HEADERS)
    idx_map = {h.lower(): i for i, h in enumerate(KANTOR_HEADERS)}
    row[idx_map["id"]] = "vid003"
    row[idx_map["produk"]] = "Tas Bahu Kulit"
    row[idx_map["script"]] = "Tas cakep buat harian, cek keranjang kuning!"
    row[idx_map["prompt storyboard"]] = "Clean white studio product photo of the brown bag"
    row[idx_map["storyboard"]] = ""
    row[idx_map["foto produk"]] = "https://drive.google.com/file/d/foto003/view"
    row[idx_map["status"]] = "Script"

    sheets = _FakeSheetsClient([list(KANTOR_HEADERS), row])
    drive = _FakeDriveClient(_make_png_bytes(160, 160))

    session_root = tmp_path / "session"
    (session_root / "flow_profile" / "Default").mkdir(parents=True, exist_ok=True)
    (session_root / "flow_profile" / "Default" / "Preferences").write_text("{}", encoding="utf-8")

    def _fake_image(**kwargs: Any) -> Path:
        out = Path(kwargs["output_path"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(_make_png_bytes(180, 320))
        return out

    def _fake_flow_clip(**kwargs: Any) -> Path:
        ref = kwargs.get("start_frame") or (kwargs.get("refs") or [None])[0]
        return create_ken_burns_clip(
            ref,
            kwargs["output_path"],
            duration_sec=0.6,
            width=360,
            height=640,
            fps=15,
        )

    flow_client = VinoFlowClient(
        session_root=session_root,
        generate_image_fn=_fake_image,
        generate_clip_fn=_fake_flow_clip,
    )
    runner = VinoAgentRunner(
        sheets_client=sheets,  # type: ignore[arg-type]
        drive_client=drive,  # type: ignore[arg-type]
        flow_client=flow_client,
        output_root=tmp_path / "output",
        logger=logging.getLogger("test_vino_sb"),
    )

    summary = runner.process_pending_rows(
        "sheet_123",
        drive_folder_id="folder_root_123",
        use_google_flow=True,
        fallback_to_ffmpeg=True,
        require_storyboard=True,
    )
    assert summary.videos_completed == 1
    assert summary.flow_generated == 1
    assert drive.uploaded_images == [("vid003_storyboard.png", "sub_storyboard", "image/png")]
    assert any("storyboard" in u[1] for u in sheets.updates)
    assert drive.uploaded_videos == [("vid003_final.mp4", "sub_siap_posting", "video/mp4")]
