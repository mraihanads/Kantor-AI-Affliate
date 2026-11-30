# Laporan Audit Keamanan & Integrasi — Google OAuth Simplification & Auto Setup

> **Tanggal Audit:** 29 November 2026  
> **Lingkup:** Audit mendalam berbasis verifikasi kode sumber aktual dan perilaku pustaka runtime (`google-auth-oauthlib 1.5.0`, `requests-oauthlib`, `google-auth`, Windows `crypt32.dll` DPAPI, `integrations/*`, `services/google_service.py`, `database/db.py`, dan `gui/pages/google_page.py`).  
> **Batasan Dipatuhi:** Tanpa mengubah implementasi, tanpa live Google testing, tanpa menyentuh akun/data produksi, tanpa live Shopee, dan tanpa rebuild EXE.

---

## Ringkasan Eksekutif

Implementasi fondasi keamanan dan arsitektur auto-setup secara umum sudah kuat (PKCE `S256`, validasi `state` CSRF, browser eksternal + loopback `127.0.0.1`, enkripsi token Windows DPAPI fail-closed, pembatasan scope `drive.file`, guard upload screenshot, dan deduplikasi SQLite/Sheets).

Namun, **audit verifikasi pustaka aktual menemukan 1 masalah berisiko tinggi (*High*) dan beberapa risiko menengah (*Medium*) yang wajib ditangani/diketahui sebelum melaksanakan *isolated live Google testing***, terutama perilaku Google OAuth ketika *re-login* tidak mengembalikan `refresh_token` (`prompt="consent"` belum dikirim) dan kebutuhan `client_secret` pada Desktop App OAuth Google Cloud.

---

## 1. Hasil Audit OAuth (`integrations/google_auth.py`, `integrations/google_oauth_config.py`)

| Aspek OAuth | Status | Bukti Teknis Terverifikasi |
| --- | --- | --- |
| **PKCE `S256`** | **PASS** | Diinspeksi langsung pada `google_auth_oauthlib.flow.Flow.authorization_url` & `fetch_token`: `autogenerate_code_verifier=True` menghasilkan 128-karakter `SystemRandom` `code_verifier`, menghitung `code_challenge = base64url(SHA256(verifier))` (`code_challenge_method=S256`), dan mengirim `code_verifier` saat penukaran token. |
| **Desktop Flow & Browser Eksternal** | **PASS** | `InstalledAppFlow.from_client_config` + `run_local_server(open_browser=True)` membuka browser sistem operasi eksternal (`webbrowser.get().open(...)`). Tidak menggunakan embedded WebView. |
| **Loopback Callback `127.0.0.1`** | **PASS** | `server_kwargs["host"] = "127.0.0.1"` dan `port = 0` (ephemeral port) via `_ExclusiveWSGIServer`. |
| **`state` Parameter & Proteksi CSRF** | **PASS** | Diuji empiris dengan `OAuth2Session`: `authorization_url()` membentuk token `state` acak yang tersimpan di `oauth2session._state`; `fetch_token()` memanggil `parse_request_uri_response(..., state=self._state)` dan melempar `MismatchingStateError (mismatching_state)` apabila `state` callback tidak cocok. |
| **Validasi Callback, User Cancel & Timeout** | **PASS** | Penolakan akses di browser memicu `AccessDeniedError (access_denied)` yang ditangkap menjadi pesan `GoogleAuthError("Login Google dibatalkan...")`. Timeout socket lokal memicu `WSGITimeoutError` (turunan `AttributeError`), ditangkap aman pada baris `406`–`412` `google_auth.py`. |
| **Tidak Ada Secret di EXE** | **PASS** | `DEFAULT_APP_OAUTH_CLIENT_ID` & `DEFAULT_APP_OAUTH_CLIENT_SECRET` di `google_oauth_config.py` kosong (`""`). Bila nanti diisi oleh admin/publisher, dokumentasi secara tegas memperlakukan aplikasi desktop sebagai public client (tidak mengandalkan kerahasiaan `client_secret`). |
| **Refresh Token & Alur Re-login** | **FAIL / RISIKO TINGGI** | Lihat **Temuan Masalah #1** di bawah (`prompt="consent"` tidak dikirim dan `refresh_token=None` ditolak oleh `Credentials.from_authorized_user_info`). |
| **Kesiapan Client Config Public Desktop** | **PASS WITH WARNINGS** | Lihat **Temuan Masalah #2** terkait perbedaan antara Desktop client Google Cloud yang tetap menuntut `client_secret` pada token endpoint vs konfigurasi ID saja. |

