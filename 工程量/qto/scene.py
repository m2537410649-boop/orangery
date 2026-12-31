"""3D 檢查頁（使用者 2026-10-25：平面上看似正確的，立體會不會出問題）：一份 HTML，瀏覽器打開就能轉著看。

畫什麼：牆（半透明）、房間地面和房名、冷熱水管（吊頂內冷管 CEILING_RUN_H、熱管在它上方 HOT_UP —— GB 50242 上下平行時熱管在上）、
陽台地下管（離地 FLOOR_Z）、出水口立管（吊頂轉下 / 地面轉上到出水口高度）、陽台轉下牆、吊卡和管卡、潔具（有的話）、原圖的管（可關）。
座標：平面 (x, y) mm -> three.js (x, -y)，高度朝上；全部換成 m，原點移到平面左下角。
"""
import json, math
import rules
from . import water, takeoff_water as tw

HOT_UP = rules.HOT_UP; FLOOR_Z, WALL_H = 30, 2800
FIX_H = {'淋浴': 2000, '台盆': 850, '马桶': 400, '厨房水槽': 850, '洗衣机': 850, '浴缸': 550}


def _z(kind, zone): return FLOOR_Z if zone == 'low' else rules.CEILING_RUN_H + (HOT_UP if kind == 'hot' else 0)


