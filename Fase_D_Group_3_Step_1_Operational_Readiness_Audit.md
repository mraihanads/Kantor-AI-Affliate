# FASE D — GROUP 3 (STEP 1): OPERATIONAL READINESS AUDIT REPORT

**Proyek:** Shopee Affiliate Product Collector (`v1.0.0`)  
**Target Tahap:** Persiapan *Controlled Single-Product Operational Smoke Test* (Target = `1` produk, tanpa koleksi massal, tanpa Google Sync)  
**Metode Audit:** Static Source Code Audit, Minimal Fix `R-01`, & Automated Regression Suite (`77/77` passed, 0 eksekusi live Shopee, 0 koneksi Google, belum rebuild EXE sesuai instruksi)

---

## 1. Ringkasan Status Komponen (Pasca-Patch `R-01`)

| No | Komponen | Status Audit | Ringkasan Evaluasi |
| --- | --- | --- | --- |
| 1 | **Shopee Session Manager** | **PASS (Audit Kode) / NOT VERIFIED (Live Auth)** | Validasi struktur `storage_state.json`, isolasi direktori, proteksi ACL `icacls`, redaksi secret, dan penghentian saat sesi kedaluwarsa/CAPTCHA sudah aman. Penyediaan sesi melalui GUI dilakukan via `Import Session` (`storage_state.json`). |
| 2 | **Product Collector (Single-Product Flow)** | **PASS (Audit Kode) / NOT VERIFIED (Live DOM)** | Mendukung `Target Jumlah Produk = 1` (`min=1`), menunggu *initial feed* stabil sebelum mencari keyword, menghentikan loop segera setelah `len(items) >= 1`, dan wajib melewati `ProductReviewDialog` sebelum pembuatan link. |
| 3 | **Database (`SQLite`)** | **PASS** | Skema `products` + `product_dedup_keys` (`ON DELETE CASCADE`), `WAL` mode, `busy_timeout = 15000`, transaksi atomik `commit`/`rollback` di `_connect()`, serta pembersihan kunci dedup saat item `cancelled`/`deselected`. |
| 4 | **Screenshot Manager** | **PASS** | Menyimpan ke `output/screenshots/<keyword_slug>/product_NNN.png` tanpa menimpa file lama, memverifikasi *magic bytes* PNG (`\x89PNG\r\n\x1a\n`), memakai path relatif di DB, memiliki fallback *viewport clip*, dan mencatat `failed`/`unsupported` tanpa mengarang gambar jika gagal. |
| 5 | **Affiliate Link Collector & Validator** | **PASS (Pasca-Patch `R-01`)** | Blocker **`R-01` telah teratasi** pada `collector/product_normalizer.py`: `ALLOWED_AFFILIATE_DOMAINS` diperketat ke `{"s.shopee.co.id", "shope.ee", "shp.ee", "id.shp.ee"}`, menolak URL produk biasa (`shopee.co.id/...`), menolak URL portal (`affiliate.shopee.co.id/...`), mewajibkan satu segmen kode shortlink valid (`^[A-Za-z0-9][A-Za-z0-9_-]{3,63}$`), serta tetap mewajibkan verifikasi asosiasi 1-ke-1 di `AffiliateLinkCollector` sebelum status `verified` diberikan. |
| 6 | **Google Integration (Audit Saja)** | **PASS (Isolasi Aman)** | Tidak aktif secara otomatis apabila kredensial/Spreadsheet ID/Drive Folder ID kosong (`is_ready_for_sync() -> False`), hanya menandai `Pending` secara lokal tanpa panggilan jaringan. Tidak dihubungkan pada audit ini. |
| 7 | **Safety & Scope Controls** | **PASS** | Tidak ada bypass CAPTCHA/OTP/login/rate-limit (`check_runtime_security_and_restrictions` langsung menghentikan proses), tidak ada klik `Buat Link Massal`, dan mendukung pembatalan kooperatif di setiap tahap. |

> **Keputusan Kesiapan Pasca-Patch `R-01`:**  
> **BLOCKER `R-01` TERATASI — KODE SUMBER SIAP UNTUK CONTROLLED SINGLE-PRODUCT TEST** *(catatan: apabila pengujian Step 2 akan dijalankan melalui packaged `ShopeeAffiliateCollector.exe`, lakukan rebuild EXE terlebih dahulu setelah evaluasi patch ini disetujui, serta siapkan file `storage_state.json` untuk diimpor melalui `Import Session`).*

---

## 2. Detail Resolusi Blocker `R-01` (`collector/product_normalizer.py`)

