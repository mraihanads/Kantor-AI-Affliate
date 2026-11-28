# FASE D — GROUP 3 (STEP 2): CONTROLLED SINGLE-PRODUCT OPERATIONAL TEST REPORT

**Proyek:** Shopee Affiliate Product Collector (`v1.0.0`)  
**Tahap Saat Ini:** **Preflight Check & Isolated Runtime Verification Selesai (Menunggu Evaluasi Sebelum Live Test)**  
**Terakhir Diperbarui:** `2026-11-29 02:35 WIB`  
**Status Saat Ini:** **ISOLASI RUNTIME TERBUKTI (`PASS`) — Live Test Belum Dijalankan Sesuai Instruksi**

---

## 1. Hasil Preflight Check (Read-Only Inspection)

Pemeriksaan awal dilakukan secara **100% read-only** tanpa membuka browser, tanpa mengubah sesi, tanpa menghapus data pengguna, dan tanpa rebuild EXE.

| No | Item Preflight Check | Status | Temuan Aktual |
| --- | --- | --- | --- |
| **1** | **Status Aplikasi & Runtime** | **PASS** | Source Python pada `.venv` (`77/77` pytest PASS) memuat patch validator `R-01`. Eksekusi Step 2 menggunakan `.\.venv\Scripts\python.exe app_gui.py --user-data-dir <isolated_dir>` agar validator `R-01` aktif penuh tanpa rebuild EXE. |
| **2** | **Status Session Manager (Tanpa Mengubah Sesi)** | **PASS** | Di `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector\session\`: `browser_profile/` tersedia (`1.407` entri), `SESSION_MODE=profile`, `session_meta.json` mencatat `auth_status: "Authenticated"`, `last_verified_at: "2026-11-27 19:13:50"`. Sesi asli tidak dibuka dan tidak diubah. |
| **3** | **Pencegahan Upload / Sync Otomatis Google** | **PASS (Dengan Isolasi `--user-data-dir`)** | Workspace utama memiliki `google_credentials.json`, `google_token.json`, `GOOGLE_SPREADSHEET_ID`, dan `GOOGLE_DRIVE_FOLDER_ID` aktif. Dengan `--user-data-dir` terisolasi + `AUTO_SYNC_GOOGLE=false`, seluruh kredensial & ID Google bernilai kosong dan nonaktif. |
| **4** | **Konfigurasi Product Collector & Browser** | **PASS** | `SHOPEE_AFFILIATE_URL=https://affiliate.shopee.co.id/offer/product_offer`, `HEADLESS=false`, `BROWSER_CHANNEL=auto`, `NAVIGATION_TIMEOUT_MS=30000`, `ACTION_TIMEOUT_MS=15000`. Chrome dan Edge tersedia di host. |
| **5** | **Batas Target Produk Tepat `1`** | **PASS** | `DEFAULT_TARGET_PRODUCTS=1` dan `MAX_PRODUCTS_PER_KEYWORD=1` mengunci `CollectorPage.target_spin` tepat di `1/1/1` (`value/min/max`). |
| **6** | **Status Screenshot Directory & Database Produksi** | **PASS** | `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector\collector.db` menyimpan **8 produk produksi** (`5 'tas wanita'`, `3 'sepatu'`) dan `output/screenshots/` menyimpan **8 PNG**. |
| **7–9** | **Isolasi Data Lama, Tanpa Hapus Data & Tanpa Rebuild EXE** | **PASS** | Nol data produksi dihapus/diubah; nol rebuild EXE dilakukan. |

---

## 2. Isolated Runtime Verification

Verifikasi dilakukan secara statis pada source code (`app_gui.py`, `config.py`, `utils/paths.py`, `services/*`, `collector/*`, `browser/*`, `database/*`, `integrations/*`) dan secara empiris dengan menginstansiasi `parse_gui_args(["--user-data-dir", ...])` -> `create_main_window(...)` pada mode offscreen Qt **tanpa membuka browser, tanpa mengakses Shopee, dan tanpa menyentuh session asli**.

### 2.1 Perbandingan Path Produksi vs Path Runtime Uji Terisolasi

