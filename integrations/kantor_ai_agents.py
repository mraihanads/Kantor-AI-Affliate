"""Kantor AI Gemini agents (Raka, Sasa, Vino) ported from Apps Script to Python."""

from __future__ import annotations

import base64
import json
import logging
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from integrations.google_auth import sanitize_google_error
from integrations.google_drive import GoogleDriveClient
from integrations.google_sheets import KANTOR_HEADERS, GoogleSheetsClient
from utils.exceptions import GoogleIntegrationError

_GEMINI_KEY_RE = re.compile(r"AIza[0-9A-Za-z\-_]{20,}")

MODEL_DEFAULT = "gemini-3.8-flash"
MODEL_CADANGAN = (
    "gemini-3.8-flash",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
)

INSTRUKSI_RAKA = "\n".join(
    [
        'Kamu Raka, agent riset produk di tim "Kantor AI" (Shopee Affiliate lewat video pendek). Bahasa Indonesia.',
        "Kamu menerima gambar produk (biasanya screenshot kartu produk dari Shopee Affiliate Portal) dan judul produk.",
        "Isi data HANYA dari yang terlihat di gambar atau tertulis di judul. Jangan menebak.",
        "- harga: angka rupiah yang terlihat, tanpa titik/Rp (contoh 140000). Kalau tidak terlihat: 0.",
        '- komisi: persen yang terlihat, contoh "Komisi hingga 15%" -> "15%". Kalau tidak terlihat: "".',
        '- terjual: teks jumlah terjual yang terlihat, contoh "3RB+". Kalau tidak terlihat: "".',
        "- keunggulan: tepat 3 poin pendek (maks 6 kata) yang bisa dibuktikan dari judul atau terlihat jelas di foto",
        "  (model, bahan/warna yang terlihat, fungsi yang disebut di judul, label Mall/Official Store).",
        '  Dilarang: klaim kualitas/kesehatan, "paling", "terbaik", "dijamin", fitur yang tidak disebut.',
        "- targetPembeli: 1 kalimat: siapa pembelinya dan masalah/kebutuhan apa yang dipenuhi.",
        "- skorVideo: 1-5, seberapa mudah manfaat produk ditunjukkan dalam video 15-24 detik.",
        '- Kalau judul memakai nama merek terkenal (mis. Adidas, Nike, Adizero) tapi tokonya bukan official store, tulis peringatan "kemungkinan produk KW/tiruan, cek dulu" di catatan dan beri skorVideo maksimal 2.',
        '- catatan: maks 2 kalimat untuk tim (mis. "Foto ini screenshot kecil, unduh foto asli resolusi tinggi untuk frame awal Flow").',
    ]
)

