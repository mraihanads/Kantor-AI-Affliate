# Laporan Fase Google OAuth Simplification & Auto Setup

> **Status Kesiapan:** **`READY FOR REVIEW`** (`82 / 82` automated tests **PASS**; zero perubahan pada data produksi, zero live Shopee collection, zero live Google sync, dan EXE tidak di-rebuild sesuai instruksi).

---

## 1. Audit Kondisi Implementasi Sebelumnya

Sebelum modifikasi dilakukan, audit menyeluruh dijalankan terhadap `integrations/`, `services/google_service.py`, `gui/pages/google_page.py`, `config.py`, `services/config_service.py`, `database/db.py`, `utils/cli.py`, dan suite pengujian terkait (`test_stage4_google_integration.py`, `test_stage5_phase_a_services.py`, `test_stage5_gui_group6.py`).

**Temuan Audit Sebelumnya:**
1. **OAuth Flow (`integrations/google_auth.py`):** Menggunakan `InstalledAppFlow.from_client_secrets_file(...)` yang mewajibkan pengguna mengimpor file `google_credentials.json` secara manual terlebih dahulu. Jika file tersebut belum ada, status berubah menjadi `Credentials Missing` dan pengguna diblokir.
2. **Scope OAuth Terlalu Luas (`integrations/google_auth.py`):** Sebelumnya meminta `https://www.googleapis.com/auth/drive` (akses penuh ke seluruh Google Drive pengguna) beserta `https://www.googleapis.com/auth/spreadsheets`.
3. **Penyimpanan Token (`integrations/google_auth.py`):** Sebelumnya `google_token.json` ditulis sebagai JSON UTF-8 plaintext di folder `credentials/` walaupun dilindungi pembatasan ACL OS (`apply_secure_permissions`).
4. **Setup Folder & Spreadsheet (`integrations/google_drive.py`, `integrations/google_sheets.py`):** Hanya mendukung validasi & penulisan ke ID/URL yang ditempel secara manual (`test_connection`, `upload_screenshot`, `ensure_headers_and_load_existing`, `append_or_repair_row`), tanpa kemampuan pencarian/pembuatan otomatis folder Google Drive dan Google Spreadsheet.
5. **Database & Deduplikasi (`database/db.py`):** Skema tabel `products` dan `product_dedup_keys` telah lengkap menyimpan `drive_file_id`, `screenshot_drive_link`, `drive_status`, `sheets_status`, dan `sync_error`, serta mendukung antrean retry `list_unsynced_products()`. Tidak diperlukan perubahan skema SQLite.
6. **Struktur Header Spreadsheet (`integrations/google_sheets.py`):** Telah baku menggunakan 6 kolom (`GOOGLE_SHEETS_HEADERS`): `Keyword`, `Product Title`, `Affiliate Link`, `Screenshot Link`, `Collected Timestamp`, `Status`.

---

## 2. Arsitektur OAuth yang Dipilih

Aplikasi mengadopsi **OAuth 2.0 for Native Desktop Apps (RFC 8252)** sebagai **Public Client** dengan mekanisme berikut (`integrations/google_oauth_config.py` dan `integrations/google_auth.py`):

1. **Resolusi Konfigurasi OAuth Aplikasi (`resolve_oauth_client_config`):**
   - Menghilangkan kewajiban pengguna mencari atau mengimpor file `.json` secara manual.
   - Aplikasi me-resolve Desktop OAuth Client ID secara berurutan dari:
     1. Konfigurasi aplikasi (`AppConfig.google_oauth_client_id` / `GOOGLE_OAUTH_CLIENT_ID` di konfigurasi terisolasi atau environment).
     2. Konstanta bawaan aplikasi (`DEFAULT_APP_OAUTH_CLIENT_ID` di `integrations/google_oauth_config.py`).
     3. Bundled read-only resource (`config/google_oauth_client.json` yang dapat ikut dikemas oleh `shopee_product_collector.spec` bila tersedia).
     4. Fallback file lokal lama (`credentials/google_credentials.json`) untuk kompatibilitas mundur CLI.
