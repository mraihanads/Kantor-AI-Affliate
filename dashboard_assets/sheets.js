/* Kantor AI — membaca CSV Google Sheets "Kantor AI" dan menghitung angka dashboard.
   Fungsi murni (tanpa DOM) supaya bisa diuji: node test/sheets.test.js */
(function (root) {
  'use strict';

  // Urutan status = tahap yang sudah selesai (lihat sheets/README.md)
  const STATUS = ['Riset', 'Script', 'Video', 'Siap Posting', 'Tayang'];
  const norm = s => String(s == null ? '' : s).trim().toLowerCase().replace(/\s+/g, ' ');
  const LEVEL = {};
  STATUS.forEach((s, i) => { LEVEL[norm(s)] = i; });
  LEVEL['siap'] = 3; LEVEL['siap posting'] = 3; LEVEL['siap_posting'] = 3; LEVEL['siap-posting'] = 3;

  // CSV sesuai RFC 4180: koma, kutip ganda, baris baru di dalam kutip
  function parseCSV(text) {
    text = String(text).replace(/^﻿/, '');
    const rows = []; let row = [], cell = '', q = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (q) {
        if (c === '"') { if (text[i + 1] === '"') { cell += '"'; i++; } else q = false; }
        else cell += c;
      } else if (c === '"') q = true;
      else if (c === ',') { row.push(cell); cell = ''; }
      else if (c === '\n' || c === '\r') {
        if (c === '\r' && text[i + 1] === '\n') i++;
        row.push(cell); rows.push(row); row = []; cell = '';
      } else cell += c;
    }
    if (cell !== '' || row.length) { row.push(cell); rows.push(row); }
    return rows;
  }

  // "12.500", "Rp 12.500", "12,5", "1.234,50", "1,234.50" → angka
  function parseNum(s) {
    let t = String(s == null ? '' : s).replace(/rp/i, '').replace(/[\s ]/g, '');
    if (!t) return 0;
    const neg = /^-/.test(t); t = t.replace(/[^0-9.,]/g, '');
    if (!t) return 0;
    const lastDot = t.lastIndexOf('.'), lastCom = t.lastIndexOf(',');
    if (lastDot > -1 && lastCom > -1) {
      // pemisah desimal = yang paling belakang
      t = lastCom > lastDot ? t.replace(/\./g, '').replace(',', '.') : t.replace(/,/g, '');
    } else if (lastCom > -1) {
      // hanya koma: desimal jika 1–2 digit di belakang, selain itu ribuan
      t = /,\d{1,2}$/.test(t) && (t.match(/,/g) || []).length === 1 ? t.replace(',', '.') : t.replace(/,/g, '');
    } else if (lastDot > -1) {
      // hanya titik: format Indonesia memakai titik sebagai ribuan
      t = /\.\d{3}$/.test(t) || (t.match(/\./g) || []).length > 1 ? t.replace(/\./g, '') : t;
    }
    const n = parseFloat(t);
    return isFinite(n) ? (neg ? -n : n) : 0;
  }

  // "27/11/2026", "27-11-2026 19.30", "2026-11-27", "2026-11-27 19:30:00" → ms (waktu lokal) atau null
  function parseDate(s) {
    const t = String(s == null ? '' : s).trim();
    if (!t) return null;
    let m = t.match(/^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2})[:.](\d{2}))?/);
    if (m) return mk(+m[1], +m[2], +m[3], m[4], m[5]);
    m = t.match(/^(\d{1,2})[\/.-](\d{1,2})[\/.-](\d{2,4})(?:[ ,]+(\d{1,2})[:.](\d{2}))?/);
    if (m) { let y = +m[3]; if (y < 100) y += 2000; return mk(y, +m[2], +m[1], m[4], m[5]); }
    return null;
    function mk(y, mo, d, h, mi) {
      if (mo < 1 || mo > 12 || d < 1 || d > 31) return null;
      const dt = new Date(y, mo - 1, d, h ? +h : 0, mi ? +mi : 0);
      return dt.getMonth() === mo - 1 ? dt.getTime() : null;
    }
  }

  // Baris CSV → angka dashboard
  function analyse(rows) {
    if (!rows || !rows.length) throw new Error('File CSV kosong.');
    const head = rows[0].map(norm);
    const col = name => head.indexOf(name);
    const C = {
      id: col('id'), produk: col('produk'), status: col('status'),
      tgl: col('tgl tayang'), klik: col('klik'), komisi: col('komisi didapat')
    };
    const tglRiset = col('tgl riset');   // opsional: cadangan tanggal di log kerja
    if (C.status < 0) throw new Error('Kolom "Status" tidak ditemukan di baris pertama. Pakai header dari sheets/template.csv.');
    const get = (r, i) => (i < 0 ? '' : (r[i] == null ? '' : String(r[i]).trim()));
    const items = []; let unknown = 0, klik = 0, komisi = 0;
    for (let i = 1; i < rows.length; i++) {
      const r = rows[i];
      if (!r.some(c => String(c).trim() !== '')) continue;
      const st = get(r, C.status), lv = LEVEL[norm(st)];
      const id = get(r, C.id), produk = get(r, C.produk);
      if (lv === undefined) { if (id || produk || st) unknown++; continue; }
      const it = { row: i + 1, id: id, produk: produk, level: lv, status: STATUS[lv], tgl: parseDate(get(r, C.tgl)), tglRiset: parseDate(get(r, tglRiset)), klik: parseNum(get(r, C.klik)), komisi: parseNum(get(r, C.komisi)) };
      klik += it.klik; komisi += it.komisi; items.push(it);
    }
    const counts = [
      items.length,
      items.filter(x => x.level >= 1).length,
      items.filter(x => x.level >= 2).length,
      items.filter(x => x.level >= 4).length
    ];
    const perStatus = STATUS.map((_, i) => items.filter(x => x.level === i).length);
    return { counts, perStatus, unknown, klik, komisi, items, missing: Object.keys(C).filter(k => C[k] < 0) };
  }

  // Link Sheets yang benar adalah hasil "Publikasikan ke web" format CSV
  function checkUrl(u) {
    u = String(u || '').trim();
    if (!/^https:\/\//i.test(u)) return 'Link harus diawali https://';
    if (/docs\.google\.com\/spreadsheets/.test(u) && !/(output=csv|format=csv)/.test(u))
      return 'Ini sepertinya link edit Sheets. Pakai File → Bagikan → Publikasikan ke web → pilih sheet → format CSV, lalu salin link-nya.';
    return '';
  }

  const api = { STATUS, parseCSV, parseNum, parseDate, analyse, checkUrl };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.KantorSheets = api;
})(typeof window !== 'undefined' ? window : this);
