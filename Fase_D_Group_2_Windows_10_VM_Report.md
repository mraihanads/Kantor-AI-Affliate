# FASE D — GROUP 2: WINDOWS 10 VM COMPATIBILITY TEST REPORT

> **Klasifikasi & Status Akhir Fase D Group 2:**
> - **Jenis Pengujian:** **Windows 10 VM Compatibility Test** *(bukan Windows 11 Clean VM Test)*
> - **Windows 10 VM Distribution & Runtime Compatibility:** **PASS (Preliminary PASS secara Operasional karena Live Shopee/Google Belum Diuji)**
> - **GUI, Startup, SQLite, Logging, Theme & Settings Persistence:** **PASS**
> - **Playwright Browser Launch (`Auto` -> Microsoft Edge `156.0.4314.58`):** **PASS** *(browser berhasil diluncurkan oleh frozen EXE tanpa Python dan menampilkan `https://example.com`)*
> - **No Silent Browser Download (`%LOCALAPPDATA%\ms-playwright`):** **PASS** *(`False` — aplikasi tidak mengunduh binary browser secara diam-diam)*
> - **Controlled Missing-Browser / Graceful Error Handling:** **PASS** *(aplikasi tetap responsif lintas percobaan berulang, menampilkan panduan Bahasa Indonesia tanpa path `.venv`, dan mencatat alasan diagnostik di `collector.log`)*
> - **Session Validation (`example.com`):** **Not Applicable / Expected Failure untuk Target Dummy** *(`Unverified Redirect` / `Validation Failed` — bukan kegagalan browser runtime dan bukan PASS autentikasi Shopee)*
> - **Full Operational End-to-End Test (Live Shopee & Google Integration):** **NOT YET VERIFIED**

---

## 1. Identitas Paket & Lingkungan Uji Aktual

| Parameter | Nilai Aktual Terverifikasi |
| --- | --- |
| **Nama Aplikasi** | Shopee Affiliate Product Collector (`v1.0.0`) |
| **Mode Distribusi** | PyInstaller `6.22.3` (`--onedir`, `--windowed`, `UPX=False`) |
| **Lokasi Paket di Host** | `E:\SCRAPEPRODUKSHOOPE\shopee-product-collector\dist\ShopeeAffiliateCollector` |
| **Lokasi Paket di Guest VM** | `C:\Users\muham\Desktop\Collector_Test_Transfer\ShopeeAffiliateCollector\ShopeeAffiliateCollector.exe` |
| **Ukuran & SHA-256 Executable Terakhir** | `6,928,207 bytes` (`6.61 MB`) — SHA-256: `49695CE0463279878AE1A2CFACC538CD951F6A07F61BD1EDEF71FE59D6FDAFA9` *(build awal: `6,925,808 bytes`)* |
| **Guest OS** | Windows 10 Home 64-bit, Build `19045` (VMware Workstation Guest) |
| **Status Python di Guest** | Tidak terinstal (hanya stub alias `WindowsApps` Microsoft Store) |
| **Browser Lokal di Guest** | Microsoft Edge `156.0.4314.58` |
| **Bundled Playwright Driver** | Version `1.60.0` (`_internal\playwright\driver\node.exe` berjalan mandiri tanpa Python/Node sistem) |
| **Topologi Jaringan VM** | Awalnya `Host-only` (`VMnet1`), kemudian diubah ke `NAT` (koneksi internet aktif) |
| **Runtime Terdeteksi di GUI** | `Packaged Executable (PyInstaller Frozen) • Python 3.13.0 (Windows)` |
| **User Data Directory Utama (Guest)** | `C:\Users\muham\AppData\Local\ShopeeAffiliateCollector` |

---

## 2. Matriks Lengkap Hasil Verifikasi Aktual

