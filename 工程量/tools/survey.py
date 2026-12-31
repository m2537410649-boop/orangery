"""一次性：列出 DXF 每張圖的圖名位置、圖層統計（模型空間），幫助建 sheet map。"""
import os, sys, re, collections, time
import ezdxf
t0 = time.time(); doc = ezdxf.readfile(sys.argv[1]); ms = doc.modelspace()
print('read', round(time.time() - t0), 's; insunits', doc.header.get('$INSUNITS'))
C = collections.Counter(e.dxftype() for e in ms); print(C.most_common(12))
titles = []
for e in ms.query('TEXT MTEXT'):
    s = e.dxf.text if e.dxftype() == 'TEXT' else e.plain_text()
    if re.search(r'(图|圖)\s*-?\s*$', s.strip()) and len(s) < 30:
        p = e.dxf.insert; titles.append((round(p[1]), round(p[0]), s.strip(), e.dxf.layer, 0))
for t in sorted(titles): print(t)
ins = collections.Counter(e.dxf.name for e in ms.query('INSERT'))
print('inserts', len(ins), ins.most_common(30))
