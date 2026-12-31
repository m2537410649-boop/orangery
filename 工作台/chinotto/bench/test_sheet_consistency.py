"""A tiny independent drawing fixture. No browser, model or private inputs required."""
from copy import deepcopy
from io import BytesIO, StringIO
from pathlib import Path
import sys
from zipfile import ZipFile

import ezdxf

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'tools'))
from mep_sheets import validate, verify_zip

# Offsets here deliberately do not depend on the writer's constants.
RECORD = {'source_sha256': 'draft-A', 'win': [30000, 0, 40000, 10000]}
SPEC = {
    'terminals': [
        dict(id='EL-01', system='power', role='outlet', device_type='socket', p=[10, 20, 300]),
        dict(id='S1', system='lighting', role='outlet', device_type='switch', p=[50, 20, 1300]),
        dict(id='L1', system='lighting', role='outlet', device_type='downlight', p=[100, 20, 2400]),
        dict(id='W-IN', system='cold', role='source', p=[50, 30, 500]),
    ],
    'waterPipes': [dict(id='CW1', system='cold', points=[[50, 30], [50, 300], [170, 300]])],
}


def packaged(extra=False):
    doc = ezdxf.new('R2018')
    ms = doc.modelspace()
    ms.add_arc((210010, 20), 90, 0, 180, dxfattribs={'layer': '插座'})
    if extra:
        ms.add_arc((210010, 20), 90, 0, 180, dxfattribs={'layer': '插座'})
    ms.add_circle((180050, 20), 60, dxfattribs={'layer': '开关'})
    for x in (150100, 180100):
        ms.add_circle((x, 20), 60, dxfattribs={'layer': '灯具点位'})
    ms.add_circle((270050, 30), 55, dxfattribs={'layer': '冷水管'})
    ms.add_lwpolyline([(270050, 30), (270050, 300), (270170, 300)], dxfattribs={'layer': '冷水管'})
    text, data = StringIO(), BytesIO()
    doc.write(text)
    with ZipFile(data, 'w') as z:
        z.writestr('整套施工图.dxf', text.getvalue().encode())
    return data.getvalue()


def rejects(func, *args):
    try:
        func(*args)
    except ValueError:
        return
    raise AssertionError('inconsistent export accepted')


def main():
    packet = dict(schema='atlas-mep/1', layout='draft-A', spec=SPEC)
    assert validate(packet, RECORD, True) == SPEC
    rejects(validate, dict(packet, layout='draft-B'), RECORD, True)
    duplicate = deepcopy(SPEC)
    duplicate['terminals'].append(duplicate['terminals'][0])
    rejects(validate, dict(packet, spec=duplicate), RECORD, True)
    blob = packaged()
    assert verify_zip(blob, SPEC, True) == 6
    rejects(verify_zip, packaged(extra=True), SPEC, True)
    changed = deepcopy(SPEC)
    changed['terminals'].pop(0)
    rejects(verify_zip, blob, changed, True)
    changed = deepcopy(SPEC)
    changed['terminals'][2]['p'][0] += 80
    rejects(verify_zip, blob, changed, True)
    changed = deepcopy(SPEC)
    changed['waterPipes'][0]['points'][1][0] += 75
    rejects(verify_zip, blob, changed, True)
    print('[PASS] DXF readback catches stale version, duplicate, deleted socket, moved light and edited water run')


if __name__ == '__main__':
    main()
