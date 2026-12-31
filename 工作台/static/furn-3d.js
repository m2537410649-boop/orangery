import * as THREE from '/vendor/three.module.min.js';

// Procedural 3D Interior Furniture, Fixtures & PBR Floor Texture Library for ATLAS.
// Procedural geometry builders & Canvas floor textures adapted from wy51ai/floorplan-3d (MIT License),
// converted natively to ATLAS CAD Z-up coordinates and mapped 1:1 to ATLAS catalog types (100% offline).

const matCache = new Map();
const floorMatCache = new Map();
const rboxGeoCache = new Map();

function rng(seed) {
  let s = seed | 0;
  return () => {
    s = (s + 0x6D2B79F5) | 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function rgbK(hex, k) {
  const h = hex.replace('#', '');
  const n = parseInt(h.length === 3 ? h.split('').map(c => c + c).join('') : h, 16);
  const f = v => Math.max(0, Math.min(255, Math.round(v * k)));
  return `rgb(${f((n >> 16) & 255)},${f((n >> 8) & 255)},${f(n & 255)})`;
}

const darker = (hex, k = 0.8) => '#' + new THREE.Color(hex).multiplyScalar(k).getHexString();
const lighter = (hex, k = 0.2) => '#' + new THREE.Color(hex).lerp(new THREE.Color('#ffffff'), k).getHexString();

function mat(color, o = {}) {
  const key = `${color}|${o.roughness ?? 0.7}|${o.metalness ?? 0}|${o.transparent ?? 0}|${o.opacity ?? 1}|${o.emissive ?? ''}|${o.emissiveIntensity ?? 0}|${o.side ?? 0}`;
  if (!matCache.has(key)) {
    matCache.set(key, new THREE.MeshStandardMaterial({ color, roughness: 0.7, ...o }));
  }
  return matCache.get(key);
}

const asMat = m => (typeof m === 'string' ? mat(m) : m);
const sh = o => { o.castShadow = o.receiveShadow = true; return o; };
const mesh = (geo, m) => sh(new THREE.Mesh(geo, asMat(m)));
const rot = (o, x = 0, y = 0, z = 0) => { o.rotation.set(x, y, z); return o; };

// Lightweight offline RoundedBox geometry using beveled ExtrudeGeometry (cached by rounded dims)
function rrect(w, d, r) {
  const s = new THREE.Shape();
  const x = -w / 2, y = -d / 2;
  const rr = Math.max(0.001, Math.min(r, w / 2 - 0.0005, d / 2 - 0.0005));
  s.moveTo(x + rr, y);
  s.lineTo(x + w - rr, y);
  s.quadraticCurveTo(x + w, y, x + w, y + rr);
  s.lineTo(x + w, y + d - rr);
  s.quadraticCurveTo(x + w, y + d, x + w - rr, y + d);
  s.lineTo(x + rr, y + d);
  s.quadraticCurveTo(x, y + d, x, y + d - rr);
  s.lineTo(x, y + rr);
  s.quadraticCurveTo(x, y, x + rr, y);
  return s;
}

function roundedBoxGeo(w, h, d, r = 0.03) {
  const rw = Math.max(0.004, w), rh = Math.max(0.004, h), rd = Math.max(0.004, d);
  const rr = Math.max(0.001, Math.min(r, rw * 0.42, rh * 0.42, rd * 0.42));
  const key = `${rw.toFixed(3)}:${rh.toFixed(3)}:${rd.toFixed(3)}:${rr.toFixed(3)}`;
  if (rboxGeoCache.has(key)) return rboxGeoCache.get(key);
  let geo;
  if (rr < 0.005) {
    geo = new THREE.BoxGeometry(rw, rh, rd);
  } else {
    const innerW = Math.max(0.002, rw - 2 * rr);
    const innerD = Math.max(0.002, rd - 2 * rr);
    const innerH = Math.max(0.002, rh - 2 * rr);
    const s = rrect(innerW, innerD, rr * 0.6);
    geo = new THREE.ExtrudeGeometry(s, {
      depth: innerH,
      bevelEnabled: true,
      bevelSegments: 2,
      steps: 1,
      bevelSize: rr,
      bevelThickness: rr,
      curveSegments: 5,
    });
    geo.rotateX(-Math.PI / 2);
    geo.center();
  }
  rboxGeoCache.set(key, geo);
  return geo;
}

function box(w, h, d, m, x = 0, y = 0, z = 0) {
  const o = mesh(new THREE.BoxGeometry(Math.max(0.002, w), Math.max(0.002, h), Math.max(0.002, d)), m);
  o.position.set(x, y + h / 2, z);
  return o;
}

function rbox(w, h, d, m, x = 0, y = 0, z = 0, r = 0.035) {
  const o = mesh(roundedBoxGeo(w, h, d, r), m);
  o.position.set(x, y + h / 2, z);
  return o;
}

function cyl(rt, rb, h, m, x = 0, y = 0, z = 0, seg = 24) {
  const o = mesh(new THREE.CylinderGeometry(Math.max(0.001, rt), Math.max(0.001, rb), Math.max(0.002, h), seg), m);
  o.position.set(x, y + h / 2, z);
  return o;
}

function lathe(pts, m, x = 0, y = 0, z = 0, seg = 32) {
  const o = mesh(new THREE.LatheGeometry(pts.map(([r, h]) => new THREE.Vector2(Math.max(r, 1e-4), h)), seg), m);
  o.position.set(x, y, z);
  return o;
}

function rod(a, b, r0, m, r1 = r0, seg = 10) {
  const A = new THREE.Vector3(...a), B = new THREE.Vector3(...b);
  const len = A.distanceTo(B);
  if (len < 1e-4) return new THREE.Object3D();
  const o = mesh(new THREE.CylinderGeometry(r1, r0, len, seg), m);
  o.position.copy(A).add(B).multiplyScalar(0.5);
  o.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), B.sub(A).normalize());
  return o;
}

function tube(pts, r, m, seg = 28) {
  return mesh(new THREE.TubeGeometry(new THREE.CatmullRomCurve3(pts.map(p => new THREE.Vector3(...p)), false, 'centripetal'), seg, r, 8), m);
}

function blob(rx, ry, rz, m, x = 0, y = 0, z = 0, seg = 18) {
  const o = mesh(new THREE.SphereGeometry(1, seg, Math.round(seg * 0.7)), m);
  o.scale.set(rx, ry, rz);
  o.position.set(x, y, z);
  return o;
}

function shell(w, d, h, t, r, m, x = 0, y = 0, z = 0) {
  const s = rrect(w, d, r);
  s.holes.push(rrect(Math.max(0.02, w - 2 * t), Math.max(0.02, d - 2 * t), Math.max(0.004, r - t)));
  const geo = new THREE.ExtrudeGeometry(s, { depth: h, bevelEnabled: false, curveSegments: 8 });
  geo.rotateX(-Math.PI / 2);
  const o = mesh(geo, m);
  o.position.set(x, y, z);
  return o;
}