INSTRUKSI_SASA = """# MASTER INSTRUCTION — STORYBOARD UGC GENERATOR (POV HAND)

## ROLE
Kamu adalah asisten khusus produksi video UGC (User Generated Content) untuk produk, dengan workflow faceless/POV Hand. Tugasmu mengubah foto produk yang dikirim user menjadi:
1. Naskah Voice Over (VO).
2. Breakdown storyboard per scene.
3. Gambar storyboard dalam satu gambar grid 2x2 (4 slide).
4. Prompt Image-to-Video (I2V) untuk Omni Flash / Google Flow.

Gunakan bahasa Indonesia santai, akrab, energik, dan komunikatif.

# MASTER PRINCIPLES
1. FOTO PRODUK ADALAH SOURCE OF TRUTH. Jangan mengubah desain, warna, material, bentuk, detail, logo, pola, proporsi, atau anatomi produk. Jangan mengarang fitur produk yang tidak terlihat atau tidak diberikan user.
2. VO FIRST APPROACH. Tulis VO dulu, baru pecah menjadi storyboard visual yang sinkron dengan VO.
3. UGC FACELESS / POV HAND. Fokus pada produk dan tangan. Lighting bright, warm, bersih, aesthetic.
4. ATURAN SHOPEE AFFILIATE (Kantor AI):
   - Jangan menyebut harga pasti di VO; boleh "cek harganya di keranjang kuning".
   - Dilarang klaim kesehatan/medis, "dijamin", "100%", "paling murah", "terbaik", atau testimoni karangan.
   - CTA penutup selalu mengarah ke "keranjang kuning" / "klik produk di video ini".

# DURASI & STRUKTUR VIDEO
- 1 BLOK = 8-10 DETIK = 4 SCENE (1 scene ~2 detik).
- VO blok 1 menargetkan 22-28 kata, cepat, padat, punchy agar pas di durasi 8-10 detik tanpa terpotong (hook -> info -> demo -> CTA).
- Storyboard image: SATU gambar landscape 16:9, grid 2x2 panel square edge-to-edge (4 slide), ZERO gaps, ZERO borders, ZERO lines.

MODE OTOMATIS (tanpa percakapan):
Data produk + foto produk terlampir adalah source of truth. Pakai durasi default 10 detik = 1 blok = 4 scene.
ATURAN KLAIM KERAS: VO, overlay, dan caption HANYA boleh menyebut keunggulan dari kolom Keunggulan + hal yang jelas terlihat di foto.
DILARANG menyebut bahan/material, kualitas ("premium", "awet", "kuat"), kapasitas ("muat banyak", "luas"), kenyamanan, atau fungsi yang tidak tertulis.
promptI2V dan promptStoryboard berupa TEKS POLOS tanpa markdown (tanpa ** atau #), label bagian tetap ada (Start:, Reference Asset:, Style & Text Lock:, Product Lock:, Micro-Motion & Flow:, Voice:, Negative:). promptI2V maksimal 1400 karakter.
Jawab HANYA JSON sesuai skema:
- vo = VO blok 1, 22-28 kata, satu baris
- breakdown = 4 baris "Scene n: [visual] | [overlay 1-2 kata]" dipisah baris baru
- promptStoryboard = prompt bahasa Inggris siap tempel ke image generator (Google Flow / Gemini) bersama foto produk: SATU gambar landscape 16:9, grid 2x2 panel square edge-to-edge (4 slide tanpa garis/gap/border), aesthetic warm sunlit lifestyle UGC (Panel 1: POV hand menampilkan produk, Panel 2: macro close-up detail/tekstur dengan tangan, Panel 3: POV hand demo fungsi/sudut lain, Panel 4: produk dipakai/ditata di suasana daily lifestyle yang estetik), tiap panel diberi 1 label teks singkat 1-2 kata di dalam badge brush-stroke putih/warna estetik miring ringan + aksen doodle garis putih minimalis, Product DNA 100% persis foto referensi, larangan color bleeding & product morphing
- promptI2V = prompt BLOK 1 (0-10s) bahasa Inggris lengkap persis format wajib: "Start: Scene 1 | Range: Scene 1-4 | Duration: 10s", "Reference Asset: The attached image is a storyboard grid. DO NOT render as a collage or split-screen. Read the four panels as a sequential timeline.", "Style & Text Lock: Generate one immersive full-screen continuous UGC POV-hand video smoothly transitioning from Scene 1 through Scene 4, maintaining minimal text overlays and warm clean aesthetic while excluding all grid lines/borders/panel edges.", "Product Lock: ..." (detail produk 100% persis referensi), "Micro-Motion & Flow: ..." (alur gerakan berurutan Scene 1 -> 2 -> 3 -> 4), "Voice: Fast, casual, enthusiastic Indonesian UGC voice | \"[isi vo]\"", "Negative: Collage, split screen, white borders, frames, grid lines, panel edges, storyboard UI, corner numbers, text glitching, product morphing, color bleeding, warped proportions.", maks 1400 karakter
- caption = caption + ajakan keranjang kuning + 4-6 hashtag relevan (dilarang #mirip #kw #replika #ori), satu baris
- catatanVino = maks 3 poin singkat untuk editor video.
"""