| Komponen | Path Workspace Produksi (TIDAK DISENTUH) | Path Default Desktop (TIDAK DISENTUH) | Path Runtime Uji Terisolasi (`--user-data-dir`) |
| --- | --- | --- | --- |
| **Root Direktori** | `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector` | `C:\Users\ASUS\AppData\Local\ShopeeAffiliateCollector` | `E:\TEMP\sac_g3s2_isolated_test` |
| **File Konfigurasi (`.env`)** | `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector\.env` | `C:\Users\ASUS\AppData\Local\ShopeeAffiliateCollector\.env` | `E:\TEMP\sac_g3s2_isolated_test\.env` |
| **Database SQLite** | `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector\collector.db` *(8 baris)* | `...\ShopeeAffiliateCollector\data\collector.db` | `E:\TEMP\sac_g3s2_isolated_test\data\collector.db` *(0 baris)* |
| **Screenshot Runtime** | `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector\output\screenshots` *(8 PNG)* | `...\ShopeeAffiliateCollector\output\screenshots` | `E:\TEMP\sac_g3s2_isolated_test\output\screenshots` *(0 PNG)* |
| **Log Runtime** | `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector\logs\collector.log` | `...\ShopeeAffiliateCollector\logs\collector.log` | `E:\TEMP\sac_g3s2_isolated_test\logs\collector.log` |
| **Session Directory** | `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector\session` | `...\ShopeeAffiliateCollector\session` | `E:\TEMP\sac_g3s2_isolated_test\session` |
| **Browser Profile Runtime** | `...\shopee-product-collector\session\browser_profile` *(1.407 entri)* | `...\ShopeeAffiliateCollector\session\browser_profile` | `E:\TEMP\sac_g3s2_isolated_test\session\browser_profile` *(mendukung override `BROWSER_PROFILE_DIR`)* |
| **Storage State Runtime** | `...\shopee-product-collector\session\storage_state.json` | `...\ShopeeAffiliateCollector\session\storage_state.json` | `E:\TEMP\sac_g3s2_isolated_test\session\storage_state.json` |
| **Google Credentials** | `...\shopee-product-collector\credentials\google_credentials.json` *(ADA)* | `...\ShopeeAffiliateCollector\credentials\google_credentials.json` | `E:\TEMP\sac_g3s2_isolated_test\credentials\google_credentials.json` *(TIDAK ADA)* |
| **Google Token** | `...\shopee-product-collector\credentials\google_token.json` *(ADA)* | `...\ShopeeAffiliateCollector\credentials\google_token.json` | `E:\TEMP\sac_g3s2_isolated_test\credentials\google_token.json` *(TIDAK ADA)* |
| **Google Metadata** | `...\shopee-product-collector\credentials\google_meta.json` | `...\ShopeeAffiliateCollector\credentials\google_meta.json` | `E:\TEMP\sac_g3s2_isolated_test\credentials\google_meta.json` |

### 2.2 Konfigurasi `.env` Aktual yang Digunakan pada Runtime Uji (Bebas Secret)

File: `E:\TEMP\sac_g3s2_isolated_test\.env`
```ini
SHOPEE_AFFILIATE_URL=https://affiliate.shopee.co.id/offer/product_offer
HEADLESS=false
BROWSER_CHANNEL=auto
SESSION_MODE=profile
DEFAULT_TARGET_PRODUCTS=1
MAX_PRODUCTS_PER_KEYWORD=1
MAX_SCROLL_ATTEMPTS=5
NAVIGATION_TIMEOUT_MS=30000
ACTION_TIMEOUT_MS=15000
AUTO_SYNC_GOOGLE=false
CLEANUP_LOCAL_SCREENSHOTS=false
LOG_LEVEL=INFO
THEME_MODE=dark
```

### 2.3 Analisis Alur `--user-data-dir`, Fallback Path & Efektivitas `AUTO_SYNC_GOOGLE=false`

