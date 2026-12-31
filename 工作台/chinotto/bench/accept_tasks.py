"""Release gate: can a person get the job done? Real browser, real drawings, real clicks on the visible buttons.

  .venv/bin/python -B 工作台/chinotto/bench/accept_tasks.py                 quick run (one drawing)
  .venv/bin/python -B 工作台/chinotto/bench/accept_tasks.py --all           all seventeen real drawings, two at a time
  .venv/bin/python -B 工作台/chinotto/bench/accept_tasks.py --new           the seven reference plans outside the correction set
  .venv/bin/python -B 工作台/chinotto/bench/accept_tasks.py --task next --drawing 量房圖4

Tasks (a task passes only if every step works from the screen):
  next   import a DXF and press nothing but 「下一步」 until the drawing set is downloaded
  auto   import a DXF, press NOTHING, see every sheet; touching the drawing stops it; correct one from the sheet itself, let the set follow, confirm, download
  frame  one sheet of paper: turning the layers never moves the home, zoomed in or not
  wall   take down ONE wall between two rooms: exactly those two rooms merge, every other room stays as it was
  door   cut a door into one chosen wall: no room merges, the wall keeps its two ends
  save   change something in four stages, close the page, open the project again: everything is still there
  keep   rename a room to another use, touch a wall, jump straight to stage 4: no furniture disappears
  issue  click every warning in stages 3 and 4: the place it talks about must come into view, marked
  area   take a wall down, go back to step 1, change the merged room: pull a side, type an area, divide it, name the new
         part - furniture and the reopened project must use exactly those rooms, the recognised original stays untouched
  same   the water and power plan and the 3D model are one: every pipe and conduit of the calculation is drawn where it
         runs, a pipe bent on the plan is bent in 3D (not doubled), and 「恢复自动走向」 takes it back
  finish touch a floor, a wall and a ceiling and change them where they are: quantities follow, undo takes it back
  quote  a finished design with several schemes in one file: choose one, price it, export the company's list to Excel
  undo   make one mistake in each stage and take it back there, without touching any other stage
"""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import re
from pathlib import Path
import time

from browser import ROOT, Page, Session, StepError
from test_drawing_quality import opened, problems

DRAWINGS = ROOT / '端到端识别' / '修正集'
SHOTS = Path(__file__).resolve().parent / 'out' / 'accept'
QUICK = '量房圖2'
# Additional UI regression fixtures. Their geometry appears in survey/train.
NEW = ROOT / '参考图纸'
NEW_DRAWINGS = ('一個量房圖', '大家131', '山水國際', '旧改', '楚天', '麓林府', '麓林府2')


def stage(page: Page) -> str:
    return page.eval('document.querySelector(\'.stage-step[aria-current="step"]\')?.dataset.stage')


def load(page: Page, drawing: str, stop: bool = True) -> None:
    """Open a drawing. It starts to design itself; `stop` holds it on the first layer, the way a person does."""
    path = (NEW if drawing in NEW_DRAWINGS else DRAWINGS) / f'{drawing}.dxf'
    page.upload('#file', path)
    page.wait(f'state.source?.name==={json.dumps(path.name)}&&!state.busy&&state.box', 40, '识图完成')
    if stop and page.wait('(!document.getElementById("auto-caption").hidden&&"auto")||(!document.getElementById("resume-bar").hidden&&"resume")', 10, '自动设计开始') == 'auto':
        page.click('#auto-stop')
        page.wait('document.getElementById("auto-caption").hidden', 5, '停在原图')


def press_next(page: Page, expect: str, timeout: float = 30) -> None:
    """Press the one big button and wait for the next stage; the button may be busy for a while first."""
    page.click('#next-step', '下一步', timeout)
    page.wait(f'document.querySelector(\'.stage-step[aria-current="step"]\')?.dataset.stage==={json.dumps(expect)}', 15, f'进入 {expect}')


def to_power(page: Page) -> None:
    """From the layout through walls and floors, ceiling and lamps to water and power, until the pipes are calculated."""
    press_next(page, 'finish', 40)
    page.wait('document.querySelectorAll(".finish-face").length>8', 15, '墙面可以点选')
    press_next(page, 'ceiling')
    press_next(page, 'mep')
    page.wait('/管网已就绪/.test(document.getElementById("status").textContent)', 40, '水电求解')


def plain_words(page: Page, selector: str) -> int:
    """Everything a person reads must be in plain Chinese: no code words, coordinates or internal numbers."""
    texts = page.eval(f'[...document.querySelectorAll({json.dumps(selector)})].map(e=>e.textContent)')
    for text in texts:
        odd = re.search(r"[A-Za-z_]{3,}|[A-Z]{2}-|\d{4,}(?:\.\d+)?\s*,\s*-?\d{3,}|[\[\]{}@]", re.sub(r'CAD|DXF|ZIP|LED|DN\d+|\bmm\b', '', text))
        if odd:
            raise StepError(f'看不懂的字样「{odd[0]}」：{text[:120]}')
    return len(texts)


def furnished(page: Page) -> int:
    """The automatic layout of a real drawing is one a client accepts: nothing essential missing, nothing the page marks
    as wrong, open showers, a squat pan in the guest bathroom of a home with two."""
    page.wait('!document.getElementById("next-step").disabled&&ProductionWorkflow.serialize().spec?.data?.items?.length', 40, '自动布置')
    out = page.eval('''(()=>{const d=ProductionWorkflow.serialize().spec.data,plan=LayoutEngine.analyzePlan(BuildingModel.toEffectiveFeatures());
      const has=(z,...t)=>d.items.some(i=>t.includes(i.type)&&LayoutEngine.findZoneForPoint(plan,i.at)?.name===z.name), lost=[];
      const next=z=>plan.zones.filter(o=>o!==z&&z.openings.some(p=>p.rooms?.includes(o.name)));
      const want=(z,ok,what)=>{if(!ok)lost.push(z.name+what)};
      for(const z of plan.zones){if(HomeRules.isPublicSpace(z.name)||z.entryAnchor)continue;const c=z.category;
        if(c==='kitchen'){want(z,has(z,'sink'),'缺水槽');want(z,has(z,'stove'),'缺灶具');}
        if(c==='bathroom'&&z.area>=2.8){want(z,has(z,'toilet'),'缺便器');want(z,has(z,'shower','bathtub')||z.openings.length>1,'缺淋浴');want(z,has(z,'basin'),'缺台盆');}
        if(c==='bedroom'||c==='master-bed'){want(z,has(z,'bed','bed set'),'缺床');if(z.area>=6.5)want(z,has(z,'wardrobe')||next(z).some(o=>o.category==='storage'&&has(o,'wardrobe')),'缺衣柜');}
        if(c==='living-dining'){want(z,has(z,'sofa','sofa (L / with table)'),'缺沙发');want(z,has(z,'dining set'),'缺餐桌');}
        for(const i of d.items)if(i.type==='toilet'&&z.squat!==LayoutEngine.isSquat(i)&&LayoutEngine.findZoneForPoint(plan,i.at)?.name===z.name)lost.push(z.name+'便器类型不对');}
      if(!d.items.some(i=>i.type==='fridge'))lost.push('全屋没有冰箱');
      for(const [t,n] of [['sink','水槽'],['stove','灶具']])if(!d.items.some(i=>i.type===t))lost.push('全屋没有'+n);
      if(!d.items.some(i=>i.type==='shower'||i.type==='bathtub')&&plan.zones.some(z=>z.category==='bathroom'))lost.push('全屋没有淋浴');
      if(d.items.some(i=>i.type==='shower'&&!LayoutEngine.isOpenShower(i)))lost.push('出现封闭淋浴房');
      const v=LayoutEngine.validate(plan,d.doors,d.items);for(const s of v.roomStates.values())lost.push(...s.errors.map(e=>e.msg));
      return {lost,count:d.items.length}})()''')
    if out['lost']:
        raise StepError('自动布置不完整：' + '；'.join(out['lost'][:6]))
    return out['count']


