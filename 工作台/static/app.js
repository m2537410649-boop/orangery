'use strict';

const {
  KINDS, SPACES, ZONES, WALLS, CLOSED, SOLID_KINDS, POLYLINE, closedFeature,
  dist, pointOK, midpoint, geometry, inRing, validFeature, validPoints, rectangle, distanceToSegment, pullSide, sideForArea
} = FeatureGeometry;

const $ = id => document.getElementById(id);
const svg = $('drawing');
const selectionToolbar=$('selection-toolbar'), selectionActions=$('selection-toolbar-actions');
const toolbarHandle=$('selection-toolbar-handle'), canvas=$('canvas');
let toolbarPosition=null, toolbarDrag=null, toolbarMotion=null;
const NS = 'http://www.w3.org/2000/svg';
const floorShade = f => (Number(f.id.split('-').at(-1))||0) % 5;
const ANNOTATIONS = {height:'高度', sill:'窗台离地', width:'标注宽度', depth:'标注深度'};
const roomUses=['客厅','餐厅','厨房','主卧','次卧','卧室','卫生间','客卫','主卫',
  '玄关','过道','书房','儿童房','洗衣房','衣帽间','储藏间','多功能房'];
const roomUseAliases=new Map([['客廳','客厅'],['餐廳','餐厅'],['客餐廳','客餐厅'],['廚房','厨房'],['主臥','主卧'],['次臥','次卧'],['臥室','卧室'],['衛浴','卫生间'],['玄關','玄关'],['走廊','过道'],['書房','书房'],['兒童房','儿童房'],['衣帽間','衣帽间'],['储藏室','储藏间'],['儲藏室','储藏间'],['儲藏間','储藏间'],['多功能室','多功能房']]);
const order = ['room','balcony','ac-outdoor','bay-window','wall','wall-load','wall-partition','beam','beam-edge','column','flue','pipe','opening','door','window','ignore'];
const visibility = Object.fromEntries(['original', ...Object.keys(KINDS)].map(k => [k,true]));
const state = {drawing:null, features:[], base:new Map(), selected:null, openKind:null, wallGroupsOpen:false, soloKind:null, evidenceId:null, source:null, box:null,
               fit:null, sketch:null, region:null, merge:null, drag:null, geom:null, hover:null, activeVertex:null, snapping:true, undo:[], busy:false, next:1, savedFeatures:new Map(), engine:'hybrid', planView:true, activeEdge:null};
let originalLayer, overlayLayer, compareLayer, markerLayer, labelsLayer, draftLayer, guideLayer, beforeClip, afterClip;
let sketchCompleted=false;
const wallGroup='walls';
const layerVisible=kind=>state.soloKind
  ?state.soloKind===kind || (state.soloKind===wallGroup && WALLS.has(kind))
  :visibility[kind];
const comparing=()=>WallWorkflow.active() && WallWorkflow.view()==='compare';
let overlays = new Map(), zoomNumber;
let layerSnapEdges = [];
const motionPreference=window.matchMedia('(prefers-reduced-motion: reduce)');
const chromeAnimations=new WeakMap();
const chromeMotion={
  focus:{duration:'--calm',from:{opacity:.48,transform:'translateY(5px)'}},
  text:{duration:'--calm',from:{opacity:0}},
  row:{duration:'--calm',from:{opacity:.50,transform:'translateX(-6px)'}},
  choice:{duration:'--quick',from:{opacity:0}},
  message:{duration:'--quick',from:{opacity:.62,transform:'translateY(2px)'}}
};