---

## 2. Hasil Audit Secure Token Storage (`integrations/token_store.py`)

| Aspek Penyimpanan Token | Status | Bukti Teknis Terverifikasi |
| --- | --- | --- |
| **Enkripsi Windows DPAPI** | **PASS** | `WindowsDpapiBackend` memanggil `crypt32.CryptProtectData` / `CryptUnprotectData` dengan flag `CRYPTPROTECT_UI_FORBIDDEN (0x1)`. Terverifikasi pada runtime Windows saat ini (`DPAPI ok_enc: True ok_dec: True`) dan dalam `test_google_oauth_auto_setup.py`. |
| **Tidak Ada Plaintext & Fail-Closed** | **PASS** | Token disimpan dalam amplop `SAC_DPAPI_V1:<base64>`. Jika `backend.encrypt()` melempar error atau plaintext terdeteksi di hasil enkripsi, `save_token_json()` melempar `GoogleAuthError` sebelum membuat/mengganti file. Tidak ada fallback plaintext. |
| **Konsistensi Entropy & User Binding** | **PASS** | `derive_installation_entropy(token_path)` menggunakan `os.path.normcase(str(Path(token_path).resolve()))` -> SHA-256 sebagai `pOptionalEntropy`. Salinan file token terenkripsi ke folder instalasi lain terbukti gagal didekripsi (`GoogleAuthError`). |
| **Redaksi Log & Isolasi Database** | **PASS** | `sanitize_google_error()` & `sanitize_gui_log_text()` menyaring `ya29.*`, `1//*`, `GOCSPX-*`, `"access_token"`, `"refresh_token"`, `"code_verifier"`, dan `Bearer ...`; pustaka pihak ketiga dibungkam ke level `WARNING`. Token tidak pernah disimpan di `collector.db`. |
| **Penanganan Corrupt / Undecryptable Token** | **PASS** | Header rusak, base64 tidak valid, atau gagal dekripsi DPAPI memicu `GoogleAuthError` di `load_token_json()`, lalu ditangani aman di `_load_raw_token_credentials()` (`return None`) -> status menjadi `Invalid Token` / `"Sesi Google Berakhir"` tanpa crash. |
| **Logout & Klaim Zero-Wipe** | **PASS WITH WARNINGS** | Lihat **Temuan Masalah #3** di bawah: penghapusan file aman secara praktis karena token terenkripsi DPAPI, **tetapi secure memory wipe (RAM) & physical SSD NAND wipe tidak dapat dijamin oleh Python**. |

---

## 3. Hasil Audit Scope OAuth

- **Scope Terdaftar (`GOOGLE_SCOPES` di `integrations/google_auth.py`):**
  1. `https://www.googleapis.com/auth/drive.file`
  2. `https://www.googleapis.com/auth/spreadsheets`
- **Evaluasi Keamanan:**
  - Scope Drive telah berhasil diturunkan dari akses penuh (`/auth/drive`) menjadi `drive.file`, sehingga aplikasi **tidak dapat melihat, membaca, maupun memodifikasi** folder/file pribadi lain di Google Drive pengguna selain yang dibuat oleh aplikasi ini.
  - Scope `spreadsheets` tetap digunakan untuk membaca baris eksisting (deduplikasi), menulis header 6 kolom, serta menambah/memperbaiki baris produk. *(Catatan: Google Sheets API v4 tidak menyediakan scope per-file terpisah seperti `drive.file`, sehingga layar persetujuan OAuth Google tetap menampilkan izin manajemen Google Sheets — wajar sesuai arsitektur Google API, namun perlu lolos verifikasi OAuth Consent Screen bila dipublikasikan luas).*

---

## 4. Hasil Audit Google Drive & Google Sheets Auto Setup