1. **Penerapan `--user-data-dir` (`app_gui.py` -> `ConfigService` -> `AppConfig.for_desktop`):**
   - `parse_gui_args()` di `app_gui.py` membaca `--user-data-dir`, me-resolve path absolut `Path(args.user_data_dir).resolve()`, dan meneruskannya ke `create_main_window(user_data_dir=custom_dir)` -> `ConfigService(user_data_dir=...)`.
   - `AppConfig.for_desktop()` di `config.py` (`L269-L287`) membaca key **eksklusif** dari `dotenv_values(data_root / ".env")` (murni dictionary file, **bukan** `os.environ`), lalu memanggil `cls._from_mapping(file_values, base_dir=data_root, default_db_rel="data/collector.db")`.
   - Di dalam `_from_mapping()`, seluruh path relatif (`data/collector.db`, `output/screenshots`, `logs/collector.log`, `session`, `session/browser_profile`, `session/storage_state.json`, `credentials/google_credentials.json`, `credentials/google_token.json`) di-resolve melalui `_resolve_path(raw, resolved_base)` di mana `resolved_base = Path(data_root).resolve()`.
2. **Analisis Fallback Path ke Workspace Utama (`BASE_DIR` & `os.environ`):**
   - Saat modul `config.py` diimpor pada mode non-frozen (`L17-L18`), `load_dotenv(BASE_DIR / ".env")` memang mengisi `os.environ` proses dengan variabel dari `.env` workspace utama (terbukti pada audit runtime: `os.environ["GOOGLE_SPREADSHEET_ID"]` terisi di memori proses).
   - **Namun**, `AppConfig.for_desktop()` dan seluruh service desktop (`ConfigService`, `SessionService`, `GoogleService`, `CollectorService`, `ProductDatabase`, `ScreenshotManager`) **sama sekali tidak membaca `os.environ` maupun `BASE_DIR`**. Terbukti pada instansiasi nyata: meskipun `os.environ` memuat ID Google workspace, nilai `cfg.google_spreadsheet_id` dan `cfg.google_drive_folder_id` pada runtime terisolasi tetap **`''` (string kosong)**.
   - Saat `ConfigService` menyimpan perubahan pengaturan (`_write_key_and_reload` / `update_settings`), ia memanggil `upsert_env_variable(..., update_os_environ=False)` pada `<isolated_dir>\.env` lalu `reload()` terhadap `self._user_data_dir` yang sama — **tidak ada fallback ke `BASE_DIR` atau `%LOCALAPPDATA%\ShopeeAffiliateCollector`**.
   - **Satu-satunya pengecualian di repositori adalah CLI `main.py` (`AppConfig.from_env()`):** `main.py` membaca `os.environ` dan `BASE_DIR`, serta tidak menerima `--user-data-dir`. Oleh karena itu, **`main.py` TIDAK BOLEH digunakan**; pengujian wajib menggunakan jalur desktop (`app_gui.py --user-data-dir E:\TEMP\sac_g3s2_isolated_test`).
3. **Analisis Efektivitas `AUTO_SYNC_GOOGLE=false` & Pencegahan Upload Google Drive:**
   - **Lapis 1 (Flag Konfigurasi GUI):** `CollectorPage.start_collection()` (`gui/pages/collector_page.py:L504`) meneruskan `auto_sync_google=self._config_service.get_config().auto_sync_google` (`False`) ke `CollectorWorker` -> `CollectorService.run_collection()`, sehingga blok sinkronisasi Google (`services/collector_service.py:L628`) dilewati seluruhnya. *(Catatan teknis: jika `CollectorService.run_collection()` dipanggil langsung dari skrip Python tanpa lewat `CollectorPage`, argumen `auto_sync_google=False` harus dikirim eksplisit karena nilai default argumen fungsi adalah `True`).*
   - **Lapis 2 (Spreadsheet ID Kosong):** `cfg.google_spreadsheet_id == ''` menyebabkan `GoogleService.is_ready_for_sync()` langsung mengembalikan `(False, 'Spreadsheet ID belum dikonfigurasi pada .env / Google Configuration.')`.
   - **Lapis 3 (Drive Folder ID Kosong):** `cfg.google_drive_folder_id == ''`.
   - **Lapis 4 (Kredensial OAuth Tidak Ada):** `google_service.has_credentials_file() == False` (`E:\TEMP\sac_g3s2_isolated_test\credentials\google_credentials.json` tidak ada).
   - **Lapis 5 (Token OAuth Tidak Ada):** `google_service.has_token_file() == False` (`E:\TEMP\sac_g3s2_isolated_test\credentials\google_token.json` tidak ada), ditambah `GoogleDriveClient.screenshot_root` terkunci pada `E:\TEMP\sac_g3s2_isolated_test\output\screenshots`.
   - Dengan ke-5 lapis independen ini, runtime uji **secara teknis tidak mungkin** mengunggah screenshot ke Google Drive atau menulis baris ke Google Sheets produksi, baik secara otomatis maupun jika tombol *Retry Sync* tertekan.