function revealChrome(element,effect='focus',delay=0){
  if(motionPreference.matches || !element?.isConnected) return;
  chromeAnimations.get(element)?.cancel();
  const motion=chromeMotion[effect], styles=getComputedStyle(element);
  const animation=element.animate([motion.from,{opacity:styles.opacity,filter:'none',transform:'none'}],{
    duration:parseFloat(styles.getPropertyValue(motion.duration))||220,delay,
    easing:styles.getPropertyValue('--ease').trim()||'ease-out',fill:'backwards'
  });
  chromeAnimations.set(element,animation);
}
function fadeChrome(element,from,to,leaving=false){
  const styles=getComputedStyle(element);
  return element.animate([from,to],{
    duration:parseFloat(styles.getPropertyValue(leaving?'--quick':'--calm')),
    easing:leaving?'ease-in':styles.getPropertyValue('--ease').trim(),
    fill:leaving?'both':'backwards'
  });
}
function visiblePaint(element){
  const {opacity,filter,transform}=getComputedStyle(element);
  return {opacity,filter,transform};
}
function revealRows(group){
  for(const [index,row] of Array.from(group.children).slice(0,7).entries()){
    revealChrome(row,'row',index*24);
  }
}
function revealSequence(elements,delay=0,step=14){
  let index=0;
  for(const element of elements){
    if(element.closest('[hidden]')) continue;
    const offset=delay+Math.min(index++*step,110);
    if(element.matches('.choice-group')){
      revealChrome(element.querySelector('legend'),'choice',offset);
      revealSequence(element.querySelectorAll('.choice-option'),offset,7);
    }else{
      revealChrome(element,'choice',offset);
    }
  }
}
function setMotionText(element,value){
  if(element.textContent===value) return;
  element.textContent=value;
  revealChrome(element,'message');
}
const format = (n, digits=1) => new Intl.NumberFormat('zh-CN',{maximumFractionDigits:digits}).format(n);
const meters = n => n.toFixed(2)+' m²';
const mm = n => format(n)+' mm';
const coordinate = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:0,useGrouping:false});
const round = n => Math.round(n*1000)/1000;
const visibleFeature = f => !f.referenceFace || f.edited || f.reviewed;
const current = () => WallWorkflow.active()?WallWorkflow.current():RoomTools.features().find(f=>f.id===state.selected);
const wallBasis = f => f.kind==='wall-partition' && !['marked','manual'].includes(f.wallBasis) ? 'inferred' : f.wallBasis;
const label = f => f.name || (wallBasis(f)==='inferred'?'推测非承重墙':KINDS[f.kind]) + ' ' + f.id.split('-').at(-1);
const sf = (tag, attrs={}) => {
  const el = document.createElementNS(NS,tag);
  for(const [key,value] of Object.entries(attrs)) el.setAttribute(key,value);
  return el;
};
const node = (tag, value, css) => {
  const el=document.createElement(tag);
  if(value != null) el.textContent=value;
  if(css) el.className=css;
  return el;
};
function button(value, fn, css='subtle') {
  const el=node('button', value, 'button '+css);
  el.type='button';
  el.addEventListener('click',fn);
  return el;
}
function status(text, error=false) {
  const message=$('status');
  message.classList.toggle('error',error);
  setMotionText(message,text);
}
function metric(f) {
  const g=geometry(f);
  if(f.rawAi) return f.aiProb!=null ? `${mm(g.length)} · ${format(f.aiProb,1)}%` : mm(g.length);
  if(ZONES.has(f.kind) || f.kind==='flue' || f.kind==='pipe') return meters(g.area);
  if(f.wallId) return (f.length/1000).toFixed(2)+' m';
  if(f.solid && WALLS.has(f.kind)) return f.thickness!=null ? mm(f.thickness)+' 厚' : meters(g.area);
  if(f.solid && f.kind==='window') return mm(Math.max(...g.span));
  if(f.kind==='beam'||f.kind==='column') return g.span.map(v=>format(v)).join(' × ')+' mm';
  return mm(g.length);
}
function requestHeaders(extra={}) {return {'X-CAD-Workbench':'1',...extra};}
function hasChanges() {
  return state.features.length!==state.base.size || state.features.some(f=>f.edited || f.reviewed || !state.base.has(f.id));
}
let commitRoomName=null;
function rememberSavedFeatures(){
  state.savedFeatures=new Map(state.features.map(feature=>[feature.id,feature]));
}
function correctionState(){
  if(state.features.length!==state.savedFeatures.size) return 'drawing';
  let reviewChanged=false;
  for(const feature of state.features){
    const saved=state.savedFeatures.get(feature.id);
    if(!saved) return 'drawing';
    if(saved===feature) continue;
    const {reviewed:wasReviewed,...previous}=compact(saved);
    const {reviewed,...current}=compact(feature);
    if(JSON.stringify(previous)!==JSON.stringify(current)) return 'drawing';
    reviewChanged ||= wasReviewed!==reviewed;
  }
  return reviewChanged?'review':null;
}
function unsavedCorrections(){return !!correctionState();}
// Another drawing opens as its own project and this one is already saved, so nothing needs to be asked
function canReplace() {
  commitRoomName?.();
  return true;
}
async function fetchDrawing(source, scope, unit, region, onPreview) {
    const headers=requestHeaders({'X-Drawing-Scope':scope,'X-Drawing-Unit':unit,'X-Drawing-Engine':state.engine,
      ...(region?{'X-Drawing-Region':region.join(',')}: {}),
      ...(Quote.wants() && !scope && !region?{'X-Drawing-Prefer':'plan'}:{}),
      ...(onPreview?{'Accept':'application/x-ndjson'}:{})});
    const res=await fetch('/api/analyze',{method:'POST',headers:{...headers,'Content-Type':'application/octet-stream'},body:source});
    let data;
    if(res.ok && res.headers.get('Content-Type')?.includes('application/x-ndjson') && res.body){
      const reader=res.body.pipeThrough(new TextDecoderStream()).getReader();
      let pending='', thumbnails=[];
      const message=line=>{
        if(!line.trim()) return;
        const entry=JSON.parse(line);
        if(entry.type==='preview'){thumbnails=entry.data.thumbnails||[];onPreview?.(entry.data);}
        if(entry.type==='complete') data=entry.data;
        if(entry.type==='error') throw new Error(entry.error);
      };
      try{
        while(true){
          const {done,value}=await reader.read();
          if(done) break;
          pending+=value;
          const lines=pending.split('\n');
          pending=lines.pop();
          lines.forEach(message);
        }
        message(pending);
      }finally{
        await reader.cancel().catch(()=>{});
      }
      if(!data) throw new Error('未收到完整识别结果，请重新导入 DXF。');
      const byScope=new Map(thumbnails.map(item=>[item.id,item.lines]));
      for(const entry of data.scopes||[]) entry.thumbnail=byScope.get(entry.id);
    }else{
      data=await res.json();
      if(!res.ok) throw new Error(data.error);
    }
    if(!data.layerMode) throw new Error('工作台仍在使用旧版服务。请重新启动工作台后再识别。');
    if(!onPreview && source===state.source){
      const known=new Map((state.drawing?.scopes||[]).map(entry=>[entry.id,entry.thumbnail]));
      for(const entry of data.scopes||[]) entry.thumbnail=known.get(entry.id);
    }
    return data;
}
function showDrawing(source,data,unit) {
    $('workspace').dataset.loaded='true';
    state.source=source; state.drawing=data; state.base=new Map(); state.features=[];
    WallWorkflow.reset();
    BuildingModel.reset();
    ProductionWorkflow.reset();
    Quote.reset();
    commitRoomName=null;
    state.selected=null;  state.sketch=null; state.region=null; state.merge=null; state.geom=null; state.hover=null; state.activeVertex=null; state.activeEdge=null; state.drag=null; state.undo=[]; state.planView=true; instructions(''); state.next=1;
    state.features=(data.features||[]).map(f=>({...f,reviewed:false,edited:false}));
    state.base=new Map(state.features.map(f=>[f.id,structuredClone(f)]));
    rememberSavedFeatures();
    WallWorkflow.syncModelFromStage1();
    $('filename').textContent=source.name;
    if(data.needsUnit || data.scopes?.some(scope=>scope.id!=='model')) $('sheet-settings').open=true;
    $('drop').title=source.name+' · '+format(source.size/1024,0)+' KB';
    setChoiceValue($('unit'),unit);
    const scopes=data.scopes?.length?data.scopes.map(scope=>[scope.id,scope.title]):[['','请先选择单位']];
    if(data.scope?.startsWith('region:')) scopes.push([data.scope,'自定义框选范围']);
    setChoiceRows($('scope'),scopes,data.scope||'');
    renderSheetFrames(data);
    const diagnostics=[...(data.warnings||[]),...(data.diagnostics||[]).slice(0,35).map(String)];
    $('diagnostics').hidden=!diagnostics.length;
    $('warnings').replaceChildren(...diagnostics.map(w=>node('li',w)));
    state.openKind='room'; state.soloKind=state.evidenceId=null;
    state.wallGroupsOpen=false;
    $('objects').scrollTop=0;
    initializePlot();
    render();
    $('resume-bar').hidden=true;
    earlierOffered=ProjectStore.begin(source,data,unit);
    overlayLayer.classList.add('arriving');
    revealChrome($('result-title').parentElement,'focus',18);
    revealRows($('objects'));
    revealChrome($('action-dock'),'focus',56);
    revealSequence($('action-dock').querySelectorAll('#drawing-tools button,.dock-tools > button,.dock-tools > details > summary'),56);
    revealChrome($('view-title').parentElement,'focus',32);
    revealChrome($(WallWorkflow.active()?'wall-metrics':'review-metrics'),'message',72);
    if(data.needsUnit) $('file-actions').open=true;
    updateEngineBadge(data);
    window.AITrainerUI?.onDrawingLoaded?.();
    const aiMsg=data.aiSummary && !data.aiSummary.error
      ? (data.aiSummary.raw
          ? `${data.aiSummary.displayName || '纯 AI'} (${data.aiSummary.modelTag} 零修饰)${data.aiSummary.clementineVersion ? ` + Clementine ${data.aiSummary.clementineVersion}` : ''} · ${data.aiSummary.walls} 墙线 · ${data.aiSummary.windows} 窗线 · ${data.aiSummary.doors} 门线${data.aiSummary.flues ? ` · ${data.aiSummary.flues} 烟道线` : ''}${data.aiSummary.rooms ? ` · ${data.aiSummary.rooms} 间房` : ''}`
          : `纯 AI (${data.aiSummary.modelTag}) 已独立完成识别 · ${data.aiSummary.walls} 墙 · ${data.aiSummary.windows} 窗 · ${data.aiSummary.doors} 门${data.aiSummary.flues ? ` · ${data.aiSummary.flues} 烟道` : ''} · ${data.aiSummary.rooms} 房`)
      : '已完成识别';
    status(data.needsUnit?'DXF 没有可用的单位设置。请先选择已知原图单位。':
      data.needsRegion?data.warnings?.[0]||'图面范围太大，请用「框选范围」圈出一张平面。':
      aiMsg,data.needsUnit||data.needsRegion);
}
function resetDrawingControls() {
  setChoiceValue($('unit'),state.drawing?.unitSource==='manual'?state.drawing.unit:'auto');
  setChoiceValue($('scope'),state.drawing?.scope||'');
}
let earlierOffered=null;         // resolves to true when this drawing was worked on before and the page asks whether to go on
async function load(source, scope='', unit='auto', region=null) {
  if(state.busy || !canReplace()){
    resetDrawingControls();
    return;
  }
  if(!await ProjectStore.flush()){resetDrawingControls();status('当前项目还没保存成功，请稍后再换图。',true);return;}
  state.busy=true;
  WallWorkflow.sync();
  $('drop').disabled=$('open-empty').disabled=true;
  status('正在本机读取并识别 DXF…');
  try {
    showDrawing(source,await fetchDrawing(source,scope,unit,region,showImportPreview),unit);
  } catch(err) {
    resetDrawingControls();
    status(err.message || '读取 DXF 失败。',true);
  } finally {
    state.busy=false;
    $('import-preview').setAttribute('hidden','');$('import-preview').replaceChildren();
    $('drop').disabled=$('open-empty').disabled=false;
    WallWorkflow.sync();
    if(state.source===source) Quote.loaded();
  }
  if(state.source===source && state.engine==='hybrid' && !ProductionWorkflow.expertTools() && !await earlierOffered) void ProductionWorkflow.present();
}
function openFile(file) {
  if(!file) return;
  if(/\.dwg$/i.test(file.name)){
    $('launch-note').hidden=false;
    status('这是 DWG。请在 AutoCAD 里点「文件 → 另存为」，格式选 DXF，再把存出来的文件拖进来。',true); return;
  }
  $('launch-note').hidden=true;
  if(/\.(juyuan|atlas)$/i.test(file.name)){ProjectStore.importFile(file);return;}
  if(!/\.dxf$/i.test(file.name) || !file.size || file.size>64*1024**2){
    status('请选择 64 MB 以内的 DXF。',true); return;
  }
  load(file);
}
function pathData(points, closed=false) {
  return 'M'+points.map(p=>p[0]+','+(-p[1])).join('L')+(closed?'Z':'');
}
const featurePath=f=>pathData(f.points,closedFeature(f))+(f.holes||[]).map(ring=>pathData(ring,true)).join('');
const dashedBeam=f=>['beam','beam-edge'].includes(f.kind) && (f.dashed===true || Boolean(f.sourceLine?.dashPattern?.length));
const beamDash=[6,4];
function originalPaths(drawing) {
  const paths=new Map();
  let last;
  drawing.original.forEach((points,index)=>{
    const [, , , , , , pattern=[],stroke]=drawing.originalSources?.[index]||[];
    const key=pattern.join(' ');
    if(!paths.has(key)) paths.set(key,[]);
    const commands=paths.get(key), [[x,y], [endX,endY]]=points;
    const continues=key && stroke!=null && last?.stroke===stroke && last.x===x && last.y===y;
    commands.push(continues?'L'+endX+','+(-endY):pathData(points));
    last={stroke,x:endX,y:endY};
  });
  return paths;
}
function visibleDashes(pattern,scale) {
  const cycle=pattern.reduce((total,n)=>total+n,0);
  const zoom=Math.max(scale,8/cycle);
  return pattern.map(n=>Math.max(.6,n*zoom));
}
function renderSheetFrames(data){
  const scopes=(data.scopes||[]).filter(scope=>scope.thumbnail?.length && scope.bounds);
  const panel=$('sheet-frames');
  panel.hidden=scopes.length<2 || WallWorkflow.active();
  panel.open=scopes.length>1 && data.needsRegion===true;
  $('sheet-cards').replaceChildren(...scopes.map(scope=>{
    const card=button(scope.title,()=>{if(!state.busy && !WallWorkflow.active()) load(state.source,scope.id,choiceValue($('unit')));},'tool sheet-card');
    card.setAttribute('aria-current',String(scope.id===data.baseScope));
    const [x0,y0,x1,y1]=scope.bounds;
    const image=sf('svg',{viewBox:[x0,-y1,Math.max(1,x1-x0),Math.max(1,y1-y0)].join(' '),'aria-hidden':'true'});
    image.append(sf('path',{d:scope.thumbnail.map(line=>pathData(line)).join(''),'vector-effect':'non-scaling-stroke'}));
    card.prepend(image);
    return card;
  }));
}
function showImportPreview(data){
  if(!data.bounds || !data.original.length) return;
  const image=$('import-preview'), [x0,y0,x1,y1]=data.bounds;
  image.setAttribute('viewBox',[x0,-y1,Math.max(1,x1-x0),Math.max(1,y1-y0)].join(' '));
  image.replaceChildren(...Array.from(originalPaths(data),([pattern,commands])=>{
    return sf('path',{d:commands.join(''),class:'original','vector-effect':'non-scaling-stroke',
      ...(pattern?{'stroke-dasharray':beamDash.join(' ')}:{})});
  }));
  image.removeAttribute('hidden');
  status('原图已读取，正在识别构件…');
}
function syncCompare(){
  if(!comparing() || !beforeClip || !afterClip) return;
  const matrix=svg.getScreenCTM();
  if(!matrix) return;
  const rect=svg.getBoundingClientRect(), inverse=matrix.inverse();
  const left=new DOMPoint(rect.left,rect.top).matrixTransform(inverse);
  const right=new DOMPoint(rect.right,rect.bottom).matrixTransform(inverse);
  const fraction=$('compare-split').valueAsNumber/100;
  const split=left.x+(right.x-left.x)*fraction;
  for(const [clip,x,width] of [[beforeClip,left.x,split-left.x],[afterClip,split,right.x-split]]){
    for(const [key,value] of Object.entries({x,y:left.y,width,height:right.y-left.y})) clip.setAttribute(key,value);
  }
  $('wall-divider').style.setProperty('--split',fraction*100+'%');
}
let sketchPointer=null, shiftHeld=false;
function refreshSketchTip(){
  const tip=$('sketch-tip'), s=state.sketch;
  tip.hidden=!s || !sketchPointer || sketchCompleted;
  if(tip.hidden) return;
  if(s.wallOp==='door'){
    tip.textContent=`点击墙面开 ${s.doorWidth||900} mm 门洞`;
  }else if(s.wallOp==='split'){
    tip.textContent=s.points.length?'点对面那一边':'点房间的一边';
  }else if(s.shape==='wall'){
    tip.textContent=s.points.length
      ? `点终点或键入长度+Enter · Tab 切${WallWorkflow.ALIGN_LABELS[s.align||'center']}`
      : '点选新墙起点（看四向距墙标尺与对齐线）';
  }else{
    tip.textContent=s.points.length?(WALLS.has(s.kind)&&s.wallOp!=='cut'?'点终点，或直接输入长度':'点选下一个角点'):'点选起点';
  }
  const canvas=$('canvas').getBoundingClientRect();
  tip.style.left=Math.max(4,Math.min(sketchPointer[0]-canvas.left+14,canvas.width-tip.offsetWidth-5))+'px';
  tip.style.top=Math.max(4,Math.min(sketchPointer[1]-canvas.top+18,canvas.height-tip.offsetHeight-5))+'px';
}
function sketchHover(sketch,hover){
  if(!hover) return hover;
  const anchor=sketch.points.at(-1);
  if(sketch.wallOp==='split') return anchor && !shiftHeld?{...hover,point:WallWorkflow.constrainOrtho(anchor,hover.point,true)}:hover;
  if(sketch.shape==='wall' && anchor){
    let pt=hover.point;
    const orthoOn=sketch.ortho!==false && !shiftHeld;
    if(orthoOn) pt=WallWorkflow.constrainOrtho(anchor,pt,true);
    const length=Number(sketch.lengthEntry);
    if(length>0){
      const dx=pt[0]-anchor[0], dy=pt[1]-anchor[1], d=Math.hypot(dx,dy);
      if(d>0.1) pt=[round(anchor[0]+length*dx/d), round(anchor[1]+length*dy/d)];
    }
    return {...hover,point:pt};
  }
  const length=Number(sketch.lengthEntry);
  if(!anchor || !(length>0)) return hover;
  const delta=hover.point.map((value,index)=>value-anchor[index]);
  const distance=Math.hypot(...delta);
  if(!distance) return hover;
  const point=sketch.shape==='rect'?[...hover.point]:anchor.map((value,index)=>value+length*delta[index]/distance);
  if(sketch.shape==='rect'){
    const axis=Number(Math.abs(delta[1])>Math.abs(delta[0]));
    point[axis]=anchor[axis]+Math.sign(delta[axis])*length;
  }
  return {point};
}
function handleSketchLength(event){
  const s=state.sketch, key=event.key;
  if(state.busy || !s || !WALLS.has(s.kind) || s.wallOp==='cut' || s.wallOp==='door' || !s.points.length ||
      event.target.closest('input,select,textarea,[contenteditable]') || event.isComposing || event.metaKey || event.ctrlKey || event.altKey ||
      (s.shape==='line' && s.points.length>=2)) return false;
  if(/^[0-9.]$/.test(key)){
    const entry=(s.lengthEntry||'')+key;
    if(/^\d{0,8}(\.\d{0,3})?$/.test(entry) && Number(entry)<=1e8) s.lengthEntry=entry;
  }else if(s.lengthEntry && key==='Backspace'){
    s.lengthEntry=s.lengthEntry.slice(0,-1);
  }else if(s.lengthEntry && key==='Escape'){
    s.lengthEntry='';
  }else if(s.lengthEntry && key==='Enter'){
    const h=sketchHover(s,state.hover), start=s.points.at(-1);
    if(s.shape==='wall'){
      if(!h || dist(start,h.point)<10){
        status('请先移动光标指示画墙方向，再输入长度。',true);
      }else{
        finishWallSegment(start,h.point);
      }
    }else if(h===state.hover || !h || dist(start,h.point)<.1 ||
       (s.shape==='rect' && Math.abs(start[0]-h.point[0])*Math.abs(start[1]-h.point[1])<1)){
      status('请先用光标指定方向和墙厚，再输入长度。',true);
    }else if(s.shape==='rect'){
      finishRectangle(start,h.point);
    }else{
      s.points.push(h.point);s.lengthEntry='';state.hover=null;
      if(s.shape==='line') finishSketch();
    }
  }else return false;
  event.preventDefault();drawPreview();return true;
}
function initializePlot() {
  originalLayer=sf('g'); overlayLayer=sf('g'); labelsLayer=sf('g'); markerLayer=sf('g'); draftLayer=sf('g'); guideLayer=sf('g');
  compareLayer=sf('g');
  const defs=sf('defs');
  beforeClip=sf('rect');afterClip=sf('rect');
  for(const [id,rect] of [['before-clip',beforeClip],['after-clip',afterClip]]){
    const clip=sf('clipPath',{id});clip.append(rect);defs.append(clip);
  }
  svg.replaceChildren(defs,originalLayer,overlayLayer,compareLayer,labelsLayer,draftLayer,markerLayer,guideLayer);
  const d=state.drawing;
  const enabled=!!d?.bounds;
  for(const id of ['fit','region','minus','plus','load-corrections','snap-toggle']) $(id).disabled=!enabled;
  for(const id of ['add','save-corrections','dxf-export']) $(id).disabled=!enabled||d.needsRegion;
  $('empty').hidden=enabled;
  $('survey-readout').hidden=!enabled;
  setCursorReadout(null);
  if(!enabled){state.box=state.fit=null; return;}
  for(const [pattern,commands] of originalPaths(d)){
    const path=sf('path',{d:commands.join(''),class:'original','vector-effect':'non-scaling-stroke'});
    if(pattern) path.dataset.dashes=pattern;
    originalLayer.append(path);
  }
  // the home itself, with the same margin as in every other layer: the sheet does not move when the layer changes
  const plan=LayoutEngine.analyzePlan(BuildingModel.toEffectiveFeatures()), [x0,y0,x1,y1]=plan.zones.length?[plan.bounds.minX,plan.bounds.minY,plan.bounds.maxX,plan.bounds.maxY]:d.bounds;
  const pad=Math.max(x1-x0,y1-y0)*.07;
  state.fit=[x0-pad,-y1-pad,Math.max(1,x1-x0+2*pad),Math.max(1,y1-y0+2*pad)];
  fit();
}
/** id -> the name a room goes by everywhere: two bathrooms are 客卫 and 客卫2 on every layer. */
const LIVED=new Set(['room','balcony']);
function roomNames(features){
  const rooms=features.filter(f=>LIVED.has(f.kind)), names=HomeRules.displayNames(rooms.map(f=>({name:f.name,shape:f.kind})));
  return new Map(rooms.map((f,i)=>[f.id,names[i]]));
}
function list(selectedKind){
  const scroller=$('objects');
  scroller.hidden=!state.box;
  if(!state.box){scroller.replaceChildren();return;}
  const openBefore=new Set(Array.from(scroller.querySelectorAll('[data-group][aria-expanded="true"]'),row=>row.dataset.group));
  const opening=[];
  if(selectedKind && !WALLS.has(selectedKind)) state.openKind=selectedKind;
  const wall=WallWorkflow.active();
  const features=wall?WallWorkflow.list():RoomTools.features().filter(visibleFeature);
  const plotted=wall?WallWorkflow.plotFeatures().filter(f=>visibleFeature(f) && f.wallChange!=='cut'):features;
  const plottedCounts=new Map();
  for(const f of plotted) plottedCounts.set(f.kind,(plottedCounts.get(f.kind)||0)+1);
  const groups=new Map(), names=roomNames(features);
  $('room-count').textContent=(wall?BuildingModel.getDerivedRooms(WallWorkflow.view()).length:names.size)+' 间';
  for(const f of features){
    if(state.merge && !ZONES.has(f.kind)) continue;
    if(!groups.has(f.kind)) groups.set(f.kind,[]);
    groups.get(f.kind).push(f);
  }

  const wallLayers=[...WALLS].filter(kind=>plottedCounts.has(kind));

  function layerToggle(kind,name,available){
    const toggle=node('input',null,'layer-toggle');
    toggle.type='checkbox';
    toggle.dataset.layer=kind;
    toggle.setAttribute('aria-label','显示'+name);
    toggle.title='显示或隐藏'+name;
    const layers=kind===wallGroup?wallLayers:[kind];
    toggle.checked=available && layers.every(layerVisible);
    toggle.indeterminate=available && !toggle.checked && layers.some(layerVisible);
    toggle.disabled=!available;
    toggle.addEventListener('change',()=>{
      const checked=toggle.checked, hadFocus=document.activeElement===toggle;
      const refresh=state.soloKind || kind===wallGroup || WALLS.has(kind);
      state.soloKind=null;state.hover=null;
      for(const layer of layers) visibility[layer]=checked;
      if(refresh){
        list();
        if(hadFocus) scroller.querySelector('[data-layer="'+kind+'"]')?.focus({preventScroll:true});
      }
      plot();
    });
    return toggle;
  }

  function soloButton(kind,name,available=true){
    const active=state.soloKind===kind;
    const control=button(active?'恢复':'独显',()=>{
      state.soloKind=active?null:kind;state.hover=null;list();plot();
      scroller.querySelector('[data-solo="'+kind+'"]')?.focus({preventScroll:true});
    },'tool layer-solo');
    control.dataset.solo=kind;
    control.setAttribute('aria-label',active?'恢复图层组合':'只看'+name);
    control.setAttribute('aria-pressed',String(active));
    control.disabled=!available;
    return control;
  }

  const original=node('div',null,'group-head original-group');
  const originalLabel=node('label','DXF 原图');
  const originalToggle=layerToggle('original',' DXF 原图',WallWorkflow.showOriginal());
  originalToggle.id='original-layer-toggle';originalLabel.htmlFor=originalToggle.id;
  original.append(originalToggle,originalLabel,soloButton('original',' DXF 原图',WallWorkflow.showOriginal()));
  const rows=[original], wallRows=[];
  if(wall){
    rows.push(buildStage2RoomsCard());
  }
  for(const [kind,name] of Object.entries(KINDS)){
    const members=groups.get(kind)||[], plottedCount=plottedCounts.get(kind)||0;
    if(!members.length && !plottedCount) continue;
    const isWall=WALLS.has(kind);
    if(isWall && !state.wallGroupsOpen) continue;
    const group=node('div',null,'object-group kind-'+kind);
    const head=node('div',null,'group-head');
    const toggle=layerToggle(kind,name,plottedCount>0);
    if(LIVED.has(kind)) members.sort((a,b)=>geometry(b).area-geometry(a).area);
    const expanded=(LIVED.has(kind) || state.openKind===kind) && members.length>0;
    const heading=node(members.length?'button':'div',null,'group-label');
    if(members.length){
      heading.type='button';
      heading.dataset.group=kind;
      heading.setAttribute('aria-expanded',String(expanded));
      heading.setAttribute('aria-controls','result-group-'+kind);
      heading.addEventListener('click',()=>{
        commitRoomName?.();
        const hadFocus=document.activeElement===heading;
        state.openKind=expanded?null:kind;
        list();
        const row=scroller.querySelector('[data-group="'+kind+'"]');
        if(hadFocus) row.focus({preventScroll:true});
        revealListRow(row);
      });
    }
    const swatch=node('i',null,'swatch');
    swatch.setAttribute('aria-hidden','true');
    heading.append(swatch,node('span',name),node('small',members.length||plottedCount,'count'));
    if(members.length){
      const arrow=node('i',null,'group-arrow');
      arrow.setAttribute('aria-hidden','true');
      heading.append(arrow);
    }
    head.append(toggle,heading,soloButton(kind,name,plottedCount>0));
    group.append(head);
    if(members.length){
      const items=node('div',null,'group-items');
      items.id='result-group-'+kind;
      items.hidden=!expanded;
      if(expanded && !openBefore.has(kind)) opening.push(items);
      for(const f of expanded?members:[]){
        const row=node('button',null,'object-row');
        row.type='button';
        row.dataset.id=f.id;
        row.setAttribute('aria-current',String(f.id===state.selected));
        const title=wall?(WallWorkflow.view()!=='before' && BuildingModel.isWallDemolishedOrCut(f)?'拟拆 · ':'')+WallWorkflow.name(f):(f.reviewed?'✓ ':'')+(names.get(f.id)||label(f));
        if(names.has(f.id)) row.dataset.room=names.get(f.id);
        row.append(node('span',title),node('small',metric(f)));
        row.addEventListener('click',()=>select(f.id,false));
        items.append(row);
      }
      group.append(items);
    }
    (isWall?wallRows:rows).push(group);
  }
  if([...WALLS].some(kind=>groups.has(kind)||plottedCounts.has(kind))){
    const group=node('div',null,'object-group kind-wall wall-layer-group');
    const head=node('div',null,'group-head');
    const heading=button('墙体',()=>{
      commitRoomName?.();
      const hadFocus=document.activeElement===heading;
      state.wallGroupsOpen=!state.wallGroupsOpen;
      if(!state.wallGroupsOpen && WALLS.has(state.openKind)) state.openKind=null;
      list();
      const row=scroller.querySelector('[data-group="'+wallGroup+'"]');
      if(hadFocus) row?.focus({preventScroll:true});
      revealListRow(row);
    },'tool group-label wall-group-label');
    heading.dataset.group=wallGroup;
    heading.setAttribute('aria-expanded',String(state.wallGroupsOpen));
    heading.setAttribute('aria-controls','result-wall-layers');
    const swatch=node('i',null,'swatch'), arrow=node('i',null,'group-arrow');
    swatch.setAttribute('aria-hidden','true');arrow.setAttribute('aria-hidden','true');
    heading.replaceChildren(swatch,node('span','墙体'),arrow);
    const items=node('div',null,'wall-group-items');
    items.id='result-wall-layers';
    items.hidden=!state.wallGroupsOpen;
    if(state.wallGroupsOpen && !openBefore.has(wallGroup)) opening.push(items);
    items.append(...wallRows);
    head.append(layerToggle(wallGroup,'墙体',wallLayers.length>0),heading,
      soloButton(wallGroup,'墙体',wallLayers.length>0));
    group.append(head,items);
    rows.push(group);
  }
  if(rows.length===1 && state.drawing.needsRegion) rows.push(node('p','请先框选识别范围。','muted list-empty'));
  scroller.replaceChildren(...rows);
  for(const items of opening) revealRows(items);
}
function buildStage2RoomsCard(){
  const card=node('div',null,'object-group wall-derived-card');
  card.id='wall-derived-rooms-card';
  fillStage2RoomsCard(card);
  return card;
}
function fillStage2RoomsCard(card){
  if(!card) return;
  const rooms=BuildingModel.getDerivedRooms(WallWorkflow.view());
  const totalArea=rooms.reduce((sum,r)=>sum+(Number(r.area)||0),0);
  const head=node('div',null,'group-head wall-derived-head');
  head.append(node('span','实时净面积','wall-derived-title'),node('small',`${rooms.length} 间 · ${meters(totalArea)}`,'count'));
  const items=node('div',null,'group-items wall-derived-list');
  for(const r of rooms){
    const row=node('button',null,'object-row wall-derived-row');
    row.dataset.room=r.name||'';
    row.type='button';
    row.title='回到第 1 步，改这间的名称和面积';
    row.addEventListener('click',()=>void editRoomInReview(r.pinId||r.id));
    const tag=r.editId?' · 已改范围':r.derivedFrom?.length>1?' · 已合并':String(r.pinId||'').startsWith('pin-auto-')?' · 新分割':'';
    row.append(node('span',(r.name||'未命名')+tag),node('small',meters(Number(r.area)||0)));
    items.append(row);
  }
  card.replaceChildren(head,items);
}
/** From the room list of step 2 straight to that room in step 1. */
async function editRoomInReview(pinId){
  if(state.busy) return;
  await ProductionWorkflow.goToStage('review');
  const base=BuildingModel.get()?.roomPins.find(p=>p.pinId===pinId)?.baseSpaceId;
  const room=RoomTools.features().find(f=>f.id===(RoomTools.planning()?pinId:base));
  if(room) select(room.id,true);
}
function renderStage2DerivedRooms(view,targetLayer,labelHost){
  if(!targetLayer) return;
  const rooms=BuildingModel.getDerivedRooms(view);
  let roomGroup=targetLayer.querySelector(':scope > g.wall-derived-rooms');
  if(!roomGroup){
    roomGroup=sf('g',{class:'wall-derived-rooms'});
    targetLayer.prepend(roomGroup);
  }
  const frag=document.createDocumentFragment();
  rooms.forEach((r,idx)=>{
    if(!r?.points || r.points.length<3) return;
    const d=pathData(r.points,true)+(r.holes||[]).map(h=>pathData(h,true)).join('');
    frag.append(sf('path',{d,'fill-rule':'evenodd',class:'wall-derived-room floor-'+(idx%5)}));
  });
  roomGroup.replaceChildren(frag);
  if(labelHost){
    for(const el of [...labelHost.querySelectorAll('text.wall-room-hint')]) el.remove();
    for(const r of rooms){
      if(!r?.center) continue;
      const t=sf('text',{'data-x':r.center[0],'data-y':-r.center[1],'data-label-for':r.pinId||r.id,class:'wall-room-hint'});
      labelRoom(t,(r.name?r.name+' · ':'')+meters(Number(r.area)||0),r.points);
      labelHost.append(t);
    }
  }
}
function compareLabelHost(){
  let host=compareLayer.querySelector(':scope > g.compare-labels');
  if(!host){host=sf('g',{class:'compare-labels'});compareLayer.append(host);}
  return host;
}
function refreshStage2DerivedOverlay(){
  if(!WallWorkflow.active() || !overlayLayer) return;
  const split=comparing();
  renderStage2DerivedRooms(split?'before':WallWorkflow.view(),overlayLayer,labelsLayer);
  if(split) renderStage2DerivedRooms('after',compareLayer,compareLabelHost());
  fillStage2RoomsCard($('wall-derived-rooms-card'));
  syncView();
}
BuildingModel.subscribe(kind=>{
  if(kind!=='preview' && kind!=='reset') ProjectStore.touch();
  if(kind==='derived' || kind==='preview') refreshStage2DerivedOverlay();
  if(kind==='derived' && RoomTools.planning() && !state.busy && !state.drag && !ProductionWorkflow.active()) render();
  if(kind==='edits-skipped') status(`墙体又改过，「${BuildingModel.skippedRooms().join('」「')}」之前手动改的范围对不上了，已按新的墙重算；撤销这次拆改会恢复。`,true);
  if(kind==='cuts-lost') status('原墙轮廓已改动，部分门洞或局部拟拆不再落在墙上，已取消，请重新标记。',true);
});
function plot() {
  if(!originalLayer) return;
  if(!state.box) return;
  const wall=WallWorkflow.active(), split=comparing(), showOriginal=layerVisible('original') && WallWorkflow.showOriginal();
  $('wall-divider').hidden=!split;
  for(const group of [originalLayer,overlayLayer,labelsLayer]){
    if(split) group.setAttribute('clip-path','url(#before-clip)');
    else group.removeAttribute('clip-path');
  }
  compareLayer.setAttribute('clip-path','url(#after-clip)');
  compareLayer.replaceChildren();
  originalLayer.hidden=!showOriginal;
  originalLayer.setAttribute('display',showOriginal?'inline':'none');
  overlayLayer.replaceChildren(); labelsLayer.replaceChildren(); overlays=new Map();
  layerSnapEdges=[];
  const features=wall?WallWorkflow.plotFeatures(split?'before':undefined):RoomTools.features();
  const names=roomNames(features);
  function draw(features,layer,secondary=false){
  for(const kind of order){
    if(!layerVisible(kind)) continue;
    for(const f of features){
      if(f.kind!==kind || !visibleFeature(f)) continue;
      const closed=closedFeature(f);
      for(const ring of secondary||split?[]:[f.points,...(f.holes||[])]){
        const n=ring.length;
        for(let i=0;i<(closed?n:n-1);i++){
          layerSnapEdges.push({a:ring[i],b:ring[(i+1)%n],id:f.id,kind,
            start:closed||i>0?'corner':'end',end:closed||i<n-2?'corner':'end'});
        }
      }
      const attrs={d:featurePath(f),'fill-rule':'evenodd',class:'object kind-'+kind+(closed?' closed':'')+(f.solid?' solid':'')+(f.rawAi?' raw-ai':'')+(kind==='room'?' floor-'+floorShade(f):''),
                   'data-solid':String(f.solid===true),
                   'data-id':f.targetId||f.id,'vector-effect':'non-scaling-stroke'};
      if(dashedBeam(f)) attrs['stroke-dasharray']=beamDash.join(' ');
      if(names.has(f.id)) attrs['data-room']=names.get(f.id);
      if(f.wallChange) {attrs.class+=' wall-'+f.wallChange;attrs['data-wall-change']=f.wallChange;}
      const path=sf('path',attrs);
      path.append(sf('title')); path.firstChild.textContent=(wall?WallWorkflow.name(f):label(f))+' · '+metric(f);
      layer.append(path); overlays.set(secondary?'after:'+f.id:f.id,path);
      if(!closed && !secondary){
        const hit=sf('path',{d:attrs.d,class:'object-hit kind-'+kind,'data-id':attrs['data-id'],'vector-effect':'non-scaling-stroke'});
        hit.append(sf('title')); hit.firstChild.textContent=path.firstChild.textContent;
        layer.append(hit);
      }
      if(!secondary && !f.rawAi && (ZONES.has(kind) || ['door','window'].includes(kind))){
        const at=geometry(f).pos;
        const t=sf('text',{'data-x':at[0],'data-y':-at[1],'data-label-for':f.id});
        if(!ZONES.has(kind)) t.classList.add('detail-label');
        t.textContent=ZONES.has(kind)?(names.get(f.id) || f.name || KINDS[kind])+' · '+metric(f):label(f)+' · '+metric(f);
        if(ZONES.has(kind)) labelRoom(t,t.textContent,f.points);
        labelsLayer.append(t);
      }
    }
  }
  }
  draw(features,overlayLayer);
  if(wall){
    renderStage2DerivedRooms(split?'before':WallWorkflow.view(),overlayLayer,labelsLayer);
  }
  // one hit area per wall a person can pick; the recognised body underneath is only the picture
  if(wall && WallWorkflow.changes()){
    for(const f of BuildingModel.getWallPieces()){
      if(!f.wallId || !layerVisible(f.kind)) continue;
      const seg=sf('path',{d:pathData(f.points,true),class:'wall-piece'+(f.outer?' outer':''),'data-id':f.id,'vector-effect':'non-scaling-stroke'});
      seg.append(sf('title'));seg.firstChild.textContent=WallWorkflow.name(f)+' · '+metric(f);
      overlayLayer.append(seg);overlays.set(f.id,seg);
    }
  }
  if(split){
    draw(WallWorkflow.plotFeatures('after'),compareLayer,true);
    renderStage2DerivedRooms('after',compareLayer,compareLabelHost());
  }
  mark();
}
function mark(){
  syncSketchActions();
  for(const path of overlays.values()) path.classList.toggle('selected',path.dataset.id===state.selected);
  draftLayer?.replaceChildren();
  const f=current();
  markHandles(f);
  if(f && !f.edited && f.id===state.evidenceId && !WallWorkflow.active()){
    for(const {points,dash} of f.evidenceLines||[]){
      draftLayer.append(sf('path',{d:pathData(points),class:'evidence-line',
        ...(dash?{'stroke-dasharray':beamDash.join(' ')}:{}),'vector-effect':'non-scaling-stroke'}));
    }
  }
  drawPreview();
  syncView();
}
function markHandles(feature){
  const layer=markerLayer;
  if(!layer) return;
  const editing=state.sketch || state.region || state.merge;
  if(!feature && !editing && layer.firstElementChild && !motionPreference.matches){
    if(layer.classList.contains('retiring-handles')) return;
    layer.classList.add('retiring-handles');
    const fade=fadeChrome(layer,{opacity:1},{opacity:0},true);
    fade.onfinish=()=>{
      layer.replaceChildren();
      layer.classList.remove('retiring-handles');
      fade.cancel();
    };
    return;
  }
  if(layer.classList.contains('retiring-handles')){
    for(const fade of layer.getAnimations()){
      fade.onfinish=null;
      fade.cancel();
    }
    layer.classList.remove('retiring-handles');
  }
  layer.replaceChildren();
  if(!feature || editing || feature.planWall || !layerVisible(feature.kind)) return;
  if(WallWorkflow.active()){
    if(WallWorkflow.changes() && feature.id.startsWith('new-wall-')){
      const axis=WallWorkflow.extractAxis(feature);
      if(axis){
        [axis.a,axis.b].forEach(([x,y],index)=>layer.append(sf('circle',{cx:x,cy:-y,r:6,
          class:'node handle wall-end-handle','data-node':'','data-radius':'6','data-wall-end':index})));
      }
    }
    return;
  }
  if(RoomTools.resizable(feature)) feature.points.forEach((a,index)=>{
    const b=feature.points[(index+1)%feature.points.length], length=dist(a,b);
    if(length<250) return;
    const grip=sf('g',{class:'side-grip'+(state.activeEdge===index?' active':''),'data-grip':index,'data-length':length,
      'data-at':`${(a[0]+b[0])/2} ${-(a[1]+b[1])/2}`,'data-turn':Math.atan2(-(b[1]-a[1]),b[0]-a[0])*180/Math.PI});
    grip.append(sf('title'),sf('rect',{x:-20,y:-10,width:40,height:20,class:'grip-hit'}),sf('rect',{x:-15,y:-3.5,width:30,height:7,rx:3.5,class:'grip-bar'}));
    grip.firstChild.textContent='拖动这条边改面积';
    layer.append(grip);
  });
  feature.points.forEach(([x,y],index)=>layer.append(sf('circle',{cx:x,cy:-y,r:4,
    class:'node handle'+(state.activeVertex===index?' active':''),
    'data-node':'','data-vertex':index})));
}
function previewPath(points,closed=false,css='draft'){
  guideLayer.append(sf('path',{d:pathData(points,closed),class:css,'vector-effect':'non-scaling-stroke'}));
}
function drawDimSegment(a,b,text,css='dim-line'){
  guideLayer.append(sf('line',{x1:a[0],y1:-a[1],x2:b[0],y2:-b[1],class:css,'vector-effect':'non-scaling-stroke'}));
  const mx=(a[0]+b[0])/2, my=-(a[1]+b[1])/2;
  const t=sf('text',{'data-dim-x':mx,'data-dim-y':my,class:'dim-label'});
  t.textContent=text;
  guideLayer.append(t);
}
function drawOtrackGuides(guides){
  if(!guides?.length) return;
  for(const g of guides){
    guideLayer.append(sf('line',{x1:g.from[0],y1:-g.from[1],x2:g.to[0],y2:-g.to[1],
      class:'otrack-line','vector-effect':'non-scaling-stroke'}));
  }
}
function drawWallDistanceHUD(origin,excludeId){
  const hits=WallWorkflow.wallDistances(origin,layerSnapEdges,excludeId);
  for(const hit of hits){
    if(hit.dist<40) continue;
    drawDimSegment(hit.from,hit.to,String(hit.dist),'dim-line');
  }
}
function drawPreview(){
  if(!guideLayer) return;
  guideLayer.replaceChildren();
  const d=state.drag, h=state.sketch?sketchHover(state.sketch,state.hover):state.hover;
  let readout='';
  if(state.region?.start && state.region.end){
    const [a,b]=[state.region.start,state.region.end];
    previewPath(rectangle(a,b),true,'draft box-draft');
    readout=mm(Math.abs(a[0]-b[0]))+' × '+mm(Math.abs(a[1]-b[1]));
  }
  if(d?.mode==='vertex' && d.moved && h){
    const f=current();
    if(f && f.id===d.feature){
      const points=f.points.map((p,i)=>i===d.index?h.point:p);
      previewPath(points,closedFeature(f));
      for(const ring of f.holes||[]) previewPath(ring,true);
      readout='预览 · '+metric({...f,points});
    }
  }
  if(d?.mode==='edge' && d.moved && d.pull){
    const f=current(), from=geometry(f).area;
    previewPath(d.pull.points||d.pull.strip,true,'draft box-draft');
    readout=`${meters(from)} → ${meters(d.pull.area)} · ${d.pull.offset>=0?'外移':'收进'} ${format(Math.abs(d.pull.offset),0)} mm`;
  }
  if(d?.mode==='wall-end' && d.moved && d.previewPoints){
    previewPath(d.previewPoints,true,'draft box-draft');
    if(d.previewAxis){
      drawDimSegment(d.previewAxis.a,d.previewAxis.b,`长 ${d.previewAxis.len} × 厚 ${d.previewAxis.thickness}`,'dim-line dim-strong');
      readout=`新建墙 · 长 ${d.previewAxis.len} × 厚 ${d.previewAxis.thickness} mm`;
    }
    if(h?.guides) drawOtrackGuides(h.guides);
  }
  if(d?.mode==='wall-move' && d.moved && d.previewPoints){
    previewPath(d.previewPoints,true,'draft box-draft');
    const ax=WallWorkflow.extractAxis({points:d.previewPoints});
    if(ax){
      const mid=[(ax.a[0]+ax.b[0])/2,(ax.a[1]+ax.b[1])/2];
      drawWallDistanceHUD(mid,d.feature);
      readout=`平移新建墙 · ΔX ${Math.round(d.dx||0)} / ΔY ${Math.round(d.dy||0)} mm`;
    }
    if(h?.guides) drawOtrackGuides(h.guides);
  }
  if(!d && !state.sketch && WallWorkflow.active() && WallWorkflow.changes() && state.selected?.startsWith('new-wall-')){
    const f=current(), ax=f && WallWorkflow.extractAxis(f);
    if(ax){
      const mid=[(ax.a[0]+ax.b[0])/2,(ax.a[1]+ax.b[1])/2];
      drawWallDistanceHUD(mid,f.id);
    }
  }
  if(state.geom==='edge' && h?.edge){
    previewPath(h.edge.points,false,'edge-pick');
  }
  if(state.sketch){
    const {points,kind,shape,wallOp,target,thickness,align,doorWidth}=state.sketch;
    const solid=sketchSolid(state.sketch), closed=sketchClosed(state.sketch);
    if(wallOp==='door' && target && h?.point){
      const cut=WallWorkflow.doorCutPreview(target,h.point,doorWidth);
      if(cut?.poly){
        previewPath(cut.poly,true,'draft wall-door-cut');
        if(cut.distA>20) drawDimSegment(cut.axis.a,cut.p1,String(cut.distA),'dim-line');
        if(cut.distB>20) drawDimSegment(cut.p2,cut.axis.b,String(cut.distB),'dim-line');
        drawDimSegment(cut.p1,cut.p2,`洞宽 ${cut.width}`,'dim-line dim-strong');
        readout=`门洞 ${cut.width} mm · 距两端 ${cut.distA} / ${cut.distB} mm`;
      }
    }else if(shape==='wall'){
      if(h?.guides) drawOtrackGuides(h.guides);
      if(points.length===0 && h?.point){
        drawWallDistanceHUD(h.point,null);
        readout=`墙厚 ${thickness||120} mm · ${WallWorkflow.ALIGN_LABELS[align||'center']}`;
      }else if(points.length>=1 && h?.point){
        const a=points[0], b=h.point;
        const strip=WallWorkflow.wallStrip(a,b,thickness||120,align||'center');
        if(strip){
          previewPath(strip,true,'draft box-draft');
          const len=Math.round(dist(a,b));
          drawDimSegment(a,b,`长 ${len} × 厚 ${thickness||120}`,'dim-line dim-strong');
          readout=`长 ${len} × 厚 ${thickness||120} mm · ${WallWorkflow.ALIGN_LABELS[align||'center']}`;
        }
        drawWallDistanceHUD(b,null);
      }
      for(const [x,y] of points) guideLayer.append(sf('circle',{cx:x,cy:-y,r:4,class:'node','data-node':''}));
    }else{
      const all=h && !(shape==='line' && points.length===2)?[...points,h.point]:points;
      if(shape==='rect' && points.length && h){
        const poly=rectangle(points[0],h.point);previewPath(poly,true,'draft box-draft');
        const rw=Math.round(Math.abs(points[0][0]-h.point[0])), rh=Math.round(Math.abs(points[0][1]-h.point[1]));
        readout=WALLS.has(kind)?`${rw} × ${rh} mm`:meters(geometry({kind,points:poly,solid}).area);
      } else if(all.length>=2){
        previewPath(all,closed&&all.length>=3);
        if(all.length>=3 && closed) readout='预览 · '+metric({kind,points:all,solid});
        else if(!closed) readout=mm(geometry({kind,points:all}).length);
      }
      for(const [x,y] of points) guideLayer.append(sf('circle',{cx:x,cy:-y,r:4,class:'node','data-node':''}));
    }
  }
  if(h?.type && (state.sketch || d?.mode==='vertex' || d?.mode==='edge' || d?.mode==='wall-end' || d?.mode==='wall-move' || state.region || state.geom==='edge')){
    guideLayer.append(sf('circle',{cx:h.point[0],cy:-h.point[1],r:6,class:'snap-dot','data-node':'','data-radius':'7'}));
    readout+=(readout?' · ':'')+(h.label||snapHint(h));
  }
  if(state.sketch?.lengthEntry) readout='长度 '+state.sketch.lengthEntry+' mm'+(readout?' · '+readout:'');
  refreshSketchTip();
  $('draft-readout').hidden=!readout;
  $('draft-readout').textContent=readout;
  sizeMarkers();
}
function sizeMarkers(scale=Math.abs(svg.getScreenCTM()?.a||0)){
  if(!scale) return;
  for(const g of [markerLayer,guideLayer]){
    for(const circle of g.querySelectorAll('[data-node]')){
      circle.setAttribute('r',(Number(circle.dataset.radius)||5)/scale);
      circle.setAttribute('stroke-width',1.5/scale);
    }
    for(const grip of g.querySelectorAll('[data-grip]')){
      grip.setAttribute('transform',`translate(${grip.dataset.at}) rotate(${grip.dataset.turn}) scale(${1/scale})`);
      grip.toggleAttribute('hidden',grip.dataset.length*scale<46);
    }
    for(const label of g.querySelectorAll('[data-dim-x]')){
      label.setAttribute('transform',`translate(${label.dataset.dimX} ${label.dataset.dimY}) scale(${1/scale})`);
    }
  }
}
function setCursorReadout(point){
  $('coordinates').hidden=!point;
  $('cursor-x').value=point?coordinate.format(point[0]):'—';
  $('cursor-y').value=point?coordinate.format(point[1]):'—';
}
function setScaleBar(scale,line=$('scale-line'),distance=$('scale-distance')){
  const target=96/scale;
  if(!Number.isFinite(target) || target<=0) return;
  const unit=10**Math.floor(Math.log10(target));
  const length=(target>=5*unit?5:target>=2*unit?2:1)*unit;
  line.style.width=length*scale+'px';
  distance.value=length>=1000?format(length/1000,2)+' m':format(length,3)+' mm';
}
// 「房名 · 面积」 on one line where the room is wide enough, on two lines otherwise
function fitLabel(t,scale){
  if(!t.dataset.width) return;
  const [name,area]=(t.dataset.full||'').split(' · '), narrow=Boolean(area) && t.dataset.full.length*12.5>Number(t.dataset.width)*scale;
  if(t.dataset.narrow===String(narrow)) return;
  t.dataset.narrow=String(narrow);
  if(!narrow){t.textContent=t.dataset.full;return;}
  t.replaceChildren(sf('tspan',{x:0,dy:'-.5em'}),sf('tspan',{x:0,dy:'1.25em'}));
  t.firstChild.textContent=name;t.lastChild.textContent=area;
}
function labelRoom(t,text,points){
  const xs=points.map(p=>p[0]);
  t.dataset.full=text;t.dataset.width=Math.max(...xs)-Math.min(...xs);t.textContent=text;
}
function syncView(){
  if(!state.box) return;
  svg.setAttribute('viewBox',state.box.join(' '));
  zoomNumber=Math.round(state.fit[2]/state.box[2]*100);
  $('zoomlevel').textContent=zoomNumber+'%';
  svg.classList.toggle('detail-zoom',zoomNumber>=175);
  syncCompare();
  const scale=Math.abs(svg.getScreenCTM()?.a||0);
  if(!scale) return;
  setScaleBar(scale);
  for(const path of originalLayer.children){
    if(path.dataset.dashes) path.setAttribute('stroke-dasharray',
      visibleDashes(path.dataset.dashes.split(' ').map(Number),scale).join(' '));
  }
  for(const t of [...labelsLayer.children,...compareLayer.querySelectorAll(':scope > g.compare-labels > text')]){
    fitLabel(t,scale);
    t.setAttribute('transform','translate('+t.dataset.x+' '+t.dataset.y+') scale('+(1/scale)+')');
  }
  sizeMarkers(scale);
}
function fit(){if(state.fit){state.box=[...state.fit];syncView();}}
function at(event) {
  const matrix=svg.getScreenCTM(); if(!matrix) return null;
  const p=new DOMPoint(event.clientX,event.clientY).matrixTransform(matrix.inverse());
  return [p.x,-p.y];
}
function snapHint({type,kind,target}){
  if(type==='edge' && target) return '新增顶点 · '+snapHint(target);
  return (kind?KINDS[kind]+' · ':'')+
    ({end:'端点吸附',corner:'角点吸附',mid:'中点吸附',line:kind?'轮廓边吸附':'线段吸附',
      close:'闭合轮廓',edge:'新增顶点'}[type]);
}
const CURVED_TYPES=new Set(['ARC','CIRCLE','SPLINE','ELLIPSE']);
function snapAt(point,excludeId=null){
  const free={point:point.map(round)};
  if(!state.snapping) return free;
  const scale=Math.abs(svg.getScreenCTM()?.a||1);
  let vertex=null, vertexDist=10/scale, mid=null, midDist=8/scale, hit=null, lineDist=8/scale;
  const pad=10/scale;
  function consider(a,b,kind,start='end',end='end',straight=true){
    if(Math.max(a[0],b[0])+pad<point[0] || Math.min(a[0],b[0])-pad>point[0] ||
       Math.max(a[1],b[1])+pad<point[1] || Math.min(a[1],b[1])-pad>point[1]) return;
    const first=dist(point,a), second=dist(point,b);
    if(first<vertexDist){vertexDist=first;vertex={point:a,type:start,kind};}
    if(second<vertexDist){vertexDist=second;vertex={point:b,type:end,kind};}
    if(straight){
      const center=midpoint(a,b), d=dist(point,center);
      if(d<midDist){midDist=d;mid={point:center,type:'mid',kind};}
    }
    const line=distanceToSegment(point,a,b);
    if(line.distance<lineDist){lineDist=line.distance;hit={point:line.pos,type:'line',kind};}
  }
  for(const edge of layerSnapEdges){
    if(edge.id!==excludeId) consider(edge.a,edge.b,edge.kind,edge.start,edge.end);
  }
  if(layerVisible('original')){
    const {original,originalSources}=state.drawing;
    for(let i=0;i<original.length;i++){
      const [a,b]=original[i], source=originalSources?.[i];
      consider(a,b,null,'end','end',!source?.[4] && !CURVED_TYPES.has(source?.[1]));
    }
  }
  const target=vertex||mid||hit;
  return target?{...target,point:target.point.map(round)}:free;
}
function edgeAt(f,point){
  const threshold=13/Math.abs(svg.getScreenCTM()?.a||1);
  let hit=null, min=threshold;
  f.points.forEach((a,i)=>{
    if(!closedFeature(f) && i===f.points.length-1) return;
    const b=f.points[(i+1)%f.points.length], p=distanceToSegment(point,a,b);
    if(p.distance<min){min=p.distance;hit={index:i,points:[a,b],point:p.pos};}
  });
  return hit;
}
function hoverAt(point){
  if(!point) return null;
  const f=current();
  if(state.geom==='edge' && f){
    const edge=edgeAt(f,point);
    if(!edge) return {point};
    const snapped=snapAt(point,f.id), onEdge=distanceToSegment(snapped.point,...edge.points);
    const followsTarget=snapped.type && onEdge.distance<.25;
    return {point:(followsTarget?onEdge.pos:edge.point).map(round),type:'edge',edge,target:followsTarget?snapped:null};
  }
  if(state.sketch || state.region || state.drag?.mode==='vertex' || state.drag?.mode==='edge' || state.drag?.mode==='wall-end' || state.drag?.mode==='wall-move'){
    const s=state.sketch;
    if(s?.wallOp==='door') return {point:point.map(round)};
    if(s?.shape==='poly' && s.points.length>=3 &&
       dist(point,s.points[0])*Math.abs(svg.getScreenCTM()?.a||1)<11){
      return {point:s.points[0],type:'close'};
    }
    const exclude=state.drag?.mode==='vertex'||state.drag?.mode==='edge'||state.drag?.mode==='wall-end'||state.drag?.mode==='wall-move'?state.drag.feature:null;
    const snapped=snapAt(point,exclude);
    if(!snapped.type && state.snapping && WallWorkflow.active() &&
       (s?.shape==='wall' || state.drag?.mode==='wall-end' || state.drag?.mode==='wall-move')){
      const scale=Math.abs(svg.getScreenCTM()?.a||1);
      const tr=WallWorkflow.otrackPoint(point,layerSnapEdges,exclude,scale);
      if(tr) return tr;
    }
    return snapped;
  }
  return null;
}
function undoAvailable(){
  // every stage undoes its own work only: in stages 3-5 this shortcut must never reach the walls behind them
  if(ProductionWorkflow.active()) return false;
  if(WallWorkflow.active()) return !state.busy && BuildingModel.hasWallHistory();
  return state.undo.length>0;
}
function applyGeometry(f,points,message){
  if(RoomTools.resizable(f)){
    if(!validPoints(f.kind,points)){status('这样房间的边会交叉，请换个位置。',true);return false;}
    state.hover=null;state.geom=null;state.activeVertex=null;
    void RoomTools.reshape(f,points,message+'。');return true;
  }
  const after={...f,points,anchor:null,edited:true,reviewed:false,thickness:null};
  const previous=state.geom;
  state.hover=null;state.geom=null;state.activeVertex=null;
  if(!setFeature(f,after)){
    state.geom=previous;syncCursor();mark();return false;
  }
  syncCursor();instructions('');
  status(message+' · '+metric(after)+'。请保存修正文件。');return true;
}
function undoGeometry(){
  if(!undoAvailable()) return;
  if(WallWorkflow.active()){WallWorkflow.undo();return;}
  const entry=state.undo.pop();
  if(entry.plan || entry.changes){
    RoomTools.undo(entry);
    if(entry.after){
      const at=state.features.findIndex(f=>f.id===entry.after.id);
      if(at>=0) state.features[at]=entry.before;
    }
    state.activeEdge=null;
    if(entry.changes) WallWorkflow.syncModelFromStage1();
    stopEditing();status('已撤销上一步。');
    return;
  }
  const {before,after,removed,removedIndex}=entry;
  const index = after?state.features.findIndex(f=>f.id===after.id):-1;
  if(index>=0){
    if(before) state.features[index]=before;
    else state.features.splice(index,1);
  } else if(before) state.features.splice(removedIndex ?? state.features.length,0,before);
  if(removed) state.features.splice(removedIndex,0,removed);
  state.selected=before?.id||null;
  WallWorkflow.syncModelFromStage1();
  stopEditing();status(removed?'已撤销上一次空间合并。':'已撤销上一步。');
}
function spaceAt(point,except){
  return RoomTools.features().findLast(f=>ZONES.has(f.kind) && layerVisible(f.kind) && f.id!==except && inRing(point,f.points));
}
function mergeInstructions(){
  instructions('点选相邻的空间，可连续合并。结果沿用第一个空间的名称和类型；按「完成合并」或 Esc 结束。');
}
function startMerge(f){
  stopEditing();state.merge={id:f.id,pending:false};list();inspect();syncCursor();
  mergeInstructions();svg.focus({preventScroll:true});
}
async function combineSpaces(id){
  const merge=state.merge;
  if(!merge || merge.pending) return;
  if(RoomTools.planning()){
    const [a,b]=[merge.id,id].map(key=>RoomTools.features().find(f=>f.id===key));
    if(!a?.planRoom || !b?.planRoom || a===b){status('请选择另一个相邻的空间。',true);return;}
    merge.pending=true;
    const joined=await RoomTools.merge(a,b);
    merge.pending=false;
    if(joined) startMerge(current());
    return;
  }
  const first=state.features.find(f=>f.id===merge.id), second=state.features.find(f=>f.id===id);
  if(!first || !second || first===second || !ZONES.has(first.kind) || !ZONES.has(second.kind)){
    status('请选择另一个相邻的空间。',true);return;
  }
  const drawing=state.drawing;
  merge.pending=true;queueContextAction();
  try{
    const res=await fetch('/api/merge-spaces',{method:'POST',headers:requestHeaders({'Content-Type':'application/json'}),
      body:JSON.stringify([first.points,second.points])});
    const data=await res.json().catch(()=>null);
    if(state.drawing!==drawing || state.merge!==merge || !state.features.includes(first) || !state.features.includes(second)) return;
    if(!res.ok) throw new Error(data?.error||`合并失败（HTTP ${res.status}）`);
    if(!data) throw new Error('服务器返回了无效数据。');
    if(!validPoints(first.kind,data.points)) throw new Error('合并后轮廓无效，请先核对边界。');
    const mergedFrom=[...new Set([...(first.mergedFrom||[first.id]),...(second.mergedFrom||[second.id])])];
    const merged={...first,points:data.points,anchor:data.anchor,drawnArea:null,mergedFrom,
      edited:true,reviewed:false,evidence:'手动合并空间'};
    delete merged.bayDepth;
    state.undo.push({before:first,after:merged,removed:second,removedIndex:state.features.indexOf(second)});
    state.features=state.features.filter(f=>f!==second).map(f=>f===first?merged:f);
    WallWorkflow.syncModelFromStage1();
    state.selected=merged.id;render();mergeInstructions();
    status('已合并空间 · '+metric(merged)+'。可继续点选下一个。');
  }catch(err){if(state.merge===merge) status(err.message||'合并失败。',true);}
  finally{merge.pending=false;queueContextAction();}
}
function zoom(f, target) {
  if(!state.box) return;
  const [x,y,w,h]=state.box, p=target||[x+w/2,-y-h/2];
  const scale=Math.max(.08,Math.min(25,state.fit[2]/(w*f)));
  const ratio=state.fit[2]/(w*scale);
  state.box=[p[0]+(x-p[0])*ratio,-p[1]+(y+p[1])*ratio,w*ratio,h*ratio];
  syncView();
}
function detailsGrid(rows){
  const grid=node('div',null,'details');
  for(const [title,value] of rows){const div=node('div',null,'detail');div.append(node('span',title),node('strong',value));grid.append(div);}
  return grid;
}
function field(title, control){const el=node('label',title,'field');el.append(control);return el;}
function input(v, title, type='text'){
  const el=node('input');el.type=type;el.value=v;
  if(title) el.setAttribute('aria-label',title);
  if(type==='number'){el.step='any';el.inputMode='decimal';}
  return el;
}
function setFeature(f, replacement, refresh=true){
  const index=state.features.indexOf(f);
  if(index<0) return false;
  if((replacement.points!==f.points || replacement.kind!==f.kind || replacement.solid!==f.solid ||
      replacement.holes!==f.holes) && !validFeature(replacement)){status('坐标无效。请检查重合端点、交叉边界或孔洞。',true);return false;}
  if(replacement.kind!==f.kind){
    delete replacement.frameDepth;delete replacement.drawnArea;delete replacement.bayDepth;
    if(replacement.kind==='wall-partition') replacement.wallBasis ||= 'manual';
    else delete replacement.wallBasis;
  }
  state.undo.push({before:f,after:replacement});
  state.features[index]=replacement;
  visibility[replacement.kind]=true;
  WallWorkflow.syncModelFromStage1();
  if(refresh) render();
  return true;
}
let inspectorMotion=null;
let inspectorTextExit=null;

