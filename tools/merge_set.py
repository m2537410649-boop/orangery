"""stage1 + generator previews -> 测试的图纸_整套.dxf (previews are already at their sheet's coordinates).
.venv/bin/python tools/merge_set.py <make_set 的輸出資料夾>"""
import os, sys
import ezdxf
from ezdxf.addons import Importer

import marks
from sheets import DRAFT_SHEET_PITCH as D
SKIP = {'0', 'furn_grey', '插座图家具'}          # base lines the previews redraw for checking
# preview, layers kept (None = all but SKIP), extra copies at +dx
PARTS = [('g_survey', {'標高', 'A-DIMENSION'}, ()),   # A-DIMENSION: the survey dims (were dropped, 112 2026-10-20)
         ('g_fd', None, ()), ('g_cd', None, ()), ('g_l', None, (D,)),
         ('g_s', None, ()), ('g_k', None, ()), ('g_f', None, ())]


def bring(imp, es, ms):
    """import one by one: the importer drops what a text says about its symbol"""
    for e in es:
        before = len(ms)
        imp.import_entity(e)
        if len(ms) > before: marks.carry(e, ms[-1])


def main():
    out = sys.argv[1]
    doc = ezdxf.readfile(os.path.join(out, 'stage1.dxf')); ms = doc.modelspace()
    if '標高' not in doc.layers: doc.layers.add('標高', color=3)      # the survey preview has no layer table entry
    measured = {}
    for name, keep, extra in PARTS:
        src = ezdxf.readfile(os.path.join(out, name + '.dxf'))
        es = [e for e in src.modelspace() if e.dxf.layer not in SKIP and (keep is None or e.dxf.layer in keep)]
        dims = [e for e in es if e.dxftype() == 'DIMENSION']; es = [e for e in es if e.dxftype() != 'DIMENSION']
        imp = Importer(src, doc); imp.import_table('layers'); bring(imp, es, ms); imp.finalize()
        measured[name] = [dict(p0=tuple(e.dxf.defpoint2)[:2], p1=tuple(e.dxf.defpoint3)[:2], loc=tuple(e.dxf.defpoint)[:2],
                               h=round(e.dxf.get('angle', 0)) % 180 == 0) for e in dims]      # rebuilt below in the set's own style
        for dx in extra:                      # lights also go on the switch sheet (not their dims)
            more = [e for e in es if e.dxf.layer not in ('文字标注层', '图例')]   # not their notes and legend; the group numbers yes: the switch table names them
            for e in more: e.translate(dx, 0, 0)
            imp = Importer(src, doc); bring(imp, more, ms); imp.finalize()
        print(name, len(es), 'dims', len(dims))
    import dims as lay, fonts; fonts.style(doc)
    for rows in measured.values(): lay.add(ms, rows)
    path = os.path.join(out, '整套.dxf'); doc.saveas(path)
    d2 = ezdxf.readfile(path); a = d2.audit()
    print('->', path, len(d2.modelspace()), 'audit errors', len(a.errors), 'fixes', len(a.fixes))


if __name__ == '__main__':
    main()
