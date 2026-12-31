// Pictures of the finished home from where one stands, ready for an AI renderer.
//
// The 3D view decides where one stands (mep-3d.js: a click on a floor); this panel in the right column shows the panorama
// seen from there and hands it on: the picture itself, how far away everything is, and the outlines, all three in the same
// projection. The last two hold walls and furniture in place while an AI paints materials and light over the first.
import * as T from '/vendor/three.module.min.js';

const WIDTH = 4096;                                          // of a panorama, twice its height
const STILL = [3072, 2048];
const FACE = 1536;                                           // of the cube a panorama is unrolled from
const NEAR = 0.5, FAR = 10;                                  // the depth picture runs from white to black over these metres
const FOV = 72;

// ---- drawing --------------------------------------------------------------------------------------------------------------
const UNROLL = `varying vec2 v; uniform samplerCube env; uniform float yaw;
  vec3 look(vec2 p) { float a = (p.x - .5) * 6.28318530718 + yaw, e = (p.y - .5) * 3.14159265359; return vec3(sin(a) * cos(e), cos(a) * cos(e), sin(e)); }`;
const PAINT = {
  picture: `${UNROLL} void main() { gl_FragColor = textureCube(env, look(v));
    #include <tonemapping_fragment>
    #include <colorspace_fragment>
  }`,
  depth: `${UNROLL} uniform vec2 px; void main() { float d = textureCube(env, look(v)).a;
    if (d < .001) d = max(textureCube(env, look(v + 2. * px)).a, textureCube(env, look(v - 2. * px)).a);      // a hairline between two pieces is no hole
    float near = d < .001 ? 0. : clamp((1. / d - 1. / float(${FAR})) / (1. / ${NEAR} - 1. / float(${FAR})), 0., 1.);
    gl_FragColor = vec4(vec3(sqrt(near)), 1.); }`,
  lines: `${UNROLL} uniform vec2 px;
    float edge(vec2 step) {
      vec4 a = textureCube(env, look(v - step)), b = textureCube(env, look(v)), c = textureCube(env, look(v + step));
      float fold = 1. - min(dot(a.xyz * 2. - 1., b.xyz * 2. - 1.), dot(c.xyz * 2. - 1., b.xyz * 2. - 1.));
      float jump = abs(a.a + c.a - 2. * b.a) / max(b.a, .3);
      return max(smoothstep(.12, .35, fold), smoothstep(.01, .03, jump));
    }
    void main() { gl_FragColor = vec4(vec3(1. - max(max(edge(vec2(px.x, 0.)), edge(vec2(0., px.y))), max(edge(px), edge(vec2(px.x, -px.y))))), 1.); }`,
};

/** Every surface painted with the way it faces and how far away it is. */
const surveyor = eye => new T.ShaderMaterial({
  side: T.DoubleSide, uniforms: { eye: { value: eye } },
  vertexShader: `varying vec3 w; varying vec3 n;
    void main() { vec4 p = vec4(position, 1.); vec3 q = normal;
      #ifdef USE_INSTANCING
        p = instanceMatrix * p; q = mat3(instanceMatrix) * q;
      #endif
      vec4 g = modelMatrix * p; w = g.xyz; n = mat3(modelMatrix) * q; gl_Position = projectionMatrix * viewMatrix * g; }`,
  fragmentShader: `varying vec3 w; varying vec3 n; uniform vec3 eye;
    void main() { vec3 m = normalize(n); if (dot(m, w - eye) > 0.) m = -m; gl_FragColor = vec4(m * .5 + .5, distance(w, eye)); }`,
});

function sheet(width, height) {
  const c = document.createElement('canvas');
  c.width = width; c.height = height;
  return c;
}

