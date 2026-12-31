"""Real browser regression for editing a previously exported set. Uses an isolated Edge/Chrome profile."""
import base64
from io import BytesIO
import json
from pathlib import Path
import sys
import time
from zipfile import ZipFile

from accept_tasks import Session, load, press_next, edit_water_route, hold, touch_floor, QUICK
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'tools'))
from mep_sheets import verify_zip
from test_drawing_quality import marked, opened


def export(page, n):
    page.click('#next-step', '我已核对', 90)
    page.wait(f'window.packs.length==={n}||!state.busy&&document.querySelector("#status").classList.contains("error")', 420, '生成并回读施工图')
    assert page.eval('packs.length') == n, page.status()
    assert page.eval('submitted.length') == n, '下载复用了旧版施工图'
    data = page.eval(f'packs[{n-1}]')
    blob = base64.b64decode(data.split(',', 1)[1])
    with ZipFile(BytesIO(blob)) as z:
        assert z.testzip() is None
        spec = json.loads(z.read('过程文件/mep.data.json'))['spec']
        import openpyxl
        rows = list(openpyxl.load_workbook(BytesIO(z.read('给水工程量.xlsx')), read_only=True).active.values)[1:]
        assert len(rows) == sum(p['system'] in ('cold', 'hot') for p in spec['waterPipes'])
        assert rows and all(row[4] is not None and row[4] > 0 for row in rows), '缺少三维管长'
        floors = z.read('过程文件/log_f.txt').decode('utf-8')
        assert '木地板 工作台所选' in next(line for line in floors.splitlines() if '厅 ' in line), '地面铺装图没有照选定的材料画'
    assert spec == page.eval('submitted.at(-1).spec')
    marked(f'export {n}', opened(blob))
    print(f'[PASS] export {n}: {verify_zip(blob, spec, True)} verified symbols and paths', flush=True)
    return {t['id'] for t in spec['terminals']}


def main():
    with Session() as session:
        page = session.page()
        page.eval("""(()=>{
          window.packs=[];window.submitted=[];
          const send=window.fetch;
          window.fetch=function(url,opts){
            if(url==='/api/workflow-set')submitted.push(JSON.parse(opts.body).mep);
            return send.apply(this,arguments);
          };
          window.download=(data,name)=>{if(!name.endsWith('.zip'))return;
            const r=new FileReader();r.onload=()=>packs.push(r.result);r.readAsDataURL(data);};
        })()""")
        load(page, QUICK)
        page.eval("""(()=>{
          const show = window.Mep3D.loadData.bind(window.Mep3D);
          window.Mep3D.loadData=(d,o)=>{if(d.report) window.__solved=d;return show(d,o);};
        })()""")
        for target in ['wall', 'layout', 'finish']:
            press_next(page, target, 80)
        page.wait('document.querySelectorAll(".finish-face").length>8', 15)
        hold(page, 1, 5)
        touch_floor(page, '厅')
        page.key('Escape')
        for target in ['ceiling', 'mep']:
            press_next(page, target, 80)
        page.wait('/管网已就绪/.test(document.getElementById("status").textContent)', 60)
        press_next(page, 'model', 60)
        press_next(page, 'construction', 60)
        page.click('details.production-files summary', '出图选项')
        page.click('#construction-water-enable')
        first = export(page, 1)
        for target in ['model', 'mep']:
            page.click('#prev-step')
            page.wait(f'ProductionWorkflow.stage()==="{target}"&&!document.getElementById("prev-step").disabled', 10)
        time.sleep(1.6)
        page.click('#layout-mep-points .mep-sys-power:not(.furn-dimmed) circle')
        page.key('Delete')
        ids = 'ProductionWorkflow.serialize().mep.spec.terminals.map(t=>t.id)'
        page.wait(f'{ids}.length==={len(first)-1}', 10, '删除点位')
        remaining = set(page.eval(ids))
        page.wait('/重新算好/.test(document.getElementById("status").textContent)', 60, '更新管网')
        time.sleep(.7)
        page.click('#prev-step')                                        # lamps belong to the ceiling step
        page.wait('ProductionWorkflow.stage()==="ceiling"', 10)
        time.sleep(.7)
        selector = '#layout-mep-points .mep-sys-lighting:not(.furn-dimmed) circle'
        x, y = page.spot(selector)
        lamp = page.eval(f'Number(document.querySelector("{selector}").parentElement.dataset.mep)')
        point = f'ProductionWorkflow.serialize().mep.spec.terminals[{lamp}].p'
        old = page.eval(point)
        page.eval('window.__solved=null')
        page.drag([x, y], [x + 16, y + 8])
        page.wait('window.__solved&&/重新算好/.test(document.getElementById("status").textContent)', 60, '移灯后更新管网')
        moved = page.eval(point)
        assert old != moved
        time.sleep(.7)
        # End the drag with a normal mouse click before selecting the next object.
        page.mouse(x + 16, y + 8)
        press_next(page, 'mep', 30)
        time.sleep(.9)
        target = edit_water_route(page)
        assert target in page.eval('window.__solved.scene.user_routes')
        edited = page.eval('ProductionWorkflow.serialize().mep.spec')
        assert edited['waterPipes'] != page.eval('submitted[0].spec.waterPipes')
        print('[PASS] moved lamp', old, moved, 'and edited water pipe', target, flush=True)
        press_next(page, 'model', 60)
        press_next(page, 'construction', 60)
        assert '下载施工图' not in page.eval('document.getElementById("next-step").textContent')
        second = export(page, 2)
        assert page.eval('submitted[1].spec') == edited
        assert second == remaining and len(first-second) == 1, first-second
        assert not page.errors, page.errors[:1]
        print('[PASS] deleted outlet excluded after re-export', first-second)


if __name__ == '__main__':
    main()
