"""What the drafting tools report, in the words of the person who has to act on it.

The generators log for their developer: coordinates, handles, English type names, mixed scripts. The drawing set needs a
short list a designer can work through: which sheet, which room, what is missing, what to do. Lines nobody has to act on
are dropped, repeated ones are counted, anything unknown still comes through (cleaned up, never hidden).
"""
from __future__ import annotations

from collections import OrderedDict
import re

TYPE_NAMES = {
    'bed': '床', 'bed set': '床组', 'sofa': '沙发', 'sofa (L / with table)': '转角沙发', 'coffee table': '茶几',
    'dining set': '餐桌椅', 'desk': '书桌', 'desk set': '书桌组', 'wardrobe': '衣柜', 'cabinet': '柜子',
    'tv cabinet': '电视柜', 'shoe cabinet': '鞋柜', 'bookcase': '书柜', 'nightstand': '床头柜', 'counter': '厨房台面',
    'stove': '灶具', 'fridge': '冰箱', 'sink': '水槽', 'toilet': '马桶', 'basin': '洗手盆', 'shower': '淋浴区',
    'bathtub': '浴缸', 'washing machine': '洗衣机', 'armchair': '单人沙发', 'lounge set': '休闲桌椅',
    # what the drawing check reads back from the finished sheet (tools/model.py)
    'low cabinet': '矮柜', 'tall cabinet': '高柜', 'kitchen counter': '橱柜', 'sideboard': '餐边柜', 'dining table': '餐桌',
    'chair / stool': '椅凳', 'mop sink': '拖把池', 'shower / wet area': '淋浴区', 'tub': '浴缸', 'washer': '洗衣机', 'unknown': '家具',
}

_T = '檢門窗牆櫃檯擋離淨寬鎖側邊開關燈帶圖標註線層獨立沒畫對單雙臥廳廚衛陽臺間總閥熱點軸尺寸規則確認選擇與來來無為這樣個們過達進還後從裡會發現問題請處於輸寫讀組織經驗參數補齊種類號碼給據據計劃設計規範說話長掛機風口衝突調條電視書燈頂貼臉護種電氣嵌線內徑門檻儲藏餐桌飯樓梯達標順應該義務須項頁類變動產業殼體邊緣聯連繫統標題報佈歷審議論詢證訪談測試驗誤錯覆蓋裝飾鏡鋪鋼鋁銅漆塗膠粘縫隙縮放'
_S = '检门窗墙柜台挡离净宽锁侧边开关灯带图标注线层独立没画对单双卧厅厨卫阳台间总阀热点轴尺寸规则确认选择与来来无为这样个们过达进还后从里会发现问题请处于输写读组织经验参数补齐种类号码给据据计划设计规范说话长挂机风口冲突调条电视书灯顶贴脸护种电气嵌线内径门槛储藏餐桌饭楼梯达标顺应该义务须项页类变动产业壳体边缘联连系统标题报布历审议论询证访谈测试验误错覆盖装饰镜铺钢铝铜漆涂胶粘缝隙缩放'
_MAP = str.maketrans({t: s for t, s in zip(_T, _S) if t != s} | {'裝': '装', '線': '线', '鋼': '钢'})
_EXTRA = str.maketrans('並佔兩則創區協卻圍場塊壓實將導幾廁張應戶換構擴斷時暫東權決準潔濕為爐狀現環產異當盤稱範節簡細終絕繪續腳舊蓋補複見觀記許評試誰貨責費資質軟較輕轉遠適釋疊鉸鏈隨雜預頭額顏飄馬麼壞廢紅藍綠黃規鐵乾係俱備兒別刪圓夾寶師彎掃採敗桿橫檔櫥欄煙盞積築簾約紙結絲綁編著製覽詳豎錄閉際顯餘併傳優冊凍剛國學寧屬庫廠強態憶損撐曬橋況溫滿礙簽級網緊脹虛訂詞識讓購輪辦針錶領駁龍',
                       '并占两则创区协却围场块压实将导几厕张应户换构扩断时暂东权决准洁湿为炉状现环产异当盘称范节简细终绝绘续脚旧盖补复见观记许评试谁货责费资质软较轻转远适释叠铰链随杂预头额颜飘马么坏废红蓝绿黄规铁干系具备儿别删圆夹宝师弯扫采败杆横档橱栏烟盏积筑帘约纸结丝绑编着制览详竖录闭际显余并传优册冻刚国学宁属库厂强态忆损撑晒桥况温满碍签级网紧胀虚订词识让购轮办针表领驳龙')


