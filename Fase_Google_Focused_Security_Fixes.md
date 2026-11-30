# Laporan Perbaikan Keamanan Terfokus — Google OAuth Simplification & Auto Setup

> **Tanggal:** 29 November 2026  
> **Dasar Perbaikan:** [Fase_Google_Security_Integration_Review.md](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/Fase_Google_Security_Integration_Review.md)  
> **Batasan Dipatuhi:** Perbaikan terfokus tanpa refactoring luas, tanpa rebuild EXE, tanpa live Google testing, tanpa live Shopee collection, dan tanpa perubahan data/akun produksi.

---

## 1. Masalah yang Diperbaiki

1. **OAuth Refresh Token saat Re-Login (`HIGH`):** Mencegah hilangnya `refresh_token` ketika Google tidak mengirim ulang `refresh_token` pada autentikasi kedua, memverifikasi `refresh_token` lama sebelum dipakai ulang, mengevaluasi penggunaan `prompt="consent"` & `access_type="offline"` secara selektif, serta melindungi sesi valid yang ada jika login gagal, dibatalkan, atau menerima credentials parsial/invalid.
2. **Konsistensi `disconnect_account()` (`MEDIUM`):** Membersihkan token lokal terenkripsi DPAPI, `GOOGLE_DRIVE_FOLDER_ID`, `GOOGLE_SPREADSHEET_ID`, serta metadata akun di `google_meta.json`, dengan pencabutan token jarak jauh (*best-effort*) yang tetap menyelesaikan logout lokal secara penuh meskipun Google sedang offline.
3. **Koreksi Klaim Secure Wipe (`LOW-MEDIUM`):** Meluruskan dokumentasi, komentar kode, dan pesan log pada `token_store.py` dan `google_auth.py` agar tidak mengklaim penghapusan deterministik memori Python (RAM) maupun penghapusan sektor fisik SSD/NTFS, sembari mempertahankan enkripsi DPAPI fail-closed tanpa fallback plaintext.
4. **Recovery Token Lokal Rusak (`LOW`):** Menambahkan deteksi konsisten, banner peringatan yang jelas, serta tombol/aksi **`Hapus Sesi Rusak`** di GUI sehingga pengguna dapat membersihkan token lokal yang korup atau tidak dapat didekripsi lalu login kembali tanpa mengganggu produk lokal, screenshot, sesi Shopee, atau konfigurasi lain.

---

## 2. File yang Berubah

| File | Perubahan Terfokus |
| --- | --- |
| [google_auth.py](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/integrations/google_auth.py) | Evaluasi selektif `prompt="consent"` + `access_type="offline"`, validasi ketat token sebelum simpan (`_save_token_securely`), verifikasi & pemeliharaan `refresh_token` lama saat re-login (`_verify_reusable_refresh_token`, `_resolve_relogin_refresh_token`), pelacakan penolakan refresh permanen (`invalid_grant`), `disconnect_token_detailed()`, serta status konsisten `Invalid Token`. |
| [token_store.py](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/integrations/token_store.py) | Koreksi docstring/komentar mengenai batas teknis `delete_token()` & DPAPI pada Windows/Python, serta `ctypes.memset` best-effort pada buffer tak terkelola sebelum `LocalFree()`. Tetap DPAPI fail-closed tanpa fallback plaintext. |
| [config_service.py](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/services/config_service.py) | Menambahkan `clear_google_resource_ids()` untuk membersihkan `GOOGLE_DRIVE_FOLDER_ID` dan `GOOGLE_SPREADSHEET_ID` pada `.env` pengguna secara atomik dalam satu reload. |
| [google_manager.py](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/integrations/google_manager.py) | Menambahkan `reset_sync` & `clear_google_metadata()` untuk membersihkan `google_meta.json`, serta field opsional `disconnect_message` dan `remote_revoked` pada `GoogleIntegrationStatusReport`. |
| [google_service.py](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/services/google_service.py) | Memperbarui `disconnect_account(revoke_remote=True)` agar membersihkan token, ID Drive/Spreadsheet, dan metadata Google dengan pesan status jelas (termasuk skenario offline), serta menambahkan `clear_corrupt_session()`. |
| [google_page.py](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/gui/pages/google_page.py) | Menambahkan `corrupt_session_banner` dan tombol `Hapus Sesi Rusak` (`clear_corrupt_session()`), badge `"Sesi Google Rusak"`, serta pembaruan `disconnect_google()` (`revoke_remote=True`) yang menampilkan status offline secara jujur. |
| [dashboard_page.py](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/gui/pages/dashboard_page.py) | Memperbarui kartu status Google di Dashboard untuk menampilkan `"●  Sesi Rusak"` (`Invalid Token`) dan `"●  Sesi Berakhir"` (`Expired / Re-auth Required`). |
| [test_google_focused_security_fixes.py](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/tests/test_google_focused_security_fixes.py) | Menambahkan test regresi terisolasi untuk seluruh skenario perbaikan pada fase ini. |

