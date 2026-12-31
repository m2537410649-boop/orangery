"""布置確認與潔具資料契約；草稿不自動變成確認稿。"""
import hashlib,json,math
from pathlib import Path

TYPES={'sink','basin','shower','shower / wet area','bathtub','toilet','washing machine'}


def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def draft(source,win,names,fixtures=(),guessed=False, *, items=None, hvac=None):
    data = {'schema':'cad-layout/1','source_sha256':digest(source),'source_file':str(Path(source).resolve()),
        'win':list(win),'names_origin':'guessed' if guessed else 'drawing',
        'confirmation':{'layout':False,'room_names':False,'by':'','basis':''},
        'rooms':[{'name':n,'seed':list(p)} for n,p in names], 'fixtures':list(fixtures)}
    if items is not None: data['items'] = list(items)
    if hvac is not None: data['hvac'] = hvac
    return data


def load(path,source,require_fixtures=False):
    d=json.loads(Path(path).read_text())
    if d.get('schema')!='cad-layout/1':raise ValueError('布置資料版本須為 cad-layout/1')
    if d.get('source_sha256')!=digest(source):raise ValueError('DXF已改動，舊確認不再有效；請重核布置資料')
    c=d.get('confirmation',{})
    if c.get('layout') is not True or c.get('room_names') is not True or not c.get('by') or not c.get('basis'):
        raise ValueError('布置或房名未經確認，不能出整套；確認依據也要記錄')
    if d.get('names_origin')=='guessed':raise ValueError('房名仍是猜的，請在CAD寫好房名並重新核對')
    if not d.get('rooms') or any(not r.get('name') for r in d['rooms']):raise ValueError('缺已確認房名和定位')
    def point(p):
        if len(p)!=2 or not all(isinstance(v,(int,float)) and math.isfinite(v) for v in p):raise ValueError('布置座標無效')
    w=d.get('win',[])
    if len(w)!=4 or not all(isinstance(v,(int,float)) and math.isfinite(v) for v in w) or w[2]<=w[0] or w[3]<=w[1]:raise ValueError('布置範圍無效')
    for r in d['rooms']:point(r['seed'])
    if require_fixtures and not d.get('fixtures'):raise ValueError('布置資料沒有潔具，不能只畫水源當完成')
    names={r['name'] for r in d['rooms']}
    ids = set()
    def bounds(f):
        if f.get('room') not in names: raise ValueError('房名未明確記錄')
        if len(f.get('box', [])) != 4: raise ValueError('物件要有四角外框')
        for p in f['box']: point(p)
        from shapely.geometry import Polygon
        shape = Polygon(f['box'])
        if not shape.is_valid or shape.area <= 1: raise ValueError('物件外框無效')
        if not all(w[0] <= p[0] <= w[2] and w[1] <= p[1] <= w[3] for p in f['box']):
            raise ValueError('物件不在已確認的布置範圍')
    if 'hvac' in d and d['hvac'] not in ('split', 'central', 'none', 'unknown'):
        raise ValueError('空調方案須為 split / central / none / unknown')
    for f in d.get('items', []):
        if not f.get('id') or f['id'] in ids or not f.get('type'):
            raise ValueError('物件編號缺漏、重複或沒有型別')
        ids.add(f['id'])
        bounds(f)
        if f.get('back') not in (None, 'N', 'E', 'S', 'W'): raise ValueError('物件背向無效')
        if 'tall' in f and type(f['tall']) is not bool: raise ValueError('到頂欄位須為 true 或 false')
    for f in d.get('fixtures',[]):
        if f.get('type') not in TYPES or f.get('room') not in names:raise ValueError('潔具型別或房名未明確記錄')
        if len(f.get('box',[]))!=4:raise ValueError('潔具要有四角外框')
        for p in f['box']:point(p)
        xs=[p[0] for p in f['box']];ys=[p[1] for p in f['box']]
        if max(xs)<=min(xs) or max(ys)<=min(ys):raise ValueError('潔具外框沒有面積')
        if not all(w[0]<=p[0]<=w[2] and w[1]<=p[1]<=w[3] for p in f['box']):raise ValueError('潔具不在已確認的布置範圍')
    return d


def derive(d,source,path):
    """make_set驗證原DXF後，對同步產生的stage1記錄新hash；保留原確認來源。"""
    import copy
    data=copy.deepcopy(d);data['reviewed_source_sha256']=d['source_sha256']
    data['source_sha256']=digest(source);data['source_file']=str(Path(source).resolve())
    Path(path).write_text(json.dumps(data,ensure_ascii=False,indent=2));return data




def model_items(data, dx=0, dy=0):
    """Adapt explicitly placed furniture to the existing generators, without classifying outlines again."""
    out = []
    for f in data['items']:
        b = [[x + dx, y + dy] for x, y in f['box']]
        xs, ys = zip(*b)
        size = sorted((max(xs)-min(xs), max(ys)-min(ys)), reverse=True)
        kind = {'counter': 'kitchen counter'}.get(f['type'], f['type'])
        full = f.get('tall', False)
        out.append({'id': f['id'], 'type': kind, 'room': f['room'], 'box': b,
                    'centre': [(min(xs)+max(xs))/2, (min(ys)+max(ys))/2], 'size': size,
                    'back': f.get('back'), 'squat': bool(f.get('squat')), 'why': '布置規格', 'cabinet': 'full' if full else None,
                    'cabinets': [{'kind': 'full', 'box': b}] if full else []})
    return out


def require_window(data, win):
    if any(abs(a-b) > 1 for a,b in zip(data['win'], win)):
        raise ValueError('圖面範圍與確認的布置資料不一致')


def main():
    import argparse,cad,plan
    ap=argparse.ArgumentParser(description='建立未確認布置資料，不會自動批准')
    ap.add_argument('dxf');ap.add_argument('--win',nargs=4,type=float,required=True)
    ap.add_argument('--fixtures-from',help='讀既有資料中的明確潔具；CAD改過時仍須逐件核對')
    ap.add_argument('--hvac', choices=('split','central','none','unknown'), help='已知空調方案；不沿用舊圖的設備位置')
    ap.add_argument('--out',required=True);a=ap.parse_args()
    if Path(a.out).exists():ap.error('輸出已存在，請換新檔名')
    names=plan.room_names(cad.load(a.dxf),tuple(a.win))
    if not names:ap.error('來源布置圖沒有房名，請先在CAD寫好')
    fixtures=json.loads(Path(a.fixtures_from).read_text()).get('fixtures',[]) if a.fixtures_from else []
    data=draft(a.dxf,a.win,names,fixtures,hvac=a.hvac)
    Path(a.out).write_text(json.dumps(data,ensure_ascii=False,indent=2))
    print(f'未確認草稿：{a.out}；請核房名、潔具和位置，記使用者確認依據；未確認不能出整套')


if __name__=='__main__':main()