def simplified(text: str) -> str:
    return text.translate(_MAP).translate(_EXTRA)


def _type(name: str) -> str:
    return TYPE_NAMES.get(name.strip(), simplified(name.strip()))


def plain_todo(raw: str) -> list[dict[str, str]]:
    """Raw 待确认 lines -> [{'sheet', 'text'}], grouped, in sheet order."""
    out: list[dict[str, str]] = []
    groups: 'OrderedDict[tuple[str, str], list[str]]' = OrderedDict()
    missing: set[tuple[str, str]] = set()
    add = lambda sheet, text: out.append({'sheet': sheet, 'text': text})
    group = lambda sheet, key, value: groups.setdefault((sheet, key), []).append(value)
    for line in raw.splitlines():
        m = re.match(r'\[(.+?)\]\s*(.*)', line.strip())
        if not m:
            continue
        sheet, body = m[1], m[2].strip()
        if sheet == '附加输出' and body.startswith('面积图：'):
            continue
        if m := re.match(r'[+\-*]?\s*(.+?) zone ([\d.]+) m2: 待定', body):
            group(sheet, '这些房间有一块吊顶没有标高，请在图上补：', f'{m[1]}（{float(m[2]):g} ㎡）')
        elif m := re.match(r'x dropped (\w+) (\S+) \(.*?\): (.*)', body):
            group(sheet, '有灯离墙太近，没有画：' if 'wall' in m[3] else '有灯和别的东西冲突，没有画：', m[2])
        elif m := re.match(r'(.+?): \(.*?\) - \[bed ', body):
            group(sheet, '床尾墙留了插座（给电视或书桌用），请确认需要：', m[1])
        elif m := re.match(r'! (.+?)@(\S+) \(.*?\) 插座未落位', body):
            missing.add((m[2], _type(m[1])))
            add(sheet, f'{m[2]}的{_type(m[1])}没有插座，请指定位置')
        elif m := re.match(r'note: (.+?): (.+?) @[\d,.\- ]+後面沒有牆', body):
            if not any(kind == _type(m[2]) for _, kind in missing):
                add(sheet, f'{_type(m[2])}背后没有墙，{simplified(m[1])}插座没有放')
        elif re.match(r'note: 空調方案待核', body):
            add(sheet, '空调方案还没定，空调插座没有画（在「平面布置」的空调方案里选）')
        elif m := re.match(r'note: (.+?)[:：]\s*牆面被到頂櫃擋', body):
            add(sheet, f'{simplified(m[1]).split("（")[0]}插座：墙面被到顶柜挡住，没有放')
        elif m := re.match(r'(\S+) (.+?)（待定） 待定', body):
            group(sheet, '地面材料是系统建议的，请确认：', f'{m[1]} {m[2]}')
        elif m := re.match(r'待核对 (.+?): 用途不明', body):
            group(sheet, '用途不明确，地面没有画：', m[1])
        elif m := re.match(r'待核对 (.+?)/(.+?) 开口 (\d+) 在 .*?门槛石没画', body):
            group(sheet, '这些门洞没有门，门槛石没有画：', f'{m[1]}与{m[2]}之间')
        elif m := re.match(r'(.+?): \(.*?\) gangs \d+', body):
            group(sheet, '开关位置是按门边的墙推算的，请确认：', m[1])
        elif re.match(r'note: 冰箱：家具圖上沒認出', body):
            add(sheet, '图上没有冰箱，冰箱插座没有放；需要的话先在「平面布置」里放一台冰箱')
        elif m := re.match(r'note: \S+ (\S+) (.+?)：控制点未落实', body):
            group(sheet, '这些灯还没有开关，请指定位置：', f'{m[1]}{simplified(m[2])}')
        elif m := re.match(r'note: (.+?): 和(.+?)共用門邊面板', body):
            group(sheet, '这些房间和隔壁共用开关面板，请确认：', f'{m[1]}（与{m[2]}）')
        elif m := re.match(r'note: (.+?): (?:門邊沒有可放的牆|無門)', body):
            group(sheet, '这些房间门边没有能装开关的墙，改由入户面板控制，请确认：', m[1])
        elif re.match(r'note: 檯面插座落在灶後', body):
            add(sheet, '有台面插座落在灶具后面，没有画')
        elif m := re.match(r'note: (\S+?)[:：]?\s*@[\d,.\- ]+後面沒有牆', body):
            if not any(kind == _type(m[1]) for _, kind in missing):
                add(sheet, f'{_type(m[1])}背后没有墙，插座没有放')
        elif re.match(r'(?:note: )?吊[頂顶]有槽', body):
            add(sheet, '吊顶有灯槽：装不装灯带、怎么控制还没定，图上没有画')
        elif m := re.match(r'note: (.+)', body):
            add(sheet, _tidy(m[1]))
        elif '沒給 --inlet' in body or '没给 --inlet' in body:
            add(sheet, '冷热水图没有出；需要的话，在「出图选项」里勾选')
        elif m := re.match(r'⚠ 擋門：(.+?)（(.+?)）', body):
            add(sheet, f'{m[2]}的{_type(m[1])}挡住了门')
        else:
            add(sheet, _tidy(body))
    for (sheet, key), names in groups.items():
        counted = OrderedDict((n, names.count(n)) for n in names)
        add(sheet, key + '、'.join(n if c == 1 else f'{n}（{c} 处）' for n, c in counted.items()))
    order = list(OrderedDict.fromkeys(r['sheet'] for r in out))
    unique = OrderedDict(((r['sheet'], r['text']), r) for r in out if r['text'])
    return sorted(unique.values(), key=lambda r: order.index(r['sheet']))