2. **External System Browser + Loopback Redirect + PKCE (`S256`):**
   - Menggunakan `InstalledAppFlow.from_client_config(..., scopes=self.scopes, autogenerate_code_verifier=True)` yang menghasilkan `code_verifier` & `code_challenge` (`S256`) PKCE per sesi login.
   - Menggunakan browser eksternal default sistem operasi (`open_browser=True`) dan *local loopback HTTP server* (`host="127.0.0.1"`, `port=0`) sesuai kebijakan keamanan Google (tidak menggunakan embedded WebView/browser).
   - Batas waktu tunggu terkontrol (`timeout_seconds=180`), serta penanganan bersih ketika pengguna membatalkan (`access_denied`, `KeyboardInterrupt`, atau menutup tab sebelum otorisasi selesai).

---

## 3. Alasan Pemilihan Arsitektur

- **Keamanan Public Client (Tanpa Bergantung pada Secret di EXE):** Pada aplikasi desktop yang didistribusikan ke pengguna akhir (`--onedir` EXE), `client_secret` tidak dapat dianggap rahasia di sisi klien. Dengan memperlakukan aplikasi sebagai public client yang mewajibkan PKCE (`autogenerate_code_verifier=True`) serta loopback `127.0.0.1`, kode otorisasi tetap terlindungi dari intersepsi tanpa menggantungkan keamanan pada secret statis.
- **Kepatuhan Kebijakan Google:** Menggunakan browser eksternal memenuhi kebijakan OAuth Google untuk native app serta mendukung akun dengan 2FA/passkey pengguna.
- **Zero Friction UX:** Pengguna tidak perlu memahami Google Cloud Console maupun mengekspor file JSON.

---

## 4. Scope Google yang Digunakan

Scope diperkecil ke prinsip *least privilege* pada `GOOGLE_SCOPES` (`integrations/google_auth.py`):

1. `https://www.googleapis.com/auth/drive.file`
   - Menggantikan scope penuh `/auth/drive`.
   - Hanya memberi izin kepada aplikasi atas folder (`Shopee Product Collector`) dan file/Spreadsheet yang **dibuat atau dibuka langsung oleh aplikasi ini**, tanpa mengakses file/folder pribadi lain milik pengguna di Google Drive.
2. `https://www.googleapis.com/auth/spreadsheets`
   - Digunakan untuk membuat Spreadsheet aplikasi (`Shopee Affiliate Product Collection`), membaca baris yang ada guna deduplikasi, menuliskan 6 header kolom, menambahkan baris produk, dan melakukan *in-place repair* pada retry.

---

## 5. Implementasi Secure Storage Token (`integrations/token_store.py`)

Access token dan refresh token disimpan melalui `SecureGoogleTokenStore` dengan backend `WindowsDpapiBackend` (**Windows Data Protection API / `crypt32.dll` `CryptProtectData` & `CryptUnprotectData`**):

1. **Alasan Pemilihan Windows DPAPI (Hasil Evaluasi Windows Credential Manager vs DPAPI):**
   - Pengujian API Win32 `CredWriteW` pada lingkungan saat ini mengembalikan `error 5 (Access Denied)` pada sub-konteks terbatas serta memiliki batas ukuran *credential blob* (`CRED_MAX_CREDENTIAL_BLOB_SIZE` = `512`–`2560` bytes tergantung edisi Windows) yang berisiko gagal saat token OAuth Google menyimpan payload lengkap dengan scope/refresh token.
   - Pengujian langsung `CryptProtectData` & `CryptUnprotectData` (`Windows 10` & `Windows 11`) berhasil (`DPAPI ok_enc: True ok_dec: True`).
2. **Jaminan Keamanan:**
   - **Per-User Windows Binding:** Terikat secara kriptografis pada kredensial logon pengguna Windows yang aktif.
   - **Per-Installation Binding (`pOptionalEntropy`):** Entropy diturunkan via SHA-256 dari path instalasi/`--user-data-dir` yang aktif (`derive_installation_entropy`), sehingga salinan file token tidak dapat didekripsi di instalasi/direktori lain.
   - **No Plaintext Fallback (Fail-Closed):** Token disimpan dalam amplop `SAC_DPAPI_V1:<base64_dpapi_blob>` dengan ACL file terbatas (`apply_secure_permissions`). Jika enkripsi OS gagal, `save_token_json()` melempar `GoogleAuthError` dan membatalkan penulisan tanpa pernah menyimpan plaintext.
   - **Secure Logout:** `delete_token()` menimpa isi file dengan byte nol sebelum melakukan `unlink()`.
   - **Redaksi Menyeluruh:** Pola `ya29.*`, `1//*`, `GOCSPX-*`, `"code_verifier"`, `"access_token"`, `"refresh_token"`, dan `Bearer ...` diredaksi sebelum masuk log atau GUI.

