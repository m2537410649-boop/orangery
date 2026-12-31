"""Prices that are typed once and kept for every later project, and the quotation as an Excel workbook.

The workbook is read on phones and in chat previews that do not calculate, so every formula is written together with
its result.
"""
from __future__ import annotations

from io import BytesIO
import json
import math
import re
import threading
import time
from typing import Any
import zipfile

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from project_store import _json, _write, root
from recognition import DrawingError

PRICE_FILE = '报价单价.json'
MAX_ROWS, MAX_PRICE = 300, 1e7
FONT = '黑体'
THIN = Border(*[Side(style='thin', color='BFBFBF')] * 4)
HEAD, SUM = PatternFill('solid', fgColor='E8EEF5'), PatternFill('solid', fgColor='F6F1E7')
_LOCK = threading.Lock()


def _number(value: Any, high: float = MAX_PRICE) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value <= high
    return float(value) if ok else None


def load_prices(_: Any = None) -> dict[str, Any]:
    try:
        saved = json.loads((root() / PRICE_FILE).read_text(encoding='utf-8'))
        prices = {str(k)[:60]: n for k, v in saved['prices'].items() if (n := _number(v)) is not None}
        return {'prices': prices, 'perSquare': _number(saved.get('perSquare'))}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {'prices': {}, 'perSquare': None}


def save_prices(data: Any) -> dict[str, Any]:
    """{'prices': {key: number or null}, 'perSquare'?} is laid over what is known; null forgets a price."""
    if not isinstance(data, dict) or not isinstance(data.get('prices') or {}, dict):
        raise DrawingError('单价无效。')
    with _LOCK:
        known = load_prices()
        for key, value in list((data.get('prices') or {}).items())[:MAX_ROWS]:
            if (number := _number(value)) is None:
                known['prices'].pop(str(key)[:60], None)
            else:
                known['prices'][str(key)[:60]] = number
        if 'perSquare' in data:
            known['perSquare'] = _number(data['perSquare'])
        root().mkdir(parents=True, exist_ok=True)
        _write(root() / PRICE_FILE, _json(known))
    return known


class _Sheet:
    def __init__(self, ws: Any, widths: list[float]) -> None:
        self.ws, self.results = ws, {}
        for n, width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(n)].width = width
        ws.page_setup.orientation, ws.page_setup.paperSize = 'portrait', 9
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_options.horizontalCentered = True

    def put(self, row: int, col: int, value: Any, *, bold: bool = False, fill: Any = None, align: str = 'center', fmt: str = '',
            size: float = 10.5, border: bool = True, result: Any = None) -> None:
        cell = self.ws.cell(row, col)
        cell.value = value
        if isinstance(value, str) and result is None:
            cell.data_type = 's'                                         # a name that starts with "=" stays a name
        if result is not None:
            self.results[cell.coordinate] = result
        cell.font = Font(name=FONT, size=size, bold=bold)
        cell.alignment = Alignment(horizontal=align, vertical='center', wrap_text=True)
        if border:
            cell.border = THIN
        if fill:
            cell.fill = fill
        if fmt:
            cell.number_format = fmt

    def head(self, row: int, titles: list[str]) -> None:
        for n, title in enumerate(titles, 1):
            self.put(row, n, title, bold=True, fill=HEAD)
        self.ws.freeze_panes = self.ws.cell(row + 1, 1)
        self.ws.print_title_rows = f'{row}:{row}'


def _with_results(content: bytes, sheets: list[_Sheet]) -> bytes:
    """Write each formula's result beside it; openpyxl leaves that to the program that opens the file."""
    out = BytesIO()
    with zipfile.ZipFile(BytesIO(content)) as src, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info)
            hit = re.fullmatch(r'xl/worksheets/sheet(\d+)\.xml', info.filename)
            if hit and (results := sheets[int(hit[1]) - 1].results):
                def fill(m: re.Match[str]) -> str:
                    if m[1] not in results:
                        return m[0]
                    value = results[m[1]]
                    attrs = re.sub(r'\s+t="\w+"', '', m[2]) + (' t="str"' if isinstance(value, str) else '')
                    return f'<c r="{m[1]}"{attrs}>{m[3]}<v>{value}</v></c>'
                data = re.sub(r'<c r="([A-Z]+\d+)"([^>]*)>(<f>.*?</f>)<v\s*(?:/>|></v>)</c>', fill, data.decode('utf-8')).encode('utf-8')
            dst.writestr(info, data)
    return out.getvalue()


