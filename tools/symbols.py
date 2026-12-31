"""Strict complete-linework evidence from the existing furniture library.

Only WC evidence is consumed by room recognition. Ambiguous library categories abstain;
this does not classify furniture by size or copy room names from another drawing.
"""
import functools
import json
import math
from collections import defaultdict
from pathlib import Path
from shapely import affinity
from shapely.geometry import MultiLineString
import rules

ROOT = Path(__file__).resolve().parents[1]


def _rot(p, angle):
    c,s=math.cos(angle),math.sin(angle)
    return p[0]*c+p[1]*s,-p[0]*s+p[1]*c


def _paths(entities):
    out=[]
    for e in entities:
        out.extend([[a,b] for a,b in e.segs])
        for x,y,r,a,b in ([] if e.segs else e.arcs):
            da=(b-a)%(2*math.pi);n=max(2,math.ceil(r*da/rules.SYMBOL_CURVE_STEP))
            out.append([(x+r*math.cos(a+da*k/n),y+r*math.sin(a+da*k/n)) for k in range(n+1)])
        for x,y,r in e.circles:
            n=max(12,math.ceil(2*math.pi*r/rules.SYMBOL_CURVE_STEP))
            out.append([(x+r*math.cos(2*math.pi*k/n),y+r*math.sin(2*math.pi*k/n)) for k in range(n+1)])
    return out


def _frames(entities, n=3):
    """directions (within +-45 deg) the straight lines of a symbol run along, the most line length first: a rotated symbol is
    compared in its own frame. The longest line alone is not enough (2026-11-14: a WC whose longest line is a sloped cistern
    side was not found once turned 30 deg)"""
    by=defaultdict(float)
    for e in entities:
        for a,b in e.segs:
            angle=math.atan2(b[1]-a[1],b[0]-a[0])%(math.pi/2)
            if angle>math.pi/4:angle-=math.pi/2
            by[round(math.degrees(angle))]+=math.dist(a,b)
    return [0.0]+[math.radians(d) for d,_ in sorted(by.items(),key=lambda kv:-kv[1])[:n] if d]


def _geometry(entities, angle=0):
    paths=_paths(entities)
    if not paths:return None
    P=[_rot(p,angle) for path in paths for p in path]
    x0,y0=min(p[0] for p in P),min(p[1] for p in P)
    x1,y1=max(p[0] for p in P),max(p[1] for p in P)
    cx,cy=(x0+x1)/2,(y0+y1)/2
    G=MultiLineString([[(q[0]-cx,q[1]-cy) for q in [_rot(p,angle) for p in path]] for path in paths])
    return G,x1-x0,y1-y0,_rot((cx,cy),-angle)


def _wc_size(w,h):
    L,S=max(w,h),min(w,h)
    return rules.TOILET_LONG[0]<=L<=rules.TOILET_LONG[1] and rules.TOILET_SHORT[0]<=S<=rules.TOILET_SHORT[1]


@functools.lru_cache(maxsize=1)
def _templates():
    out=[]
    for rel in ('素材库/常用/常用家具.json',):
        with (ROOT/rel).open(encoding='utf-8') as stream:items=json.load(stream)
        for v in items.values():
            typ=v.get('type')
            if v.get('view')!='plan' or v.get('conf',0)<.9 or typ in ('x','unknown','person','lights','door','curtain'):continue
            paths=[list(zip(q[0::2],q[1::2])) for q in v.get('o',[])+v.get('i',[]) if len(q)>=4]
            if len(paths)<2:continue
            G=MultiLineString(paths);a,b,c,d=G.bounds
            if not _wc_size(c-a,d-b):continue
            G=affinity.translate(G,-(a+c)/2,-(b+d)/2)
            # Other categories in the same size range are negative controls, not ignored candidates.
            for mirror in (1,-1):
                for turn in (0,90,180,270):
                    g=affinity.rotate(affinity.scale(G,xfact=mirror,yfact=1,origin=(0,0)),turn,origin=(0,0))
                    a,b,c,d=g.bounds;out.append((c-a,d-b,typ,rel+':'+v['id'],g))
    return tuple(out)


def wc_match(entities, templates=None):
    attempts=[_geometry(entities, angle) for angle in _frames(entities)]
    absolute,relative=rules.SYMBOL_SIZE_TOL;hits=[]
    pool=_templates() if templates is None else templates
    for parsed in attempts:
        if parsed is None:continue
        G,w,h,centre=parsed
        if not _wc_size(w,h):continue
        candidates=[t for t in pool if abs(t[0]-w)<=max(absolute,relative*w)
                    and abs(t[1]-h)<=max(absolute,relative*h)]
        hits.extend((G.hausdorff_distance(t[4]),t,centre) for t in candidates)
    hits=[(distance,t,centre) for distance,t,centre in hits if distance<=rules.SYMBOL_MATCH_MM]
    if {t[2] for distance,t,centre in hits}!={'toilet'}:return None
    distance,t,centre=min(hits,key=lambda v:v[0])
    return dict(centre=list(centre),source=t[3],match_mm=round(distance,3))


def wc_evidence(entities,win):
    by=defaultdict(list)
    for e in entities:
        if (e.inst>=0 and e.pts and (win is None or (win[0]<=e.pts[0][0]<=win[2] and win[1]<=e.pts[0][1]<=win[3]))
                and not e.text and e.typ not in ('INSERT','DIMENSION','HATCH')):by[e.inst].append(e)
    out=[]
    for es in by.values():
        match=wc_match(es)
        if match:out.append(match)
    return out
