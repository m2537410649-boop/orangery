"""一次性：列出每張圖的圖塊（含巢狀）名稱和數量。.venv/bin/python 工程量/tools/inserts.py x.dxf X0 STEP N [Y0 Y1]"""
import os, sys, collections
import ezdxf
from ezdxf.math import Matrix44
doc = ezdxf.readfile(sys.argv[1]); ms = doc.modelspace()
out = []
def walk(ins, m, depth, top):
    for e in ins.virtual_entities() if False else []: pass
def rec(entity, depth=0, top=None):
    if entity.dxftype() != 'INSERT': return
    p = entity.dxf.insert
    out.append((entity.dxf.name, p[0], p[1], entity.dxf.layer, depth, top))
    if depth > 4: return
    try:
        for v in entity.virtual_entities():
            if v.dxftype() == 'INSERT': rec(v, depth + 1, top or entity.dxf.name)
    except Exception as ex: pass
for e in ms.query('INSERT'): rec(e)
import json
titles = json.loads(sys.argv[2])
for t, (x0, y0, x1, y1) in titles.items():
    C = collections.Counter((n, ly) for n, x, y, ly, d, top in out if x0 <= x <= x1 and y0 <= y <= y1)
    print('==', t, sorted(C.items(), key=lambda kv: -kv[1])[:30])