---

## 6. Google Drive Auto Setup (`integrations/google_drive.py`)

Implementasi pada `GoogleDriveClient`:
- **`ensure_app_folder(...)`:**
  1. Memeriksa `GOOGLE_DRIVE_FOLDER_ID` yang tersimpan secara lokal via `test_connection()` (memastikan masih ada, bertipe `application/vnd.google-apps.folder`, dan `trashed == false`).
  2. Jika ID lokal kosong atau tidak lagi valid/di Trash, mencari folder yang sudah ada via `find_existing_app_folder("Shopee Product Collector")` dengan prioritas `appProperties.app == "shopee_product_collector"` agar login ulang atau instalasi baru pada akun Google yang sama **tidak membuat folder duplikat**.
  3. Jika belum ditemukan, memanggil `create_app_folder("Shopee Product Collector")` lengkap dengan metadata `appProperties` dan menyimpan ID-nya secara persisten ke konfigurasi lokal pengguna (`ConfigService.set_drive_folder_id`).

---

## 7. Google Spreadsheet Auto Setup (`integrations/google_sheets.py`)

Implementasi pada `GoogleSheetsClient`:
- **`ensure_app_spreadsheet(...)`:**
  1. Memeriksa `GOOGLE_SPREADSHEET_ID` yang tersimpan (memastikan belum dihapus/masuk Trash via `drive_client.is_file_active()` lalu memvalidasi tab utama via `test_connection()` serta memastikan baris header `A1:F1` ada).
  2. Jika belum dikonfigurasi, mencari Spreadsheet berjudul `Shopee Affiliate Product Collection` melalui `drive_client.find_existing_spreadsheet_file(...)` (kompatibel dengan scope `drive.file` untuk file buatan aplikasi) agar login ulang **tidak membuat Spreadsheet duplikat**.
  3. Jika belum ada, memanggil `create_app_spreadsheet("Shopee Affiliate Product Collection")` dan langsung mengisi baris pertama (`A1:F1`) dengan 6 header resmi collector:
     - `Keyword` | `Product Title` | `Affiliate Link` | `Screenshot Link` | `Collected Timestamp` | `Status`
  4. Menyimpan Spreadsheet ID ke konfigurasi lokal pengguna (`ConfigService.set_spreadsheet_id`) dan nama dokumen ke `google_meta.json` untuk ditampilkan ramah pengguna di GUI.

**Koordinasi Resilien (`GoogleIntegrationManager.auto_setup_resources` & `GoogleService.connect_and_auto_setup`):**
- Jika setup Drive berhasil namun setup Spreadsheet gagal, ID folder Drive langsung dipersistensikan sehingga saat pengguna menekan `Selesaikan Setup`, folder Drive yang sama tetap digunakan kembali tanpa duplikasi.

---

## 8. Perubahan UI Google Integration (`gui/pages/google_page.py` & `dashboard_page.py`)

Seluruh kontrol teknis yang membingungkan pengguna awam dihapus dari GUI Google:
- **Dihapus dari UI:** Tombol pilih file `credentials.json`, input URL/ID Google Spreadsheet manual, input URL/ID Folder Drive manual, tombol Clear ID, dan panel diagnostik teknis OAuth/Client ID/Secret.
- **Tiga State UI Bersih pada `GooglePage`:**
  1. **Belum Terhubung (`disconnected`):** Menampilkan badge `Google Belum Terhubung`, penjelasan singkat fungsi penyimpanan otomatis, dan tombol utama **`Login Google`**.
  2. **Setup Belum Selesai (`setup_incomplete`):** Jika OAuth berhasil namun Drive atau Spreadsheet belum selesai dibuat, menampilkan indikator status login Google, indikator setup Drive, indikator setup Spreadsheet, pesan error tersanitasi yang jelas, tombol **`Selesaikan Setup`**, dan tombol **`Putuskan Akun Google`**.
  3. **Terhubung & Siap (`ready`):** Menampilkan badge **`✔ Google Connected`**, **`✔ Google Drive Ready`** (nama folder: `Shopee Product Collector`), **`✔ Google Sheets Ready`** (nama file: `Shopee Affiliate Product Collection`), ringkasan sync & jumlah produk tertunda, serta tiga tombol jelas: **`Cek Koneksi`**, **`Sinkronkan Produk Tertunda`**, dan **`Putuskan Akun Google`**.
