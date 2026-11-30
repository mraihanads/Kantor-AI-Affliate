# FASE D — GROUP 3 (STEP 2): CONTROLLED SINGLE-PRODUCT OPERATIONAL TEST REPORT

**Proyek:** Shopee Affiliate Product Collector (`v1.0.0`)  
**Runtime Pengujian:** `.\.venv\Scripts\python.exe .\app_gui.py --user-data-dir "E:\TEMP\sac_g3s2_isolated_test"`  
**Waktu Pengujian Aktual:** `2026-11-29 11:11:22 – 11:12:52 WIB`  
**Keyword & Target Pengujian:** `jam tangan` | Target: `1` produk

---

## Ringkasan Status Akhir (Final Verification)

| Aspek Evaluasi | Status Aktual |
| --- | --- |
| **GUI Launch** | **PASS** |
| **Runtime Isolation** | **PASS** |
| **Browser Launch** | **PASS** |
| **Platform Verification Challenge** | **DETECTED** *(CAPTCHA / OTP / Security Check terdeteksi pada halaman platform)* |
| **Collection** | **BLOCKED** *(Proses dihentikan otomatis tanpa bypass sesuai protokol keamanan)* |
| **Products Collected** | **0 / 1** *(Terbukti `0` baris di `collector.db` uji dan `0` file PNG di `output/screenshots`)* |
| **Affiliate Link** | **NOT TESTED** *(Alur berhenti sebelum tahap ekstraksi produk & Review Gate)* |
| **Google Sync** | **NOT RUN** *(`AUTO_SYNC_GOOGLE=false`, `0` kredensial/token di runtime uji, `0` aktivitas jaringan Google)* |
| **Operational Readiness** | **BLOCKED / NOT VERIFIED** |

---

## 1. Hasil Preflight Check (Read-Only Inspection)

| No | Item Preflight Check | Status | Temuan Aktual |
| --- | --- | --- | --- |
| **1** | **Status Aplikasi & Validator `R-01`** | **PASS** | Source Python pada `.venv` (`77/77` pytest PASS) memuat patch validator `R-01`; dijalankan via `app_gui.py` tanpa rebuild EXE. |
| **2** | **Status Session Manager** | **PASS** | Salinan terisolasi `session/browser_profile` (`1.407` entri) digunakan di `E:\TEMP\sac_g3s2_isolated_test\session\`; sesi asli di workspace utama tidak diubah. |
| **3** | **Pencegahan Upload / Sync Otomatis Google** | **PASS** | `AUTO_SYNC_GOOGLE=false`, tanpa `google_credentials.json`, tanpa `google_token.json`, `GOOGLE_SPREADSHEET_ID=''`, `GOOGLE_DRIVE_FOLDER_ID=''`. |
| **4** | **Konfigurasi Product Collector & Browser** | **PASS** | `SHOPEE_AFFILIATE_URL=https://affiliate.shopee.co.id/offer/product_offer`, `HEADLESS=false`, `BROWSER_CHANNEL=auto`. |
| **5** | **Batas Target Produk Tepat `1`** | **PASS** | `DEFAULT_TARGET_PRODUCTS=1` dan `MAX_PRODUCTS_PER_KEYWORD=1` mengunci `target_spin` pada `1/1/1`. |
| **6–9** | **Perlindungan Data Produksi & Tanpa Rebuild EXE** | **PASS** | Database produksi (`8` baris) dan screenshot produksi (`8` PNG) terisolasi penuh; tidak ada penghapusan data dan tidak ada rebuild EXE. |

---

## 2. Isolated Runtime Verification

