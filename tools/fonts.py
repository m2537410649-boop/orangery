"""Generated DXFs use 黑体 (simhei.ttf / SimHei), including default styles and block text.

SHX fonts are missing in the user's AutoCAD for Mac. Normalise generated copies only;
shape-file records used by complex linetypes are geometry, not text styles.
"""
import re

NAME = 'HZ'
FONT = 'simhei.ttf'
FAMILY = 'SimHei'
INLINE_FONT = re.compile(r'(?<!\\)\\[fF]([^;]*);')
TEXT_TYPES = ('TEXT', 'MTEXT', 'ATTRIB', 'ATTDEF')


def style(doc, name=NAME):
    """Set every text style to 黑体 and remove conflicting MTEXT font families.
    Setting HZ alone missed new text that defaults to Standard and styles imported on merge.
    """
    if name not in doc.styles: doc.styles.new(name)
    for st in doc.styles:
        if st.is_shape_file: continue
        st.dxf.font = FONT; st.dxf.bigfont = ''
        st.set_extended_font_data(FAMILY)
    doc.header['$TEXTSTYLE'] = name
    for e in doc.entitydb.values():
        if e.is_alive and e.dxftype() == 'MTEXT':
            def font(m):
                flags = m[1].partition('|')[2]
                return '\\f' + FAMILY + ('|' + flags if flags else '') + ';'
            e.text = INLINE_FONT.sub(font, e.text)
    return name


def problems(doc):
    """Machine-checkable text problems, including nested blocks and unused text styles."""
    out = []
    for st in doc.styles:
        if st.is_shape_file: continue
        font = st.dxf.get('font', '').replace('\\', '/').rsplit('/', 1)[-1]
        family = st.get_extended_font_data()[0]
        if font.casefold() != FONT or st.dxf.get('bigfont', '') or family.casefold() != FAMILY.casefold():
            out.append(dict(kind='font', style=st.dxf.name, font=st.dxf.get('font', ''), bigfont=st.dxf.get('bigfont', ''), family=family))
    for e in doc.entitydb.values():
        if not e.is_alive or e.dxftype() not in TEXT_TYPES: continue
        name = e.dxf.get('style', 'Standard')
        if name not in doc.styles: out.append(dict(kind='missing_style', handle=e.dxf.handle, style=name))
        if e.dxftype() == 'MTEXT':
            for m in INLINE_FONT.finditer(e.text):
                if m[1].partition('|')[0].casefold() != FAMILY.casefold():
                    out.append(dict(kind='inline_font', handle=e.dxf.handle, font=m[1]))
    return out
