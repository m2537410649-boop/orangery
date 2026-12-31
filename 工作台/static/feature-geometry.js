'use strict';

// Shared by display, editing, snapping, and correction validation.
const FeatureGeometry = (() => {
  const KINDS = {room:'房间', wall:'墙体', door:'门', window:'窗', beam:'梁', balcony:'阳台', opening:'待分类开口','beam-edge':'梁线','ac-outdoor':'空调外机位','bay-window':'外飘窗台',column:'柱子',flue:'烟道',pipe:'管道','wall-load':'承重墙','wall-partition':'非承重墙',ignore:'辅助线（不计入）'};

  const SPACES = new Set(['room','balcony','ac-outdoor']);
  const ZONES = new Set([...SPACES,'bay-window']);
  const WALLS = new Set(['wall','wall-load','wall-partition']);
  const CLOSED = new Set([...ZONES,'beam','column','flue','pipe']);
  const SOLID_KINDS = new Set([...WALLS,'window']);
  const closedFeature = f => !f.rawAi && (CLOSED.has(f.kind) || f.solid===true);
  const POLYLINE = new Set([...WALLS,'beam-edge','ignore']);

  const dist = (a,b) => Math.hypot(a[0]-b[0], a[1]-b[1]);
  const pointOK = p => Array.isArray(p) && p.length===2 && p.every(v=>Number.isFinite(v) && Math.abs(v)<=1e12);
  const midpoint = (a,b) => a.map((v,i)=>(v+b[i])/2);

  function geometry(f) {
    const p=f.points;
    if(!closedFeature(f)){
      const lengths=p.slice(1).map((b,i)=>dist(p[i],b));
      const length=lengths.reduce((sum,n)=>sum+n,0);
      let left=length/2;
      for(let i=0;i<lengths.length;i++){
        if(left<=lengths[i] && lengths[i]>0){
          const t=left/lengths[i];
          return {length,pos:p[i].map((v,j)=>v+(p[i+1][j]-v)*t)};
        }
        left-=lengths[i];
      }
      return {length,pos:p[0]};
    }
    let twice=0, perimeter=0;
    const ref=p[0], min=[...ref], max=[...ref];
    p.forEach((a,i)=>{
      const b=p[(i+1)%p.length];
      twice+=(a[0]-ref[0])*(b[1]-ref[1])-(a[1]-ref[1])*(b[0]-ref[0]);
      perimeter+=dist(a,b);
      for(let j=0;j<2;j++){ min[j]=Math.min(min[j],a[j]); max[j]=Math.max(max[j],a[j]); }
    });
    let span=max.map((v,i)=>v-min[i]);
    if((f.kind==='beam'||f.kind==='window'&&f.solid) && p.length===4) {
      const edge=p.map((a,i)=>dist(a,p[(i+1)%p.length]));
      const e0=[(edge[0]+edge[2])/2,(edge[1]+edge[3])/2];
      const perpendicular=Math.abs((p[0][0]-p[1][0])*(p[2][0]-p[1][0])+(p[0][1]-p[1][1])*(p[2][1]-p[1][1]));
      if(perpendicular<.02*edge[0]*edge[1] && Math.abs(edge[0]-edge[2])<.02*e0[0] &&
        Math.abs(edge[1]-edge[3])<.02*e0[1]) span=e0.sort((a,b)=>b-a);
    }
    let area=Math.abs(twice)/2e6;
    for(const points of f.holes||[]){
      const hole=geometry({kind:f.kind,solid:true,points});
      area-=hole.area;perimeter+=hole.perimeter;
    }
    return {area, perimeter, span, pos:f.anchor || midpoint(min,max)};
  }
  /** Floor area in m², columns and shafts taken out, to the centimetre squared that is shown everywhere. */
  const netArea = (points,holes) => points?.length>=3 ? Math.round(geometry({kind:'room',points,holes}).area*100)/100 : 0;
  const orient=(a,b,c)=>(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]);
  const overlap=(a,b,c,d)=>Math.max(Math.min(a,b),Math.min(c,d))<=Math.min(Math.max(a,b),Math.max(c,d));
  const intersects=(a,b,c,d)=>overlap(a[0],b[0],c[0],d[0]) && overlap(a[1],b[1],c[1],d[1]) &&
      orient(a,b,c)*orient(a,b,d)<=0 && orient(c,d,a)*orient(c,d,b)<=0;
  function inRing(point,p){
    let inside=false;
    for(let i=0,j=p.length-1;i<p.length;j=i++){
      if((p[i][1]>point[1])!==(p[j][1]>point[1]) &&
         point[0]<(p[j][0]-p[i][0])*(point[1]-p[i][1])/(p[j][1]-p[i][1])+p[i][0]) inside=!inside;
    }
    return inside;
  }
  const ringsIntersect=(a,b)=>a.some((p,i)=>b.some((q,j)=>intersects(p,a[(i+1)%a.length],q,b[(j+1)%b.length])));
  function validFeature(f){
    if(f.rawAi) return validPoints(f.kind,f.points,false,true);
    if(!validPoints(f.kind,f.points,f.solid===true)) return false;
    if(f.holes===undefined) return true;
    const holes=f.holes;
    if(!f.solid || !WALLS.has(f.kind) || !Array.isArray(holes) || holes.length>1000) return false;
    return holes.every((ring,i)=>validPoints(f.kind,ring,true) && inRing(ring[0],f.points) &&
      !ringsIntersect(f.points,ring) && holes.slice(0,i).every(other=>
        !inRing(ring[0],other) && !inRing(other[0],ring) && !ringsIntersect(ring,other)));
  }
  function validPoints(kind, p, solid=false, rawAi=false) {
    if(!Object.hasOwn(KINDS,kind) || !Array.isArray(p) || p.length>4000 || !p.every(pointOK)) return false;
    if(rawAi) return p.length>=2 && p.slice(1).every((b,i)=>dist(p[i],b)>=.05);
    if(solid && !SOLID_KINDS.has(kind)) return false;
    if(!CLOSED.has(kind) && !solid) return p.length>=2 && (p.length===2 || POLYLINE.has(kind)) &&
      p.slice(1).every((b,i)=>dist(p[i],b)>=.1);
    if(p.length<3 || geometry({kind,points:p,solid}).area<1e-6) return false;
    for(let i=0;i<p.length;i++){
      const a=p[i], b=p[(i+1)%p.length];
      if(dist(a,b)<.1-1e-7) return false;
      for(let j=i+2;j<p.length;j++){
        if(i===0 && j===p.length-1) continue;
        const c=p[j], d=p[(j+1)%p.length];
        if(intersects(a,b,c,d)) return false;
      }
    }
    return true;
  }

  function rectangle(a,b){return [a,[b[0],a[1]],b,[a[0],b[1]]];}

  function distanceToSegment(point,a,b){
    const dx=b[0]-a[0],dy=b[1]-a[1];
    const u=Math.max(0,Math.min(1,((point[0]-a[0])*dx+(point[1]-a[1])*dy)/(dx*dx+dy*dy||1)));
    const pos=[a[0]+u*dx,a[1]+u*dy];
    return {pos,distance:dist(pos,point)};
  }

  /** `points` with side i moved by `offset` mm (positive = outward): the sides next to it get longer or shorter; where
      they run on in the same direction a step is made instead. */
  function moveSide(points,i,offset){
    const n=points.length, a=points[i], b=points[(i+1)%n], prev=points[(i+n-1)%n], next=points[(i+2)%n];
    const len=dist(a,b);
    if(n<3 || len<.1) return null;
    const u=[(b[0]-a[0])/len,(b[1]-a[1])/len];
    let twice=0;
    points.forEach((p,k)=>{const q=points[(k+1)%n];twice+=(p[0]-a[0])*(q[1]-a[1])-(p[1]-a[1])*(q[0]-a[0]);});
    const out=twice>0?[u[1],-u[0]]:[-u[1],u[0]];
    const end=(p,from)=>{
      const l=dist(from,p), v=l>.1?[(p[0]-from[0])/l,(p[1]-from[1])/l]:out, along=v[0]*out[0]+v[1]*out[1];
      return Math.abs(along)>.2?{point:[p[0]+v[0]*offset/along,p[1]+v[1]*offset/along]}
        :{point:[p[0]+out[0]*offset,p[1]+out[1]*offset],step:true};
    };
    const start=end(a,prev), stop=end(b,next);
    const moved=[...(start.step?[a]:[]),start.point,stop.point,...(stop.step?[b]:[])].map(p=>p.map(v=>Math.round(v*10)/10));
    const rest=[];
    for(let k=2;k<n;k++) rest.push(points[(i+k)%n]);
    const ring=[...moved,...rest];
    return ring.filter((p,k)=>dist(p,ring[(k+1)%ring.length])>=.2);
  }
  /** The part of `points` inside a convex ring (one clip per edge; right for concave outlines as far as area goes). */
  function areaInside(points,convex){
    let twice=0;
    convex.forEach((p,k)=>{const q=convex[(k+1)%convex.length];twice+=p[0]*q[1]-q[0]*p[1];});
    let ring=points;
    for(let k=0;k<convex.length && ring.length;k++){
      const a=convex[k], b=convex[(k+1)%convex.length], side=p=>orient(a,b,p)*Math.sign(twice);
      const next=[];
      ring.forEach((p,i)=>{
        const q=ring[(i+1)%ring.length], sp=side(p), sq=side(q);
        if(sp>=0) next.push(p);
        if(sp>=0!==sq>=0){const t=sp/(sp-sq);next.push([p[0]+(q[0]-p[0])*t,p[1]+(q[1]-p[1])*t]);}
      });
      ring=next;
    }
    return ring.length<3?0:geometry({kind:'room',points:ring}).area;
  }
  /** Side i pulled by `offset` mm (positive = outward): the new outline, or, where a small corner is in the way, the strip
      that is cut off or added. Always with the exact area (m², holes not counted). */
  function pullSide(kind,points,i,offset){
    const moved=moveSide(points,i,offset);
    if(moved && validPoints(kind,moved)) return {points:moved,area:geometry({kind,points:moved}).area};
    const a=points[i], b=points[(i+1)%points.length], len=dist(a,b);
    if(len<.1) return null;
    let n=[(b[1]-a[1])/len,-(b[0]-a[0])/len];
    if(inRing([(a[0]+b[0])/2+n[0],(a[1]+b[1])/2+n[1]],points)) n=[-n[0],-n[1]];
    const far=p=>[Math.round((p[0]+n[0]*offset)*10)/10,Math.round((p[1]+n[1]*offset)*10)/10];
    const strip=[a,b,far(b),far(a)], own=areaInside(points,strip), whole=geometry({kind,points}).area;
    return {strip,add:offset>0,area:offset>0?whole+len*Math.abs(offset)/1e6-own:whole-own};
  }
  /** How far side i has to move for the outline to enclose `target` m²; null when that side alone cannot do it. */
  function sideForArea(kind,points,i,target){
    const area=d=>pullSide(kind,points,i,d)?.area ?? NaN;
    const start=geometry({kind,points}).area, dir=Math.sign(target-start);
    if(!(target>0) || !dir) return null;
    let lo=0, hi=dir*50;
    while(Math.abs(hi)<20000 && dir*(area(hi)-target)<0) hi*=2;
    if(!(dir*(area(hi)-target)>=0)) return null;
    for(let k=0;k<40;k++){const mid=(lo+hi)/2;if(dir*(area(mid)-target)<0) lo=mid;else hi=mid;}
    return Math.abs(area(hi)-target)<=.02?hi:null;
  }

  return {
    moveSide, pullSide, sideForArea, netArea,
    KINDS, SPACES, ZONES, WALLS, CLOSED, SOLID_KINDS, POLYLINE, closedFeature,
    dist, pointOK, midpoint, geometry, inRing, validFeature, validPoints, rectangle, distanceToSegment
  };
})();
