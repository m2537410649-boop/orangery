"""Build a drawing job for lisp/cadauto.lsp without fighting encodings.

AutoCAD on this Mac reads .lsp files in the system code page (Big5/cp950), so Chinese typed
straight into a .lsp file comes out as garbage. Job.save() writes every non-ASCII character as
\\U+XXXX inside LISP strings, which AutoCAD turns back into the right character -- for TEXT
content, layer names and ssget filters alike.

    from job import Job
    j = Job('ceiling_s9')
    L = j.layer('天花吊顶', 155)          # creates the layer if missing, returns its name
    j.rc(L, 0, 0, 1000, 1000)
    j.tx(L, '客 厅', 500, 500, 250)
    j.save()                               # -> lisp/jobs/ceiling_s9.lsp
    # in AutoCAD:  (ca-job "ceiling_s9")    result line appears in out/log.txt
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def q(s):
    """LISP string literal; non-ASCII -> \\U+XXXX, quotes/backslashes escaped."""
    out = []
    for c in s:
        if c == '"':
            out.append('\\"')
        elif c == '\\':
            out.append('\\\\')
        elif ord(c) < 128:
            out.append(c)
        else:
            out.append('\\\\U+%04X' % ord(c))
    return '"' + ''.join(out) + '"'


def n(v):
    return f'{v:.1f}' if isinstance(v, float) else str(v)


_SHEET_FNS = [
    '(defun ca-inb (p x0 y0 x1 y1) (and p (<= x0 (car p) x1) (<= y0 (cadr p) y1)))',
    '(defun ca-rp (d) (if (= (cdr (assoc 0 d)) "HATCH") (cdr (assoc 10 (cdr (member (assoc 10 d) d)))) (ca-refp d)))',
    # copy every model-space object whose reference point is inside the window, plus the frame block
    # inserted at x = fx (its geometry is far from its insertion point, so a window misses it); returns the copies
    '(defun ca-cpsheet (x0 y0 x1 y1 fb fx dx dy / ss i e d sel mk new) (setq ss (ssget "X" (quote ((410 . "Model")))) i 0 sel (ssadd)) '
    '(while (< i (sslength ss)) (setq e (ssname ss i) d (entget e)) '
    '(if (or (ca-inb (ca-rp d) x0 y0 x1 y1) (and fb (= (cdr (assoc 0 d)) "INSERT") (= (cdr (assoc 2 d)) fb) (equal (cadr (assoc 10 d)) fx 5.0))) (ssadd e sel)) (setq i (1+ i))) '
    '(setq mk (entlast)) (command "_.copy" sel "" (list 0 0) (list dx dy)) (setq new (ssadd) e (entnext mk)) (while e (ssadd e new) (setq e (entnext e))) new)',
    '(defun ca-retitle (ss old new / i e d) (setq i 0) (while (< i (sslength ss)) (setq e (ssname ss i) d (entget e)) '
    '(if (and (= (cdr (assoc 0 d)) "TEXT") (= (cdr (assoc 1 d)) old)) (entmod (subst (cons 1 new) (assoc 1 d) d))) (setq i (1+ i))))',
]


class Job:
    def __init__(self, name):
        self.name, self.lines, self._sheet = name, [], False

    def copy_sheet(self, win, dx, dy=0, frame=None, var='new', title=None):
        """Copy one sheet: objects whose reference point lies in win=(x0, y0, x1, y1), plus the frame
        block frame=(block name, insertion x). The copies go into LISP variable `var`.
        title=(old, new) renames the copied sheet title text (exact match)."""
        if not self._sheet:
            self.lines += _SHEET_FNS; self._sheet = True
        fb, fx = (q(frame[0]), n(float(frame[1]))) if frame else ('nil', 'nil')
        self.raw(f'(setq {var} (ca-cpsheet {" ".join(n(float(v)) for v in win)} {fb} {fx} {n(float(dx))} {n(float(dy))}))')
        if title: self.raw(f'(ca-retitle {var} {q(title[0])} {q(title[1])})')
        return var

    def raw(self, s):
        """Any LISP expression (ASCII only; use q() for strings)."""
        self.lines.append(s)

    def layer(self, name, color=7, ltype='Continuous'):
        self.raw(f'(ca-lay {q(name)} {color} {q(ltype)})')
        return name

    def _call(self, fn, ly, *args):
        self.raw(f'({fn} {q(ly)} ' + ' '.join(n(a) for a in args) + ')')

    def ln(self, ly, x0, y0, x1, y1): self._call('ca-ln', ly, x0, y0, x1, y1)
    def rc(self, ly, x0, y0, x1, y1): self._call('ca-rc', ly, x0, y0, x1, y1)
    def ci(self, ly, x, y, r): self._call('ca-ci', ly, x, y, r)
    def ar(self, ly, x, y, r, d0, d1): self._call('ca-ar', ly, x, y, r, d0, d1)
    def door(self, ly, hx, hy, w, ac, ao): self._call('ca-door', ly, hx, hy, w, ac, ao)
    def ward(self, ly, x0, y0, x1, y1): self._call('ca-ward', ly, x0, y0, x1, y1)

    def pl(self, ly, pts, closed=False):
        p = ' '.join(f'(list {n(x)} {n(y)})' for x, y in pts)
        self.raw(f'(ca-pl {q(ly)} (list {p}) {"T" if closed else "nil"})')

    def cab(self, ly, x0, y0, x1, y1, kind='L'):
        self.raw(f'(ca-cab {q(ly)} {n(x0)} {n(y0)} {n(x1)} {n(y1)} {q(kind)})')

    def tx(self, ly, s, x, y, h=200, rot=0):          # rot in degrees (ca-txr)
        if rot: self.raw(f'(ca-txr {q(ly)} {q(s)} {n(x)} {n(y)} {n(h)} {rot * 3.141592653589793 / 180:.6f})')
        else: self.raw(f'(ca-tx {q(ly)} {q(s)} {n(x)} {n(y)} {n(h)})')

    def txl(self, ly, s, x, y, h=200):
        self.raw(f'(ca-txl {q(ly)} {q(s)} {n(x)} {n(y)} {n(h)})')

    def lead(self, ly, x0, y0, x1, y1, s, h=150):
        self.raw(f'(ca-lead {q(ly)} {n(x0)} {n(y0)} {n(x1)} {n(y1)} {q(s)} {n(h)})')

    def ins(self, src, ly, x, y, rot=0):
        self.raw(f'(ca-ins {q(src)} {q(ly)} {n(x)} {n(y)} {n(rot)})')

    def erase_layers(self, *layers):
        """Erase everything on these layers (ssget wildcards allowed)."""
        f = ','.join(layers)
        self.raw(f'(if (setq ss (ssget "X" (list (cons 8 {q(f)})))) (command "_.erase" ss ""))')

    def save(self, result=None):
        """result: plain text, or a LISP expression starting with ( whose value is logged."""
        body = '\n  '.join(self.lines)
        ret = result if (result and result.startswith('(')) else (q(result) if result else 'nil')
        src = f';; generated by tools/job.py\n(defun ca-run (/ ss)\n  {body}\n  {ret})\n'
        path = os.path.join(ROOT, 'lisp', 'jobs', self.name + '.lsp')
        open(path, 'w', encoding='ascii').write(src)
        return path