def task_next(page: Page, drawing: str) -> str:
    page.eval('(()=>{window.__saved=[];const o=download;window.download=(d,n)=>{const r=new FileReader();r.onload=()=>window.__saved.push([n,d.size||d.length,r.result]);r.readAsDataURL(new Blob([d]));};})()')
    load(page, drawing)
    press_next(page, 'wall')
    press_next(page, 'layout')
    pieces = furnished(page)
    to_power(page)
    press_next(page, 'model')
    page.wait('document.getElementById("mep-3d-viewport").classList.contains("visible")', 12, '三维亮相')
    press_next(page, 'construction')
    page.click('#next-step', '我已核对', 150)                                                # offered only when the sheets are drawn
    saved = page.wait('window.__saved.length&&window.__saved', 20, '施工图下载')
    name, size, data = saved[0]
    if not name.endswith('.zip') or size < 100_000:
        raise StepError(f'unexpected download {name} {size}')
    marks = [f'{p.sheet}「{p.text}」{p.kind}' for doc in opened(base64.b64decode(data.split(',', 1)[1])).values() for p in problems(doc)]
    if marks:
        raise StepError(f'图面有 {len(marks)} 处要改：' + '；'.join(marks[:6]))
    left = plain_words(page, '#construction-todo li')
    return f'{name} {size // 1024} KB，家具 {pieces} 件齐全，图面无错，待确认 {left} 项'


def task_auto(page: Page, drawing: str) -> str:
    page.eval('(()=>{window.__saved=[];window.download=(d,n)=>window.__saved.push([n,d.size||d.length]);})()')
    t0 = time.monotonic()
    load(page, drawing, stop=False)
    done = '/我已核对/.test(document.getElementById("next-step").textContent)&&!document.getElementById("next-step").disabled'
    page.wait(done, 200, '整套图自动画完')
    took = time.monotonic() - t0
    on_table = page.eval('[...document.querySelectorAll(".paper")].map(p=>[p.dataset.state,p.querySelector("img").naturalWidth,p.textContent])')
    if len(on_table) < 10 or any(state != 'ready' or not width for state, width, _ in on_table):
        raise StepError(f'图纸没有全部摆出来：{on_table}')
    if page.eval('window.__saved.length'):
        raise StepError('还没有核对就下载了')
    plain_words(page, '#construction-todo li')
    page.click('.paper-face[aria-label="看大图：平面布置图"]')
    first = page.wait('document.getElementById("production-preview-image").naturalWidth>2000&&document.getElementById("production-preview-image").src', 10, '看大图')
    page.click('#sheet-change')
    page.wait('document.querySelector(\'.stage-step[aria-current="step"]\')?.dataset.stage==="layout"', 15, '从图纸回到平面')
    page.click('#layout-citron-all')
    page.wait('/已换一套/.test(document.getElementById("status").textContent)', 60, '换一套方案')
    page.click('#next-step', '回到图纸')
    page.wait(done, 150, '改完以后重画的整套图')
    if page.eval('document.getElementById("sheet-side-title").textContent') != '平面布置图':
        raise StepError('重画以后没有回到刚才那张图')
    if page.eval('document.getElementById("production-preview-image").src') == first:
        raise StepError('改了家具，图没有变')
    page.click('#next-step', '我已核对')
    name, size = page.wait('window.__saved[0]', 10, '下载')
    if not name.endswith('.zip') or size < 100_000:
        raise StepError(f'unexpected download {name} {size}')
    return f'什么都不按，{took:.0f} 秒出 {len(on_table)} 张；从图上改、重画、核对、下载都通'


def task_frame(page: Page, drawing: str) -> str:
    """One sheet of paper: the home lies at the same place and size on every layer, zoomed in or not, and touching it stops the automatic run."""
    load(page, drawing, stop=False)
    page.wait('!document.getElementById("auto-caption").hidden', 10, '自动设计开始')
    x, y = page.eval('(()=>{const r=document.getElementById("canvas").getBoundingClientRect();return [r.x+r.width/2,r.y+30]})()')
    page.mouse(x, y)
    page.wait('document.getElementById("auto-caption").hidden', 5, '碰一下图就停')
    where = """(()=>{const svg=[document.getElementById('drawing'),document.getElementById('layout-canvas')].find(e=>e.checkVisibility()&&e.getBoundingClientRect().width>50),
      b=LayoutEngine.analyzePlan(BuildingModel.toEffectiveFeatures()).bounds,m=svg.getScreenCTM(),p=(x,y)=>{const q=new DOMPoint(x,-y).matrixTransform(m);return [q.x,q.y]};
      return [...p(b.minX,b.maxY),...p(b.maxX,b.minY)]})()"""
    order, off = ('wall', 'layout', 'finish', 'ceiling', 'mep', 'layout', 'wall', 'review'), 0.0
    for zoomed in (False, True):
        if zoomed:
            page.click('#plus'); page.click('#plus'); time.sleep(.3)
        start = page.eval(where)
        for name in order:
            page.click(f'.stage-step[data-stage="{name}"]')
            page.wait(f'document.querySelector(\'.stage-step[aria-current="step"]\')?.dataset.stage==={json.dumps(name)}&&!state.busy', 40, name)
            if name == 'layout':
                page.wait('ProductionWorkflow.serialize().spec?.data?.items?.length&&!document.getElementById("next-step").disabled', 60, '自动布置')
            time.sleep(.5)
            shift = max(abs(a - b) for a, b in zip(start, page.eval(where)))
            if shift > 2:
                raise StepError(f'切到「{name}」时图移动了 {shift:.1f} 像素（{"放大后" if zoomed else "全图"}）')
            off = max(off, shift)
    return f'八次换层、全图与放大各一遍，图最多移动 {off:.1f} 像素；碰一下图就停下自动设计'


