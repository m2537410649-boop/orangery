"""寫 Excel（openpyxl）。"""
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

HEAD = PatternFill('solid', fgColor='DDEBF7'); BEST = PatternFill('solid', fgColor='E2EFDA'); NOTE = PatternFill('solid', fgColor='FFF2CC')
THIN = Side(style='thin', color='BFBFBF'); BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


class Book:
    def __init__(self):
        self.wb = Workbook(); self.first = True

    def sheet(self, title, header, rows, widths=None, title_line=None, fill_col=None, num_fmt='0.00'):
        ws = self.wb.active if self.first else self.wb.create_sheet()
        self.first = False; ws.title = title; r0 = 1
        if title_line:
            ws.cell(1, 1, title_line).font = Font(bold=True, size=13); r0 = 3
        for j, h in enumerate(header, 1):
            c = ws.cell(r0, j, h); c.font = Font(bold=True); c.fill = HEAD; c.border = BOX; c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        for i, row in enumerate(rows, r0 + 1):
            for j, v in enumerate(row, 1):
                c = ws.cell(i, j, v); c.border = BOX; c.alignment = Alignment(vertical='center', wrap_text=isinstance(v, str) and len(v) > 18)
                if isinstance(v, float): c.number_format = num_fmt
                if fill_col and j in fill_col: c.fill = fill_col[j]
        for j, w in enumerate(widths or [], 1): ws.column_dimensions[get_column_letter(j)].width = w
        ws.freeze_panes = ws.cell(r0 + 1, 1)
        return ws

    def save(self, path): self.wb.save(path); return path
