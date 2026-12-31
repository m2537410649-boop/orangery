"""Beam footprints and door/window openings with source and height provenance."""
import math, re
from shapes import polygon
from .takeoff_water import _dseg


def read(D, R, C=None, cfg=None):
    cfg=cfg or {}
    drop_confirmed=cfg.get('beam_height_reference')=='slab_drop'
    beams, openings, notes = [], [], []
    for role in ('survey','build','plan'):
        if role not in R.S: continue
        E=D.in_win(R.S[role]['win']);T=lambda p:R.to_base(role,p)
        lines=[]
        for e in E:
            if e.layer not in ('0','墙体','梁','梁线','结构梁'):continue
            for a,b in e.segs:
                if math.dist(a,b)<500:continue
                a,b=T(a),T(b)
                if abs(a[0]-b[0])<1:lines.append((0,a[0],min(a[1],b[1]),max(a[1],b[1]),e.layer))
                elif abs(a[1]-b[1])<1:lines.append((1,a[1],min(a[0],b[0]),max(a[0],b[0]),e.layer))
        for e in E:
            m=re.fullmatch(r'H\s*[:：]\s*(\d{3})',e.text or '',re.I)
            if not m or not 200<=int(m.group(1))<=900:continue
            p=T(e.pts[0]);candidates=[]
            for i,(axis,c,lo,hi,ly) in enumerate(lines):
                for j,d,a,b,other in lines[:i]:
                    if axis!=j or not 80<=abs(c-d)<=600:continue
                    start,end=max(lo,a),min(hi,b)
                    if end-start<500 or not start-100<=p[1-axis]<=end+100:continue
                    low,high=sorted((c,d));outside=max(low-p[axis],p[axis]-high,0)
                    if outside>120:continue
                    score=outside*10+abs(p[axis]-(low+high)/2)+(0 if ly==other=='0' else 120)
                    xy=[(low,start),(high,start),(high,end),(low,end)] if axis==0 else [(start,low),(end,low),(end,high),(start,high)]
                    candidates.append((score,xy))
            if not candidates:
                from shapely.geometry import Point
                if any(b['depth']==int(m.group(1)) and polygon(b['poly']).distance(Point(p))<500 for b in beams):continue
                notes.append(f'{role} {e.text}：有高度注记，未可靠找到成对梁边，保留待核');continue
            _,poly=min(candidates,key=lambda q:q[0]);shape=polygon(poly)
            if any(shape.intersection(polygon(b['poly'])).area/min(shape.area,polygon(b['poly']).area)>.85 for b in beams):continue
            slab=2870
            slab_confirmed=False
            slab_source='原顶参考标高 2870 外推到梁位，局部板底待核'
            if C:
                _,_,z,_=C.at(p)
                if z:slab=z;slab_source=f'所在分区原顶参考标高 {slab}，板底基准待核'
                from shapely.geometry import Point
                local=[r for r in C.rooms if polygon(r['poly']).covers(Point(p))]
                if local and not local[0].get('slab_assumed',True):
                    slab_confirmed=True;slab_source=local[0]['name']+' 原顶图纸标高'
            if cfg.get('slab_level') is not None:
                slab=cfg['slab_level'];slab_confirmed=bool(cfg.get('slab_confirmed'))
                slab_source=cfg.get('slab_source','项目设置的板底标高')
            bottom=slab-int(m.group(1)) if drop_confirmed else None
            note=(f'用户确认 H 为板底以下下挂高度；板底参考 {slab} − 下挂 {int(m.group(1))} = 梁底 {bottom} mm；'+slab_source) if drop_confirmed else 'H 注记口径未确认；竖向位置仅为示意'
            beams.append({'id':f'B{len(beams)+1}','poly':poly,'depth':int(m.group(1)),
                          'top':slab,'bottom':bottom,'preview_bottom':slab-int(m.group(1)),
                          'source':R.S[role]['title']+' '+e.text,'height_confirmed':drop_confirmed and slab_confirmed,
                          'drop_reference_confirmed':drop_confirmed,'slab_confirmed':slab_confirmed,'slab_source':slab_source,
                          'note':note})
    role='plan' if 'plan' in R.S else R.poly_from
    E=D.in_win(R.S[role]['win']);T=lambda p:R.to_base(role,p)
    window_specs=[]
    for e in E:
        t=e.text or ''
        h=re.search(r'H\s*[:：]\s*(\d+)',t,re.I);w=re.search(r'(?<![A-Za-z])W\s*[:：]\s*(\d+)',t,re.I)
        sill=re.search(r'LD\s*[:：]\s*(\d+)',t,re.I)
        if h and w:window_specs.append((T(e.pts[0]),int(w.group(1)),int(h.group(1)),int(sill.group(1)) if sill else None))
    dx,dy=R.shift(R.poly_from)
    doorlines=[(T(a),T(b)) for e in E if re.search('门窗|門窗|door',e.layer,re.I) for a,b in e.segs]
    for o in R.walls_sheet.get('openings',[]):
        a,b=[(o[k][0]+dx,o[k][1]+dy) for k in ('a','b')];width=math.dist(a,b);mid=((a[0]+b[0])/2,(a[1]+b[1])/2)
        if any(math.dist(mid,q['mid'])<80 and abs(width-q['width'])<80 for q in openings):continue
        known=[s for s in window_specs if abs(s[1]-width)<max(30,s[1]*.04) and _dseg(s[0],(a,b))<1700]
        spec=min(known,key=lambda s:_dseg(s[0],(a,b))) if known else None
        evidence=any(_dseg(mid,s)<200 and math.dist(*s)>width*.45 for s in doorlines)
        kind='window' if spec else 'door' if evidence and 500<=width<=2400 else 'opening'
        nearby=[r['name'] for r in R.rooms if polygon(r['poly']).distance(__import__('shapely').geometry.Point(mid))<280]
        openings.append({'id':f'O{len(openings)+1}','a':a,'b':b,'mid':mid,'width':round(width),
                         'kind':kind,'height':spec[2] if spec else None,'sill':spec[3] if spec else None,
                         'rooms':nearby,'source':'门窗线与墙端开口候选；类型/净高待核' if not spec else '窗 H/W/LD 注记匹配',
                         'height_confirmed':bool(spec and spec[3] is not None)})
    notes.append(f'梁轮廓 {len(beams)} 处；'+('H 已按用户确认的板底以下下挂高度计算；外推板底的梁位仍单独标注' if drop_confirmed else 'H 注记口径待确认，梁竖向位置仅为示意'))
    return {'beams':beams,'openings':openings,'notes':notes}