---

## 3. Penanganan Refresh Token (`integrations/google_auth.py`)

- **PKCE & Browser Eksternal Dipertahankan:** `InstalledAppFlow` tetap menggunakan `autogenerate_code_verifier=True` (PKCE `S256`), `host="127.0.0.1"`, `port=0`, dan browser eksternal (`open_browser=True` default).
- **Evaluasi Selektif `access_type="offline"` & `prompt="consent"`:**
  - `access_type="offline"` dikirim saat flow mendukungnya.
  - `_should_request_consent_prompt()` hanya mengirim `prompt="consent"` apabila **benar-benar diperlukan**: login pertama/belum ada token, token rusak/tak terbaca, `client_id` berubah, `force_consent=True`, atau `refresh_token` sebelumnya pernah ditolak (`_refresh_invalidated` / `_force_next_consent`). Jika sudah ada `refresh_token` lokal yang dapat digunakan, consent tidak dipaksakan berulang kali.
- **Perlindungan Sesi Saat Login Gagal / Dibatalkan / Parsial:**
  - Sesi lokal disnapshot sebelum browser dibuka; pembatalan (`access_denied`, `TimeoutError`, `KeyboardInterrupt`), kegagalan OAuth, atau credentials parsial (kosong, `token=""`, `"[REDACTED]"`, atau tanpa `refresh_token` yang valid) **tidak pernah menimpa atau menghapus** token valid yang sudah tersimpan.
  - `_save_token_securely()` memvalidasi `token` dan `refresh_token` sebelum melakukan enkripsi DPAPI.
- **Re-login Tanpa `refresh_token` Baru & Pemeriksaan Token Lama:**
  - `_resolve_relogin_refresh_token()` memeriksa kecocokan `client_id` dan memverifikasi `refresh_token` lama via `_verify_reusable_refresh_token()` (probe `refresh(Request())`).
  - Jika server OAuth menolak (`RefreshError` / `invalid_grant` / `revoked`), token lama dianggap tidak valid, `_force_next_consent` disetel `True`, token parsial tidak disimpan, dan user mendapat pesan error jelas untuk mengklik `Login Google` ulang (yang otomatis mengirim `prompt="consent"`).
  - Jika hanya pemeriksaan jaringan gagal karena lingkungan uji offline (`TransportError` / `OSError`), `refresh_token` lama yang belum pernah ditolak tetap dipertahankan agar skenario offline mock dan re-login tetap stabil.

---

## 4. Penanganan Disconnect (`services/google_service.py`, `integrations/google_manager.py`, `services/config_service.py`, `gui/pages/google_page.py`)

