"""Find room for the texts of a sheet: every text knows what else is drawn there before it is put down.

The generators write their own sheet content without seeing each other, so a room name, a level mark and a lamp number
used to land on the same spot. `Board` holds one sheet as a grid of "how bad is ink here"; `Label` is one text (or a
stack of them) with the places it may go; `Board.settle` gives each the cheapest place, most constrained first, then
goes round again now that the others are known.
"""
import math

import numpy as np
from PIL import Image, ImageDraw

RES = 20                    # mm per cell
GAP = 40                    # clear space kept around a text
TEXT = 60.0                 # one cell of another text under a text: never worth it


class Label:
    """boxes: [(x0, y0, x1, y1)] around the label's own origin; home: where it would like to be.
    spots: candidate origins (n, 2); inside: a room mask the boxes should stay in; put(x, y): called with the choice."""

    def __init__(self, boxes, home, spots, put, *, inside=None, pull=0.02, rank=5, extra=None, gap=GAP, lead=None, texts=()):
        self.boxes = [tuple(map(float, b)) for b in boxes]
        self.home, self.spots, self.put = home, np.asarray(spots, float).reshape(-1, 2), put
        self.inside, self.pull, self.rank, self.extra = inside, pull, rank, extra
        self.gap = gap                                        # clear space around it (a number stands close to its own line)
        self.lead = lead or (lambda at: None)                 # its leader line, when it stands far enough away to need one
        self.texts = texts                                    # the entities it carries
        self.shapes = [self]                                  # and the same text in other shapes, each a Label with its own spots
        self.shape, self.at, self.cost = self, None, 0.0

    def rects(self, at):
        g = max(self.gap, GAP/2)
        return [(at[0]+b[0]-g, at[1]+b[1]-g, at[0]+b[2]+g, at[1]+b[3]+g) for b in self.shape.boxes]


class Board:
    def __init__(self, win):
        self.x0, self.y0 = win[0], win[1]
        self.w, self.h = int((win[2]-win[0])/RES)+2, int((win[3]-win[1])/RES)+2
        self.ink = np.zeros((self.h, self.w), np.float32)
        self.fixed = []                                       # rectangles of texts that stay where they are
        self._sum = None

    def cells(self, pts):
        return [((x-self.x0)/RES, (y-self.y0)/RES) for x, y in pts]

    def mask(self, polys, width=0):
        """1 inside the polygons (width 0) or along the open lines (width in cells)."""
        im = Image.new('L', (self.w, self.h))
        d = ImageDraw.Draw(im)
        for pts in polys:
            c = self.cells(pts)
            if len(c) < 2:
                continue
            if width:
                d.line(c, fill=1, width=width)
            elif len(c) > 2:
                d.polygon(c, fill=1)
        return np.asarray(im, np.float32)

    def lines(self, polys, weight):
        if polys:
            np.maximum(self.ink, self.mask(polys, 1)*weight, out=self.ink)
            self._sum = None

    def areas(self, polys, weight):
        if polys:
            self.ink += self.mask(polys)*weight
            self._sum = None

    @staticmethod
    def table(grid):
        out = np.zeros((grid.shape[0]+1, grid.shape[1]+1), np.float64)
        out[1:, 1:] = grid.cumsum(0, dtype=np.float64).cumsum(1)
        return out

    def _window(self, table, x0, y0, x1, y1):
        i0 = np.clip(((x0-self.x0)/RES).astype(int), 0, self.w)
        i1 = np.clip(np.ceil((x1-self.x0)/RES).astype(int), 0, self.w)
        j0 = np.clip(((y0-self.y0)/RES).astype(int), 0, self.h)
        j1 = np.clip(np.ceil((y1-self.y0)/RES).astype(int), 0, self.h)
        return table[j1, i1]-table[j0, i1]-table[j1, i0]+table[j0, i0]

    def costs(self, label, others):
        """Cost of every candidate of one label, the other texts being where they are now."""
        if self._sum is None:
            self._sum = self.table(self.ink)
        xs, ys = label.spots[:, 0], label.spots[:, 1]
        total = label.pull*np.hypot(xs-label.home[0], ys-label.home[1])
        if label.extra is not None:
            total = total+label.extra
        for b in label.boxes:
            x0, y0, x1, y1 = xs+b[0]-label.gap, ys+b[1]-label.gap, xs+b[2]+label.gap, ys+b[3]+label.gap
            total = total+self._window(self._sum, x0, y0, x1, y1)
            if label.inside is not None:                      # cells of the box that leave the room
                total = total+1.5*np.maximum(0, (x1-x0)*(y1-y0)/RES**2-self._window(label.inside, x0, y0, x1, y1))
            for o in others:
                wide = np.minimum(x1, o[2])-np.maximum(x0, o[0])
                high = np.minimum(y1, o[3])-np.maximum(y0, o[1])
                total = total+np.where((wide > 0) & (high > 0), 200+TEXT*wide*high/RES**2, 0)
        return total

    @staticmethod
    def _best(label, costs, others, most=80):
        """The cheapest candidate, counting leader lines that run through a text or through each other."""
        rects = [r for o in others for r in o.rects(o.at)]
        leads = [s for o in others if (s := o.lead(o.at))]
        if not leads and label.lead(label.spots[0]) is None and label.lead(label.spots[-1]) is None:
            k = int(np.argmin(costs))
            return float(costs[k]), k
        best = None
        for k in np.argsort(costs)[:most]:
            at = (float(label.spots[k, 0]), float(label.spots[k, 1]))
            own = label.lead(at)
            total = float(costs[k])+150*sum(crosses(s, r) for s in leads for r in label.rects(at))
            if own:
                total += 150*sum(crosses(own, r) for r in rects)+80*sum(cross(own, s) for s in leads)
            if best is None or total < best[0]:
                best = (total, int(k))
        return best

    def settle(self, labels, rounds=4, clear=None):
        """`clear(shape, spots)` -> which spots are allowed at all: asked again for the labels that ended up on one that is not."""
        order = sorted((l for l in labels if len(l.spots)), key=lambda l: (l.rank, len(l.spots)))
        self._arrange(order, rounds)
        stuck = [l for l in order if clear and not clear(l.shape, np.array([l.at]))[0]]
        for l in stuck:
            for s in l.shapes:
                if len(s.spots) and (ok := clear(s, s.spots)).any():
                    s.spots, s.extra = s.spots[ok], s.extra if s.extra is None else np.asarray(s.extra)[ok]
        if stuck:
            self._arrange(order, rounds)
        for l in order:
            l.shape.put(*l.at)
        return order

    def _arrange(self, order, rounds):
        for turn in range(rounds):
            moved = False
            for l in order:
                others = self.fixed+[r for o in order if o is not l and o.at is not None for r in o.rects(o.at)]
                placed = [o for o in order if o is not l and o.at is not None]
                cost, k, shape = min(((*self._best(s, self.costs(s, others), placed), s) for s in l.shapes if len(s.spots)), key=lambda t: t[0])
                at = (float(shape.spots[k, 0]), float(shape.spots[k, 1]))
                moved |= at != l.at or shape is not l.shape
                l.at, l.cost, l.shape = at, cost, shape
            if not moved:
                break


