"""Agent Vino: Video Generator integrating Google Flow, Storyboard frames, and FFmpeg."""

from __future__ import annotations

import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from integrations.google_auth import sanitize_google_error
from integrations.google_drive import GoogleDriveClient
from integrations.google_sheets import KANTOR_HEADERS, GoogleSheetsClient
from integrations.video_editor import (
    create_ken_burns_clip,
    crop_storyboard_grid,
    merge_video_clips,
    write_srt_from_script,
)
from integrations.vino_flow_client import (
    GoogleFlowGenerationError,
    GoogleFlowSessionError,
    VinoFlowClient,
)
from utils.exceptions import GoogleIntegrationError


@dataclass
class VinoRunSummary:
    """Summary of an Agent Vino video generation batch."""

    total_script_pending: int = 0
    videos_completed: int = 0
    flow_generated: int = 0
    ffmpeg_fallback_generated: int = 0
    skipped_or_remaining: int = 0
    errors: list[str] = field(default_factory=list)


class VinoAgentRunner:
    """Processes `Papan Kerja` rows in status `Script` into final MP4 videos."""

    def __init__(
        self,
        *,
        sheets_client: GoogleSheetsClient,
        drive_client: GoogleDriveClient,
        flow_client: VinoFlowClient,
        output_root: Path,
        logger: logging.Logger | None = None,
    ) -> None:
        self.sheets_client = sheets_client
        self.drive_client = drive_client
        self.flow_client = flow_client
        self.output_root = Path(output_root).resolve()
        self.logger = logger or logging.getLogger(__name__)

    @staticmethod
    def _build_header_map(header_row: list[str]) -> dict[str, int]:
        mapping: dict[str, int] = {}
        for idx, val in enumerate(header_row):
            norm = str(val or "").strip().lower()
            if norm and norm not in mapping:
                mapping[norm] = idx
        if not mapping:
            for idx, val in enumerate(KANTOR_HEADERS):
                mapping[val.lower()] = idx
        return mapping

    @staticmethod
    def _cell(row: list[str], col_map: dict[str, int], name: str) -> str:
        idx = col_map.get(name.lower())
        if idx is None or idx >= len(row):
            return ""
        return str(row[idx] or "").strip()

    @staticmethod
    def _safe_id(raw: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", (raw or "").strip())
        return cleaned.strip("_") or "video_item"

    @staticmethod
    def _extract_scene_prompts(prompt_flow: str, produk: str, count: int) -> list[str]:
        """Extract per-scene prompts or repeat/adapt `Prompt Flow` cleanly."""
        base = (prompt_flow or "").strip()
        if not base:
            base = f"Vertical 9:16 UGC product showcase video for {produk}, bright warm aesthetic."
        scene_matches = re.findall(r"(?:^|\n)\s*Scene\s*\d+\s*:\s*(.+)", base, flags=re.IGNORECASE)
        if len(scene_matches) >= 2:
            prompts = [m.strip() for m in scene_matches[:count] if m.strip()]
            if prompts:
                return prompts
        return [base]

    def _download_reference_frames(
        self,
        *,
        spreadsheet_id: str,
        row_num: int,
        col_map: dict[str, int],
        row_dir: Path,
        row_id: str,
        produk: str,
        storyboard_url: str,
        prompt_storyboard: str,
        foto_url: str,
        drive_folder_id: str,
        flow_available: bool,
        require_storyboard: bool,
        use_full_grid: bool = True,
        on_progress: Callable[[str], None] | None = None,
    ) -> list[Path]:
        """Ensure a Storyboard image exists (generating via Flow Nano Banana 2 if missing) and return frames."""
        from PIL import Image

        frames_dir = row_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)

        if storyboard_url and storyboard_url.lower().startswith("http"):
            try:
                mime, sb_bytes = self.drive_client.download_image_bytes(storyboard_url)
                ext = "jpg" if "jpeg" in mime else "png"
                sb_path = row_dir / f"{row_id}_storyboard.{ext}"
                sb_path.write_bytes(sb_bytes)
                with Image.open(sb_path) as sb_img:
                    w, h = sb_img.size
                if not use_full_grid and h > 0 and (w / h) >= 1.55:
                    return crop_storyboard_grid(sb_path, frames_dir, prefix=f"{row_id}_scene")
                return [sb_path]
            except Exception as exc:  # noqa: BLE001
                self.logger.warning(f"Storyboard {row_id} gagal diunduh: {exc}")

        if not foto_url:
            raise GoogleIntegrationError(f"{row_id}: Storyboard dan Foto Produk kosong.")

        mime, img_bytes = self.drive_client.download_image_bytes(foto_url)
        ext = "jpg" if "jpeg" in mime else "png"
        photo_path = frames_dir / f"{row_id}_product.{ext}"
        photo_path.write_bytes(img_bytes)

        if flow_available:
            sb_prompt = (prompt_storyboard or "").strip() or (
                f"One single clean studio product photograph of {produk} isolated on a pure white minimalist background, "
                "exact product shape, color, and label from the reference photo, crisp studio lighting, NO grid, NO text overlays."
            )
            if on_progress:
                on_progress(f"Vino membuat gambar Storyboard {row_id} via Google Flow (0 kredit)...")
            sb_out = self.flow_client.generate_storyboard_image(
                prompt=sb_prompt,
                output_path=row_dir / f"{row_id}_storyboard.png",
                ref_image=photo_path,
                on_progress=on_progress,
            )
            # Delete raw downloaded product image immediately after Storyboard generation
            photo_path.unlink(missing_ok=True)
            if drive_folder_id and "storyboard" in col_map:
                try:
                    sb_folder = self.drive_client.ensure_subfolder(drive_folder_id, "Storyboard")
                    up_sb = self.drive_client.upload_image_bytes(
                        image_bytes=sb_out.read_bytes(),
                        file_name=f"{row_id}_storyboard.png",
                        folder_id=sb_folder.folder_id,
                        mime_type="image/png",
                    )
                    self.sheets_client.update_kantor_cells(
                        spreadsheet_id,
                        row_num,
                        {"storyboard": up_sb.web_view_link},
                        col_map,
                    )
                except Exception as exc:  # noqa: BLE001
                    self.logger.warning(f"Upload Storyboard {row_id} ke Drive dilewati: {exc}")
            with Image.open(sb_out) as sb_img:
                w, h = sb_img.size
            if not use_full_grid and h > 0 and (w / h) >= 1.55:
                return crop_storyboard_grid(sb_out, frames_dir, prefix=f"{row_id}_scene")
            return [sb_out]

        if require_storyboard:
            raise GoogleFlowSessionError(
                f"{row_id}: Storyboard wajib ada sebelum buat video. Login Google agar Vino bisa generate Storyboard via Flow (0 kredit)."
            )

        return [photo_path]

    def process_pending_rows(
        self,
        spreadsheet_id: str,
        *,
        drive_folder_id: str = "",
        use_google_flow: bool = True,
        fallback_to_ffmpeg: bool = False,
        require_storyboard: bool = True,
        max_videos: int = 10,
        target_row_num: int | None = None,
        flow_model: str = "Omni 1.2 Flash",
        flow_ratio: str = "9:16",
        on_progress: Callable[[str], None] | None = None,
        on_agent_status: Callable[[str, str], None] | None = None,
    ) -> VinoRunSummary:
        """Process all `Papan Kerja` rows in status `Script` without `Link Video`."""
        summary = VinoRunSummary()
        self.sheets_client.ensure_kantor_worksheet(spreadsheet_id)
        rows = self.sheets_client.read_kantor_rows(spreadsheet_id)
        if len(rows) < 2:
            return summary

        col_map = self._build_header_map(rows[0])
        pending: list[tuple[int, list[str], str]] = []
        for idx, raw_row in enumerate(rows[1:], start=2):
            if target_row_num is not None and idx != target_row_num:
                continue
            row_vals = list(raw_row)
            status = self._cell(row_vals, col_map, "status").lower()
            if status != "script":
                continue
            if self._cell(row_vals, col_map, "link video"):
                continue
            summary.total_script_pending += 1
            row_id = self._safe_id(self._cell(row_vals, col_map, "id") or f"baris_{idx}")
            pending.append((idx, row_vals, row_id))

        if not pending:
            return summary

        def _emit(msg: str) -> None:
            if on_agent_status is not None:
                on_agent_status("vino", msg)
            if msg and on_progress is not None:
                on_progress(msg)

        flow_available = use_google_flow and self.flow_client.has_saved_session()
        if use_google_flow and not flow_available and not fallback_to_ffmpeg:
            raise GoogleFlowSessionError(
                "Sesi Google Flow belum ada. Klik 'Login Google Flow' atau aktifkan fallback FFmpeg."
            )

        processed = 0
        try:
            for row_num, row_vals, row_id in pending:
                if processed >= max_videos:
                    summary.skipped_or_remaining += 1
                    continue
                processed += 1

                produk = self._cell(row_vals, col_map, "produk") or row_id
                prompt_flow = self._cell(row_vals, col_map, "prompt flow")
                prompt_storyboard = self._cell(row_vals, col_map, "prompt storyboard")
                script_vo = self._cell(row_vals, col_map, "script")
                storyboard_url = self._cell(row_vals, col_map, "storyboard")
                foto_url = self._cell(row_vals, col_map, "foto produk")

                row_dir = self.output_root / "videos" / row_id
                row_dir.mkdir(parents=True, exist_ok=True)

                try:
                    _emit(f"Vino menyiapkan Storyboard & frame {row_id}...")
                    frames = self._download_reference_frames(
                        spreadsheet_id=spreadsheet_id,
                        row_num=row_num,
                        col_map=col_map,
                        row_dir=row_dir,
                        row_id=row_id,
                        produk=produk,
                        storyboard_url=storyboard_url,
                        prompt_storyboard=prompt_storyboard,
                        foto_url=foto_url,
                        drive_folder_id=drive_folder_id,
                        flow_available=flow_available,
                        require_storyboard=require_storyboard,
                        use_full_grid=flow_available,
                        on_progress=_emit,
                    )

                    clips: list[Path] = []
                    used_flow = False
                    if flow_available:
                        try:
                            scene_prompts = self._extract_scene_prompts(
                                prompt_flow, produk, len(frames)
                            )
                            if len(scene_prompts) == 1:
                                _emit(f"Vino generate video Google Flow untuk {row_id}...")
                                res = self.flow_client.generate_video_clip(
                                    prompt=scene_prompts[0],
                                    output_path=row_dir / f"{row_id}_flow.mp4",
                                    refs=[frames[0]],
                                    ratio=flow_ratio,
                                    model=flow_model,
                                    duration=None,
                                    on_progress=_emit,
                                )
                                clips.append(res.output_path)
                            else:
                                for s_idx, s_prompt in enumerate(scene_prompts, start=1):
                                    frame = frames[min(s_idx - 1, len(frames) - 1)]
                                    _emit(f"Vino generate scene {s_idx}/{len(scene_prompts)} di Flow ({row_id})...")
                                    res = self.flow_client.generate_video_clip(
                                        prompt=s_prompt,
                                        output_path=row_dir / f"{row_id}_flow_s{s_idx}.mp4",
                                        start_frame=frame,
                                        ratio=flow_ratio,
                                        model=flow_model,
                                        on_progress=_emit,
                                    )
                                    clips.append(res.output_path)
                            used_flow = True
                            summary.flow_generated += 1
                        except (GoogleFlowSessionError, GoogleFlowGenerationError) as flow_exc:
                            if not fallback_to_ffmpeg:
                                raise
                            self.logger.warning(
                                f"Google Flow gagal pada {row_id}, fallback ke FFmpeg Storyboard: {flow_exc}"
                            )
                            _emit(f"Flow bermasalah ({row_id}): {flow_exc} -> beralih ke Storyboard FFmpeg...")

                    if not clips:
                        _emit(f"Vino merender klip Storyboard FFmpeg untuk {row_id}...")
                        for s_idx, frame in enumerate(frames, start=1):
                            clip_path = create_ken_burns_clip(
                                frame,
                                row_dir / f"{row_id}_kb_{s_idx}.mp4",
                                duration_sec=2.5,
                                logger=self.logger,
                            )
                            clips.append(clip_path)
                        summary.ffmpeg_fallback_generated += 1

                    if script_vo:
                        write_srt_from_script(
                            script_vo,
                            row_dir / f"{row_id}.srt",
                            total_duration_sec=max(5.0, len(clips) * 2.5),
                        )

                    final_mp4 = row_dir / f"{row_id}_final.mp4"
                    if len(clips) == 1:
                        final_mp4 = clips[0]
                    else:
                        _emit(f"Vino menggabungkan {len(clips)} klip menjadi MP4 final ({row_id})...")
                        final_mp4 = merge_video_clips(
                            clips,
                            final_mp4,
                            logger=self.logger,
                        )

                    video_link = str(final_mp4)
                    if drive_folder_id:
                        _emit(f"Vino mengunggah {row_id}_final.mp4 ke Drive 'Siap Posting'...")
                        siap_folder = self.drive_client.ensure_subfolder(
                            drive_folder_id, "Siap Posting"
                        )
                        up_res = self.drive_client.upload_video_file(
                            local_path=final_mp4,
                            file_name=f"{row_id}_final.mp4",
                            folder_id=siap_folder.folder_id,
                        )
                        video_link = up_res.web_view_link

                    self.sheets_client.update_kantor_cells(
                        spreadsheet_id,
                        row_num,
                        {
                            "link video": video_link,
                            "status": "Siap Posting",
                        },
                        col_map,
                    )
                    if drive_folder_id:
                        # Clean up local temporary frames, storyboard, and video once uploaded to Drive
                        shutil.rmtree(row_dir, ignore_errors=True)
                    summary.videos_completed += 1
                    mode_tag = "Google Flow" if used_flow else "Storyboard FFmpeg"
                    _emit(f"Selesai ({mode_tag}): {row_id} -> Siap Posting")
                except Exception as exc:  # noqa: BLE001
                    safe_err = sanitize_google_error(exc)
                    summary.errors.append(f"{row_id}: {safe_err}")
                    self.logger.error(f"Agent Vino gagal pada {row_id}: {safe_err}")
        finally:
            _emit("")

        return summary