- **Remote Revoke Best-Effort + Konsistensi Offline:** `disconnect_account(revoke_remote=True)` membaca token sebelum penghapusan untuk mencoba POST pencabutan ke endpoint Google (`timeout=3.0` detik). Apabila Google tidak terjangkau/offline atau mengembalikan error jaringan, proses logout lokal tetap berjalan hingga tuntas dengan pesan status informatif bahwa izin di server Google belum dapat dicabut saat offline.
- **Pembersihan State Lokal Lengkap & Terisolasi:**
  1. File `google_token.json` dihapus via `SecureGoogleTokenStore.delete_token()`.
  2. `GOOGLE_DRIVE_FOLDER_ID` dan `GOOGLE_SPREADSHEET_ID` dibersihkan melalui `ConfigService.clear_google_resource_ids()`.
  3. Metadata akun di `google_meta.json` (`last_validated_at`, `last_sync_at`, `drive_folder_name`, `spreadsheet_title`) dibersihkan via `GoogleIntegrationManager.clear_google_metadata()`.
- **Data Lokal & Remote Tetap Aman:** Tidak ada pemanggilan delete pada Google Drive/Sheets, seluruh produk & antrean pending sync di `collector.db`, screenshot PNG lokal, konfigurasi non-Google (mis. `BROWSER_CHANNEL`, `GOOGLE_OAUTH_CLIENT_ID`), serta seluruh file sesi Shopee tetap utuh tanpa perubahan.

---

## 5. Koreksi Klaim Secure Wipe (`integrations/token_store.py`, `integrations/google_auth.py`)

- Komentar, docstring, dan pesan log kini menyatakan secara akurat bahwa:
  - Kerahasiaan *at-rest* bergantung pada **enkripsi Windows DPAPI** (`SAC_DPAPI_V1:`), fail-closed apabila enkripsi gagal, tanpa fallback plaintext.
  - Penimpaan `b"\x00"` sebelum `unlink()` bersifat *best-effort* dan **tidak menjamin penghapusan fisik** pada SSD (*wear leveling*), NTFS journaling, atau Volume Shadow Copy.
  - String/bytes Python yang *immutable* di RAM **tidak dapat di-zero-wipe secara deterministik** oleh Python (hanya buffer unmanaged OS hasil `CryptProtectData`/`CryptUnprotectData` yang di-`ctypes.memset(0)` sebelum `LocalFree`).

---

## 6. Recovery Token Rusak (`gui/pages/google_page.py`, `gui/pages/dashboard_page.py`, `services/google_service.py`)

- Token lokal yang korup, termodifikasi, atau berasal dari instalasi/akun Windows lain menghasilkan status `"Invalid Token"` secara konsisten baik pada cek lokal maupun cek koneksi.
- GUI `GooglePage` menampilkan badge `"Sesi Google Rusak"`, banner peringatan `"Sesi Google lokal rusak atau tidak dapat didekripsi sehingga tidak dapat digunakan..."`, dan tombol **`Hapus Sesi Rusak`** (`clear_corrupt_btn`).
- Dashboard menampilkan badge `"●  Sesi Rusak"` agar pengguna langsung mengetahui kondisi akun.
- Aksi `Hapus Sesi Rusak` (`GoogleService.clear_corrupt_session()`) hanya menghapus `google_token.json` yang rusak dan mereset timestamp validasi — tanpa menyentuh produk lokal, screenshot, sesi Shopee, atau konfigurasi lain — lalu mengembalikan UI ke state bersih siap klik `Login Google` dengan penyimpanan terenkripsi DPAPI.

---

## 7. Test Baru & Hasil Full Regression

