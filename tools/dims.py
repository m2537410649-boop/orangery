"""Dimensions that can be read: one style for the whole set, numbers of narrow segments moved clear of their neighbours."""
import math
from collections import defaultdict

STYLE = '施工标注'
TEXT_H, GAP = 150, 45
DIGIT = 0.72                # width of a digit per text height, as measured in AutoCAD


def style(doc):
    """The set's own dimension style: 1:50 on A3, number above the line, short slanted ticks."""
    if STYLE not in doc.dimstyles:
        s = doc.dimstyles.new(STYLE)
        for name, value in dict(dimtxt=TEXT_H, dimgap=GAP, dimtad=1, dimtih=0, dimtoh=0, dimtix=1, dimtofl=1, dimtsz=45, dimasz=45, dimexo=60,
                                dimexe=60, dimdec=0, dimrnd=1, dimzin=8, dimscale=1, dimlfac=1, dimtmove=2,
                                dimclrd=8, dimclre=8, dimclrt=7, dimlwd=13, dimlwe=13).items():
            s.dxf.set(name, value)
        s.dxf.dimtxsty = 'HZ' if 'HZ' in doc.styles else 'Standard'
    return STYLE


def number(d):
    a = 0 if d['h'] else 1
    return str(round(abs(d['p1'][a]-d['p0'][a])))


def _spots(chain):
    """Where the numbers of one chain go: (along, tier) per segment; tier 0 = the usual row, 1, 2 … = rows further from the outer line."""
    out, used = [], defaultdict(lambda: -1e18)            # tier -> where the last number on it ends
    ends = [min(chain[0]['span']), max(chain[-1]['span'])]
    for i, d in enumerate(chain):
        lo, hi = d['span']
        w = len(number(d))*DIGIT*TEXT_H
        mid = (lo+hi)/2
        if hi-lo >= w+2*GAP:
            used[0] = max(used[0], mid+w/2)
            out.append((mid, 0))
            continue
        if i == len(chain)-1 and hi == ends[1] and hi+GAP > used[0]+GAP:         # the last one may stand outside its chain
            out.append((hi+GAP+60+w/2, 0))
            continue
        if i == 0 and lo == ends[0]:
            out.append((lo-GAP-60-w/2, 0))
            continue
        tier = next((t for t in range(1, 6) if used[t]+GAP <= mid-w/2), 6)
        used[tier] = mid+w/2
        out.append((mid, tier))
    return out


def lay(rows):
    """rows: [{p0, p1, loc, h}] -> the same with 'text' = place of the number, None where the style puts it right."""
    lines = defaultdict(list)
    for d in rows:
        a = 0 if d['h'] else 1
        d['span'] = tuple(sorted((d['p0'][a], d['p1'][a])))
        d['text'] = None
        lines[(d['h'], round(d['loc'][1-a]))].append(d)
    for (h, at), group in lines.items():
        group.sort(key=lambda d: d['span'])
        chain = []
        for d in group+[None]:
            if d is not None and (not chain or abs(d['span'][0]-chain[-1]['span'][1]) < 2):
                chain.append(d)
                continue
            _place(chain, h, at)
            chain = [d]
    return rows


def _place(chain, h, at):
    a = 1 if h else 0
    up = 1 if h else -1                                       # "above the line" of a vertical dimension is its left
    side = sum(d['p0'][a]+d['p1'][a] for d in chain)/(2*len(chain))-at
    toward = up if abs(side) < 1 else math.copysign(1, side)  # step towards the measured points, away from the outer line
    rise, row = GAP+TEXT_H/2, TEXT_H+GAP
    first = rise+row if toward == up else abs(side)+rise if 1 < abs(side) <= 350 else rise      # clear of short extension lines
    for d, (along, tier) in zip(chain, _spots(chain)):
        if tier == 0 and abs(along-sum(d['span'])/2) < 1:
            continue
        off = toward*(first+(tier-1)*row) if tier else up*rise
        d['text'] = (along, at+off) if h else (at+off, along)


def line(d):
    """The dimension line itself."""
    return [(d['p0'][0], d['loc'][1]), (d['p1'][0], d['loc'][1])] if d['h'] else [(d['loc'][0], d['p0'][1]), (d['loc'][0], d['p1'][1])]


def draw(ms, d, layer='A-DIMENSION'):
    a, b = sorted((d['p0'], d['p1']), key=lambda p: p[0 if d['h'] else 1])          # one direction: the number always stands on the same side
    dim = ms.add_linear_dim(base=d['loc'], p1=a, p2=b, angle=0 if d['h'] else 90, dimstyle=style(ms.doc),
                            location=d.get('text'), dxfattribs={'layer': d.get('layer', layer)})
    if d.get('text'):
        dim.dimension.dxf.dimtype |= 128                                          # a number placed by hand stays there in AutoCAD
    dim.render()
    return dim.dimension


def add(ms, rows, layer='A-DIMENSION'):
    # two pieces side by side of one depth share a corner: the same distance is written once
    spot = lambda d: tuple(sorted((round(x), round(y)) for x, y in (d['p0'], d['p1'])))
    rows = list({spot(d): d for d in reversed(rows)}.values())[::-1]
    for d in lay(rows):
        draw(ms, d, layer)
    return len(rows)