### 2.1 Akar Masalah `R-01`
1. `ALLOWED_AFFILIATE_DOMAINS` sebelumnya memuat `"shopee.co.id"` dan `"affiliate.shopee.co.id"`, serta `is_allowed_affiliate_host()` memiliki fallback `host.endswith(".shopee.co.id") or host.endswith(".shp.ee")` yang meloloskan seluruh subdomain Shopee.
2. `validate_affiliate_short_link()` hanya mengecek `len(trimmed_path) >= 2`, sehingga URL halaman produk biasa (`https://shopee.co.id/Nama-Produk-i.123.456`, `/product/123/456`), URL portal (`https://affiliate.shopee.co.id/offer/product_offer/...`), userinfo spoofing (`https://evil.com@s.shopee.co.id/...`), maupun path non-shortlink di domain yang diizinkan (`https://s.shopee.co.id/product/123/456`, `/offer`, `/ab`) ikut lolos validasi.

### 2.2 Perbaikan Minimal yang Diterapkan
Hanya memodifikasi `collector/product_normalizer.py` (dan menambahkan regression test di `tests/test_stage3_affiliate_link.py`):
1. Memperketat `ALLOWED_AFFILIATE_DOMAINS = frozenset({"s.shopee.co.id", "shope.ee", "shp.ee", "id.shp.ee"})` dan menghapus wildcard `endswith(".shopee.co.id")` / `endswith(".shp.ee")`.
2. Menolak karakter kontrol, backslash (`\`), spasi, kredensial URL (`username`/`password`/`@`), serta port HTTPS non-standar (`port not in (None, 443)`).
3. Menolak pola identifier produk/penawaran biasa (`extract_product_identifier(cleaned) is not None`).
4. Mewajibkan path berupa **satu segmen kode shortlink** (`"/" not in trimmed_path`), bukan segmen rute terlarang (`offer`, `product`, `buyer`, `login`, `verify`, dll.), dan cocok penuh dengan `_SHORT_LINK_CODE_RE` (`^[A-Za-z0-9][A-Za-z0-9_-]{3,63}$`).
5. Pada lapisan pemanggil:
   - **Automated (`AffiliateLinkCollector`):** URL yang lolos validator tetap **tidak** otomatis berstatus `verified` kecuali lolos 4 gerbang asosiasi (0 checkbox terpilih, kecocokan kartu 1-ke-1, kecocokan judul & non-bulk di popup, 1 shortlink unik di popup & belum terpakai produk lain di DB). Jika URL ditolak validator, status tercatat sebagai `invalid` (`short_link=""`).
   - **Manual (`ManualAffiliateLinkDialog` & `CollectorService`):** URL produk biasa atau portal ditolak di `validate_manual_link_candidate()` dan `submit_manual_link_decision()`, sehingga tombol `Copy Link` tetap nonaktif, `Confirm` diblokir, dan tidak pernah disimpan sebagai `manual_verified`.

---

## 3. Daftar Risiko Operasional Tersisa (Non-Blocker dengan Mitigasi Prosedural)

| ID | Tingkat | Status | Risiko & Mitigasi pada Step 2 |
| --- | --- | --- | --- |
| **R-01** | ~~TINGGI~~ | **RESOLVED (PASS)** | Ditutup melalui patch minimal di `collector/product_normalizer.py` dan diverifikasi dengan `tests/test_stage3_affiliate_link.py` (`77/77` total suite PASS). |
| **R-02** | **SEDANG** | **MITIGATED BY PROCEDURE** | GUI `SessionPage` menyediakan penyediaan sesi melalui `Import Session` (`storage_state.json`). Siapkan file `storage_state.json` lokal yang sah sebelum menjalankan Step 2. |
| **R-03** | **SEDANG** | **MONITOR IN STEP 2** | Ketergantungan pada selector DOM SPA Shopee Affiliate live; jalankan Step 2 dengan `HEADLESS=false` dan `Target Jumlah Produk = 1` (fallback `ManualAffiliateLinkDialog` tersedia jika popup berubah). |
| **R-04** | **RENDAH** | **MITIGATED BY PROCEDURE** | Produk yang disetujui di Review Gate namun dilewati saat link gagal tetap memiliki entri `product_dedup_keys` di DB tersebut; gunakan `--user-data-dir` terisolasi untuk uji coba. |
| **R-05** | **RENDAH** | **MITIGATED BY PROCEDURE** | Pastikan Google Integration dibiarkan `Not Configured` selama Step 2 agar `auto_sync_google` tetap no-op (`Pending`) dan nol panggilan dikirim ke Google API. |