/** The panoramas asked for (names of PAINT) from one place. */
function panoramas(view, point, names, width) {
  const eye = new T.Vector3(point.x, point.y, point.z), out = {};
  view.shoot(point.night, (renderer, scene) => {
    const plane = new T.PlaneGeometry(2, 2), flat = new T.Camera(), height = width / 2;
    const cubeFor = measured => {
      const cube = new T.WebGLCubeRenderTarget(Math.min(FACE, width / 2), { type: T.HalfFloatType });
      const rig = new T.CubeCamera(0.025, 250, cube), put = [], background = scene.background, fog = scene.fog;
      rig.position.copy(eye);
      if (measured) {                                       // glass, lamp glow and drawn lines are nothing solid
        scene.traverse(o => {
          const clear = [].concat(o.material || []).some(m => m.transparent && m.opacity < 0.7);
          if (o.visible && (o.isLine || o.isSprite || o.isPoints || o.isMesh && clear)) { o.visible = false; put.push(o); }
        });
        scene.overrideMaterial = surveyor(eye);
        scene.background = null; scene.fog = null;
        renderer.setClearColor(0, 0);
      }
      try { rig.update(renderer, scene); } finally {
        if (measured) { scene.overrideMaterial.dispose(); scene.overrideMaterial = null; scene.background = background; scene.fog = fog; put.forEach(o => { o.visible = true; }); }
      }
      return cube;
    };
    const cubes = {};
    try {
      for (const name of names) {
        const cube = cubes[name === 'picture' ? 'picture' : 'survey'] ||= cubeFor(name !== 'picture');
        const ink = new T.ShaderMaterial({ uniforms: { env: { value: cube.texture }, yaw: { value: point.yaw }, px: { value: new T.Vector2(1.1 / width, 1.1 / height) } },
          vertexShader: 'varying vec2 v; void main() { v = uv; gl_Position = vec4(position.xy, 0., 1.); }', fragmentShader: PAINT[name], toneMapped: name === 'picture' });
        const quad = new T.Mesh(plane, ink);
        quad.frustumCulled = false;
        renderer.setRenderTarget(null);
        renderer.setSize(width, height, false);
        renderer.render(quad, flat);
        out[name] = sheet(width, height);
        out[name].getContext('2d').drawImage(renderer.domElement, 0, 0, width, height);
        ink.dispose();
      }
    } finally { Object.values(cubes).forEach(c => c.dispose()); plane.dispose(); }
  });
  return out;
}

/** What one is looking at, as an ordinary picture. */
function still(view, point) {
  const [width, height] = STILL, image = sheet(width, height);
  view.shoot(point.night, (renderer, scene) => {
    const camera = new T.PerspectiveCamera(FOV, width / height, 0.025, 250), level = Math.cos(point.pitch);
    camera.up.set(0, 0, 1);
    camera.position.set(point.x, point.y, point.z);
    camera.lookAt(point.x + Math.sin(point.yaw) * level, point.y + Math.cos(point.yaw) * level, point.z + Math.sin(point.pitch));
    renderer.setSize(width, height, false);
    renderer.render(scene, camera);
    image.getContext('2d').drawImage(renderer.domElement, 0, 0, width, height);
  });
  return image;
}

// ---- files ----------------------------------------------------------------------------------------------------------------
const bytesOf = canvas => new Promise((done, fail) => canvas.toBlob(async b => b ? done(new Uint8Array(await b.arrayBuffer())) : fail(new Error('图片编码失败')), 'image/png'));
const TABLE = Uint32Array.from({ length: 256 }, (_, n) => { for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1; return n >>> 0; });
function crc(data) {
  let c = 0xffffffff;
  for (const b of data) c = TABLE[(c ^ b) & 255] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

/** A ZIP without compression: the pictures in it are compressed already. */
function zip(files) {
  const parts = [], index = [];
  let at = 0;
  for (const [name, data] of files) {
    const label = new TextEncoder().encode(name), sum = crc(data);
    const head = (signature, extra) => {
      const v = new DataView(new ArrayBuffer(signature === 0x04034b50 ? 30 : 46)), o = signature === 0x04034b50 ? 0 : 2;
      v.setUint32(0, signature, true);
      if (o) v.setUint16(4, 20, true);
      v.setUint16(4 + o, 20, true); v.setUint16(6 + o, 0x0800, true); v.setUint16(12 + o, 33, true);
      v.setUint32(14 + o, sum, true); v.setUint32(18 + o, data.length, true); v.setUint32(22 + o, data.length, true); v.setUint16(26 + o, label.length, true);
      if (o) v.setUint32(42, extra, true);
      return new Uint8Array(v.buffer);
    };
    index.push(head(0x02014b50, at), label);
    const local = head(0x04034b50);
    parts.push(local, label, data);
    at += local.length + label.length + data.length;
  }
  const size = index.reduce((n, p) => n + p.length, 0), end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true); end.setUint16(8, files.length, true); end.setUint16(10, files.length, true); end.setUint32(12, size, true); end.setUint32(16, at, true);
  return new Blob([...parts, ...index, new Uint8Array(end.buffer)], { type: 'application/zip' });
}

