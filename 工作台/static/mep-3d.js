import * as THREE from '/vendor/three.module.min.js';
import { OrbitControls } from '/vendor/OrbitControls.js';
import { buildAtlasFurniture, chosenFloorKind, getFloorMaterial } from '/furn-3d.js';

// Native ATLAS Unified 3D Interior + MEP Coordination Engine.
// Features:
//  - Seamless pixel-matched 2D-to-3D "plan rises into rooms" transition (walls -> furniture -> MEP!)
//  - Dual visual modes: 家装实景 (procedural furniture, PBR wood/tile/terrazzo floors, glass windows,
//    clickable animated doors, daylight & warm night lighting) <-> 机电透视 (translucent BIM X-ray)
//  - First-person walkthrough mode (eye-level WASD + drag look + clickable doors)
//  - Full Chinotto v03 6-system 3D pipe network, insulation, supports, electrical panels & clash audit.

// The colours are defined once, at the head of style.css (the offline report carries the same block)
const paint = name => getComputedStyle(document.documentElement).getPropertyValue('--' + name).trim();
const SYSTEM_PAINT = { cold: 'cold', hot: 'hot', drain: 'drain', power: 'power', data: 'data', lighting: 'light', refrigerant: 'pine', condensate: 'switch' };
const systemPaint = key => paint(SYSTEM_PAINT[key] || 'soft');
const DEFAULT_SYSTEMS = {
  cold: ['冷水'], hot: ['热水'], drain: ['生活排水'], power: ['强电线管'], data: ['弱电线管'], lighting: ['照明线管'],
  refrigerant: ['空调冷媒'], condensate: ['空调冷凝水'],
};

const DEVICE_LABELS = {
  socket: '强电插座底盒/面板',
  network: 'RJ45 千兆网线面板',
  tv: '电视/IPTV 面板',
  switch: '照明开关面板',
  downlight: '嵌入式筒灯',
  chandelier: '主灯 / 吊灯',
  ceiling_light: '吸顶灯',
  junction_box: '过线盒',
};

const MOVE_MAP = {
  KeyW: [0, 1, 0], ArrowUp: [0, 1, 0],
  KeyS: [0, -1, 0], ArrowDown: [0, -1, 0],
  KeyA: [-1, 0, 0], ArrowLeft: [-1, 0, 0],
  KeyD: [1, 0, 0], ArrowRight: [1, 0, 0],
  KeyQ: [0, 0, -1], KeyE: [0, 0, 1],
};

const FOV = 38;
const WALK_FOV = 64;                                      // what the eye takes in standing in a room
const easeInOut = t => (t < 0.5 ? 4 * t * t * t : 1 - ((-2 * t + 2) ** 3) / 2);
const clamp01 = t => Math.max(0, Math.min(1, t));

function toSimp(text) {
  return String(text ?? '')
    .replace(/熱水/g, '热水')
    .replace(/強電/g, '强电')
    .replace(/弱電/g, '弱电')
    .replace(/線管/g, '线管')
    .replace(/空調/g, '空调')
    .replace(/標高/g, '标高')
    .replace(/淨距/g, '净距')
    .replace(/實體重疊/g, '实体重叠')
    .replace(/彎折/g, '弯折')
    .replace(/吊頂/g, '吊顶')
    .replace(/牆身/g, '墙身')
    .replace(/牆內橫走/g, '墙内横走')
    .replace(/門頭梁/g, '门头梁')
    .replace(/頂板/g, '顶板')
    .replace(/樓板/g, '楼板')
    .replace(/設備/g, '设备')
    .replace(/未接端點/g, '未接端点')
    .replace(/終端未接/g, '终端未接')
    .replace(/缺少起點/g, '缺少起点')
    .replace(/未連到起點/g, '未连到起点')
    .replace(/排水口徑倒縮/g, '排水口径倒缩')
    .replace(/重力排水豎段逆流/g, '排水竖段逆流')
    .replace(/幾何下限/g, '几何下限')
    .replace(/研究對照/g, '研究对照')
    .replace(/盒位空間待核/g, '盒位空间待核')
    .replace(/給水/g, '给水')
    .replace(/彎頭/g, '弯头')
    .replace(/開關/g, '开关')
    .replace(/燈具/g, '灯具');
}

function collectIssues(report, scene = null) {
  if (!report) return [];
  const reasons = scene?.lighting?.unrouted_reasons || {};
  const install = scene?.lighting?.installation_issues || {};
  const out = [];
  for (const c of report.clashes || []) {
    out.push({
      id: c.id || `C${out.length + 1}`,
      severity: 'error',
      category: 'clash',
      title: toSimp(c.kind || '管线碰撞'),
      text: `${(c.pipes || []).join(' × ')} · 包络净距 ${c.clearance_mm} mm`,
      p: c.p,
      systems: c.systems || [],
    });
  }
  for (const c of report.slope_issues || []) {
    if (!c.p) continue;
    out.push({
      id: `P${out.length + 1}`,
      severity: 'error',
      category: 'slope',
      title: toSimp(c.kind || '排水坡度不足'),
      text: c.rise_mm != null
        ? `${c.pipe} · 向上逆流 ${c.rise_mm} mm`
        : `${c.pipe} · 坡度 ${(c.actual * 100).toFixed(2)}%（要求 ≥ ${(c.required * 100).toFixed(2)}%）`,
      p: c.p,
      systems: [c.system || 'drain'],
    });
  }
  for (const c of report.support_issues || []) {
    out.push({
      id: c.id || `S${out.length + 1}`,
      severity: 'warn',
      category: 'support',
      title: '吊杆穿管冲突',
      text: `${c.support}（${c.host}）× ${c.pipe} · 净距 ${c.clearance_mm} mm`,
      p: c.p,
      systems: [],
    });
  }
  for (const c of report.space_issues || []) {
    out.push({
      id: c.id || `K${out.length + 1}`,
      severity: 'warn',
      category: 'space',
      title: `空间：${toSimp(c.kind)}`,
      text: c.length_mm != null
        ? `${c.pipe} · 长 ${c.length_mm} mm（上限 ${c.limit_mm} mm）`
        : `${c.pipe} × ${toSimp(c.element)} · 净距 ${c.clearance_mm} mm`,
      p: c.p,
      systems: c.system ? [c.system] : [],
    });
  }
  for (const c of report.network_issues || []) {
    out.push({
      id: c.id || `N${out.length + 1}`,
      severity: 'warn',
      category: 'network',
      title: install[c.terminal] ? '灯位安装条件不符' : `管网：${toSimp(c.kind)}`,
      text: [c.asset, c.pipe || c.terminal, reasons[c.terminal] ? toSimp(reasons[c.terminal]) : ''].filter(Boolean).join(' · '),
      p: c.p,
      terminalId: c.terminal || null,
      systems: install[c.terminal] ? ['lighting'] : [],
    });
  }
  for (const c of (report.bend_issues || []).filter(b => b.status === 'geometry')) {
    out.push({
      id: c.id || `B${out.length + 1}`,
      severity: 'warn',
      category: 'bend',
      title: `弯折：${toSimp(c.kind)}`,
      text: c.available_mm == null
        ? `${c.pipe} · ${toSimp(c.basis)}`
        : `${c.pipe} · 可用 ${c.available_mm} mm / 几何下限 ${c.required_mm} mm`,
      p: c.p,
      systems: c.system ? [c.system] : [],
    });
  }
  for (const c of report.data_bends?.issues || []) {
    out.push({
      id: c.id || `D${out.length + 1}`,
      severity: 'warn',
      category: 'bend',
      title: '弱电弯折待核',
      text: `${c.pipe} · ${toSimp(c.reason)}`,
      p: c.p,
      systems: ['data'],
    });
  }
  for (const c of report.water_fittings?.issues || []) {
    out.push({
      id: c.id || `W${out.length + 1}`,
      severity: 'warn',
      category: 'fitting',
      title: '给水弯头待核',
      text: `${c.pipe} · ${toSimp(c.reason)}`,
      p: c.p,
      systems: c.system ? [c.system] : [],
    });
  }
  return out;
}