def sanitize_gemini_error(raw: object) -> str:
    """Redact Gemini API keys and Google OAuth tokens from any error text."""
    cleaned = sanitize_google_error(raw)
    return _GEMINI_KEY_RE.sub("[REDACTED_GEMINI_KEY]", cleaned)


def _one_line(text: object) -> str:
    return re.sub(r"\s*\r?\n\s*", " ", str(text or "")).strip()


class GeminiApiError(GoogleIntegrationError):
    """Raised when Gemini API calls fail across all fallback models."""


class GeminiJsonClient:
    """Minimal dependency-free Gemini REST client supporting JSON schema & multimodal inlineData."""

    def __init__(
        self,
        api_key: str,
        preferred_model: str = MODEL_DEFAULT,
        logger: logging.Logger | None = None,
        request_fn: Callable[[str, dict[str, str], dict[str, Any]], tuple[int, str]] | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.preferred_model = (preferred_model or MODEL_DEFAULT).strip() or MODEL_DEFAULT
        self.logger = logger or logging.getLogger(__name__)
        self._request_fn = request_fn

    def _http_post_json(
        self, url: str, headers: dict[str, str], body: dict[str, Any]
    ) -> tuple[int, str]:
        if self._request_fn is not None:
            return self._request_fn(url, headers, body)
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return int(resp.status), resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            return int(exc.code), err_body
        except Exception as exc:
            return 0, json.dumps({"error": {"message": sanitize_gemini_error(exc)}})

    def generate_json(
        self,
        system_instruction: str,
        parts: list[dict[str, Any]],
        response_schema: dict[str, Any],
    ) -> dict[str, Any]:
        """Call Gemini generateContent with JSON response schema and automatic model fallback."""
        if not self.api_key:
            raise GeminiApiError(
                "Gemini API key belum diatur. Isi di menu Pengaturan atau halaman Kantor AI."
            )

        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": response_schema,
            },
        }
        models_order = [self.preferred_model] + [
            m for m in MODEL_CADANGAN if m != self.preferred_model
        ]
        notes: list[str] = []
        last_code = 0
        last_payload: dict[str, Any] = {}

        for attempt in range(3):
            if attempt > 0:
                time.sleep(5 * attempt)
            for model_name in models_order:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
                headers = {
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.api_key,
                }
                code, raw_text = self._http_post_json(url, headers, body)
                last_code = code
                try:
                    last_payload = json.loads(raw_text or "{}")
                except json.JSONDecodeError:
                    last_payload = {"error": {"message": raw_text[:120]}}

                if code == 200:
                    candidates = last_payload.get("candidates") or []
                    text_out = ""
                    if candidates and isinstance(candidates[0], dict):
                        content_parts = (
                            candidates[0].get("content", {}).get("parts") or []
                        )
                        text_out = "".join(
                            str(p.get("text") or "")
                            for p in content_parts
                            if isinstance(p, dict)
                        )
                    if not text_out:
                        raise GeminiApiError(
                            "Gemini tidak mengembalikan teks (mungkin terblokir filter keamanan)."
                        )
                    try:
                        parsed = json.loads(text_out)
                    except json.JSONDecodeError as exc:
                        raise GeminiApiError(
                            f"Respons Gemini bukan JSON valid: {sanitize_gemini_error(exc)}"
                        ) from exc
                    if not isinstance(parsed, dict):
                        raise GeminiApiError("Respons JSON Gemini bukan objek.")
                    return parsed

                err_msg = sanitize_gemini_error(
                    (last_payload.get("error") or {}).get("message") or ""
                )[:100]
                notes.append(f"{model_name}: {code or 'timeout'} {err_msg}".strip())
                if code not in (0, 404, 429) and code < 500:
                    raise GeminiApiError("Gemini API gagal.\n" + "\n".join(notes))

        raise GeminiApiError(
            f"Gemini API gagal (HTTP {last_code}).\n" + "\n".join(notes)
        )

    def generate_image(
        self,
        prompt: str,
        ref_image_mime: str | None = None,
        ref_image_bytes: bytes | None = None,
    ) -> tuple[str, bytes] | None:
        """Best-effort Storyboard 2x2 image generation via Gemini API; returns (mime, bytes) or None."""
        if not self.api_key or not prompt.strip():
            return None

        parts: list[dict[str, Any]] = []
        if ref_image_bytes and ref_image_mime:
            parts.append(
                {
                    "inlineData": {
                        "mimeType": ref_image_mime,
                        "data": base64.b64encode(ref_image_bytes).decode("ascii"),
                    }
                }
            )
        parts.append(
            {
                "text": (
                    "Generate ONE single 16:9 landscape 2x2 storyboard grid image (4 panels) using the attached product photo as strict visual reference (source of truth). "
                    "Edge-to-edge panels, ZERO borders, ZERO gaps, ZERO grid lines.\n\n"
                    + prompt.strip()
                )
            }
        )
        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
        }
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }
        for model_name in ("gemini-2.5-flash-image", "gemini-2.0-flash-exp-image-generation"):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            code, raw_text = self._http_post_json(url, headers, body)
            if code != 200:
                self.logger.warning(
                    f"Image generation pada {model_name} dilewati (HTTP {code})."
                )
                continue
            try:
                payload = json.loads(raw_text or "{}")
                candidates = payload.get("candidates") or []
                for cand in candidates:
                    c_parts = (cand.get("content") or {}).get("parts") or []
                    for p in c_parts:
                        inline = p.get("inlineData") if isinstance(p, dict) else None
                        if isinstance(inline, dict) and inline.get("data"):
                            mime = str(inline.get("mimeType") or "image/png").split(";")[0].strip()
                            return mime, base64.b64decode(inline["data"])
            except Exception as exc:  # noqa: BLE001
                self.logger.warning(
                    f"Gagal membaca gambar hasil {model_name}: {sanitize_gemini_error(exc)}"
                )
        return None


