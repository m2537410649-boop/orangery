'use strict';

const WallPlan = (() => {
  const schema='cad-wall-plan-v1';
  const isRemovalTarget=f=>f.solid===true && (f.kind==='wall' || f.kind==='wall-partition') && !f.referenceFace;
  const empty=()=>({removed:new Map(),added:[],next:1});
  const whole=f=>({removed:[{points:f.points,holes:f.holes||[]}],remaining:[]});
  const MAX_WALLS=300;
  const draft=(drawing,plan)=>({
    schema, source:drawing.source, scope:drawing.scope, unit:drawing.unit, layerMode:drawing.layerMode,
    removed:[...plan.removed.values()].map(({id,key,cuts,tags})=>({id,key,cuts,...(tags?{tags}:{})})),
    added:plan.added.map(({id,points,name})=>({id,points,name}))
  });

  function read(data,drawing,features,keyOf,valid){
    if(data?.schema!==schema || data.source!==drawing.source || data.scope!==drawing.scope || data.unit!==drawing.unit)
      throw new Error('请在同一张 DXF、同一识别范围与单位下读取拆改草案。');
    if(!Array.isArray(data.removed)||data.removed.length>MAX_WALLS ||
       !Array.isArray(data.added)||data.added.length>MAX_WALLS)
      throw new Error('拆改草案格式无效或超出上限。');
    const byKey=new Map(), used=new Set(), additions=new Set(), plan=empty(), jobs=[];
    if(data.removed.length) for(const f of features.filter(isRemovalTarget)){
      const key=keyOf(f);
      byKey.set(key,byKey.has(key)?null:f);
    }
    for(const row of data.removed){
      const f=byKey.get(row?.key);
      if(!f || used.has(f.id)) throw new Error('无法唯一核对拟拆墙体。请先载入当时使用的原图修正。');
      if(row.cuts!==null && (!Array.isArray(row.cuts)||!row.cuts.length||row.cuts.length>100||
         !row.cuts.every(points=>valid({kind:'wall-partition',solid:true,points}))))
        throw new Error('拟拆范围格式无效。');
      if(row.tags!==undefined && (!Array.isArray(row.tags) || row.tags.length!==row.cuts?.length || !row.tags.every(t=>['wall','joint','door','area'].includes(t))))
        throw new Error('拟拆范围格式无效。');
      used.add(f.id);
      const entry={id:f.id,key:row.key,cuts:row.cuts,tags:row.tags||null,preview:row.cuts===null?whole(f):null};
      plan.removed.set(f.id,entry);
      if(row.cuts!==null) jobs.push({entry,wall:f});
    }
    for(const row of data.added){
      if(!row || typeof row.id!=='string' || !/^new-wall-[1-9]\d{0,7}$/.test(row.id) || additions.has(row.id) ||
         typeof row.name!=='string' || row.name.length>80)
        throw new Error('新建墙体格式无效。');
      const f={id:row.id,kind:'wall-partition',solid:true,points:row.points,name:row.name,wallBasis:'manual'};
      if(!valid(f)) throw new Error('新建墙体轮廓无效。');
      additions.add(row.id);plan.added.push(f);
      plan.next=Math.max(plan.next,Number(row.id.split('-').at(-1))+1);
    }
    return {plan,jobs};
  }
  return {draft,read,empty,whole,isRemovalTarget,MAX_WALLS};
})();