- **Dashboard (`dashboard_page.py`):** Kartu `Google (Drive & Sheets)` kini jujur membedakan status `✔ Terhubung`, `● Selesaikan Setup`, dan `Belum Terhubung`.

---

## 9. Daftar File yang Diubah & Ditambahkan

**File Baru:**
- `integrations/token_store.py` — Penyimpanan token OAuth terenkripsi Windows DPAPI (`SAC_DPAPI_V1:`), fail-closed, dan penghapusan aman.
- `integrations/google_oauth_config.py` — Resolver konfigurasi OAuth Desktop Public Client aplikasi (`app_config`, konstanta publisher, bundled resource, atau fallback file).
- `tests/test_google_oauth_auto_setup.py` — Pengujian komprehensif 20 skenario OAuth, DPAPI secure storage, Drive/Sheets Auto Setup, sync, retry, dedup, dan fallback lokal.

**File yang Diubah:**
- `integrations/google_auth.py` — Scope minimal (`drive.file` + `spreadsheets`), PKCE `S256` + external browser loopback `127.0.0.1`, integrasi `SecureGoogleTokenStore`, dan redaksi error.
- `integrations/google_drive.py` — `find_existing_app_folder()`, `create_app_folder()`, `ensure_app_folder()`, `is_file_active()`, dan `find_existing_spreadsheet_file()`.
- `integrations/google_sheets.py` — `create_app_spreadsheet()` (otomatis mengisi 6 kolom header) dan `ensure_app_spreadsheet()`.
- `integrations/google_manager.py` — `GoogleAutoSetupResult`, `auto_setup_resources()`, penyimpanan nama display `drive_folder_name` & `spreadsheet_title` pada `google_meta.json`, dan pembaruan status kesiapan.
- `config.py` & `services/config_service.py` — Field `google_oauth_client_id`, `google_oauth_client_secret`, serta `set_oauth_client_config()`.
- `services/google_service.py` — `has_oauth_client_ready()`, `run_auto_setup()`, `connect_and_auto_setup()`, serta validasi status terperinci (`Setup Incomplete`, `Connected`).
- `utils/cli.py` — Menu CLI Google `[1]` terintegrasi auto-setup Drive & Sheets seusai login OAuth tanpa merusak opsi CLI lainnya.
- `gui/pages/google_page.py` & `gui/pages/dashboard_page.py` — Antarmuka 1-klik Google 3-state tanpa file JSON & URL manual.
- `shopee_product_collector.spec` — Dukungan opsional membundel `config/google_oauth_client.json` bila tersedia (tanpa menyertakan token pribadi atau `.env`).
- `tests/test_stage5_gui_group6.py` — Pembaruan total test GUI Group 6 sesuai 3 state UI baru.

---

## 10. Test yang Dijalankan & Hasil Test

Seluruh pengujian dijalankan pada environment terisolasi (`tmp_path` + mock REST Google Drive/Sheets & mock Playwright session, tanpa mengakses akun Google produksi, Shopee live, maupun database produksi):

| Suite / Tahap Pengujian | Cakupan Skenario | Hasil |
| --- | --- | --- |
| `tests/test_google_oauth_auto_setup.py` | 20 skenario wajib: OAuth sukses/cancel/gagal, DPAPI encrypt/decrypt & anti-copy antar instalasi, auto-refresh token expired, logout, fail-closed jika DPAPI gagal, Drive & Sheets Auto Setup anti-duplikat, 6 kolom header, upload PNG, sync, retry pending sync, deduplication, collector tetap jalan saat Google mati, dan verifikasi scope minimal `drive.file`. | **PASS** (`2/2` fungsi terintegrasi penuh) |
| `tests/test_stage5_gui_group6.py` | UI State 1 (`disconnected`), gagal sebagian ke State 2 (`setup_incomplete`) lalu `Selesaikan Setup` ke State 3 (`ready`), `Cek Koneksi`, Collector auto-sync, `Sinkronkan Produk Tertunda`, dan `Putuskan Akun Google` tanpa kebocoran ID/token. | **PASS** (`2/2`) |
| `tests/test_stage4_google_integration.py` | Kompatibilitas API Drive, Sheets, guard upload `assert_safe_screenshot_for_drive_upload`, redaksi rahasia, dan menu CLI Google. | **PASS** (`5/5`) |
| `tests/test_stage5_phase_a_services.py` | Isolasi path Desktop (`%LOCALAPPDATA%`), `ConfigService`, `SessionService`, `GoogleService`, dan `CollectorService`. | **PASS** (`7/7`) |
| **Full Regression Suite (`pytest -v`)** | Seluruh **82 pengujian** Stage 1–5 (Foundation, Session, Affiliate Link R-01, Collector, Screenshot, Google Integration, GUI Groups 1–7, QA Regressions, Offline Reliability, Packaging Audit, dan OAuth/Auto Setup). | **`82 / 82 PASSED`** (`126.27s`) |
| **CLI Check (`main.py --check-config`)** | Verifikasi startup CLI & kompatibilitas konfigurasi. | **PASS** (`exit code 0`) |
| **Invariansi Data Produksi & UI Offscreen Snapshot** | Memeriksa integritas SHA-256 `collector.db`, `.env`, `session_meta.json`, jumlah file PNG & profil browser, serta rendering visual `GooglePage`. | **PASS (`invariance_ok: true`)** |