def rooms(page: Page) -> dict[str, float]:
    return dict(page.eval('BuildingModel.getDerivedRooms().map(r=>[r.pinId,r.area])'))


def settle_rooms(page: Page) -> dict[str, float]:
    page.wait('!state.busy&&BuildingModel.getDerivedSnapshot()?.local===false&&BuildingModel.getDerivedSnapshot().rev===BuildingModel.rev()', 10, '房间重算')
    return rooms(page)


def inner_walls(page: Page) -> list[dict]:
    """Walls between two different rooms, longest first, with the pins on both sides."""
    page.wait('document.querySelector("#drawing .wall-piece")', 12, '墙体可以点选')
    return page.eval('''BuildingModel.getWallPieces().filter(f=>f.wallId&&!f.outer&&f.length>900).map(f=>{const w=BuildingModel.get().walls.find(x=>x.id===f.wallId);
      const s=w.parts.segments[Number(f.id.split('#')[1])]; const pin=id=>BuildingModel.get().roomPins.find(p=>p.baseSpaceId===id).pinId;
      return {id:f.id,name:f.name,length:f.length,points:f.points,sides:s.sides.map(pin)};}).filter(f=>f.sides[0]!==f.sides[1]).sort((a,b)=>b.length-a.length)''')


def on_plan(page: Page, x: float, y: float) -> list[float]:
    return page.eval(f'(()=>{{const q=new DOMPoint({x},{-y}).matrixTransform(document.getElementById("drawing").getScreenCTM());return [q.x,q.y]}})()')


def pick_wall(page: Page, wall: dict) -> None:
    xs, ys = [p[0] for p in wall['points']], [p[1] for p in wall['points']]
    page.mouse(*on_plan(page, sum(xs) / 4, sum(ys) / 4))
    page.wait(f'document.querySelector("#inspector h2")?.textContent.includes({json.dumps(wall["name"])})', 5, f'选中「{wall["name"]}」')


def task_wall(page: Page, drawing: str) -> str:
    load(page, drawing)
    press_next(page, 'wall')
    before = settle_rooms(page)
    wall = inner_walls(page)[0]
    pick_wall(page, wall)
    page.click('#selection-toolbar button', '拆这道墙')
    page.wait('BuildingModel.wallCounts().removed===1', 8, '拆墙')
    after = settle_rooms(page)
    others = {k: v for k, v in before.items() if k not in wall['sides']}
    moved = [k for k, v in others.items() if abs(after.get(k, -9) - v) > 0.02]
    if moved or len(after) != len(before) - 1:
        raise StepError(f'拆「{wall["name"]}」后 {len(before)} → {len(after)} 间，受影响的其他房间 {moved}')
    page.click('#selection-toolbar button', '恢复原墙')
    page.wait('BuildingModel.wallCounts().removed===0', 8, '恢复')
    back = settle_rooms(page)
    if back != before:
        raise StepError('恢复原墙后房间与原来不同')
    return f'「{wall["name"]}」{wall["length"] / 1000:.1f} m：{len(before)} → {len(after)} 间，恢复无误'


def task_door(page: Page, drawing: str) -> str:
    load(page, drawing)
    press_next(page, 'wall')
    before = settle_rooms(page)
    wall = next(w for w in inner_walls(page) if w['length'] > 1300)
    pick_wall(page, wall)
    page.click('#selection-toolbar button', '开门洞')
    xs, ys = [p[0] for p in wall['points']], [p[1] for p in wall['points']]
    page.mouse(*on_plan(page, sum(xs) / 4, sum(ys) / 4))
    page.wait('BuildingModel.wallCounts().removed===1', 8, '开门洞')
    after = settle_rooms(page)
    if set(after) != set(before) or any(abs(after[k] - before[k]) > 0.05 for k in before):
        raise StepError('开门洞改变了房间')
    if not page.eval('BuildingModel.getDerivedSnapshot().activeOpenings.some(o=>o.source==="wall-cut")'):
        raise StepError('下游没有收到新门洞')
    return f'「{wall["name"]}」开出门洞，房间不变'


def task_undo(page: Page, drawing: str) -> str:
    load(page, drawing)
    press_next(page, 'wall')
    base = settle_rooms(page)
    # stage 2: one real edit that must survive everything below
    keep = next(w for w in inner_walls(page) if w['length'] > 1300)
    pick_wall(page, keep)
    page.click('#selection-toolbar button', '拆这道墙')
    page.wait('BuildingModel.wallCounts().removed===1', 8, '拆墙')
    wall_plan = settle_rooms(page)
    other = next(w for w in inner_walls(page) if w['id'] != keep['id'] and not set(w['sides']) & set(keep['sides'])) if len(base) > 4 else None
    if other:
        pick_wall(page, other)
        page.click('#selection-toolbar button', '拆这道墙')
        page.wait('BuildingModel.wallCounts().removed===2', 8, '拆第二道墙')
        page.key('z', meta=True)
        page.wait('BuildingModel.wallCounts().removed===1', 8, '拆改阶段撤销')
        if settle_rooms(page) != wall_plan:
            raise StepError('拆改阶段撤销后房间不对')
    # stage 3: delete a piece of furniture, take it back
    press_next(page, 'layout')
    count = COUNT_ITEMS
    page.wait(f'{count}>0&&!document.getElementById("next-step").disabled', 40, '自动布置')
    items = page.eval(count)
    page.click('#layout-room-list .layout-room-row')
    time.sleep(0.5)
    page.click('#layout-marks [data-mark^="items:"]:not(.furn-dimmed)')
    page.key('Delete')
    page.wait(f'{count}==={items - 1}', 5, '删除家具')
    page.key('z', meta=True)
    page.wait(f'{count}==={items}', 5, '布置阶段撤销')
    if page.eval('BuildingModel.wallCounts().removed') != 1:
        raise StepError('在布置阶段撤销，动到了拆墙')
    # stage 4: delete an outlet, take it back
    to_power(page)
    dots = 'document.querySelectorAll("#layout-mep-points [data-mep]").length'
    page.wait(f'{dots}>5', 8, '水电平面图')
    time.sleep(0.8)
    points = page.eval(dots)
    page.click('#layout-mep-points .mep-sys-power:not(.furn-dimmed) circle')
    page.key('Delete')
    page.wait(f'{dots}==={points - 1}', 5, '删除点位')
    page.key('z', meta=True)
    page.wait(f'{dots}==={points}', 5, '水电阶段撤销')
    page.key('z', meta=True)
    time.sleep(0.4)
    if page.eval('BuildingModel.wallCounts().removed') != 1:
        raise StepError('在水电阶段撤销，动到了拆墙')
    return '拆改、布置、水电各撤销一步，互不影响'


