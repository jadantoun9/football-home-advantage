"""Shared look for the report and the slides (fonts, colours, paragraph styles, tables)."""

from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, Table, TableStyle

FONT_DIR = Path("/System/Library/Fonts/Supplemental")
for name, file in [("Sans", "Arial.ttf"), ("Sans-Bold", "Arial Bold.ttf"), ("Sans-Italic", "Arial Italic.ttf"),
                   ("Sans-BoldItalic", "Arial Bold Italic.ttf")]:
    pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / file)))
pdfmetrics.registerFontFamily("Sans", normal="Sans", bold="Sans-Bold", italic="Sans-Italic",
                              boldItalic="Sans-BoldItalic")

INK = colors.HexColor("#111827")
BODY = colors.HexColor("#374151")
MUTED = colors.HexColor("#6b7280")
ACCENT = colors.HexColor("#0f4c81")
ORANGE = colors.HexColor("#e07b39")
GREEN = colors.HexColor("#2e8b57")
TINT = colors.HexColor("#eef4fb")
RULE = colors.HexColor("#e5e7eb")
ZEBRA = colors.HexColor("#f8fafc")


def style(name, size, leading, font="Sans", color=BODY, **kw):
    return ParagraphStyle(name, fontName=font, fontSize=size, leading=leading, textColor=color, **kw)


def P(text, s):
    return Paragraph(text, s)


def esc(value):
    return escape("" if value is None else str(value))


def table(header, rows, widths, s_cell, s_head, zebra=True, pad=3, valign="TOP", bold_first=False):
    """A light table: tinted header, thin rules, zebra rows. Cells may be strings or Paragraphs."""
    def cell(v, st):
        return v if hasattr(v, "wrap") else Paragraph(esc(v), st)
    data = [[cell(h, s_head) for h in header]]
    for r in rows:
        data.append([cell(v, s_cell) for v in r])
    t = Table(data, colWidths=widths, repeatRows=1)
    st = [
        ("VALIGN", (0, 0), (-1, -1), valign),
        ("BACKGROUND", (0, 0), (-1, 0), TINT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, ACCENT),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE),
        ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), pad), ("BOTTOMPADDING", (0, 0), (-1, -1), pad),
    ]
    if zebra:
        for i in range(2, len(data), 2):
            st.append(("BACKGROUND", (0, i), (-1, i), ZEBRA))
    t.setStyle(TableStyle(st))
    return t


def callout(flowable_rows, width, bg=TINT, bar=ACCENT, pad=9):
    """A tinted box with a coloured bar on the left."""
    t = Table([[f] for f in flowable_rows], colWidths=[width])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("LINEBEFORE", (0, 0), (0, -1), 3, bar),
                           ("LEFTPADDING", (0, 0), (-1, -1), 12), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                           ("TOPPADDING", (0, 0), (0, 0), pad), ("BOTTOMPADDING", (0, -1), (-1, -1), pad),
                           ("TOPPADDING", (0, 1), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -2), 2)]))
    return t