| Komponen | Workspace Produksi *(Tidak Disentuh)* | Runtime Uji Terisolasi (`--user-data-dir`) | Status |
| --- | --- | --- | --- |
| **Root Direktori** | `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector` | `E:\TEMP\sac_g3s2_isolated_test` | **PASS** |
| **Database SQLite** | `...\shopee-product-collector\collector.db` *(8 baris)* | `E:\TEMP\sac_g3s2_isolated_test\data\collector.db` *(0 baris)* | **PASS** |
| **Screenshot Runtime** | `...\shopee-product-collector\output\screenshots` *(8 PNG)* | `E:\TEMP\sac_g3s2_isolated_test\output\screenshots` *(0 PNG)* | **PASS** |
| **Log Runtime** | `...\shopee-product-collector\logs\collector.log` *(19.523 B)* | `E:\TEMP\sac_g3s2_isolated_test\logs\collector.log` | **PASS** |
| **Session Runtime** | `...\shopee-product-collector\session\browser_profile` *(1.407 entri)* | `E:\TEMP\sac_g3s2_isolated_test\session\browser_profile` *(salinan terisolasi)* | **PASS** |
| **Google Credentials & Token** | `google_credentials.json` & `google_token.json` *(ADA)* | `E:\TEMP\sac_g3s2_isolated_test\credentials\` *(KOSONG `[]`)* | **PASS** |
| **Fallback Path Analysis** | `AppConfig.for_desktop()` membaca murni `<user_data_dir>\.env` | `11 / 11` pemeriksaan isolasi path & env **PASS** | **PASS** |

---

## 3. Hasil Eksekusi Controlled Single-Product Live Test

### 3.1 Kronologi Tahap Eksekusi & Stop Condition
1. **Peluncuran GUI (`11:11:22 WIB`) — `PASS`:**
   Administrator menjalankan `app_gui.py --user-data-dir "E:\TEMP\sac_g3s2_isolated_test"` secara interaktif di desktop Windows; GUI berhasil tampil dan menginisialisasi direktori uji terisolasi.
2. **Inisiasi Pencarian 1 Produk (`11:12:49 WIB`) — `PASS`:**
   Administrator memasukkan keyword **`jam tangan`** dengan target terkunci pada **`1` produk** lalu memulai proses.
3. **Peluncuran Browser & Navigasi Awal (`11:12:49 – 11:12:52 WIB`) — `PASS`:**
   Playwright membuka **Google Chrome** lokal (`headless: False`) menggunakan salinan profil terisolasi aplikasi, memuat halaman `Product Offer`, dan melewati pemeriksaan URL awal (`Autentikasi Shopee Affiliate terverifikasi aktif`).
4. **Stop Condition Terpicu (`11:12:52 WIB`) — `Platform Verification Challenge: DETECTED` / `Collection: BLOCKED`:**
   Saat masuk ke tahap pencarian `Keyword: jam tangan | Target: 1`, penjaga keamanan runtime (`check_runtime_security_and_restrictions` -> `VerificationGateError`) mendeteksi kemunculan **CAPTCHA / OTP / Security Check** dari platform.
   - **Perilaku Keamanan Sistem:** Sesuai desain anti-bypass, Collector **langsung menghentikan eksekusi tanpa mencoba melewati CAPTCHA/OTP**, menutup konteks dan jendela browser Playwright secara bersih, serta menampilkan alasan penghentian pada GUI. Tidak dilakukan *retry* maupun *bypass*.

---

## 4. Final Read-Only Verification (Pasca-Penghentian)

### 4.1 Verifikasi Penghentian Proses Browser & Collector
- Background task aktif: **`0`** (`No background tasks are currently running`).
- File lock profil Chromium pada `E:\TEMP\sac_g3s2_isolated_test\session\browser_profile` (`SingletonLock`, `SingletonCookie`, `SingletonSocket`, `lockfile`): **`[]` (kosong)** — membuktikan proses Google Chrome dan Playwright telah berhenti serta melepas profil dengan bersih.

### 4.2 Verifikasi Database Runtime Terisolasi (`E:\TEMP\sac_g3s2_isolated_test\data\collector.db`)
- Ukuran file: `49.152 bytes` (beserta file sidecar standar SQLite WAL `collector.db-wal` & `collector.db-shm`).
- Jumlah baris pada tabel `products`: **`0`** (`0/1` produk).
- Jumlah baris pada tabel `product_dedup_keys`: **`0`**.
- **Kesimpulan Database Uji:** Tidak ada record produk korup atau setengah jadi yang tertulis ke SQLite.

### 4.3 Verifikasi Screenshot Runtime & Pemeriksaan Data Parsial
- Isi `E:\TEMP\sac_g3s2_isolated_test\output\screenshots`: **`[]` (kosong — `0` file PNG, `0` folder keyword)**.
- Pemeriksaan file sementara (`.tmp_*`) di seluruh `E:\TEMP\sac_g3s2_isolated_test`: **`0` file sementara tertinggal**.
- Seluruh artefak runtime uji di `E:\TEMP\sac_g3s2_isolated_test` (`.env`, `data\collector.db*`, `logs\collector.log`, `session\`) **tidak dihapus** sesuai prosedur audit.

### 4.4 Verifikasi Log Runtime (`E:\TEMP\sac_g3s2_isolated_test\logs\collector.log`)
Seluruh isi aktual `collector.log` (7 baris, terverifikasi bebas cookie, token, atau credential):
```text
2026-11-29 10:57:20 [INFO] Desktop GUI initialized (Data Dir: E:\TEMP\sac_g3s2_isolated_test)
2026-11-29 11:11:22 [INFO] Desktop GUI initialized (Data Dir: E:\TEMP\sac_g3s2_isolated_test)
2026-11-29 11:12:49 [INFO] Collector started
2026-11-29 11:12:49 [INFO] Mempersiapkan sesi browser Playwright (mode: profile, headless: False)
2026-11-29 11:12:50 [INFO] Menggunakan browser lokal berbasis Chromium (Google Chrome) dengan profil terisolasi aplikasi.
2026-11-29 11:12:52 [INFO] Autentikasi Shopee Affiliate terverifikasi aktif.
2026-11-29 11:12:52 [INFO] Keyword: jam tangan | Target: 1
```
- **Catatan Observasi Minor (Non-Blocker Keamanan):** Ketika `VerificationGateError` dilempar oleh `check_runtime_security_and_restrictions()` di dalam `ProductCollector`, pesan penghentian diteruskan ke `CollectorWorker.collection_failed` dan tampil jelas di GUI, namun `CollectorService.run_collection()` belum menuliskan satu baris `[WARNING]`/`[ERROR]` eksplisit ke `collector.log` sebelum melempar exception ke worker.

### 4.5 Verifikasi Google Sync Tidak Berjalan
- Direktori `E:\TEMP\sac_g3s2_isolated_test\credentials\`: **`[]` (kosong — tidak ada `google_credentials.json`, `google_token.json`, maupun `google_meta.json`)**.
- Status Google Sync: **`NOT RUN`** (`0` panggilan jaringan ke Google Drive maupun Google Sheets).

### 4.6 Verifikasi Keutuhan 100% Data Produksi (`E:\SCRAPEPRODUKSHOOPE\shopee-product-collector`)
Seluruh checksum SHA-256 dan jumlah file dibandingkan secara read-only terhadap baseline sebelum pengujian:

| Artefak Produksi | Nilai Baseline Awal | Nilai Aktual Akhir | Status Invariansi |
| --- | --- | --- | --- |
| `collector.db` SHA-256 | `7a9a86f03b5ca043bd190eed93a0991ff2da1eb25236d964829c86a07b472a38` | `7a9a86f03b5ca043bd190eed93a0991ff2da1eb25236d964829c86a07b472a38` | **IDENTIK (`PASS`)** |
| `.env` SHA-256 | `e50f3224c8068fa6dc8643c2fba0c2243429032062a43aafd9dfe1c2c8601879` | `e50f3224c8068fa6dc8643c2fba0c2243429032062a43aafd9dfe1c2c8601879` | **IDENTIK (`PASS`)** |
| `session/session_meta.json` SHA-256 | `76c642598fb3fe28a72901d56d8e14e459ad90da9ded36e9ffb57f4a2067d970` | `76c642598fb3fe28a72901d56d8e14e459ad90da9ded36e9ffb57f4a2067d970` | **IDENTIK (`PASS`)** |
| Jumlah PNG di `output/screenshots/` | `8` berkas | `8` berkas | **IDENTIK (`PASS`)** |
| Jumlah entri di `session/browser_profile/` | `1.407` entri | `1.407` entri | **IDENTIK (`PASS`)** |
| Ukuran `logs/collector.log` produksi | `19.523 bytes` | `19.523 bytes` | **IDENTIK (`PASS`)** |

---

## 5. Kesimpulan Akhir Readiness Fase D Group 3 Step 2

1. **Mekanisme Keamanan, Isolasi Runtime & Penghentian Tanpa Bypass Terbukti Bekerja (`PASS`):**
   GUI desktop, penguncian target `1` produk, peluncuran Google Chrome terisolasi, deteksi proteksi platform (`CAPTCHA / OTP / Security Check`), penutupan bersih browser tanpa meninggalkan produk korup (`0/1`), pencegahan Google Sync (`NOT RUN`), serta perlindungan data produksi (`100%` identik secara SHA-256) berfungsi tepat sesuai spesifikasi.
2. **Keputusan Kesiapan Operasional Live End-to-End:** **`BLOCKED / NOT VERIFIED`** karena sesi terhalang tantangan verifikasi platform (`Platform Verification Challenge: DETECTED`) pada tahap pencarian, sehingga ekstraksi kartu produk, `ProductReviewDialog` live, tangkapan screenshot live, dan pembuatan/validasi affiliate short link live belum dapat diselesaikan pada eksekusi ini.