**Hash Data Produksi Terverifikasi Tidak Berubah:**
- `collector.db`: `7a9a86f03b5ca043bd190eed93a0991ff2da1eb25236d964829c86a07b472a38`
- `.env`: `e50f3224c8068fa6dc8643c2fba0c2243429032062a43aafd9dfe1c2c8601879`
- `session/session_meta.json`: `76c642598fb3fe28a72901d56d8e14e459ad90da9ded36e9ffb57f4a2067d970` (`8` PNG & `1.407` entri `browser_profile`)

---

## 11. Potensi Risiko & Mitigasi

1. **Konfigurasi OAuth Client ID pada Build Produksi (`GOOGLE_OAUTH_CLIENT_ID` / `config/google_oauth_client.json`):**
   - Di repositori source publik saat ini, `DEFAULT_APP_OAUTH_CLIENT_ID` sengaja dikosongkan (`""`) agar tidak menanamkan credential project cloud ke repositori sebelum administrator mengisi Client ID Google Cloud Desktop App miliknya. Jika dijalankan tanpa Client ID terpasang (dan tanpa file `google_credentials.json`), aplikasi akan menampilkan pesan yang jelas bahwa konfigurasi OAuth aplikasi belum diisi oleh administrator.
2. **Scope `drive.file` & Spreadsheet/Folder Lama:**
   - Karena scope dibatasi ke `drive.file`, aplikasi secara desain hanya dapat melihat folder/Spreadsheet yang dibuat oleh aplikasi ini sendiri (atau dibuka langsung olehnya), bukan file Drive milik pengguna lainnya. Pengguna yang sudah pernah membuat folder manual secara eksternal perlu membiarkan auto-setup membuat folder aplikasi baru sekali (`Shopee Product Collector`) agar izin `drive.file` melekat otomatis.
3. **Pengujian Live Google Cloud OAuth API:**
   - Pengujian pada tahap ini menggunakan mock stateful Google Drive/Sheets API dan mock loopback OAuth flow secara terisolasi sesuai batasan untuk tidak menyentuh akun/data Google produksi dan tidak mengakses layanan eksternal live tanpa persetujuan. Verifikasi akhir *end-to-end* dengan akun Google khusus pengujian tetap disarankan sebelum distribusi luas.
4. **Executable Distribusi:**
   - `dist\ShopeeAffiliateCollector\ShopeeAffiliateCollector.exe` belum di-rebuild ulang pada tahap ini sesuai instruksi.

---

## 12. Status Kesiapan & Langkah Selanjutnya

- **Status:** **`READY FOR REVIEW`** (Source Code & Automated Tests Complete).
- **Langkah Selanjutnya (Menunggu Persetujuan Anda):**
  1. Meninjau implementasi dan perubahan antarmuka di `google_page.py`, `google_auth.py`, `token_store.py`, `google_drive.py`, dan `google_sheets.py`.
  2. Jika siap menuju uji coba akun Google khusus pengujian (*sandbox testing account*), menyediakan OAuth 2.0 Desktop Client ID melalui `GOOGLE_OAUTH_CLIENT_ID` (atau `config/google_oauth_client.json`) dengan API **Google Drive API** & **Google Sheets API** aktif pada Google Cloud Project terkait.
  3. Setelah review dan pengujian terisolasi disetujui, barulah melakukan *rebuild* PyInstaller EXE (`shopee_product_collector.spec`).