const Mep3D = (() => {
  let holder = null;
  let labelsEl = null;
  let callbacks = {};
  let renderer = null;
  let scene = null;
  let camera = null;
  let controls = null;
  let hemiLight = null;
  let sunLight = null;
  let fillLight = null;
  let resizeObserver = null;
  let rafId = 0;
  let running = false;

  const sharedCylinder = new THREE.CylinderGeometry(1, 1, 1, 16);
  const sharedSphere = new THREE.SphereGeometry(1, 14, 10);
  const sharedBox = new THREE.BoxGeometry(1, 1, 1);
  const sharedRing = new THREE.TorusGeometry(1, 0.14, 6, 12);
  const sharedGeoms = new Set([sharedCylinder, sharedSphere, sharedBox, sharedRing]);
  const Y_AXIS = new THREE.Vector3(0, 1, 0);

  let data = null;
  let world = null;
  // Rise-up animation hierarchy groups!
  let archRiseGroup = null;
  let furnRiseGroup = null;
  let mepRiseGroup = null;

  let layerGroups = {};
  let insulationGroups = {};
  let supportGroups = {};
  let deviceGroups = {};
  let wallSolidGroup = null;
  let wallLineGroup = null;
  let windowDoorGroup = null;
  let ceilingsGroup = null;
  let indoorGroup = null;                                 // slab and ceilings as seen from inside a room
  let beamsGroup = null;
  let floorInteriorGroup = null;
  let floorBimGroup = null;
  let roofGroup = null;
  let furnDetailedGroup = null;
  let furnBoxGroup = null;
  let equipGroup = null;
  let waterMarkerGroup = null;
  let issueGroup = null;
  let nightLightsGroup = null;
  let plinthMesh = null;
  let gridHelper = null;

  let animatedDoors = [];
  let columnMeshes = [];
  let roomLabels = [];
  let pickable = [];
  let issues = [];
  let issueIndex = -1;
  let bounds = [0, 0, 10, 10];
  let span = 10;
  let baseTarget = new THREE.Vector3(5, 5, 1.0);
  let roomBoundsMap = new Map();

  let selectedPipe = null;
  let selectedObj = null;
  let outlineGroup = null;
  let quantityKey = '', quantityInk = null;
  let selectionBox = null;
  let isolated = false;
  let fly = null;
  let riseAnim = null;
  let lastFrame = performance.now();
  let boost = false;
  let hasInitialCamera = false;
  let walkMode = false;
  let shooting = false;
  const EYE = 1.55;                                      // eye height in m, for walking and for every picture
  const indoors = () => walkMode || shooting;
  let walkYaw = 0;
  let walkPitch = 0;
  const pressedKeys = new Set();

  // Rise-up scale state (0.001 = flat plan, 1 = fully built!)
  let wallGrow = 1;
  let furnGrow = 1;
  let mepGrow = 1;

  // Visual style & display options
  const layerMask = { ceilings: true, water: true, elec: true, light: true };
  let finishes = null;
  const displayOpts = {
    style: 'interior', // 'interior' (家装实景) | 'mep' (机电透视)
    night: false,
    wallHeight: 2.65,
    explode: false,
    furniture: true,
    devices: true,
    supports: true,
    insulation: true,
    roof: true,
    labels: true,
    xray: false,
    issues: true,
  };

  const vec3 = p => new THREE.Vector3(p[0], p[1], p[2]);
  const makeMat = (color, extra = {}) => new THREE.MeshStandardMaterial({
    color, roughness: 0.55, metalness: 0.14, ...extra,
  });

  function addCylinder(a, b, r, material, parent) {
    const aa = vec3(a), bb = vec3(b);
    const d = bb.clone().sub(aa);
    const len = d.length();
    if (len < 1e-6) return null;
    const mesh = new THREE.Mesh(sharedCylinder, material);
    mesh.position.copy(aa.add(bb).multiplyScalar(0.5));
    mesh.scale.set(r, len, r);
    mesh.quaternion.setFromUnitVectors(Y_AXIS, d.normalize());
    mesh.castShadow = true;
    parent.add(mesh);
    return mesh;
  }

  function addSphere(p, r, material, parent) {
    const mesh = new THREE.Mesh(sharedSphere, material);
    mesh.position.copy(vec3(p));
    mesh.scale.setScalar(r);
    parent.add(mesh);
    return mesh;
  }

  function addBox(p, size, material, parent) {
    const mesh = new THREE.Mesh(sharedBox, material);
    mesh.position.copy(vec3(p));
    mesh.scale.set(size[0], size[1], size[2]);
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    parent.add(mesh);
    return mesh;
  }

  function addLine(pts, color, parent, opacity = 1) {
    const geom = new THREE.BufferGeometry().setFromPoints(pts.map(vec3));
    const mat = new THREE.LineBasicMaterial({ color, transparent: opacity < 1, opacity });
    const mesh = new THREE.Line(geom, mat);
    parent.add(mesh);
    return mesh;
  }

  function makeShape(poly, holes = []) {
    const s = new THREE.Shape(poly.map(p => new THREE.Vector2(p[0], p[1])));
    for (const h of holes || []) {
      if (h && h.length > 2) s.holes.push(new THREE.Path(h.map(p => new THREE.Vector2(p[0], p[1]))));
    }
    return s;
  }

  function addElectricalDevice(d, t, parent) {
    const group = new THREE.Group();
    parent.add(group);
    group.position.copy(vec3(d.anchor));
    const white = makeMat(0xe8edf2, { roughness: 0.45, metalness: 0.05 });
    const dark = makeMat(0x1b2733, { roughness: 0.8 });
    const grey = makeMat(0x657a88, { transparent: true, opacity: 0.72 });

    if (t.installation_block) {
      const warn = makeMat(0xf5977c, { emissive: 0xbb382b, emissiveIntensity: 0.65 });
      for (const ang of [-Math.PI / 4, Math.PI / 4]) {
        addBox([0, 0, -0.02], [0.17, 0.025, 0.018], warn, group).rotation.z = ang;
      }
    } else if (d.mount === 'wall') {
      const n = t.facing || [0, 1];
      const nLen = Math.hypot(n[0], n[1]);
      // Pure Z-axis yaw so local +Y faces (nx, ny) while +Z ALWAYS stays upright (fixes 180° flip on [0, -1] walls!)
      if (nLen > 1e-4) group.rotation.z = Math.atan2(n[1] / nLen, n[0] / nLen) - Math.PI / 2;
      addBox([0, 0, 0.043], [0.075, 0.05, 0.075], grey, group);
      addBox([0, 0.030, 0.043], [0.086, 0.008, 0.086], white, group);
      if (d.kind === 'switch') {
        addBox([0, 0.038, 0.043], [0.056, 0.009, 0.060], white, group);
        addBox([0, 0.044, 0.064], [0.014, 0.002, 0.004], makeMat(0x4ade80, { emissive: 0x22c55e, emissiveIntensity: 0.4 }), group);
      } else if (d.kind === 'socket') {
        addBox([0, 0.036, 0.062], [0.006, 0.003, 0.018], dark, group);
        addBox([-0.016, 0.036, 0.031], [0.008, 0.003, 0.018], dark, group);
        addBox([0.016, 0.036, 0.031], [0.008, 0.003, 0.018], dark, group);
      } else if (d.kind === 'network') {
        addBox([0, 0.037, 0.041], [0.030, 0.005, 0.025], dark, group);
        addBox([0, 0.041, 0.025], [0.026, 0.003, 0.005], makeMat(0xb78bfa, { emissive: 0x8b5cf6, emissiveIntensity: 0.4 }), group);
      } else if (d.kind === 'tv') {
        addCylinder([0, 0.035, 0.043], [0, 0.049, 0.043], 0.010, makeMat(0xb8c5c6, { metalness: 0.8 }), group);
      }
    } else {
      const r = (d.size?.[0] || 0.24) / 2;
      const lens = makeMat(0xffe7a8, { emissive: 0xe9bd66, emissiveIntensity: 0.65, side: THREE.DoubleSide });
      addBox([0, 0, 0.012], [0.055, 0.055, 0.026], grey, group);
      if (d.kind === 'chandelier') {
        addCylinder([0, 0, 0], [0, 0, -0.16], 0.005, grey, group);
        addCylinder([0, 0, -0.16], [0, 0, -0.20], r, white, group);
        addCylinder([0, 0, -0.202], [0, 0, -0.208], r * 0.88, lens, group);
      } else {
        addCylinder([0, 0, 0], [0, 0, -0.030], r, white, group);
        addCylinder([0, 0, -0.031], [0, 0, -0.037], r * 0.82, lens, group);
      }
    }
    group.traverse(o => {
      if (o.isMesh) {
        o.userData.element = t;
        o.userData.key = `pt:${t.id}`;
        pickable.push(o);
      }
    });
  }

  function isSystemVisible(sys) {
    if (sys === 'cold' || sys === 'hot' || sys === 'drain') return layerMask.water;
    if (sys === 'power' || sys === 'data') return layerMask.elec;
    if (sys === 'lighting') return layerMask.light;
    return true;
  }

  function applyGrow() {
    if (archRiseGroup) archRiseGroup.scale.z = Math.max(0.001, wallGrow);
    if (furnRiseGroup) {
      furnRiseGroup.scale.z = Math.max(0.001, furnGrow);
      furnRiseGroup.visible = furnGrow > 0.01;
    }
    if (mepRiseGroup) {
      mepRiseGroup.scale.z = Math.max(0.001, mepGrow);
      mepRiseGroup.visible = mepGrow > 0.02;
    }
  }

  function applyThemeAndLights() {
    if (!scene || !renderer) return;
    const isInt = displayOpts.style === 'interior';
    const isNight = isInt && displayOpts.night;

    if (isInt && !isNight) {
      // A paper model on the desk in daylight
      scene.background = new THREE.Color(paint('sheet'));
      scene.fog = null;
      if (hemiLight) { hemiLight.color.setHex(0xffffff); hemiLight.groundColor.setHex(0xefe9dd); hemiLight.intensity = 2.3; }
      if (sunLight) { sunLight.color.setHex(0xfff3e2); sunLight.intensity = 2.0; }
      if (fillLight) { fillLight.color.setHex(0xf4f6f6); fillLight.intensity = 0.9; }
      renderer.toneMappingExposure = 1.08;
      if (indoors()) {                                   // under a ceiling: less light from all around, so that surfaces part
        hemiLight.intensity = 1.75; hemiLight.groundColor.setHex(0xf2ebe0);
        sunLight.intensity = 3.4; fillLight.intensity = 1.5;
        renderer.toneMappingExposure = 1.14;
      }
      if (plinthMesh?.material) plinthMesh.material.color.set(paint('tint'));
    } else if (isInt && isNight) {
      scene.background = new THREE.Color(paint('night'));
      scene.fog = new THREE.FogExp2(paint('night'), 0.011);
      if (hemiLight) { hemiLight.color.setHex(0x5f7da6); hemiLight.groundColor.setHex(0x1d2636); hemiLight.intensity = 0.42; }
      if (sunLight) { sunLight.color.setHex(0x7c9bc9); sunLight.intensity = 0.24; }
      if (fillLight) { fillLight.color.setHex(0x42618a); fillLight.intensity = 0.28; }
      renderer.toneMappingExposure = 1.24;
      if (plinthMesh?.material) plinthMesh.material.color.setHex(0x0f1a2b);
    } else {
      // The same paper, the home drawn see-through: only the services carry colour
      scene.background = new THREE.Color(paint('sheet'));
      scene.fog = null;
      if (hemiLight) { hemiLight.color.setHex(0xffffff); hemiLight.groundColor.setHex(0xe6e0d4); hemiLight.intensity = 1.9; }
      if (sunLight) { sunLight.color.setHex(0xffffff); sunLight.intensity = 1.9; }
      if (fillLight) { fillLight.color.setHex(0xffffff); fillLight.intensity = 0.8; }
      renderer.toneMappingExposure = 1.0;
      if (plinthMesh?.material) plinthMesh.material.color.set(paint('wash'));
    }

    if (nightLightsGroup) {
      nightLightsGroup.visible = isNight;
      nightLightsGroup.children.forEach(o => {
        if (o.isPointLight) o.intensity = isNight ? 5.2 : 0;
      });
    }
    for (const cm of columnMeshes) {
      if (!cm.material) continue;
      if (isInt) {
        cm.material.color.set(paint('bearing'));
        cm.material.transparent = false;
        cm.material.opacity = 1.0;
      } else {
        cm.material.color.set(paint('soft'));
        cm.material.transparent = true;
        cm.material.opacity = 0.56;
      }
      cm.material.needsUpdate = true;
    }
    if (gridHelper) {
      gridHelper.visible = true;
      if (gridHelper.material) gridHelper.material.opacity = isNight ? 0.12 : 0.5;
    }
    if (holder?.parentElement) {
      holder.parentElement.dataset.style = isInt ? (isNight ? 'night' : 'interior') : 'mep';
    }
  }

  function applyVisibility() {
    if (!world) return;
    const isInt = displayOpts.style === 'interior';
    for (const k of Object.keys(layerGroups)) {
      const on = isSystemVisible(k) && (!isolated || !selectedPipe || selectedPipe.system === k);
      layerGroups[k].visible = on && !isInt;               // a finished home shows its lamps and sockets, not the pipes behind them
      insulationGroups[k].visible = on && displayOpts.insulation && !isInt;
      supportGroups[k].visible = on && displayOpts.supports && !isInt;
      if (deviceGroups[k]) deviceGroups[k].visible = on && displayOpts.devices && !(isInt && ['cold', 'hot', 'drain'].includes(k));
    }
    if (ceilingsGroup) ceilingsGroup.visible = layerMask.ceilings && !isInt;
    if (indoorGroup) indoorGroup.visible = isInt && indoors();
    if (beamsGroup) beamsGroup.visible = displayOpts.roof && !isInt;
    if (roofGroup) roofGroup.visible = displayOpts.roof && !isInt;
    if (floorInteriorGroup) floorInteriorGroup.visible = isInt && !displayOpts.xray;
    if (floorBimGroup) floorBimGroup.visible = !isInt || displayOpts.xray;
    if (furnDetailedGroup) furnDetailedGroup.visible = displayOpts.furniture && isInt;
    if (furnBoxGroup) furnBoxGroup.visible = displayOpts.furniture && !isInt;
    if (equipGroup) equipGroup.visible = displayOpts.furniture || !isInt;
    if (wallSolidGroup) wallSolidGroup.visible = isInt && (displayOpts.wallHeight > 0.02);
    if (wallLineGroup) wallLineGroup.visible = (!isInt || !data?.scene?.wall_solids?.length) && (displayOpts.wallHeight > 0.02);
    if (windowDoorGroup) windowDoorGroup.visible = isInt && (displayOpts.wallHeight > 0.25);
    if (waterMarkerGroup) waterMarkerGroup.visible = layerMask.water && !isInt;
    if (issueGroup) issueGroup.visible = displayOpts.issues;
    if (floorBimGroup) {
      floorBimGroup.traverse(o => {
        if (o.isMesh && o.material) {
          o.material.opacity = displayOpts.xray || !isInt ? 0.26 : 0.92;
          o.material.depthWrite = !(displayOpts.xray || !isInt);
        }
      });
    }
    for (const r of roomLabels) {
      r.el.hidden = !displayOpts.labels || Boolean(riseAnim);
    }
    applyThemeAndLights();
  }

  function applyWallHeight() {
    const h = Math.max(0.02, Math.min(3.2, Number(displayOpts.wallHeight) || 0));
    const maxH = data?.scene?.wall_h || 2.95;
    const ratio = Math.min(1, h / maxH);
    if (wallSolidGroup) wallSolidGroup.scale.z = Math.max(0.01, ratio);
    for (const cm of columnMeshes) cm.scale.z = Math.max(0.01, ratio);
    if (wallLineGroup) {
      wallLineGroup.traverse(o => {
        if (o.isMesh && o.userData.isWallSeg) {
          o.scale.z = h;
          o.position.z = h * 0.5;
        }
      });
    }
    if (windowDoorGroup) windowDoorGroup.scale.z = Math.max(0.01, Math.min(1, h / 2.4));
    applyVisibility();
  }

  function applyExplode() {
    const zOff = displayOpts.explode ? 1.4 : 0;
    if (roofGroup) roofGroup.position.z = zOff;
    if (beamsGroup) beamsGroup.position.z = zOff;
    if (ceilingsGroup) ceilingsGroup.position.z = zOff;
  }

  function disposeWorld() {
    if (!world) return;
    const geoms = new Set();
    const mats = new Set();
    world.traverse(o => {
      if (o.geometry && !sharedGeoms.has(o.geometry)) geoms.add(o.geometry);
      const ml = Array.isArray(o.material) ? o.material : [o.material];
      for (const m of ml) if (m && !m.map) mats.add(m);
    });
    quantityKey = '';
    quantityInk = null;
    scene.remove(world);
    geoms.forEach(g => g.dispose());
    mats.forEach(m => m.dispose());
    world = null;
    if (labelsEl) labelsEl.replaceChildren();
    roomLabels = [];
    pickable = [];
    animatedDoors = [];
    columnMeshes = [];
  }

  function clearHighlight() {
    quantityKey = '';
    quantityInk?.dispose();
    quantityInk = null;
    if (outlineGroup && world) world.remove(outlineGroup);
    if (selectionBox && world) world.remove(selectionBox);
    outlineGroup = null;
    selectionBox = null;
  }

  // Spherical-arc camera tween (smooth orbital tilt rather than straight linear cut!)
  function camTween(A, B, e) {
    const t = A.t.clone().lerp(B.t, e);
    const va = A.p.clone().sub(A.t);
    const vb = B.p.clone().sub(B.t);
    // Compute spherical in Z-up: radius r, polar from +Z (phi), azimuth in XY (theta)
    const ra = Math.max(0.1, va.length()), rb = Math.max(0.1, vb.length());
    const phia = Math.acos(THREE.MathUtils.clamp(va.z / ra, -1, 1));
    const phib = Math.acos(THREE.MathUtils.clamp(vb.z / rb, -1, 1));
    const tha = Math.atan2(va.y, va.x);
    const thb = Math.atan2(vb.y, vb.x);
    let dth = thb - tha;
    dth = Math.atan2(Math.sin(dth), Math.cos(dth));
    const r = ra + (rb - ra) * e;
    const phi = phia + (phib - phia) * e;
    const th = tha + dth * e;
    const sp = Math.sin(phi);
    camera.position.set(
      t.x + r * sp * Math.cos(th),
      t.y + r * sp * Math.sin(th),
      t.z + r * Math.cos(phi)
    );
    controls.target.copy(t);
    camera.lookAt(t);
  }

  function computePlanPose(cam2d) {
    const origin = data?.scene?.provenance?.origin_mm || [0, 0];
    let tx = baseTarget.x, ty = baseTarget.y, visH = Math.max(span * 1.15, 7);
    if (cam2d && Number.isFinite(cam2d.w) && Number.isFinite(cam2d.h) && cam2d.h > 100) {
      const cxMm = cam2d.x + cam2d.w * 0.5;
      const cyMm = -(cam2d.y + cam2d.h * 0.5);
      tx = (cxMm - origin[0]) / 1000;
      ty = (cyMm - origin[1]) / 1000;
      const aspect = Math.max(0.25, camera?.aspect || 1.5);
      visH = Math.max(cam2d.h, cam2d.w / aspect) / 1000;
    }
    const dist = Math.max(4.5, (visH * 0.5) / Math.tan(((FOV * Math.PI) / 180) * 0.5));
    return {
      t: new THREE.Vector3(tx, ty, 0),
      p: new THREE.Vector3(tx, ty - 0.015, dist),
    };
  }

  // Fit all eight corners to the actual canvas, leaving space for the toolbar.
  function computeIsoPose(top = false) {
    const height = data?.scene?.wall_h || 2.95;
    const t = new THREE.Vector3(baseTarget.x, baseTarget.y, height / 2);
    const back = (top ? new THREE.Vector3(0, -.001, 1) : new THREE.Vector3(.52, -.78, .70)).normalize();
    const right = camera.up.clone().cross(back).normalize();
    const up = back.clone().cross(right);
    const tan = Math.tan(camera.fov * Math.PI / 360);
    let distance = 5;
    for (const x of [bounds[0], bounds[2]]) for (const y of [bounds[1], bounds[3]]) {
      for (const z of [-.25, height]) {
        const corner = new THREE.Vector3(x, y, z).sub(t);
        distance = Math.max(distance, corner.dot(back) + Math.max(
          Math.abs(corner.dot(right)) / (tan * camera.aspect * .93),
          Math.abs(corner.dot(up)) / (tan * .79)));
      }
    }
    // perspective makes the near side larger: bring the picture of the home, not its centre, to the middle of the view
    const seen = [];
    for (const x of [bounds[0], bounds[2]]) for (const y of [bounds[1], bounds[3]]) for (const z of [0, height]) {
      const c = new THREE.Vector3(x, y, z).sub(t), depth = distance - c.dot(back);
      seen.push([c.dot(right) / depth, c.dot(up) / depth]);
    }
    const middle = axis => (Math.min(...seen.map(s => s[axis])) + Math.max(...seen.map(s => s[axis]))) / 2;
    t.addScaledVector(right, middle(0) * distance).addScaledVector(up, (middle(1) - tan * .05) * distance);
    return {t, p: t.clone().addScaledVector(back, distance * .97)};
  }

  function finishRise() {
    if (!riseAnim || riseAnim.reverse) return;
    const anim = riseAnim;
    riseAnim = null;
    camTween(anim.A, anim.B, 1);
    anim.onDone?.();
  }

  function flyTo(target, camPos, ms = 480) {
    if (!camera || !controls || riseAnim?.reverse) return;
    finishRise();
    fly = {
      t0: performance.now(),
      ms,
      A: { t: controls.target.clone(), p: camera.position.clone() },
      B: { t: target.clone(), p: camPos.clone() },
    };
  }

  function fitView(top = false, animateMove = true) {
    if (!camera || !controls) return;
    if (walkMode) setWalkMode(false);
    const {t: target, p: pos} = computeIsoPose(top);
    if (animateMove) {
      flyTo(target, pos, 480);
    } else {
      fly = null;
      controls.target.copy(target);
      camera.position.copy(pos);
      controls.update();
    }
  }

  // Hero Animation: 2D blueprint seamlessly rises up into a full 3D built home!
  function playRiseTransition(cam2d = null, onDone = null) {
    if (!camera || !controls || !world) {
      onDone?.();
      return;
    }
    if (walkMode) setWalkMode(false);
    fly = null;
    const A = computePlanPose(cam2d);
    const B = computeIsoPose();
    wallGrow = 0.001;
    furnGrow = 0.001;
    mepGrow = 0.001;
    applyGrow();
    camTween(A, B, 0);
    controls.enabled = false;
    hasInitialCamera = true;
    for (const r of roomLabels) r.el.hidden = true;
    if (renderer && scene) renderer.render(scene, camera);

    const tStart = performance.now() + 260; // brief 260ms cross-fade alignment beat
    riseAnim = {
      tStart,
      dur: 950,
      A,
      B,
      reverse: false,
      onDone: () => {
        wallGrow = 1; furnGrow = 1; mepGrow = 1;
        applyGrow();
        controls.enabled = true;
        applyVisibility();
        onDone?.();
      },
    };
  }

  function playFlattenTransition(cam2d = null, onDone = null) {
    if (!camera || !controls || !world) {
      onDone?.();
      return;
    }
    if (walkMode) setWalkMode(false);
    fly = null;
    const A = { t: controls.target.clone(), p: camera.position.clone() };
    const B = computePlanPose(cam2d);
    controls.enabled = false;
    for (const r of roomLabels) r.el.hidden = true;
    riseAnim = {
      tStart: performance.now(),
      dur: 860,
      A,
      B,
      reverse: true,
      onDone: () => {
        wallGrow = 1; furnGrow = 1; mepGrow = 1;
        applyGrow();
        controls.enabled = true;
        onDone?.();
      },
    };
  }

  /** Which room a place on the floor belongs to; nothing for walls, columns and outside. */
  function roomAt(x, y) {
    const holds = poly => {
      let inside = false;
      for (let a = 0, b = poly.length - 1; a < poly.length; b = a++) {
        const [x1, y1] = poly[a], [x2, y2] = poly[b];
        if ((y1 > y) !== (y2 > y) && x < x1 + (y - y1) * (x2 - x1) / (y2 - y1)) inside = !inside;
      }
      return inside;
    };
    if ([...(data?.scene?.wall_solids || []), ...(data?.scene?.columns || [])].some(o => o.poly && holds(o.poly))) return null;
    return (data?.scene?.rooms || []).find(r => r.poly?.length > 2 && holds(r.poly)) || null;
  }

  /** The nearest place to a click where a person can stand: clear of furniture and walls. A click on a wall means the room
   *  beside it: seen from above, walls hide most of the floor. */
  function footing(x, y) {
    const asked = roomAt(x, y), reach = asked ? 3 : 1.8;
    const things = (data.scene.furniture || []).filter(f => f.poly?.length > 2).map(f => {
      const xs = f.poly.map(p => p[0]), ys = f.poly.map(p => p[1]);
      return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
    });
    const free = (px, py, room) => !things.some(r => px > r[0] - 0.22 && px < r[2] + 0.22 && py > r[1] - 0.22 && py < r[3] + 0.22)
      && [[0.25, 0], [-0.25, 0], [0, 0.25], [0, -0.25]].every(([dx, dy]) => roomAt(px + dx, py + dy) === room);
    let best = null, near = Infinity;
    for (let dx = -reach; dx <= reach; dx += 0.15) {
      for (let dy = -reach; dy <= reach; dy += 0.15) {
        const gone = Math.hypot(dx, dy);
        if (gone >= near) continue;
        const room = roomAt(x + dx, y + dy);
        if (room && (!asked || room === asked) && free(x + dx, y + dy, room)) { near = gone; best = { room: room.name, x: x + dx, y: y + dy }; }
      }
    }
    return best || (asked ? { room: asked.name, x, y } : null);
  }

  /** Look where the room itself is deepest, not out of a door. */
  function bestView(x, y) {
    const room = roomAt(x, y), depth = Array.from({ length: 24 }, (_, i) => {
      const a = i * Math.PI / 12;
      let d = 0.2;
      while (d < 9 && roomAt(x + Math.sin(a) * d, y + Math.cos(a) * d) === room) d += 0.2;
      return d;
    });
    const wide = depth.map((d, i) => Math.min(d, 5) + 0.6 * (Math.min(depth[(i + 1) % 24], 5) + Math.min(depth[(i + 23) % 24], 5)));
    return wide.indexOf(Math.max(...wide)) * Math.PI / 12;
  }

  const eye = () => ({ x: camera.position.x, y: camera.position.y, z: EYE, yaw: walkYaw, pitch: walkPitch, room: roomAt(camera.position.x, camera.position.y)?.name || '' });

  /** Where to stand in a room: beside its furniture (the middle of an empty one), looking where it is deepest. */
  function placeIn(roomName) {
    const rb = roomBoundsMap.get(roomName);
    if (!rb) return null;
    const own = (data.scene.furniture || []).filter(f => f.at_m && roomAt(f.at_m[0], f.at_m[1])?.name === roomName).map(f => f.at_m);
    const mean = i => own.reduce((sum, p) => sum + p[i], 0) / own.length;
    const at = own.length && footing(mean(0), mean(1)) || footing(rb.cx, rb.cy);
    return at && { ...at, yaw: bestView(at.x, at.y), pitch: -0.06 };
  }
  function enter(roomName) {
    const at = placeIn(roomName);
    if (at) stand(at);
  }

  /** Stand somewhere at eye height; without a place, in the middle of the largest room. */
  function stand(at) {
    if (!walkMode) return setWalkMode(true, at);
    camera.position.set(at.x, at.y, EYE);
    walkYaw = at.yaw ?? walkYaw;
    walkPitch = at.pitch ?? walkPitch;
    updateWalkLook();
    callbacks.onEye?.(eye(), true);
  }

  function setWalkMode(on, at = null) {
    if (riseAnim?.reverse) return;
    finishRise();
    walkMode = Boolean(on);
    if (!camera || !controls) return;
    pressedKeys.clear();
    if (walkMode) {
      fly = null;
      riseAnim = null;
      displayOpts.style = 'interior';
      displayOpts.wallHeight = data?.scene?.wall_h || 2.85;
      controls.enabled = false;
      if (!at) {
        const largest = [...(data?.scene?.rooms || [])].filter(r => roomBoundsMap.has(r.name)).sort((a, b) => roomBoundsMap.get(b.name).span - roomBoundsMap.get(a.name).span)[0];
        at = largest && placeIn(largest.name) || { x: baseTarget.x, y: baseTarget.y };
      }
      camera.position.set(at.x, at.y, EYE);
      walkYaw = at.yaw ?? bestView(at.x, at.y);
      walkPitch = at.pitch ?? -0.06;
      updateWalkLook();
    } else {
      displayOpts.wallHeight = 2.65;
      controls.enabled = true;
      fitView(false, true);
    }
    camera.fov = walkMode ? WALK_FOV : FOV;
    camera.updateProjectionMatrix();
    applyWallHeight();
    applyVisibility();
    callbacks.onWalkChange?.(walkMode);
    if (walkMode) callbacks.onEye?.(eye(), true);
  }
  function updateWalkLook() {
    if (!camera) return;
    const cosP = Math.cos(walkPitch);
    const dir = new THREE.Vector3(Math.sin(walkYaw) * cosP, Math.cos(walkYaw) * cosP, Math.sin(walkPitch));
    camera.lookAt(camera.position.clone().add(dir));
  }

  function focusRoom(roomName) {
    if (!roomName) {
      fitView(false, true);
      return;
    }
    const rb = roomBoundsMap.get(roomName);
    if (!rb) return;
    if (displayOpts.style === 'interior') {
      enter(roomName);
      return;
    }
    const d = Math.max(rb.span * 1.35, 3.2);
    const target = new THREE.Vector3(rb.cx, rb.cy, 1.15);
    const pos = target.clone().add(new THREE.Vector3(d * 0.52, -d * 0.72, d * 0.70));
    flyTo(target, pos, 460);
  }

  function focusPoint(p, ms = 440) {
    if (!Array.isArray(p) || p.length < 3) return;
    if (walkMode) setWalkMode(false);
    const target = vec3(p);
    const pos = target.clone().add(new THREE.Vector3(1.35, -1.75, 1.35));
    flyTo(target, pos, ms);
  }

  // Use the same pipe groups as the quantity report. Draw above walls without
  // changing the user's layer switches or modifying the solved geometry.
  function highlightQuantity(key) {
    if (!world || !data?.scene) return 0;
    const reset = quantityKey === key;
    clearHighlight();
    selectedPipe = selectedObj = null;
    isolated = false;
    applyVisibility();
    if (reset || !key) return 0;
    const pipes = data.scene.pipes.filter(p => p.scope !== 'existing' && p.points?.length > 1 &&
      (key === 'system:' + p.system || (['power', 'data', 'lighting'].includes(p.system)
        && key === 'wire:' + (p.asset || p.system))));
    if (!pipes.length) return 0;
    quantityKey = key;
    outlineGroup = new THREE.Group();
    quantityInk = new THREE.MeshBasicMaterial({color: paint('orange'), transparent: true, opacity: .96,
      depthTest: false, depthWrite: false});
    for (const p of pipes) {
      for (let i = 1; i < p.points.length; i++) {
        const line = addCylinder(p.points[i - 1], p.points[i], Math.max(.032, (p.outer_mm || 20) / 1800),
          quantityInk, outlineGroup);
        if (line) { line.renderOrder = 999; line.castShadow = false; }
      }
    }
    world.add(outlineGroup);
    if (!riseAnim) fitView(false, true);
    return pipes.length;
  }

  function selectPipe(p) {
    selectedPipe = p;
    selectedObj = null;
    clearHighlight();
    if (!p || !world) return;
    outlineGroup = new THREE.Group();
    const m = new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.26, depthTest: false });
    const r = ((p.outer_mm || 20) / 2 + (p.insulation_mm || 0) + 4.5) / 1000;
    const hPts = p.points || [];
    for (let i = 0; i < hPts.length - 1; i++) {
      addCylinder(hPts[i], hPts[i + 1], r, m, outlineGroup);
      if (i > 0) addSphere(hPts[i], r * 1.002, m, outlineGroup);
    }
    world.add(outlineGroup);
    applyVisibility();

    const pts = p.points || [];
    let len = 0;
    for (let i = 1; i < pts.length; i++) len += vec3(pts[i]).distanceTo(vec3(pts[i - 1]));
    const zs = pts.map(pt => pt[2]);
    const systems = data?.systems || DEFAULT_SYSTEMS;
    const sysInfo = [(systems[p.system] || [p.system])[0], systemPaint(p.system)];
    const profile = data?.catalog?.profiles?.[p.profile];
    callbacks.onSelect?.({
      kind: 'pipe',
      terminalId: p.target_terminal,
      id: p.id,
      title: p.id,
      system: p.system,
      systemLabel: toSimp(sysInfo[0]),
      color: sysInfo[1],
      status: p.status === 'existing' ? '既有立管（不计新做）'
        : p.status === 'user_specified' ? '用户手动指定管路'
        : p.status === 'preview' ? '实时预览（求解中）'
        : p.status === 'chinotto' ? '自动走线'
        : '自动排布',
      rows: [
        ['系统', toSimp(sysInfo[0])],
        ['管材/规格', toSimp(profile?.name || p.profile || '—')],
        ['外径 / 保温', `${p.outer_mm ?? '—'} mm / ${p.insulation_mm ?? 0} mm`],
        ['中心线净长', `${len.toFixed(3)} m`],
        ['中心标高', zs.length ? `${Math.min(...zs).toFixed(2)} – ${Math.max(...zs).toFixed(2)} m` : '—'],
        ...(p.water_elbows?.length ? [['圆弧弯头', `${p.water_elbows.length} 个（R${p.water_elbows[0].radius_mm}mm）`]] : []),
        ...(p.flex_tail ? [['灯尾软管', `${p.flex_tail.length_m.toFixed(2)} m · ${p.flex_tail.terminal}`]] : []),
      ],
      basis: toSimp(p.basis || ''),
      focusPt: pts.length ? pts[Math.floor(pts.length / 2)] : null,
    });
  }

  function selectObject(el, key = '') {
    selectedPipe = null;
    selectedObj = { el, key };
    isolated = false;
    clearHighlight();
    applyVisibility();

    const systems = data?.systems || DEFAULT_SYSTEMS;
    const rows = [];
    let kind = 'element';
    const title = `${el.id || ''} ${toSimp(el.name || el.use || '')}`.trim();
    let badge = '三维构件';
    let color = paint('soft');
    let terminalId = null;
    let focusPt = Array.isArray(el.p) && el.p.length >= 3 ? el.p : null;

    if (key.startsWith('jb:')) {
      kind = 'junction_box'; badge = '三通/过线盒'; color = paint('light');
      rows.push(['管口数', String(el.ports ?? '—')]);
      rows.push(['连接管线', (el.pipes || []).join('、') || '—']);
    } else if (key.startsWith('col:')) {
      kind = 'column'; badge = '承重柱 · 全高禁穿'; color = paint('bearing');
      rows.push(['禁穿范围', '地上与地下全高（含管材+保温）']);
    } else if (el.role) {
      kind = 'terminal'; terminalId = el.id;
      const sysInfo = [(systems[el.system] || [el.system])[0], systemPaint(el.system)];
      color = sysInfo[1];
      badge = { source: '管路起/源点', sink: '排水立管接入口', outlet: '终端点位' }[el.role] || el.role;
      rows.push(['所属专业', toSimp(sysInfo[0])]);
      if (el.device_type) rows.push(['终端类型', DEVICE_LABELS[el.device_type] || el.device_type]);
      if (el.p) {
        rows.push(['安装标高', `${Math.round(el.p[2] * 1000)} mm（完成面起）`]);
        rows.push(['相对坐标', `X ${el.p[0].toFixed(2)}m · Y ${el.p[1].toFixed(2)}m`]);
      }
      if (el.fixture) rows.push(['关联设备', el.fixture]);
      if (el.installation_block) rows.push(['安装阻断', toSimp(el.installation_block.reason)]);
    } else if (el.size && el.p) {
      kind = 'equipment'; badge = '配电 / 给水设备'; color = paint('soft');
      rows.push(['外形尺寸', `${el.size.map(x => Math.round(x * 1000)).join(' × ')} mm`]);
      rows.push(['中心标高', `${el.p[2].toFixed(2)} m`]);
    } else if ('height' in el) {
      kind = 'furniture'; badge = '精细家装模型'; color = paint('pencil');
      if (el.w_m && el.d_m) rows.push(['平面尺寸', `${Math.round(el.w_m * 1000)} × ${Math.round(el.d_m * 1000)} mm`]);
      rows.push(['高度占位', el.height != null ? `${el.height.toFixed(2)} m` : '待核']);
    } else {
      kind = 'beam'; badge = '梁 / 过梁'; color = paint('beam');
      rows.push(['梁底–梁顶', el.bottom != null ? `${el.bottom.toFixed(2)} – ${el.top.toFixed(2)} m` : '待实测']);
    }

    const hitMeshes = pickable.filter(o => o.userData.key === key);
    if (hitMeshes.length && world) {
      const box = new THREE.Box3();
      for (const m of hitMeshes) box.expandByObject(m);
      if (!box.isEmpty()) {
        selectionBox = new THREE.Box3Helper(box.clone().expandByScalar(0.015), new THREE.Color(paint('orange')));
        selectionBox.material.transparent = true;
        selectionBox.material.opacity = 0.85;
        selectionBox.material.depthTest = false;
        selectionBox.renderOrder = 5;
        world.add(selectionBox);
        if (!focusPt) {
          const c = box.getCenter(new THREE.Vector3());
          focusPt = [c.x, c.y, c.z];
        }
      }
    }

    callbacks.onSelect?.({
      kind, id: el.id || key, terminalId, title, color, status: badge, rows,
      basis: toSimp(el.basis || el.source || ''),
      focusPt,
    });
  }

  function focusIssue(issue) {
    if (!issue || !issue.p) return;
    if (quantityKey) clearHighlight();
    isolated = false;
    if (displayOpts.style === 'interior') {
      displayOpts.style = 'mep';
      callbacks.onStyleChange?.('mep');
    }
    applyVisibility();
    focusPoint(issue.p, 460);
    callbacks.onIssueFocus?.(issue);
  }

  function stepIssue(delta = 1) {
    if (!issues.length) return null;
    issueIndex = (issueIndex + delta + issues.length) % issues.length;
    const iss = issues[issueIndex];
    focusIssue(iss);
    return iss;
  }

  function buildWorld() {
    if (!data?.scene || !scene) return;
    disposeWorld();
    world = new THREE.Group();
    scene.add(world);

    archRiseGroup = new THREE.Group();
    furnRiseGroup = new THREE.Group();
    mepRiseGroup = new THREE.Group();
    world.add(archRiseGroup, furnRiseGroup, mepRiseGroup);

    selectedPipe = null;
    selectedObj = null;
    outlineGroup = null;
    selectionBox = null;
    isolated = false;
    issueIndex = -1;

    const s = data.scene;
    const wallH = s.wall_h || 2.95;
    const systems = data.systems || DEFAULT_SYSTEMS;
    issues = collectIssues(data.report, s);

    layerGroups = {};
    insulationGroups = {};
    supportGroups = {};
    deviceGroups = {};
    for (const key of Object.keys(systems)) {
      layerGroups[key] = new THREE.Group();
      insulationGroups[key] = new THREE.Group();
      supportGroups[key] = new THREE.Group();
      deviceGroups[key] = new THREE.Group();
      layerGroups[key].add(deviceGroups[key]);
      mepRiseGroup.add(layerGroups[key], insulationGroups[key], supportGroups[key]);
    }

    wallSolidGroup = new THREE.Group();
    wallLineGroup = new THREE.Group();
    windowDoorGroup = new THREE.Group();
    ceilingsGroup = new THREE.Group();
    indoorGroup = new THREE.Group();
    beamsGroup = new THREE.Group();
    floorInteriorGroup = new THREE.Group();
    floorBimGroup = new THREE.Group();
    roofGroup = new THREE.Group();
    furnDetailedGroup = new THREE.Group();
    furnBoxGroup = new THREE.Group();
    equipGroup = new THREE.Group();
    waterMarkerGroup = new THREE.Group();
    issueGroup = new THREE.Group();
    nightLightsGroup = new THREE.Group();

    world.add(floorInteriorGroup, floorBimGroup, indoorGroup);
    archRiseGroup.add(wallSolidGroup, wallLineGroup, windowDoorGroup, beamsGroup, roofGroup);
    furnRiseGroup.add(furnDetailedGroup, furnBoxGroup, equipGroup);
    mepRiseGroup.add(ceilingsGroup, waterMarkerGroup, issueGroup, nightLightsGroup);

    // Bounds
    const xs = (s.walls || []).flatMap(w => [w[0], w[2]]);
    const ys = (s.walls || []).flatMap(w => [w[1], w[3]]);
    if (!xs.length) {
      for (const r of s.rooms || []) for (const p of r.poly || []) { xs.push(p[0]); ys.push(p[1]); }
    }
    bounds = xs.length
      ? [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
      : [0, 0, 10, 10];
    span = Math.max(bounds[2] - bounds[0], bounds[3] - bounds[1], 4);
    baseTarget = new THREE.Vector3((bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2, 1.0);

    // Studio Plinth & BIM Grid (positioned cleanly below floor screed & sub-floor drainage so floor conduits are 100% visible)
    const gridSz = Math.ceil(span * 2.1);
    gridHelper = new THREE.GridHelper(gridSz, gridSz, paint('line'), paint('line'));
    gridHelper.rotation.x = Math.PI / 2;
    gridHelper.position.set(baseTarget.x, baseTarget.y, -0.176);
    gridHelper.material.transparent = true;
    gridHelper.material.opacity = 0.28;
    world.add(gridHelper);

    const pw = bounds[2] - bounds[0] + 0.9;
    const pd = bounds[3] - bounds[1] + 0.9;
    plinthMesh = addBox(
      [baseTarget.x, baseTarget.y, -0.22],
      [pw, pd, 0.08],
      makeMat(paint('tint'), { roughness: 0.92, metalness: 0 }),
      world
    );
    plinthMesh.castShadow = false;
    plinthMesh.receiveShadow = true;
    const px0 = baseTarget.x - pw * 0.5, px1 = baseTarget.x + pw * 0.5;
    const py0 = baseTarget.y - pd * 0.5, py1 = baseTarget.y + pd * 0.5;
    addLine(
      [[px0, py0, -0.178], [px1, py0, -0.178], [px1, py1, -0.178], [px0, py1, -0.178], [px0, py0, -0.178]],
      paint('edge'),
      world,
      0.50
    );

    // 1. Rooms: Procedural PBR wood/tile/marble floors (Interior) + Translucent floors (BIM) + Night point lights
    roomBoundsMap = new Map();
    buildWallFinishes();
    (s.rooms || []).forEach((room, i) => {
      if (!room.poly || room.poly.length < 3) return;
      const shPoly = makeShape(room.poly);
      const geomInt = new THREE.ShapeGeometry(shPoly);
      const fKind = chosenFloorKind(finishes?.floors?.[room.name], room.name);
      const meshInt = new THREE.Mesh(geomInt, getFloorMaterial(fKind, renderer));
      meshInt.position.z = -0.005;
      meshInt.receiveShadow = true;
      floorInteriorGroup.add(meshInt);

      const geomBim = new THREE.ShapeGeometry(shPoly);
      const meshBim = new THREE.Mesh(
        geomBim,
        makeMat(paint(i % 2 ? 'edge' : 'faint'), { roughness: 0.95, side: THREE.DoubleSide, transparent: true, opacity: 0.16, depthWrite: false })
      );
      meshBim.position.z = -0.004;
      meshBim.receiveShadow = true;
      floorBimGroup.add(meshBim);
      addLine([...room.poly, room.poly[0]].map(p => [p[0], p[1], -0.003]), paint('soft'), floorBimGroup, 0.5);

      const rxs = room.poly.map(p => p[0]);
      const rys = room.poly.map(p => p[1]);
      const cx = (Math.min(...rxs) + Math.max(...rxs)) / 2;
      const cy = (Math.min(...rys) + Math.max(...rys)) / 2;
      const rSpan = Math.max(Math.max(...rxs) - Math.min(...rxs), Math.max(...rys) - Math.min(...rys), 1.8);
      roomBoundsMap.set(room.name, { cx, cy, span: rSpan });

      // Warm interior point light for night mode!
      const seed = room.seed || [cx, cy];
      const pl = new THREE.PointLight(0xffdca8, 0, 7.5, 1.5);
      pl.position.set(seed[0], seed[1], Math.min(wallH - 0.35, 2.35));
      nightLightsGroup.add(pl);

      if (labelsEl) {
        const el = document.createElement('div');
        el.className = 'mep3d-room-label';
        el.addEventListener('click', () => { if (displayOpts.style === 'interior' && !riseAnim) enter(room.name); });
        el.textContent = room.name;
        labelsEl.appendChild(el);
        roomLabels.push({ el, point: new THREE.Vector3(seed[0], seed[1], 0.08), roof: false });
      }
    });

    // 2. Solid Architectural Walls (for 家装实景) + Clean Wall Lines (for 机电透视)
    const plasterMat = makeMat(0xf3f0ea, { roughness: 0.88, metalness: 0.02 });
    const loadCapMat = makeMat(paint('bearing'), { roughness: 0.85 });
    const partCapMat = makeMat(paint('wall'), { roughness: 0.85 });
    for (const ws of s.wall_solids || []) {
      if (!ws.poly || ws.poly.length < 3) continue;
      const geom = new THREE.ExtrudeGeometry(makeShape(ws.poly), { depth: wallH, bevelEnabled: false });
      const cap = ws.kind === 'wall-load' ? loadCapMat : partCapMat;
      const mesh = new THREE.Mesh(geom, [cap, plasterMat]);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      wallSolidGroup.add(mesh);
    }

    const bimWallMat = makeMat(paint('edge'), { roughness: 0.82 });
    for (const w of s.walls || []) {
      const len = Math.hypot(w[2] - w[0], w[3] - w[1]);
      if (len < 0.01) continue;
      const mesh = addBox([(w[0] + w[2]) / 2, (w[1] + w[3]) / 2, 0.48], [len, 0.04, 0.95], bimWallMat, wallLineGroup);
      mesh.rotation.z = Math.atan2(w[3] - w[1], w[2] - w[0]);
      mesh.userData.isWallSeg = true;
    }

    // 3. Framed Glass Windows (sill wall + mullions + glass!)
    const winGlassMat = new THREE.MeshPhysicalMaterial({
      color: 0xbde0ef, roughness: 0.05, transparent: true, opacity: 0.32, depthWrite: false, side: THREE.DoubleSide,
    });
    const winFrameMat = makeMat(0x4b525a, { roughness: 0.45, metalness: 0.5 });
    for (const win of s.windows || []) {
      const a = win.a, b = win.b;
      const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
      if (len < 0.3) continue;
      const cx = (a[0] + b[0]) * 0.5, cy = (a[1] + b[1]) * 0.5;
      const ang = Math.atan2(b[1] - a[1], b[0] - a[0]);
      const sill = win.sill ?? 0.9;
      const head = win.head ?? 2.35;
      const thick = win.thick || 0.2;
      const wg = new THREE.Group();
      wg.position.set(cx, cy, 0);
      wg.rotation.z = ang;
      // Sill wall below window + top header
      addBox([0, 0, sill * 0.5], [len, thick, sill], plasterMat, wg);
      if (head > sill + 0.15) {
        const gh = head - sill;
        const pane = addBox([0, 0, sill + gh * 0.5], [len - 0.04, 0.02, gh - 0.04], winGlassMat, wg);
        pane.castShadow = false;
        // Top & bottom aluminum frame + mullions
        addBox([0, 0, sill + 0.025], [len, 0.07, 0.045], winFrameMat, wg);
        addBox([0, 0, head - 0.025], [len, 0.07, 0.045], winFrameMat, wg);
        const nDiv = Math.max(1, Math.round(len / 0.85));
        for (let k = 0; k <= nDiv; k++) {
          const lx = -len * 0.5 + (k * len) / nDiv;
          addBox([lx, 0, sill + gh * 0.5], [0.045, 0.07, gh], winFrameMat, wg);
        }
      }
      windowDoorGroup.add(wg);
    }

    // 4. Clickable Animated Hinged & Sliding 3D Doors!
    const woodDoorMat = makeMat(0xefe6d8, { roughness: 0.52 });
    const entryDoorMat = makeMat(0x694d39, { roughness: 0.48 });
    const handleMat = makeMat(0xcfd4d9, { metalness: 0.85, roughness: 0.22 });
    for (const dr of s.layout_doors || []) {
      if (!dr.at || dr.type === 'none') continue;
      const w = Math.max(0.6, Math.min(2.6, dr.width || 0.86));
      const dh = 2.08;
      if (dr.type === 'slide') {
        const horiz = dr.hinge === 'W' || dr.hinge === 'E';
        const sg = new THREE.Group();
        sg.position.set(dr.at[0], dr.at[1], 0);
        if (!horiz) sg.rotation.z = Math.PI / 2;
        const pw = w * 0.54;
        [[-1, -0.02], [1, 0.02]].forEach(([sd, off]) => {
          const px = sd < 0 ? -w * 0.5 + pw * 0.5 : w * 0.5 - pw * 0.5;
          const p = addBox([px, off, dh * 0.5], [pw, 0.02, dh], winGlassMat, sg);
          p.castShadow = false;
          addBox([px, off, 0.025], [pw, 0.045, 0.05], winFrameMat, sg);
          addBox([px, off, dh - 0.025], [pw, 0.045, 0.05], winFrameMat, sg);
          [-1, 1].forEach(e => addBox([px + e * pw * 0.5, off, dh * 0.5], [0.04, 0.045, dh], winFrameMat, sg));
        });
        windowDoorGroup.add(sg);
      } else {
        const horiz = dr.hinge === 'W' || dr.hinge === 'E';
        const hx = dr.at[0] + (dr.hinge === 'W' ? -w * 0.5 : dr.hinge === 'E' ? w * 0.5 : 0);
        const hy = dr.at[1] + (dr.hinge === 'S' ? -w * 0.5 : dr.hinge === 'N' ? w * 0.5 : 0);
        const pivot = new THREE.Group();
        pivot.position.set(hx, hy, 0);
        const isEntry = /入户/.test(dr.label || '');
        const leaf = addBox([w * 0.5, 0, dh * 0.5], [w, 0.044, dh], isEntry ? entryDoorMat : woodDoorMat, pivot);
        // Sleek double-sided brushed-metal lever handle (proper real-world scale in meters!)
        const rose = addBox([w - 0.085, 0, 1.0], [0.044, 0.068, 0.044], handleMat, pivot);
        const levA = addBox([w - 0.135, 0.052, 1.0], [0.115, 0.016, 0.018], handleMat, pivot);
        const levB = addBox([w - 0.135, -0.052, 1.0], [0.115, 0.016, 0.018], handleMat, pivot);

        // Closed & open angles in CAD XY plane
        const closedAng = dr.hinge === 'W' ? 0 : dr.hinge === 'E' ? Math.PI : dr.hinge === 'S' ? Math.PI / 2 : -Math.PI / 2;
        const openVec = { N: Math.PI / 2, S: -Math.PI / 2, E: 0, W: Math.PI }[dr.open] ?? Math.PI / 2;
        let dAng = openVec - closedAng;
        while (dAng > Math.PI) dAng -= Math.PI * 2;
        while (dAng < -Math.PI) dAng += Math.PI * 2;
        const openAng = closedAng + dAng * 0.72; // partially open 65° looks inviting & natural!
        const doorRec = { pivot, aClosed: closedAng, aOpen: openAng, cur: isEntry ? closedAng : openAng, open: !isEntry };      // the front door is shut
        pivot.rotation.z = doorRec.cur;
        for (const part of [leaf, rose, levA, levB]) {
          part.userData.door = doorRec;
          pickable.push(part);
        }
        animatedDoors.push(doorRec);
        windowDoorGroup.add(pivot);
      }
    }

    // 5. Ceilings, Beams, Roof Slabs, Headers & Columns
    const plaster = makeMat(paint('sheet'), { roughness: 0.96, metalness: 0, side: THREE.DoubleSide });
    const slab = new THREE.Mesh(new THREE.PlaneGeometry(span * 1.06, span * 1.06), plaster);
    slab.position.set(baseTarget.x, baseTarget.y, wallH);
    indoorGroup.add(slab);
    for (const c of s.ceilings || []) {
      if (!c.level || c.level > wallH - 0.02 || ['open', 'unknown'].includes(c.kind) || !c.poly?.length) continue;
      const panel = new THREE.Mesh(new THREE.ExtrudeGeometry(makeShape(c.poly, c.holes), { depth: wallH - c.level, bevelEnabled: false }), plaster);
      panel.position.z = c.level;
      indoorGroup.add(panel);
    }
    // the wall goes on above doors and windows
    for (const h of s.roof?.headers || []) {
      if (!h.poly?.length || h.bottom == null) continue;
      const over = new THREE.Mesh(new THREE.ExtrudeGeometry(makeShape(h.poly), { depth: wallH - h.bottom, bevelEnabled: false }), plasterMat);
      over.position.z = h.bottom;
      indoorGroup.add(over);
    }
    for (const w of s.windows || []) {
      const head = w.head ?? 2.35, long = Math.hypot(w.b[0] - w.a[0], w.b[1] - w.a[1]);
      if (long < 0.3 || head > wallH - 0.02) continue;
      const over = new THREE.Mesh(new THREE.BoxGeometry(long, w.thick || 0.2, wallH - head), plasterMat);
      over.position.set((w.a[0] + w.b[0]) / 2, (w.a[1] + w.b[1]) / 2, (wallH + head) / 2);
      over.rotation.z = Math.atan2(w.b[1] - w.a[1], w.b[0] - w.a[0]);
      indoorGroup.add(over);
    }
    for (const mesh of indoorGroup.children) mesh.castShadow = mesh.receiveShadow = true;
    for (const c of s.ceilings || []) {
      if (!c.level || c.kind === 'open' || c.kind === 'unknown' || !c.poly?.length) continue;
      const gg = new THREE.ShapeGeometry(makeShape(c.poly, c.holes));
      const mesh = new THREE.Mesh(
        gg,
        makeMat(paint('glass'), { transparent: true, opacity: 0.07, side: THREE.DoubleSide, depthWrite: false })
      );
      mesh.position.z = c.level;
      ceilingsGroup.add(mesh);
      for (const poly of [c.poly, ...(c.holes || [])]) {
        if (poly?.length >= 3) addLine([...poly, poly[0]].map(p => [p[0], p[1], c.level]), paint('glass'), ceilingsGroup, 0.5);
      }
    }
    for (const b of s.beams || []) {
      const bottom = b.bottom ?? b.preview_bottom;
      if (bottom == null || !b.poly?.length) continue;
      const geom = new THREE.ExtrudeGeometry(makeShape(b.poly), { depth: Math.max(0.05, (b.top || wallH) - bottom), bevelEnabled: false });
      const mesh = new THREE.Mesh(geom, makeMat(0xd4a359, { transparent: true, opacity: 0.24, depthWrite: false }));
      mesh.position.z = bottom;
      mesh.userData = { element: b, key: `beam:${b.id}` };
      beamsGroup.add(mesh);
      pickable.push(mesh);
      const wire = new THREE.LineSegments(new THREE.EdgesGeometry(geom), new THREE.LineBasicMaterial({ color: 0xe6b86a, transparent: true, opacity: 0.45 }));
      wire.position.z = bottom;
      beamsGroup.add(wire);
    }
    const roof = s.roof || { slabs: [], headers: [] };
    for (const slab of roof.slabs || []) {
      if (slab.slab == null || !slab.poly?.length) continue;
      const isDrop = slab.slab < wallH - 0.05;
      if (!isDrop) {
        addLine([...slab.poly, slab.poly[0]].map(p => [p[0], p[1], slab.slab]), 0x5c7c9a, roofGroup, 0.25);
        continue;
      }
      const gg = new THREE.ShapeGeometry(makeShape(slab.poly));
      const mesh = new THREE.Mesh(gg, makeMat(0xf59e0b, { transparent: true, opacity: 0.14, side: THREE.DoubleSide, depthWrite: false }));
      mesh.position.z = slab.slab;
      roofGroup.add(mesh);
      addLine([...slab.poly, slab.poly[0]].map(p => [p[0], p[1], slab.slab]), 0xfbbf24, roofGroup, 0.55);
    }
    for (const h of roof.headers || []) {
      if (h.bottom == null || h.top == null || !h.poly?.length) continue;
      const geom = new THREE.ExtrudeGeometry(makeShape(h.poly), { depth: Math.max(0.05, h.top - h.bottom), bevelEnabled: false });
      const mesh = new THREE.Mesh(geom, makeMat(0x8da6bf, { transparent: true, opacity: 0.16, depthWrite: false }));
      mesh.position.z = h.bottom;
      mesh.userData = { element: h, key: `hdr:${h.id}` };
      roofGroup.add(mesh);
      pickable.push(mesh);
    }
    for (const col of s.columns || []) {
      if (!col.poly?.length) continue;
      const geom = new THREE.ExtrudeGeometry(makeShape(col.poly), { depth: wallH, bevelEnabled: false });
      const mesh = new THREE.Mesh(geom, makeMat(0x394b63, { roughness: 0.85 }));
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      mesh.userData = { element: col, key: `col:${col.id}` };
      archRiseGroup.add(mesh);
      columnMeshes.push(mesh);
      pickable.push(mesh);
    }

    // 6. Detailed Procedural 3D Furniture (for 家装实景) + Translucent Reference Volumes (for 机电透视)
    for (const f of s.furniture || []) {
      // Detailed procedural interior model
      if (f.at_m && f.w_m && f.d_m) {
        const det = buildAtlasFurniture(f);
        det.traverse(o => {
          if (o.isMesh) {
            o.userData.element = f;
            o.userData.key = `furn:${f.id}`;
            pickable.push(o);
          }
        });
        furnDetailedGroup.add(det);
      }
      // Translucent BIM bounding box (only for non-builtin collision items)
      if (f.poly?.length && f.height && f.check !== false) {
        const geom = new THREE.ExtrudeGeometry(makeShape(f.poly), { depth: f.height, bevelEnabled: false });
        const mesh = new THREE.Mesh(geom, makeMat(0x7c97b8, { transparent: true, opacity: 0.16, depthWrite: false }));
        mesh.userData = { element: f, key: `furn:${f.id}` };
        furnBoxGroup.add(mesh);
        pickable.push(mesh);
        const wire = new THREE.LineSegments(new THREE.EdgesGeometry(geom), new THREE.LineBasicMaterial({ color: 0x94b2d4, transparent: true, opacity: 0.32 }));
        furnBoxGroup.add(wire);
      }
    }

    // Equipment boxes (DB-01, DB-02, WH-01 with procedural gas water heater!)
    for (const eq of s.equipment || []) {
      if (!eq.p || !eq.size) continue;
      const ef = Array.isArray(eq.facing) && eq.facing.length >= 2 ? eq.facing : null;
      const efLen = ef ? Math.hypot(ef[0], ef[1]) : 0;
      if (eq.id === 'WH-01') {
        const rotDeg = efLen > 1e-4 ? (Math.atan2(ef[0] / efLen, -ef[1] / efLen) * 180) / Math.PI : 0;
        const wh = buildAtlasFurniture({ type: 'waterheater', at_m: [eq.p[0], eq.p[1]], w_m: 0.38, d_m: 0.22, rot_deg: rotDeg, height: 0.6 });
        wh.traverse(o => {
          if (o.isMesh) { o.userData.element = eq; o.userData.key = `eq:${eq.id}`; pickable.push(o); }
        });
        equipGroup.add(wh);
      } else {
        const col = eq.system === 'data' ? 0xb78bfa : 0xffad4d;
        // Align box width along wall & depth normal to wall (handles horizontal, vertical, and angled walls!)
        const alongW = Math.max(eq.size[0], eq.size[1]);
        const depthN = Math.min(eq.size[0], eq.size[1]);
        const drawSize = efLen > 1e-4 ? [alongW, depthN, eq.size[2]] : eq.size;
        const mesh = addBox(eq.p, drawSize, makeMat(col, { transparent: true, opacity: 0.82 }), equipGroup);
        if (efLen > 1e-4) {
          mesh.rotation.z = Math.atan2(ef[1] / efLen, ef[0] / efLen) - Math.PI / 2;
        }
        mesh.userData = { element: eq, key: `eq:${eq.id}` };
        pickable.push(mesh);
      }
    }

    // 7. 3D MEP Pipes, Insulation, Supports, Junction Boxes, Electrical Devices & Issue Beacons
    for (const p of s.pipes || []) {
      const sysKey = p.system in layerGroups ? p.system : 'cold';
      const colorHex = systemPaint(sysKey);
      const isPreview = p.status === 'preview';
      const isExisting = p.scope === 'existing';
      const rPipe = Math.max(0.008, (p.outer_mm || 20) / 2000);
      const pipeMat = makeMat(colorHex, {
        roughness: isExisting ? 0.75 : 0.35,
        metalness: isExisting ? 0.1 : 0.25,
        transparent: isPreview || isExisting,
        opacity: isPreview ? 0.42 : isExisting ? 0.55 : 0.96,
      });
      const pts = p.points || [];
      for (let i = 0; i < pts.length - 1; i++) {
        const cyl = addCylinder(pts[i], pts[i + 1], rPipe, pipeMat, layerGroups[sysKey]);
        if (cyl) { cyl.userData = { pipe: p }; pickable.push(cyl); }
        if (i > 0) addSphere(pts[i], rPipe * 1.002, pipeMat, layerGroups[sysKey]);
      }
      if ((p.insulation_mm || 0) > 0 && !isPreview) {
        const rIns = rPipe + p.insulation_mm / 1000;
        const insMat = makeMat(colorHex, { transparent: true, opacity: 0.20, depthWrite: false });
        for (let i = 0; i < pts.length - 1; i++) addCylinder(pts[i], pts[i + 1], rIns, insMat, insulationGroups[sysKey]);
      }
    }

    const rodMat = makeMat(0xcbd5e1, { metalness: 0.65, roughness: 0.35 });
    for (const sup of s.supports || []) {
      const sysKey = sup.system in supportGroups ? sup.system : 'cold';
      const grp = supportGroups[sysKey];
      const rRing = Math.max(0.015, (sup.radius_m || 0.015) + 0.004);
      const ring = new THREE.Mesh(sharedRing, rodMat);
      ring.position.copy(vec3(sup.p));
      ring.scale.setScalar(rRing);
      grp.add(ring);
      if (sup.anchor_z != null && sup.anchor_z > sup.p[2] + 0.02) {
        addCylinder([sup.p[0], sup.p[1], sup.p[2] + rRing], [sup.p[0], sup.p[1], sup.anchor_z], 0.004, rodMat, grp);
      }
    }

    const jbMat = makeMat(0xfde047, { transparent: true, opacity: 0.68 });
    for (const jb of s.junction_boxes || []) {
      if (!jb.p || !jb.size) continue;
      const mesh = addBox(jb.p, jb.size, jbMat, deviceGroups.lighting || mepRiseGroup);
      mesh.userData = { element: jb, key: `jb:${jb.id}` };
      pickable.push(mesh);
    }

    const termById = new Map((s.terminals || []).map(t => [t.id, t]));
    const devRendered = new Set();
    for (const d of s.electrical_devices || []) {
      const t = termById.get(d.terminal);
      if (!t) continue;
      const grp = deviceGroups[t.system] || layerGroups[t.system] || mepRiseGroup;
      addElectricalDevice(d, t, grp);
      devRendered.add(t.id);
    }
    for (const t of s.terminals || []) {
      if (devRendered.has(t.id) || !t.p) continue;
      const sysKey = t.system || 'cold';
      const colorHex = systemPaint(sysKey);
      const grp = (sysKey === 'cold' || sysKey === 'hot' || sysKey === 'drain')
        ? waterMarkerGroup
        : (deviceGroups[sysKey] || layerGroups[sysKey] || mepRiseGroup);
      const r = t.role === 'source' || t.role === 'sink' ? 0.044 : 0.030;
      const m = makeMat(colorHex, { emissive: colorHex, emissiveIntensity: 0.28 });
      const mesh = t.role === 'source' || t.role === 'sink'
        ? addBox(t.p, [r * 1.9, r * 1.9, r * 1.9], m, grp)
        : addSphere(t.p, r, m, grp);
      mesh.userData = { element: t, key: `pt:${t.id}` };
      pickable.push(mesh);
    }

    for (const iss of issues) {
      if (!iss.p) continue;
      const isErr = iss.severity === 'error';
      const m = makeMat(isErr ? 0xff4d6d : 0xfbbf24, {
        emissive: isErr ? 0xe11d48 : 0xd97706,
        emissiveIntensity: 0.7,
        transparent: true,
        opacity: 0.88,
      });
      const sp = addSphere(iss.p, isErr ? 0.075 : 0.055, m, issueGroup);
      sp.userData = { issue: iss };
      pickable.push(sp);
    }

    applyWallHeight();
    applyExplode();
    applyGrow();
    applyVisibility();
    if (!hasInitialCamera && !riseAnim) {
      fitView(false, false);
      hasInitialCamera = true;
    }
  }

  function resize() {
    if (!renderer || !camera || !holder) return;
    const w = holder.clientWidth, h = holder.clientHeight;
    if (w < 10 || h < 10) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }

  function stepMove(dt) {
    const mv = new THREE.Vector3();
    for (const k of pressedKeys) {
      const d = MOVE_MAP[k];
      if (d) mv.add(new THREE.Vector3(d[0], d[1], d[2]));
    }
    if (!mv.lengthSq()) return;
    if (walkMode) {
      const fwd = new THREE.Vector3(Math.sin(walkYaw), Math.cos(walkYaw), 0);
      const right = new THREE.Vector3(Math.cos(walkYaw), -Math.sin(walkYaw), 0);
      const spd = (boost ? 4.2 : 2.1) * dt;
      camera.position.addScaledVector(fwd, mv.y * spd).addScaledVector(right, mv.x * spd);
      camera.position.z = EYE;
      updateWalkLook();
      return;
    }
    const ahead = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion); ahead.z = 0;
    const right = new THREE.Vector3(1, 0, 0).applyQuaternion(camera.quaternion); right.z = 0;
    if (ahead.lengthSq() < 1e-8 || right.lengthSq() < 1e-8) return;
    ahead.normalize(); right.normalize();
    const speed = THREE.MathUtils.clamp(camera.position.distanceTo(controls.target) * 0.9, 0.5, 14) * (boost ? 3 : 1);
    const delta = right.multiplyScalar(mv.x).add(ahead.multiplyScalar(mv.y)).add(new THREE.Vector3(0, 0, mv.z)).multiplyScalar(speed * dt);
    const next = controls.target.clone().add(delta);
    const pad = span * 0.6;
    next.x = THREE.MathUtils.clamp(next.x, bounds[0] - pad, bounds[2] + pad);
    next.y = THREE.MathUtils.clamp(next.y, bounds[1] - pad, bounds[3] + pad);
    next.z = THREE.MathUtils.clamp(next.z, -0.6, (data?.scene?.wall_h ?? 3.05) + 1.6);
    delta.copy(next).sub(controls.target);
    camera.position.add(delta);
    controls.target.add(delta);
  }

  function tick() {
    if (!running) { rafId = 0; return; }
    rafId = requestAnimationFrame(tick);
    const now = performance.now();
    const dt = Math.min(0.05, (now - lastFrame) / 1000);
    lastFrame = now;

    // 1. Staged Rise-Up / Flatten-Down Transition Animation
    if (riseAnim) {
      const elapsed = now - riseAnim.tStart;
      if (elapsed >= 0) {
        const rawT = clamp01(elapsed / riseAnim.dur);
        if (!riseAnim.reverse) {
          camTween(riseAnim.A, riseAnim.B, easeInOut(clamp01(rawT / 0.86)));
          wallGrow = easeInOut(clamp01((rawT - 0.06) / 0.50));
          furnGrow = easeInOut(clamp01((rawT - 0.36) / 0.48));
          mepGrow = easeInOut(clamp01((rawT - 0.64) / 0.36));
        } else {
          camTween(riseAnim.A, riseAnim.B, easeInOut(clamp01((rawT - 0.12) / 0.88)));
          mepGrow = 1 - easeInOut(clamp01(rawT / 0.32));
          furnGrow = 1 - easeInOut(clamp01((rawT - 0.08) / 0.42));
          wallGrow = 1 - easeInOut(clamp01((rawT - 0.25) / 0.55));
        }
        applyGrow();
        if (rawT >= 1) {
          const done = riseAnim.onDone;
          riseAnim = null;
          done?.();
        }
      }
    } else if (fly) {
      const k = clamp01((now - fly.t0) / fly.ms);
      camTween(fly.A, fly.B, easeInOut(k));
      if (k >= 1) fly = null;
    } else if (pressedKeys.size && data?.scene) {
      stepMove(dt);
    }

    // 2. Smooth door swing animation (click any door to open/close!)
    for (const d of animatedDoors) {
      const target = d.open ? d.aOpen : d.aClosed;
      if (Math.abs(target - d.cur) > 0.002) {
        d.cur += (target - d.cur) * Math.min(1, dt * 8);
        d.pivot.rotation.z = d.cur;
      }
    }

    if (!walkMode && !riseAnim) controls.update();

    // 3. Projected room labels
    const w = holder?.clientWidth || 0, h = holder?.clientHeight || 0;
    if (w > 10 && h > 10 && roomLabels.length) {
      for (const r of roomLabels) {
        if (r.el.hidden) continue;
        const proj = r.point.clone().project(camera);
        if (proj.z >= 1 || proj.x < -1.1 || proj.x > 1.1 || proj.y < -1.1 || proj.y > 1.1) {
          r.el.style.display = 'none';
        } else {
          r.el.style.display = '';
          r.el.style.left = `${((proj.x + 1) * 0.5) * w}px`;
          r.el.style.top = `${((-proj.y + 1) * 0.5) * h}px`;
        }
      }
    }

    renderer.render(scene, camera);
  }

  function pickAt(event) {
    if (!renderer || !camera || !pickable.length) return null;
    const rect = renderer.domElement.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const mouse = new THREE.Vector2(
      ((event.clientX - rect.left) / rect.width) * 2 - 1,
      -((event.clientY - rect.top) / rect.height) * 2 + 1
    );
    const ray = new THREE.Raycaster();
    ray.setFromCamera(mouse, camera);
    const hits = ray.intersectObjects(pickable).filter(h => {
      let o = h.object;
      while (o) { if (!o.visible) return false; o = o.parent; }
      return true;
    });
    // In the transparent MEP view a cupboard can be closer than the visible socket.
    if (displayOpts.style === 'mep') {
      const service = hits.find(({object}) => object.userData.pipe || object.userData.key?.startsWith('pt:') || object.userData.issue);
      if (service) return service.object.userData;
    }
    return hits[0]?.object?.userData || null;
  }

  /** The place on the plan under the pointer, whatever is seen there first. */
  function floorAt(event) {
    const rect = renderer.domElement.getBoundingClientRect(), ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2((event.clientX - rect.left) / rect.width * 2 - 1, 1 - (event.clientY - rect.top) / rect.height * 2), camera);
    const seen = ray.intersectObjects([floorInteriorGroup, archRiseGroup, furnRiseGroup], true).find(h => {
      for (let o = h.object; o; o = o.parent) if (!o.visible) return false;
      return h.object.isMesh;
    });
    return seen ? [seen.point.x, seen.point.y] : null;
  }

  function mount(containerEl, labelContainerEl, cbs = {}) {
    callbacks = cbs;
    if (renderer && holder === containerEl) { resize(); return; }
    holder = containerEl;
    labelsEl = labelContainerEl;

    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(FOV, 1, 0.04, 300);
    camera.up.set(0, 0, 1);

    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.08;
    holder.replaceChildren(renderer.domElement);

    controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.minPolarAngle = 0.02;
    controls.maxPolarAngle = Math.PI / 2 - 0.025;
    controls.minDistance = 0.35;
    controls.maxDistance = 100;
    controls.screenSpacePanning = true;

    hemiLight = new THREE.HemisphereLight(0xfff9f0, 0xb8a68e, 1.25);
    scene.add(hemiLight);
    sunLight = new THREE.DirectionalLight(0xfff1dc, 2.45);
    sunLight.position.set(5, -7, 17);
    sunLight.castShadow = true;
    sunLight.shadow.mapSize.set(2048, 2048);
    sunLight.shadow.camera.left = -22; sunLight.shadow.camera.right = 22;
    sunLight.shadow.camera.top = 22; sunLight.shadow.camera.bottom = -22;
    sunLight.shadow.normalBias = 0.025; sunLight.shadow.bias = -0.0004;
    scene.add(sunLight);
    fillLight = new THREE.DirectionalLight(0xd6e8f7, 0.85);
    fillLight.position.set(-9, 6, 10);
    scene.add(fillLight);

    resizeObserver = new ResizeObserver(resize);
    resizeObserver.observe(holder);
    resize();

    let pointerDownPos = null;
    let walkLookDrag = null;
    renderer.domElement.addEventListener('pointerdown', e => {
      pointerDownPos = [e.clientX, e.clientY];
      fly = null;
      if (walkMode && e.button === 0) {
        walkLookDrag = { x: e.clientX, y: e.clientY };
      }
    });
    renderer.domElement.addEventListener('pointermove', e => {
      if (walkMode && walkLookDrag) {
        walkYaw += (e.clientX - walkLookDrag.x) * 0.0045;
        walkPitch = THREE.MathUtils.clamp(walkPitch - (e.clientY - walkLookDrag.y) * 0.0035, -0.7, 0.7);
        walkLookDrag = { x: e.clientX, y: e.clientY };
        updateWalkLook();
      }
    });
    renderer.domElement.addEventListener('wheel', () => { fly = null; }, { passive: true });
    renderer.domElement.addEventListener('pointerup', e => {
      if (walkLookDrag && walkMode) callbacks.onEye?.(eye());
      walkLookDrag = null;
      if (riseAnim || !pointerDownPos || Math.hypot(e.clientX - pointerDownPos[0], e.clientY - pointerDownPos[1]) > 5 || e.button !== 0) return;
      const hit = pickAt(e);
      if (hit?.door && walkMode) {
        hit.door.open = !hit.door.open;
        return;
      }
      if (displayOpts.style === 'interior') {              // a click on the finished home: stand there
        const place = floorAt(e), at = place && footing(...place);
        if (at) stand({ x: at.x, y: at.y, yaw: walkMode ? walkYaw : bestView(at.x, at.y), pitch: walkMode ? walkPitch : -0.06 });
        else callbacks.onMiss?.();
        return;
      }
      if (hit?.pipe) selectPipe(hit.pipe);
      else if (hit?.element) selectObject(hit.element, hit.key);
      else if (hit?.issue) focusIssue(hit.issue);
      else {
        selectedPipe = null; selectedObj = null; isolated = false;
        clearHighlight(); applyVisibility(); callbacks.onSelect?.(null);
      }
    });
    renderer.domElement.addEventListener('dblclick', e => {
      if (riseAnim || displayOpts.style === 'interior') return;
      const hit = pickAt(e);
      if (hit?.pipe) {
        selectPipe(hit.pipe);
        const pts = hit.pipe.points || [];
        if (pts.length) focusPoint(pts[Math.floor(pts.length / 2)]);
      } else if (hit?.element) {
        selectObject(hit.element, hit.key);
        if (hit.element.p) focusPoint(hit.element.p);
      } else if (hit?.issue) {
        focusIssue(hit.issue);
      } else {
        fitView(false, true);
      }
    });

    window.addEventListener('keydown', e => {
      if (!running || e.isComposing || e.target?.isContentEditable) return;
      const tag = e.target?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      boost = e.shiftKey;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (MOVE_MAP[e.code]) { pressedKeys.add(e.code); fly = null; e.preventDefault(); return; }
      if (e.code === 'Digit1' || e.code === 'KeyR') { fitView(false, true); e.preventDefault(); }
      else if (e.code === 'Digit2') { fitView(true, true); e.preventDefault(); }
      else if (e.code === 'Digit0') { fitView(false, true); e.preventDefault(); }
      else if (e.code === 'BracketRight') { stepIssue(1); e.preventDefault(); }
      else if (e.code === 'BracketLeft') { stepIssue(-1); e.preventDefault(); }
      else if (e.code === 'KeyI' && selectedPipe) { toggleIsolate(); e.preventDefault(); }
      else if (e.code === 'Escape') {
        if (walkMode) { setWalkMode(false); e.preventDefault(); return; }
        selectedPipe = null; selectedObj = null; isolated = false;
        clearHighlight(); applyVisibility(); callbacks.onSelect?.(null);
      }
    });
    window.addEventListener('keyup', e => {
      boost = e.shiftKey;
      if (pressedKeys.delete(e.code) && !pressedKeys.size && walkMode) callbacks.onEye?.(eye());
    });
    window.addEventListener('blur', () => { pressedKeys.clear(); boost = false; });
  }

  function setActive(on) {
    running = Boolean(on && renderer);
    if (running) {
      resize();
      lastFrame = performance.now();
      if (!rafId) tick();
    } else if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
  }

  function loadData(payload, opts = {}) {
    if (opts.resetCamera) hasInitialCamera = false;
    data = payload;
    if (scene) buildWorld();
  }

  /** Tiles and panels on the walls, exactly as far up as they were pulled, with doorways and windows left out. */
  function buildWallFinishes() {
    const [ox, oy] = data?.scene?.provenance?.origin_mm || [0, 0];
    for (const f of finishes?.faces || []) {
      const [ax, ay] = f.a, len = Math.hypot(f.b[0] - ax, f.b[1] - ay), ux = (f.b[0] - ax) / len, uy = (f.b[1] - ay) / len;
      const holes = [...f.doors.map(d => [d.from, d.from + d.width, 0, f.doorHeight]), ...f.windows.map(w => [w.from, w.from + w.width, w.sill, w.sill + w.height])];
      const cuts = [...new Set([0, f.length, ...holes.flatMap(h => [h[0], h[1]])])].filter(v => v >= 0 && v <= f.length).sort((a, b) => a - b);
      const pos = [], uv = [], index = [];
      const quad = (u0, u1, z0, z1) => {
        const n = pos.length / 3;
        for (const [u, z] of [[u0, z0], [u1, z0], [u1, z1], [u0, z1]]) {
          pos.push((ax - ox) / 1000 + ux * u + f.inward[0] * 0.012, (ay - oy) / 1000 + uy * u + f.inward[1] * 0.012, z);
          uv.push(u, z);
        }
        index.push(n, n + 1, n + 2, n, n + 2, n + 3);
      };
      for (let i = 0; i + 1 < cuts.length; i++) {
        const mid = (cuts[i] + cuts[i + 1]) / 2;
        let z = 0;
        for (const [, , low, high] of holes.filter(h => h[0] < mid && h[1] > mid).sort((a, b) => a[2] - b[2])) {
          if (Math.min(low, f.height) > z + 0.01) quad(cuts[i], cuts[i + 1], z, Math.min(low, f.height));
          z = Math.max(z, high);
        }
        if (f.height > z + 0.01) quad(cuts[i], cuts[i + 1], z, f.height);
      }
      if (!index.length) continue;
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
      geometry.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
      geometry.setIndex(index);
      geometry.computeVertexNormals();
      const mesh = new THREE.Mesh(geometry, getFloorMaterial(f.mat === 'panel' ? 'panel' : `wall${f.size}`, renderer));
      mesh.receiveShadow = true;
      wallSolidGroup.add(mesh);
    }
  }

  /** { floors: { room name: { mat, size } }, faces: [wall faces in tiles or panels] } - used by the next loadData() */
  function setFinishes(next) { finishes = next; }

  function setLayerMask(mask) {
    Object.assign(layerMask, mask || {});
    applyVisibility();
  }

  function setDisplayOptions(patch) {
    Object.assign(displayOpts, patch || {});
    if ('wallHeight' in (patch || {})) applyWallHeight();
    if ('explode' in (patch || {})) applyExplode();
    applyVisibility();
  }

  function toggleIsolate() {
    if (!selectedPipe) return false;
    isolated = !isolated;
    applyVisibility();
    return isolated;
  }

  function capturePng(title = '三维家装与机电') {
    if (!renderer || !scene || !camera || !holder) return null;
    renderer.render(scene, camera);
    const out = document.createElement('canvas');
    out.width = renderer.domElement.width;
    out.height = renderer.domElement.height;
    const ctx = out.getContext('2d');
    ctx.fillStyle = displayOpts.night ? '#0a1220' : '#101c2d';
    ctx.fillRect(0, 0, out.width, out.height);
    ctx.drawImage(renderer.domElement, 0, 0);
    const scale = out.width / Math.max(1, holder.clientWidth);
    ctx.scale(scale, scale);
    ctx.fillStyle = '#eaf4ff';
    ctx.font = '600 16px system-ui, sans-serif';
    ctx.fillText(`橘园 · ${title}`, 20, 32);
    return out.toDataURL('image/png');
  }

  function reset() {
    hasInitialCamera = false;
    data = null;
    issues = [];
    selectedPipe = null;
    selectedObj = null;
    isolated = false;
    walkMode = false;
    riseAnim = null;
    fly = null;
    wallGrow = 1; furnGrow = 1; mepGrow = 1;
    displayOpts.explode = false;
    displayOpts.style = 'interior';
    displayOpts.night = false;
    disposeWorld();
    setActive(false);
  }

  return {
    DEFAULT_SYSTEMS,
    systemPaint,
    collectIssues,
    toSimp,
    mount,
    loadData,
    setActive,
    setLayerMask,
    setFinishes,
    setDisplayOptions,
    playRiseTransition,
    playFlattenTransition,
    setWalkMode,
    isWalkMode: () => walkMode,
    getStyle: () => displayOpts.style,
    setView: mode => fitView(mode === 'top', true),
    focusRoom,
    focusPoint,
    focusIssue,
    stepIssue,
    toggleIsolate,
    highlightQuantity,
    highlightedQuantity: () => quantityKey,
    roomAt,
    footing,
    stand,
    /** Draw the finished home for a picture: draw(renderer, scene) with full walls and ceilings; the view of the user stays. */
    shoot(night, draw) {
      if (!data?.scene?.rooms?.length || !renderer || riseAnim) throw new Error('请等房间模型就绪。');
      const options = { ...displayOpts }, size = renderer.getSize(new THREE.Vector2()), ratio = renderer.getPixelRatio();
      const hidden = [gridHelper, outlineGroup, selectionBox, plinthMesh].filter(Boolean), flags = hidden.map(o => o.visible);
      try {
        shooting = true;
        setDisplayOptions({ style: 'interior', night, issues: false, xray: false, wallHeight: data.scene.wall_h || 2.95, explode: false, devices: true, furniture: true });
        hidden.forEach(o => { o.visible = false; });
        renderer.setPixelRatio(1);
        return draw(renderer, scene);
      } finally {
        shooting = false;
        renderer.setRenderTarget(null);
        renderer.setPixelRatio(ratio);
        renderer.setSize(size.x, size.y, false);
        setDisplayOptions(options);
        hidden.forEach((o, i) => { o.visible = flags[i]; });
        renderer.render(scene, camera);
      }
    },
    capturePng,
    reset,
    getIssues: () => issues,
  };
})();

window.Mep3D = Mep3D;
export default Mep3D;
