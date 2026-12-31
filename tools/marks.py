"""What a text belongs to, kept on the text itself so that it survives merging: its symbol, its window, its room."""
APP = 'ATLAS_MARK'


def tag(e, kind, at=(0, 0), normal=(0, 0), room=''):
    """kind: symbol (socket, switch, lamp, outlet) / window / finish / level. `at`: survey coordinates, whatever sheet it is on."""
    if APP not in e.doc.appids:
        e.doc.appids.add(APP)
    e.set_xdata(APP, [(1000, kind), (1000, room), (1040, float(at[0])), (1040, float(at[1])), (1040, float(normal[0])), (1040, float(normal[1]))])
    return e


def of(e):
    return [t.value for t in e.get_xdata(APP)] if e.has_xdata(APP) else None


def kind(e):
    return (of(e) or [''])[0]


def room(e):
    v = of(e)
    return v[1] if v else ''


def anchor(e):
    v = of(e)
    return (v[2], v[3]), (v[4], v[5])


def carry(source, target):
    """Copy the tag to an imported copy (the importer drops extended data)."""
    if source.has_xdata(APP):
        if APP not in target.doc.appids:
            target.doc.appids.add(APP)
        target.set_xdata(APP, source.get_xdata(APP))


WINDOW = 'ATLAS_WINDOW'


def note_window(e, height=None, sill=None):
    """The window sizes read from the source drawing, kept on the window outline."""
    if WINDOW not in e.doc.appids:
        e.doc.appids.add(WINDOW)
    e.set_xdata(WINDOW, [(1000, f'{key}={float(value):g}') for key, value in (('height', height), ('sill', sill)) if value])


def window(e):
    if not e.has_xdata(WINDOW):
        return {}
    return {k: float(v) for k, v in (t.value.split('=') for t in e.get_xdata(WINDOW))}