COUNT_ITEMS = "document.querySelectorAll('#layout-marks [data-mark^=items]').length"
FINGERPRINT = '''JSON.stringify({rooms:BuildingModel.getDerivedRooms().map(r=>[r.pinId,r.name,r.area]),walls:BuildingModel.wallCounts(),
  spec:ProductionWorkflow.serialize().spec?.data.items,confirmed:ProductionWorkflow.serialize().confirmed,
  outlets:ProductionWorkflow.serialize().mep?.spec.terminals.map(t=>[t.id,t.use,t.p]),ceilings:ProductionWorkflow.serialize().mep?.spec.ceilings,
  finishes:Quote.finishes()})'''


def task_save(page: Page, drawing: str) -> str:
    load(page, drawing)
    room = page.eval('state.features.find(f=>f.kind==="room"&&/卫|厨/.test(f.name)).id')      # stage 1: rename a room
    page.eval(f'select({json.dumps(room)})')
    page.fill('#inspector input[type="text"], #inspector .field input', '洗衣房')
    page.key('Enter')
    page.wait(f'state.features.find(f=>f.id==={json.dumps(room)}).name==="洗衣房"', 5, '改房名')
    press_next(page, 'wall')                                                                 # stage 2: take a wall down
    settle_rooms(page)
    wall = next(w for w in inner_walls(page) if w['length'] > 1300)
    pick_wall(page, wall)
    page.click('#selection-toolbar button', '拆这道墙')
    page.wait('BuildingModel.wallCounts().removed===1', 8, '拆墙')
    settle_rooms(page)
    press_next(page, 'layout')                                                               # stage 3: delete a piece
    count = COUNT_ITEMS
    page.wait(f'{count}>0&&!document.getElementById("next-step").disabled', 40, '自动布置')
    items = page.eval(count)
    page.click('#layout-room-list .layout-room-row')
    time.sleep(0.5)
    page.click('#layout-marks [data-mark^="items:"]:not(.furn-dimmed)')
    page.key('Delete')
    page.wait(f'{count}==={items - 1}', 5, '删除家具')
    press_next(page, 'finish', 40)                                                           # stage 4: another floor
    page.wait('document.querySelectorAll(".finish-face").length>8', 15, '墙面可以点选')
    hold(page, 1, 5)
    touch_floor(page, '厅')
    page.wait('Object.keys(ProductionWorkflow.serialize()&&Quote.finishes().floors).length===1', 5, '换地面')
    page.key('Escape')
    press_next(page, 'ceiling')
    press_next(page, 'mep')                                                                  # stage 6: another storey height
    page.wait('/管网已就绪/.test(document.getElementById("status").textContent)', 40, '水电求解')
    page.click('#layout-overview-btn') if page.eval('!document.getElementById("layout-overview-btn").hidden') else None
    page.fill('#mep-slab-h', '3.10')
    page.wait('ProductionWorkflow.serialize().mep.spec.slabHeightM===3.1', 5, '改层高')
    page.wait('document.getElementById("save-state").textContent==="已自动保存"', 8, '自动保存')
    time.sleep(1.6)
    before = json.loads(page.eval(FINGERPRINT))
    page.goto(page.eval('location.href'))                                                    # close and come back
    page.click('.project-open', drawing)
    page.wait('ProductionWorkflow.stage()==="mep"', 20, '回到上次的阶段')
    page.wait('/接着上次|管网已就绪/.test(document.getElementById("status").textContent)', 20, '打开项目')
    time.sleep(1)
    after = json.loads(page.eval(FINGERPRINT))
    lost = [k for k in before if before[k] != after[k]]
    if lost or page.eval('ProductionWorkflow.serialize().mep.spec.slabHeightM') != 3.1:
        raise StepError(f'重新打开后不一样：{lost} ' + ' '.join(f'{k}: {str(before[k])[:120]} → {str(after[k])[:120]}' for k in lost[:2]))
    return '五个阶段的修改重新打开后全部一致'


def task_keep(page: Page, drawing: str) -> str:
    load(page, drawing)
    press_next(page, 'wall')
    settle_rooms(page)
    press_next(page, 'layout')
    page.wait(f'{COUNT_ITEMS}>0&&!document.getElementById("next-step").disabled', 40, '自动布置')
    items = page.eval(COUNT_ITEMS)
    room = page.eval('BuildingModel.getDerivedRooms().map(r=>r.name).find(n=>!/厨|卫|阳台|茶室/.test(n))')
    page.click('#layout-room-list .layout-room-row', room)
    page.fill('#layout-room-rename', '茶室')
    page.wait('BuildingModel.getDerivedRooms().some(r=>r.name.startsWith("茶室"))&&!state.busy', 6, '改房名')
    page.click('.stage-step[data-stage="wall"]')
    page.wait('ProductionWorkflow.stage()==="wall"', 6, '回到拆改')
    page.eval('(()=>{const w=BuildingModel.addNewWall({name:"x",points:[[-9000,-9000],[-8000,-9000],[-8000,-8900],[-9000,-8900]]});BuildingModel.removeNewWall(w.id);})()')
    settle_rooms(page)
    page.click('.stage-step[data-stage="mep"]')
    page.wait('/管网已就绪/.test(document.getElementById("status").textContent)', 40, '水电求解')
    left = page.eval('ProductionWorkflow.serialize().spec.data.items.length')
    if left != items:
        raise StepError(f'家具从 {items} 件变成 {left} 件')
    return f'{items} 件家具都在'


SHOWN_ROOMS = 'RoomTools.features().filter(f=>f.kind==="room"||f.kind==="balcony").map(f=>[f.id,f.name,Math.round(geometry(f).area*100)/100])'


def shown_rooms(page: Page) -> dict[str, float]:
    return {r[0]: r[2] for r in page.eval(SHOWN_ROOMS)}


def longest_side(page: Page) -> list[float]:
    """[screen x, y, unit vector into the room x, y] of the longest side handle that can be grabbed."""
    return page.eval('''(()=>{const f=current();return [...document.querySelectorAll('#drawing .side-grip:not([hidden])')].map(g=>{
      const i=Number(g.dataset.grip),r=g.querySelector('.grip-bar').getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
      const a=f.points[i],b=f.points[(i+1)%f.points.length],l=dist(a,b);let n=[(b[1]-a[1])/l,-(b[0]-a[0])/l];
      if(!inRing([(a[0]+b[0])/2+n[0]*5,(a[1]+b[1])/2+n[1]*5],f.points)) n=[-n[0],-n[1]];
      return [l,x,y,n[0],-n[1],document.elementFromPoint(x,y)?.closest('[data-grip]')===g];}).filter(r=>r[5]).sort((p,q)=>q[0]-p[0])[0].slice(1,5)})()''')