function save(blob, name) {
  const url = URL.createObjectURL(blob), link = document.createElement('a');
  link.href = url; link.download = name; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

const fileName = (...parts) => parts.join('-').replace(/[\\/:*?"<>|]/g, '、');

const ENGLISH = { 床: 'bed', 床头柜: 'nightstand', 衣柜: 'wardrobe', 沙发: 'sofa', 茶几: 'coffee table', 电视柜: 'TV cabinet', 餐桌: 'dining table', 餐边柜: 'sideboard', 书桌: 'desk', 梳妆台: 'dressing table',
  书柜: 'bookcase', 冰箱: 'fridge', 橱柜: 'kitchen cabinets', 灶: 'cooktop', 水槽: 'sink', 坐便器: 'toilet', 蹲便器: 'squat toilet', 洗手盆: 'vanity', 淋浴: 'open walk-in shower', 洗衣机: 'washing machine', 玄关柜: 'shoe cabinet', 休闲: 'lounge chair' };

/** What to tell the renderer: what stands in the room, and that nothing of it may move. */
function briefing(point, room) {
  const things = room.things.join('、') || '无', english = [...new Set(room.things.flatMap(t => Object.entries(ENGLISH).filter(([zh]) => t.includes(zh)).map(([, en]) => en)))].join(', ');
  return `${point.name} · 360° 全景，给 AI 渲染用

这个压缩包里：
1-底图.png　　实际要渲染的画面，360° 等距柱状全景（宽:高 = 2:1）
2-深度图.png　越近越白，用来锁住墙和家具的位置
3-线稿.png　　轮廓线，用来锁住造型

怎么用：
· 只能放一张参考图的软件：上传「1-底图」，粘贴下面的提示词。
· 能放控制图的软件（ComfyUI、Stable Diffusion 等）：深度图接 Depth，线稿接 Lineart 或 Canny。
· 出图比例保持 2:1，不要裁切，渲染完才能继续当全景看。

提示词：
室内 360 度全景照片级渲染，${point.name}${room.area ? `，约 ${room.area} 平方米` : ''}，${point.night ? '夜晚，暖色灯光' : '白天，自然光从窗户进来'}。室内有：${things}。${room.floor ? `地面是${room.floor}。` : ''}现代简约，材质真实，阴影柔和。严格保持墙体、门窗、吊顶、家具的位置、数量和大小，不增加房间、人物和文字。保持 2:1 等距柱状投影，左右边缘能接上。

Prompt:
Photorealistic interior, seamless 360-degree equirectangular panorama, 2:1, ${point.night ? 'night, warm artificial light' : 'daylight from the windows'}${english ? `, room with ${english}` : ''}, modern minimalist, realistic materials, soft shadows. Keep every wall, opening, ceiling and piece of furniture exactly where it is. No extra rooms, no people, no text.
`;
}

// ---- the panel ------------------------------------------------------------------------------------------------------------
export function createShots({ host, view, points, touch, file, headers, describe, status }) {
  const node = (tag, text, css) => { const e = document.createElement(tag); if (text) e.textContent = text; if (css) e.className = css; return e; };
  const button = (text, css, go) => { const b = node('button', text, css); b.type = 'button'; b.addEventListener('click', go); return b; };
  let current = null, busy = false, pending = 0, ai = null;
  const painted = new Map();                                 // panoramas an AI made in this session, by what was sent

  /** One stands somewhere. Every room has one place: going to a room (`went`) takes its place up again or makes one, walking
   *  on foot carries the place along. */
  function standing(eye, went) {
    if (!eye.room) return;
    const list = points(), night = view.isNight();
    if (!list.includes(current)) current = null;
    if (current?.room !== eye.room) current = list.find(p => p.room === eye.room) || (went ? null : current);
    if (!current) { current = { name: eye.room, fov: FOV }; list.push(current); }
    if (current.room !== eye.room && (!current.room || current.name === current.room)) current.name = eye.room;
    Object.assign(current, { room: eye.room, x: eye.x, y: eye.y, z: eye.z, yaw: eye.yaw, pitch: eye.pitch, night });
    touch();
    refresh();
  }

  function refresh() {
    clearTimeout(pending);
    pending = setTimeout(draw, 60);
  }

  async function work(says, task) {
    if (busy) return;
    busy = true;
    draw();
    status(says);
    await new Promise(done => setTimeout(done, 40));          // let the words appear before the machine is busy
    try { await task(); } catch (err) { status(`没有做成：${err.message}`, true); } finally { busy = false; draw(); }
  }

  const forRenderer = () => work(`正在画「${current.name}」的全景…`, async () => {
    const p = { ...current }, images = panoramas(view, p, ['picture', 'depth', 'lines'], WIDTH);
    const files = [['1-底图.png', await bytesOf(images.picture)], ['2-深度图.png', await bytesOf(images.depth)], ['3-线稿.png', await bytesOf(images.lines)],
      ['说明和提示词.txt', new TextEncoder().encode(briefing(p, describe(p.room || p.name)))]];
    save(zip(files), fileName(file(), p.name, '全景.zip'));
    status(`「${p.name}」的全景已导出：底图、深度图、线稿和提示词，直接拿去 AI 软件里用。`);
  });

  const plainPicture = () => work('正在画当前画面…', async () => {
    const p = { ...current };
    save(new Blob([await bytesOf(still(view, p))], { type: 'image/png' }), fileName(file(), `${p.name}.png`));
    status('当前画面已导出。');
  });

  const tour = () => work('正在做漫游网页…', async () => {
    const views = points().map(p => ({ name: p.name, pitch: 0, src: painted.get(JSON.stringify(p)) || panoramas(view, p, ['picture'], WIDTH).picture.toDataURL('image/jpeg', 0.92) }));
    exportTour(views, file());
    status(`漫游网页已导出，${views.length} 间房，双击就能打开，发给客户也能看。`);
  });

  const send = style => work('AI 正在画，大约一两分钟，请不要关掉页面…', async () => {
    const p = { ...current }, image = panoramas(view, p, ['picture'], 2048).picture.toDataURL();
    const res = await fetch('/api/room-image', { method: 'POST', headers: headers({ 'Content-Type': 'application/json' }), body: JSON.stringify({ image, panorama: true, style }) });
    const result = await res.json();
    if (!res.ok || !result.image) throw new Error(result.error || '没有收到图片');
    painted.set(JSON.stringify(p), result.image);
    save(await (await fetch(result.image)).blob(), fileName(file(), p.name, 'AI全景.png'));
    status('AI 全景已保存，做漫游网页时会用上它。');
  });

  function row(p) {
    const line = node('div', '', 'shot-row'), go = button(p.name, 'shot-name', () => { current = p; view.stand(p); });
    line.classList.toggle('is-active', p === current);
    go.title = '站到这里；双击改名';
    go.addEventListener('dblclick', () => {
      const box = node('input', '', 'figure-input shot-rename');
      box.value = p.name; box.maxLength = 28; box.setAttribute('aria-label', '名称');
      const keep = () => { p.name = box.value.trim() || p.name; touch(); draw(); };
      box.addEventListener('blur', keep, { once: true });
      box.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) box.blur(); });
      go.replaceWith(box); box.focus(); box.select();
    });
    const drop = button('×', 'shot-drop', () => {
      points().splice(points().indexOf(p), 1);
      if (current === p) { current = null; view.leave(); }
      touch(); draw();
    });
    drop.setAttribute('aria-label', `删除 ${p.name}`);
    line.append(go, drop);
    return line;
  }

  function draw() {
    clearTimeout(pending);
    if (host.hidden || host.contains(document.activeElement) && document.activeElement.matches('.shot-rename, #shots-style')) return;
    const list = points();
    if (!list.includes(current)) current = null;
    const parts = [node('strong', '全景图'), node('p', current ? '拖动环视，点地面换位置。Esc 回到全屋。' : '点一下房间的地面，就站到那里看全景。', 'muted')];
    if (current && view.isWalking()) {
      let picture;
      try { picture = panoramas(view, current, ['picture'], 768).picture; } catch { /* the model is still being built */ }
      if (picture) { picture.className = 'shot-picture'; picture.setAttribute('aria-label', `${current.name} 的全景`); parts.push(picture); }
    }
    const rows = node('div', '', 'shot-list');
    rows.append(...list.map(row));
    if (list.length) parts.push(rows);
    if (current && view.isWalking()) {
      const go = button(busy ? '正在画…' : '导出全景，给 AI 渲染', 'button', forRenderer), more = node('div', '', 'shot-more');
      go.id = 'shots-export';
      more.append(button('只要当前画面', 'button tool', plainPicture));
      if (ai === null) { ai = false; fetch('/api/room-image', { headers: headers() }).then(r => r.json()).then(r => { ai = Boolean(r.enabled); if (ai) draw(); }).catch(() => {}); }
      if (ai) more.append(button('让 AI 直接画', 'button tool', () => { parts.at(-1).hidden = !parts.at(-1).hidden; }));
      parts.push(go, more);
      if (ai) {
        const ask = node('div', '', 'shot-ask'), style = node('input');
        ask.hidden = true; style.id = 'shots-style'; style.maxLength = 240; style.value = '自然原木、暖白墙面，真实材质，柔和光影'; style.setAttribute('aria-label', '想要的风格');
        ask.append(node('p', '会把这张全景和风格描述发给 OpenAI，按次收费。', 'muted'), style, button('发送并生成', 'button', () => send(style.value)));
        parts.push(ask);
      }
    }
    if (list.length) {
      const web = button(`做成漫游网页（${list.length} 间）`, 'button tool', tour);
      web.id = 'shots-tour';
      parts.push(web);
    }
    host.replaceChildren(...parts);
    for (const b of host.querySelectorAll('button')) b.disabled = busy;
  }

  return { standing, refresh, forget: () => { current = null; painted.clear(); } };
}