def build(name, walls, R, outs, NB, NA=None, title='', ceil=None, probs=(), architecture=None):
    xs = [p[0] for s in walls for p in s]; ys = [p[1] for s in walls for p in s]
    ox, oy = min(xs), min(ys)
    T = lambda p, z=0: [round((p[0] - ox) / 1000, 3), round((p[1] - oy) / 1000, 3), round(z / 1000, 3)]
    S = {'name': name, 'title': title, 'wall_h': WALL_H / 1000, 'ceil': rules.CEILING_RUN_H / 1000,
         'walls': [T(a) [:2] + T(b)[:2] for a, b in walls],
         'rooms': [{'name': r['name'], 'poly': [T(p)[:2] for p in r['poly']], 'seed': T(r['seed'])[:2], 'S': r['S'],
                    'geo_S':r.get('geo_S'),'source':r.get('src',''),'unconfirmed':r.get('unconfirmed',False),
                    'boundary_unconfirmed':r.get('boundary_unconfirmed',False)} for r in R.rooms if r.get('poly')],
         'pipes': [], 'clamps': [], 'outlets': [], 'fixtures': [], 'nodes': []}
    if ceil: S['wall_h']=max((c['slab'] for c in ceil.rooms),default=WALL_H)/1000
    def net(N, tag):
        for k in ('cold', 'hot'):
            for zone in ('top', 'low'):
                z = _z(k, zone)
                for a, b in N['zones'][k][zone]: S['pipes'].append({'kind': k, 'zone': zone, 'set': tag, 'a': T(a, z), 'b': T(b, z)})
        for k, p in N['trans']:                                  # 陽台：吊頂轉下牆到地面（上下各一個彎頭）
            S['pipes'].append({'kind': k, 'zone': 'drop', 'set': tag, 'a': T(p, _z(k, 'top')), 'b': T(p, FLOOR_Z)})
            if tag == 'best':
                S['nodes'] += [{'p': T(p, _z(k, 'top')), 'kind': k, 'type': '弯头（阳台：吊顶转下墙）'}, {'p': T(p, FLOOR_Z), 'kind': k, 'type': '弯头（阳台：墙里转地面）'}]
        if tag == 'best':
            for key, P in N['clamps'].items():
                k, zone = key.split('_')
                for p in P: S['clamps'].append({'p': T(p, _z(k, zone)), 'kind': k, 'zone': zone})
            for k in ('cold', 'hot'):                           # 彎頭、三通的位置（看得出接口多不多）
                st = N['zones'][k]['all']; segs = st['segs']
                from collections import defaultdict
                deg = defaultdict(list)
                for a, b in segs:
                    for p, q in ((a, b), (b, a)): deg[(round(p[0]), round(p[1]))].append((q[0] - p[0], q[1] - p[1]))
                low = N['zones'][k]['low']; lowpts = {(round(p[0]), round(p[1])) for s in low for p in s}
                for p, D in deg.items():
                    if len(D) >= 3 or (len(D) == 2 and abs(D[0][0] * D[1][1] - D[0][1] * D[1][0]) > 1e-6 * math.hypot(*D[0]) * math.hypot(*D[1])):
                        S['nodes'].append({'p': T(p, _z(k, 'low' if p in lowpts else 'top')), 'kind': k, 'type': '三通' if len(D) >= 3 else '弯头'})
    net(NB, 'best')
    # 垂直方向的彎頭、三通（立管在哪裡從平面管網轉下去）：同一點已有平面節點就換成立體的說法
    idx = {(round(n['p'][0], 2), round(n['p'][1], 2), n['kind']): n for n in S['nodes']}
    for v in NB.get('vnodes', []):
        o = v['o']; z = FLOOR_Z if o['floor'] else _z(v['kind'], 'top')
        t = {'elbow': '弯头（转下）' if not o['floor'] else '弯头（转上）', 'tee': '三通（立管分出）', 'tee+': '四通（平面三通 + 立管，按 2 个三通）'}[v['type']]
        key = (round((v['pt'][0] - ox) / 1000, 2), round((v['pt'][1] - oy) / 1000, 2), v['kind'])
        if key in idx: idx[key]['type'] = t
        else: S['nodes'].append({'p': T(v['pt'], z), 'kind': v['kind'], 'type': t})
        if o['source']:                                  # 起點上到吊頂
            S['pipes'].append({'kind': v['kind'], 'zone': 'riser', 'set': 'best', 'a': T(o['pt'], rules.SOURCE_H[v['kind']]), 'b': T(o['pt'], z)})
    if NA and any(NA['zones'][k]['all']['segs'] for k in ('cold', 'hot')): net(NA, 'drawn')
    for o in outs:
        top = FLOOR_Z if o['floor'] else _z(o['kind'], 'top')
        info = {'p': T(o['pt']), 'H': o['H'] / 1000, 'kind': o['kind'], 'use': o['use'], 'room': o['room'], 'source': o['source'], 'floor': o['floor']}
        if not o['source']:
            S['pipes'].append({'kind': o['kind'], 'zone': 'riser', 'set': 'best', 'a': T(o['pt'], top), 'b': T(o['pt'], o['H'])})
            V = abs(top - o['H'])                                 # 立管管卡
            for q in water.clamp_points([{'a': (0, 0), 'b': (0, V)}], rules.CLAMP_RISER):
                z = min(top, o['H']) + q[1]; S['clamps'].append({'p': T(o['pt'], z), 'kind': o['kind'], 'zone': 'riser'})
        S['outlets'].append(info)
        if o.get('box') and o['kind'] == 'cold':
            b = o['box']; S['fixtures'].append({'use': o['use'], 'a': T((b[0], b[1])), 'b': T((b[2], b[3]), FIX_H.get(o['use'], 800))})
    S['ceilings']=[];S['slabs']=[]
    for c in (ceil.rooms if ceil else []):
        S['slabs'].append({'name':c['name'],'slab':c['slab']/1000,'poly':[T(p)[:2] for p in c['poly']]})
        for s in c.get('surfaces',[dict(c,source=c['src'],confidence='unconfirmed' if c.get('level_assumed') else 'inferred')]):
            S['ceilings'].append({'name':c['name'],'kind':s['kind'],'level':(s['level'] or 0)/1000,'slab':s['slab']/1000,
                'src':s['source'],'confidence':s['confidence'],'poly':[T(p)[:2] for p in s['poly']],
                'holes':[[T(p)[:2] for p in h] for h in s.get('holes',[])]})
    S['beams']=[];S['openings']=[]
    if architecture:
        for b in architecture['beams']:
            S['beams'].append(dict(b,poly=[T(p)[:2] for p in b['poly']],top=b['top']/1000,
                bottom=b['bottom']/1000 if b['bottom'] is not None else None,
                preview_bottom=b['preview_bottom']/1000,depth=b['depth']/1000))
        for o in architecture['openings']:
            S['openings'].append(dict(o,a=T(o['a'])[:2],b=T(o['b'])[:2],mid=T(o['mid'])[:2],
                height=o['height']/1000 if o['height'] is not None else None,sill=o['sill']/1000 if o['sill'] is not None else None))
    S['recognition']={'notes':R.notes+(architecture['notes'] if architecture else []),'alignment':getattr(R,'alignment',{}),
        'unconfirmed_ceilings':[c['name'] for c in (ceil.rooms if ceil else []) if c.get('level_assumed') or c['kind']=='unknown']}
    S['problems'] = [{'type': q['type'], 'kind': q['kind'], 'room': q['room'], 'detail': q['detail'], 'len': round(q['len'] / 1000, 2),
                      'a': T(q['a'], q['z']), 'b': T(q['b'], q.get('z1',q['z']))} for q in probs]
    return S