def crosses(seg, rect):
    """A line passes over a rectangle."""
    (x0, y0), (x1, y1) = seg
    lo, hi = 0.0, 1.0
    for p, d, a, b in ((x0, x1-x0, rect[0], rect[2]), (y0, y1-y0, rect[1], rect[3])):
        if abs(d) < 1e-9:
            if not a < p < b:
                return False
            continue
        t0, t1 = sorted(((a-p)/d, (b-p)/d))
        lo, hi = max(lo, t0), min(hi, t1)
    return hi-lo > 1e-6


def cross(s, t):
    side = lambda a, b, c: (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    return side(*s, t[0])*side(*s, t[1]) < 0 and side(*t, s[0])*side(*t, s[1]) < 0


def over(bounds, step=100):
    """A grid of candidates over a rectangle."""
    x0, y0, x1, y1 = bounds
    nx, ny = max(1, int((x1-x0)/step)), max(1, int((y1-y0)/step))
    gx, gy = np.meshgrid(np.linspace(x0, x1, nx+1), np.linspace(y0, y1, ny+1))
    return np.stack([gx.ravel(), gy.ravel()], 1)


def around(p, reach, step=40):
    return over((p[0]-reach, p[1]-reach, p[0]+reach, p[1]+reach), step)


def beside(anchor, box, spots):
    """How far the box (at each candidate) stays from its symbol: 0 when it touches it."""
    dx = np.maximum(np.maximum(spots[:, 0]+box[0]-anchor[0], anchor[0]-spots[:, 0]-box[2]), 0)
    dy = np.maximum(np.maximum(spots[:, 1]+box[1]-anchor[1], anchor[1]-spots[:, 1]-box[3]), 0)
    return np.hypot(dx, dy)


def nearest_on(box, p):
    """The point of a rectangle nearest to p (where a leader line starts)."""
    return min(max(p[0], box[0]), box[2]), min(max(p[1], box[1]), box[3])


def distance(box, p):
    return math.dist(nearest_on(box, p), p)