| Komponen | Status | Temuan Audit |
| --- | --- | --- |
| **Pembuatan & Pencarian Folder Drive** | **PASS** | `GoogleDriveClient.ensure_app_folder()` memeriksa ID tersimpan via `test_connection()` (memastikan tipe folder & `trashed=false`), lalu mencari folder bernama `Shopee Product Collector` via `find_existing_app_folder()` dengan `appProperties.app == "shopee_product_collector"` sebelum membuat folder baru. Login ulang tidak menduplikasi folder. |
| **Kompatibilitas `drive.file` untuk Drive & Sheets** | **PASS WITH WARNINGS** | Folder yang dibuat `create_app_folder()` dan file PNG yang diunggah `upload_screenshot()` ke folder tersebut sepenuhnya kompatibel dengan `drive.file`. Spreadsheet yang dibuat via `sheets.spreadsheets().create()` otomatis dimiliki oleh OAuth client ID yang sama sehingga juga terlihat pada `find_existing_spreadsheet_file()` di Drive API dengan `drive.file`. *(Batasan wajar: folder/Spreadsheet lama yang dibuat manual lewat web browser sebelum memakai app tidak akan terlihat oleh scope `drive.file`, sehingga app akan membuat folder/sheet khusus app sekali).* |
| **Pembuatan & Pencarian Spreadsheet** | **PASS** | `GoogleSheetsClient.ensure_app_spreadsheet()` memverifikasi ID aktif (`drive_client.is_file_active()` mencegah penggunaan sheet di Trash), melakukan `ensure_headers_and_load_existing()`, mencari judul `Shopee Affiliate Product Collection` via Drive `files.list` jika ID belum tersimpan, atau membuat Spreadsheet baru lengkap dengan 6 header (`GOOGLE_SHEETS_HEADERS`: `Keyword`, `Product Title`, `Affiliate Link`, `Screenshot Link`, `Collected Timestamp`, `Status`). |
| **Persistensi ID & Kegagalan Parsial** | **PASS** | `ConfigService.set_drive_folder_id()` dan `set_spreadsheet_id()` langsung dipanggil pada callback `on_drive_ready` dan `on_sheets_ready`. Bila setup Drive berhasil tetapi Sheets gagal, ID Drive sudah tersimpan sehingga percobaan ulang (`Selesaikan Setup`) tidak membuat folder ganda. |
| **Pergantian Akun Google pada PC yang Sama** | **WARNING** | Lihat **Temuan Masalah #4** di bawah (`disconnect_account()` belum membersihkan `GOOGLE_DRIVE_FOLDER_ID` / `GOOGLE_SPREADSHEET_ID` sebelumnya). |

---

## 5. Hasil Audit Sync & Database (`integrations/google_manager.py`, `database/db.py`)

- **Pending Sync & Retry:** `ProductDatabase.list_unsynced_products()` menyaring baris dengan `link_status != 'cancelled'` dan `(sheets_status IN ('pending', 'failed') OR (TRIM(screenshot_path) != '' AND drive_status IN ('pending', 'failed')))`.
- **Upload Gagal / Sync Gagal:** Jika Drive gagal, `screenshot_drive_link` dipaksa `""`, status baris ditandai `drive_upload_failed`, produk tetap tersimpan aman di SQLite. Pada retry berikutnya, Drive diunggah ulang dan `append_or_repair_row(..., allow_repair_update=is_retry and drive_ok)` memperbarui kolom `D:F` baris existing di Sheets secara *in-place* tanpa membuat baris ganda.
- **Deduplikasi:** `_row_dedup_signatures` memeriksa `aff:<normalized_url>` dan `kw_title:<norm_kw>:<norm_title>` terhadap isi sheet dan batch berjalan (`existing_signatures.add`), sehingga retry maupun re-sync tidak menduplikasi baris.
- **Google Tidak Tersedia / Offline:** `CollectorService.run_collection()` tetap menyelesaikan pengumpulan produk, screenshot, Review Gate, dan penyimpanan SQLite secara lokal, menandai `google_sync_note="Pending (...)"` untuk disinkronkan nanti ketika Google sudah terhubung.
- **Keutuhan Database Produksi:** Terbukti 100% tidak berubah (`collector.db` SHA-256 identik).
- **Status:** **PASS**.

---

## 6. Hasil Audit GUI (`gui/pages/google_page.py`, `gui/pages/dashboard_page.py`)

- State `disconnected`, `setup_incomplete`, dan `ready` terpisah rapi, tidak ada pemilihan `.json` maupun input URL manual, ID Drive/Spreadsheet/token tidak pernah ditampilkan ke layar, pesan error melewati `sanitize_google_ui_text()`, dan Dashboard memperbarui status koneksi secara akurat (`Belum Terhubung`, `● Selesaikan Setup`, `✔ Terhubung`).
- **Catatan Interaksi UI dengan Temuan #1 & #4:**
  - Bila Temuan #1 terjadi pada live OAuth (Google tidak mengirim `refresh_token` pada re-login), `GooglePage.refresh_status()` akan menampilkan `"Sesi Google Berakhir"` tepat setelah consent berhasil.
  - Lihat juga **Temuan Masalah #5** (minor) mengenai akses tombol reset saat state token korup.