def write_html(path, S):
    html = TEMPLATE.replace('/*SCENE*/null', json.dumps(S, ensure_ascii=False)).replace('{{TITLE}}', S['name'] + ' 水管3D')
    open(path, 'w', encoding='utf-8').write(html); return path


TEMPLATE = r'''<!doctype html>
<html lang="zh"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{TITLE}}</title>
<style>
:root{--bg:#f4f5f7;--panel:#ffffffee;--ink:#1d2330;--muted:#667085;--line:#d0d5dd}
@media (prefers-color-scheme:dark){:root{--bg:#14171c;--panel:#1d222acc;--ink:#e6e9ef;--muted:#98a2b3;--line:#344054}}
html,body{margin:0;height:100%;background:var(--bg);color:var(--ink);font:13px/1.45 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
#c{position:fixed;inset:0}
#panel{position:fixed;top:12px;left:12px;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 12px;max-width:260px;backdrop-filter:blur(6px)}
#panel h1{font-size:14px;margin:0 0 6px;padding-right:40px}
#tog{position:absolute;top:8px;right:8px;border:1px solid var(--line);background:transparent;color:var(--ink);border-radius:6px;padding:2px 8px;cursor:pointer;font:inherit}
#panel.min #layers,#panel.min #stats,#panel.min #help{display:none}
@media (max-width:700px){#panel{max-width:calc(100vw - 48px);font-size:12px}}
#panel label{display:flex;align-items:center;gap:6px;margin:3px 0;cursor:pointer}
.sw{display:inline-block;width:14px;height:4px;border-radius:2px}
#tip{position:fixed;pointer-events:none;background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:4px 8px;display:none;white-space:nowrap}
#help{color:var(--muted);margin-top:6px;font-size:12px}
#stats{margin-top:6px;font-size:12px;color:var(--muted)}
</style></head><body>
<canvas id="c"></canvas>
<div id="panel"><button id="tog">收起</button><h1 id="t"></h1><div id="layers"></div>
<div id="stats"></div>
<div id="help">左键拖动旋转，右键平移，滚轮缩放；鼠标停在出水口、弯头、三通上看说明。</div></div>
<div id="tip"></div>
<script type="importmap">{"imports":{"three":"https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js","three/addons/":"https://cdn.jsdelivr.net/npm/three@0.160.0/examples/jsm/"}}</script>
<script type="module">
import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';
const S = /*SCENE*/null;
document.getElementById('t').textContent = S.name + ' 给水管（走吊顶，阳台走地下）';
const dark = matchMedia('(prefers-color-scheme: dark)').matches;
const renderer = new THREE.WebGLRenderer({canvas: document.getElementById('c'), antialias: true});
renderer.setPixelRatio(devicePixelRatio); renderer.setSize(innerWidth, innerHeight);
const scene = new THREE.Scene(); scene.background = new THREE.Color(dark ? 0x14171c : 0xf4f5f7);
const cam = new THREE.PerspectiveCamera(45, innerWidth / innerHeight, 0.05, 500);
window.cam = cam;
const ctl = new OrbitControls(cam, renderer.domElement); ctl.enableDamping = true; window.ctl = ctl;
scene.add(new THREE.HemisphereLight(0xffffff, 0x888888, 1.1)); const dl = new THREE.DirectionalLight(0xffffff, 0.8); dl.position.set(10, 20, 8); scene.add(dl);
// plan (x, y) -> three (x, -y); height -> y
const V = (p) => new THREE.Vector3(p[0], p[2] || 0, -p[1]);
const groups = {};
const G = (k, label, color, on = true) => { const g = new THREE.Group(); g.visible = on; scene.add(g); groups[k] = {g, label, color}; return g; };
const gWall = G('walls', '墙', '#98a2b3'), gRoom = G('rooms', '房间与房名', '#cbd5e1'), gCold = G('cold', '冷水管', '#1677ff'), gHot = G('hot', '热水管', '#e5484d');
const gRiser = G('riser', '立管（到出水口）', '#7c3aed'), gClamp = G('clamp', '吊卡 / 管卡', '#a855f7'), gNode = G('node', '弯头 / 三通', '#f59e0b');
const gOut = G('out', '出水口', '#10b981'), gFix = G('fix', '洁具', '#94a3b8'), gDrawn = G('drawn', '原图的管（对比）', '#94a3b8', false);
const gCeil = G('ceil', '吊顶（边吊 / 整间）', '#94a3b8'), gSlab = G('slab', '楼板（原顶）', '#64748b', false), gProb = G('prob', '吊顶检查的问题', '#ff2d55');
const gBeam=G('beam','梁（下挂高度 / 板底依据见提示）','#d97706'),gDoor=G('door','门窗 / 开口（虚线表示净高待核）','#0d9488');
const pick = [];
// walls: vertical translucent panels on each wall face line
const wallMat = new THREE.MeshLambertMaterial({color: dark ? 0x667085 : 0xcbd2dc, transparent: true, opacity: 0.28, side: THREE.DoubleSide, depthWrite: false});
const edgeMat = new THREE.LineBasicMaterial({color: dark ? 0x98a2b3 : 0x667085});
for (const [x1, y1, x2, y2] of S.walls) {
  const a = new THREE.Vector3(x1, 0, -y1), b = new THREE.Vector3(x2, 0, -y2), L = a.distanceTo(b); if (L < 0.01) continue;
  const m = new THREE.Mesh(new THREE.PlaneGeometry(L, S.wall_h), wallMat);
  m.position.set((x1 + x2) / 2, S.wall_h / 2, -(y1 + y2) / 2); m.rotation.y = -Math.atan2(-(y2 - y1), x2 - x1); gWall.add(m);
  gWall.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints([a, b, b.clone().setY(S.wall_h), a.clone().setY(S.wall_h), a]), edgeMat));
}
// rooms: floor polygons + name labels
function label(text, pos, size = 0.32, color = dark ? '#e6e9ef' : '#1d2330') {
  const c = document.createElement('canvas'), x = c.getContext('2d'); const f = 48; x.font = `600 ${f}px PingFang SC, Microsoft YaHei, sans-serif`;
  const w = x.measureText(text).width + 16; c.width = w; c.height = f + 16; x.font = `600 ${f}px PingFang SC, Microsoft YaHei, sans-serif`; x.fillStyle = color; x.textBaseline = 'middle'; x.fillText(text, 8, c.height / 2);
  const s = new THREE.Sprite(new THREE.SpriteMaterial({map: new THREE.CanvasTexture(c), depthTest: false})); s.scale.set(size * w / c.height, size, 1); s.position.copy(pos); return s;
}
for (const r of S.rooms) {
  const sh = new THREE.Shape(r.poly.map(p => new THREE.Vector2(p[0], p[1])));
  const m = new THREE.Mesh(new THREE.ShapeGeometry(sh), new THREE.MeshLambertMaterial({color: /卫|厨/.test(r.name) ? (dark ? 0x23415f : 0xdbeafe) : /阳台/.test(r.name) ? (dark ? 0x2c3b2a : 0xe3f2e1) : (dark ? 0x232830 : 0xeef0f3), side: THREE.DoubleSide}));
  m.rotation.x = -Math.PI / 2; m.userData.tip=`${r.name}；几何 ${r.geo_S ?? r.S}㎡；${r.source||''}${r.boundary_unconfirmed?'；面积差异待核':''}`;gRoom.add(m);pick.push(m);
  gRoom.add(label(r.name, V([r.seed[0], r.seed[1], 0.05])));
}
// pipes
const R = 0.016, matC = new THREE.MeshLambertMaterial({color: 0x1677ff}), matH = new THREE.MeshLambertMaterial({color: 0xe5484d}), matD = new THREE.MeshLambertMaterial({color: 0x9aa4b2, transparent: true, opacity: 0.6});
function tube(a, b, mat, r = R) {
  const A = V(a), B = V(b), L = A.distanceTo(B); if (L < 1e-4) return null;
  const m = new THREE.Mesh(new THREE.CylinderGeometry(r, r, L, 10), mat); m.position.copy(A).add(B).multiplyScalar(0.5);
  m.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), B.clone().sub(A).normalize()); return m;
}
let len = {cold: 0, hot: 0};
for (const p of S.pipes) {
  if (p.set === 'drawn') { const m = tube(p.a, p.b, matD, R * 0.8); if (m) gDrawn.add(m); continue; }
  const m = tube(p.a, p.b, p.kind === 'cold' ? matC : matH); if (!m) continue;
  (p.zone === 'riser' || p.zone === 'drop' ? gRiser : p.kind === 'cold' ? gCold : gHot).add(m);
  len[p.kind] += V(p.a).distanceTo(V(p.b));
}
// clamps: small rings
const clampMat = new THREE.MeshLambertMaterial({color: 0xa855f7}), clampGeo = new THREE.TorusGeometry(R * 1.9, R * 0.45, 6, 14);
for (const c of S.clamps) { const m = new THREE.Mesh(clampGeo, clampMat); m.position.copy(V(c.p)); m.rotation.x = Math.PI / 2 * (c.zone === 'riser' ? 1 : 0); gClamp.add(m); }
// elbows / tees
const nodeGeo = new THREE.SphereGeometry(R * 2.2, 12, 10);
for (const n of S.nodes) { const m = new THREE.Mesh(nodeGeo, new THREE.MeshLambertMaterial({color: /三通|四通/.test(n.type) ? 0xf59e0b : 0xfacc15})); m.position.copy(V(n.p)); m.userData.tip = `${n.kind === 'cold' ? '冷水' : '热水'} ${n.type}`; gNode.add(m); pick.push(m); }
// outlets
const outGeo = new THREE.SphereGeometry(0.045, 14, 12);
for (const o of S.outlets) {
  const z = o.source ? (S.ceil + (o.kind === 'hot' ? 0.08 : 0)) : o.H;
  const m = new THREE.Mesh(o.source ? new THREE.BoxGeometry(0.16, 0.16, 0.16) : outGeo, new THREE.MeshLambertMaterial({color: o.kind === 'cold' ? 0x1677ff : 0xe5484d, emissive: o.source ? 0x333300 : 0x000000}));
  m.position.copy(V([o.p[0], o.p[1], z])); gOut.add(m); pick.push(m);
  m.userData.tip = o.source ? `${o.use}（${o.room}，位置是判断的）` : `${o.room} ${o.use} ${o.kind === 'cold' ? '冷水' : '热水'}，距地 ${Math.round(o.H * 1000)}，${o.floor ? '地面转上' : '吊顶转下'}`;
}
// fixtures
for (const f of S.fixtures) {
  const w = Math.abs(f.b[0] - f.a[0]), d = Math.abs(f.b[1] - f.a[1]), h = f.b[2];
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), new THREE.MeshLambertMaterial({color: 0x94a3b8, transparent: true, opacity: 0.35}));
  m.position.set((f.a[0] + f.b[0]) / 2, h / 2, -(f.a[1] + f.b[1]) / 2); m.userData.tip = f.use; gFix.add(m); pick.push(m);
}
// ceilings: band = room minus 原顶 holes, at the finished ceiling level; full = whole room
for (const c of S.ceilings || []) {
  const shape = new THREE.Shape(c.poly.map(p => new THREE.Vector2(p[0], p[1])));
  for (const h of c.holes) shape.holes.push(new THREE.Path(h.map(p => new THREE.Vector2(p[0], p[1]))));
  if (!['none','open'].includes(c.kind) && c.level) {
    const m = new THREE.Mesh(new THREE.ShapeGeometry(shape), new THREE.MeshLambertMaterial({color:c.confidence==='unconfirmed'?0xfbbf24:c.kind === 'full' ? 0x93c5fd : 0xe2e8f0, transparent: true, opacity: 0.45, side: THREE.DoubleSide, depthWrite: false}));
    m.rotation.x = -Math.PI / 2; m.position.y = c.level; m.userData.tip = `${c.name}：${c.src}，吊顶面 ${Math.round(c.level * 1000)}，原顶基准 ${Math.round(c.slab * 1000)}`; gCeil.add(m); pick.push(m);
  }
}
for(const c of S.slabs || S.ceilings || []){
  const sl = new THREE.Mesh(new THREE.ShapeGeometry(new THREE.Shape(c.poly.map(p => new THREE.Vector2(p[0], p[1])))), new THREE.MeshBasicMaterial({color: 0x64748b, transparent: true, opacity: 0.15, side: THREE.DoubleSide, depthWrite: false}));
  sl.rotation.x = -Math.PI / 2; sl.position.y = c.slab; gSlab.add(sl);
}
// Beam depth is read from H annotations; absent absolute soffit elevations stay explicit.
for(const b of S.beams || []){
  const xs=b.poly.map(p=>p[0]),ys=b.poly.map(p=>p[1]),x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
  const m=new THREE.Mesh(new THREE.BoxGeometry(x1-x0,b.top-b.preview_bottom,y1-y0),new THREE.MeshLambertMaterial({color:0xd97706,transparent:true,opacity:.38}));
  m.position.set((x0+x1)/2,(b.top+b.preview_bottom)/2,-(y0+y1)/2);m.userData.tip=`${b.id} ${b.source}；${b.note}`;gBeam.add(m);pick.push(m);
  const beamCaption=b.drop_reference_confirmed?`${b.id} 下挂${Math.round(b.depth*1000)} / 底${Math.round(b.bottom*1000)}${b.height_confirmed?'':'（板底待核）'}`:`${b.id} H${Math.round(b.depth*1000)} · 口径待核`;
  gBeam.add(label(beamCaption,V([(x0+x1)/2,(y0+y1)/2,b.top+.1]),.17,'#b45309'));
}
for(const o of S.openings || []){
  const known=o.height_confirmed,low=known?o.sill:0,top=known?o.sill+o.height:S.wall_h;
  const pts=[V([o.a[0],o.a[1],low]),V([o.a[0],o.a[1],top]),V([o.b[0],o.b[1],top]),V([o.b[0],o.b[1],low])];
  const line=new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts),new THREE.LineDashedMaterial({color:known?0x0ea5e9:0x0d9488,dashSize:.12,gapSize:.08}));line.computeLineDistances();gDoor.add(line);
  if(known){
    const L=pts[0].distanceTo(pts[3]);
    for(const [bottom,upper] of [[0,low],[top,S.wall_h]]){
      if(upper-bottom<.01)continue;
      const m=new THREE.Mesh(new THREE.PlaneGeometry(L,upper-bottom),wallMat);m.position.copy(V([o.mid[0],o.mid[1],(bottom+upper)/2]));m.rotation.y=Math.atan2(o.b[1]-o.a[1],o.b[0]-o.a[0]);gDoor.add(m);
    }
  }
  const p=tube([o.a[0],o.a[1],.03],[o.b[0],o.b[1],.03],new THREE.MeshBasicMaterial({color:0x0d9488}),.025);
  if(p){p.userData.tip=`${o.id} ${o.kind==='window'?'窗':o.kind==='door'?'门洞':'开口'} 宽${o.width}；${o.source}；${o.rooms.join(' / ')}`;gDoor.add(p);pick.push(p);}
}
// problems: thick red translucent tubes
const probMat = new THREE.MeshBasicMaterial({color: 0xff2d55, transparent: true, opacity: 0.55});
for (const q of S.problems || []) {
  const a = q.len < 0.05 ? [q.a[0] - 0.05, q.a[1], q.a[2]] : q.a, m = tube(a, q.b, probMat, 0.06); if (!m) continue;
  m.userData.tip = `${q.type}：${q.room} ${q.kind === 'cold' ? '冷' : '热'}水 ${q.len} m — ${q.detail}`; gProb.add(m); pick.push(m);
}
// 3D 检查：断开（黄球）、穿模（红粗管）
const gIss = G('iss', '3D 检查：断开 / 穿模', '#ff9f0a');
for (const g of S.gaps || []) { const m = new THREE.Mesh(new THREE.SphereGeometry(0.07, 14, 12), new THREE.MeshBasicMaterial({color: 0xff9f0a, transparent: true, opacity: 0.7})); m.position.copy(V(g.p)); m.userData.tip = `断开：${g.kind === 'cold' ? '冷' : '热'}水管这一头没接上`; gIss.add(m); pick.push(m); }
for (const c of S.clashes || []) { const m = tube(c.a, c.b, new THREE.MeshBasicMaterial({color: 0xff2d55, transparent: true, opacity: 0.6}), 0.06); if (m) { m.userData.tip = `穿模：${c.what}，净距 ${c.d} mm`; gIss.add(m); pick.push(m); } }
// framing
{ const xs = S.walls.flatMap(w => [w[0], w[2]]), ys = S.walls.flatMap(w => [w[1], w[3]]);
  const W = Math.max(...xs) - Math.min(...xs), H = Math.max(...ys) - Math.min(...ys);
  const cx = (Math.max(...xs) + Math.min(...xs)) / 2, cz = -(Math.max(...ys) + Math.min(...ys)) / 2;
  window.fit = () => {                          // 整套房子塞進畫面：按視角和視窗寬高比算距離（窄螢幕也看得到全部）
    const r = Math.hypot(W, H) / 2, f = THREE.MathUtils.degToRad(cam.fov) / 2, d = r / Math.sin(f) / Math.min(1, cam.aspect) * 1.05;
    ctl.target.set(cx, 1.0, cz); cam.position.set(cx + d * 0.45, d * 0.75, cz + d * 0.5); ctl.update(); };
  window.top_ = () => { const r = Math.hypot(W, H) / 2, d = r / Math.sin(THREE.MathUtils.degToRad(cam.fov) / 2) / Math.min(1, cam.aspect); ctl.target.set(cx, 0, cz); cam.position.set(cx, d, cz + 0.001); ctl.update(); };
  fit(); }
// layer toggles
const box = document.getElementById('layers');
for (const [k, {g, label: lb, color}] of Object.entries(groups)) {
  const l = document.createElement('label'); l.innerHTML = `<input type="checkbox" ${g.visible ? 'checked' : ''}> <span class="sw" style="background:${color}"></span> ${lb}`;
  l.querySelector('input').onchange = e => g.visible = e.target.checked; box.appendChild(l);
}
const pc = {}; for (const q of S.problems || []) pc[q.type] = (pc[q.type] || 0) + 1;
document.getElementById('stats').textContent = (Object.keys(pc).length ? '检查：' + Object.entries(pc).map(([k, v]) => `${k} ${v} 处`).join('、') + '。' : '已确认项目检查：未检出问题。') + `出水口 ${S.outlets.filter(o => !o.source).length} 个，梁 ${(S.beams||[]).length} 处；待核吊顶 ${(S.recognition?.unconfirmed_ceilings||[]).join('、')||'无'}。梁底和未标门洞净高仍需核对。`;
// hover tips
const ray = new THREE.Raycaster(), mouse = new THREE.Vector2(), tip = document.getElementById('tip');
addEventListener('pointermove', e => {
  mouse.set(e.clientX / innerWidth * 2 - 1, -e.clientY / innerHeight * 2 + 1); ray.setFromCamera(mouse, cam);
  const hit = ray.intersectObjects(pick.filter(m => m.parent.visible))[0];
  if (hit) { tip.style.display = 'block'; tip.style.left = e.clientX + 12 + 'px'; tip.style.top = e.clientY + 12 + 'px'; tip.textContent = hit.object.userData.tip; } else tip.style.display = 'none';
});
addEventListener('resize', () => { cam.aspect = innerWidth / innerHeight; cam.updateProjectionMatrix(); renderer.setSize(innerWidth, innerHeight); });
const panel = document.getElementById('panel'), tog = document.getElementById('tog');
tog.onclick = () => { panel.classList.toggle('min'); tog.textContent = panel.classList.contains('min') ? '图层' : '收起'; };
if (innerWidth < 700) tog.onclick();
// 视角按钮
for (const [t, f] of [['全景', () => fit()], ['俯视', () => top_()]]) { const b = document.createElement('button'); b.textContent = t; b.style.cssText = 'margin:6px 6px 0 0;border:1px solid var(--line);background:transparent;color:var(--ink);border-radius:6px;padding:2px 10px;cursor:pointer;font:inherit'; b.onclick = f; document.getElementById('help').before(b); }
renderer.setAnimationLoop(() => { ctl.update(); renderer.render(scene, cam); });
</script></body></html>
'''
