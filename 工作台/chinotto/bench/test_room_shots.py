"""Panoramas of the 3D layer in a real browser: one click on a room, and the pack an AI renderer needs comes out.

Checked: the three ways into a room (a click on the model, its name, the list), that nobody ends up inside a wall or a piece of
furniture, the size and content of every picture, that depth and outlines belong to the same view, the tour that runs without a
server, renaming, deleting, and that the places are still there when the project is opened again.

Usage: .venv/bin/python -B 工作台/chinotto/bench/test_room_shots.py   (about a minute)
"""
from __future__ import annotations

import base64
import io
import json
import time
import zipfile

import numpy as np
from PIL import Image

from accept_tasks import QUICK, Session, furnished, load, press_next, to_power

CATCH = """(()=>{window.got=[];const make=URL.createObjectURL,keep=new Map();URL.createObjectURL=b=>{const u=make(b);keep.set(u,b);return u};
  HTMLAnchorElement.prototype.click=async function(){const a=new Uint8Array(await keep.get(this.href).arrayBuffer());let t='';
  for(let i=0;i<a.length;i+=32768)t+=String.fromCharCode(...a.subarray(i,i+32768));got.push([this.download,btoa(t)])}})()"""
SPOTS = 'ProductionWorkflow.serialize().shots'


def check(name: str, ok: bool, detail='') -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)
    assert ok, name


def download(p, selector: str, text: str = '') -> tuple[str, bytes]:
    before = p.eval('got.length')
    p.click(selector, text) if text else p.click(selector)
    p.wait(f'got.length>{before}', 90)
    name, data = p.eval(f'got[{before}]')
    p.wait('!document.querySelector("#shots-export")?.disabled', 20)
    return name, base64.b64decode(data)


def stands_free(p) -> bool:
    """The place is in the room it is named after, and not in a piece of furniture."""
    return p.eval("""(()=>{const s=%s.at(-1);if(Mep3D.roomAt(s.x,s.y)?.name!==s.room)return false;
      const f=Mep3D.footing(s.x,s.y);return Math.hypot(f.x-s.x,f.y-s.y)<.16&&s.z>1.4&&s.z<1.7})()""" % SPOTS)


def test_shots() -> None:
    with Session() as session:
        p = session.page()
        load(p, QUICK)
        for stage in ('wall', 'layout'):
            press_next(p, stage)
        furnished(p)
        to_power(p)
        press_next(p, 'model')
        p.wait('!document.querySelector("#shots-controls").hidden && /点一下房间/.test(document.querySelector("#shots-controls").textContent)', 40)
        time.sleep(3.5)                                                     # the model rises from the plan
        x, y, w, h = p.eval("(()=>{const r=document.querySelector('#mep-3d-canvas canvas').getBoundingClientRect();return [r.left,r.top,r.width,r.height]})()")
        p.mouse(x + w * .5, y + h * .5)
        p.wait(f'{SPOTS}.length===1', 6)
        check('a click on the model leads into the nearest room', stands_free(p), p.eval(f'{SPOTS}[0].room'))
        p.wait('document.querySelector(".shot-picture")', 6)
        p.eval(CATCH)

        name, data = download(p, '#shots-export')
        pack = zipfile.ZipFile(io.BytesIO(data))
        check('the pack is a sound ZIP', pack.testzip() is None and name.endswith('-全景.zip') and not set(name) & set('/:*?'), name)
        base, depth, lines = (np.asarray(Image.open(io.BytesIO(pack.read(n))).convert('L'), float) for n in ('1-底图.png', '2-深度图.png', '3-线稿.png'))
        check('three panoramas, 4096 x 2048', all(i.shape == (2048, 4096) for i in (base, depth, lines)))
        check('the picture shows something', len(np.unique(base)) > 60 and 90 < base.mean() < 245, round(base.mean()))
        check('no hole in the room: nothing is endlessly far but the windows', (depth < 2).mean() < .06, f'{100 * (depth < 2).mean():.1f} %')
        ink = (lines < 128).mean()
        check('outlines, not a dark sheet', .004 < ink < .15, f'{100 * ink:.1f} %')
        jump = np.abs(np.diff(depth, axis=1))[:, :-1] > 12                  # where something stands before something farther
        near = np.zeros_like(jump)
        for shift in range(-3, 4):
            near |= np.roll(lines[:, 1:-1] < 160, shift, axis=1)
        check('the outlines lie where the depth jumps: both pictures are the same view', near[jump].mean() > .9, f'{100 * near[jump].mean():.0f} %')
        seam = np.abs(base[:, 0] - base[:, -1])
        check('the left and the right edge meet', np.median(seam) < 3, round(float(np.median(seam)), 1))
        words = pack.read('说明和提示词.txt').decode()
        check('the prompt names the room and forbids moving anything', p.eval(f'{SPOTS}[0].room') in words and '2:1' in words and 'exactly where it is' in words)

        name, data = download(p, '.shot-more button')
        check('what one sees, 3072 x 2048', Image.open(io.BytesIO(data)).size == (3072, 2048), name)

        other = p.eval(f"(()=>{{const now={SPOTS}[0].room;return [...document.querySelectorAll('.layout-room-row .layout-room-name')].map(e=>e.textContent).find(t=>t!==now&&/卧/.test(t))}})()")
        p.click('.layout-room-row', other)
        p.wait(f'{SPOTS}.length===2', 6)
        check('a click in the list leads there too, one place for each room', stands_free(p) and p.eval(f'{SPOTS}.at(-1).room') == other, other)
        p.click('#mep3d-night')
        time.sleep(.6)
        p.eval("document.querySelector('.shot-row .shot-name').click()")
        time.sleep(.5)
        check('going back to a place makes no new one', p.eval(f'{SPOTS}.length') == 2)
        p.click('#mep3d-night')

        name, data = download(p, '#shots-tour')
        page = session.profile / 'tour.html'
        page.write_bytes(data)
        tour = session.page()
        tour.goto(page.as_uri())
        tour.wait('document.querySelectorAll("nav button").length===2', 20)
        tour.click('nav button:nth-child(2)')
        tour.wait('document.querySelector("nav button:nth-child(2)").ariaPressed==="true"')
        check('the tour opens from the disk and changes rooms', not tour.errors and name.endswith('-全景漫游.html'), tour.errors)
        p.call('Page.bringToFront')
        check('no button for an AI service that is not set up', not p.eval("[...document.querySelectorAll('#shots-controls button')].some(b=>/让 AI/.test(b.textContent))"))

        p.eval("document.querySelectorAll('.shot-row')[1].querySelector('.shot-drop').click()")
        p.wait(f'{SPOTS}.length===1', 5)
        p.eval("document.querySelector('.shot-name').dispatchEvent(new MouseEvent('dblclick',{bubbles:true}))")
        p.eval("(()=>{const b=document.querySelector('.shot-rename');b.value='客厅视角';b.blur()})()")
        p.wait(f"{SPOTS}[0].name==='客厅视角'", 5)
        p.wait('document.getElementById("save-state").textContent==="已自动保存"', 10)
        p.eval('ProjectStore.flush()')
        saved = p.eval(f'JSON.stringify({SPOTS})')
        p.goto(p.eval('location.href'))
        p.click('.project-open', QUICK)
        p.wait(f'{SPOTS}?.length===1', 20)
        check('the place is still there when the project is opened again', json.loads(p.eval(f'JSON.stringify({SPOTS})')) == json.loads(saved))
        check('no error on the page', not p.errors, p.errors[:2])
    print('\nALL PANORAMA CHECKS PASSED.')


if __name__ == '__main__':
    test_shots()