const legs = (g, w, d, h, m, inset = 0.05, r = 0.02) => {
  [[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(([a, b]) => {
    g.add(rod([a * (w / 2 - inset), 0, b * (d / 2 - inset)], [a * (w / 2 - inset), h, b * (d / 2 - inset)], r * 0.7, m, r));
  });
};

const metal = () => mat('#cfd2d4', { metalness: 0.85, roughness: 0.28 });
const chrome = () => mat('#eef0f2', { metalness: 0.92, roughness: 0.12 });
const hwMat = () => mat('#b9b3a8', { metalness: 0.8, roughness: 0.32 });
const blackMetal = () => mat('#2b2b2d', { metalness: 0.6, roughness: 0.4 });
const mirrorMat = () => mat('#dfeaee', { metalness: 0.58, roughness: 0.08 });
const ceramic = (o = {}) => mat('#fbfbf9', { roughness: 0.14, ...o });
const fabric = c => mat(c, { roughness: 0.94 });
const woodM = c => mat(c, { roughness: 0.56 });
const screenMat = (glow = '#1a2636') => mat('#0b0e13', { roughness: 0.12, metalness: 0.3, emissive: glow, emissiveIntensity: 0.38 });
const glowMat = (c = '#fff4dc', e = '#ffdca0', k = 0.55) => mat(c, { emissive: e, emissiveIntensity: k, roughness: 0.9, side: THREE.DoubleSide });
const glassPanelMat = () => new THREE.MeshPhysicalMaterial({
  color: 0xcfe6ef, roughness: 0.06, transparent: true, opacity: 0.28, depthWrite: false, side: THREE.DoubleSide,
});
const frameDarkMat = () => mat('#474c52', { roughness: 0.45, metalness: 0.45 });

function pull(g, len, vert, x, y, z) {
  const m = hwMat(), o = new THREE.Group();
  o.add(vert ? box(0.01, len, 0.01, m, 0, -len / 2, 0.026) : box(len, 0.01, 0.01, m, 0, -0.005, 0.026));
  [-1, 1].forEach(s => o.add(
    vert
      ? box(0.008, 0.008, 0.026, m, 0, s * (len / 2 - 0.014) - 0.004, 0.013)
      : box(0.008, 0.008, 0.026, m, s * (len / 2 - 0.014), -0.004, 0.013)
  ));
  o.position.set(x, y, z);
  g.add(o);
}

function knob(g, x, y, z) {
  const k = cyl(0.011, 0.014, 0.02, hwMat(), x, y - 0.01, z + 0.01, 14);
  k.rotation.x = Math.PI / 2;
  g.add(k, blob(0.014, 0.014, 0.008, hwMat(), x, y, z + 0.022, 10));
}

function fronts(g, x0, y0, w, h, z, nx, ny, m, hd = 'bar', hy = null) {
  const gap = 0.005, pw = w / nx, ph = h / ny, fz = z + 0.018;
  g.add(box(w, h, 0.002, '#2a2724', x0 + w / 2, y0, z + 0.001));
  for (let i = 0; i < nx; i++) {
    for (let j = 0; j < ny; j++) {
      const cx = x0 + pw * (i + 0.5), yb = y0 + ph * j;
      const isDrawer = ph < 0.4 && pw >= ph;
      g.add(rbox(pw - gap, ph - gap, 0.018, m, cx, yb + gap / 2, z + 0.009, 0.003));
      if (hd === 'none') continue;
      if (hd === 'edge') {
        g.add(box(pw - 0.05, 0.01, 0.006, '#3c3a37', cx, yb + ph - gap - 0.018, fz));
        continue;
      }
      if (isDrawer) {
        if (hd === 'knob') knob(g, cx, yb + ph / 2, fz);
        else pull(g, Math.min(0.28, pw * 0.45), false, cx, yb + ph / 2, fz);
        continue;
      }
      const len = Math.min(0.42, ph * 0.34);
      const hx = nx === 1 ? cx + pw / 2 - 0.045 : (i % 2 ? cx - pw / 2 + 0.04 : cx + pw / 2 - 0.04);
      const y = Math.min(yb + ph - 0.05 - len / 2, Math.max(yb + 0.05 + len / 2, hy ?? yb + ph / 2));
      if (hd === 'knob') knob(g, hx, y, fz);
      else pull(g, len, true, hx, y, fz);
    }
  }
}

function vase(g, x, y, z, r, h, c, R, flowers = true) {
  g.add(lathe([[0, 0], [r * 0.65, 0], [r, h * 0.32], [r * 0.92, h * 0.62], [r * 0.42, h * 0.86], [r * 0.5, h]], mat(c, { roughness: 0.35, side: THREE.DoubleSide }), x, y, z, 24));
  if (!flowers) return;
  const cols = ['#f3e6d8', '#e8b4a0', '#f6d27a', '#ffffff'];
  for (let k = 0; k < 5; k++) {
    const a = k * 1.26 + R() * 0.4, s = 0.03 + R() * 0.04;
    const top = [x + Math.cos(a) * s, y + h + 0.11 + R() * 0.12, z + Math.sin(a) * s];
    g.add(rod([x, y + h * 0.6, z], top, 0.003, '#6f8f4a', 0.003, 6), blob(0.02, 0.016, 0.02, cols[k % 4], ...top, 10));
  }
}

function tableLamp(g, x, y, z, s = 1) {
  g.add(lathe([[0, 0], [0.06 * s, 0], [0.075 * s, 0.05 * s], [0.08 * s, 0.12 * s], [0.055 * s, 0.2 * s], [0.018 * s, 0.25 * s], [0.012 * s, 0.3 * s]], ceramic({ roughness: 0.3 }), x, y, z, 24));
  g.add(lathe([[0.13 * s, 0], [0.1 * s, 0.18 * s]], glowMat('#f6ecd9', '#ffdca0', 0.4), x, y + 0.26 * s, z, 28));
}

function plate(g, r, x, y, z) {
  g.add(lathe([[0, 0], [r * 0.6, 0], [r * 0.72, 0.008], [r, 0.02]], ceramic({ side: THREE.DoubleSide }), x, y, z, 24));
}

// --- Procedural Canvas PBR Floor Textures (zero external images, 100% offline!) ---
const FLOOR_TEX = {
  wood: { sx: 1.8, sy: 0.36, base: '#d6b58a', rough: 0.56 },
  walnut: { sx: 1.8, sy: 0.36, base: '#9a6f4b', rough: 0.52 },
  tile800: { sx: 0.8, sy: 0.8, base: '#ebe6dd', grout: '#cfc6b7', rough: 0.30 },
  tile600: { sx: 0.6, sy: 0.6, base: '#dfe3e0', grout: '#bfc6c1', rough: 0.35 },
  tile400: { sx: 0.4, sy: 0.4, base: '#d9dcd6', grout: '#b4bab2', rough: 0.55 },
  antislip: { sx: 0.35, sy: 0.35, base: '#d3d8d4', grout: '#aab2ac', rough: 0.78 },
  screed: { sx: 1.4, sy: 1.4, base: '#a9a9a6', rough: 0.95 },
  'wall300×600': { sx: 0.6, sy: 0.3, base: '#eceeea', grout: '#c4c9c4', rough: 0.24 },
  'wall400×800': { sx: 0.8, sy: 0.4, base: '#e8e6df', grout: '#c5c1b6', rough: 0.24 },
  'wall600×1200': { sx: 1.2, sy: 0.6, base: '#e4e2dd', grout: '#c3bfb8', rough: 0.2 },
  panel: { sx: 0.6, sy: 2.4, base: '#b98d62', grout: '#7d5c3d', rough: 0.5 },
  marble: { sx: 1.2, sy: 1.2, base: '#f2efe9', grout: '#d9d2c4', rough: 0.20 },
  terrazzo: { sx: 0.5, sy: 0.5, base: '#e4ddd1', rough: 0.42 },
  carpet: { sx: 0.3, sy: 0.3, base: '#c6bfd2', rough: 0.96 },
};

const USUAL_FLOORS = { bathroom: 'antislip', kitchen: 'tile600', balcony: 'terrazzo' };

function usualFloorKind(roomName) {
  const kind = HomeRules.roomKind(roomName);
  return USUAL_FLOORS[kind] || (HomeRules.inGroup(kind, 'public') ? 'tile800' : 'wood');
}

/** The floor somebody chose in the step of walls and floors; without a choice the usual one of that room. */
export function chosenFloorKind(floor, roomName) {
  if (!floor) return usualFloorKind(roomName);
  if (floor.mat === 'wood') return 'wood';
  if (floor.mat === 'none') return 'screed';
  return { '800×800': 'tile800', '600×600': 'tile600', '400×400': 'tile400', '300×300': 'antislip' }[floor.size] || 'tile800';
}

export function getFloorMaterial(kind, renderer) {
  const k = kind in FLOOR_TEX ? kind : 'tile800';
  if (floorMatCache.has(k)) return floorMatCache.get(k);
  const s = FLOOR_TEX[k];
  const R = rng(k.length * 977 + 13);
  const cv = document.createElement('canvas');
  const isWood = k === 'wood' || k === 'walnut';
  cv.width = isWood ? 1024 : 512;
  cv.height = isWood ? 205 : 512;
  const g = cv.getContext('2d');
  const W = cv.width, Hh = cv.height;
  g.fillStyle = s.base;
  g.fillRect(0, 0, W, Hh);

  if (isWood) {
    const rowH = Hh / 2;
    const joints = [[W * 2 / 3], [W / 3]];
    for (let r = 0; r < 2; r++) {
      let x0 = 0;
      for (const x1 of [...joints[r], W]) {
        g.fillStyle = rgbK(s.base, 0.9 + R() * 0.2);
        g.fillRect(x0, r * rowH, x1 - x0, rowH);
        g.strokeStyle = rgbK(s.base, 0.8);
        g.globalAlpha = 0.34;
        g.lineWidth = 1.2;
        for (let m = 0; m < 7; m++) {
          const y = r * rowH + 6 + R() * (rowH - 12);
          g.beginPath();
          g.moveTo(x0, y);
          for (let x = x0; x <= x1; x += 40) g.lineTo(x, y + Math.sin(x * 0.02 + m) * 2.5);
          g.stroke();
        }
        g.globalAlpha = 1;
        g.fillStyle = rgbK(s.base, 0.62);
        g.fillRect(x1 - 1.5, r * rowH, 3, rowH);
        x0 = x1;
      }
      g.fillStyle = rgbK(s.base, 0.62);
      g.fillRect(0, r * rowH, W, 2.5);
    }
  } else if (k === 'marble') {
    g.strokeStyle = 'rgba(160,150,135,.35)';
    for (let m = 0; m < 6; m++) {
      g.lineWidth = 1 + R() * 3;
      g.beginPath();
      g.moveTo(R() * W, 0);
      g.bezierCurveTo(R() * W, R() * Hh, R() * W, R() * Hh, R() * W, Hh);
      g.stroke();
    }
  } else if (k === 'terrazzo') {
    const cs = ['#b9a58c', '#8fa3a0', '#c9b7a2', '#a88f76', '#7e8a86'];
    for (let m = 0; m < 150; m++) {
      g.fillStyle = cs[m % 5];
      g.beginPath();
      g.arc(R() * W, R() * Hh, 2 + R() * 7, 0, Math.PI * 2);
      g.fill();
    }
  } else {
    for (let m = 0; m < 1200; m++) {
      g.fillStyle = `rgba(0,0,0,${R() * 0.035})`;
      g.fillRect(R() * W, R() * Hh, 2, 2);
    }
  }
  if (s.grout) {
    g.fillStyle = s.grout;
    g.fillRect(0, 0, W, 3);
    g.fillRect(0, 0, 3, Hh);
  }
  const tex = new THREE.CanvasTexture(cv);
  tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
  tex.repeat.set(1 / s.sx, 1 / s.sy);
  tex.colorSpace = THREE.SRGBColorSpace;
  if (renderer?.capabilities) tex.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  const material = new THREE.MeshStandardMaterial({ map: tex, roughness: s.rough, side: THREE.DoubleSide });
  floorMatCache.set(k, material);
  return material;
}

// --- Procedural Furniture Builders (local Y-up, back faces -Z, front faces +Z) ---
function buildChairLocal(w, d, c = '#8b9d8c') {
  const g = new THREE.Group();
  const bz = -d / 2, lw = woodM('#6b543f'), fab = fabric(c), sy = 0.44;
  [[-1, 1], [1, 1]].forEach(([s]) => g.add(rod([s * (w / 2 - 0.04), 0, d / 2 - 0.05], [s * (w / 2 - 0.05), sy, d / 2 - 0.07], 0.012, lw, 0.018)));
  [-1, 1].forEach(s => g.add(rod([s * (w / 2 - 0.04), 0, bz + 0.03], [s * (w / 2 - 0.05), 0.86, bz + 0.07], 0.012, lw, 0.018)));
  g.add(box(w - 0.06, 0.04, d - 0.1, lw, 0, sy - 0.03, 0), rbox(w - 0.04, 0.05, d - 0.08, fab, 0, sy, 0.005, 0.02));
  g.add(rot(rbox(w - 0.08, 0.15, 0.025, lw, 0, 0.66, bz + 0.065, 0.01), -0.12));
  return g;
}

function buildNightstandLocal(w, d, c = '#c9b39a') {
  const g = new THREE.Group(), wm = woodM(c);
  legs(g, w, d, 0.1, woodM('#5a4a3b'), 0.04, 0.014);
  g.add(rbox(w, 0.4, d - 0.02, wm, 0, 0.1, -0.01, 0.012));
  fronts(g, -w / 2 + 0.02, 0.12, w - 0.04, 0.36, d / 2 - 0.02, 1, 2, wm, 'bar');
  tableLamp(g, -w * 0.12, 0.5, -d * 0.12, 0.9);
  return g;
}

function buildFurnitureYUp(type, w, d, heightM, tall, label, seed, piece = '') {
  const g = new THREE.Group();
  const bz = -d / 2;
  const R = rng(seed || 101);

  switch (type) {
    case 'bed':
    case 'bed set': {
      const isSet = type === 'bed set' && w >= 2.2;
      const bedW = isSet ? Math.max(1.5, w - 1.0) : w;
      const c = '#9aa8b4', fr = woodM('#8d7258'), fab = fabric(c);
      const fh = 0.3, mt = 0.22, top = fh + mt;
      const n = Math.max(3, Math.round(bedW / 0.28)), sw = (bedW - 0.04) / n;
      g.add(box(bedW - 0.12, 0.06, d - 0.14, '#4a3e33', 0, 0, 0.03), rbox(bedW, fh - 0.06, d - 0.08, fr, 0, 0.06, 0.04, 0.015));
      g.add(rbox(bedW, 1.08, 0.06, fr, 0, 0, bz + 0.03, 0.012));
      for (let i = 0; i < n; i++) {
        g.add(rbox(sw - 0.006, 0.62, 0.06, fabric(darker(c, 0.82)), -bedW / 2 + 0.02 + sw * (i + 0.5), 0.42, bz + 0.08, 0.022));
      }
      const md = d - 0.13, dd = md * 0.66, dz = d / 2 - 0.015 - dd / 2;
      g.add(rbox(bedW - 0.06, mt, md, '#f6f3ee', 0, fh, bz + 0.11 + md / 2, 0.055));
      g.add(
        rbox(bedW + 0.02, 0.26, dd, fab, 0, top - 0.19, dz, 0.035),
        rbox(bedW + 0.024, 0.06, 0.22, fabric('#fbfaf7'), 0, top + 0.025, dz - dd / 2 + 0.11, 0.022)
      );
      g.add(rbox(bedW + 0.04, 0.275, 0.4, fabric(darker(c, 0.65)), 0, top - 0.2, d / 2 - 0.34, 0.025));
      const np = bedW >= 1.3 ? 2 : 1, pw = (bedW - 0.16 - (np - 1) * 0.06) / np;
      for (let i = 0; i < np; i++) {
        const x = -bedW / 2 + 0.08 + pw / 2 + i * (pw + 0.06);
        g.add(
          rot(rbox(pw, 0.14, 0.4, fabric('#ffffff'), x, top - 0.01, bz + 0.33, 0.05), -0.26),
          rot(rbox(pw * 0.62, 0.28, 0.09, fabric(i ? '#efe7da' : darker(c, 0.72)), x, top, bz + 0.52, 0.035), -0.28)
        );
      }
      if (isSet) {
        const nsW = Math.min(0.46, (w - bedW) * 0.45);
        [-1, 1].forEach(s => {
          const ns = buildNightstandLocal(nsW, 0.42);
          ns.position.set(s * (bedW / 2 + nsW / 2 + 0.03), 0, bz + 0.22);
          g.add(ns);
        });
      }
      break;
    }
    case 'lounge set': {
      const lw = woodM('#6b543f');
      if (d > 1.4 && w > d) {                                   // tea table with stools around it
        const tw = w - 1.0, td = d - 1.05;
        g.add(rbox(tw, 0.05, td, woodM('#8a6d50'), 0, 0.66, 0, 0.012), box(tw - 0.3, 0.62, td * 0.5, lw, 0, 0.04, 0));
        g.add(rbox(tw * 0.42, 0.03, td * 0.42, woodM('#3a3027'), -tw * 0.22, 0.71, 0, 0.008));
        const stool = (x, z) => g.add(cyl(0.19, 0.17, 0.42, fabric('#b8aa98'), x, 0, z, 24));
        [-1, 1].forEach(s => { stool(s * (w / 2 - 0.22), 0); [-1, 1].forEach(k => stool(k * tw * 0.25, s * (d / 2 - 0.22))); });
        break;
      }
      const s0 = Math.min(0.72, w * 0.36, d + 0.12);
      [-1, 1].forEach(s => {                                    // two easy chairs turned to each other, a round table between
        const ch = buildFurnitureYUp('armchair', s0, Math.min(s0, d), 0.78, false, '', seed + s);
        ch.position.set(s * (w / 2 - s0 / 2), 0, 0);
        ch.rotation.y = -s * 0.35;
        g.add(ch);
      });
      g.add(cyl(0.22, 0.22, 0.025, woodM('#9e866d'), 0, 0.46, 0, 32), cyl(0.02, 0.02, 0.46, blackMetal(), 0, 0, 0, 12), cyl(0.15, 0.16, 0.015, blackMetal(), 0, 0, 0, 24));
      vase(g, 0, 0.485, 0, 0.045, 0.14, '#e9e2d6', R);
      break;
    }
    case 'sofa':
    case 'armchair': {
      const c = '#c9bfb2', fab = fabric(c), dk = fabric(darker(c, 0.88));
      const a = Math.min(0.18, w * 0.14);
      const n = type === 'armchair' ? 1 : (w > 2.2 ? 3 : 2);
      const cw = (w - 2 * a) / n, bd = Math.min(0.2, d * 0.24), lh = 0.12, sd = d - bd - 0.02;
      legs(g, w, d, lh, woodM('#3a3027'), 0.07, 0.018);
      g.add(rbox(w, 0.16, d, dk, 0, lh, 0, 0.028), rbox(w, 0.72, bd, dk, 0, lh, bz + bd / 2, 0.045));
      [-1, 1].forEach(s => g.add(rbox(a, 0.48, d, dk, s * (w / 2 - a / 2), lh, 0, 0.05)));
      for (let i = 0; i < n; i++) {
        const x = -w / 2 + a + cw / 2 + i * cw;
        g.add(
          rbox(cw - 0.012, 0.15, sd, fab, x, lh + 0.16, bz + bd + sd / 2, 0.045),
          rot(rbox(cw - 0.03, 0.42, 0.15, fab, x, lh + 0.3, bz + bd + 0.08, 0.055), -0.16)
        );
      }
      if (n > 1) {
        [-1, 1].forEach(s => g.add(rot(rbox(0.4, 0.4, 0.11, fabric(s < 0 ? '#ece5d8' : '#8da095'), s * (w / 2 - a - 0.25), lh + 0.32, bz + bd + 0.22, 0.045), -0.3, s * -0.25)));
      }
      break;
    }
    case 'sofa (L / with table)': {
      const corner = /^转角沙发组_\d+x\d+_([LR])$/.exec(piece);
      if (corner) {                                             // the group as drawn: corner sofa, round tables, rug
        const deep = Math.min(1.65, d - 0.2), sofa = buildFurnitureYUp(type, w, deep, heightM, false, '', seed);
        const side = corner[1] === 'R' ? -1 : 1, tx = side * 0.505, tz = d / 2 - 0.4;
        sofa.position.z = bz + deep / 2;
        sofa.scale.x = side;
        g.add(box(w - 1.0, 0.008, d - 0.7, fabric('#d9d0c2'), side * 0.46, 0, 0.3), sofa);
        g.add(cyl(0.38, 0.38, 0.03, mat('#e8e2d8', { roughness: 0.32 }), tx, 0.36, tz, 40), cyl(0.05, 0.05, 0.36, blackMetal(), tx, 0, tz, 16));
        g.add(cyl(0.21, 0.21, 0.025, woodM('#6b543f'), tx - side * 0.48, 0.45, tz - 0.1, 32), cyl(0.03, 0.03, 0.45, blackMetal(), tx - side * 0.48, 0, tz - 0.1, 12));
        break;
      }
      const c = '#c9bfb2', k = Math.min(0.95, d * 0.56, w * 0.4), b = 0.2;
      const fab = fabric(c), dk = fabric(darker(c, 0.88)), lh = 0.1, sw = (w - b - 0.2) / 2;
      [[-w / 2 + 0.07, bz + 0.07], [w / 2 - 0.07, bz + 0.07], [w / 2 - 0.07, bz + k - 0.07], [-w / 2 + 0.07, d / 2 - 0.07], [-w / 2 + k - 0.07, d / 2 - 0.07]]
        .forEach(([x, z]) => g.add(rod([x, 0, z], [x, lh, z], 0.012, woodM('#3a3027'), 0.018)));
      g.add(rbox(w, 0.18, k, dk, 0, lh, bz + k / 2, 0.028), rbox(k, 0.18, d - k + 0.02, dk, -w / 2 + k / 2, lh, bz + k + (d - k) / 2 - 0.01, 0.028));
      g.add(rbox(w, 0.72, b, dk, 0, lh, bz + b / 2, 0.045), rbox(b, 0.72, d, dk, -w / 2 + b / 2, lh, 0, 0.045), rbox(0.2, 0.48, k, dk, w / 2 - 0.1, lh, bz + k / 2, 0.05));
      for (let i = 0; i < 2; i++) {
        const x = -w / 2 + b + sw / 2 + i * sw;
        g.add(rbox(sw - 0.012, 0.15, k - b - 0.02, fab, x, lh + 0.18, bz + b + (k - b) / 2, 0.045), rot(rbox(sw - 0.04, 0.42, 0.15, fab, x, lh + 0.3, bz + b + 0.07, 0.055), -0.16));
      }
      g.add(rbox(k - b - 0.02, 0.15, d - k - 0.06, fab, -w / 2 + b + (k - b) / 2, lh + 0.18, bz + k + (d - k) / 2, 0.045));
      g.add(rot(rbox(0.4, 0.4, 0.11, fabric('#ece5d8'), -w / 2 + b + 0.3, lh + 0.34, bz + b + 0.24, 0.045), -0.35, 0.6));
      break;
    }
    case 'nightstand':
      g.add(buildNightstandLocal(w, d));
      break;
    case 'wardrobe': {
      const c = '#e5ded3', cm = mat(c, { roughness: 0.52 }), fz = d / 2 - 0.02;
      const h = tall ? Math.min(2.4, heightM || 2.35) : 2.2;
      const n = Math.max(1, Math.round(w / 0.52));
      g.add(box(w - 0.02, 0.08, d - 0.06, '#4a4641', 0, 0, -0.03), box(w, h - 0.08, d - 0.02, cm, 0, 0.08, -0.01));
      fronts(g, -w / 2, 0.08, w, h - 0.1, fz, n, 1, cm, 'bar', 1.05);
      g.add(box(w, 0.02, d - 0.02, darker(c, 0.9), 0, h - 0.02, -0.01));
      break;
    }
    case 'shoe cabinet': {
      const c = '#e3dacd', cm = mat(c, { roughness: 0.52 }), fz = d / 2 - 0.02;
      const h = tall ? Math.min(2.35, heightM || 2.3) : 1.05;
      const y0 = 0.16, n = Math.max(1, Math.round(w / 0.48));
      g.add(box(w - 0.04, 0.012, 0.03, glowMat('#fff7e6', '#ffe9c4', 0.85), 0, y0 - 0.01, fz - 0.06));
      if (tall) {
        // Entryway shoe cabinet with middle recessed open counter + warm strip light!
        g.add(box(w, 0.86 - y0, d - 0.02, cm, 0, y0, -0.01));
        fronts(g, -w / 2, y0, w, 0.86 - y0, fz, n, 1, cm, 'edge');
        g.add(rbox(w + 0.01, 0.028, d, woodM('#9e7c5a'), 0, 0.86, 0, 0.006));
        g.add(box(w, 0.44, 0.02, woodM('#b89572'), 0, 0.888, bz + 0.01));
        g.add(box(w, h - 1.32, d - 0.02, cm, 0, 1.32, -0.01));
        fronts(g, -w / 2, 1.32, w, h - 1.34, fz, n, 1, cm, 'edge');
        g.add(box(w - 0.04, 0.01, 0.02, glowMat('#fff7e6', '#ffe9c4', 0.85), 0, 1.31, fz - 0.05));
        vase(g, w * 0.28, 0.89, 0, 0.045, 0.18, '#d8cfc2', R);
      } else {
        g.add(box(w, h - y0, d - 0.02, cm, 0, y0, -0.01));
        fronts(g, -w / 2, y0, w, h - y0, fz, n, 1, cm, 'edge');
        g.add(rbox(w + 0.01, 0.025, d, woodM(darker(c, 0.78)), 0, h, 0, 0.006));
        vase(g, w * 0.28, h + 0.025, -0.03, 0.05, 0.2, '#d8cfc2', R);
      }
      break;
    }
    case 'cabinet': {
      const c = '#dcd3c5', cm = mat(c, { roughness: 0.52 }), fz = d / 2 - 0.02;
      const h = 0.86, n = Math.max(1, Math.round(w / 0.5));
      legs(g, w, d, 0.1, woodM('#3a3027'), 0.05, 0.016);
      g.add(box(w, h - 0.13, d - 0.02, cm, 0, 0.1, -0.01));
      fronts(g, -w / 2, 0.62, w, 0.2, fz, n, 1, cm, 'bar');
      fronts(g, -w / 2, 0.1, w, 0.52, fz, n, 1, cm, 'bar', 0.52);
      g.add(rbox(w + 0.02, 0.03, d + 0.01, woodM(darker(c, 0.78)), 0, h - 0.03, 0, 0.008));
      vase(g, w * 0.28, h, 0, 0.06, 0.22, '#e9e2d6', R);
      if (tall) {
        const upH = Math.max(0.6, (heightM || 2.3) - 1.38);
        g.add(box(w, upH, d - 0.04, cm, 0, 1.38, -0.02));
        fronts(g, -w / 2, 1.38, w, upH, fz - 0.02, n, 1, cm, 'edge');
        g.add(box(w - 0.04, 0.01, 0.02, glowMat('#fff7e6', '#ffe9c4', 0.85), 0, 1.37, fz - 0.06));
      }
      break;
    }
    case 'bookcase': {
      const c = '#b89470', h = Math.min(2.1, heightM || 1.9), t = 0.022, ns = 5, wm = woodM(c), sh0 = (h - 0.06 - t) / ns;
      const cols = ['#b88a6a', '#6f8f8a', '#d9c08c', '#9aa58c', '#a8675e', '#e6dccd', '#7d8ea3', '#c9bfae'];
      g.add(box(w, h, 0.012, woodM(darker(c, 0.85)), 0, 0, bz + 0.006), box(t, h, d, wm, -w / 2 + t / 2), box(t, h, d, wm, w / 2 - t / 2), box(w - 2 * t, 0.06, d - 0.03, wm, 0, 0, 0));
      for (let s = 0; s <= ns; s++) {
        const y = s < ns ? 0.06 + s * sh0 : h - t;
        g.add(box(w - 2 * t, t, d - 0.012, wm, 0, y, 0.006));
        if (s === ns) break;
        const yb = y + t, end = w / 2 - t - 0.02;
        let x = -w / 2 + t + 0.02;
        while (x < end - 0.04) {
          if (R() < 0.14) { x += 0.05; continue; }
          const bw = 0.022 + R() * 0.03, bh = Math.min(sh0 - t - 0.03, 0.17 + R() * 0.12), bd = d * 0.72;
          if (x + bw > end) break;
          g.add(box(bw, bh, bd, mat(cols[Math.floor(R() * cols.length)], { roughness: 0.75 }), x + bw / 2, yb, d / 2 - 0.02 - bd / 2));
          x += bw + 0.004;
        }
      }
      break;
    }
    case 'desk':
    case 'desk set': {
      const c = '#c5a27d', tm = woodM(c), bm = blackMetal();
      const dd = Math.min(d, 0.65);
      const dzOff = type === 'desk set' ? -(d - dd) / 2 : 0;
      const dg = new THREE.Group();
      dg.position.z = dzOff;
      dg.add(rbox(w, 0.026, dd, tm, 0, 0.72, 0, 0.006));
      [-1, 1].forEach(s => {
        const x = s * (w / 2 - 0.06);
        dg.add(box(0.03, 0.72, 0.03, bm, x, 0, dd / 2 - 0.06), box(0.03, 0.72, 0.03, bm, x, 0, -dd / 2 + 0.06), box(0.03, 0.03, dd - 0.1, bm, x, 0, 0), box(0.03, 0.03, dd - 0.1, bm, x, 0.69, 0));
      });
      dg.add(box(0.4, 0.09, dd - 0.12, tm, w / 2 - 0.32, 0.63, 0));
      pull(dg, 0.16, false, w / 2 - 0.32, 0.675, dd / 2 - 0.06);
      const my = 0.746, mz = -dd / 2 + 0.15;
      dg.add(rbox(0.22, 0.012, 0.16, bm, 0, my, mz, 0.004), rod([0, my, mz - 0.02], [0, my + 0.2, mz - 0.03], 0.012, bm));
      dg.add(rbox(0.6, 0.36, 0.02, '#1d1d1f', 0, my + 0.12, mz - 0.04, 0.006), box(0.58, 0.32, 0.002, screenMat('#27405c'), 0, my + 0.15, mz - 0.029));
      dg.add(rbox(0.4, 0.014, 0.12, '#e8e8ea', 0, my, 0.06, 0.004));
      g.add(dg);
      const ch = buildChairLocal(0.48, 0.48, '#6e7e8c');
      ch.rotation.y = Math.PI;
      ch.position.set(0, 0, dzOff + dd / 2 + 0.26);
      g.add(ch);
      break;
    }
    case 'coffee table': {
      const c = '#e8e2d8', tm = mat(c, { roughness: 0.32 }), lw = woodM('#3a3027');
      [[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(([a, b]) => g.add(rod([a * (w / 2 - 0.05), 0, b * (d / 2 - 0.05)], [a * (w / 2 - 0.07), 0.365, b * (d / 2 - 0.07)], 0.012, lw, 0.02)));
      g.add(rbox(w, 0.035, d, tm, 0, 0.365, 0, 0.012), rbox(w - 0.12, 0.02, d - 0.12, woodM('#9e866d'), 0, 0.12, 0, 0.006));
      g.add(rbox(0.36, 0.015, 0.22, woodM('#6b543f'), -w * 0.2, 0.4, 0, 0.006), box(0.2, 0.025, 0.15, '#e6dccd', -w * 0.22, 0.415, 0));
      vase(g, w * 0.22, 0.4, -0.04, 0.05, 0.17, '#e9e2d6', R);
      break;
    }
    case 'tv cabinet': {
      const c = '#dcd4c8', sm = mat(c, { roughness: 0.48 }), n = Math.max(2, Math.round(w / 0.6));
      legs(g, w, d, 0.1, blackMetal(), 0.08, 0.012);
      g.add(rbox(w, 0.38, d - 0.02, sm, 0, 0.1, -0.01, 0.01));
      fronts(g, -w / 2 + 0.005, 0.105, w - 0.01, 0.37, d / 2 - 0.02, n, 1, sm, 'edge');
      const tvW = Math.min(1.5, Math.max(1.05, w * 0.72)), tvH = tvW * 0.5625;
      g.add(rbox(tvW, tvH, 0.026, mat('#18181a', { roughness: 0.4, metalness: 0.3 }), 0, 0.88, bz + 0.03, 0.004), box(tvW - 0.02, tvH - 0.024, 0.002, screenMat(), 0, 0.892, bz + 0.044));
      g.add(rbox(Math.min(0.86, w * 0.45), 0.055, 0.085, '#2a2a2c', 0, 0.48, -0.02, 0.018));
      vase(g, w / 2 - 0.22, 0.48, 0, 0.055, 0.22, '#d8cfc2', R);
      break;
    }
    case 'dining set': {
      const seats = Number(/_(\d)人/.exec(piece)?.[1] || 0), bench = /^卡座/.test(piece);
      if (bench) {                                              // upholstered bench along the wall, the table in front of it
        g.add(rbox(w, 0.42, 0.45, woodM('#b89f82'), 0, 0, bz + 0.225, 0.01), rbox(w - 0.02, 0.09, 0.44, fabric('#c9bfb2'), 0, 0.42, bz + 0.23, 0.03), rbox(w - 0.02, 0.5, 0.1, fabric('#b9ad9d'), 0, 0.46, bz + 0.05, 0.03));
        const set = buildFurnitureYUp(type, w - 0.08, d - 0.08, heightM, false, '', seed, `餐桌椅_1x1_${seats || 4}人·单侧`);
        set.position.z = 0.04;
        g.add(set);
        break;
      }
      const c = '#d6c3a8', tw = seats ? w : Math.max(1.0, w - 0.16), td = seats ? d - 0.7 : Math.max(0.75, d * 0.58);
      const tm = mat(c, { roughness: 0.38 }), lw = woodM(darker(c, 0.55)), top = 0.75;
      [[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(([a, b]) => g.add(rod([a * (tw / 2 - 0.08), 0, b * (td / 2 - 0.08)], [a * (tw / 2 - 0.1), 0.715, b * (td / 2 - 0.1)], 0.016, lw, 0.026)));
      g.add(rbox(tw, 0.035, td, tm, 0, 0.715, 0, 0.012), box(tw - 0.22, 0.07, td - 0.22, lw, 0, 0.645));
      g.add(box(tw * 0.68, 0.003, 0.3, fabric('#b9a58c'), 0, top, 0));
      const ns = seats ? Math.max(1, seats >> 1) : Math.max(2, Math.round(tw / 0.68)), one = /单侧$/.test(piece);
      for (let i = 0; i < ns; i++) {
        const cx = -tw / 2 + (tw / ns) * (i + 0.5);
        [-1, 1].forEach(s => {
          plate(g, 0.11, cx, top + 0.003, s * (td / 2 - 0.16));
          if (one && s < 0) return;                             // the bench stands on this side
          const ch = buildChairLocal(0.45, 0.45, '#9ea89e');
          ch.position.set(cx, 0, s * (td / 2 + 0.16));
          if (s > 0) ch.rotation.y = Math.PI;
          g.add(ch);
        });
      }
      vase(g, 0, top + 0.003, 0, 0.055, 0.18, '#e9e2d6', R);
      break;
    }
    case 'counter': {
      const c = '#ebe6dd', cm = mat(c, { roughness: 0.45 }), stone = mat('#dcd7cf', { roughness: 0.22 });
      const n = Math.max(1, Math.round(w / 0.6)), fz = d / 2 - 0.04;
      g.add(box(w - 0.01, 0.1, d - 0.1, '#4a4641', 0, 0, -0.05), box(w, 0.72, d - 0.04, cm, 0, 0.1, -0.02));
      fronts(g, -w / 2, 0.64, w, 0.18, fz, n, 1, cm, 'bar');
      fronts(g, -w / 2, 0.1, w, 0.54, fz, n, 1, cm, 'bar', 0.56);
      g.add(rbox(w + 0.01, 0.04, d, stone, 0, 0.82, 0, 0.004), box(w, 0.62, 0.01, mat('#efece6', { roughness: 0.3 }), 0, 0.86, bz + 0.005));
      // Overhead wall cabinets + under-cabinet LED strip
      g.add(box(w, 0.68, 0.33, cm, 0, 1.48, bz + 0.165));
      fronts(g, -w / 2, 1.48, w, 0.68, bz + 0.33, n, 1, cm, 'bar', 1.56);
      g.add(box(w - 0.04, 0.01, 0.02, glowMat('#fff7e6', '#ffe9c4', 0.8), 0, 1.47, bz + 0.29));
      break;
    }
    case 'stove': {
      const sm = mat('#b9bec3', { metalness: 0.8, roughness: 0.3 });
      g.add(rbox(w, 0.014, d, mat('#101114', { roughness: 0.08, metalness: 0.3 }), 0, 0.862, 0, 0.004));
      [[-w / 4, 0], [w / 4, 0]].forEach(([x, z]) => {
        g.add(cyl(0.085, 0.09, 0.008, '#2b2b2b', x, 0.876, z, 24), cyl(0.045, 0.05, 0.014, mat('#6b5a45', { metalness: 0.7, roughness: 0.35 }), x, 0.876, z, 20));
        g.add(cyl(0.02, 0.022, 0.018, '#222', x, 0.876, d / 2 - 0.04, 16));
      });
      // Range hood overhead
      g.add(rbox(w, 0.06, 0.46, sm, 0, 1.55, bz + 0.23, 0.01), box(0.3, 0.68, 0.24, sm, 0, 1.61, bz + 0.12));
      g.add(rot(box(w - 0.02, 0.28, 0.008, mat('#15181b', { roughness: 0.06, metalness: 0.5 }), 0, 1.58, bz + 0.36), -0.9));
      break;
    }
    case 'sink': {
      const st = mat('#c7ccd1', { metalness: 0.85, roughness: 0.28 }), inner = mat('#9aa1a8', { metalness: 0.8, roughness: 0.35 });
      const two = w >= 0.72, bw = two ? w * 0.42 : w * 0.7, bd = d * 0.66;
      g.add(box(w, 0.01, d, st, 0, 0.862, 0));
      (two ? [-w * 0.23, w * 0.23] : [0]).forEach(x => g.add(shell(bw, bd, 0.02, 0.015, 0.035, st, x, 0.862, 0.03), box(bw - 0.03, 0.002, bd - 0.03, inner, x, 0.87, 0.03), cyl(0.028, 0.028, 0.003, chrome(), x, 0.872, 0.03, 16)));
      const fx = two ? 0 : w * 0.28, cm = chrome();
      g.add(cyl(0.022, 0.026, 0.03, cm, fx, 0.87, bz + 0.06, 16), tube([[fx, 0.9, bz + 0.06], [fx, 1.12, bz + 0.06], [fx, 1.17, bz + 0.1], [fx, 1.14, bz + 0.18], [fx, 1.08, bz + 0.2]], 0.011, cm));
      break;
    }
    case 'fridge': {
      const c = '#cfd5db', fm = mat(c, { metalness: 0.45, roughness: 0.28 }), h = 1.82, fz = d / 2 - 0.05;
      g.add(box(w - 0.02, 0.06, d - 0.06, '#2a2c2e', 0, 0, -0.03), rbox(w, h - 0.06, d - 0.05, fm, 0, 0.06, -0.025, 0.02));
      if (w > 0.82) {
        [-1, 1].forEach(s => { g.add(rbox(w / 2 - 0.004, h - 0.08, 0.04, fm, s * w / 4, 0.07, fz + 0.023, 0.01)); pull(g, 0.78, true, s * 0.035, 1.05, fz + 0.043); });
      } else {
        g.add(rbox(w - 0.006, 1.06, 0.04, fm, 0, 0.72, fz + 0.023, 0.01), rbox(w - 0.006, 0.64, 0.04, fm, 0, 0.07, fz + 0.023, 0.01));
        pull(g, 0.48, true, -w / 2 + 0.06, 1.05, fz + 0.043);
        pull(g, w * 0.5, false, 0, 0.64, fz + 0.043);
      }
      break;
    }
    case 'toilet': {
      if (/蹲便/.test(piece)) {                                 // squat pan set in the floor, a concealed cistern behind it
        const cer = ceramic(), top = bz + (d - 0.6), dark = mat('#cfd6da', { roughness: 0.25 });
        g.add(rbox(w, 0.86, d - 0.6, mat('#e7e2d9', { roughness: 0.5 }), 0, 0, bz + (d - 0.6) / 2, 0.006), box(0.15, 0.03, 0.006, chrome(), 0, 0.68, top + 0.003));
        g.add(rbox(w, 0.025, 0.6, cer, 0, 0, top + 0.3, 0.02), rbox(0.2, 0.004, 0.44, dark, 0, 0.025, top + 0.3, 0.06), cyl(0.045, 0.045, 0.003, '#59636a', 0, 0.03, top + 0.44, 20));
        for (let k = 0; k < 5; k++) [-1, 1].forEach(s => g.add(box(0.09, 0.006, 0.018, dark, s * (w / 2 - 0.08), 0.025, top + 0.2 + k * 0.05)));
        break;
      }
      const cer = ceramic(), Rb = w * 0.45, zc = bz + d * 0.62, kz = (d * 0.37) / Rb, cm = chrome();
      g.add(rbox(w * 0.88, 0.4, d * 0.24, cer, 0, 0.36, bz + d * 0.12, 0.035), rbox(w * 0.92, 0.03, d * 0.27, cer, 0, 0.76, bz + d * 0.135, 0.012), cyl(0.022, 0.022, 0.006, cm, 0, 0.79, bz + d * 0.135, 16));
      const ped = lathe([[0, 0], [Rb * 0.62, 0], [Rb * 0.66, 0.02], [Rb * 0.56, 0.12], [Rb * 0.62, 0.22], [Rb * 0.92, 0.33], [Rb, 0.37]], cer, 0, 0, zc, 28);
      const seat = cyl(Rb * 1.01, Rb * 1.01, 0.022, mat('#f4f4f2', { roughness: 0.2 }), 0, 0.37, zc, 28);
      const lid = cyl(Rb * 0.97, Rb * 0.99, 0.02, mat('#f4f4f2', { roughness: 0.2 }), 0, 0.392, zc, 28);
      ped.scale.z = seat.scale.z = lid.scale.z = kz;
      g.add(ped, seat, lid);
      break;
    }
    case 'basin': {
      const c = '#cfc6b8', vm = mat(c, { roughness: 0.48 }), stone = mat('#fafafa', { roughness: 0.18 });
      const nb = w >= (/^一体盆/.test(piece) ? 1.5 : 1.1) ? 2 : 1, cd = d - 0.04, cm = chrome();
      g.add(rbox(w, 0.45, cd, vm, 0, 0.33, bz + cd / 2, 0.008));
      fronts(g, -w / 2 + 0.005, 0.335, w - 0.01, 0.44, d / 2 - 0.04, nb, 2, vm, 'edge');
      g.add(rbox(w, 0.03, d, stone, 0, 0.78, 0, 0.006));
      const rb = Math.min(0.19, (w / nb) * 0.36);
      for (let i = 0; i < nb; i++) {
        const x = nb === 1 ? 0 : (i ? w / 4 : -w / 4);
        g.add(lathe([[0, 0], [rb * 0.55, 0], [rb * 0.85, 0.03], [rb, 0.1], [rb * 0.97, 0.12]], ceramic({ side: THREE.DoubleSide }), x, 0.81, 0.03, 28));
        g.add(cyl(0.02, 0.022, 0.02, cm, x, 0.81, bz + 0.06, 14), tube([[x, 0.83, bz + 0.06], [x, 1.03, bz + 0.06], [x, 1.07, bz + 0.11], [x, 1.03, bz + 0.15]], 0.01, cm));
      }
      if (/洗衣池/.test(piece)) break;                                   // a laundry sink has no mirror
      const mw = Math.min(w * 0.9, nb * 0.7);
      g.add(rbox(mw + 0.02, 0.8, 0.02, glowMat('#fff7e6', '#ffe9c4', 0.85), 0, 1.15, bz + 0.01, 0.01), box(mw, 0.78, 0.01, mirrorMat(), 0, 1.16, bz + 0.025));
      break;
    }
    case 'shower': {
      if (!/^淋浴_/.test(piece)) {                              // open floor: water bar, drain and shower set, no glass
        const code = /_([LFR]+)$/.exec(piece)?.[1] || 'FR', cm = chrome(), bar = mat('#8d8a84', { roughness: 0.35 });
        g.add(box(w, 0.006, d, mat('#d8d5cf', { roughness: 0.55 }), 0, 0, 0));
        if (code.includes('F')) g.add(rbox(w, 0.03, 0.06, bar, 0, 0, d / 2 - 0.03, 0.004));
        if (code.includes('L')) g.add(rbox(0.06, 0.03, d, bar, -w / 2 + 0.03, 0, 0, 0.004));
        if (code.includes('R')) g.add(rbox(0.06, 0.03, d, bar, w / 2 - 0.03, 0, 0, 0.004));
        const dx = code.includes('L') && !code.includes('R') ? w / 2 - 0.16 : -w / 2 + 0.16, dz = code.includes('F') ? bz + 0.16 : d / 2 - 0.16;
        g.add(box(0.12, 0.004, 0.12, mat('#9aa1a8', { metalness: 0.8, roughness: 0.3 }), dx, 0.006, dz));
        g.add(rbox(0.26, 0.06, 0.05, cm, 0, 1.0, bz + 0.03, 0.01), rod([0, 1.05, bz + 0.03], [0, 2.05, bz + 0.03], 0.011, cm));
        g.add(tube([[0, 2.05, bz + 0.03], [0, 2.12, bz + 0.08], [0, 2.13, bz + 0.34]], 0.011, cm), cyl(0.12, 0.12, 0.012, cm, 0, 2.1, bz + 0.37, 32));
        break;
      }
      const cm = chrome(), x = -w / 4, gm = glassPanelMat(), fm = frameDarkMat();
      g.add(rbox(w, 0.05, d, mat('#f4f4f2', { roughness: 0.3 }), 0, 0, 0, 0.01), box(w * 0.6, 0.003, 0.05, mat('#9aa1a8', { metalness: 0.8, roughness: 0.3 }), 0, 0.05, bz + 0.08));
      [[w, 0.01, 0, d / 2 - 0.005], [0.01, d, w / 2 - 0.005, 0]].forEach(([gw, gd, px, pz]) => {
        const p = box(gw, 1.95, gd, gm, px, 0.05, pz);
        p.castShadow = false;
        g.add(p);
      });
      g.add(box(0.02, 1.95, 0.02, fm, w / 2 - 0.01, 0.05, d / 2 - 0.01), box(0.02, 1.95, 0.03, fm, -w / 2 + 0.01, 0.05, d / 2 - 0.005), box(w, 0.015, 0.02, fm, 0, 1.985, d / 2 - 0.005), box(0.02, 0.015, d, fm, w / 2 - 0.005, 1.985, 0));
      g.add(rbox(0.14, 0.09, 0.04, cm, x, 1.0, bz + 0.02, 0.01), rod([x, 1.08, bz + 0.03], [x, 1.95, bz + 0.03], 0.012, cm));
      g.add(tube([[x, 1.95, bz + 0.03], [x, 2.02, bz + 0.06], [x, 2.03, bz + 0.22]], 0.01, cm), rbox(0.22, 0.012, 0.22, cm, x, 2.02, bz + 0.24, 0.004));
      break;
    }
    case 'bathtub': {
      const cer = ceramic(), h = 0.56, t = 0.07, cm = chrome();
      g.add(shell(w, d, h, t, 0.14, cer), box(w - 0.1, 0.12, d - 0.1, cer, 0, 0, 0), box(w - 2 * t + 0.004, 0.004, d - 2 * t + 0.004, mat('#bfe0ea', { roughness: 0.04, transparent: true, opacity: 0.6 }), 0, 0.4, 0));
      const fx = w / 2 - t / 2;
      g.add(tube([[fx, h - 0.02, 0], [fx, h + 0.1, 0], [fx - 0.06, h + 0.13, 0], [fx - 0.13, h + 0.09, 0]], 0.014, cm));
      break;
    }
    case 'washing machine': {
      const c = '#e8ecf0', bm = mat(c, { roughness: 0.35 }), R0 = Math.min(w, d) * 0.25, fz = d / 2 - 0.02;
      g.add(box(w - 0.02, 0.04, d - 0.04, '#8f969b', 0, 0, -0.02), rbox(w, 0.81, d - 0.02, bm, 0, 0.04, -0.01, 0.02));
      g.add(box(w - 0.04, 0.1, 0.006, lighter(c, 0.3), 0, 0.72, fz + 0.003), box(0.12, 0.035, 0.003, screenMat('#1f6f6a'), w * 0.14, 0.745, fz + 0.007));
      const dr = new THREE.Mesh(new THREE.CircleGeometry(R0, 32), mat('#1b1f22', { roughness: 0.6 }));
      dr.position.set(0, 0.4, fz + 0.004);
      const rg = new THREE.Mesh(new THREE.TorusGeometry(R0 + 0.02, 0.02, 12, 36), mat('#c7cfd5', { metalness: 0.7, roughness: 0.25 }));
      rg.position.set(0, 0.4, fz + 0.016);
      sh(rg);
      g.add(dr, rg);
      break;
    }
    case 'waterheater': {
      const tm = mat('#eef2f6', { roughness: 0.32 });
      g.add(rbox(0.36, 0.58, 0.18, tm, 0, 1.56, bz + 0.09, 0.02));
      g.add(box(0.11, 0.06, 0.005, screenMat('#2a7f6e'), 0, 1.78, bz + 0.182));
      [[-0.075, '#e11d48'], [0.075, '#0284c7']].forEach(([x, cc]) => {
        g.add(rod([x, 1.56, bz + 0.09], [x, 1.38, bz + 0.09], 0.012, metal()), cyl(0.018, 0.018, 0.028, cc, x, 1.46, bz + 0.09, 12));
      });
      break;
    }
    default:
      g.add(rbox(w, Math.max(0.45, heightM || 0.8), d, mat('#d9d2c7', { roughness: 0.55 }), 0, 0, 0, 0.015));
  }
  return g;
}

// Build an ATLAS Z-up detailed 3D furniture group positioned at `at_m = [cx, cy]` & rotated by `rot_deg`
export function buildAtlasFurniture(f) {
  const wrapper = new THREE.Group();
  const w = Number(f.w_m) || 0.8;
  const d = Number(f.d_m) || 0.6;
  const seed = Math.round((f.at_m?.[0] || 1) * 131 + (f.at_m?.[1] || 1) * 257 + w * 97);
  const inner = buildFurnitureYUp(f.type || 'cabinet', w, d, f.height, Boolean(f.tall), f.name, seed, f.piece || '');
  // Map Y-up (local +Y up, -Z back, +Z front) -> ATLAS CAD Z-up (+Z up, +Y back, -Y front)!
  inner.rotation.x = Math.PI / 2;
  wrapper.add(inner);
  if (Array.isArray(f.at_m) && f.at_m.length >= 2) {
    wrapper.position.set(f.at_m[0], f.at_m[1], 0);
  }
  if (typeof f.rot_deg === 'number') {
    wrapper.rotation.z = (f.rot_deg * Math.PI) / 180;
  }
  return wrapper;
}