- **Test Baru ([test_google_focused_security_fixes.py](file:///e:/SCRAPEPRODUKSHOOPE/shopee-product-collector/tests/test_google_focused_security_fixes.py)) — 4 fungsi test komprehensif (`PASSED`):**
  1. `test_oauth_refresh_token_relogin_preservation_validation_and_session_safety`: memverifikasi login pertama (`prompt="consent"`, PKCE, `127.0.0.1`), re-login tanpa `refresh_token` baru (tanpa consent berulang & mempertahankan `refresh_token` lama setelah verifikasi), penolakan & recovery `invalid_grant` (pada re-login maupun `get_valid_credentials()`), pembatalan login, OAuth gagal, penolakan credentials parsial/kosong tanpa merusak token valid, serta nihil kebocoran secret di log.
  2. `test_disconnect_account_online_and_offline_clears_google_state_and_preserves_local_data`: memverifikasi disconnect normal dan disconnect saat Google offline (token terhapus, ID Drive & Sheets bersih, `google_meta.json` bersih, produk lokal & pending sync tetap ada, screenshot PNG & file sesi Shopee serta config non-Google utuh, tidak memanggil penghapusan Drive remote).
  3. `test_corrupt_token_gui_recovery_and_relogin_preserves_local_and_shopee_data`: memverifikasi banner & badge sesi rusak di GUI + Dashboard, tombol `Hapus Sesi Rusak`, pelestarian produk lokal/screenshot/Shopee/`browser_channel`, login ulang terenkripsi DPAPI, serta disconnect offline via tombol GUI.
  4. `test_token_store_no_inaccurate_wipe_claim_and_fail_closed_preserved`: memverifikasi DPAPI tetap fail-closed tanpa fallback plaintext dan `delete_token()` menghapus berkas terenkripsi cleanly.
- **Full Regression Suite (`.\.venv\Scripts\python.exe -m pytest -q --tb=short`):**
  - **Hasil Terbaru:** **`86 passed in 140.00s (0:02:19)`** (`0` failed, `0` skipped — seluruh `82` test sebelumnya + `4` test baru lulus).

---

## 8. Invariansi Data Production

Verifikasi read-only setelah seluruh rangkaian test selesai membuktikan tidak ada berkas produksi yang berubah:

- `collector.db` SHA-256: `7a9a86f03b5ca043bd190eed93a0991ff2da1eb25236d964829c86a07b472a38` *(utuh)*
- `.env` SHA-256: `e50f3224c8068fa6dc8643c2fba0c2243429032062a43aafd9dfe1c2c8601879` *(utuh)*
- `session/session_meta.json` SHA-256: `76c642598fb3fe28a72901d56d8e14e459ad90da9ded36e9ffb57f4a2067d970` *(utuh)*
- `output/screenshots/*.png`: `8` berkas *(utuh)*
- `session/browser_profile` total entri: `1.407` *(utuh)*

---

## 9. Risiko yang Belum Terselesaikan

1. **Verifikasi Protokol HTTP Nyata Google (`accounts.google.com`, `oauth2.googleapis.com`, Drive v3, Sheets v4):** Semua pengujian sejauh ini masih menggunakan mock lokal; perilaku consent screen Google Cloud Console (*Testing mode* / *Test Users* & kedaluwarsa refresh token 7 hari pada Testing app), kompatibilitas query `drive.file` untuk Spreadsheet buatan `sheets.spreadsheets().create()`, serta redirect `/favicon.ico` di browser Windows nyata tetap perlu dikonfirmasi pada isolated live Google test.
2. **Konfigurasi OAuth Client Pengujian (`GOOGLE_OAUTH_CLIENT_ID` & `GOOGLE_OAUTH_CLIENT_SECRET`):** Nilai bawaan pada source tetap kosong; sebelum live test terisolasi dijalankan, administrator wajib menyediakan ID + Secret OAuth Desktop App uji pada `.env` direktori uji terisolasi (atau `config/google_oauth_client.json` uji) tanpa menyentuh `.env` produksi.
3. **Live Shopee Collection:** Masih berstatus di luar lingkup fase ini (sebelumnya terblokir oleh challenge anti-bot/CAPTCHA Shopee dan tidak diuji ulang).

---

## 10. Keputusan Kesiapan

- **Keputusan untuk Isolated Live Google Testing:** **`READY FOR ISOLATED LIVE GOOGLE TESTING`** *(dengan syarat memakai `--user-data-dir` terisolasi misalnya di `E:\TEMP\...`, akun Google pengujian non-produksi, dan OAuth Desktop App credentials pengujian yang telah disiapkan administrator)*.
- **Build EXE / Live Test:** Belum dilakukan pada tahap ini, menunggu review dan instruksi persetujuan Anda.
