# Shopee Affiliate Product Collector

Aplikasi otomasi berbasis Python 3.11+, Playwright (Chromium), serta Google Sheets API & Google Drive API resmi (OAuth 2.0 Desktop App) untuk mengumpulkan produk dari halaman Shopee Affiliate Product Offer (`https://affiliate.shopee.co.id/offer/product_offer`), mengambil screenshot produk individual, memverifikasi short link affiliate, mengunggah screenshot ke Google Drive, dan mencatat data produk ke Google Sheets.

---

## Tahapan yang Telah Diimplementasikan

- **Stage 1 — Project Foundation**:
  - Struktur modular, manajemen konfigurasi `.env` (`config.py`), validator input/URL (`utils/validator.py`), logging (`logs/collector.log`), serta database SQLite (`collector.db`) dengan deduplication (`product_dedup_keys`).
- **Stage 2 — Session Management**:
  - Profil browser Chromium khusus aplikasi (`session/browser_profile/`) dengan deteksi otomatis browser berbasis Chromium lokal (`BROWSER_CHANNEL=auto`) maupun *bundled Chromium*, serta dukungan lokal Playwright *storage state* (`session/storage_state.json`).
  - Pembatasan permission file OS, isolasi folder `session/`, serta penghentian otomatis saat sesi kedaluwarsa atau muncul CAPTCHA/OTP tanpa *bypass*.
- **Stage 3 — Shopee Affiliate Product Collector**:
  - Pencarian kata kunci pada UI `https://affiliate.shopee.co.id/offer/product_offer`, ekstraksi judul produk ternormalisasi, serta screenshot PNG kartu produk individual (`output/screenshots/<keyword>/product_001.png`) anti-timpa.
  - Tahap wajib **`PRODUCT REVIEW`** sebelum pembuatan affiliate short link dan verifikasi kecocokan 1-ke-1 pada popup `Link Penawaran Produk` (disertai fallback input manual).
- **Stage 4 — Google Sheets & Google Drive Integration**:
  - Autentikasi **Google OAuth 2.0 Desktop App** (`credentials/google_credentials.json` → `credentials/google_token.json`) lengkap dengan *automatic token refresh* dan proteksi permission file OS.
  - Upload screenshot PNG unik ke folder Google Drive (`Shopee Collector Images`) melalui Google Drive API v3 dengan pemblokiran ketat terhadap file sensitif (session, cookie, token, credentials, DB, log).
  - Penambahan baris produk ke Google Sheets (`Shopee Affiliate Product Collector`) melalui Google Sheets API v4 pada 6 kolom (`Keyword`, `Product Title`, `Affiliate Link`, `Screenshot Link`, `Collected Timestamp`, `Status`) dengan pencegahan duplikasi tanpa menghapus data lama.
  - Mekanisme **Safe Retry** (`Retry Pending Google Sync` / `--retry-google-sync`) apabila upload Drive atau penulisan Sheets sempat mengalami kegagalan jaringan.

---

## Instalasi

```powershell
cd e:\SCRAPEPRODUKSHOOPE\shopee-product-collector

# 1. Buat & aktifkan virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Instal dependensi Python (Playwright + Google API Client + OAuth)
pip install -r requirements.txt

# 3. Salin contoh konfigurasi bila belum memiliki .env
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

---

## Persiapan Google OAuth 2.0 Desktop App (Stage 4)

1. Buka **Google Cloud Console**, aktifkan **Google Sheets API** dan **Google Drive API**.
2. Buat kredensial bertipe **OAuth client ID → Desktop app**, lalu unduh berkas JSON-nya.
3. Simpan berkas tersebut ke:
   ```text
   credentials/google_credentials.json
   ```
4. Buat spreadsheet bernama misalnya `Shopee Affiliate Product Collector` di Google Sheets dan folder bernama misalnya `Shopee Collector Images` di Google Drive.
5. Jalankan `.\.venv\Scripts\python.exe main.py`, buka menu **`[4] Google Configuration`**:
   - Pilih **`[1] Connect Google Account`** untuk login OAuth melalui browser.
   - Pilih **`[2] Configure Spreadsheet ID`** (dapat memasukkan ID maupun URL lengkap Google Sheets).
   - Pilih **`[3] Configure Drive Folder ID`** (dapat memasukkan ID maupun URL lengkap folder Google Drive).
   - Uji koneksi dengan **`[4] Test Google Sheets Connection`** dan **`[5] Test Google Drive Connection`**.

Variabel konfigurasi pada `.env`:
```ini
GOOGLE_CREDENTIALS_PATH=credentials/google_credentials.json
GOOGLE_TOKEN_PATH=credentials/google_token.json
GOOGLE_SPREADSHEET_ID=
GOOGLE_DRIVE_FOLDER_ID=
```

---

## Penggunaan CLI

Jalankan menu utama interaktif:
```powershell
.\.venv\Scripts\python.exe main.py
```

Menu Utama:
```text
[1] Run Collector
[2] Session Configuration
[3] Session Status
[4] Google Configuration
[5] Google Integration Status
[6] Reset Session
[7] Exit
```

Perintah CLI Non-Interaktif:
```powershell
# Cek konfigurasi, direktori, SQLite, Session, dan folder Credentials
.\.venv\Scripts\python.exe main.py --check-config

# Tampilkan status session Shopee secara aman
.\.venv\Scripts\python.exe main.py --session-status

# Tampilkan status integrasi Google secara aman (tanpa mengekspos token/secret)
.\.venv\Scripts\python.exe main.py --google-status

# Lihat seluruh produk, affiliate short link, dan Drive link di collector.db
.\.venv\Scripts\python.exe main.py --list-products

# Jalankan retry aman untuk produk lokal yang belum tersinkronisasi ke Google Drive/Sheets
.\.venv\Scripts\python.exe main.py --retry-google-sync
```

---

## Struktur Kolom Google Sheets

| Kolom | Isi |
|---|---|
| `Keyword` | Kata kunci pencarian produk. |
| `Product Title` | Judul produk ternormalisasi. |
| `Affiliate Link` | Short link affiliate Shopee (`https://s.shopee.co.id/...`). |
| `Screenshot Link` | URL file screenshot PNG di Google Drive (kosong jika upload gagal — tidak pernah dikarang). |
| `Collected Timestamp` | Waktu pengumpulan (`YYYY-MM-DD HH:MM:SS`). |
| `Status` | Status akhir proses (`completed`, `drive_upload_failed`, `collected_no_link`). |

---

## Keamanan

- `credentials/*`, `*google_credentials*.json`, `*google_token*.json`, dan `session/*` diabaikan oleh `.gitignore` serta dikunci permission file-nya sesuai user OS.
- Client secret, OAuth access/refresh token, maupun cookie Shopee **tidak pernah** ditampilkan ke CLI, dicatat ke log, atau dikirim lintas platform.
- Penjaga `assert_safe_screenshot_for_drive_upload` membatasi unggahan Google Drive **hanya** untuk berkas PNG valid di dalam `output/screenshots/`.

---

## Menjalankan Pengujian Otomatis (Stages 1–4)

Seluruh automated test menggunakan *mock browser/DOM* dan *mock Google API* tanpa menyentuh akun Shopee atau Google asli:

```powershell
cd e:\SCRAPEPRODUKSHOOPE\shopee-product-collector
.\.venv\Scripts\python.exe -m pytest -v
```