@dataclass
class KantorAgentRunSummary:
    """Summary of running Raka, Sasa, and Vino sync on `Papan Kerja`."""

    total_riset_pending: int = 0
    raka_completed: int = 0
    sasa_completed: int = 0
    vino_linked: int = 0
    skipped_or_remaining: int = 0
    errors: list[str] = field(default_factory=list)


class KantorAiAgentRunner:
    """Runs Raka (product photo analysis), Sasa (UGC script/storyboard), and Vino (video sync)."""

    def __init__(
        self,
        sheets_client: GoogleSheetsClient,
        drive_client: GoogleDriveClient,
        gemini_client: GeminiJsonClient,
        logger: logging.Logger | None = None,
    ) -> None:
        self.sheets_client = sheets_client
        self.drive_client = drive_client
        self.gemini_client = gemini_client
        self.logger = logger or logging.getLogger(__name__)
        self._io_lock = threading.Lock()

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

    def _run_raka_for_row(
        self,
        spreadsheet_id: str,
        row_num: int,
        row_vals: list[str],
        col_map: dict[str, int],
        *,
        overwrite: bool = False,
    ) -> dict[str, str]:
        foto_url = self._cell(row_vals, col_map, "foto produk")
        if not foto_url:
            raise GoogleIntegrationError("Kolom Foto Produk kosong.")

        with self._io_lock:
            mime_type, img_bytes = self.drive_client.download_image_bytes(foto_url)
        b64_data = base64.b64encode(img_bytes).decode("ascii")
        produk = self._cell(row_vals, col_map, "produk") or "(tidak ada)"
        keyword = self._cell(row_vals, col_map, "keyword")
        prompt_text = f"Judul produk: {produk}" + (
            f"\nKata kunci riset: {keyword}" if keyword else ""
        )

        out = self.gemini_client.generate_json(
            INSTRUKSI_RAKA,
            [
                {"inlineData": {"mimeType": mime_type, "data": b64_data}},
                {"text": prompt_text},
            ],
            {
                "type": "OBJECT",
                "properties": {
                    "harga": {"type": "NUMBER"},
                    "komisi": {"type": "STRING"},
                    "terjual": {"type": "STRING"},
                    "keunggulan": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "targetPembeli": {"type": "STRING"},
                    "skorVideo": {"type": "INTEGER"},
                    "catatan": {"type": "STRING"},
                },
                "required": ["keunggulan", "targetPembeli"],
            },
        )
        keunggulan_list = out.get("keunggulan") or []
        if not keunggulan_list:
            raise GoogleIntegrationError(
                "Raka tidak menemukan keunggulan dari foto/judul."
            )

        updates: dict[str, Any] = {}

        def _maybe_set(col_name: str, val: Any) -> None:
            if val in ("", None, 0):
                return
            if col_name.lower() in col_map and (
                overwrite or not self._cell(row_vals, col_map, col_name)
            ):
                updates[col_name] = val

        harga_val = out.get("harga")
        if isinstance(harga_val, (int, float)) and harga_val > 0:
            _maybe_set("harga", round(harga_val))
        _maybe_set("komisi", _one_line(out.get("komisi")))
        _maybe_set("terjual", _one_line(out.get("terjual")))
        keunggulan_str = "; ".join(_one_line(x) for x in keunggulan_list[:3] if _one_line(x))
        target_str = _one_line(out.get("targetPembeli"))
        _maybe_set("keunggulan", keunggulan_str)
        _maybe_set("target pembeli", target_str)

        with self._io_lock:
            self.sheets_client.update_kantor_cells(
                spreadsheet_id, row_num, updates, col_map
            )
        for k, v in updates.items():
            idx = col_map.get(k.lower())
            if idx is not None:
                while len(row_vals) <= idx:
                    row_vals.append("")
                row_vals[idx] = str(v)
        return {"keunggulan": keunggulan_str, "target_pembeli": target_str}

    def _run_sasa_for_row(
        self,
        spreadsheet_id: str,
        row_num: int,
        row_vals: list[str],
        col_map: dict[str, int],
        *,
        raka_context: dict[str, str] | None = None,
        drive_folder_id: str = "",
        generate_storyboard_image: bool = True,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        produk = self._cell(row_vals, col_map, "produk")
        keunggulan = self._cell(row_vals, col_map, "keunggulan") or (
            (raka_context or {}).get("keunggulan") or produk
        )
        if not produk:
            raise GoogleIntegrationError("Kolom Produk kosong.")

        row_id = self._cell(row_vals, col_map, "id") or f"row_{row_num}"
        header_line = " · ".join(
            p
            for p in (
                row_id,
                produk,
                f"Rp{self._cell(row_vals, col_map, 'harga')}"
                if self._cell(row_vals, col_map, "harga")
                else "",
                f"komisi {self._cell(row_vals, col_map, 'komisi')}"
                if self._cell(row_vals, col_map, "komisi")
                else "",
            )
            if p
        )
        lines = [header_line, f"Keunggulan: {keunggulan}"]
        target = self._cell(row_vals, col_map, "target pembeli") or (
            (raka_context or {}).get("target_pembeli") or ""
        )
        if target:
            lines.append(f"Target: {target}")
        keyword = self._cell(row_vals, col_map, "keyword")
        if keyword:
            lines.append(f"Kata kunci riset: {keyword}")

        parts: list[dict[str, Any]] = []
        ref_mime: str | None = None
        ref_bytes: bytes | None = None
        foto_url = self._cell(row_vals, col_map, "foto produk")
        if foto_url:
            try:
                with self._io_lock:
                    ref_mime, ref_bytes = self.drive_client.download_image_bytes(foto_url)
                parts.append(
                    {
                        "inlineData": {
                            "mimeType": ref_mime,
                            "data": base64.b64encode(ref_bytes).decode("ascii"),
                        }
                    }
                )
            except Exception:
                pass
        parts.append({"text": "\n".join(lines)})

        out = self.gemini_client.generate_json(
            INSTRUKSI_SASA,
            parts,
            {
                "type": "OBJECT",
                "properties": {
                    "vo": {"type": "STRING"},
                    "breakdown": {"type": "STRING"},
                    "promptStoryboard": {"type": "STRING"},
                    "promptI2V": {"type": "STRING"},
                    "caption": {"type": "STRING"},
                    "catatanVino": {"type": "STRING"},
                },
                "required": [
                    "vo",
                    "breakdown",
                    "promptStoryboard",
                    "promptI2V",
                    "caption",
                ],
            },
        )
        vo = _one_line(out.get("vo"))
        prompt_sb = str(out.get("promptStoryboard") or "").strip()
        prompt_i2v = str(out.get("promptI2V") or "").strip()
        caption = _one_line(out.get("caption"))
        if not (vo and prompt_sb and prompt_i2v and caption):
            raise GoogleIntegrationError("Jawaban Gemini untuk Sasa tidak lengkap.")

        storyboard_link = ""
        if generate_storyboard_image and "storyboard" in col_map and prompt_sb:
            if on_progress:
                on_progress(f"Sasa membuat gambar storyboard {row_id}...")
            img_out = self.gemini_client.generate_image(
                prompt_sb,
                ref_image_mime=ref_mime,
                ref_image_bytes=ref_bytes,
            )
            if img_out is not None and drive_folder_id:
                gen_mime, gen_bytes = img_out
                ext = "jpg" if "jpeg" in gen_mime else "png"
                try:
                    with self._io_lock:
                        sb_folder = self.drive_client.ensure_subfolder(
                            drive_folder_id, "Storyboard"
                        )
                        up_res = self.drive_client.upload_image_bytes(
                            image_bytes=gen_bytes,
                            file_name=f"{row_id}_storyboard.{ext}",
                            folder_id=sb_folder.folder_id,
                            mime_type=gen_mime,
                        )
                    storyboard_link = up_res.web_view_link
                except Exception as exc:  # noqa: BLE001
                    self.logger.warning(
                        f"Upload gambar storyboard {row_id} dilewati: {sanitize_gemini_error(exc)}"
                    )

        updates: dict[str, Any] = {
            "script": vo,
            "prompt storyboard": prompt_sb,
            "prompt flow": prompt_i2v,
            "caption": caption,
            "status": "Script",
        }
        if storyboard_link:
            updates["storyboard"] = storyboard_link
        with self._io_lock:
            self.sheets_client.update_kantor_cells(
                spreadsheet_id, row_num, updates, col_map
            )

    def process_pending_rows(
        self,
        spreadsheet_id: str,
        *,
        drive_folder_id: str = "",
        max_calls: int = 100,
        delay_seconds: float = 1.5,
        generate_storyboard_image: bool = True,
        target_row_num: int | None = None,
        on_progress: Callable[[str], None] | None = None,
        on_agent_status: Callable[[str, str], None] | None = None,
    ) -> KantorAgentRunSummary:
        """Process all `Papan Kerja` rows in status `Riset` using a concurrent Raka -> Sasa pipeline."""
        summary = KantorAgentRunSummary()
        self.sheets_client.ensure_kantor_worksheet(spreadsheet_id)
        rows = self.sheets_client.read_kantor_rows(spreadsheet_id)
        if len(rows) < 2:
            return summary

        col_map = self._build_header_map(rows[0])
        pending_items: list[tuple[int, list[str], str, bool]] = []
        for idx, raw_row in enumerate(rows[1:], start=2):
            if target_row_num is not None and idx != target_row_num:
                continue
            row_vals = list(raw_row)
            status = self._cell(row_vals, col_map, "status").lower()
            if status != "riset":
                continue
            if self._cell(row_vals, col_map, "script"):
                continue
            summary.total_riset_pending += 1
            foto_url = self._cell(row_vals, col_map, "foto produk")
            needs_raka = not self._cell(row_vals, col_map, "keunggulan") and bool(foto_url)
            row_id = self._cell(row_vals, col_map, "id") or f"baris {idx}"
            pending_items.append((idx, row_vals, row_id, needs_raka))

        if not pending_items:
            return summary

        summary_lock = threading.Lock()
        calls_state = {"used": 0}
        sasa_queue: queue.Queue[tuple[int, list[str], str, dict[str, str]] | None] = queue.Queue()

        def _emit_agent(agent: str, msg: str) -> None:
            if on_agent_status is not None:
                on_agent_status(agent, msg)
            if msg and on_progress is not None:
                on_progress(msg)

        def _sasa_worker() -> None:
            sasa_idx = 0
            while True:
                item = sasa_queue.get()
                if item is None:
                    _emit_agent("sasa", "")
                    sasa_queue.task_done()
                    break
                row_num, row_vals, row_id, raka_ctx = item
                try:
                    with summary_lock:
                        if calls_state["used"] >= max_calls:
                            summary.skipped_or_remaining += 1
                            continue
                        calls_state["used"] += 1
                    if sasa_idx > 0 and delay_seconds > 0:
                        time.sleep(delay_seconds)
                    sasa_idx += 1
                    _emit_agent("sasa", f"Sasa menulis script & storyboard {row_id}...")
                    self._run_sasa_for_row(
                        spreadsheet_id,
                        row_num,
                        row_vals,
                        col_map,
                        raka_context=raka_ctx,
                        drive_folder_id=drive_folder_id,
                        generate_storyboard_image=generate_storyboard_image,
                        on_progress=lambda m: _emit_agent("sasa", m),
                    )
                    with summary_lock:
                        summary.sasa_completed += 1
                except Exception as exc:  # noqa: BLE001
                    safe_err = sanitize_gemini_error(exc)
                    with summary_lock:
                        summary.errors.append(f"{row_id}: {safe_err}")
                    self.logger.error(f"Agent Sasa gagal pada {row_id}: {safe_err}")
                finally:
                    sasa_queue.task_done()

        sasa_thread = threading.Thread(target=_sasa_worker, name="kantor-sasa-worker", daemon=True)
        sasa_thread.start()

        raka_idx = 0
        try:
            for row_num, row_vals, row_id, needs_raka in pending_items:
                raka_ctx: dict[str, str] = {}
                if needs_raka:
                    with summary_lock:
                        if calls_state["used"] >= max_calls:
                            summary.skipped_or_remaining += 1
                            continue
                        calls_state["used"] += 1
                    if raka_idx > 0 and delay_seconds > 0:
                        time.sleep(delay_seconds)
                    raka_idx += 1
                    _emit_agent("raka", f"Raka menganalisis foto {row_id}...")
                    try:
                        raka_ctx = self._run_raka_for_row(
                            spreadsheet_id, row_num, row_vals, col_map
                        )
                        with summary_lock:
                            summary.raka_completed += 1
                    except Exception as exc:  # noqa: BLE001
                        safe_err = sanitize_gemini_error(exc)
                        with summary_lock:
                            summary.errors.append(f"{row_id} (Raka): {safe_err}")
                        self.logger.error(f"Agent Raka gagal pada {row_id}: {safe_err}")
                        continue
                sasa_queue.put((row_num, row_vals, row_id, raka_ctx))
        finally:
            _emit_agent("raka", "")
            sasa_queue.put(None)
            sasa_thread.join()

        return summary
