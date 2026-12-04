/* Kantor AI — logika dashboard: setup agent, jadwal, panel, dan sumber data.
   Sumber angka:
   - "sheets": CSV dari Google Sheets "Kantor AI" (Publikasikan ke web) atau file CSV lokal. Angka = hitungan baris per Status.
   - "manual": belum ada Sheets, angka dicatat lewat tombol +1/−1.
   Setup checklist & catatan manual disimpan di localStorage key "kantorAI". */
(function () {
  'use strict';
  const SH = window.KantorSheets;
  const CFG = window.KANTOR_CONFIG || {};

  const ITEMS = {
    boss: { name: 'Kamu', job: 'Manajer', color: '#5b4fd6', skin: '#c98f6b', hair: '#1f1f1f', role: 'Menyiapkan akun dan tempat kerja, lalu menyetujui hasil sebelum tayang.', setup: ['Akun Shopee Affiliate aktif (bisa login affiliate.shopee.co.id)', 'Google Sheets "Kantor AI" dibuat dengan kolom lengkap', 'Folder Drive /Foto Produk dan /Siap Posting dibuat'], rows: [['Jadwal', '15.00–18.00 review hasil'], ['Di Sheets', 'Ubah Status "Video" → "Siap Posting" setelah disetujui']] },
    raka: { name: 'Raka', job: 'Riset & Link', color: '#ee4d2d', skin: '#c98f6b', hair: '#2a1d17', role: 'Agent 1. Mencari produk berkomisi tinggi yang sedang laku, lalu membuat link affiliate.', setup: ['Bisa membuat link lewat Custom Link + sub_id', 'Gem "Riset Produk" dibuat di Gemini', 'Uji coba: 1 produk tercatat di Sheets'], rec: [0, 'produk diriset'], rows: [['Alat', 'Shopee Affiliate Portal + Gem "Riset Produk" (prompts/gem-riset-produk.md)'], ['Output', 'Produk, harga, komisi, 3 keunggulan, link + sub_id → Sheets, Status "Riset"'], ['Jadwal', '07.00–09.00, rekap 21.00–22.00']] },
    sasa: { name: 'Sasa', job: 'Penulis Script', color: '#4285f4', skin: '#e0ac86', hair: '#1b1b1b', role: 'Agent 2. Menulis script video pendek dan prompt visual untuk Google Flow.', setup: ['Gem "Script Affiliate" dibuat di Gemini', 'Uji coba: 1 script + prompt Flow + caption jadi'], rec: [1, 'script'], rows: [['Alat', 'Gem "Script Affiliate" di Gemini Pro (prompts/gem-script-affiliate.md)'], ['Output', 'Script 15–24 detik, prompt Flow per adegan, caption + hashtag → Status "Script"'], ['Jadwal', '09.00–10.30']] },
    vino: { name: 'Vino', job: 'Pembuat Video', color: '#f4b400', skin: '#a8714f', hair: '#2b2b2b', role: 'Agent 3. Mengubah foto produk asli dan prompt adegan menjadi video.', setup: ['Bisa membuka Google Flow dengan akun Gemini Pro', 'Uji coba: 1 video dari Frames to Video', 'Video final tersimpan di Drive /Siap Posting'], rec: [2, 'video jadi'], rows: [['Alat', 'Google Flow (Frames to Video, 720p) + CapCut'], ['Kuota', '≈100 klip 8 detik/bulan ≈ 35–50 video jadi'], ['Jadwal', '11.00–15.00']] },
    putri: { name: 'Putri', job: 'Posting', color: '#00a19a', skin: '#d39b74', hair: '#3a2418', role: 'Agent 4. Mengunggah video ke Shopee Video dan mencatat hasilnya.', setup: ['Bisa upload Shopee Video + tautkan produk', 'Video pertama tayang', 'Status di Sheets diubah jadi "Tayang"'], rec: [3, 'video tayang'], rows: [['Alat', 'Aplikasi Shopee (upload manual, aman untuk akun)'], ['Jadwal', '19.00–21.00 (jam ramai)']] }
  };
  const ORDER = ['boss', 'raka', 'sasa', 'vino', 'putri'];
  const TOTAL = ORDER.reduce((n, id) => n + ITEMS[id].setup.length, 0);
  const SCHED = [
    { from: 420, to: 540, who: 'raka', banner: 'Pagi · riset produk & link', bub: 'Cari produk komisi tinggi' },
    { from: 540, to: 630, who: 'sasa', banner: 'Pagi · tulis script', bub: 'Menulis script & prompt Flow' },
    { from: 660, to: 900, who: 'vino', banner: 'Siang · produksi video di Flow', bub: 'Generate video di Flow' },
    { from: 900, to: 1080, who: 'boss', banner: 'Sore · review hasil', bub: 'Review script & video' },
    { from: 1140, to: 1260, who: 'putri', banner: 'Malam · posting jam ramai', bub: 'Upload ke Shopee Video' },
    { from: 1260, to: 1320, who: 'raka', banner: 'Malam · rekap di Sheets', bub: 'Rekap klik per sub_id' }
  ];
  const LSKEY = 'kantorAI';
  const REFRESH_MS = Math.max(1, +CFG.refreshMinutes || 5) * 60000;

  const $ = id => document.getElementById(id);
  const pad = n => String(n).padStart(2, '0');
  const stamp = d => pad(d.getDate()) + '/' + pad(d.getMonth() + 1) + ' ' + pad(d.getHours()) + '.' + pad(d.getMinutes());
  const dateOnly = d => pad(d.getDate()) + '/' + pad(d.getMonth() + 1);
  const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const rupiah = n => 'Rp' + Math.round(n).toLocaleString('id-ID');

  // ---------- state ----------
  let S;
  try { S = JSON.parse(localStorage.getItem(LSKEY) || 'null'); } catch (e) { S = null; }
  S = S || {};
  S.setup = S.setup || {}; S.counts = S.counts || [0, 0, 0, 0]; S.log = S.log || [];
  S.sheet = S.sheet || { url: '', cache: null };
  const isEmbedded = CFG.sheetCsvUrl === '/api/kantor-data.csv';
  if (!S.sheet.url && !S.sheet.cache && CFG.sheetCsvUrl) S.sheet.url = String(CFG.sheetCsvUrl).trim();
  ORDER.forEach(id => { const a = S.setup[id] || []; S.setup[id] = ITEMS[id].setup.map((_, i) => (isEmbedded ? true : !!a[i])); });

  let saveMsg = '';
  function save() {
    try { localStorage.setItem(LSKEY, JSON.stringify(Object.assign({}, S, { at: Date.now() }))); saveMsg = 'Tersimpan di browser ini.'; }
    catch (e) { saveMsg = 'Gagal menyimpan di browser ini (penyimpanan penuh atau diblokir).'; }
    const el = $('save'); if (el) el.textContent = saveMsg;
  }
  function addLog(x) { S.log.unshift({ t: Date.now(), x }); S.log.length = Math.min(S.log.length, 30); }

  const ready = id => S.setup[id].every(Boolean);
  const setupProgress = id => [S.setup[id].filter(Boolean).length, S.setup[id].length];
  const doneCount = () => ORDER.reduce((n, id) => n + setupProgress(id)[0], 0);

  // ---------- sumber data ----------
  let sheet = { status: 'idle', err: '' };   // status: idle | loading | ok | error
  const mode = () => (S.sheet.url || (S.sheet.cache && S.sheet.cache.from === 'file')) ? 'sheets' : 'manual';
  const sheetData = () => (S.sheet.cache && S.sheet.cache.data) || null;
  function counts() {
    if (mode() === 'manual') return S.counts.slice();
    const d = sheetData(); return d ? d.counts.slice() : [0, 0, 0, 0];
  }
  function logEntries() {
    if (mode() === 'manual') return S.log.map(e => ({ k: stamp(new Date(e.t)), x: e.x }));
    const d = sheetData(); if (!d) return [];
    // baris paling bawah di Sheets = paling baru
    return d.items.slice().reverse().map(it => ({
      k: it.tgl ? dateOnly(new Date(it.tgl)) : (it.tglRiset ? dateOnly(new Date(it.tglRiset)) : (it.id || 'baris ' + it.row)),
      x: ((it.tgl || it.tglRiset) && it.id ? it.id + ' · ' : '') + (it.produk || '(tanpa nama)') + ' · ' + it.status + (it.level === 4 && it.klik ? ' · ' + it.klik + ' klik' : '')
    }));
  }

  async function loadSheet() {
    const url = S.sheet.url; if (!url) return;
    sheet = { status: 'loading', err: '' }; renderAll();
    try {
      const r = await fetch(url, { cache: 'no-store', redirect: 'follow' });
      if (!r.ok) throw new Error('Server membalas HTTP ' + r.status + '. Pastikan sheet sudah dipublikasikan ke web.');
      const txt = await r.text();
      if (/^\s*(<!doctype|<html)/i.test(txt)) throw new Error('Yang termuat halaman web, bukan CSV. Saat "Publikasikan ke web" pilih format CSV.');
      const data = SH.analyse(SH.parseCSV(txt));
      if (S.sheet.url !== url) return; // link sudah diganti saat menunggu
      S.sheet.cache = { from: 'url', at: Date.now(), data };
      sheet = { status: 'ok', err: '' }; save();
    } catch (e) {
      const m = e && e.message ? e.message : String(e);
      sheet = { status: 'error', err: /Failed to fetch|NetworkError|Load failed/i.test(m) ? 'Tidak bisa terhubung ke link itu (cek internet, atau link bukan hasil "Publikasikan ke web").' : m };
    }
    renderAll();
  }
  function loadFile(file) {
    const rd = new FileReader();
    rd.onload = () => {
      try {
        const data = SH.analyse(SH.parseCSV(rd.result));
        S.sheet = { url: '', cache: { from: 'file', name: file.name, at: Date.now(), data } };
        sheet = { status: 'ok', err: '' }; save();
      } catch (e) { sheet = { status: 'error', err: e.message || String(e) }; }
      renderAll();
    };
    rd.onerror = () => { sheet = { status: 'error', err: 'File tidak bisa dibaca.' }; renderAll(); };
    rd.readAsText(file);
  }
  setInterval(() => { if (S.sheet.url && document.visibilityState !== 'hidden') loadSheet(); }, REFRESH_MS);
  document.addEventListener('visibilitychange', () => {
    const c = S.sheet.cache;
    if (document.visibilityState === 'visible' && S.sheet.url && (!c || Date.now() - c.at > REFRESH_MS)) loadSheet();
  });

  // ---------- jam & banner ----------
  let liveStatus = { active: false, agent: 'idle', task: '', agents: {} };
  function phaseNow() {
    const n = new Date(), m = n.getHours() * 60 + n.getMinutes();
    $('clock').textContent = pad(n.getHours()) + '.' + pad(n.getMinutes());
    $('date').textContent = n.toLocaleDateString('id-ID', { weekday: 'long', day: 'numeric', month: 'short' });
    const activeAgents = liveStatus.agents || {};
    const hasAgents = Object.keys(activeAgents).length > 0;
    if (liveStatus.active && (hasAgents || (liveStatus.agent && ITEMS[liveStatus.agent]))) {
      const lbl = liveStatus.task || (ITEMS[liveStatus.agent] ? ITEMS[liveStatus.agent].name + ' sedang bekerja' : 'Agent sedang bekerja');
      $('banner').textContent = lbl; $('banner').className = 'banner';
      return { who: liveStatus.agent, bub: lbl, banner: lbl, agents: hasAgents ? activeAgents : { [liveStatus.agent]: lbl } };
    }
    const s = SCHED.find(x => m >= x.from && m < x.to);
    let t, on = false;
    if (!ready('boss')) t = 'Kantor belum buka · selesaikan setup Manajer';
    else if (!s) t = m < 420 ? 'Kantor buka pukul 07.00' : (m >= 1320 ? 'Jam kerja selesai' : 'Jeda · belum ada jadwal');
    else if (!ready(s.who)) t = s.banner + ' · ' + ITEMS[s.who].name + ' belum aktif';
    else { t = s.banner; on = true; }
    $('banner').textContent = t; $('banner').className = 'banner' + (on ? '' : ' off');
    return on ? s : null;
  }

  let livePollTicks = 0;
  async function pollLiveStatus() {
    if (document.visibilityState === 'hidden') return;
    try {
      const r = await fetch('/api/agent-status.json', { cache: 'no-store' });
      if (!r.ok) return;
      const next = await r.json();
      const nextAgentsJson = JSON.stringify(next.agents || {});
      const prevAgentsJson = JSON.stringify(liveStatus.agents || {});
      const changed = (!!next.active !== !!liveStatus.active) || (next.agent !== liveStatus.agent) || (next.task !== liveStatus.task) || (nextAgentsJson !== prevAgentsJson);
      const justFinished = liveStatus.active && !next.active;
      liveStatus = { active: !!next.active, agent: next.agent || 'idle', task: next.task || '', agents: next.agents || {} };
      if (changed) {
        if (scene) scene.refresh(); else phaseNow();
      }
      if (justFinished && S.sheet.url) {
        loadSheet();
      } else if (liveStatus.active && S.sheet.url && (++livePollTicks % 8 === 0)) {
        loadSheet();
      }
    } catch (_) { /* ignore when opened as static file */ }
  }

  // ---------- HUD ----------
  function renderHud() {
    const d = doneCount();
    $('setupTxt').textContent = d === TOTAL ? 'Semua agent aktif' : 'Setup ' + d + '/' + TOTAL + ' langkah';
    $('lamp').className = ready('boss') ? 'on' : '';
    counts().forEach((c, i) => { $('s' + i).textContent = c; });
    const L = $('log'); L.textContent = '';
    const entries = logEntries();
    if (!entries.length) {
      const li = document.createElement('li'); li.className = 'empty';
      li.textContent = mode() === 'sheets'
        ? (sheet.status === 'loading' ? 'Memuat Google Sheets…' : (sheet.status === 'error' ? 'Sheets belum bisa dimuat. Lihat Ringkasan di bawah.' : 'Sheets terhubung, tapi belum ada baris produk.'))
        : 'Belum ada aktivitas. Mulai dari setup Manajer di bawah.';
      L.appendChild(li);
    }
    entries.slice(0, 3).forEach(e => {
      const li = document.createElement('li'), b = document.createElement('b');
      b.textContent = e.k; li.appendChild(b); li.appendChild(document.createTextNode(e.x)); L.appendChild(li);
    });
  }

  // ---------- panel ----------
  const panel = $('panel'), btns = $('btns'); let sel = null;
  ORDER.forEach(id => {
    const it = ITEMS[id]; const b = document.createElement('button'); b.type = 'button'; b.dataset.id = id; b.setAttribute('aria-pressed', 'false');
    b.innerHTML = '<span class="dot" style="background:' + it.color + '"></span><span>' + it.name + '<small></small></span>'; btns.appendChild(b);
  });
  {
    const b = document.createElement('button'); b.type = 'button'; b.dataset.id = ''; b.setAttribute('aria-pressed', 'false');
    b.innerHTML = '<span class="dot" style="background:var(--ink)"></span><span>Ringkasan<small>Setup & sumber data</small></span>';
    btns.insertBefore(b, btns.firstChild);
  }
  function refreshBtns() {
    btns.querySelectorAll('button').forEach(b => {
      const id = b.dataset.id;
      if (!id) { b.setAttribute('aria-pressed', String(!sel)); return; }
      const [d, n] = setupProgress(id);
      b.querySelector('small').textContent = ITEMS[id].job + ' · ' + (d === n ? 'aktif' : 'setup ' + d + '/' + n);
      b.setAttribute('aria-pressed', String(id === sel));
    });
  }

  function sourceHtml() {
    const c = S.sheet.cache, d = sheetData();
    let h = '<div class="src"><h4>Sumber data</h4>';
    if (mode() === 'sheets') {
      const where = S.sheet.url ? 'Google Sheets (link publikasi)' : 'File CSV “' + esc(c && c.name || '') + '”';
      h += '<p>' + where + ' · ' + (sheet.status === 'loading' ? 'memuat…' : (c ? 'dimuat ' + stamp(new Date(c.at)) : 'belum pernah dimuat')) + '</p>';
      if (sheet.status === 'error') h += '<p class="err">' + esc(sheet.err) + (d ? ' Angka yang tampil adalah data terakhir yang berhasil dimuat.' : '') + '</p>';
      if (d) {
        h += '<dl><div><dt>Per status sekarang</dt><dd>' + SH.STATUS.map((s, i) => s + ' ' + d.perStatus[i]).join(' · ') + '</dd></div>' +
          '<div><dt>Total klik · komisi didapat</dt><dd>' + d.klik.toLocaleString('id-ID') + ' klik · ' + rupiah(d.komisi) + '</dd></div></dl>';
        if (d.unknown) h += '<p class="note">' + d.unknown + ' baris dilewati karena Status kosong/tidak dikenal (pakai: ' + SH.STATUS.join(', ') + ').</p>';
        if (d.missing.length) h += '<p class="note">Kolom tidak ditemukan: ' + esc(d.missing.join(', ')) + '. Bagian itu dihitung 0.</p>';
      }
      h += '<div class="row">' + (S.sheet.url ? '<button type="button" id="reload"' + (sheet.status === 'loading' ? ' disabled' : '') + '>Muat ulang</button>' : '') +
        '<button type="button" id="disconnect">Putuskan</button></div>';
      h += '<p class="note">Tidak ada angka yang bisa diubah di sini. Ubah isinya di Google Sheets.</p>';
    } else {
      h += '<p>Hubungkan Google Sheets supaya angka tidak perlu dicatat dua kali. Di Sheets: <b>File → Bagikan → Publikasikan ke web</b> → pilih sheet → <b>CSV</b> → salin link.</p>' +
        '<label for="sheetUrl" class="note" style="display:block;margin-bottom:4px">Link CSV publikasi</label>' +
        '<input type="url" id="sheetUrl" placeholder="https://docs.google.com/spreadsheets/d/e/…/pub?output=csv" autocomplete="off">' +
        '<div class="row"><button type="button" id="connect">Hubungkan</button><label class="file">Atau pilih file CSV<input type="file" id="csvFile" accept=".csv,text/csv"></label></div>' +
        (sheet.status === 'error' ? '<p class="err">' + esc(sheet.err) + '</p>' : '') +
        '<p class="note">Perhatian: link publikasi bisa dibuka siapa pun yang tahu link-nya, termasuk link affiliate dan komisi.</p>';
    }
    return h + '</div>';
  }
  function bindSource() {
    const r = $('reload'); if (r) r.addEventListener('click', loadSheet);
    const x = $('disconnect'); if (x) x.addEventListener('click', () => { S.sheet = { url: '', cache: null }; sheet = { status: 'idle', err: '' }; save(); renderAll(); });
    const c = $('connect'); if (c) c.addEventListener('click', () => {
      const u = $('sheetUrl').value.trim(), bad = SH.checkUrl(u);
      if (bad) { sheet = { status: 'error', err: bad }; renderAll(); return; }
      S.sheet = { url: u, cache: null }; save(); loadSheet();
    });
    const f = $('csvFile'); if (f) f.addEventListener('change', () => { if (f.files[0]) loadFile(f.files[0]); });
  }

  function showPanel(id) {
    sel = id;
    const live = mode() === 'sheets';
    if (!id) {
      const d = doneCount();
      panel.innerHTML = '<span class="chip">Ringkasan</span><h2>' + (d === TOTAL ? 'Kantor sudah lengkap' : 'Kantor belum bekerja penuh') + '</h2>' +
        '<p>' + (d === 0 ? 'Belum ada agent yang aktif. Mulai dari setup Manajer (kamu), lalu Raka, Sasa, Vino, dan Putri.' : 'Setup ' + d + ' dari ' + TOTAL + ' langkah selesai. Pilih agent untuk melanjutkan.') + '</p>' +
        '<div class="prog"><i style="width:' + Math.round(d / TOTAL * 100) + '%"></i></div>' +
        '<dl>' + ORDER.map(k => { const [dd, n] = setupProgress(k); return '<div><dt>' + ITEMS[k].name + ' · ' + ITEMS[k].job + '</dt><dd>' + (dd === n ? 'Aktif' : 'Setup ' + dd + '/' + n) + '</dd></div>'; }).join('') + '</dl>' +
        sourceHtml() + '<p class="save" id="save">' + esc(saveMsg) + '</p>';
      bindSource(); refreshBtns(); return;
    }
    const it = ITEMS[id], ok = ready(id), bossOk = ready('boss');
    let h = '<span class="chip"><span class="dot" style="background:' + it.color + '"></span>' + it.name + ' <span class="state' + (ok ? ' ok' : '') + '">' + (ok ? 'Aktif' : 'Belum aktif') + '</span></span><h2>' + it.job + '</h2><p>' + it.role + '</p>';
    h += '<h4>Setup</h4>' + it.setup.map((s, i) => '<label class="check' + (S.setup[id][i] ? ' done' : '') + '"><input type="checkbox" data-i="' + i + '"' + (S.setup[id][i] ? ' checked' : '') + '><span>' + s + '</span></label>').join('');
    if (it.rec) {
      const c = counts()[it.rec[0]];
      if (live) {
        h += '<h4>Hasil dari Google Sheets</h4><div class="rec"><b>' + c + '</b><span>' + it.rec[1] + '</span></div>' +
          '<p style="font-size:14px;color:var(--muted);margin-top:6px">Dihitung dari kolom Status. Tambah atau ubah barisnya di Sheets.</p>';
      } else {
        const can = ok && bossOk;
        h += '<h4>Catat hasil nyata</h4>' + (can ? '' : '<p style="font-size:14px;color:var(--muted)">Bisa dicatat setelah setup ' + (bossOk ? it.name : 'Manajer dan ' + it.name) + ' selesai.</p>') +
          '<div class="rec"><b>' + c + '</b><span>' + it.rec[1] + '</span><button type="button" data-d="1"' + (can ? '' : ' disabled') + '>+1</button><button type="button" data-d="-1"' + (can && c > 0 ? '' : ' disabled') + ' aria-label="Kurangi satu">−1</button></div>';
      }
    }
    h += '<dl style="margin-top:14px">' + it.rows.map(r => '<div><dt>' + r[0] + '</dt><dd>' + r[1] + '</dd></div>').join('') + '</dl><p class="save" id="save">' + esc(saveMsg) + '</p>';
    panel.innerHTML = h; refreshBtns();
    panel.querySelectorAll('input[type=checkbox]').forEach(cb => cb.addEventListener('change', () => {
      const i = +cb.dataset.i, was = ready(id); S.setup[id][i] = cb.checked;
      addLog(it.name + (cb.checked ? ': ✓ ' : ': batal ✓ ') + it.setup[i]);
      if (!was && ready(id)) addLog(it.name + ' mulai bekerja');
      changed();
    }));
    panel.querySelectorAll('[data-d]').forEach(b => b.addEventListener('click', () => {
      const d = +b.dataset.d, k = it.rec[0]; S.counts[k] = Math.max(0, S.counts[k] + d);
      addLog(it.name + (d > 0 ? ' +1 ' : ' −1 ') + it.rec[1]); changed();
    }));
  }

  let scene = null;
  function renderAll() {
    renderHud(); phaseNow();
    // jangan menimpa panel saat orang sedang mengetik link
    const a = document.activeElement;
    if (!(a && a.id === 'sheetUrl' && panel.contains(a))) showPanel(sel);
    if (scene) scene.refresh();
  }
  function changed() { save(); renderAll(); }

  // ---------- laci panel & layar penuh ----------
  const drawer = $('drawer'), menu = $('menu');
  function setDrawer(open) {
    drawer.hidden = !open; $('fig').classList.toggle('open', open);
    menu.setAttribute('aria-expanded', String(open)); menu.style.visibility = open ? 'hidden' : '';
  }
  menu.addEventListener('click', () => { setDrawer(true); showPanel(sel); $('close').focus(); });
  $('close').addEventListener('click', () => { setDrawer(false); menu.focus(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !drawer.hidden) { setDrawer(false); menu.focus(); } });
  const fsBtn = $('fs');
  if (!document.documentElement.requestFullscreen) fsBtn.hidden = true;
  fsBtn.addEventListener('click', () => {
    if (document.fullscreenElement) document.exitFullscreen(); else document.documentElement.requestFullscreen().catch(() => {});
  });
  document.addEventListener('fullscreenchange', () => { fsBtn.setAttribute('aria-label', document.fullscreenElement ? 'Keluar layar penuh' : 'Layar penuh'); });

  function focus(id) {
    showPanel(id);
    if (scene) scene.fly(id);
    if (id) setDrawer(true);
  }
  btns.addEventListener('click', e => { const b = e.target.closest('button'); if (b) focus(b.dataset.id || null); });
  $('reset').addEventListener('click', () => { if (scene) scene.fly(null); });

  // ---------- mulai ----------
  function init() {
    const h = location.hash.slice(1);
    renderHud(); showPanel(ITEMS[h] ? h : null);
    if (ITEMS[h]) setDrawer(true);
    setInterval(phaseNow, 15000); phaseNow();
    setInterval(pollLiveStatus, 1500); pollLiveStatus();
    if (S.sheet.url) loadSheet();
    if (!window.THREE || !THREE.OrbitControls || !window.KantorScene) { $('banner').textContent = '3D tidak bisa dimuat (cek koneksi internet)'; return; }
    try {
      scene = window.KantorScene.init({ ITEMS, ORDER, fig: $('fig'), ov: $('ov'), ready, setupProgress, phaseNow, counts, mode, focus });
    } catch (e) { console.error(e); $('banner').textContent = '3D tidak bisa dimuat'; }
  }
  const fontsReady = document.fonts ? Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, 1500))]) : Promise.resolve();
  fontsReady.then(init, init);
})();