def _tidy(text: str) -> str:
    text = re.sub(r'[@ ]*\(?-?\d{3,}(?:\.\d+)?,\s*-?\d{3,}(?:\.\d+)?\)?', '', text)           # coordinates
    text = re.sub(r'[（(]?我判[斷断]的?[^（()）]*[)）]?', '', text)
    for name in sorted(TYPE_NAMES, key=len, reverse=True):
        text = re.sub(rf'\b{re.escape(name)}\b', TYPE_NAMES[name], text)
    return re.sub(r'，?待核', '，请确认', simplified(text)).strip(' -:：，')


_SHOWN_LIVE = re.compile(r'^· (擋門扇|擋推拉門|通道 <|床頭靠窗|高柜擋窗|私密房沒有門|沒有素材件|備註)')


def plain_report(raw: str) -> str:
    """What the drafting tool refused or left out, readable; its other remarks are already shown with the furniture."""
    lines = []
    for line in raw.splitlines():
        if line.startswith('布置檢查') or line.startswith('FAIL ') or _SHOWN_LIVE.search(line) or '沒有發現問題' in line:
            continue
        line = re.sub(r'^· FAIL \d+：', '✕ ', line)
        line = re.sub(r'\s*外框 \[.*?\]|（門 \[.*?\]）', '', line)
        line = re.sub(r'_\d+x\d+', '', line)                                  # library piece names carry their size
        lines.append('✕ ' + _tidy(line[2:]) if line.startswith('✕ ') else '· ' + _tidy(line.lstrip('· ')))
    return '\n'.join(l for l in lines if len(l) > 3)