// ---- a web page for the client: runs from the disk, without a server ---------------------------------------------------
function tourViewer(views) {
  const canvas=document.querySelector('canvas'), ctx=canvas.getContext('2d'), nav=document.querySelector('nav');
  let active, yaw=0, pitch=0, zoom=1, pixels, timer, frame, previous;
  function draw(quick=false) {
    if(!pixels)return;
    const scale=Math.min(devicePixelRatio,(quick?680:1800)/Math.max(innerWidth,innerHeight));
    const w=canvas.width=Math.round(innerWidth*scale), h=canvas.height=Math.round(innerHeight*scale);
    const out=ctx.createImageData(w,h), dst=new Uint32Array(out.data.buffer);
    const f=Math.max(w,h)*.48*zoom, c=Math.cos(pitch), s=Math.sin(pitch);
    for(let y=0;y<h;y++){
      const up=(h/2-y)/f, z=c-up*s, t=s+up*c;
      for(let x=0;x<w;x++) {
        const r=(x-w/2)/f, a=(yaw+Math.atan2(r,z))/(2*Math.PI)+.5;
        const b=.5-Math.atan2(t,Math.hypot(z,r))/Math.PI;
        dst[y*w+x]=pixels.rgb[Math.min(pixels.h-1,Math.floor(b*pixels.h))*pixels.w+Math.floor((a-Math.floor(a))*pixels.w)];
      }
    }
    ctx.putImageData(out,0,0);
  }
  function update(){
    if(!frame)frame=requestAnimationFrame(()=>{frame=0;draw(true);});
    clearTimeout(timer);timer=setTimeout(()=>draw(),130);
  }
  function select(i) {
    active=i;
    const im=new Image();
    im.onload=()=>{
      if(i!==active)return;
      const src=document.createElement('canvas'),g=src.getContext('2d');
      src.width=im.width;src.height=im.height;g.drawImage(im,0,0);
      pixels={rgb:new Uint32Array(g.getImageData(0,0,im.width,im.height).data.buffer),w:im.width,h:im.height};
      yaw=0;pitch=views[i].pitch;zoom=1;
      Array.from(nav.children).forEach((btn,j)=>btn.setAttribute('aria-pressed',String(i===j)));
      draw();
    };
    im.src=views[i].src;
  }
  views.forEach((v,i)=>{
    const b=document.createElement('button');b.textContent=v.name;b.onclick=()=>select(i);nav.append(b);
  });
  canvas.onpointerdown=e=>{previous=e;canvas.setPointerCapture(e.pointerId);};
  canvas.onlostpointercapture=canvas.onpointerup=()=>{previous=null;};
  canvas.onpointermove=e=>{
    if(!previous)return;
    const k=2/Math.max(innerWidth,innerHeight)/zoom;
    yaw+=(previous.clientX-e.clientX)*k;
    pitch=Math.max(-1.55,Math.min(1.55,pitch+(e.clientY-previous.clientY)*k));previous=e;update();
  };
  canvas.onwheel=e=>{zoom=Math.min(3,Math.max(.72,zoom*Math.exp(-e.deltaY*.001)));update();};
  window.onresize=update;select(0);
}

function exportTour(views, file) {
  const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>全景漫游</title><style>body{margin:0;background:#231e19;overflow:hidden}canvas{width:100vw;height:100dvh;touch-action:none;cursor:grab}
  nav{position:fixed;left:5%;right:5%;bottom:5%;display:flex;justify-content:center;gap:6px;flex-wrap:wrap;max-height:28vh;overflow:auto}
  button{padding:10px 18px;border:0;border-radius:30px;background:#25231ee3;color:white;font:15px system-ui;cursor:pointer}
  button[aria-pressed=true]{color:#332b25;background:#fff3d9}</style><canvas></canvas><nav></nav>
  <script>(${tourViewer.toString()})(${JSON.stringify(views).replaceAll('<','\\u003c')})<\/script>`;
  save(new Blob([html],{type:'text/html'}),fileName(file, '全景漫游.html'));
}
