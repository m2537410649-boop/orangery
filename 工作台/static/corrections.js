'use strict';

const Corrections = (() => {
  const schema = 'cad-workbench-corrections-v2';
  const legacy = 'cad-workbench-corrections-v1';
  const manual = id => typeof id==='string' && /^manual-[1-9]\d{0,7}$/.test(id);
  const isLegacy = data => data?.schema===legacy;
  const supported = data => isLegacy(data) || data?.schema===schema;

  // Geometry identity does not depend on feature order, the direction of a
  // segment, the start vertex of a ring or the order of its holes.
  function identity(f, isClosed) {
    const edges = (ring, closed) => ring.slice(0, closed ? ring.length : -1).map((p,i) => {
      const q=ring[(i+1)%ring.length];
      return JSON.stringify([JSON.stringify(p),JSON.stringify(q)].sort());
    }).sort();
    return JSON.stringify([f.kind,f.solid===true,edges(f.points,isClosed(f)),
      (f.holes||[]).map(r=>JSON.stringify(edges(r,true))).sort()]);
  }

  function make(drawing, base, features, compact, isClosed) {
    const present = new Set(features.map(f=>f.id));
    const deleted = [...base.keys()].filter(id=>!present.has(id));
    const revised = features.filter(f=>f.edited || f.reviewed || !base.has(f.id)).map(compact);
    const changed = [...deleted,...revised.map(r=>r.id)].filter(id=>base.has(id));
    return {schema,source:drawing.source,unit:drawing.unit,scope:drawing.scope,baseScope:drawing.baseScope,
      layerMode:drawing.layerMode,deleted,revised,targets:changed.map(id=>[id,identity(base.get(id),isClosed)])};
  }

  function resolve(data, current, valid, isClosed) {
    const bad = () => {throw new Error('修正文件含无效项目，未应用任何修正。');};
    const conflict = id => {throw new Error('无法唯一核对 '+id+' 的原始轮廓，未应用任何修正。请在当前图面上核对。');};
    if(!supported(data) || !Array.isArray(data.deleted) || !Array.isArray(data.revised) ||
        data.deleted.length+data.revised.length>25000) bad();
    if(isLegacy(data) && (data.deleted.length || data.revised.some(r=>r?.edited && !manual(r.id)))){
      throw new Error('这份旧修正文件缺少原构件指纹，无法安全应用修改或删除。原文件仍可查看，请对照核对后另存新版修正。');
    }
    const requirements = new Map(), seen = new Set();
    if(!isLegacy(data)){
      if(!Array.isArray(data.targets) || data.targets.length>25000) bad();
      for(const entry of data.targets){
        if(!Array.isArray(entry) || entry.length!==2) bad();
        const [id,key]=entry;
        if(typeof id!=='string' || manual(id) || typeof key!=='string' || requirements.has(id)) bad();
        requirements.set(id,key);
      }
    }
    const destinations = new Map(), same = new Map(), used = new Set();
    for(const f of current.values()){
      const key=identity(f,isClosed);
      same.set(key,same.has(key)?null:f.id);
    }
    function target(id,key){
      const next=same.get(key);
      if(!next || used.has(next)) conflict(id);
      used.add(next);destinations.set(id,next);
      return next;
    }
    function accept(id){
      if(typeof id!=='string' || seen.has(id)) bad();
      seen.add(id);
    }
    const deleted = data.deleted.map(id=>{
      accept(id);
      return target(id,requirements.get(id));
    });
    const revised = data.revised.map(row=>{
      if(!row || !valid(row) || typeof row.name!=='string' || row.name.length>80) bad();
      accept(row.id);
      if(manual(row.id)) return {...row};
      const key=isLegacy(data)?identity(row,isClosed):requirements.get(row.id);
      return {...row,id:target(row.id,key)};
    });
    if(!isLegacy(data) && (destinations.size!==requirements.size || [...requirements.keys()].some(id=>!destinations.has(id)))) bad();
    for(const row of revised){
      if(row.mergedFrom==null) continue;
      if(!Array.isArray(row.mergedFrom) || row.mergedFrom.some(id=>!destinations.has(id)&&!manual(id))) bad();
      row.mergedFrom=row.mergedFrom.map(id=>destinations.get(id)||id);
    }
    return {deleted,revised};
  }

  return {identity,make,resolve,supported};
})();