def check(model, pipes, step=50):
    """Clip pipe segments against beam volumes, including vertical drops.

    z may be a scalar or (start_z,end_z), all coordinates in mm. The expanded
    box includes pipe radius; nominal slab bases remain conditional results.
    """
    from .ceiling import PIPE_R
    out=[]
    for kind,a,b,z in pipes:
        z0,z1=z if isinstance(z,(tuple,list)) else (z,z)
        A=(a[0],a[1],z0);B=(b[0],b[1],z1)
        for beam in model['beams']:
            x0,y0,x1,y1=polygon(beam['poly']).bounds
            bounds=[(x0-PIPE_R,x1+PIPE_R),(y0-PIPE_R,y1+PIPE_R)]
            calculated=beam.get('drop_reference_confirmed',False) and beam.get('bottom') is not None
            if calculated:bounds.append((beam['bottom']-PIPE_R,beam['top']+PIPE_R))
            enter,leave=0.,1.
            for axis,(lo,hi) in enumerate(bounds):
                delta=B[axis]-A[axis]
                if abs(delta)<1e-9:
                    if not lo<=A[axis]<=hi:enter,leave=1.,0.;break
                else:
                    t,u=sorted(((lo-A[axis])/delta,(hi-A[axis])/delta));enter=max(enter,t);leave=min(leave,u)
                    if enter>leave:break
            if enter>leave:continue
            aa=tuple(A[k]+(B[k]-A[k])*enter for k in range(3));bb=tuple(A[k]+(B[k]-A[k])*leave for k in range(3))
            length=math.dist(aa,bb)
            if length<1:continue
            problem='碰梁' if beam['height_confirmed'] else '碰梁（板底待核）' if calculated else '梁位待核'
            out.append({'type':problem,'kind':kind,'room':beam['id'],'a':aa[:2],'b':bb[:2],
                        'len':length,'z':aa[2],'z1':bb[2],
                        'detail':beam['source']+'；'+beam['note']+f'；管段标高 {min(z0,z1):.0f}–{max(z0,z1):.0f} mm'})
    return out


def network_pipes(N, outs):
    """The same horizontal, transition and outlet segments emitted by scene.build."""
    import rules
    from . import scene
    pipes=[]
    for kind in ('cold','hot'):
        for zone in ('top','low'):
            pipes += [(kind,a,b,scene._z(kind,zone)) for a,b in N['zones'][kind][zone]]
    pipes += [(k,p,p,(scene._z(k,'top'),scene.FLOOR_Z)) for k,p in N['trans']]
    for o in outs:
        top=scene.FLOOR_Z if o['floor'] else scene._z(o['kind'],'top')
        bottom=rules.SOURCE_H[o['kind']] if o['source'] else o['H']
        pipes.append((o['kind'],o['pt'],o['pt'],(top,bottom)))
    return pipes
