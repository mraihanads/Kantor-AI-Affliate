/* Kantor AI — adegan 3D isometrik (Three.js r128 + OrbitControls).
   Tidak menyimpan data sendiri: semua status diambil dari objek K yang diberikan app.js. */
window.KantorScene = {
  init: function (K) {
    'use strict';
    const { ITEMS, ORDER } = K;
    const fig = K.fig, ov = K.ov;

    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.setClearColor(0x6fae4f);
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    fig.insertBefore(renderer.domElement, ov);

    const scene = new THREE.Scene();
    const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 300);
    const ISO = new THREE.Vector3(26, 24, 26), HOME = new THREE.Vector3(1.6, 0, 2.2);
    camera.position.copy(HOME).add(ISO);
    const controls = new THREE.OrbitControls(camera, renderer.domElement);
    controls.target.copy(HOME);
    controls.enableDamping = true;
    controls.maxPolarAngle = 1.2; controls.minPolarAngle = 0.35;
    controls.minZoom = 0.7; controls.maxZoom = 3.2;

    const hemi = new THREE.HemisphereLight(0xffffff, 0x6f8f5a, 0.55); scene.add(hemi);
    const sun = new THREE.DirectionalLight(0xfff4e0, 0.75);
    sun.position.set(14, 26, 8); sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048);
    Object.assign(sun.shadow.camera, { left: -22, right: 22, top: 22, bottom: -22, near: 1, far: 80 });
    sun.shadow.bias = -0.0005; scene.add(sun);

    const mats = {};
    const M = (c, o) => { const k = c + JSON.stringify(o || {}); return mats[k] || (mats[k] = new THREE.MeshStandardMaterial(Object.assign({ color: c, roughness: 0.85 }, o || {}))); };
    const box = (w, h, d, c, o) => new THREE.Mesh(new THREE.BoxGeometry(w, h, d), M(c, o));
    const at = (m, x, y, z) => { m.position.set(x, y, z); return m; };

    // ---------- ruangan ----------
    const grass = new THREE.Mesh(new THREE.PlaneGeometry(200, 200), M(0x6fae4f));
    grass.rotation.x = -Math.PI / 2; grass.position.y = -0.6; scene.add(grass);
    const room = new THREE.Group(); room.position.y = 0.15; scene.add(room);
    scene.add(at(box(21.4, 0.75, 15.4, 0x3b2f5c), 0, -0.23, 0));
    room.add(at(box(20.6, 0.12, 14.6, 0xdcb98c), 0, -0.06, 0));
    for (let i = -9; i <= 9; i += 2) room.add(at(box(0.04, 0.01, 14.6, 0xc9a678), i, 0.005, 0));
    const WALL = 0xe6dccd, CAP = 0x4a3f6b;
    const winM = new THREE.MeshStandardMaterial({ color: 0xa9dcf5, emissive: 0x5fa8d0, emissiveIntensity: 0.25 });
    room.add(at(box(20.6, 3.2, 0.35, WALL), 0, 1.6, -7.15)); room.add(at(box(20.6, 0.12, 0.4, CAP), 0, 3.25, -7.15));
    room.add(at(box(0.35, 3.2, 14.6, WALL), -10.15, 1.6, 0)); room.add(at(box(0.4, 0.12, 14.6, CAP), -10.15, 3.25, 0));
    [-7.5, -4.5, 7.5].forEach(x => { room.add(at(new THREE.Mesh(new THREE.BoxGeometry(2, 1.3, 0.05), winM), x, 2.05, -6.95)); room.add(at(box(2.2, 0.1, 0.15, 0xffffff), x, 1.35, -6.92)); });
    [-3.5, 0.5, 4.5].forEach(z => { room.add(at(new THREE.Mesh(new THREE.BoxGeometry(0.05, 1.3, 2), winM), -9.95, 2.05, z)); room.add(at(box(0.15, 0.1, 2.2, 0xffffff), -9.92, 1.35, z)); });
    const part = (x, z, w, d) => { room.add(at(box(w, 1.1, d, 0xe9dcc6), x, 0.55, z)); room.add(at(box(w + 0.05, 0.08, d + 0.05, 0xcdbb9e), x, 1.14, z)); };
    part(-5.2, -0.6, 9.2, 0.15); part(-0.6, 3.6, 0.15, 6.4); part(4.6, 3.6, 0.15, 6.4);

    // ---------- meja & karakter ----------
    const pickables = [], people = {};
    function deskSet(g, color) {
      g.add(at(box(0.85, 0.1, 0.85, 0x3b3157), 0, 0.5, 0)); g.add(at(box(0.85, 0.85, 0.1, 0x3b3157), 0, 0.95, 0.42)); g.add(at(box(0.08, 0.45, 0.08, 0x2b2442), 0, 0.25, 0));
      g.add(at(box(1.9, 0.1, 1, 0xd6a873), 0, 0.85, -0.95));
      [[-0.85, -1.35], [0.85, -1.35], [-0.85, -0.55], [0.85, -0.55]].forEach(p => g.add(at(box(0.08, 0.85, 0.08, 0x8a6a48), p[0], 0.42, p[1])));
      g.add(at(box(0.95, 0.6, 0.06, 0x232235), 0, 1.3, -1.25));
      const scr = new THREE.Mesh(new THREE.BoxGeometry(0.86, 0.5, 0.02), new THREE.MeshStandardMaterial({ color: 0x111111, emissive: new THREE.Color(color), emissiveIntensity: 0 }));
      scr.position.set(0, 1.3, -1.21); g.add(scr);
      g.add(at(box(0.1, 0.25, 0.1, 0x232235), 0, 1.0, -1.25)); g.add(at(box(0.6, 0.03, 0.22, 0xf5f5f5), 0, 0.92, -0.75));
      return scr.material;
    }
    function person(it) {
      const g = new THREE.Group(); const pants = 0x2d2a44, shirt = new THREE.Color(it.color).getHex();
      g.add(at(box(0.55, 0.18, 0.6, pants), 0, 0.64, -0.18)); g.add(at(box(0.55, 0.5, 0.18, pants), 0, 0.35, -0.45)); g.add(at(box(0.55, 0.08, 0.3, 0x1e1e1e), 0, 0.04, -0.55));
      const up = new THREE.Group(); up.position.y = 0.7; g.add(up);
      const torso = new THREE.Mesh(new THREE.CylinderGeometry(0.27, 0.32, 0.75, 18), M(shirt)); torso.position.y = 0.4; up.add(torso);
      const head = new THREE.Group(); head.position.y = 1.0; up.add(head);
      head.add(new THREE.Mesh(new THREE.SphereGeometry(0.27, 22, 16), M(it.skin)));
      const hair = new THREE.Mesh(new THREE.SphereGeometry(0.285, 22, 16, 0, Math.PI * 2, 0, 1.35), M(it.hair));
      hair.rotation.x = 0.35; hair.position.set(0, 0.03, 0.03); head.add(hair);
      const arms = [];
      [-0.34, 0.34].forEach(x => {
        const a = new THREE.Group(); a.position.set(x, 0.68, 0); up.add(a);
        const s = box(0.13, 0.13, 0.6, shirt); s.position.set(0, -0.1, -0.28); a.add(s);
        a.add(at(box(0.12, 0.12, 0.12, new THREE.Color(it.skin).getHex()), 0, -0.12, -0.62));
        a.rotation.x = 0.35; arms.push(a);
      });
      return { g, up, head, arms };
    }
    const SEATS = { raka: [-6.5, -3.2], sasa: [-6.5, 3.4], vino: [1.9, 3.4], putri: [7.4, 3.4], boss: [4.2, -2.8] };
    const RUG = { raka: [-6.5, -4.2, 4.2, 3.6], sasa: [-6.5, 2.6, 4.2, 3.6], vino: [1.9, 2.6, 3.8, 3.6], putri: [7.4, 2.6, 3.8, 3.6], boss: [4.2, -3.8, 4, 3.4] };
    ORDER.forEach((id, i) => {
      const it = ITEMS[id], [x, z] = SEATS[id], R = RUG[id];
      const rugM = new THREE.MeshStandardMaterial({ color: 0xcfc4b2, roughness: 0.9 });
      const rg = new THREE.Mesh(new THREE.BoxGeometry(R[2], 0.03, R[3]), rugM); rg.position.set(R[0], 0.02, R[1]); room.add(rg);
      const grp = new THREE.Group(); grp.userData.id = id; grp.position.set(x, 0, z); room.add(grp);
      const scr = deskSet(grp, it.color); const p = person(it); grp.add(p.g); pickables.push(grp);
      people[id] = { grp, p, scr, rugM, col: new THREE.Color(id === 'boss' ? 0xc9c3ee : it.color), phase: i };
    });

    // ---------- papan Sheets & lemari Drive ----------
    function boardTex() {
      const c = document.createElement('canvas'); c.width = 1024; c.height = 420; const x = c.getContext('2d');
      const counts = K.counts(), live = K.mode() === 'sheets';
      x.fillStyle = '#fff'; x.fillRect(0, 0, 1024, 420);
      x.fillStyle = live ? '#188038' : '#5b4fd6'; x.fillRect(0, 0, 1024, 72);
      x.fillStyle = '#fff'; x.font = '700 40px "Space Grotesk",sans-serif'; x.textBaseline = 'middle';
      x.fillText(live ? 'Google Sheets — Kantor AI' : 'Catatan manual — Kantor AI', 28, 38);
      const rows = [['Riset', counts[0], '#ee4d2d'], ['Script', counts[1], '#4285f4'], ['Video jadi', counts[2], '#f4b400'], ['Tayang', counts[3], '#188038']];
      rows.forEach((r, j) => {
        const y = 130 + j * 72;
        x.fillStyle = r[2]; x.fillRect(28, y - 24, 16, 48);
        x.fillStyle = '#151515'; x.font = '600 34px Inter,sans-serif'; x.fillText(r[0], 64, y);
        x.font = '700 40px "Space Grotesk",sans-serif'; x.textAlign = 'right'; x.fillText(String(r[1]), 980, y); x.textAlign = 'left';
        x.strokeStyle = '#e5e5e5'; x.lineWidth = 2; x.beginPath(); x.moveTo(20, y + 36); x.lineTo(1004, y + 36); x.stroke();
      });
      if (!counts.some(Boolean)) {
        x.fillStyle = 'rgba(255,255,255,.82)'; x.fillRect(0, 72, 1024, 348);
        x.fillStyle = '#5d5d5d'; x.font = '600 36px Inter,sans-serif'; x.textAlign = 'center'; x.fillText('Belum ada data', 512, 250);
      }
      return new THREE.CanvasTexture(c);
    }
    const sg = new THREE.Group(); room.add(sg); sg.position.set(1.6, 0, -6.9);
    sg.add(at(box(4.4, 2, 0.08, 0xd0d0d0), 0, 1.95, 0));
    const faceM = new THREE.MeshStandardMaterial({ map: boardTex(), roughness: 0.9 });
    const face = new THREE.Mesh(new THREE.PlaneGeometry(4.2, 1.8), faceM); face.position.set(0, 1.95, 0.05); sg.add(face);
    const dg = new THREE.Group(); room.add(dg); dg.position.set(-1.6, 0, -6.4);
    dg.add(at(box(1.6, 2.3, 1, 0x8a6a48), 0, 1.15, 0));
    [0.45, 1.15, 1.85].forEach(y => { dg.add(at(box(1.4, 0.55, 0.05, 0xa98560), 0, y, 0.5)); dg.add(at(box(0.35, 0.07, 0.07, 0xf4b400), 0, y, 0.55)); });

    // ---------- dekorasi ----------
    const plant = (x, z, s) => {
      room.add(at(new THREE.Mesh(new THREE.CylinderGeometry(0.32 * s, 0.25 * s, 0.5 * s, 14), M(0xee4d2d)), x, 0.25 * s, z));
      room.add(at(new THREE.Mesh(new THREE.ConeGeometry(0.55 * s, 1.3 * s, 7), M(0x3f8f5a, { flatShading: true })), x, 1.1 * s, z));
    };
    plant(-9.4, -6.4, 1); plant(9.4, -6.4, 1); plant(-9.4, 6.3, 0.9); plant(-1.2, 6.3, 0.8);
    room.add(at(new THREE.Mesh(new THREE.CylinderGeometry(0.45, 0.45, 0.05, 24), M(0x2b2442)), -3.8, 0.8, -5.6));
    room.add(at(box(0.08, 0.8, 0.08, 0x2b2442), -3.8, 0.4, -5.6));
    room.add(at(box(0.5, 0.6, 0.5, 0xe0e8ef), 9.2, 0.3, -3));
    const tree = (x, z, s, c) => {
      const g = new THREE.Group(); g.position.set(x, -0.6, z); scene.add(g);
      g.add(at(new THREE.Mesh(new THREE.CylinderGeometry(0.25 * s, 0.35 * s, 1.6 * s, 8), M(0x7a5230)), 0, 0.8 * s, 0));
      [[0, 2.2, 0, 1.3], [0.6, 1.8, 0.3, 0.95], [-0.6, 1.9, -0.2, 1]].forEach(b => g.add(at(new THREE.Mesh(new THREE.IcosahedronGeometry(b[3] * s, 1), M(c, { flatShading: true })), b[0] * s, b[1] * s, b[2] * s)));
    };
    [[-15, -11, 1.3, 0x4c9a4e], [-5, -12.5, 1.5, 0x3f8a45], [8, -12, 1.2, 0x4c9a4e], [15, -8, 1.4, 0x3f8a45], [15.5, 3, 1.2, 0xf2a7b8], [-15.5, 2, 1.1, 0x4c9a4e], [14, 11, 1.3, 0x4c9a4e], [-12, 11.5, 1, 0x3f8a45]].forEach(t => tree(...t));
    scene.traverse(o => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; } });
    grass.castShadow = false;

    // ---------- label & balon teks ----------
    const tags = {}, bubs = {};
    ORDER.forEach(id => {
      const t = document.createElement('button'); t.type = 'button'; t.className = 'tag';
      t.addEventListener('click', () => K.focus(id)); ov.appendChild(t); tags[id] = t;
      const b = document.createElement('div'); b.className = 'bub'; b.style.display = 'none'; ov.appendChild(b); bubs[id] = b;
    });

    let working = null;
    function refresh() {
      const open = K.ready('boss');
      hemi.intensity = open ? 0.55 : 0.3; sun.intensity = open ? 0.75 : 0.35; winM.emissiveIntensity = open ? 0.25 : 0;
      working = K.phaseNow();
      ORDER.forEach(id => {
        const P = people[id], ok = K.ready(id) && open, on = working && (working.agents ? !!working.agents[id] : working.who === id);
        const it = ITEMS[id], [d, n] = K.setupProgress(id);
        P.p.g.visible = K.ready(id);
        P.scr.emissiveIntensity = on ? 1.1 : (ok ? 0.35 : 0);
        P.rugM.color.set(0xcfc4b2);
        if (ok) P.rugM.color.copy(P.col).lerp(new THREE.Color(0xffffff), on ? 0 : 0.4);
        const t = tags[id]; t.className = 'tag' + (ok ? '' : ' off');
        t.textContent = '';
        const dot = document.createElement('i'); dot.style.background = it.color; t.appendChild(dot);
        t.appendChild(document.createTextNode(it.name));
        const sp = document.createElement('span'); sp.textContent = ok ? it.job : (K.ready(id) ? 'menunggu kantor buka' : 'belum aktif ' + d + '/' + n); t.appendChild(sp);
        bubs[id].style.display = on ? '' : 'none';
        if (on) bubs[id].textContent = (working.agents && working.agents[id]) || working.bub;
      });
      faceM.map.dispose(); faceM.map = boardTex(); faceM.needsUpdate = true;
    }
    refresh();
    setInterval(refresh, 30000);

    // ---------- kamera, klik, animasi ----------
    let goal = null;
    function fly(id) {
      if (!id) { goal = { t: HOME.clone(), z: 1 }; return; }
      const v = new THREE.Vector3(); people[id].grp.getWorldPosition(v); v.y = 0.8; goal = { t: v, z: 2.2 };
    }
    controls.addEventListener('start', () => { goal = null; });
    const ray = new THREE.Raycaster(), mouse = new THREE.Vector2(); let down = null;
    function hit(e) {
      const r = renderer.domElement.getBoundingClientRect();
      mouse.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
      ray.setFromCamera(mouse, camera);
      const h = ray.intersectObjects(pickables, true)[0]; let o = h && h.object;
      while (o && !o.userData.id) o = o.parent;
      return o ? o.userData.id : null;
    }
    renderer.domElement.addEventListener('pointerdown', e => { down = [e.clientX, e.clientY]; });
    renderer.domElement.addEventListener('pointerup', e => {
      if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 6) { const id = hit(e); if (id) K.focus(id); }
      down = null;
    });
    renderer.domElement.addEventListener('pointermove', e => { if (e.pointerType === 'mouse') renderer.domElement.style.cursor = hit(e) ? 'pointer' : 'grab'; });

    let W = 1, H = 1;
    new ResizeObserver(() => {
      W = fig.clientWidth; H = fig.clientHeight; renderer.setSize(W, H, false);
      const a = W / H; let hh = 11; const need = a < 0.8 ? 13.6 : 12.8; if (hh * a < need) hh = need / a;
      camera.left = -hh * a; camera.right = hh * a; camera.top = hh; camera.bottom = -hh; camera.updateProjectionMatrix();
    }).observe(fig);

    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const v = new THREE.Vector3(), clock = new THREE.Clock();
    function tick() {
      const t = clock.getElapsedTime();
      ORDER.forEach(id => {
        const P = people[id].p, on = working && (working.agents ? !!working.agents[id] : working.who === id), ph = people[id].phase;
        if (!reduced && P.g.visible) {
          P.arms[0].rotation.x = 0.35 + (on ? Math.sin(t * 14 + ph) * 0.12 : 0);
          P.arms[1].rotation.x = 0.35 + (on ? Math.sin(t * 14 + ph + 1.5) * 0.12 : 0);
          P.head.rotation.y = on ? Math.sin(t * 1.5 + ph) * 0.15 : Math.sin(t * 0.4 + ph) * 0.3;
          P.up.position.y = 0.7 + Math.sin(t * 2 + ph) * 0.012;
        }
      });
      if (goal) {
        const nt = controls.target.clone().lerp(goal.t, 0.08);
        camera.position.add(nt.clone().sub(controls.target)); controls.target.copy(nt);
        camera.zoom += (goal.z - camera.zoom) * 0.08; camera.updateProjectionMatrix();
        if (nt.distanceTo(goal.t) < 0.02 && Math.abs(camera.zoom - goal.z) < 0.01) goal = null;
      }
      controls.update(); renderer.render(scene, camera);
      ORDER.forEach(id => {
        v.set(0, 2.45, 0.1); people[id].grp.localToWorld(v); v.project(camera);
        const x = (v.x + 1) / 2 * W, y = (1 - v.y) / 2 * H;
        tags[id].style.left = x + 'px'; tags[id].style.top = y + 'px';
        bubs[id].style.left = x + 'px'; bubs[id].style.top = (y - 30) + 'px';
      });
      requestAnimationFrame(tick);
    }
    tick();

    return { refresh, fly };
  }
};