---

## 7. Masalah yang Ditemukan, Tingkat Risiko & Usulan Perbaikan

### Masalah #1 — Kegagalan Persisten Token Saat Re-Login Tanpa `refresh_token` (**Risiko: HIGH — Blocker Potensial Live Test**)
- **Fakta Terverifikasi:**
  - Inspeksi sumber `google.oauth2.credentials.Credentials.from_authorized_user_info` membuktikan pustaka **mewajibkan keberadaan field `"refresh_token"`** (`keys_needed = {"refresh_token", "client_id", "client_secret"}`). Bila `refresh_token` bernilai `None`, `Credentials.to_json()` membuang key `"refresh_token"`, dan pemanggilan ulang `from_authorized_user_info()` langsung melempar `ValueError: missing fields refresh_token`.
  - Di `integrations/google_auth.py` (`connect_interactive()`), `InstalledAppFlow.run_local_server()` hanya menyertakan `access_type="offline"` **tanpa `prompt="consent"`**, sedangkan di `gui/pages/google_page.py` tombol `Putuskan Akun Google` memanggil `disconnect_account(revoke_remote=False)`.
- **Dampak Operasional:**
  - Pada akun Google uji yang **sudah pernah menyetujui** aplikasi ini sebelumnya (misalnya login ulang setelah `Putuskan Akun Google`, pindah ke direktori uji baru, atau tes kedua dengan akun uji yang sama), Google secara standar **tidak mengirimkan `refresh_token` lagi** pada respons token kedua — hanya `access_token`.
  - Akibatnya, tepat setelah login OAuth browser selesai dan token dienkripsi ke disk, pemanggilan `get_status()` / `_load_raw_token_credentials()` melempar `ValueError`, menangkapnya menjadi `None`, dan aplikasi langsung menganggap akun **`Invalid Token` / belum login** meskipun login baru saja berhasil.
- **Usulan Perbaikan:**
  1. Pada `GoogleAuthManager.connect_interactive()` (untuk call `flow.run_local_server(**server_kwargs)`), teruskan parameter `prompt="consent"` (dengan cek dukungan parameter `authorization_url` / `**kwargs`) agar Google selalu menerbitkan `refresh_token` pada setiap sesi login eksplisit.
  2. Aktifkan `revoke_remote=True` secara default (best-effort, tidak memblokir jika offline) pada `Putuskan Akun Google` di `GooglePage.disconnect_google()`.
  3. Sebagai *defense-in-depth* di `_load_raw_token_credentials()`, tangani kasus token tanpa `refresh_token` secara eksplisit (hanya boleh dianggap valid sementara belum expired, tanpa melempar `missing fields refresh_token`).

### Masalah #2 — Kebutuhan `client_secret` Google Cloud Desktop App vs Konfigurasi ID Saja (**Risiko: MEDIUM-HIGH**)
- **Fakta Terverifikasi:**
  - `Flow.fetch_token()` di `google-auth-oauthlib` secara bawaan mengirim `kwargs.setdefault("client_secret", self.client_config["client_secret"])`, dan `google_oauth_config.py` mengisi `"client_secret": ""` bila `GOOGLE_OAUTH_CLIENT_SECRET` kosong.
  - Pada Google Cloud Console, tipe kredensial **Desktop app (`installed`)** secara default selalu dibuat beserta `client_secret` (meski Google mendokumentasikannya sebagai non-confidential public client). Endpoint `https://oauth2.googleapis.com/token` Google umumnya mengembalikan `400/401 invalid_client` jika `client_secret` milik Desktop app dikosongkan (`""`) saat pertukaran kode / refresh grant (`google.oauth2._client.refresh_grant` juga mengirim `"client_secret": client_secret`).