def across_room(page: Page) -> list[list[float]]:
    """Two screen points on opposite sides of the selected room, through its middle."""
    return page.eval('''(()=>{const f=current(),xs=f.points.map(p=>p[0]),ys=f.points.map(p=>p[1]),m=document.getElementById('drawing').getScreenCTM();
      const box=[Math.min(...xs),Math.min(...ys),Math.max(...xs),Math.max(...ys)],tall=box[3]-box[1]>box[2]-box[0];
      let best=null;for(const t of [.5,.45,.55,.4,.6,.35,.65]){const at=tall?box[1]+(box[3]-box[1])*t:box[0]+(box[2]-box[0])*t,lo=tall?box[0]:box[1],hi=tall?box[2]:box[3];
        let run=[];for(let v=lo+20;v<=hi;v+=20){const q=tall?[v,at]:[at,v];if(inRing(q,f.points)) run.push(q);else if(run.length) break;}
        if(run.length*20>1500){best=[run[2],run.at(-3)];break;}}
      return best.map(([x,y])=>{const q=new DOMPoint(x,-y).matrixTransform(m);return [q.x,q.y];});})()''')


IN_THE_AIR = '''(()=>{const seg=(p,a,b)=>{const u=b[0]-a[0],v=b[1]-a[1],t=Math.max(0,Math.min(1,((p[0]-a[0])*u+(p[1]-a[1])*v)/(u*u+v*v||1)));return Math.hypot(p[0]-a[0]-t*u,p[1]-a[1]-t*v)};
  const solid=BuildingModel.toEffectiveFeatures().filter(f=>/^wall|window|column/.test(f.kind)&&f.points.length>2);
  return ProductionWorkflow.serialize().mep.spec.terminals.filter(t=>t.role!=='source'&&(t.system!=='lighting'||t.device_type==='switch'))
    .filter(t=>Math.min(...solid.flatMap(f=>f.points.map((a,i)=>seg(t.p,a,f.points[(i+1)%f.points.length]))))>90).map(t=>t.use)})()'''


def task_area(page: Page, drawing: str) -> str:
    load(page, drawing)
    original = shown_rooms(page)
    press_next(page, 'wall')
    settle_rooms(page)
    wall = inner_walls(page)[0]
    pick_wall(page, wall)
    page.click('#selection-toolbar button', '拆这道墙')
    page.wait('BuildingModel.wallCounts().removed===1', 8, '拆墙')
    plan = settle_rooms(page)
    page.click('#prev-step')
    page.wait('ProductionWorkflow.stage()==="review"', 6, '回到第 1 步')
    if (shown := shown_rooms(page)).keys() != plan.keys() or any(abs(shown[k] - plan[k]) > 0.02 for k in plan):
        raise StepError('回到第 1 步，看到的不是拆改后的房间')
    room = next(k for k in wall['sides'] if k in plan)
    page.eval(f'document.querySelector(`.object-row[data-id="{room}"]`)||document.querySelector(\'[data-group="room"]\').click()')
    page.click(f'.object-row[data-id="{room}"]')
    page.wait('document.querySelector("#drawing .side-grip:not([hidden])")', 5, '房间边上的把手')
    size = f'({SHOWN_ROOMS}).find(r=>r[0]==={json.dumps(room)})[2]'
    idle = '!state.busy&&BuildingModel.getDerivedSnapshot().rev===BuildingModel.rev()'
    start = page.eval(size)
    x, y, nx, ny = longest_side(page)                                                        # pull a side in with the mouse
    page.drag([x, y], [x + nx * 30, y + ny * 30])
    page.wait(f'{idle}&&{size}<{start - 0.2}', 6, '拖边改面积')
    page.key('z', meta=True)
    page.wait(f'{idle}&&Math.abs({size}-{start})<0.02', 6, '撤销改面积')
    page.wait('document.querySelector("#drawing .side-grip:not([hidden])")||(select(' + json.dumps(room) + ',true),false)', 5, '重新选中')
    time.sleep(0.4)
    x, y, *_ = longest_side(page)                                                            # and once by typing the area
    page.mouse(x, y)
    page.wait('document.getElementById("room-area")', 5, '面积输入框')
    page.fill('#room-area', f'{start - 1.5:.2f}')
    page.key('Enter')
    page.wait(f'{idle}&&Math.abs({size}-{start - 1.5:.2f})<0.02', 6, '输入面积')
    before = shown_rooms(page)
    page.click('#selection-toolbar button', '分成两间')
    a, b = across_room(page)
    page.mouse(*a)
    page.mouse(*b)
    page.wait(f'{idle}&&({SHOWN_ROOMS}).length==={len(before) + 1}', 6, '分成两间')
    after = shown_rooms(page)
    fresh, = after.keys() - before.keys()
    if abs(after[fresh] + after[room] - before[room]) > 0.03 or any(abs(after[k] - before[k]) > 0.02 for k in before if k != room):
        raise StepError(f'分间后面积对不上：{before[room]} → {after[room]} + {after[fresh]}')
    page.click(f'.object-row[data-id="{fresh}"]')
    page.fill('#inspector .quick-review input[type="text"]', '餐厅')
    page.key('Enter')
    page.wait(f'{idle}&&({SHOWN_ROOMS}).some(r=>r[0]==={json.dumps(fresh)}&&r[1]==="餐厅")', 5, '给新的一间改名')
    after = shown_rooms(page)
    page.click('#review-original')
    if shown_rooms(page) != original:
        raise StepError('改拆改后的房间，动到了原图识别的结果')
    page.click('#review-plan')
    press_next(page, 'wall')
    if any(abs(v - after[k]) > 0.02 for k, v in settle_rooms(page).items()):
        raise StepError('下一步看到的面积和改过的不一样')
    press_next(page, 'layout')
    page.wait(f'{COUNT_ITEMS}>0&&!document.getElementById("next-step").disabled', 40, '自动布置')
    if not page.eval('[...document.querySelectorAll("#layout-room-list .layout-room-row")].some(r=>r.textContent.includes("餐厅"))'):
        raise StepError('平面布置里没有新分出来的餐厅')
    to_power(page)                                               # the line between the two is no wall: nothing hangs on it
    if hanging := page.eval(IN_THE_AIR):
        raise StepError(f'分区线上没有墙，却装了点位：{hanging}')
    page.wait('document.getElementById("save-state").textContent==="已自动保存"', 8, '自动保存')
    time.sleep(1.6)
    page.goto(page.eval('location.href'))
    page.click('.project-open', drawing)
    page.wait('ProductionWorkflow.stage()==="mep"&&!state.busy', 20, '回到上次的阶段')
    if any(abs(v - after[k]) > 0.02 for k, v in settle_rooms(page).items()):
        raise StepError('重新打开项目后，改过的面积没有了')
    return f'{start} → {before[room]} m²，再分成 {after[room]} + {after[fresh]} m²，后面几步和重新打开都一致'