function snapshotInspectorText(panel){
  const heading=panel.querySelector(':scope > h2');
  if(!heading) return null;
  const paint=getComputedStyle(heading), panelPaint=getComputedStyle(panel);
  const opacity=Number(paint.opacity)*Number(panelPaint.opacity);
  if(inspectorTextExit && opacity<.6) return null;
  const viewport=panel.getBoundingClientRect();
  const snapshot=node('div',null,'inspector-text-outgoing');
  snapshot.setAttribute('aria-hidden','true');
  snapshot.style.setProperty('--text-opacity',opacity);
  snapshot.style.setProperty('--text-filter',[paint.filter,panelPaint.filter].filter(value=>value!=='none').join(' ')||'none');
  for(const block of panel.querySelectorAll(':scope > :is(h2,p.muted,.details)')){
    const rect=block.getBoundingClientRect();
    if(!rect.height || rect.bottom<viewport.top || rect.top>viewport.bottom) continue;
    const clone=block.cloneNode(true);
    clone.style.left=(rect.left-viewport.left)+'px';
    clone.style.top=(rect.top-viewport.top)+'px';
    clone.style.width=rect.width+'px';
    snapshot.append(clone);
  }
  return snapshot.firstElementChild?snapshot:null;
}
function animateInspectorText(panel,snapshot){
  if(snapshot){
    inspectorTextExit?.remove();
    inspectorTextExit=snapshot;
    panel.after(snapshot);
    const cleanup=()=>{
      snapshot.remove();
      if(inspectorTextExit===snapshot) inspectorTextExit=null;
    };
    for(const event of ['animationend','animationcancel']) snapshot.addEventListener(event,cleanup,{once:true});
  }
  for(const text of panel.querySelectorAll(':scope > :is(h2,p.muted), :scope > .details .detail > *')){
    revealChrome(text,'text');
  }
}