def _bill_sheet(sheet: _Sheet, name: str, rows: list[dict[str, Any]], package: dict[str, Any] | None, remark: str) -> None:
    ws, priced = sheet.ws, any(r['price'] is not None for r in rows)
    ws.merge_cells('A1:I1')
    sheet.put(1, 1, f'{name} 硬装报价单', bold=True, size=16, border=False)
    ws.row_dimensions[1].height = 32
    ws.merge_cells('A2:I2')
    sheet.put(2, 1, time.strftime('%Y 年 %m 月 %d 日').replace(' 0', ' ') + (f'    {remark}' if remark else ''), align='left', size=10, border=False)
    sheet.head(3, ['序号', '类别', '位置', '材料名称', '单位', '数量', '单价（元）', '金额（元）', '备注'])
    first, total = 4, 0.0
    for n, r in enumerate(rows, 1):
        at, amount = n + 3, round(r['qty'] * r['price'], 2) if r['price'] is not None else ''
        total += amount or 0
        for col, value in enumerate((n, r['group'], r['place'], r['name'], r['unit']), 1):
            sheet.put(at, col, value, align='left' if col == 4 else 'center')
        sheet.put(at, 6, r['qty'], fmt='0.##' if r['qty'] % 1 else '0')
        sheet.put(at, 7, r['price'], fmt='#,##0.00')
        sheet.put(at, 8, f'=IF(G{at}="","",ROUND(F{at}*G{at},2))', fmt='#,##0.00', result=amount)
        sheet.put(at, 9, r['note'], align='left', size=9)
    at = first + len(rows)
    lines = [('材料合计', f'=SUM(H{first}:H{at - 1})', round(total, 2))] if priced or not package else []
    if package:
        lines.append((f'套餐：{package["price"]:g} 元/平方米 × {package["area"]:g} 平方米', f'=ROUND({package["price"]!r}*{package["area"]!r},2)',
                      round(package['price'] * package['area'], 2)))
        if priced:
            lines.append(('总计', f'=H{at}+H{at + 1}', round(total + package['price'] * package['area'], 2)))
    for k, (title, formula, result) in enumerate(lines):
        for col in range(1, 10):
            sheet.put(at + k, col, None, fill=SUM)
        sheet.put(at + k, 1, title, bold=True, fill=SUM, align='right')
        ws.merge_cells(start_row=at + k, start_column=1, end_row=at + k, end_column=7)
        sheet.put(at + k, 8, formula, bold=True, fill=SUM, fmt='#,##0.00', result=result)


def _room_sheet(sheet: _Sheet, rooms: list[dict[str, Any]]) -> None:
    sheet.head(1, ['房间', '面积（平方米）', '周长（米）', '数字来源'])
    for at, r in enumerate(rooms, 2):
        sheet.put(at, 1, r['name'], align='left')
        sheet.put(at, 2, r['area'], fmt='0.00')
        sheet.put(at, 3, r['perimeter'], fmt='0.00')
        sheet.put(at, 4, r['source'], align='left', size=9)
    end = len(rooms) + 1
    sheet.put(end + 1, 1, '合计', bold=True, fill=SUM)
    sheet.put(end + 1, 2, f'=SUM(B2:B{end})', bold=True, fill=SUM, fmt='0.00', result=round(sum(r['area'] for r in rooms), 2))
    for col in (3, 4):
        sheet.put(end + 1, col, None, fill=SUM)


def _basis_sheet(sheet: _Sheet, rows: list[dict[str, Any]]) -> None:
    sheet.head(1, ['项目', '房间', '数量', '单位', '怎么算的'])
    at = 2
    for r in rows:
        for b in r['basis'] or [{'name': '', 'qty': r['qty'], 'how': '手动填写'}]:
            sheet.put(at, 1, f'{r["place"]} {r["name"]}', align='left')
            sheet.put(at, 2, b['name'])
            sheet.put(at, 3, b['qty'], fmt='0.##' if b['qty'] % 1 else '0')
            sheet.put(at, 4, r['unit'])
            sheet.put(at, 5, b['how'] or '房间面积', align='left', size=9)
            at += 1


def _clean(data: Any) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None, str]:
    if not isinstance(data, dict) or not isinstance(data.get('rows'), list) or not isinstance(data.get('rooms'), list):
        raise DrawingError('报价数据无效。')
    text = lambda row, key, size=60: str(row.get(key) or '')[:size]
    rows = []
    for r in data['rows'][:MAX_ROWS]:
        if (qty := _number(r.get('qty'))) is None:
            raise DrawingError(f'「{text(r, "place")}{text(r, "name")}」的数量无效。')
        basis = [{'name': text(b, 'name'), 'qty': _number(b.get('qty')) or 0.0, 'how': text(b, 'how', 200)} for b in (r.get('basis') or [])[:100]]
        rows.append({'group': text(r, 'group'), 'place': text(r, 'place'), 'name': text(r, 'name'), 'unit': text(r, 'unit', 12), 'qty': qty,
                     'price': _number(r.get('price')), 'note': text(r, 'note', 200), 'basis': basis})
    if not rows:
        raise DrawingError('报价单里还没有项目。')
    rooms = [{'name': text(r, 'name'), 'area': _number(r.get('area')) or 0.0, 'perimeter': _number(r.get('perimeter')) or 0.0,
              'source': text(r, 'source')} for r in data['rooms'][:MAX_ROWS]]
    price, area = (_number((data.get('package') or {}).get(k)) for k in ('price', 'area'))
    return text(data, 'name') or '项目', rows, rooms, {'price': price, 'area': area} if price and area else None, text(data, 'remark', 120)


def workbook(data: Any) -> bytes:
    """{'name', 'rows': [{group, place, name, unit, qty, price, note, basis}], 'rooms', 'package'?, 'remark'?} -> .xlsx"""
    name, rows, rooms, package, remark = _clean(data)
    wb = Workbook()
    first = wb.active
    first.title = '硬装报价单'
    sheets = [_Sheet(first, [6, 11, 12, 24, 9, 10, 12, 14, 34]), _Sheet(wb.create_sheet('各房间面积'), [20, 16, 14, 26]),
              _Sheet(wb.create_sheet('计算过程'), [30, 18, 11, 9, 58])]
    _bill_sheet(sheets[0], name, rows, package, remark)
    _room_sheet(sheets[1], rooms)
    _basis_sheet(sheets[2], rows)
    out = BytesIO()
    wb.save(out)
    return _with_results(out.getvalue(), sheets)