# largest distance (mm) between the pipes on the plan and the calculated ones, and what is missing on either side
PLAN_VS_3D = '''(()=>{const sc=window.__solved.scene,o=sc.provenance.origin_mm,spec=ProductionWorkflow.serialize().mep.spec;let far=0,miss=[];
  const mm=q=>[o[0]+q[0]*1000,o[1]+q[1]*1000],off=(p,line)=>Math.min(...line.slice(1).map((b,i)=>distanceToSegment(p,line[i],b).distance));
  const runs=sc.pipes.filter(p=>(p.system==='cold'||p.system==='hot')&&p.target_terminal);
  for(const r of runs){const line=r.corners.map(mm),row=spec.waterPipes.filter(p=>p.targetId===r.target_terminal);
    if(row.length!==1||row[0].dn!=='DN'+r.outer_mm){miss.push(r.id);continue;}
    for(const p of row[0].points) far=Math.max(far,off(p,line));for(const p of line) far=Math.max(far,off(p,row[0].points));}
  const extra=spec.waterPipes.filter(p=>p.system!=='drain'&&!runs.some(r=>r.target_terminal===p.targetId)).length;
  const wires=sc.pipes.filter(p=>['power','data','lighting'].includes(p.system)).length;
  return {far:Math.round(far),miss,extra,runs:runs.length,wires,drawn:document.querySelectorAll('#layout-mep-pipes .mep-conduit').length,
    fix:document.querySelectorAll('#mep-3d-issue-list .mep3d-issue-item.fix').length};})()'''


def edit_water_route(page: Page) -> str:
    pick = page.eval('''(()=>{const s=ProductionWorkflow.serialize().mep.spec.waterPipes;let best=null;s.forEach((p,i)=>{if(p.system==='drain'||p.fixed) return;
      p.points.slice(1).forEach((b,k)=>{const l=dist(p.points[k],b);if(!best||l>best[0]) best=[l,i,k,p.targetId];});});return best;})()''')
    _, index, side, target = pick
    page.eval(f'document.querySelector(\'[data-mep-pipe="{index}"] .mep-pipe-hit\').dispatchEvent(new MouseEvent("click",{{bubbles:true}}))')
    page.click(f'[data-mep-pipe-mid="{index}:{side}"]')
    page.wait(f'document.querySelector(\'[data-mep-pipe-vtx="{index}:{side + 1}"]\')', 5, '中间的拐点')
    time.sleep(0.4)
    x, y = page.spot(f'[data-mep-pipe-vtx="{index}:{side + 1}"]')
    level = page.eval(f'(()=>{{const p=ProductionWorkflow.serialize().mep.spec.waterPipes[{index}].points,a=p[{side}],b=p[{side + 2}];return Math.abs(a[1]-b[1])<Math.abs(a[0]-b[0])}})()')
    page.eval('window.__solved=null')
    page.drag([x, y], [x, y + 28] if level else [x + 28, y])
    page.wait('window.__solved&&/重新算好/.test(document.getElementById("status").textContent)', 40, '改走向后自动重新计算')
    time.sleep(0.6)
    return target


def task_same(page: Page, drawing: str) -> str:
    load(page, drawing)
    press_next(page, 'wall')
    settle_rooms(page)
    press_next(page, 'layout')
    page.eval('(()=>{const f=window.Mep3D.loadData.bind(window.Mep3D);window.Mep3D.loadData=(d,o)=>{if(d.report) window.__solved=d;return f(d,o);};})()')
    to_power(page)
    page.wait('window.__solved', 10, '水电求解')
    page.click('#mep-toggle-light')                                                          # the lamps' wires too: every run is compared
    page.wait('document.querySelectorAll("#layout-mep-points [data-mep]").length>5', 8, '水电平面图')
    time.sleep(0.6)

    def agree(when: str) -> dict:
        now = page.eval(PLAN_VS_3D)
        if now['far'] > 25 or now['miss'] or now['extra'] or now['wires'] - now['drawn'] > 2:
            raise StepError(f'{when}，二维和三维不一致：{now}')
        return now
    first = agree('刚算完')
    target = edit_water_route(page)
    bent = agree('在平面上改走向之后')
    if bent['runs'] != first['runs'] or bent['fix'] > first['fix']:
        raise StepError(f'改一根管的走向，管线从 {first} 变成 {bent}')
    if target not in page.eval('window.__solved.scene.user_routes'):
        raise StepError('三维没有照着平面上改的走向走')
    page.eval('window.__solved=null')
    page.click('#mep-pipe-remove', '恢复自动走向')
    page.wait('window.__solved&&window.__solved.scene.user_routes.length===0', 40, '恢复自动走向')
    time.sleep(0.6)
    agree('恢复自动走向之后')
    return f'{first["runs"]} 根冷热水管、{first["wires"]} 根线管逐根一致（最多差 {max(first["far"], bent["far"])} mm），平面上改走向三维跟着改'


def _marked_in_view(selector: str) -> str:
    return f'''(()=>{{const c=document.getElementById('layout-canvas').getBoundingClientRect();
      return [...document.querySelectorAll({json.dumps(selector)})].some(e=>{{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
        return r.width>0&&x>c.x&&x<c.right&&y>c.y&&y<c.bottom;}});}})()'''