| No | Kategori Pengujian | Status | Bukti Aktual & Penjelasan Teknis |
| --- | --- | --- | --- |
| 1 | **Application Startup Tanpa Python** | **PASS** | `ShopeeAffiliateCollector.exe` berjalan langsung pada Windows 10 Home x64 tanpa instalasi Python, tanpa jendela console hitam, dan tanpa error startup. |
| 2 | **GUI Navigation (6/6 Halaman)** | **PASS** | Seluruh halaman (`Dashboard`, `Product Collector`, `Products & History`, `Shopee Session`, `Google Integration`, `Settings`) dirender utuh dan responsif. |
| 3 | **Theme Switching & Persistence** | **PASS** | Dark Mode dan Light Mode tampil konsisten di seluruh komponen; preferensi tema bertahan setelah restart aplikasi. |
| 4 | **User Data Directory Initialization** | **PASS** | Otomatis membentuk `%LOCALAPPDATA%\ShopeeAffiliateCollector` beserta subfolder `credentials`, `data`, `logs`, `output`, `session`, dan `.env` (`1 KB`). |
| 5 | **SQLite Database Initialization** | **PASS** | Otomatis membuat dan menginisialisasi skema `data\collector.db` (`48 KB`) pada eksekusi pertama. |
| 6 | **Runtime Logging Initialization** | **PASS** | `logs\collector.log` terbentuk di disk dan menampilkan entri startup secara bersih pada panel Live Activity Log GUI. |
| 7 | **Settings Save & Restart Persistence** | **PASS** | Perubahan `Default Jumlah Produk` (`5 -> 7`) tersimpan ke `.env` lokal dan tetap bertahan setelah restart aplikasi. |
| 8 | **Clean-Machine Dependency & Driver CLI** | **PASS** | Terkonfirmasi tanpa Python sistem; Microsoft Edge `156.0.4314.58` terdeteksi; bundled Playwright driver `1.60.0` berhasil dieksekusi. |
| 9 | **Playwright Browser Launch (`Auto` -> Edge)** | **PASS** | Pada jaringan NAT, otomasi Playwright dari frozen EXE berhasil memilih channel `Auto` -> Microsoft Edge, meluncurkan jendela Edge secara aktual (terbukti pada screenshot), dan memuat halaman `https://example.com`. |
| 10 | **Session Validation pada Target Dummy** | **Not Applicable / Expected Failure** | Menghasilkan `Unverified Redirect` / `Validation Failed` karena target uji disetel ke `https://example.com` (bukan `affiliate.shopee.co.id`). Sesuai desain keamanan `inspect_url_and_dom_auth()`, hasil ini **bukan** kegagalan runtime browser dan **bukan** klaim PASS autentikasi Shopee. |
| 11 | **Controlled Missing-Browser & Graceful Error Handling** | **PASS** | Pada `--user-data-dir` terisolasi dengan `BROWSER_CHANNEL=chromium` (`2026-11-29 02:02:37` & `02:02:48`), aplikasi menangkap ketiadaan binary Chromium dalam ~1 detik tanpa crash/freeze pada dua percobaan beruntun, menampilkan pesan Bahasa Indonesia agar menginstal Google Chrome atau Microsoft Edge (tanpa `.venv`), dan mencatat alasan diagnostik `[BrowserType.launch: Executable doesn't exist...]` di `collector.log`. |
| 12 | **No Silent Browser Download (`ms-playwright`)** | **PASS** | Pemeriksaan `Test-Path "$env:LOCALAPPDATA\ms-playwright"` menghasilkan `False` setelah pengujian runtime dan missing-browser. |
| 13 | **Full Operational End-to-End Workflow** | **NOT YET VERIFIED** | Autentikasi akun Shopee Affiliate nyata, pengumpulan produk & screenshot live, pembuatan short link affiliate, serta Google OAuth 2.0 / Drive / Sheets belum diuji pada VM ini. |

---

## 3. Bukti Log Aktual Pengujian Missing-Browser (`2026-11-29 02:02`)

```text
2026-11-29 02:02:25 [INFO] Desktop GUI initialized (Data Dir: C:\Users\muham\AppData\Local\Temp\sac_missing_browser_test)
2026-11-29 02:02:37 [INFO] Memverifikasi status sesi secara langsung (mode: storage_state, headless: False)...
2026-11-29 02:02:38 [ERROR] Gagal meluncurkan browser Playwright [BrowserType.launch: Executable doesn't exist at C:\Users\muham\Desktop\Collector_Test_Transfer\ShopeeAffiliateCollector\_internal\playwright\driver\package\.local-browsers\chromium-1223\chrome-win6...]: Browser berbasis Chromium belum ditemukan pada komputer ini. Silakan instal Google Chrome atau Microsoft Edge terlebih dahulu lalu coba kembali.
2026-11-29 02:02:48 [INFO] Memverifikasi status sesi secara langsung (mode: storage_state, headless: False)...
2026-11-29 02:02:49 [ERROR] Gagal meluncurkan browser Playwright [BrowserType.launch: Executable doesn't exist at C:\Users\muham\Desktop\Collector_Test_Transfer\ShopeeAffiliateCollector\_internal\playwright\driver\package\.local-browsers\chromium-1223\chrome-win6...]: Browser berbasis Chromium belum ditemukan pada komputer ini. Silakan instal Google Chrome atau Microsoft Edge terlebih dahulu lalu coba kembali.
=== Cek Tidak Ada Silent Browser Download (Harus False) ===
False
```