function inspect(openEditor=false){
  const panel=$('inspector'), previous=panel.dataset.subject;
  const wall=WallWorkflow.active(), feature=current();
  const subject=state.sketch?'sketch':feature?.id||'';
  const mode=state.sketch?'sketch':feature?(wall?'wall':feature.kind):'';
  const opening=mode!==panel.dataset.mode;
  const editorOpen=subject && (openEditor || (!opening && panel.dataset.editorOpen==='true'));
  const reduced=motionPreference.matches;
  const switching=previous && subject && subject!==previous && !reduced;
  const outgoing=switching?snapshotInspectorText(panel):null;
  if(!subject || reduced){
    inspectorTextExit?.remove();
    inspectorTextExit=null;
  }
  commitRoomName=null;
  panel.dataset.subject=subject;
  panel.dataset.mode=mode;
  panel.dataset.editorOpen=String(!!editorOpen);
  if(!subject || state.sketch || state.merge || state.region) clearSelectionActions();
  if(subject){
    const from=!previous && !reduced
      ?(panel.inert?visiblePaint(panel):{opacity:0})
      :null;
    if(from || panel.inert || reduced) inspectorMotion?.cancel();
    panel.inert=false;
    panel.replaceChildren();
    renderInspector(panel,editorOpen,feature,wall);
    if(subject!==previous) panel.scrollTop=0;
    if(from) inspectorMotion=fadeChrome(panel,from,{opacity:1,filter:'none'});
    if(switching) animateInspectorText(panel,outgoing);
    if(opening){
      if(!previous) revealSequence(panel.querySelectorAll(':scope > .details > .detail'),0,9);
      revealSequence(panel.querySelectorAll(
        '.sketch-controls .choice-group, .sketch-controls > .field, :scope > .edit-actions > button, :scope > .quick-review > .choice-group, :scope > .quick-review > .field, :scope > .quick-review > .edit-actions > button'
      ));
    }
  }else if(panel.firstElementChild && !reduced){
    if(!panel.inert){
      const from=visiblePaint(panel);
      if(panel.contains(document.activeElement)) svg.focus({preventScroll:true});
      panel.inert=true;
      inspectorMotion?.cancel();
      const fade=fadeChrome(panel,from,{opacity:0},true);
      inspectorMotion=fade;
      fade.onfinish=()=>{
        if(inspectorMotion!==fade) return;
        panel.replaceChildren();
        panel.inert=false;
        inspectorMotion=null;
        fade.cancel();
      };
    }
  }else{
    inspectorMotion?.cancel();
    inspectorMotion=null;
    panel.replaceChildren();
    panel.inert=false;
  }
  queueContextAction();
}
/** Where a recognised item comes from, in words a designer uses; the technical trail is for expert mode. */
function evidenceText(f){
  if(f.planRoom) return (f.joined?'拆墙后合成的一间':'拆改后的房间')+(f.redrawn?'，范围手动改过。':'。');
  if(f.planWall) return '';
  if(ProductionWorkflow.expertTools()) return f.evidence;
  if(f.evidence?.startsWith('手动')) return f.evidence;
  if(f.edited) return '已手动修改。';
  if(SPACES.has(f.kind)) return /图面文字/.test(f.evidence||'')?'名称来自图上的文字。':'名称是按大小和位置推测的，不对就点下面的用途改。';
  return {'wall-load':'图上画了实心填充，按承重墙处理。','wall-partition':'图上没有承重填充，按非承重墙处理；动工前请核实。',
    column:'按墙柱处理。',window:'按图上的窗线识别。',door:/无门扇/.test(f.evidence||'')?'图上只有洞口，没有画门扇。':'按图上的门识别。',
    flue:'按图上的烟道符号识别。',beam:'按图上的虚线识别为梁。'}[f.kind]||'按图纸线条识别。';
}
function renderInspector(root,openEditor,f,wall){
  if(state.sketch){renderSketch(root); return;}
  if(wall){WallWorkflow.inspectWall(root);return;}
  const g=geometry(f), rows=[];
  if(ZONES.has(f.kind)){
    rows.push(['轮廓面积',meters(g.area)],['周长',mm(g.perimeter)],['X / Y 向外包尺寸',g.span.map(v=>format(v)).join(' × ')+' mm']);
    if(f.drawnArea!=null) rows.push(['原图面积标注',meters(f.drawnArea)]);
      if(f.kind==='bay-window'){
      rows.push(['房间净面积','不计入']);
      if(f.bayDepth!=null) rows.push(['圆弧外凸深度（原图）',mm(f.bayDepth)]);
    }
  } else if(f.kind==='flue'||f.kind==='pipe'){
    rows.push([KINDS[f.kind]+'投影面积',meters(g.area)],['平面两向尺寸',g.span.map(v=>format(v)).join(' × ')+' mm']);
    if(f.kind==='pipe') rows.push(['面积归属','计入相邻空间轮廓，不另加']);
  } else if(f.kind==='beam'||f.kind==='column') {
    rows.push(['平面两向尺寸',metric(f)]);
  } else if(f.solid && WALLS.has(f.kind)){
    rows.push(['墙体投影面积',meters(g.area)],['墙厚',f.thickness!=null?mm(f.thickness):'按各段轮廓']);
  } else if(f.solid && f.kind==='window'){
    rows.push(['平面宽度',mm(Math.max(...g.span))],['窗框深度',mm(Math.min(...g.span))]);
  } else rows.push([['door','window','opening'].includes(f.kind)?'平面宽度':WALLS.has(f.kind)?'墙面线长':'线段长度',metric(f)]);
  if(f.annotations?.height!=null) rows.push(['高度',mm(f.annotations.height)]);
  if(f.kind==='window'){
    if(f.annotations?.sill!=null) rows.push(['窗台离地',mm(f.annotations.sill)]);
    if(f.frameDepth && !f.solid) rows.push(['原识别窗框深度',mm(f.frameDepth)]);
  }
  for(const k of ['width','depth']) if(f.annotations?.[k]!=null) rows.push([ANNOTATIONS[k],mm(f.annotations[k])]);
  const heading=node('h2',f.planWall?KINDS[f.kind]:label(f)+(f.reviewed?' · 已核对':''));
  root.append(heading,node('p',evidenceText(f),'muted'),detailsGrid(rows));
  if(state.merge) return;
  if(f.planWall){
    root.append(node('p','这是拆改后的样子，墙和门洞在「拆改」里改。','muted'),
      button('去拆改',()=>void ProductionWorkflow.goToStage('wall'),'tool'));
    clearSelectionActions();
    return;
  }
  if(f.notes?.length) root.append(node('p','原图标注：'+f.notes.join('；'),'muted'));
  const quick=node('div',null,'quick-review');
  const canRestore=state.base.has(f.id) && !f.mergedFrom;
  const restoreButton=button('还原识别',()=>{
    const base=structuredClone(state.base.get(f.id));
    setFeature(f,base);status('已还原此项目的原始识别。');
  });
  restoreButton.disabled=!(canRestore && f.edited);
  const evidence=button('识别依据',()=>{
    state.evidenceId=state.evidenceId===f.id?null:f.id;
    evidence.setAttribute('aria-pressed',String(state.evidenceId===f.id));
    mark();
  });
  evidence.disabled=!!f.edited || !f.evidenceLines?.length;
  evidence.setAttribute('aria-pressed',String(!evidence.disabled && state.evidenceId===f.id));
  if(SPACES.has(f.kind)){
    const name=input(f.name,'空间名称');name.maxLength=80;
    const uses=f.kind==='room'?roomUseChoices(f.name,value=>{
      name.value=value;
      rename();
    }):null;
    const rename=()=>{
      const value=name.value.trim();
      if(value===f.name) return;
      if(f.planRoom){if(RoomTools.rename(f,value)) status('名称已更新');return;}
      const next={...f,name:value,edited:true,reviewed:false};
      if(!setFeature(f,next,false)) return;
      f=next;
      heading.textContent=label(f);
      syncReviewButton();
      const row=$('objects').querySelector('[aria-current="true"] span');
      if(row) row.textContent=label(f);
      const title=overlays.get(f.id)?.querySelector('title');
      if(title) title.textContent=label(f)+' · '+metric(f);
      const tag=labelsLayer?.querySelector('[data-label-for="'+CSS.escape(f.id)+'"]');
      if(tag) tag.textContent=f.name?f.name+' · '+metric(f):metric(f);
      if(uses) setChoiceValue(uses,roomUsesFromName(f.name));
      restoreButton.disabled=!canRestore;
      evidence.disabled=true;
      if(state.evidenceId===f.id){
        state.evidenceId=null;
        evidence.setAttribute('aria-pressed','false');
        mark();
      }
      reviewTotals();syncCursor();syncDocumentActions();
      status('名称已更新');
    };
    commitRoomName=rename;
    name.addEventListener('blur',rename);
    name.addEventListener('keydown',e=>{
      if(e.key==='Enter' && !e.isComposing){e.preventDefault();rename();}
    });
    if(uses) quick.append(uses);
    quick.append(field('空间名称',name));
  }
  const room=f.kind==='room';
  const closed=closedFeature(f), manual=f.id.startsWith('manual-');
  let kindChoices=null;
  const kinds=Object.entries(KINDS).filter(([kind])=>{
    if(kind===f.kind) return true;
    if(closed) return (CLOSED.has(kind) || SOLID_KINDS.has(kind)) && (!f.holes?.length || WALLS.has(kind));
    return !CLOSED.has(kind) && (!manual || !SOLID_KINDS.has(kind)) && (f.points.length===2 || POLYLINE.has(kind));
  });
  if(kinds.length>1 && !f.planRoom){
    kindChoices=choiceGroup('kind',room?'构件类型':'分类',kinds,f.kind,(kind,radio)=>{
      const fromKeyboard=radio.matches(':focus-visible');
      commitRoomName?.();
      const replacement={...f,kind,solid:closed&&SOLID_KINDS.has(kind),annotations:{},edited:true,reviewed:false};
      if(!WALLS.has(kind)){
        delete replacement.holes;
        delete replacement.thickness;
      }
      if(!setFeature(f,replacement)){
        setChoiceValue(radio.closest('.choice-group'),f.kind);
        return;
      }
      if(fromKeyboard) root.querySelector('[data-choice="kind"] :checked')?.focus({preventScroll:true});
      status('分类已更新');
    });
    if(!room) quick.append(kindChoices);
  }
  const canEditPoints=closed||POLYLINE.has(f.kind)||f.rawAi===true;
  const addPoint=button('加顶点',()=>{
    const active=state.geom==='edge';
    stopEditing();
    if(!active){state.geom='edge';syncCursor();inspect();instructions('点选当前轮廓的一条边，插入可拖拽的控制点。');}
  });
  addPoint.disabled=!canEditPoints;
  addPoint.title=state.geom==='edge'?'取消加点':'在轮廓边上加点';
  addPoint.setAttribute('aria-pressed',String(state.geom==='edge'));
  const removePoint=button('删顶点',()=>{
    applyGeometry(f,f.points.filter((_,i)=>i!==state.activeVertex),'已移除顶点');
  });
  removePoint.disabled=!canEditPoints || state.activeVertex==null || f.points.length<=(closed?3:2);
  removePoint.title='移除图上选中的顶点';
  const merge=button('合并空间',()=>startMerge(f));
  merge.disabled=!ZONES.has(f.kind);
  const divide=button('分成两间',()=>RoomTools.startSplit(f));
  divide.title='在房间里画一条分界线，分成两个区域';
  // the size right on top while a side is picked, otherwise below the name
  if(RoomTools.resizable(f)) root.append(...(state.activeEdge==null?[quick,RoomTools.areaEditor(f)]:[RoomTools.areaEditor(f),quick]));
  else root.append(quick);
  if(f.planRoom){setSelectionActions([addPoint,removePoint,merge,divide]);return;}
  let editor=null;
  if(room && kindChoices){
    editor=node('section',null,'component-editor');
    editor.append(node('h3','更改构件类型'),kindChoices);
  }else if(!SPACES.has(f.kind)){
    editor=node('section',null,'component-editor');
    const keys=f.kind==='window'?['height','sill']:['beam','door'].includes(f.kind)?['height']:[];
    const fields=node('div',null,'fields'), name=input(f.name,null);
    name.maxLength=80;
    fields.append(field('名称',name));
    const measures=keys.map(key=>{
      const control=input(f.annotations?.[key]??'',null,'number');
      fields.append(field(ANNOTATIONS[key]+' (mm)',control));
      return [key,control];
    });
    const actions=node('div',null,'edit-actions');
    actions.append(button('应用修改',()=>{
      const annotations={...f.annotations}, title=name.value.trim();
      for(const [key,control] of measures){
        const value=control.valueAsNumber;
        if(control.validity.badInput || (control.value!=='' && (!Number.isFinite(value) || value<0 || value>50000))){
          status(ANNOTATIONS[key]+'须介于 0 至 50,000 mm。',true);return;
        }
        if(control.value==='') delete annotations[key];
        else annotations[key]=round(value);
      }
      if(title===f.name && keys.every(key=>annotations[key]===f.annotations?.[key])) return;
      if(setFeature(f,{...f,name:title,annotations,edited:true,reviewed:false},false)){
        render(true);status('已应用修改。');
      }
    },'primary'));
    editor.append(node('h3',keys.length?'名称与标注':'修改名称'),fields,actions);
  }
  const editButton=button('编辑',()=>{
    if(!editor){
      quick.querySelector('input[type="text"]')?.focus();
      return;
    }
    editor.hidden=!editor.hidden;
    root.dataset.editorOpen=String(!editor.hidden);
    editButton.setAttribute('aria-expanded',String(!editor.hidden));
    if(!editor.hidden){
      revealSequence(editor.querySelectorAll('.choice-group, .field, .edit-actions > button'));
      if(editor.getBoundingClientRect().bottom>root.getBoundingClientRect().bottom)
        root.scrollTop+=editor.getBoundingClientRect().top-root.getBoundingClientRect().top-12;
    }
  });
  if(editor){
    editor.id='component-editor';
    editor.hidden=!openEditor;
    editButton.setAttribute('aria-controls',editor.id);
    editButton.setAttribute('aria-expanded',String(!editor.hidden));
    root.insertBefore(editor,quick);
  }
  const nextReview=()=>{
    const items=state.features.filter(item=>item.kind===f.kind && visibleFeature(item));
    const index=items.indexOf(f);
    return [...items.slice(index+1),...items.slice(0,Math.max(index,0))]
      .find(item=>item.id!==f.id && !item.reviewed);
  };
  const reviewButton=button('核对',event=>{
    commitRoomName?.();
    const reviewed=!f.reviewed, next=reviewed?nextReview():null;
    if(!setFeature(f,{...f,reviewed})) return;
    if(next) select(next.id,true);
    if(event.detail===0) selectionActions.querySelector('[data-review-action]')?.focus({preventScroll:true});
    status(reviewed?'已核对':'已取消核对');
  });
  const syncReviewButton=()=>{
    reviewButton.title=f.reviewed?'取消核对':nextReview()?'核对并前往下一项':'标为已核对';
    reviewButton.setAttribute('aria-pressed',String(!!f.reviewed));
  };
  syncReviewButton();
  reviewButton.dataset.reviewAction='';
  const remove=button('删除此项',()=>{
    const index=state.features.indexOf(f);
    if(index<0) return;
    state.undo.push({before:f,after:null,removedIndex:index});
    state.features.splice(index,1);WallWorkflow.syncModelFromStage1();state.selected=null;render();status('已删除识别项目，可点「撤销」恢复。');
  },'danger');
  if(!state.region) setSelectionActions([reviewButton,editButton,addPoint,removePoint,merge,...(RoomTools.resizable(f)?[divide]:[]),
    ...(ProductionWorkflow.expertTools()?[evidence]:[]),restoreButton,remove]);
}
function select(id, scroll){
  commitRoomName?.();
  if(state.merge){if(id && id!==state.merge.id) combineSpaces(id);return;}
  if(state.selected!==id) state.evidenceId=null;
  state.selected=id;state.activeVertex=null;state.activeEdge=null;state.geom=null;state.hover=null;
  instructions('');
  syncCursor();
  const f=current();
  if(f && !layerVisible(f.kind)){state.soloKind=null;visibility[f.kind]=true;plot();}
  const listHadFocus=$('objects').contains(document.activeElement);
  list(f?.kind);inspect();mark();
  if((scroll || listHadFocus) && f){
    const row=$('objects').querySelector('[aria-current=true]');
    revealListRow(row);
    if(listHadFocus) row?.focus({preventScroll:true});
  }
}
function revealListRow(row){
  if(!row) return;
  const scroller=$('objects');
  const viewport=scroller.getBoundingClientRect(), active=row.getBoundingClientRect();
  const top=viewport.top+(scroller.firstElementChild?.offsetHeight||0);
  scroller.scrollTop+=active.top<top?active.top-top:Math.max(0,active.bottom-viewport.bottom);
}
function render(openEditor=false){
  WallWorkflow.sync();list(current()?.kind);plot();inspect(openEditor);syncCursor();
  revealListRow($('objects').querySelector('[aria-current=true]'));
  reviewTotals();
}
function reviewTotals(){
  const features=RoomTools.features().filter(visibleFeature);
  $('balcony-metric').hidden=!features.some(f=>f.kind==='balcony');
  for(const [id,kind] of [['room-total','room'],['balcony-total','balcony']]){
    $(id).textContent=state.box?meters(features.filter(f=>f.kind===kind && !HomeRules.isPublicSpace(f.name)).reduce((v,f)=>v+Math.round(geometry(f).area*100)/100,0)):'—';
  }
  $('review-total').parentElement.hidden=!features.some(f=>f.reviewed);
  $('review-total').textContent=state.box?features.filter(f=>f.reviewed).length+' / '+features.length:'—';
}
function instructions(value){$('instruction').hidden=!value;$('instruction').textContent=value;}
// Repair tools come when they are asked for, or when the file needs them
let toolsOpen=(()=>{try{return localStorage.getItem('atlas_tools')==='1';}catch{return false;}})();
function syncTools(){
  const wall=WallWorkflow.active(), needed=!state.box || state.drawing?.needsRegion || state.drawing?.needsUnit || state.region;
  $('tools-toggle').hidden=Boolean(needed);
  $('workspace').toggleAttribute('data-wall',wall);
  $('tools-toggle').setAttribute('aria-pressed',String(toolsOpen));
  $('workspace').toggleAttribute('data-quiet',!needed && !toolsOpen);
}
function syncDocumentActions(){
  syncTools();
  const ready=!!state.box && !state.drawing.needsRegion;
  const wall=WallWorkflow.active(), pending=ready && unsavedCorrections();
  $('action-dock').hidden=!state.drawing;
  $('drawing-tools').hidden=!state.box;
  $('sheet-frames').hidden=wall || $('sheet-cards').childElementCount<2;
  for(const card of $('sheet-cards').children) card.disabled=state.busy;
  $('save-corrections').hidden=wall || !pending;
  $('save-corrections').disabled=state.busy;
  $('save-corrections-copy').hidden=wall || !ready || pending || !hasChanges();
  $('save-corrections-copy').disabled=state.busy;
  queueContextAction();
}
function syncCursor(){
  svg.classList.toggle('editing',!!(state.sketch||state.region||state.merge||state.geom));
  $('region').setAttribute('aria-pressed',String(!!state.region));
  $('snap-toggle').disabled=!state.box || !(state.sketch || state.region || state.geom ||
    (!WallWorkflow.active() && state.selected) || (WallWorkflow.active() && state.selected?.startsWith('new-wall-')));
  $('snap-toggle').setAttribute('aria-pressed',String(state.snapping));
  $('snap-toggle').textContent=state.snapping?'吸附：开':'吸附：关';
  $('undo-geometry').disabled=!undoAvailable();
  syncSketchActions();
}
function sketchSolid(s){return SOLID_KINDS.has(s.kind);}
function sketchClosed(s){return CLOSED.has(s.kind)||sketchSolid(s);}
let lastSketch = {kind:'wall-partition',shape:'rect'};
function syncSketchActions(){
  const s=state.sketch;
  $('add').setAttribute('aria-pressed',String(!!s));
  const actions=$('sketch-actions'), opening=s && actions.hidden;
  actions.hidden=!s;
  queueContextAction();
  if(!s) return;
  const mode=s.wallOp==='split'?'分成两间 · 画分界线':(s.wallOp==='door'?'墙上开门洞':s.wallOp==='cut'?'拟拆范围':s.wallOp==='new'?'新建墙':KINDS[s.kind])+' · '+
    ({wall:'两点定厚',door:`洞宽 ${s.doorWidth||900}mm`,rect:'拖拽方框',poly:'沿边点选',line:'两点直线',open:'多段线'}[s.shape]||s.shape);
  if($('sketch-mode').textContent!==mode) $('sketch-mode').textContent=mode;
  $('sketch-back').disabled=!s.points.length;
  if(opening) revealSequence(actions.children);
}
function backSketch(){
  if(!state.sketch || state.drag || !state.sketch.points.length) return;
  state.sketch.points.pop();state.sketch.lengthEntry='';state.hover=null;sketchMessage();mark();svg.focus({preventScroll:true});
}
function sketchMessage(){
  const s=state.sketch;
  instructions(!s?'':s.wallOp==='door'?'沿所选墙体移动光标查看两端净距，点击一次即可开出精准门洞；Esc 取消。':
    s.shape==='wall'?(s.points.length?'移动鼠标定方向，点击终点（或直接键入长度+Enter）；Tab 切左/中/右齐，按住 Shift 解除正交。':'点击新墙起点（自动对齐已有墙角并显示四向距墙尺寸）；Esc 取消。'):
    s.shape==='rect'?(s.points.length?'点一下对角即可完成。':'从一角拖到对角，松开即可补画。也可点两个角。'):
    s.shape==='open'?'沿线点选各个折点，按 Enter 完成；Backspace 退回一点。':sketchClosed(s)?'沿轮廓点选各角。点回起点或按 Enter 完成；Esc 取消。':'点选两个端点，再按 Enter 或「完成补画」。');
}
function startSketch(){
  if(WallWorkflow.active()){WallWorkflow.startSketch();return;}
  if(!state.box || state.sketch) return;
  stopEditing();state.selected=null;state.sketch={...lastSketch,points:[],name:''};
  sketchMessage();render();svg.focus({preventScroll:true});
}
function stopEditing(){
  state.sketch=null;state.region=null;state.merge=null;state.geom=null;state.hover=null;state.drag=null;state.activeVertex=null;state.activeEdge=null;svg.classList.remove('grabbing');instructions('');render();
}
function choiceGroup(key,title,rows,value,onChange,multiple=false){
  const group=node('fieldset',null,'choice-group');
  group.dataset.choice=key;
  if(multiple) group.dataset.multiple='';
  group.append(node('legend',title),node('div',null,'choice-grid'));
  setChoiceRows(group,rows,value);
  group.addEventListener('change',event=>onChange(event.target.value,event.target));
  return group;
}
function setChoiceRows(group,rows,value){
  const grid=group.querySelector('.choice-grid');
  const heldFocus=grid.contains(document.activeElement);
  const type=group.hasAttribute('data-multiple')?'checkbox':'radio';
  const choices=[];
  for(const [id,label] of rows){
    const option=node('label',null,'choice-option');
    const control=input(id,null,type);
    control.name='choice-'+group.dataset.choice;
    option.append(control,node('span',label));
    choices.push(option);
  }
  grid.replaceChildren(...choices);
  setChoiceValue(group,value);
  if(heldFocus) grid.querySelector(':checked')?.focus({preventScroll:true});
}
function choiceValue(group){
  return group.querySelector(':checked')?.value||'';
}
function setChoiceValue(group,value){
  const values=Array.isArray(value)?value:[value];
  for(const control of group.elements) control.checked=values.includes(control.value);
}
function roomUsesFromName(name){
  const uses=(name||'').replaceAll('/','／').split('／').flatMap(part=>{
    const label=part.trim();
    const use=roomUseAliases.get(label)||label;
    return use==='客餐厅'?['客厅','餐厅']:[use];
  });
  return uses.every(use=>roomUses.includes(use))?uses:[];
}
function roomUseLabel(uses){
  if(uses.includes('客厅') && uses.includes('餐厅')){
    return ['客餐厅',...uses.filter(use=>use!=='客厅' && use!=='餐厅')].join('／');
  }
  return uses.join('／');
}
function roomUseChoices(name,onChange){
  const group=choiceGroup('room-use','房间功能区（可多选）',roomUses.map(use=>[use,use]),roomUsesFromName(name),()=>{
    const uses=Array.from(group.elements).filter(control=>control.checked).map(control=>control.value);
    onChange(roomUseLabel(uses));
  },true);
  return group;
}
function sketchShapes(kind){
  if(SOLID_KINDS.has(kind)) return [['rect','拖拽实体'],['poly','沿边画实体']];
  if(CLOSED.has(kind)) return [['poly','沿边点选'],['rect','拖拽矩形']];
  return POLYLINE.has(kind)?[['line','两点直线'],['open','多段线']]:[];
}
function resetSketchDraft(s){
  s.points=[];s.lengthEntry='';state.hover=null;
  sketchMessage();mark();
}
function sketchDrawingChoices(s,shapes){
  return choiceGroup('shape','画法',shapes,s.shape,shape=>{
    s.shape=shape;
    resetSketchDraft(s);
  });
}
function renderSketch(root){
  const s=state.sketch;
  if(s.wallOp==='split'){
    root.append(node('h2','把「'+label(s.target)+'」分成两间'),
      node('p','在图上从一边点到另一边。线是横平竖直的，按住 Shift 可以画斜线。只分区域，不会砌墙。','muted'));
    return;
  }
  if(s.wallOp){WallWorkflow.sketchInspector(root,s);return;}
  root.append(node('h2','补画漏识别项目'));
  const controls=node('div',null,'sketch-controls'), shapeControls=node('div',null,'sketch-options');
  const useControls=node('div',null,'sketch-options'), name=input(s.name,null);
  let uses=null;
  const showRoomUses=(animate=false)=>{
    useControls.replaceChildren();
    uses=s.kind==='room'?roomUseChoices(s.name,value=>{s.name=name.value=value;}):null;
    if(!uses) return;
    useControls.append(uses);
    if(animate) revealSequence([uses]);
  };
  const showShapes=(shapes,animate=false)=>{
    shapeControls.replaceChildren();
    if(!shapes.length) return;
    const group=sketchDrawingChoices(s,shapes);
    shapeControls.append(group);
    if(animate) revealSequence([group]);
  };
  const kinds=choiceGroup('kind','分类',Object.entries(KINDS),s.kind,kind=>{
    const shapes=sketchShapes(kind);
    s.kind=kind;
    // keep the drawing method the user picked when the new kind offers it; small boxed items default to a drag box
    const keys=shapes.map(x=>x[0]);
    const boxed=['column','flue','pipe','ac-outdoor'].includes(kind)&&keys.includes('rect')?'rect':keys[0];
    s.shape=keys.includes(s.shape)?s.shape:(boxed||'line');
    showShapes(shapes,true);
    showRoomUses(true);
    resetSketchDraft(s);
  });
  showShapes(sketchShapes(s.kind));
  showRoomUses();
  name.maxLength=80;
  name.addEventListener('input',()=>{
    s.name=name.value;
    if(uses) setChoiceValue(uses,roomUsesFromName(s.name));
  });
  controls.append(kinds,useControls,shapeControls,field('名称',name));
  root.append(controls);
}
function finishSketch(){
  const s=state.sketch;
  if(!s || !validPoints(s.kind,s.points,sketchSolid(s))){status('边界无效或端点重合。请退回一点再调整。',true);return;}
  if(s.wallOp){WallWorkflow.finishSketch(s);return;}
  sketchCompleted=true;
  const id='manual-'+state.next++;
  lastSketch={kind:s.kind,shape:s.shape};
  const after={id,kind:s.kind,name:s.name.trim(),points:s.points,solid:sketchSolid(s),evidence:'手动补画',edited:true,reviewed:false,
    ...(s.kind==='wall-partition'?{wallBasis:'manual'}:{})};
  state.features.push(after);state.undo.push({before:null,after});
  WallWorkflow.syncModelFromStage1();
  state.selected=id;visibility[s.kind]=true;
  stopEditing();status('已补画 '+KINDS[s.kind]+'。');
}
function clickPlot(event,target){
  const pos=at(event);if(!pos) return;
  if(state.geom==='edge'){
    const f=current(), h=hoverAt(pos);
    if(!h?.edge){status('请点选白色轮廓边。',true);return;}
    const points=[...f.points];points.splice(h.edge.index+1,0,h.point);
    if(applyGeometry(f,points,'已插入顶点')){
      state.activeVertex=h.edge.index+1;inspect();mark();
    }
    return;
  }
  if(state.merge){
    const id=target.closest('[data-id]')?.dataset.id;
    const clicked=RoomTools.features().find(f=>f.id===id && id!==state.merge.id && ZONES.has(f.kind));
    const other=clicked || spaceAt(pos,state.merge.id);
    if(other) combineSpaces(other.id);
    else status('请点选另一个空间，或从左侧清单选取。',true);
    return;
  }
  if(state.region){
    const point=snapAt(pos).point;
    if(!state.region.start){
      state.region.start=point;state.region.end=point;
      instructions('再点一次对角，或重新拖拽。Esc 取消。');mark();return;
    }
    finishRegion(state.region.start,point);return;
  }
  if(state.sketch){
    const s=state.sketch, h=sketchHover(s,hoverAt(pos));
    svg.focus({preventScroll:true});
    if(s.wallOp==='split'){
      if(!s.points.length){s.points=[h.point];state.hover=null;mark();return;}
      if(dist(s.points[0],h.point)<50) return;
      const {target,points}=s;
      stopEditing();void RoomTools.split(target,[points[0],h.point]);return;
    }
    if(s.wallOp==='door' && s.target){
      const cut=WallWorkflow.doorCutPreview(s.target,pos,s.doorWidth);
      if(!cut?.poly){status('请点击所选墙体上的门洞位置。',true);return;}
      s.points=cut.poly;finishSketch();return;
    }
    if(s.shape==='wall'){
      if(s.points.length) finishWallSegment(s.points[0],h.point);
      else {s.points=[h.point];state.hover=h;sketchMessage();mark();}
      return;
    }
    if(s.shape==='rect'){
      if(s.points.length) finishRectangle(s.points[0],h.point);
      else {s.points=[h.point];state.hover=h;sketchMessage();mark();}
      return;
    }
    if(h.type==='close'){finishSketch();return;}
    if(s.shape==='line'&&s.points.length>=2) return;
    if(s.points.length && dist(s.points.at(-1),h.point)<.1) return;
    s.points.push(h.point);s.lengthEntry='';state.hover=null;mark();return;
  }
  let pickId=target.closest('[data-id]')?.dataset.id||null;
  if(WallWorkflow.active() && WallWorkflow.changes()) pickId=WallWorkflow.pieceNear(pickId,pos);
  // Assist picking thin door/opening lines when clicking right on or near them over a room polygon
  const hitFeature=pickId ? RoomTools.features().find(f=>f.id===pickId) : null;
  if(!WallWorkflow.active() && (!hitFeature || ZONES.has(hitFeature.kind))){
    const scale=Math.abs(svg.getScreenCTM()?.a||0);
    const tol=scale>1e-6 ? 12/scale : 120;
    let bestDoor=null, bestD=tol;
    for(const f of RoomTools.features()){
      if((f.kind!=='door' && f.kind!=='opening') || !visibleFeature(f) || !layerVisible(f.kind)) continue;
      if(!f.points || f.points.length<2) continue;
      for(let i=0;i<f.points.length-1;i++){
        const d=distanceToSegment(pos,f.points[i],f.points[i+1]).distance;
        if(d<bestD){bestD=d;bestDoor=f.id;}
      }
    }
    if(bestDoor) pickId=bestDoor;
  }
  select(pickId,true);
}
function finishWallSegment(a,b){
  const s=state.sketch;
  if(!s || dist(a,b)<20){
    status('新墙长度太短，请拉长一些再点击终点。',true);return;
  }
  const poly=WallWorkflow.wallStrip(a,b,s.thickness||120,s.align||'center');
  if(!poly){status('无法生成墙体轮廓，请重试。',true);return;}
  s.points=poly;s.lengthEntry='';finishSketch();
}
function finishRegion(a,b){
  const region=[Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])].map(round);
  if(region[2]-region[0]<100 || region[3]-region[1]<100){
    state.region={};state.hover=null;drawPreview();status('框选范围太小，请拖出较大的方框。',true);return;
  }
  stopEditing();load(state.source,state.drawing.baseScope||'',choiceValue($('unit')),region);
}
function finishRectangle(a,b){
  if(dist(a,b)<.1 || Math.abs(a[0]-b[0])*Math.abs(a[1]-b[1])<1){
    state.sketch.points=[];state.hover=null;sketchMessage();mark();status('框太小，请重新拖拽。',true);return;
  }
  state.sketch.points=rectangle(a,b);finishSketch();
}
svg.addEventListener('pointerdown',e=>{
  if(!state.box || state.busy || state.drag || (e.button!==0 && e.button!==1)) return;
  if(e.button===1) e.preventDefault();
  const scale=Math.abs(svg.getScreenCTM()?.a||0);
  const vertex=e.target.closest('[data-vertex]');
  const grip=e.target.closest('[data-grip]');
  const wallEnd=e.target.closest('[data-wall-end]');
  const clickedId=e.target.closest('[data-id]')?.dataset.id;
  const special=e.button===0;
  const isNewWallDrag=special && !state.sketch && !state.region && WallWorkflow.active() && WallWorkflow.changes() &&
    state.selected?.startsWith('new-wall-') && clickedId===state.selected;
  const mode=!special?'pan':state.region?'region':state.sketch?.shape==='rect'?'rect':
    wallEnd && WallWorkflow.changes()?'wall-end':
    isNewWallDrag?'wall-move':
    vertex && !state.geom?'vertex':
    grip && !state.geom && RoomTools.resizable(current())?'edge':'pan';
  const curFeature=current();
  const curAxis=(mode==='wall-end'||mode==='wall-move') && curFeature ? WallWorkflow.extractAxis(curFeature) : null;
  state.drag={mode,x:e.clientX,y:e.clientY,box:[...state.box],scale,id:e.pointerId,target:e.target,moved:false,
    index:vertex?Number(vertex.dataset.vertex):grip?Number(grip.dataset.grip):wallEnd?Number(wallEnd.dataset.wallEnd):null,
    feature:state.selected,
    axis:curAxis,
    origPoints:curFeature?.points,
    startPt:at(e),
    start:mode==='region'||mode==='rect'?snapAt(at(e)).point:null, middle:!special};
  svg.setPointerCapture(e.pointerId);
});
svg.addEventListener('pointermove',e=>{
  if(!state.box) return;
  const point=at(e);
  if(!point) return;
  setCursorReadout(point);
  sketchPointer=[e.clientX,e.clientY];
  const d=state.drag;
  if(!d){
    if(state.region?.start) state.region.end=snapAt(point).point;
    state.hover=hoverAt(point);drawPreview();return;
  }
  if(d.id!==e.pointerId || !d.scale) return;
  const dx=e.clientX-d.x,dy=e.clientY-d.y;
  if(!d.moved && Math.hypot(dx,dy)<4) return;
  d.moved=true;
  if(d.mode==='pan'){
    state.hover=null;svg.classList.add('grabbing');
    state.box=[d.box[0]-dx/d.scale,d.box[1]-dy/d.scale,d.box[2],d.box[3]];
    syncView();setCursorReadout(at(e));drawPreview();return;
  }
  state.hover=hoverAt(point);
  if(d.mode==='wall-end' && d.axis && state.hover){
    const anchor=d.index===0?d.axis.b:d.axis.a;
    const endPt=shiftHeld?state.hover.point:WallWorkflow.constrainOrtho(anchor,state.hover.point,true);
    const na=d.index===0?endPt:d.axis.a, nb=d.index===1?endPt:d.axis.b;
    const pts=WallWorkflow.wallStrip(na,nb,d.axis.thickness,'center');
    if(pts){
      d.previewPoints=pts;
      d.previewAxis={a:na,b:nb,len:Math.round(dist(na,nb)),thickness:d.axis.thickness};
      BuildingModel.previewNewWallDrag(d.feature,pts);
    }
    drawPreview();return;
  }
  if(d.mode==='wall-move' && d.origPoints && d.startPt){
    let moveDx=point[0]-d.startPt[0], moveDy=point[1]-d.startPt[1];
    if(d.axis && state.snapping){
      const rawMid=[(d.axis.a[0]+d.axis.b[0])/2+moveDx,(d.axis.a[1]+d.axis.b[1])/2+moveDy];
      const tr=WallWorkflow.otrackPoint(rawMid,layerSnapEdges,d.feature,d.scale);
      if(tr){
        moveDx+=tr.point[0]-rawMid[0];
        moveDy+=tr.point[1]-rawMid[1];
        state.hover=tr;
      }
    }
    d.dx=moveDx; d.dy=moveDy;
    d.previewPoints=d.origPoints.map(([x,y])=>[round(x+moveDx),round(y+moveDy)]);
    BuildingModel.previewNewWallDrag(d.feature,d.previewPoints);
    drawPreview();return;
  }
  if(d.mode==='edge' && state.hover){
    const f=current(), raw=RoomTools.offsetAt(f,d.index,state.hover.point);
    const pull=RoomTools.pulled(f,d.index,state.hover.type?Math.round(raw*10)/10:Math.round(raw/10)*10);
    if(pull) d.pull=pull;
    drawPreview();return;
  }
  if(d.mode==='region'){state.region.start=d.start;state.region.end=state.hover.point;}
  if(d.mode==='rect') state.sketch.points=[d.start];
  drawPreview();
});
svg.addEventListener('pointerup',e=>{
  const d=state.drag;
  if(!d || d.id!==e.pointerId) return;
  const raw=d.moved && d.mode!=='pan'?hoverAt(at(e)):null;
  const h=d.mode==='rect'&&state.sketch?sketchHover(state.sketch,raw):raw;
  state.drag=null;svg.classList.remove('grabbing');
  if(d.middle || d.mode==='pan' && d.moved) return;
  if(d.mode==='wall-end'){
    BuildingModel.clearDragPreview();
    const f=current();
    if(d.moved && f && d.previewPoints && d.previewAxis && d.previewAxis.len>=30){
      WallWorkflow.updateNewWall(f,d.previewPoints,`已调整新墙端点（长 ${d.previewAxis.len} × 厚 ${d.previewAxis.thickness} mm）。`);
    }else{
      refreshStage2DerivedOverlay();
    }
    return;
  }
  if(d.mode==='wall-move'){
    BuildingModel.clearDragPreview();
    const f=current();
    if(d.moved && f && d.previewPoints){
      WallWorkflow.updateNewWall(f,d.previewPoints,'已移动新建墙位置，房间面积已实时更新。');
    }else if(!d.moved){
      clickPlot(e,d.target);
    }else{
      refreshStage2DerivedOverlay();
    }
    return;
  }
  if(d.mode==='edge'){
    const f=current();
    state.hover=null;
    if(!f || f.id!==d.feature) return;
    if(d.moved && d.pull && Math.abs(d.pull.offset)>=1){
      void RoomTools.pull(f,d.pull,`这条边${d.pull.offset>0?'外移':'收进'} ${format(Math.abs(d.pull.offset),0)} mm。`);
    }else{
      state.activeEdge=d.moved?null:d.index;state.activeVertex=null;inspect();mark();
      const area=$('room-area');
      if(area){area.focus();area.select();}
    }
    return;
  }
  if(d.mode==='vertex'){
    const f=current();
    if(!f || f.id!==d.feature) return;
    if(d.moved && dist(f.points[d.index],h.point)>=.1){
      applyGeometry(f,f.points.map((p,i)=>i===d.index?h.point:p),'已调整控制点');
    }else{state.hover=null;state.activeVertex=d.index;inspect();mark();}
    return;
  }
  if(d.moved && d.mode==='region'){finishRegion(d.start,h.point);return;}
  if(d.moved && d.mode==='rect'){finishRectangle(d.start,h.point);return;}
  if(!d.moved) clickPlot(e,d.target);
});
svg.addEventListener('pointercancel',()=>{
  BuildingModel.clearDragPreview();
  if(state.drag?.mode==='region') state.region={};
  if(state.drag?.mode==='rect' && state.sketch) state.sketch.points=[];
  state.drag=null;state.hover=null;svg.classList.remove('grabbing');
  if(state.sketch) sketchMessage();
  refreshStage2DerivedOverlay();
  mark();
});
svg.addEventListener('pointerleave',()=>{
  setCursorReadout(null);
  sketchPointer=null;refreshSketchTip();
  if(!state.drag){state.hover=null;drawPreview();}
});
svg.addEventListener('wheel',e=>{if(state.box){e.preventDefault();zoom(e.deltaY>0?1.2:1/1.2,at(e));}},{passive:false});
function placeSelectionToolbar(position=toolbarPosition){
  const margin=8;
  const maxX=Math.max(margin,canvas.clientWidth-selectionToolbar.offsetWidth-margin);
  const maxY=Math.max(margin,canvas.clientHeight-selectionToolbar.offsetHeight-margin);
  const [x,y]=position||[maxX,margin];
  const left=Math.max(margin,Math.min(maxX,x)), top=Math.max(margin,Math.min(maxY,y));
  selectionToolbar.style.left=left+'px';
  selectionToolbar.style.top=top+'px';
  return [left,top];
}
function setSelectionActions(buttons,wall=false){
  const showing=selectionToolbar.hidden || selectionToolbar.inert;
  const from=selectionToolbar.hidden?{opacity:0}:showing?visiblePaint(selectionToolbar):null;
  const focusSlot=Array.from(selectionActions.children).indexOf(document.activeElement);
  selectionActions.replaceChildren(...buttons);
  selectionActions.setAttribute('aria-label',wall?'拆改操作':'构件操作');
  selectionToolbar.dataset.workflow=wall?'wall':'recognition';
  selectionToolbar.hidden=false;
  selectionToolbar.inert=false;
  placeSelectionToolbar();
  buttons[focusSlot]?.focus({preventScroll:true});
  if(showing){
    toolbarMotion?.cancel();
    if(!motionPreference.matches) toolbarMotion=fadeChrome(selectionToolbar,from,{opacity:1,filter:'none'});
  }
}
function clearSelectionActions(){
  if(selectionToolbar.hidden || selectionToolbar.inert) return;
  toolbarDrag=null;
  const from=visiblePaint(selectionToolbar);
  toolbarMotion?.cancel();
  const hide=()=>{
    selectionToolbar.hidden=true;
    selectionToolbar.inert=false;
    selectionActions.replaceChildren();
  };
  if(motionPreference.matches){hide();return;}
  selectionToolbar.inert=true;
  const exit=fadeChrome(selectionToolbar,from,{opacity:0},true);
  toolbarMotion=exit;
  exit.onfinish=()=>{
    if(toolbarMotion!==exit) return;
    toolbarMotion=null;
    hide();
    exit.cancel();
  };
}
toolbarHandle.addEventListener('pointerdown',event=>{
  if(event.button!==0 || toolbarDrag) return;
  event.preventDefault();
  toolbarDrag={id:event.pointerId,x:event.clientX,y:event.clientY,
    left:selectionToolbar.offsetLeft,top:selectionToolbar.offsetTop};
  toolbarHandle.setPointerCapture(event.pointerId);
});
toolbarHandle.addEventListener('pointermove',event=>{
  if(toolbarDrag?.id!==event.pointerId) return;
  const {x,y,left,top}=toolbarDrag;
  toolbarPosition=placeSelectionToolbar([left+event.clientX-x,top+event.clientY-y]);
});
for(const type of ['pointerup','pointercancel','lostpointercapture']){
  toolbarHandle.addEventListener(type,event=>{
    if(toolbarDrag?.id===event.pointerId) toolbarDrag=null;
  });
}
toolbarHandle.addEventListener('keydown',event=>{
  const step={ArrowLeft:[-12,0],ArrowRight:[12,0],ArrowUp:[0,-12],ArrowDown:[0,12]}[event.key];
  if(!step) return;
  event.preventDefault();
  toolbarPosition=placeSelectionToolbar([selectionToolbar.offsetLeft+step[0],selectionToolbar.offsetTop+step[1]]);
});
new ResizeObserver(()=>{
  syncView();
  if(!selectionToolbar.hidden) placeSelectionToolbar();
}).observe(svg);
/** The name of a layer is written once: on the line at the top. */
const layerName=stage=>document.querySelector('.stage-step[data-stage="'+stage+'"]').textContent;
function basename(){return state.source.name.replace(/\.dxf$/i,'');}
function download(data,name,type){
  const url=URL.createObjectURL(data instanceof Blob?data:new Blob([data],{type}));
  const a=node('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function compact(f){
  return {id:f.id,kind:f.kind,name:f.name,points:f.points,reviewed:!!f.reviewed,edited:!!f.edited,
          annotations:f.annotations||{}, ...(f.solid===true?{solid:true,thickness:f.thickness??null}:{}),
          ...(f.holes?.length?{holes:f.holes}:{}), ...(f.kind==='wall-partition'?{wallBasis:wallBasis(f)}:{}),
          ...(dashedBeam(f)?{dashed:true}:{}), ...(f.sourceLine?{sourceLine:f.sourceLine}:{}), ...(f.mergedFrom?{mergedFrom:f.mergedFrom,anchor:f.anchor||null}:{})};
}
function save(){
  commitRoomName?.();
  const data=Corrections.make(state.drawing,state.base,state.features,compact,closedFeature);
  const json=JSON.stringify(data);
  if(new Blob([json]).size>8*1024**2){status('修正文件超出 8 MB，请缩小识别范围后分开保存。',true);return;}
  download(json,basename()+'.修正.json','application/json');rememberSavedFeatures();syncDocumentActions();status('已导出修正文件。下次打开同一 DXF 可再次应用。');
}
async function restore(file){
  if(!file || state.busy) return;
  const initial = state.drawing, source = state.source, unit = choiceValue($('unit'));
  state.busy=true;
  WallWorkflow.sync();
  try{
    if(file.size>8*1024**2) throw new Error('修正文件过大。');
    const data=JSON.parse(await file.text());
    if(!initial||!Corrections.supported(data)||data.source!==initial.source||data.unit!==initial.unit)
      throw new Error('修正文件不属于当前图面或单位。');
    let drawing=initial, originalBase=state.base;
    if(data.scope!==initial.scope && typeof data.scope==='string'){
      const region=data.scope.startsWith('region:')?data.scope.slice(7).split(',').map(Number):null;
      const scope=region?(data.baseScope||initial.baseScope):data.scope;
      if((!region||region.length===4&&region.every(Number.isFinite)) && initial.scopes.some(s=>s.id===scope)){
        drawing=await fetchDrawing(source,scope,unit,region);
        originalBase=new Map((drawing.features||[]).map(f=>[f.id,{...f,reviewed:false,edited:false}]));
      }
    }
    if(data.scope!==drawing.scope || drawing.unit!==data.unit || drawing.source!==data.source)
      throw new Error('修正文件的识别范围无效。');
    const {deleted,revised}=Corrections.resolve(data,originalBase,validFeature,closedFeature);
    const base=new Map([...originalBase].map(([id,f])=>[id,structuredClone(f)]));
    for(const id of deleted) base.delete(id);
    let next=1;
    for(const row of revised){
      for(const id of [row.id,...(row.mergedFrom||[])])
        if(id.startsWith('manual-')) next=Math.max(next,Number(id.split('-')[1])+1);
      const original=base.get(row.id);
      if(original&&!row.edited){base.set(row.id,{...original,reviewed:row.reviewed===true});continue;}
      const annotations=Object.fromEntries(Object.entries(row.annotations||{}).filter(([k,v])=>Object.hasOwn(ANNOTATIONS,k)&&Number.isFinite(v)&&v>=0&&v<=50000));
      const applied={...original,...compact(row),solid:row.solid===true,annotations,anchor:null,
        thickness:Number.isFinite(row.thickness)&&row.thickness>0?row.thickness:null,
        evidence:row.mergedFrom?'手动合并空间':row.sourceLine?'从原图线段指定分类':original?.evidence||'手动补画',edited:true};
      if(row.sourceLine && !validPoints('wall',row.sourceLine.points)) delete applied.sourceLine;
      if(!row.holes?.length) delete applied.holes;
      if(applied.kind==='wall-partition'){
        applied.wallBasis=original?.kind==='wall-partition'?wallBasis(original):row.wallBasis==='manual'?'manual':'inferred';
      } else delete applied.wallBasis;
      if(applied.mergedFrom){applied.drawnArea=null;delete applied.bayDepth;applied.anchor=pointOK(row.anchor)?row.anchor:null;}
      if(original && original.kind!==row.kind){delete applied.frameDepth;delete applied.drawnArea;delete applied.bayDepth;}
      base.set(row.id,applied);
    }
    if(!canReplace()) return;
    if(drawing!==initial) showDrawing(source,drawing,unit);
    WallWorkflow.reset();BuildingModel.reset();state.features=[...base.values()];state.next=next;state.selected=null;state.undo=[];rememberSavedFeatures();
    WallWorkflow.syncModelFromStage1();
    stopEditing();status('已应用修正：'+revised.length+' 项，移除 '+deleted.length+' 项。');
  }catch(err){status(err.message||'无法应用修正。',true);}
  finally{state.busy=false;WallWorkflow.sync();}
}
async function exportDxf(){
  const included=RoomTools.features().filter(f=>f.kind!=='ignore' && visibleFeature(f));
  if(!included.length){status('没有识别项目可以导出。',true);return;}
  $('dxf-export').disabled=true;
  try {
    const res=await fetch('/api/export-dxf',{method:'POST',headers:requestHeaders({'Content-Type':'application/json','X-Drawing-Unit':state.drawing.unit}),
      body:JSON.stringify(included.map(compact))});
    if(!res.ok){const errData=await res.json().catch(()=>null);throw new Error(errData?.error||`导出失败（HTTP ${res.status}）`);}
    download(await res.blob(),basename()+'.识别图层.dxf','application/dxf');status('已导出分类图层 DXF，坐标与原图单位一致。');
  }catch(err){status(err.message||'导出失败。',true);}finally{$('dxf-export').disabled=!state.box;}
}
for(const id of ['open-empty','drop']) $(id).addEventListener('click',()=>$('file').click());
$('file').addEventListener('change',e=>{openFile(e.target.files[0]);e.target.value='';});
$('file').addEventListener('cancel',()=>Quote.forget());
const scopeChoices=choiceGroup('scope','识别范围',[['','尚未载入']],'',scope=>{
  if(state.source && !scope.startsWith('region:')) load(state.source,scope,choiceValue($('unit')));
});
const unitChoices=choiceGroup('unit','原图单位',[
  ['auto','读取 DXF 单位'],['mm','毫米 (mm)'],['cm','厘米 (cm)'],['m','米 (m)'],['in','英寸 (in)'],['ft','英尺 (ft)']
],'auto',unit=>{if(state.source) load(state.source,'',unit);});
scopeChoices.id='scope';
unitChoices.id='unit';
$('drawing-choices').append(scopeChoices,unitChoices);
for(const id of ['drop','canvas']){
  const zone=$(id);
  for(const event of ['dragenter','dragover']) zone.addEventListener(event,e=>{
    if(!e.dataTransfer.types.includes('Files')) return;
    e.preventDefault();zone.classList.add('drag');
  });
  zone.addEventListener('dragleave',e=>{if(!zone.contains(e.relatedTarget)) zone.classList.remove('drag');});
  zone.addEventListener('drop',e=>{
    if(!e.dataTransfer.files.length) return;
    e.preventDefault();zone.classList.remove('drag');openFile(e.dataTransfer.files[0]);
  });
}
$('fit').addEventListener('click',fit);
$('compare-split').addEventListener('input',syncCompare);
$('region').addEventListener('click',()=>{
  if(!state.box) return;
  const active=!!state.region;stopEditing();if(active) return;
  state.region={};syncCursor();clearSelectionActions();
  instructions('按住鼠标从一角拖到对角，松开即识别。也可点击两个角。');
});
$('minus').addEventListener('click',()=>zoom(1.25));
$('plus').addEventListener('click',()=>zoom(.8));
$('add').addEventListener('click',startSketch);
ProductionWorkflow.bind();
Desk.bind();
Quote.bind();
for(const view of ['before','change','after','compare']) $('wall-'+view).addEventListener('click',()=>WallWorkflow.setView(view));
$('wall-read').addEventListener('click',()=>$('wall-file').click());
$('wall-file').addEventListener('change',e=>{WallWorkflow.restore(e.target.files[0]);e.target.value='';});
for(const id of ['wall-save','wall-save-copy']) $(id).addEventListener('click',WallWorkflow.save);
$('review-original').addEventListener('click',()=>RoomTools.setView(false));
$('review-plan').addEventListener('click',()=>RoomTools.setView(true));
$('sketch-back').addEventListener('click',backSketch);
$('sketch-cancel').addEventListener('click',()=>{stopEditing();$('add').focus();});
$('undo-geometry').addEventListener('click',undoGeometry);
$('tools-toggle').addEventListener('click',()=>{
  toolsOpen=!toolsOpen;
  try{localStorage.setItem('atlas_tools',toolsOpen?'1':'0');}catch{}
  syncTools();
});
$('snap-toggle').addEventListener('click',()=>{
  state.snapping=!state.snapping;state.hover=null;syncCursor();drawPreview();
  status(state.snapping?'可吸附到原图和可见图层的角点、端点、中点及边线。':'已关闭吸附，可自由放置。');
});
for(const id of ['save-corrections','save-corrections-copy']) $(id).addEventListener('click',save);
$('load-corrections').addEventListener('click',()=>$('corrections').click());
$('corrections').addEventListener('change',e=>{restore(e.target.files[0]);e.target.value='';});
$('dxf-export').addEventListener('click',exportDxf);
const fileActions=$('file-actions');
$('expert-toggle').checked=(()=>{try{return localStorage.getItem('atlas_expert')==='1';}catch{return false;}})();
$('expert-toggle').addEventListener('change',()=>{
  try{localStorage.setItem('atlas_expert',$('expert-toggle').checked?'1':'0');}catch{}
  WallWorkflow.sync();
});
document.addEventListener('toggle',({target:panel})=>{
  if(!panel.open) return;
  if(panel===fileActions){
    revealSequence(panel.querySelectorAll('.file-menu summary, .file-menu button'));
    if($('sheet-settings').open) revealSequence($('drawing-choices').children,28);
  }else if(panel.id==='sheet-settings' && fileActions.open){
    revealSequence($('drawing-choices').children);
  }else if(panel.id==='sheet-frames'){
    revealSequence(Array.from($('sheet-cards').children).slice(0,7));
  }
},true);
fileActions.addEventListener('click',event=>{
  if(event.target.closest('button:not(:disabled)')){
    fileActions.open=false;
    fileActions.querySelector('summary').focus({preventScroll:true});
  }
});
document.addEventListener('pointerdown',event=>{
  if(fileActions.open && !fileActions.contains(event.target)) fileActions.open=false;
});
document.addEventListener('keyup',e=>{
  if(e.key==='Shift'){shiftHeld=false;if(state.sketch||state.drag) drawPreview();}
});
document.addEventListener('keydown',e=>{
  if(e.key==='Shift'){shiftHeld=true;if(state.sketch||state.drag) drawPreview();}
  if(e.key==='Tab' && state.sketch?.shape==='wall' && !e.target.closest('input,select,textarea')){
    e.preventDefault();WallWorkflow.cycleAlign(state.sketch);return;
  }
  if(handleSketchLength(e)) return;
  if(e.key==='Escape' && fileActions.open){
    fileActions.open=false;fileActions.querySelector('summary').focus({preventScroll:true});return;
  }
  if(e.key==='Escape' && (state.sketch||state.region||state.merge||state.geom||state.drag)){
    stopEditing();return;
  }
  if(e.target.closest('input,select,textarea,[contenteditable]')) return;
  const undo=(e.metaKey||e.ctrlKey) && e.key.toLowerCase()==='z' && !e.shiftKey;
  if((e.key==='Backspace'||undo) && state.sketch && !state.drag){
    e.preventDefault();backSketch();return;
  }
  if(e.key==='Enter' && !e.target.closest('button,summary') && state.sketch && !state.drag &&
     state.sketch.points.length>=(sketchClosed(state.sketch)?3:2)) finishSketch();
  if(undo && !state.drag && undoAvailable()){
    e.preventDefault();undoGeometry();
  }
});
const contextSlot=$('next-action-slot'), contextButton=$('next-action');
const contextShown={opacity:1,filter:'none',transform:'none'};
const contextHidden={opacity:0};
let proposedAction=null, displayedAction=null, contextQueued=false, contextLeaving=false;
let contextMotion=null, contextRestoreFocus=false;

function nextAction(){
  if(!state.drawing || state.busy || ProductionWorkflow.active()) return null;
  if(state.drawing.needsUnit && !WallWorkflow.active()){
    return {key:'unit',label:'设置原图单位',run:()=>{
      $('sheet-settings').open=$('file-actions').open=true;
      $('unit').querySelector(':checked')?.focus({preventScroll:true});
    }};
  }
  if(!state.box) return null;
  const sketch=state.sketch;
  if(sketch){
    if(!validPoints(sketch.kind,sketch.points,sketchSolid(sketch))) return null;
    const label=sketch.wallOp==='cut'?'完成拟拆范围':sketch.wallOp==='new'?'完成新建墙':'完成补画';
    return {key:'sketch',label,run:finishSketch};
  }
  if(state.merge){
    return state.merge.pending?null:{key:'merge',label:'完成合并',run:stopEditing};
  }
  if(state.region || state.geom) return null;
  if(state.drawing.needsRegion && !$('region').disabled){
    return {key:'region',label:'框选识别范围',run:()=>{$('region').click();svg.focus({preventScroll:true});}};
  }
  return null;
}

function showContextAction(from=contextHidden){
  contextMotion?.cancel();
  contextMotion=null;
  contextLeaving=false;
  displayedAction=proposedAction;
  contextSlot.hidden=!displayedAction;
  contextButton.disabled=!displayedAction;
  contextButton.textContent=displayedAction?.label||'';
  if(displayedAction && !motionPreference.matches)
    contextMotion=fadeChrome(contextSlot,from,contextShown);
  if(contextRestoreFocus && document.activeElement===document.body){
    (displayedAction?contextButton:$('objects').querySelector('[aria-current=true]')||$('drop'))
      .focus({preventScroll:true});
  }
  contextRestoreFocus=false;
}

function queueContextAction(){
  if(contextQueued) return;
  contextQueued=true;
  ProductionWorkflow.syncNextBar();
  queueMicrotask(()=>{
    contextQueued=false;
    proposedAction=nextAction();
    const same=displayedAction?.key===proposedAction?.key && displayedAction?.label===proposedAction?.label;
    if(contextLeaving){
      if(same || motionPreference.matches) showContextAction(visiblePaint(contextSlot));
      return;
    }
    if(same) return;
    contextRestoreFocus=document.activeElement===contextButton;
    if(contextSlot.hidden || motionPreference.matches){showContextAction();return;}
    const from=visiblePaint(contextSlot);
    contextButton.disabled=true;
    contextLeaving=true;
    contextMotion?.cancel();
    const exit=fadeChrome(contextSlot,from,contextHidden,true);
    contextMotion=exit;
    exit.onfinish=()=>{if(contextMotion===exit) showContextAction();};
  });
}

contextButton.addEventListener('click',()=>{
  if(!contextLeaving && displayedAction?.key===proposedAction?.key) proposedAction?.run();
});

function syncEngineButtons() {
  const hybridBtn=$('engine-hybrid'), aiBtn=$('engine-ai');
  if(hybridBtn) hybridBtn.setAttribute('aria-pressed', String(state.engine==='hybrid'));
  if(aiBtn) aiBtn.setAttribute('aria-pressed', String(state.engine==='ai'));
}
function updateEngineBadge(data) {
  const badge=$('engine-badge');
  if(!badge) return;
  if(state.engine==='hybrid' && data?.hybridSummary){
    const hs=data.hybridSummary, ks=hs.kernelStats||{}, cs=data.clementineSummary;
    const parts=[];
    if(ks.load_walls) parts.push(`${ks.load_walls}承重墙`);
    if(ks.part_walls) parts.push(`${ks.part_walls}非承重`);
    if(ks.windows) parts.push(`${ks.windows}窗`);
    if(ks.rooms) parts.push(`${ks.rooms}房`);
    const clemTxt=(cs && cs.filled>0)?` · Clementine命名${cs.filled}房`:'';
    badge.textContent=`Citrus 协同 (Calamansi ${hs.aiModel || 'v17'} + 极简Citrange) · ${parts.join(' ')}${clemTxt}`;
    badge.hidden=false;
  } else if(state.engine==='hybrid'){
    badge.textContent='Citrus 协同模式就绪';
    badge.hidden=false;
  } else if(state.engine==='ai' && data?.aiSummary && !data.aiSummary.error){
    const s=data.aiSummary;
    badge.textContent=s.raw
      ? `${s.displayName || '纯 AI'} ${s.modelTag}（零修饰）${s.clementineVersion ? ` + Clementine ${s.clementineVersion}` : ''} · ${Math.round(s.inferMs)}ms · ${s.walls}墙线 ${s.windows}窗线 ${s.doors}门线${s.flues ? ` ${s.flues}烟道线` : ''}${s.rooms ? ` · ${s.rooms}房` : ''}`
      : `纯 AI ${s.modelTag} · ${Math.round(s.inferMs)}ms · ${s.walls}墙 ${s.windows}窗 ${s.doors}门${s.flues ? ` ${s.flues}烟道` : ''} ${s.rooms}房`;
    badge.hidden=false;
  } else if(state.engine==='ai'){
    badge.textContent='纯 AI 模式就绪';
    badge.hidden=false;
  } else {
    badge.hidden=true;
  }
}
async function setEngine(nextEngine) {
  if(nextEngine===state.engine || state.busy) return;
  const prev=state.engine;
  if(state.source && !canReplace()) return;
  state.engine=nextEngine;
  try{ localStorage.setItem('atlas_cad_engine', nextEngine); }catch{}
  syncEngineButtons();
  updateEngineBadge(null);
  if(state.source){
    const unit=state.drawing?.unitSource==='manual'?state.drawing.unit:'auto';
    const rawScope=state.drawing?.scope||'';
    const isReg=rawScope.startsWith('region:');
    const region=isReg?rawScope.slice(7).split(',').map(Number):null;
    const scope=isReg?(state.drawing?.baseScope||''):rawScope;
    // Skip duplicate canReplace() prompt since we already checked above
    state.busy=true;
    WallWorkflow.sync();
    $('drop').disabled=$('open-empty').disabled=true;
    const busyMsg=nextEngine==='hybrid'?'正在重新识别 DXF…':'正在用纯 AI 引擎重新识别 DXF…';
    status(busyMsg);
    try {
      showDrawing(state.source,await fetchDrawing(state.source,scope,unit,region,showImportPreview),unit);
    } catch(err) {
      state.engine=prev;
      syncEngineButtons();
      status(err.message || '切换引擎识别失败。',true);
    } finally {
      state.busy=false;
      $('import-preview').setAttribute('hidden','');$('import-preview').replaceChildren();
      $('drop').disabled=$('open-empty').disabled=false;
      WallWorkflow.sync();
    }
  } else {
    const idleMsg=nextEngine==='hybrid'?'已切换为正式识别。':'已切换为纯 AI 裸检模式，请导入 DXF。';
    status(idleMsg);
  }
}
$('engine-hybrid')?.addEventListener('click',()=>setEngine('hybrid'));
$('engine-ai')?.addEventListener('click',()=>setEngine('ai'));
async function refreshEngineStatus() {
  try{
    const r=await fetch('/api/engine-status');
    if(r.ok){
      const info=await r.json();
      window.WorkbenchUser=info.userName||'';
      const aiBtn=$('engine-ai'), hybridBtn=$('engine-hybrid');
      if(aiBtn){
        aiBtn.textContent=info.label || '纯 AI';
        aiBtn.disabled=!info.available;
        if(!info.available){
          aiBtn.title='未检测到本地 AI 模型（端到端识别/模型/）';
          status('这台电脑上没有找到识别模型，暂时不能识图。请确认「端到端识别/模型」文件夹完整。',true);
        }
      }
      if(hybridBtn){
        hybridBtn.disabled=!info.available;
      }
    }
  }catch{}
  syncEngineButtons();
  updateEngineBadge(state.drawing);
}
window.WorkbenchAI = {
  getState: () => ({source: state.source, drawing: state.drawing, features: state.features, engine: state.engine}),
  markSaved: () => { rememberSavedFeatures(); syncDocumentActions(); },
  refreshEngineStatus,
  setStatus: (msg, warn=false) => status(msg, warn),
  loadFileForTraining: async (file) => {
    // Switch to pure AI mode automatically so every next queued drawing is evaluated by the latest AI!
    const aiBtn=$('engine-ai');
    if(aiBtn && !aiBtn.disabled){
      state.engine='ai';
      try{ localStorage.setItem('atlas_cad_engine', 'ai'); }catch{}
      syncEngineButtons();
    }
    if(state.busy) return;
    state.busy=true;
    WallWorkflow.sync();
    $('drop').disabled=$('open-empty').disabled=true;
    status(`正在用最新纯 AI 识别下一张图：${file.name}…`);
    try {
      showDrawing(file, await fetchDrawing(file, '', 'auto', null, showImportPreview), 'auto');
    } catch(err) {
      status(err.message || `读取 ${file.name} 失败。`, true);
    } finally {
      state.busy=false;
      $('import-preview').setAttribute('hidden','');$('import-preview').replaceChildren();
      $('drop').disabled=$('open-empty').disabled=false;
      WallWorkflow.sync();
    }
  },
};
(async function initEngineStatus(){
  try{
    const saved=localStorage.getItem('atlas_cad_engine');
    // the switch is an expert tool: without it nobody could leave an engine chosen long ago
    if(ProductionWorkflow.expertTools() && ['hybrid','ai'].includes(saved)) state.engine=saved;
  }catch{}
  await refreshEngineStatus();
  window.AITrainerUI?.init?.();
})();

window.addEventListener('beforeunload',e=>{
  commitRoomName?.();
  // everything is saved as it happens; only a failed save is worth holding the user back
  void ProjectStore.flush();
  if(ProjectStore.pending()){e.preventDefault();e.returnValue='';}
});
$('project-export').addEventListener('click',()=>void ProjectStore.exportFile());
$('project-list').addEventListener('click',async()=>{
  if(await ProjectStore.flush()) location.assign('/');
  else status('当前项目还没保存成功，请稍后再返回项目列表。',true);
});
void ProjectStore.renderStart();
render();