def task_issue(page: Page, drawing: str) -> str:
    load(page, drawing)
    press_next(page, 'wall')
    settle_rooms(page)
    press_next(page, 'layout')
    page.wait(f'{COUNT_ITEMS}>0&&!document.getElementById("next-step").disabled', 40, '自动布置')
    row = '#layout-live-issues .live-issue:not(.ok)'
    count, warnings = f'document.querySelectorAll({json.dumps(row)}).length', -1
    while warnings != (now := page.eval(count)):       # the drawing step's own remarks arrive a moment after the first ones
        warnings = now
        time.sleep(1.2)
    if warnings < page.eval('Number((document.getElementById("layout-live-badge").textContent.match(/\\d+/)||[0])[0])'):
        raise StepError('提醒的条数比标题写的少')
    plain_words(page, row)
    for i in range(warnings):                      # through the page's own click handler: the list scrolls and is redrawn
        page.eval(f'document.querySelectorAll({json.dumps(row)})[{i}].click()')
        page.wait(_marked_in_view('#layout-marks .layout-selected'), 3, f'平面布置第 {i + 1} 条提醒看不到对应位置')
        page.eval('document.getElementById("layout-overview-btn").click()')
    to_power(page)
    page.wait('document.querySelectorAll("#layout-mep-points [data-mep]").length>5', 8, '水电平面图')
    row = '#mep-3d-issue-list .mep3d-issue-item'
    places = plain_words(page, row)
    fix = page.eval(f'document.querySelectorAll({json.dumps(row + ".fix")}).length')
    for i in range(places):
        page.eval('document.querySelector("#layout-mep-points .mep-shown-place")?.remove()')
        page.eval(f'document.querySelectorAll({json.dumps(row)})[{i}].click()')
        page.wait(_marked_in_view('#layout-mep-points .mep-shown-place, #layout-mep-points .mep-selected'), 3, f'吊顶水电第 {i + 1} 条看不到对应位置')
    return f'{warnings} 条布置提醒、{places} 条水电核查（其中要处理 {fix}），条条点得到位置'


def hold(page: Page, group: int, n: int) -> None:
    """Pick up the n-th material (or lamp) of the first or second group on the dock."""
    page.click(f'.dock-group:nth-child({group}) .mat-swatch:nth-child({n}) .mat-pick')
    page.wait(f'document.querySelector(".dock-group:nth-child({group}) .mat-swatch:nth-child({n})").classList.contains("is-held")', 3, '拿起材料')


def point_in(page: Page, element: str, what: str) -> list[float]:
    """A place on the screen where a click really lands on this shape, as far inside it as a coarse grid allows."""
    at = page.eval(f'''(()=>{{const el={element},b=el.getBoundingClientRect(),hit=(x,y)=>document.elementFromPoint(x,y)===el;
      let best=null;for(let i=1;i<16;i++) for(let k=1;k<16;k++){{const x=b.x+b.width*i/16,y=b.y+b.height*k/16;if(!hit(x,y)) continue;
        let free=0;while(free<70&&[[1,0],[-1,0],[0,1],[0,-1]].every(([u,v])=>hit(x+u*free,y+v*free))) free+=7;
        if(!best||free>best[2]) best=[x,y,free];}}
      return best&&best.slice(0,2);}})()''')
    if not at:
        raise StepError(f'{what}点不到')
    return at


def touch_floor(page: Page, name: str) -> str:
    """Click the floor of the first room of that name, at a point that really belongs to it. -> its id"""
    room = page.eval(f'Quote.figures().rooms.find(r=>r.name.includes({json.dumps(name)})&&r.measured>3).id')
    page.mouse(*point_in(page, f'document.querySelector(`[data-floor="{room}"]`)', f'{name}的地面'))
    time.sleep(0.45)
    return room


def touch_wall(page: Page, where: str) -> str:
    """Click the longest wall that fits `where` (a condition on the face f). -> its id"""
    face, x, y = page.eval(f'''(()=>{{const f=Quote.figures().faces.filter(f=>({where})&&document.querySelector(`[data-face="${{f.id}}"]`)).sort((a,b)=>b.length-a.length)[0];
      const el=document.querySelector(`[data-face="${{f.id}}"]`),b=el.getBoundingClientRect(),n=el.getTotalLength(),m=el.getScreenCTM();
      for(const t of [.5,.3,.7,.2,.8]){{const p=el.getPointAtLength(n*t).matrixTransform(m);if(document.elementFromPoint(p.x,p.y)===el) return [f.id,p.x,p.y];}}
      return [f.id,0,0];}})()''')
    if not x:
        raise StepError('这面墙点不到')
    page.mouse(x, y)
    time.sleep(0.45)
    return face


def task_finish(page: Page, drawing: str) -> str:
    load(page, drawing)
    press_next(page, 'wall')
    press_next(page, 'layout')
    page.wait(f'{COUNT_ITEMS}>0&&!document.getElementById("next-step").disabled', 40, '自动布置')
    press_next(page, 'finish', 40)
    page.wait('document.querySelectorAll(".finish-face").length>8', 15, '墙面可以点选')
    row = lambda key: page.eval(f'Quote.figures().rows.filter(r=>r.key.split("@")[0]==="{key}").reduce((s,r)=>s+r.qty,0)')
    settle = lambda what, js: page.wait(js, 6, what)
    # a floor: one touch lays it, undo takes it back
    before = row('living_floor')
    hold(page, 1, 5)
    room = touch_floor(page, '厅')
    settle('客厅换成木地板', 'Quote.figures().rows.some(r=>r.key==="living_wood"&&r.used&&r.qty>3)')
    area = page.eval(f'Quote.figures().rooms.find(r=>r.id==={json.dumps(room)}).area')
    if abs(before - row('living_floor') - area) > 0.02 or abs(row('living_wood') - area) > 0.02:
        raise StepError(f'换地面后数量不对：{before} → {row("living_floor")}，木地板 {row("living_wood")}，房间 {area}')
    page.key('Escape')
    page.click('#stage-undo')
    settle('撤销地面', f'Math.abs(Quote.figures().rows.find(r=>r.key==="living_floor").qty-{before})<.02')
    # a wall: touching it opens the elevation, pulling the edge changes how much is tiled
    face = touch_wall(page, 'f.mat==="tile"&&f.length>1.2&&!f.doors.length&&!f.windows.length')
    page.wait('document.querySelector("#finish-card .ele-handle")', 4, '墙的立面')
    figure = f'Quote.figures().faces.find(f=>f.id==={json.dumps(face)})'
    was = page.eval(f'[{figure}.net,{figure}.height,document.querySelector("#finish-card .card-figure").textContent]')
    x, y = page.spot('#finish-card .ele-handle')
    page.drag([x, y], [x, y + 60])
    settle('贴砖高度跟着拖动改变', f'{figure}.height<{was[1]}-.3&&{figure}.net<{was[0]}-.3')
    now = page.eval(f'[{figure}.net,document.querySelector("#finish-card .card-figure strong").textContent]')
    if abs(float(now[1].split()[0]) - now[0]) > 0.02:
        raise StepError(f'立面上写 {now[1]}，报价里是 {now[0]}')
    page.click('#finish-card .card-close')
    # painting: a wall material on the middle of a room does all its walls, a price belongs to the material
    hold(page, 2, 5)
    room = touch_floor(page, '厅')
    settle('整间墙一起刷', f'Quote.figures().faces.filter(f=>f.room==={json.dumps(room)}).every(f=>f.mat==="panel")&&Quote.figures().rows.some(r=>r.key==="panel"&&r.used)')
    page.key('Escape')
    plain_words(page, '#finish-dock, #finish-controls, #finish-card')
    # ceiling: a band for one room, drawn and counted as chosen; a row of lamps
    press_next(page, 'ceiling')
    time.sleep(0.5)
    hold(page, 1, 2)
    x, y = point_in(page, '[...document.querySelectorAll("#layout-zones-overlay [data-zone]")].find(e=>/厅/.test(e.dataset.zone))', '客厅')
    page.mouse(x, y)
    page.wait('ProductionWorkflow.serialize().mep.spec.ceilings.some(c=>/厅/.test(c.name)&&c.kind==="band")', 4, '换成边吊')
    lamps = 'ProductionWorkflow.serialize().mep.spec.terminals.filter(t=>t.device_type==="downlight").length'
    had = page.eval(lamps)
    hold(page, 2, 3)
    page.drag([x - 60, y], [x + 60, y])
    page.wait(f'{lamps}>={had + 2}', 4, '一排筒灯')
    plain_words(page, '#finish-dock, #finish-controls')
    return f'地面、墙面、吊顶都能直接在图上改，数量跟着变（墙 {was[0]:.2f} → {now[0]:.2f} ㎡，筒灯 +{page.eval(lamps) - had}）'