---

## 4. Inventaris Bukti Screenshot Aktual (Windows 10 VM)

1. **Dashboard — Dark Mode (`media_1795889037056_75211146.jpg`):** Jendela utama terbuka bersih (`Version 1.0.0 • Windows Desktop`, `Total Products: 0`, `Shopee: Not Configured`, `Google: Credentials Missing`).
2. **Product Collector — Dark Mode (`media_1795889050584_9cd89dbb.jpg`):** Form konfigurasi, peringatan sesi belum tersedia, dan Live Activity Log (`Desktop GUI initialized`).
3. **Products & History — Dark Mode (`media_1795889065214_440a9153.jpg`):** Tabel riwayat produk dan kontrol pencarian/filter tampil normal.
4. **Shopee Session — Dark Mode (`media_1795889091847_54ad0e5f.jpg`):** Kartu status sesi lokal terisolasi (`File Permission: Terlindungi`).
5. **Google Integration — Dark Mode (`media_1795889107345_c0cbfe6b.jpg`):** Kartu OAuth 2.0, Spreadsheet Target, dan Drive Folder Target tampil lengkap.
6. **Settings — Dark Mode (`media_1795889121773_91545dd1.jpg`):** Menampilkan `Packaged Executable (PyInstaller Frozen) • Python 3.13.0 (Windows)` serta path `%LOCALAPPDATA%\ShopeeAffiliateCollector`.
7. **Settings — Light Mode (`media_1795889150239_e8cc692e.jpg`):** Verifikasi kontras dan keterbacaan komponen pada Light Mode.
8. **Dashboard — Light Mode (`media_1795889189559_96a9a67a.jpg`):** Konsistensi tema terang lintas halaman dan setelah restart.
9. **PowerShell & Explorer User Data (`media_1795889226210_fc0a3028.jpg`):** Direktori paket `ShopeeAffiliateCollector.exe` dan struktur 6 item di `%LOCALAPPDATA%\ShopeeAffiliateCollector`.
10. **Explorer SQLite Database (`media_1795889251001_140e35e0.jpg`):** File `data\collector.db` (`48 KB`) berhasil dibuat otomatis.
11. **Explorer & Notepad Runtime Log (`media_1795889269278_20fb9697.png`, `media_1795889295093_1734df6c.png`):** File `logs\collector.log` mencatat inisialisasi aplikasi lintas sesi tanpa error.
12. **Visual Observasi Otomasi Browser pada Mode NAT:** Microsoft Edge `156.0.4314.58` terbuka secara aktual dikendalikan Playwright menuju `https://example.com` (`Example Domain`), diikuti hasil `Validation Failed` (`Unverified Redirect`) sesuai domain dummy pengujian.

---

## 5. Batasan Pengujian & Catatan Rilis Fase D Group 2

1. **Cakupan OS:** Terverifikasi pada **Windows 10 Home x64 (Build `19045`)** di VMware Workstation; bukan klaim *Windows 11 Clean VM Test*.
2. **Prasyarat Sistem Pengguna Akhir:** Paket distribusi membutuhkan koneksi internet (untuk mengakses layanan eksternal) serta instalasi browser lokal berbasis Chromium (**Google Chrome** atau **Microsoft Edge**), karena binary Chromium tidak dibundel di dalam aplikasi dan aplikasi terbukti tidak melakukan *silent download*.
3. **Target Dummy Validasi:** Pengujian runtime browser memakai `https://example.com` tanpa login akun Shopee Affiliate demi keamanan kredensial; validasi sesi live terhadap `affiliate.shopee.co.id`, pengumpulan produk live, serta integrasi Google Drive/Sheets tetap berstatus **NOT YET VERIFIED** pada lingkungan VM ini.
4. **Regresi Kode Host:** Patch observabilitas minimal pada `browser/session_manager.py`, `browser/session.py`, dan `gui/pages/session_page.py` telah tervalidasi dengan **76/76 pengujian `pytest` lulus** serta terverifikasi langsung pada executable hasil rebuild di Windows 10 VM.
