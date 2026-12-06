"""FFmpeg video assembly and storyboard grid utilities for Agent Vino."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import Sequence

from utils.exceptions import CollectorError


class VideoEditorError(CollectorError):
    """Raised when FFmpeg or image processing fails during video assembly."""


def resolve_ffmpeg_executable() -> str:
    """Resolve FFmpeg executable from bundled `imageio-ffmpeg` or system PATH."""
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return str(exe)
    except Exception:
        pass
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return sys_ffmpeg
    raise VideoEditorError(
        "FFmpeg tidak ditemukan. Pastikan paket `imageio-ffmpeg` terinstal."
    )


def crop_storyboard_grid(
    grid_image_path: Path | str,
    output_dir: Path | str,
    *,
    prefix: str = "scene",
) -> list[Path]:
    """Split a 2x2 storyboard grid image from Sasa into 4 individual scene PNG files."""
    from PIL import Image

    src = Path(grid_image_path).resolve()
    if not src.exists() or not src.is_file():
        raise VideoEditorError(f"Gambar storyboard tidak ditemukan: {src}")

    out_root = Path(output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    try:
        with Image.open(src) as img:
            width, height = img.size
            if width < 4 or height < 4:
                raise VideoEditorError(f"Ukuran gambar storyboard terlalu kecil: {width}x{height}")
            half_w = width // 2
            half_h = height // 2
            boxes = [
                (0, 0, half_w, half_h),
                (half_w, 0, width, half_h),
                (0, half_h, half_w, height),
                (half_w, half_h, width, height),
            ]
            paths: list[Path] = []
            for idx, box in enumerate(boxes, start=1):
                panel = img.crop(box).convert("RGB")
                dest = out_root / f"{prefix}_{idx}.png"
                panel.save(dest, format="PNG")
                paths.append(dest)
            return paths
    except VideoEditorError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise VideoEditorError(f"Gagal memotong grid storyboard: {exc}") from exc


def create_ken_burns_clip(
    image_path: Path | str,
    output_path: Path | str,
    *,
    duration_sec: float = 2.5,
    width: int = 720,
    height: int = 1280,
    fps: int = 30,
    ffmpeg_exe: str | None = None,
    logger: logging.Logger | None = None,
) -> Path:
    """Animate a still scene image into a smooth 9:16 vertical MP4 clip using FFmpeg."""
    src = Path(image_path).resolve()
    if not src.exists() or not src.is_file():
        raise VideoEditorError(f"Gambar scene tidak ditemukan: {src}")

    dest = Path(output_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    exe = ffmpeg_exe or resolve_ffmpeg_executable()
    log = logger or logging.getLogger(__name__)

    frames = max(15, int(round(duration_sec * fps)))
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},"
        f"zoompan=z='min(zoom+0.0012,1.12)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps},"
        "format=yuv420p"
    )
    cmd = [
        exe,
        "-y",
        "-loop",
        "1",
        "-i",
        str(src),
        "-vf",
        vf,
        "-t",
        f"{duration_sec:.2f}",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not dest.exists() or dest.stat().st_size <= 0:
        log.error(f"FFmpeg Ken Burns gagal: {proc.stderr[-500:]}")
        raise VideoEditorError(
            f"FFmpeg gagal membuat klip dari gambar '{src.name}'."
        )
    return dest


def write_srt_from_script(
    script_text: str,
    output_srt_path: Path | str,
    *,
    total_duration_sec: float = 10.0,
) -> Path | None:
    """Create a timed .srt subtitle file from Sasa's VO script."""
    clean = " ".join((script_text or "").split()).strip()
    if not clean:
        return None
    words = clean.split(" ")
    chunks: list[str] = []
    chunk_size = 5
    for i in range(0, len(words), chunk_size):
        chunks.append(" ".join(words[i : i + chunk_size]))
    if not chunks:
        return None

    dest = Path(output_srt_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    step = max(0.8, total_duration_sec / len(chunks))

    def _fmt(sec: float) -> str:
        ms = int(round(sec * 1000))
        h = ms // 3_600_000
        ms %= 3_600_000
        m = ms // 60_000
        ms %= 60_000
        s = ms // 1000
        ms %= 1000
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    lines: list[str] = []
    for idx, text in enumerate(chunks, start=1):
        start_s = (idx - 1) * step
        end_s = min(total_duration_sec, idx * step)
        lines.append(f"{idx}\n{_fmt(start_s)} --> {_fmt(end_s)}\n{text}\n")
    dest.write_text("\n".join(lines), encoding="utf-8")
    return dest


def merge_video_clips(
    clip_paths: Sequence[Path | str],
    output_path: Path | str,
    *,
    audio_path: Path | str | None = None,
    ffmpeg_exe: str | None = None,
    logger: logging.Logger | None = None,
) -> Path:
    """Concatenate scene MP4 clips (and optional audio track) into a single MP4."""
    valid_clips = [Path(p).resolve() for p in clip_paths if Path(p).exists()]
    if not valid_clips:
        raise VideoEditorError("Tidak ada klip video yang dapat digabungkan.")

    dest = Path(output_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    exe = ffmpeg_exe or resolve_ffmpeg_executable()
    log = logger or logging.getLogger(__name__)

    concat_file = dest.parent / f"{dest.stem}_concat.txt"
    concat_lines = [
        "file '{}'".format(str(p).replace("'", "'\\''")) for p in valid_clips
    ]
    concat_file.write_text("\n".join(concat_lines), encoding="utf-8")

    try:
        cmd: list[str] = [
            exe,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_file),
        ]
        has_audio = audio_path is not None and Path(audio_path).exists()
        if has_audio:
            cmd.extend(["-i", str(Path(audio_path).resolve()), "-shortest"])
        cmd.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-pix_fmt",
                "yuv420p",
            ]
        )
        if has_audio:
            cmd.extend(["-c:a", "aac", "-b:a", "128k"])
        else:
            cmd.append("-an")
        cmd.extend(["-movflags", "+faststart", str(dest)])

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not dest.exists() or dest.stat().st_size <= 0:
            log.error(f"FFmpeg merge gagal: {proc.stderr[-500:]}")
            raise VideoEditorError("FFmpeg gagal menggabungkan klip video.")
        return dest
    finally:
        concat_file.unlink(missing_ok=True)