def task_quote(page: Page, drawing: str) -> str:
    """A finished design with furniture, several schemes in one file: choose one, get the quotation, price it, export it."""
    from io import BytesIO
    from openpyxl import load_workbook
    page.eval('(()=>{window.__saved=[];window.download=(d,n)=>{const r=new FileReader();r.onload=()=>window.__saved.push([n,r.result]);r.readAsDataURL(new Blob([d]));};})()')
    page.eval('openFile(new File(["x"],"方案.dwg"))')
    if not page.eval('/另存为/.test(document.getElementById("status").textContent)&&!document.getElementById("launch-note").hidden'):
        raise StepError('拖进 DWG 没有告诉人怎么办')
    page.eval('document.getElementById("file").click=()=>{}')
    page.click('#quote-empty')
    path = NEW / '四個小改動設計.dxf'
    page.upload('#file', path)
    page.wait('!document.getElementById("sheet-picker").hidden', 30, '列出每张平面')
    plans = page.eval('document.querySelectorAll(".sheet-choice").length')
    if plans != 5:
        raise StepError(f'这份图有 5 张平面，只列出 {plans} 张')
    page.click('.sheet-choice:nth-child(2)')
    page.wait('!state.busy&&document.querySelectorAll(".quote-row").length>15', 60, '算出报价')
    time.sleep(0.6)
    plain_words(page, '.quote-row, .quote-warn, .quote-good')
    gaps = page.eval('Quote.openGaps().length')
    page.click('.quote-row[data-key="living_floor"] .price-tag')
    page.eval('(()=>{const i=document.querySelector(".quote-row .figure-input");i.value="55";i.dispatchEvent(new KeyboardEvent("keydown",{key:"Enter"}))})()')
    page.wait('/合计/.test(document.getElementById("quote-total").textContent)', 4, '填单价后有合计')
    rows = page.eval('Quote.figures().rows.filter(r=>r.used).map(r=>[r.place,r.name,r.qty])')
    page.click('#quote-export')
    name, data = page.wait('window.__saved.length&&window.__saved[0]', 15, '导出报价单')
    book = load_workbook(BytesIO(base64.b64decode(data.split(',', 1)[1])), data_only=True)
    table = [r for r in book.worksheets[0].iter_rows(min_row=4, values_only=True) if isinstance(r[0], int)]
    if [(r[2], r[3], r[5]) for r in table] != [tuple(r) for r in rows]:
        raise StepError('Excel 里的数量和屏幕上不一样')
    total = next(r[7] for r in book.worksheets[0].iter_rows(values_only=True) if r[0] == '材料合计')
    tiles = sum(r[5] * 55 for r in table if r[3] == '地砖（800×800）')
    if abs(total - tiles) > 0.05 or not name.endswith('.xlsx'):
        raise StepError(f'Excel 合计 {total}，应为 {tiles:.2f}')
    return f'{plans} 张平面自动分开，{len(rows)} 项数量，漏算提醒 {gaps} 处，Excel 合计 {total:.2f} 元'


TASKS = {'next': task_next, 'auto': task_auto, 'frame': task_frame, 'finish': task_finish, 'quote': task_quote, 'issue': task_issue, 'keep': task_keep, 'save': task_save, 'wall': task_wall, 'door': task_door, 'area': task_area, 'same': task_same, 'undo': task_undo}


def run(drawing: str, tasks: list[str]) -> list[tuple[str, str, bool, float, str]]:
    out = []
    for name in tasks:
        t0 = time.monotonic()
        with Session() as session:
            page = session.page()
            try:
                note = TASKS[name](page, drawing)
                if page.errors:
                    raise StepError(f'script error: {page.errors[0][:300]}')
                ok = True
            except (StepError, RuntimeError, TimeoutError) as exc:
                ok, note = False, str(exc)[:400]
            try:
                page.shot(SHOTS / f'{drawing}_{name}{"" if ok else "_FAIL"}.png')
            except Exception:
                pass
        out.append((drawing, name, ok, time.monotonic() - t0, note))
        print(f'[{"PASS" if ok else "FAIL"}] {name:<8} {drawing:<14} {out[-1][3]:5.1f}s  {note}', flush=True)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--all', action='store_true')
    parser.add_argument('--new', action='store_true', help='the seven reference plans outside the correction set')
    parser.add_argument('--task', choices=TASKS, action='append')
    parser.add_argument('--jobs', type=int, default=2, help='drawings at the same time (default 2)')
    parser.add_argument('--drawing', action='append')
    args = parser.parse_args()
    known = sorted(p.stem for p in DRAWINGS.glob('*.dxf')) if args.all else []
    drawings = args.drawing or [*known, *(NEW_DRAWINGS if args.new or args.all else ())] or [QUICK]
    tasks = args.task or list(TASKS)
    once = [t for t in tasks if t == 'quote'] if len(drawings) > 1 else []            # brings its own drawing
    tasks = [t for t in tasks if t not in once]
    with ThreadPoolExecutor(args.jobs) as pool:                                    # more would only measure a starved machine
        rows = [r for part in pool.map(lambda job: run(*job), [*((d, tasks) for d in drawings if tasks), *((QUICK, once),) * bool(once)]) for r in part]
    failed = [r for r in rows if not r[2]]
    print(f'\n{len(rows) - len(failed)} / {len(rows)} PASS' + ('' if failed else ' - ALL ACCEPTANCE TASKS PASSED'))
    raise SystemExit(1 if failed else 0)


if __name__ == '__main__':
    main()