### 2.4 Matriks Hasil Verifikasi Komponen Isolasi & Bukti Invariansi SHA-256 Produksi

| No | Pemeriksaan Isolasi Runtime | Status | Bukti Terverifikasi |
| --- | --- | --- | --- |
| 1 | Penerapan `--user-data-dir` di `app_gui.py` & `ConfigService` | **PASS** | `cfg.base_dir == E:\TEMP\sac_g3s2_isolated_test` |
| 2 | Isolasi SQLite Database (`collector.db`) | **PASS** | `col_svc._db.db_path == E:\TEMP\sac_g3s2_isolated_test\data\collector.db` (`0` baris; DB produksi `8` baris tidak tersentuh) |
| 3 | Isolasi Screenshot Directory | **PASS** | `cfg.screenshot_dir == E:\TEMP\sac_g3s2_isolated_test\output\screenshots` (termasuk `drive_client.screenshot_root`) |
| 4 | Isolasi Runtime Log (`collector.log`) | **PASS** | `cfg.log_file == E:\TEMP\sac_g3s2_isolated_test\logs\collector.log` |
| 5 | Isolasi Session & Kemampuan Kustomisasi Profile Path | **PASS** | Default ke `E:\TEMP\sac_g3s2_isolated_test\session\browser_profile`; override `BROWSER_PROFILE_DIR` terverifikasi me-resolve ke lokasi terisolasi yang ditentukan |
| 6 | Isolasi Google Credentials, Token, Spreadsheet ID & Drive Folder ID | **PASS** | `has_credentials_file()=False`, `has_token_file()=False`, `google_spreadsheet_id=''`, `google_drive_folder_id=''` meskipun `os.environ` proses memuat `.env` workspace |
| 7 | Efektivitas `AUTO_SYNC_GOOGLE=false` | **PASS** | `cfg.auto_sync_google == False`; diteruskan penuh oleh `CollectorPage` ke `CollectorWorker` & `CollectorService` (jangan gunakan CLI `main.py`) |
| 8 | Ketiadaan Fallback ke Workspace Utama pada Jalur Desktop | **PASS** | Seluruh 20 atribut path runtime diverifikasi berada di dalam `E:\TEMP\sac_g3s2_isolated_test` dan 0 yang mengarah ke `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector` |
| 9 | Pencegahan Penggunaan `collector.db` Produksi | **PASS** | SHA-256 `collector.db` produksi identik sebelum & sesudah inisialisasi runtime uji: `7a9a86f03b5ca043bd190eed93a0991ff2da1eb25236d964829c86a07b472a38` |
| 10 | Pencegahan Upload Screenshot ke Google Drive | **PASS** | `is_ready_for_sync() == False` + `auto_sync_google == False` + 0 file kredensial/token di direktori uji |
| 11 | Invariansi Data Sesi & Screenshot Produksi | **PASS** | SHA-256 `.env` produksi (`e50f3224...`) & `session_meta.json` (`76c64259...`), jumlah PNG produksi (`8`), dan entri `browser_profile` produksi (`1407`) tidak berubah `100%` |

### 2.5 Kesimpulan Isolated Runtime Verification

**KESIMPULAN: ISOLASI RUNTIME TERBUKTI PENUH (`11 / 11 PASS`)** sepanjang eksekusi menggunakan jalur Desktop (`app_gui.py --user-data-dir E:\TEMP\sac_g3s2_isolated_test`, **bukan** CLI `main.py`).

---

## 3. Hasil Eksekusi Live 1 Produk, Database Verification & Log Verification

- **Status Saat Ini:** `NOT STARTED — Menunggu Evaluasi Hasil Isolated Runtime Verification`
- Sesuai instruksi, tidak ada browser yang dibuka dan tidak ada live test yang dijalankan pada tahap ini.