- **Dampak:** Jika admin nanti hanya mengisi `GOOGLE_OAUTH_CLIENT_ID` tanpa `GOOGLE_OAUTH_CLIENT_SECRET` untuk OAuth Client bertipe Desktop app Google Cloud, login live OAuth kemungkinan gagal dengan error `invalid_client`. Selain itu, saat ini `DEFAULT_APP_OAUTH_CLIENT_ID` masih kosong sehingga wajib diisi di `.env` uji atau `config/google_oauth_client.json` sebelum live test.
- **Usulan Perbaikan:**
  - Pastikan panduan setup administrator untuk live testing secara jelas meminta `GOOGLE_OAUTH_CLIENT_ID` **dan** `GOOGLE_OAUTH_CLIENT_SECRET` dari OAuth Desktop App (atau file `config/google_oauth_client.json`), sekaligus mendokumentasikan bahwa `client_secret` Desktop App bukan rahasia keamanan (*public client* sesuai RFC 8252).
  - Pada `connect_interactive` / `from_client_config`, jika `client_secret` benar-benar tidak ada pada tipe public client tanpa secret (mis. UWP/iOS custom), sebaiknya tidak mengirim parameter `client_secret=""` secara paksa bila `None`.

### Masalah #3 — Batasan Teknis Python & Windows pada Klaim Zero-Wipe (**Risiko: LOW-MEDIUM — Kejujuran Teknis**)
- **Fakta Terverifikasi (`integrations/token_store.py`):**
  - `delete_token()` menimpa file token dengan `b"\x00"` lalu memanggil `unlink()` (tanpa `os.fsync`). Pada SSD modern (*wear leveling*), sistem file NTFS journaling, dan Volume Shadow Copy, overwrite file sebelum `unlink()` **tidak menjamin penghapusan fisik di media penyimpanan**. Namun karena sejak awal isi file tersebut hanya **DPAPI ciphertext (`SAC_DPAPI_V1:`)**, data sisa pada blok fisik tetap tidak dapat dibaca tanpa LSA master key pengguna Windows.
  - Di sisi **RAM / memori proses**: string JSON & bytes token Python bersifat *immutable*, serta `WindowsDpapiBackend.decrypt()` memanggil `LocalFree()` tanpa `RtlSecureZeroMemory` dan tanpa `ctypes.memset(..., 0, ...)` pada buffer `ctypes`. Oleh karena itu, **implementasi ini TIDAK menjamin secure memory wipe pada RAM**.
- **Usulan Perbaikan:**
  - Dokumentasikan secara jujur bahwa keamanan mengandalkan **enkripsi DPAPI saat diam (*at-rest*) + penghapusan file terenkripsi**, dan **tidak mengklaim *secure memory wipe***. Opsional: tambahkan `ctypes.memset` sebelum `LocalFree` dan `os.fsync` pada `delete_token()` untuk kebersihan tambahan, tanpa mengubah fakta keterbatasan GC string Python.

### Masalah #4 — Sisa Konfigurasi Folder/Sheet & Nama di `google_meta.json` Saat Ganti Akun Google (**Risiko: MEDIUM**)
- **Fakta Terverifikasi (`integrations/google_manager.py`, `services/google_service.py`):**
  - `disconnect_account()` hanya menghapus `google_token.json` dan mereset `last_validated_at`, namun tetap mempertahankan `GOOGLE_DRIVE_FOLDER_ID`, `GOOGLE_SPREADSHEET_ID` di `.env`, serta `drive_folder_name` dan `spreadsheet_title` di `google_meta.json`.
  - Skenario aman bila User A pindah ke User B dan folder/sheet A bersifat private (panggilan `test_connection` akan gagal `403/404` -> auto-setup membuat/menemukan milik User B). Namun bila folder/sheet A kebetulan di-share dengan User B atau masih bisa diakses User B, maka User B akan memakai folder/sheet milik User A. Selain itu bila User disconnect lalu masuk state `disconnected`, metadata lama tetap tertinggal di disk.
- **Usulan Perbaikan:**
  - Pada `disconnect_account()`, bersihkan juga `clear_resource_names=True` di `google_meta.json` dan pertimbangkan membersihkan `GOOGLE_DRIVE_FOLDER_ID` & `GOOGLE_SPREADSHEET_ID` pada logout eksplisit — karena pada login ulang berikutnya auto-setup tetap menemukan kembali folder `Shopee Product Collector` dan Spreadsheet `Shopee Affiliate Product Collection` milik akun yang login tanpa membuat duplikat!

### Masalah #5 — UX Minor Saat Token Lokal Korup (`Invalid Token` / Beda User Windows) (**Risiko: LOW**)
- **Fakta Terverifikasi (`gui/pages/google_page.py`):**
  - Jika file `google_token.json` korup atau disalin dari akun Windows lain, `auth_status.status_label` bernilai `"Invalid Token"`, `refresh_status()` mengarahkan GUI ke State 1 (`disconnected`) dengan badge `"Sesi Google Berakhir"`, dan hanya menampilkan tombol `Login Google`. Tombol tersebut menimpa token korup saat login baru berhasil, sehingga tetap aman, namun belum ada tombol eksplisit `"Hapus Sesi Rusak"` bila pengguna ingin membersihkan file korup tersebut tanpa login ulang.

---

## 8. Risiko yang Belum Terselesaikan (Menunggu Isolated Live Testing)

1. **Verifikasi Protokol HTTP Nyata ke `accounts.google.com`, `oauth2.googleapis.com`, `drive/v3`, dan `sheets/v4`:** Seluruh 82 pengujian saat ini memakai mock terisolasi; perilaku nyata Google OAuth Consent Screen (status *Testing mode* / daftar *Test Users* di Google Cloud Console, peringatan scope `spreadsheets`, serta waktu tanggap jaringan Windows terhadap loopback `127.0.0.1`) belum diuji terhadap server Google sungguhan.
2. **Perilaku Google Drive `files.list` dengan Scope `drive.file` pada Akun Riil:** Perlu dikonfirmasi langsung pada akun Google pengujian bahwa Spreadsheet yang dibuat via `sheets.spreadsheets().create()` langsung muncul pada query `drive.files().list(q="mimeType='application/vnd.google-apps.spreadsheet'...")` menggunakan token berscope `drive.file` + `spreadsheets` saat login kedua dijalankan.
3. **Kesesuaian `WSGITimeoutError` & `/favicon.ico` di Berbagai Browser Windows (Chrome/Edge):** Walaupun alur navigasi utama loopback mengembalikan respons pada request pertama, perilaku spesifik redirect dari browser tertentu tetap perlu diverifikasi pada *isolated live test*.

---

## 9. Test yang Dijalankan & Keutuhan Data Produksi

- **Test Suite Penuh (`pytest -q --tb=short`):** **`82 / 82 PASSED`** (`122.98s`), mencakup:
  - `tests/test_google_oauth_auto_setup.py` (20 skenario OAuth, PKCE, DPAPI encryption & anti-copy, fail-closed, auto-setup anti-duplikat, header, sync, retry, dedup, fallback lokal, scope minimal).
  - `tests/test_stage5_gui_group6.py` (3 state UI `GooglePage`, recovery setup parsial, collector sync, logout).
  - `tests/test_stage4_google_integration.py` (guard upload screenshot Drive, redaksi rahasia, CLI menu).
  - Seluruh suite regresi Stage 1–5 (Foundation, Session, R-01 Affiliate Link, Collector, Screenshot, GUI Groups 1–7, QA Regressions, Offline Reliability, Packaging Audit).
- **Verifikasi Invariansi Data Produksi (`invariance_ok: true`):**
  - `collector.db`: SHA-256 `7a9a86f03b5ca043bd190eed93a0991ff2da1eb25236d964829c86a07b472a38` *(tidak berubah)*
  - `.env`: SHA-256 `e50f3224c8068fa6dc8643c2fba0c2243429032062a43aafd9dfe1c2c8601879` *(tidak berubah)*
  - `session/session_meta.json`: SHA-256 `76c642598fb3fe28a72901d56d8e14e459ad90da9ded36e9ffb57f4a2067d970` (`8` PNG & `1.407` entri `browser_profile` utuh).

---

## 10. Status Kesiapan untuk Isolated Live Testing

- **Status Kesiapan:** **`NOT READY — CONDITIONAL PASS (Perlu Patch Kecil pada Temuan #1 & Konfigurasi Client Testing Sebelum Live Test)`**
- **Rekomendasi Sebelum Mengizinkan Isolated Live Test (1–2 perbaikan terfokus):**
  1. Perbaiki **Temuan #1 (`prompt="consent"` + `revoke_remote=True` / penanganan `refresh_token` opsional)** agar login ulang pada akun uji tidak gagal karena hilangnya `refresh_token`.
  2. Terapkan **Temuan #4** (bersihkan `GOOGLE_DRIVE_FOLDER_ID` & `GOOGLE_SPREADSHEET_ID` serta `google_meta.json` saat `Putuskan Akun Google`) agar perpindahan akun di satu PC bersih dan aman.
  3. Tambahkan test regresi khusus untuk skenario *re-login* dan ganti akun sebelum masuk ke *isolated live Google testing* menggunakan akun pengujian terpisah (`--user-data-dir E:\TEMP\...`).
