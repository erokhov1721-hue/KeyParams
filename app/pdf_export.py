"""Страница сравнения, положенная на бумагу.

Печатная версия повторяет страницу целиком и в том же порядке: общие
сведения, диаграммы, стоимость по разделам, сравнение двух объектов. Всё, что
на экране нарисовано полосками — доля раздела, отклонение от базового
проекта, дельта между двумя объектами, — полосками и остаётся: в этих блоках
полоска и есть сообщение, а один столбец цифр читается совсем иначе.

Данные берутся ровно те же, что отдаёт страница (``comparison`` считает их
один раз для обеих), поэтому цифра на экране и цифра в файле разойтись не
могут — включая поправки на НДС и инфляцию, если они включены.
"""

import os
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)
from PIL import Image as PILImage

from . import chart_render, cost_increase, kp_analysis, lbm_compare

# ReportLab's built-in fonts only cover Latin-1 — every label here is
# Russian, so a system Cyrillic-capable TTF must be registered before any
# text is drawn, or Cyrillic characters render as blank boxes. Windows has
# real Arial at this path; the Linux Docker image has no such thing, so it
# sets KEYPARAMS_FONT_DIR to a directory it stages itself with a
# Cyrillic-capable substitute registered under these same two filenames
# (see Dockerfile) — nothing here needs to know which font it actually got.
_FONT_DIR = Path(os.environ.get("KEYPARAMS_FONT_DIR") or r"C:\Windows\Fonts")
_FONTS_REGISTERED = False

# Тот же знак, что в шапке страницы (``static/mr-logo.png``) — не отдельная
# картинка для файла, чтобы лого на экране и в PDF не могли разойтись.
_LOGO_PATH = Path(__file__).resolve().parent / "static" / "mr-logo.png"
_LOGO_HEIGHT = 20.0
_LOGO_READER = None

# Цвета — из светлой темы страницы: она и рассчитана на белый фон.
ACCENT = colors.HexColor("#12705c")
ACCENT_2 = colors.HexColor("#1c9a80")
RED = colors.HexColor("#c62828")
AMBER = colors.HexColor("#9a5b00")
# Смета / прогнозируемое удорожание в сводке по удорожанию — тот же синий и
# фиолетовый, что и на экране (см. style.css, светлая тема: --blue, --purple).
BLUE = colors.HexColor("#1d4ed8")
PURPLE = colors.HexColor("#6d28d9")
INK = colors.HexColor("#13201e")
MUTED = colors.HexColor("#4f625f")
MUTED_2 = colors.HexColor("#6d807d")
GRID = colors.HexColor("#dfe3e2")
TRACK = colors.HexColor("#eef1f0")
HEAD_BG = colors.HexColor("#f4f8f6")
# Заливка таблицы «Стоимость по разделам» — то же ``--heat-savings``, что и
# на экране (см. style.css, светлая тема), не ACCENT: тот на странице значит
# «дешевле» только по историческому совпадению, а этот цвет привязан к
# заливке напрямую (см. comparison.py::_add_heat).
HEAT_SAVINGS = colors.HexColor("#378ade")

ACCENT_COLOR = ACCENT  # прежнее имя: на него мог ссылаться внешний код

CHART_DEFS = [
    ("price_by_year", "Цена работ по году подписания договора"),
    ("price_by_class", "Цена работ по классу жилья"),
    ("price", "Цена работ по проектам"),
    ("price_per_sqm", "Цена за м² по проектам"),
    ("concrete_coefficient", "Коэффициент монолита за общую площадь по СП, м³/м²"),
    ("facade_coefficient", "Коэффициент фасада за общую площадь по СП, м²(фас)/м²"),
    ("rebar_coefficient", "Коэффициент арматуры (средний), кг/м³"),
    ("concrete_materials_per_m3", "Материалы за 1 м³ бетона, ₽/м³"),
    ("concrete_works_per_m3", "СМР за 1 м³ бетона, ₽/м³"),
]

PAGE_SIZE = landscape(A4)
# Справка по одному объекту — не сравнение в несколько колонок, а лист
# фактов друг под другом, и книжная ориентация читается для такого
# документа привычнее альбомной.
PROJECT_PAGE_SIZE = A4
MARGIN = 28


def _ensure_fonts():
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return
    pdfmetrics.registerFont(TTFont("Arial", str(_FONT_DIR / "arial.ttf")))
    pdfmetrics.registerFont(TTFont("Arial-Bold", str(_FONT_DIR / "arialbd.ttf")))
    _FONTS_REGISTERED = True


def _logo_reader():
    global _LOGO_READER
    if _LOGO_READER is None:
        # Овал под буквами в исходном файле — непрозрачный белый, рассчитан
        # на тёмную подложку сайдбара сайта; на белой странице он и так не
        # виден. Но альфа-маска на резкой границе этого овала при масштабе
        # оставляет в PDF тонкий серый ободок — сведено к белому фону
        # заранее, чтобы картинка легла уже непрозрачной, без маски вовсе.
        rgba = PILImage.open(_LOGO_PATH).convert("RGBA")
        flat = PILImage.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.split()[3])
        _LOGO_READER = ImageReader(flat)
    return _LOGO_READER


def _draw_logo(canvas, doc):
    """Значок MR в правом верхнем углу — на каждой странице файла.

    Рисуется поверх готовой страницы, отдельно от потока абзацев и таблиц:
    в правом верхнем углу текста никогда не бывает, так что перекрыть
    содержимое ему нечем ни на одной из страниц.
    """
    reader = _logo_reader()
    width_px, height_px = reader.getSize()
    width = _LOGO_HEIGHT * width_px / height_px
    page_width, page_height = doc.pagesize
    x = page_width - MARGIN - width
    y = page_height - 6 - _LOGO_HEIGHT
    canvas.drawImage(reader, x, y, width=width, height=_LOGO_HEIGHT)


def _styles():
    return {
        "title": ParagraphStyle(
            "title", fontName="Arial-Bold", fontSize=17, leading=21,
            textColor=INK, spaceAfter=4,
        ),
        "heading": ParagraphStyle(
            "heading", fontName="Arial-Bold", fontSize=12, leading=15,
            textColor=INK, spaceBefore=14, spaceAfter=4,
        ),
        "subheading": ParagraphStyle(
            "subheading", fontName="Arial-Bold", fontSize=10, leading=13,
            textColor=INK, spaceBefore=10, spaceAfter=4,
        ),
        "sub": ParagraphStyle(
            "sub", fontName="Arial", fontSize=7.5, leading=10,
            textColor=MUTED, spaceAfter=6,
        ),
        "body": ParagraphStyle("body", fontName="Arial", fontSize=9, leading=12, textColor=INK),
        # Крупная цифра KPI-плитки: leading отдельно от «body» и с запасом
        # (16pt в строке высотой 12pt наезжает на подпись под ней).
        "tile_value": ParagraphStyle(
            "tile_value", fontName="Arial-Bold", fontSize=16, leading=20,
            textColor=INK, spaceAfter=3,
        ),
        "cell": ParagraphStyle("cell", fontName="Arial", fontSize=8, leading=10.5, textColor=INK),
        "cell_label": ParagraphStyle(
            "cell_label", fontName="Arial-Bold", fontSize=8, leading=10.5, textColor=INK,
        ),
        "cell_muted": ParagraphStyle(
            "cell_muted", fontName="Arial", fontSize=8, leading=10.5, textColor=MUTED,
        ),
        "cell_muted_right": ParagraphStyle(
            "cell_muted_right", fontName="Arial", fontSize=8, leading=10.5,
            textColor=MUTED, alignment=2,
        ),
        "cell_right": ParagraphStyle(
            "cell_right", fontName="Arial", fontSize=8, leading=10.5,
            textColor=INK, alignment=2,
        ),
        # Итоговая стоимость объекта — то единственное число в строке, что
        # отвечает на вопрос «сколько объект будет стоить всего»; выделено
        # начертанием, как и на экране (.col-total-cost).
        "cell_right_bold": ParagraphStyle(
            "cell_right_bold", fontName="Arial-Bold", fontSize=8, leading=10.5,
            textColor=INK, alignment=2,
        ),
        "head": ParagraphStyle(
            "head", fontName="Arial-Bold", fontSize=8, leading=10.5, textColor=INK,
        ),
        # Группа денежных колонок в сводке по удорожанию («Смета», «Подписанное
        # удорожание», …) — по центру над своей парой «Всего»/«₽/м²», в цвете
        # той же группы, что и на экране (см. investor_summary.html).
        "head_group_blue": ParagraphStyle(
            "head_group_blue", fontName="Arial-Bold", fontSize=8, leading=10.5,
            textColor=BLUE, alignment=1,
        ),
        "head_group_amber": ParagraphStyle(
            "head_group_amber", fontName="Arial-Bold", fontSize=8, leading=10.5,
            textColor=AMBER, alignment=1,
        ),
        "head_group_purple": ParagraphStyle(
            "head_group_purple", fontName="Arial-Bold", fontSize=8, leading=10.5,
            textColor=PURPLE, alignment=1,
        ),
        "head_group_accent": ParagraphStyle(
            "head_group_accent", fontName="Arial-Bold", fontSize=8, leading=10.5,
            textColor=ACCENT, alignment=1,
        ),
        # «Всего» / «₽/м²» под каждой группой — мельче и глуше группы над
        # ними, тем же приглушённым серым для любой группы: цвет уже сказан
        # подложкой, повторять его в этой строке незачем.
        "subhead_right": ParagraphStyle(
            "subhead_right", fontName="Arial", fontSize=6.5, leading=8.5,
            textColor=MUTED, alignment=2,
        ),
        "note": ParagraphStyle(
            "note", fontName="Arial", fontSize=6.5, leading=8.5, textColor=AMBER,
        ),
    }


def _hex(color):
    """Цвет для разметки внутри абзаца — в том виде, в каком её читает
    reportlab: без решётки он принимает строку за десятичное число."""
    return "#" + color.hexval()[2:]


def _esc(text):
    """External text, made safe to sit inside a reportlab ``Paragraph``.

    A ``Paragraph`` parses its whole string as markup, not just the tags
    this module writes on purpose — a project name, an address, a contract
    term, or a line straight out of an uploaded workbook can carry "<", ">"
    or "&" with nothing to stop them being read as tags. Escaped here, once,
    at every point such text is about to become a paragraph, rather than
    trusted because it "just came from a form field".

    ``None`` passes through unchanged: several callers hand this a value
    that may or may not be there and decide the placeholder text themselves.
    """
    if text is None:
        return None
    return _xml_escape(str(text))


def _fade(color, amount=0.62):
    """Тот же цвет, выцветший к белому.

    Экран приглушает мелкие разделы прозрачностью; на печати надёжнее
    подмешать белого — результат тот же, а от поддержки прозрачности в
    просмотрщике не зависит.
    """
    return colors.Color(
        color.red + (1.0 - color.red) * amount,
        color.green + (1.0 - color.green) * amount,
        color.blue + (1.0 - color.blue) * amount,
    )


# --- Полоски ---------------------------------------------------------------

def _share_drawing(row, width, minor=False):
    """Доля раздела в смете базового проекта: полоска и рядом процент."""
    height = 9.0
    label_w = 26.0
    track_w = max(width - label_w - 4, 12.0)
    drawing = Drawing(width, height)
    drawing.hAlign = "LEFT"
    drawing.add(Rect(0, 1.5, track_w, height - 3, rx=2, ry=2,
                     fillColor=TRACK, strokeColor=None))
    filled = track_w * (row.get("width_pct") or 0) / 100.0
    if filled > 0:
        drawing.add(Rect(0, 1.5, filled, height - 3, rx=2, ry=2,
                         fillColor=MUTED_2 if minor else ACCENT_2, strokeColor=None))
    if row.get("share_display"):
        drawing.add(String(
            width, 2.2, row["share_display"], fontName="Arial", fontSize=6.5,
            textAnchor="end", fillColor=MUTED if minor else INK,
        ))
    return drawing


def _heat_fill_color(cell):
    """Фон ячейки таблицы разделов по силе отклонения, или None.

    Тот же расчёт, что красит плашку на экране (``comparison.py::_add_heat``,
    ``heat_mix``), но смешивается не с прозрачностью через ``color-mix()``
    (reportlab его не понимает), а прямо с белым фоном страницы — ячейка
    таблицы и так всегда на белом.
    """
    mix = cell.get("heat_mix")
    if mix is None:
        return None
    token = RED if cell["deviation"] > 0 else HEAT_SAVINGS
    fraction = mix / 100.0
    return colors.Color(
        token.red * fraction + (1 - fraction),
        token.green * fraction + (1 - fraction),
        token.blue * fraction + (1 - fraction),
    )


#  Ширина плашки на экране (``.sections-heat-value``) — 120px, ровно
#  переведённые в пункты (120 / 96 * 72): своя фиксированная величина, не
#  зависящая от ширины колонки. Колонка в PDF почти всегда куда шире
#  браузерной (там всего 1-2 проекта на всю ширину страницы, а не таблица со
#  скроллом), и заливка «вся ширина колонки минус небольшой отступ» на такой
#  колонке выглядит как сплошная полоса почти во всю ячейку — просвет слева
#  теряется на глаз. Фиксированная ширина решает это при любом числе
#  проектов: чем у́же колонка, тем заметнее становится просвет.
_HEAT_CHIP_WIDTH = 90.0


def _heat_drawing(cell, width, minor=False):
    """Плашка «40 059 −13%» на тепловой заливке — как на экране
    (``.sections-heat-value``): узкая, прижатая к правому краю ячейки, с
    просветом слева, а не заливка на всю ширину ячейки. Заливка на всю
    ширину на печати сливала бы соседние строки в одну сплошную цветную
    полосу без зазора между ними — там, где на экране от этого и спасает
    отдельная плашка вместо заливки самой ``<td>`` (см. comparison.py и
    style.css рядом с ``--heat-bg``).
    """
    height = 13.0
    pad_right = 8.0
    chip_w = min(_HEAT_CHIP_WIDTH, width)
    inset = width - chip_w

    drawing = Drawing(width, height)
    drawing.hAlign = "LEFT"

    fill = _heat_fill_color(cell)
    if fill is not None:
        drawing.add(Rect(inset, 0, chip_w, height, rx=3, ry=3,
                         fillColor=fill, strokeColor=None))

    percent = cell.get("deviation_display") or ""
    percent_w = pdfmetrics.stringWidth(percent, "Arial", 6.5) if percent else 0.0
    gap = 4.0 if percent else 0.0
    y = height / 2.0 - 2.6
    number_x = width - pad_right - percent_w - gap
    drawing.add(String(
        number_x, y, cell["display"], fontName="Arial", fontSize=8,
        textAnchor="end", fillColor=MUTED if minor else INK,
    ))
    if percent:
        drawing.add(String(
            width - pad_right, y, percent, fontName="Arial", fontSize=6.5,
            textAnchor="end", fillColor=MUTED,
        ))
    return drawing


def _two_sided_drawing(width, width_pct, dearer):
    """Полоска дельты между двумя объектами: влево дешевле, вправо дороже."""
    height = 10.0
    drawing = Drawing(width, height)
    drawing.hAlign = "LEFT"
    half = width / 2.0
    drawing.add(Rect(0, 2, width, height - 4, rx=2, ry=2,
                     fillColor=TRACK, strokeColor=None))
    drawing.add(Line(half, 0.8, half, height - 0.8, strokeColor=GRID, strokeWidth=0.7))
    length = max(half * (width_pct or 0) / 100.0, 0.0)
    if length:
        color = RED if dearer else ACCENT
        x = half if dearer else half - length
        drawing.add(Rect(x, 2, length, height - 4, rx=2, ry=2,
                         fillColor=color, strokeColor=None))
    return drawing


def _chart_bar_drawing(width, width_pct, color=ACCENT):
    height = 10.0
    drawing = Drawing(width, height)
    drawing.hAlign = "LEFT"
    drawing.add(Rect(0, 1, width, height - 2, rx=3, ry=3,
                     fillColor=TRACK, strokeColor=None))
    filled = width * (width_pct or 0) / 100.0
    if filled > 0:
        drawing.add(Rect(0, 1, filled, height - 2, rx=3, ry=3,
                         fillColor=color, strokeColor=None))
    return drawing


def _project_color(project_colors, slug):
    """Тот же цвет, что у этого проекта на экране (``passport.py::
    project_colors``, ``{slug: "#rrggbb"}``), или ACCENT — когда палитру не
    передали вовсе, или строке графика взять цвет неоткуда (нет ``slug``,
    либо его нет в палитре)."""
    hex_value = (project_colors or {}).get(slug)
    return colors.HexColor(hex_value) if hex_value else ACCENT


def _increase_frequency_drawing(width, frequency_pct):
    """«дорожает в»: доля проектов, где этот вид работ подорожал."""
    height = 5.0
    drawing = Drawing(width, height)
    drawing.hAlign = "LEFT"
    drawing.add(Rect(0, 0, width, height, rx=2, ry=2,
                     fillColor=TRACK, strokeColor=None))
    filled = width * (frequency_pct or 0) / 100.0
    if filled > 0:
        drawing.add(Rect(0, 0, filled, height, rx=2, ry=2,
                         fillColor=ACCENT_2, strokeColor=None))
    return drawing


def _increase_delta_drawing(width, width_pct, dearer):
    """«всего удорожания»: доля от наибольшей суммы в этой таблице."""
    height = 4.0
    drawing = Drawing(width, height)
    drawing.hAlign = "LEFT"
    drawing.add(Rect(0, 0, width, height, rx=2, ry=2,
                     fillColor=TRACK, strokeColor=None))
    filled = width * (width_pct or 0) / 100.0
    if filled > 0:
        drawing.add(Rect(0, 0, filled, height, rx=2, ry=2,
                         fillColor=RED if dearer else ACCENT, strokeColor=None))
    return drawing


# --- Блоки страницы -------------------------------------------------------

def _facts_block(passports, slugs, fields, field_labels, numeric_fields,
                 format_number, price_per_sqm, styles, page_width):
    """«Общие сведения» — та же таблица фактов, что и на странице."""
    header = [Paragraph("", styles["head"])]
    for slug in slugs:
        header.append(Paragraph(
            _esc(passports[slug].get("project_name") or slug), styles["head"]
        ))
    data = [header]

    for field in fields:
        if field == "project_name":
            continue
        row = [Paragraph(field_labels.get(field, field), styles["cell_label"])]
        for slug in slugs:
            value = passports[slug].get(field)
            if value is None:
                text = "—"
            elif field in numeric_fields:
                text = format_number(value)
            else:
                text = _esc(value)
            row.append(Paragraph(text, styles["cell"]))
        data.append(row)

        if field == "contract_price_rub":
            psqm_row = [Paragraph("Цена за м², руб.", styles["cell_label"])]
            for slug in slugs:
                psqm = price_per_sqm(passports[slug])
                psqm_row.append(Paragraph(
                    format_number(psqm) if psqm is not None else "—", styles["cell"]
                ))
            data.append(psqm_row)

    label_w = min(170.0, page_width * 0.28)
    value_w = (page_width - label_w) / max(len(slugs), 1)
    table = Table(data, colWidths=[label_w] + [value_w] * len(slugs), repeatRows=1)
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return [Paragraph("Общие сведения", styles["heading"]), table]


def _terms_block(terms, slugs, passports, styles, page_width):
    """«Условия» — паспорт договора каждого проекта, колонка на проект."""
    if not terms:
        return []

    header = [Paragraph("", styles["head"])]
    for slug in slugs:
        header.append(Paragraph(
            _esc(passports[slug].get("project_name") or slug), styles["head"]
        ))
    data = [header]
    for row in terms["rows"]:
        line = [Paragraph(row["label"], styles["cell_label"])]
        for cell in row["cells"]:
            line.append(Paragraph(_esc(cell), styles["cell"]))
        data.append(line)

    label_w = min(170.0, page_width * 0.28)
    value_w = (page_width - label_w) / max(len(slugs), 1)
    table = Table(data, colWidths=[label_w] + [value_w] * len(slugs), repeatRows=1)
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return [
        Paragraph("Условия", styles["heading"]),
        Paragraph("Из паспорта договора каждого проекта.", styles["sub"]),
        table,
    ]


def _charts_block(charts, styles, page_width, project_colors=None):
    """Диаграммы — подпись, полоска, значение, как на экране (charts.js).

    Нулевые значения в саму полоску не идут — полоска нулевой длины рядом
    с обычными смотрелась бы как не отрисовавшийся баг, а не как «здесь и
    правда почти ничего», поэтому такие строки перечисляются отдельной
    строкой под таблицей вместо полоски, как и на странице.

    Ровно 2 сравниваемых проекта — под таблицей ещё разница между ними в %,
    тем же способом и тем же цветом (красный/зелёный), что и в «Сравнении
    двух объектов» ниже: все эти графики — цена и расход материалов, где
    меньше значит лучше, так что рост всегда красный.

    ``project_colors`` — та же палитра, что красит бары на экране
    (``passport.py::project_colors``, ``{slug: "#rrggbb"}``): один проект —
    один цвет на каждом из графиков, а не общий ACCENT для всех подряд.
    """
    story = []
    label_w = min(210.0, page_width * 0.32)
    value_w = 110.0
    bar_w = max(page_width - label_w - value_w - 12, 60.0)

    for key, title in CHART_DEFS:
        all_rows = charts.get(key) or []
        rows = [row for row in all_rows if not row.get("is_zero")]
        zero_rows = [row for row in all_rows if row.get("is_zero")]
        block = [Paragraph(title, styles["heading"])]
        if not rows:
            block.append(Paragraph("Недостаточно данных для этого графика.", styles["body"]))
            story.extend(block)
            continue
        data = [
            [
                Paragraph(_esc(row["label"]), styles["cell"]),
                _chart_bar_drawing(
                    bar_w, row.get("width_pct"),
                    _project_color(project_colors, row.get("slug")),
                ),
                Paragraph(row.get("display") or "", styles["cell_right"]),
            ]
            for row in rows
        ]
        table = Table(data, colWidths=[label_w, bar_w + 12, value_w])
        table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("LINEBELOW", (0, 0), (-1, -2), 0.4, GRID),
        ]))
        block.append(table)
        if zero_rows:
            names = "«" + "», «".join(_esc(row["label"]) for row in zero_rows) + "»"
            block.append(Paragraph(
                f"Без сравнения на графике — значение округляется до нуля: {names}",
                styles["sub"],
            ))
        if len(rows) == 2 and rows[0]["value"]:
            percent = (rows[1]["value"] - rows[0]["value"]) / rows[0]["value"] * 100
            if round(abs(percent), 1):
                colour = _hex(RED if percent > 0 else ACCENT)
                delta_text = f'<font color="{colour}">{cost_increase.format_percent(percent)}</font>'
            else:
                delta_text = "0 %"
            block.append(Paragraph(f"Разница: {delta_text}", styles["sub"]))
        story.append(KeepTogether(block))
    return story


def _adjustments_line(adjustments):
    """Какие поправки применены — то, что на экране показывают галочки.

    В файле галочек нет, а без этой строки нельзя понять, что за цифры перед
    тобой: приведённые к одной ставке НДС и одному году или как в договоре.
    """
    if adjustments is None or not adjustments.applied:
        return "Поправки не применялись: цифры как в сметах."
    parts = []
    if adjustments.vat_rate is not None:
        parts.append(f"НДС приведён к ставке {adjustments.vat_display}%")
    if adjustments.inflation is not None:
        parts.append(
            f"инфляция {adjustments.inflation_display}% в год "
            f"к {adjustments.target_year} году"
        )
    return "Применены поправки: " + ", ".join(parts) + "."


def _sections_block(sections, styles, page_width):
    """«Стоимость по разделам» — с долей в смете и отклонениями."""
    if not sections:
        return []

    columns = sections["columns"]
    suffix = ", ₽/м²" if columns and columns[0]["per_sqm"] else ""
    story = [
        Paragraph(f"Стоимость по разделам{suffix}", styles["heading"]),
        Paragraph(
            "Доля — от итога базового проекта. Отклонение — к базовому проекту, "
            f"шкала ±50%. Базовый — «{_esc(columns[0]['name'])}». "
            + _adjustments_line(sections.get("adjustments")),
            styles["sub"],
        ),
    ]

    label_w = min(150.0, page_width * 0.22)
    weight_w = 86.0
    value_w = max((page_width - label_w - weight_w) / max(len(columns), 1), 70.0)

    header = [
        Paragraph("Раздел", styles["head"]),
        Paragraph("доля в смете", styles["head"]),
    ]
    for column in columns:
        cell = [Paragraph(_esc(column["name"]), styles["head"])]
        for note in column["notes"]:
            cell.append(Paragraph(note, styles["note"]))
        header.append(cell)
    data = [header]

    # Ячейки с заливкой по силе отклонения — собираются по ходу построения
    # строк и применяются к таблице отдельными командами BACKGROUND (после
    # шапки/подвала в style, чтобы для конкретной ячейки победила именно
    # заливка, а не общий HEAD_BG подвала).
    minor_rows = []
    for row in sections["rows"]:
        minor = bool(row.get("minor"))
        if minor:
            minor_rows.append(len(data))
        line = [
            Paragraph(row["label"], styles["cell_muted"] if minor else styles["cell"]),
            _share_drawing(row, weight_w - 12, minor),
        ]
        for cell in row["cells"]:
            line.append(_heat_drawing(cell, value_w - 12, minor))
        data.append(line)

    total = sections["total"]
    total_line = [Paragraph(total["label"], styles["cell_label"]), ""]
    for cell in total["cells"]:
        total_line.append(_heat_drawing(cell, value_w - 12))
    data.append(total_line)

    table = Table(
        data,
        colWidths=[label_w, weight_w] + [value_w] * len(columns),
        repeatRows=1,
    )
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("BACKGROUND", (0, -1), (-1, -1), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (2, -1), (-1, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]
    table.setStyle(TableStyle(style))
    story.append(table)
    return story


def _averages_block(averages, styles, page_width):
    """«Средние показатели по объектам» — те же две таблицы, что на экране:
    средние за м² и по цене договора (по всей выборке или по группам,
    смотря что было выбрано в переключателе), и средняя стоимость по видам
    работ, независимо от переключателя."""
    if not averages:
        return []

    total_count = sum(row["count"] for row in averages["rows"])
    story = [
        Paragraph("Средние показатели по объектам", styles["heading"]),
        Paragraph(
            f"Простое среднее по {total_count} выбранным объектам, с поправками "
            "на НДС и инфляцию, если они включены. У каждого среднего свой "
            "знаменатель — под цифрой указано, по скольким объектам из группы "
            "оно посчитано.",
            styles["sub"],
        ),
    ]
    if averages["excluded"]:
        names = "», «".join(_esc(name) for name in averages["excluded"])
        story.append(Paragraph(
            f'Не учтены в средних из-за включённой поправки — год подписания '
            f'или ставка НДС неизвестны: «{names}».',
            styles["sub"],
        ))

    label = "Группа" if averages["group_by"] else "Объекты"
    label_w = min(200.0, page_width * 0.34)
    rest_w = (page_width - label_w) / 3
    data = [[
        Paragraph(label, styles["head"]),
        Paragraph("объектов в группе", styles["head"]),
        Paragraph("средняя стоимость за м²", styles["head"]),
        Paragraph("средняя цена по договору", styles["head"]),
    ]]
    for row in averages["rows"]:
        data.append([
            Paragraph(_esc(row["label"]), styles["cell"]),
            Paragraph(str(row["count"]), styles["cell_right"]),
            [
                Paragraph(row["per_sqm_display"], styles["cell_right"]),
                Paragraph(f'{row["per_sqm_count"]} из {row["count"]}', styles["note"]),
            ],
            [
                Paragraph(row["contract_display"], styles["cell_right"]),
                Paragraph(f'{row["contract_count"]} из {row["count"]}', styles["note"]),
            ],
        ])
    table = Table(data, colWidths=[label_w, rest_w, rest_w, rest_w])
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(table)

    story.append(Paragraph("Средняя стоимость по видам работ", styles["subheading"]))
    work_label_w = min(210.0, page_width * 0.4)
    work_rest = (page_width - work_label_w) / 2
    work_data = [[
        Paragraph("Вид работ", styles["head"]),
        Paragraph("средний ₽/м²", styles["head"]),
        Paragraph("есть у", styles["head"]),
    ]]
    for row in averages["works"]:
        work_data.append([
            Paragraph(row["label"], styles["cell"]),
            Paragraph(row["avg_per_sqm_display"], styles["cell_right"]),
            Paragraph(row["frequency_display"], styles["cell_right"]),
        ])
    work_table = Table(
        work_data, colWidths=[work_label_w, work_rest, work_rest], repeatRows=1,
    )
    work_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(work_table)
    return story


def _increase_block(increase, styles, page_width):
    """«Удорожание проектов» — те же плитки, диаграмма и таблица, что на экране."""
    if not increase:
        return []

    sub = (
        f'Прогнозируемое удорожание против сметы, по файлам прогнозируемого '
        f'удорожания. Учтены '
        f'{increase["projects_with_data"]} из {increase["projects_total"]} выбранных '
        f'проектов — у остальных файла прогнозируемого удорожания нет.'
    )
    if increase["without_estimate"]:
        names = "», «".join(_esc(name) for name in increase["without_estimate"])
        sub += f' У «{names}» нет сметы, поэтому там есть сумма удорожания, но не процент.'
    if increase.get("inflation_skipped"):
        sub += (
            ' Суммы удорожания — без поправки на инфляцию: оно подписано позже '
            'договора, по ценам своего времени.'
        )
    if increase["unadjusted"]:
        names = "», «".join(_esc(name) for name in increase["unadjusted"])
        sub += (
            ' Не учтены в суммах в рублях из-за включённой поправки на НДС — '
            f'ставка неизвестна: «{names}». Их процент '
            'удорожания учтён.'
        )

    story = [
        Paragraph("Удорожание проектов", styles["heading"]),
        Paragraph(sub, styles["sub"]),
    ]

    # Плитки — двумя ячейками в один ряд: крупная цифра и подпись под ней,
    # как на экране. Диаграммой одно число не рисуют ни там, ни здесь.
    tiles = [
        _tile(increase["average_percent_display"], "Средний % удорожания",
              "среднее по проектам", styles),
        _tile(increase["total_delta_display"], "Удорожание по всем проектам",
              f'{increase["weighted_percent_display"]} к сумме смет', styles),
    ]
    if increase["per_sqm"]:
        tiles.append(_tile(
            increase["total_per_sqm_display"], "Удорожание на м²",
            "на общую площадь всех проектов", styles,
        ))
    # Каждая плитка — своя рамка с зазором до соседней, а не один общий
    # прямоугольник на все три: между плитками добавлен пустой узкий столбец
    # без рамки, играющий роль зазора (аналог flex-gap на экране).
    tile_gap = 10.0
    tile_count = len(tiles)
    tile_w = (page_width - tile_gap * (tile_count - 1)) / tile_count
    tile_row, tile_col_widths = [], []
    for index, cell in enumerate(tiles):
        if index:
            tile_row.append("")
            tile_col_widths.append(tile_gap)
        tile_row.append(cell)
        tile_col_widths.append(tile_w)
    tiles_table = Table([tile_row], colWidths=tile_col_widths)
    tile_style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]
    for index in range(tile_count):
        col = index * 2
        tile_style.append(("BOX", (col, 0), (col, 0), 0.75, GRID))
        tile_style.append(("BACKGROUND", (col, 0), (col, 0), HEAD_BG))
    tiles_table.setStyle(TableStyle(tile_style))
    story.append(tiles_table)

    projects = increase["projects"]
    if len(projects) > 1:
        story += _increase_chart(
            "Общее увеличение стоимости по проектам", projects,
            "width_pct", "percent_display", "money_display", styles, page_width,
        )
        if increase["per_sqm"]:
            # Отдельной диаграммой, как и на экране: у процента и у ₽/м² разные
            # шкалы, и полоска, нарисованная по проценту, про рубли на метр не
            # говорит ничего.
            story += _increase_chart(
                "Удорожание на м² по проектам", projects,
                "per_sqm_width_pct", "per_sqm_display", None, styles, page_width,
            )

    story.append(Paragraph("Виды работ, которые делают смету дороже", styles["subheading"]))
    per_sqm = increase["per_sqm"]
    label_w = min(210.0, page_width * 0.34)
    columns = 4 if per_sqm else 3
    rest = max(page_width - label_w, 180.0) / columns
    head = [
        Paragraph("Вид работ", styles["head"]),
        Paragraph("дорожает в", styles["head"]),
        Paragraph("средний % удорожания", styles["head"]),
        Paragraph("всего удорожания", styles["head"]),
    ]
    if per_sqm:
        head.append(Paragraph("удорожание на м²", styles["head"]))
    data = [head]
    bar_w = max(rest - 12, 20.0)
    for row in increase["works"]:
        colour = RED if row["dearer"] else ACCENT
        line = [
            Paragraph(row["label"], styles["cell"]),
            [
                Paragraph(row["frequency_display"], styles["cell_right"]),
                _increase_frequency_drawing(bar_w, row["frequency_pct"]),
            ],
            Paragraph(row["avg_percent_display"], styles["cell_right"]),
            [
                Paragraph(
                    f'<font color="{_hex(colour)}">{row["delta_display"]}</font>',
                    styles["cell_right"],
                ),
                _increase_delta_drawing(bar_w, row["width_pct"], row["dearer"]),
            ],
        ]
        if per_sqm:
            line.append(Paragraph(
                f'<font color="{_hex(colour)}">{row["per_sqm_display"]}</font>',
                styles["cell_right"],
            ))
        data.append(line)
    table = Table(data, colWidths=[label_w] + [rest] * columns, repeatRows=1)
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(table)
    return story


def _increase_chart(title, projects, width_key, value_key, note_key,
                    styles, page_width):
    """Диаграмма удорожания по проектам: подпись, двусторонняя полоска, значение."""
    story = [Paragraph(
        f'{title} <font size="7" color="{_hex(MUTED)}">'
        "влево — дешевле сметы, вправо — дороже</font>",
        styles["subheading"],
    )]
    label_w = min(180.0, page_width * 0.30)
    value_w = 120.0
    bar_w = max(page_width - label_w - value_w - 12, 60.0)

    data = []
    for project in projects:
        colour = RED if project["dearer"] else ACCENT
        value = f'<font color="{_hex(colour)}">{project[value_key]}</font>'
        if note_key:
            value += (
                f'<br/><font size="7" color="{_hex(MUTED)}">'
                f'{project[note_key]}</font>'
            )
        data.append([
            Paragraph(_esc(project["name"]), styles["cell"]),
            _two_sided_drawing(bar_w, project[width_key], project["dearer"]),
            Paragraph(value, styles["cell_right"]),
        ])
    table = Table(data, colWidths=[label_w, bar_w + 12, value_w])
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, GRID),
    ]))
    story.append(table)
    return story


def _tile(value, label, note, styles):
    """Плитка со крупной цифрой — одной ячейкой таблицы."""
    return [
        Paragraph(value, styles["tile_value"]),
        Paragraph(label, styles["cell_label"]),
        Paragraph(note, styles["cell_muted"]),
    ]


def _pair_block(pair, styles, page_width):
    """«Сравнение двух объектов» — карточки и дельта по разделам."""
    if not pair:
        return []

    story = [
        Paragraph("Сравнение двух объектов", styles["heading"]),
        Paragraph(
            "Разница считается слева направо: как правый объект стоит против левого.",
            styles["sub"],
        ),
    ]

    label_w = min(190.0, page_width * 0.26)
    side_w = (page_width - label_w) / 3.0

    head = [
        Paragraph("", styles["head"]),
        Paragraph(_esc(pair["left"]["name"]), styles["head"]),
        Paragraph("разница", styles["head"]),
        Paragraph(_esc(pair["right"]["name"]), styles["head"]),
    ]
    data = [head]
    for metric in pair["metrics"]:
        delta = metric["delta_display"] or "—"
        if metric["dearer"] is True:
            delta = f'<font color="{_hex(RED)}">{delta}</font>'
        elif metric["dearer"] is False:
            delta = f'<font color="{_hex(ACCENT)}">{delta}</font>'
        if metric["diff_display"]:
            delta += (
                f'<br/><font size="7" color="{_hex(MUTED)}">'
                f'{metric["diff_display"]}</font>'
            )
        data.append([
            Paragraph(metric["label"], styles["cell_label"]),
            Paragraph(metric["left"], styles["cell_right"]),
            Paragraph(delta, styles["cell_right"]),
            Paragraph(metric["right"], styles["cell_right"]),
        ])

    table = Table(data, colWidths=[label_w, side_w, side_w, side_w], repeatRows=1)
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        # Плотнее остальных таблиц: два блока пары рассчитаны уместиться на
        # одном листе, иначе последние разделы дельты уезжают на пустую
        # страницу и выглядят обрывком.
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(table)

    if not pair["sections"]:
        return story

    story.append(Paragraph("Дельта по разделам", styles["subheading"]))
    story.append(Paragraph("влево — дешевле, вправо — дороже", styles["sub"]))

    delta_label_w = min(220.0, page_width * 0.3)
    delta_value_w = 100.0
    track_w = max(page_width - delta_label_w - delta_value_w - 12, 80.0)
    rows = []
    for row in pair["sections"]:
        color = RED if row["dearer"] else ACCENT
        rows.append([
            Paragraph(row["label"], styles["cell"]),
            _two_sided_drawing(track_w, row.get("width_pct"), row["dearer"]),
            Paragraph(
                f'<font color="{_hex(color)}">{row["display"]}</font>',
                styles["cell_right"],
            ),
        ])
    delta_table = Table(rows, colWidths=[delta_label_w, track_w + 12, delta_value_w])
    delta_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, GRID),
    ]))
    story.append(delta_table)
    return story


def build_compare_pdf(
    passports: dict, slugs: list, fields: list, field_labels: dict, charts: dict,
    numeric_fields=(), format_number=str, price_per_sqm=lambda data: None,
    sections=None, pair=None, terms=None, increase=None, averages=None,
    project_colors=None,
) -> bytes:
    """Страница сравнения одним файлом.

    ``sections``, ``pair`` и ``terms`` — готовые блоки из ``comparison``, те же
    объекты, что уходят в шаблон страницы. Если их не передать, файл соберётся
    из того, что есть: блока без данных на странице тоже не бывает.

    ``project_colors`` — ``passport.py::project_colors(slugs)``, та же
    палитра, что красит бары диаграмм на экране.
    """
    _ensure_fonts()
    styles = _styles()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=PAGE_SIZE, title="Сравнение проектов",
        leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=MARGIN,
    )
    page_width = PAGE_SIZE[0] - doc.leftMargin - doc.rightMargin

    story = [Paragraph("Сравнение проектов", styles["title"])]
    story += _facts_block(
        passports, slugs, fields, field_labels, numeric_fields,
        format_number, price_per_sqm, styles, page_width,
    )
    story += _terms_block(terms, slugs, passports, styles, page_width)
    # Диаграммы — с новой страницы. Иначе первая из них ютится под таблицами
    # внизу листа, а остальные уезжают на следующий, и читать их приходится
    # вразбивку.
    story.append(PageBreak())
    story += _charts_block(charts, styles, page_width, project_colors)
    sections_story = _sections_block(sections, styles, page_width)
    if sections_story:
        story.append(PageBreak())
        story += sections_story
    averages_story = _averages_block(averages, styles, page_width)
    if averages_story:
        story.append(PageBreak())
        story += averages_story
    increase_story = _increase_block(increase, styles, page_width)
    if increase_story:
        story.append(PageBreak())
        story += increase_story
    pair_story = _pair_block(pair, styles, page_width)
    if pair_story:
        story.append(PageBreak() if increase_story else Spacer(1, 10))
        story += pair_story

    doc.build(story, onFirstPage=_draw_logo, onLaterPages=_draw_logo)
    return buffer.getvalue()


# --- сравнение со средним по классу ------------------------------------------

def _class_average_block(result, project_name, styles, page_width):
    """«Сравнить со средним по классу» — тот же экран, тот же блок: средняя
    за м² и по видам работ против одного выбранного объекта, с отклонением
    в процентах."""
    if not result:
        return []

    story = [
        Paragraph(
            f'«{_esc(project_name)}» против среднего по классу '
            f'«{_esc(result["building_class"])}»',
            styles["heading"],
        ),
        Paragraph(
            f'Сравнение с {result["peer_count"]} другими загруженными объектами '
            f'класса «{_esc(result["building_class"])}». Стоимость за м² — '
            'портфельная: сумма стоимости работ делится на сумму площадей, а не '
            'усредняются ставки отдельных объектов. С поправками на НДС и '
            'инфляцию, если они включены.',
            styles["sub"],
        ),
    ]
    if result["excluded"]:
        names = "», «".join(_esc(name) for name in result["excluded"])
        story.append(Paragraph(
            f'Не учтены из-за включённой поправки — год подписания или ставка '
            f'НДС неизвестны: «{names}».',
            styles["sub"],
        ))

    label_w = min(200.0, page_width * 0.34)
    rest_w = (page_width - label_w) / 3
    per_sqm = result["per_sqm"]
    data = [
        [
            Paragraph("Показатель", styles["head"]),
            Paragraph("средняя по классу", styles["head"]),
            Paragraph(_esc(project_name), styles["head"]),
            Paragraph("отклонение", styles["head"]),
        ],
        [
            Paragraph("Стоимость за м²", styles["cell"]),
            [
                Paragraph(per_sqm["peer_avg_display"], styles["cell_right"]),
                Paragraph(
                    f'{per_sqm["peer_avg_count"]} из {result["peer_count"]}', styles["note"],
                ),
            ],
            Paragraph(per_sqm["own_display"], styles["cell_right"]),
            Paragraph(per_sqm["deviation_display"], styles["cell_right"]),
        ],
    ]
    table = Table(data, colWidths=[label_w, rest_w, rest_w, rest_w])
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(table)

    story.append(Paragraph("Средняя стоимость по видам работ", styles["subheading"]))
    work_label_w = min(180.0, page_width * 0.3)
    work_rest = (page_width - work_label_w) / 3
    work_data = [[
        Paragraph("Вид работ", styles["head"]),
        Paragraph("средний ₽/м²", styles["head"]),
        Paragraph(f'{_esc(project_name)}, ₽/м²', styles["head"]),
        Paragraph("отклонение", styles["head"]),
    ]]
    for row in result["works"]:
        work_data.append([
            Paragraph(row["label"], styles["cell"]),
            Paragraph(row["peer_avg_display"], styles["cell_right"]),
            Paragraph(row["own_display"], styles["cell_right"]),
            Paragraph(row["deviation_display"], styles["cell_right"]),
        ])
    work_table = Table(
        work_data, colWidths=[work_label_w, work_rest, work_rest, work_rest], repeatRows=1,
    )
    work_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(work_table)
    return story


def _fitted_chart_image(png_bytes, max_width, max_height):
    """A rendered chart PNG as a reportlab flowable, scaled to fit the page.

    ``chart_render`` sizes its canvas in inches at its own fixed DPI, not in
    reportlab's points, and the category count it scales by has nothing to
    do with this page's own dimensions — so the natural size is computed
    from the PNG's own pixel dimensions and shrunk (never enlarged: a small
    chart blown up past its own resolution would just look soft) to fit
    what the page has left.
    """
    with PILImage.open(BytesIO(png_bytes)) as pil_image:
        width_px, height_px = pil_image.size
    natural_width = width_px * 72.0 / chart_render.DPI
    natural_height = height_px * 72.0 / chart_render.DPI
    ratio = min(max_width / natural_width, max_height / natural_height, 1.0)
    image = Image(BytesIO(png_bytes), width=natural_width * ratio, height=natural_height * ratio)
    image.hAlign = "CENTER"
    return image


def _class_average_chart_block(result, project_name, styles, page_width, page_height):
    """Тот же комбо-график, что и на экране (``chart_render``), на своей
    странице — рядом с таблицами он либо не помещается по высоте, либо
    сталкивает их на страницу дальше в произвольном месте."""
    png_bytes = chart_render.render_class_average_chart(result["chart"], project_name)
    heading = [
        Paragraph("Сравнение на графике", styles["heading"]),
        Paragraph(
            "Столбики — доля от самого большого значения на графике; линия — "
            f'отклонение «{_esc(project_name)}» от средней по классу, %.',
            styles["sub"],
        ),
    ]
    heading_height = sum(style.spaceBefore + style.leading + style.spaceAfter
                         for style in (styles["heading"], styles["sub"]))
    image = _fitted_chart_image(png_bytes, page_width, page_height - heading_height)
    return heading + [image]


def build_class_average_pdf(result, project_name) -> bytes:
    """«Сравнить со средним по классу» — тот же блок, что на экране, одним
    файлом. ``result`` — то, что вернул
    ``comparison.build_class_average_comparison``; вызывающий отвечает за
    то, чтобы он не был None — файл без данных на этой странице не бывает.
    """
    _ensure_fonts()
    styles = _styles()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=PAGE_SIZE, title="Сравнение со средним по классу",
        leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=MARGIN,
    )
    page_width = PAGE_SIZE[0] - doc.leftMargin - doc.rightMargin
    page_height = PAGE_SIZE[1] - doc.topMargin - doc.bottomMargin

    story = [Paragraph("Сравнение со средним по классу", styles["title"])]
    story += _class_average_block(result, project_name, styles, page_width)
    story.append(PageBreak())
    story += _class_average_chart_block(result, project_name, styles, page_width, page_height)

    doc.build(story, onFirstPage=_draw_logo, onLaterPages=_draw_logo)
    return buffer.getvalue()


# --- сводка по удорожанию ----------------------------------------------------

#  Группа  → (заголовок, стиль заголовка, цвет подложки под обеими строками
#  шапки этой группы). Тот же порядок и те же цвета, что на экране (прочие
#  прямые договора — синие, как смета: это та же база удорожания)
#  (investor_summary.html: .group-smeta/.group-signed/.group-forecast/
#  .group-total) — так строка PDF-файла и колонка на экране узнаются с
#  одного взгляда, даже когда файл открыт рядом с браузером.
_INVESTOR_SUMMARY_GROUPS = (
    ("Смета", "head_group_blue", BLUE),
    ("Прочие прямые договора", "head_group_blue", BLUE),
    ("Подписанное удорожание", "head_group_amber", AMBER),
    ("Прогнозируемое удорожание", "head_group_purple", PURPLE),
    ("Итоговая стоимость", "head_group_accent", ACCENT),
)


def _investor_summary_table_block(table, styles, page_width, show_total=True):
    """Смета, подписанное и прогнозируемое удорожание, итоговая стоимость —
    каждое своей парой колонок «Всего»/«₽/м²», сгруппированных под общим
    заголовком с подложкой цвета группы. Та же двухуровневая шапка, что и
    на экране; отличается только тем, что тут её рисует reportlab, а не
    CSS ``colspan``/``rowspan``.
    """
    label_w = min(116.0, page_width * 0.148)
    # «% удорожания» — последней колонкой, как на экране; узкая, под
    # «+123,4 %», и держит одну ячейку через обе строки шапки. Место под
    # неё взято у названия объекта и у «₽/м²», чтобы «Всего» осталась той
    # же ширины и 12-значная сумма по-прежнему вставала в одну строку.
    pct_w = 44.0
    # Общая площадь объекта — первой колонкой после названия, как на экране,
    # своей шириной: в неё в одну строку встаёт «площадь, м²» из шапки.
    area_w = 46.0
    rest_total = page_width - label_w - pct_w - area_w
    # «Всего» шире «₽/м²»: 27 710 828 200 ₽ против 118 012 — вдвое больше
    # знаков, и половина ширины колонки под шестизначное число выглядела бы
    # пустой тратой места на 12-значное. Пропорция подобрана под пять групп
    # на альбомном листе: в «Всего» целиком, без переноса, встаёт
    # 101 412 499 714 ₽ жирным.
    unit = rest_total / (len(_INVESTOR_SUMMARY_GROUPS) * (1.83 + 1.0))
    money_w, sqm_w = unit * 1.83, unit * 1.0
    col_widths = (
        [label_w, area_w] + [money_w, sqm_w] * len(_INVESTOR_SUMMARY_GROUPS) + [pct_w]
    )

    def percent_cell(source):
        evt = source.get("estimate_vs_total")
        return Paragraph(evt["percent_display"] if evt else "—", styles["cell_right"])

    group_row = [
        Paragraph("Объект", styles["head"]),
        Paragraph("Площадь по СП, м²", styles["subhead_right"]),
    ]
    subhead_row = ["", ""]
    for title, head_style, _color in _INVESTOR_SUMMARY_GROUPS:
        group_row += [Paragraph(title, styles[head_style]), ""]
        subhead_row += [
            Paragraph("Всего", styles["subhead_right"]),
            Paragraph("₽/м²", styles["subhead_right"]),
        ]
    group_row.append(Paragraph("% удоро-<br/>жания", styles["subhead_right"]))
    subhead_row.append("")
    data = [group_row, subhead_row]

    for row in table["rows"]:
        label = _esc(row["label"])
        if row.get("note"):
            label += f'<br/><font color="{_hex(MUTED)}" size="7">{_esc(row["note"])}</font>'
        data.append([
            Paragraph(label, styles["cell"]),
            Paragraph(row["area_display"], styles["cell_right"]),
            Paragraph(row["estimate_display"], styles["cell_right"]),
            Paragraph(row["estimate_per_sqm_display"], styles["cell_muted_right"]),
            Paragraph(row["other_display"], styles["cell_right"]),
            Paragraph(row["other_per_sqm_display"], styles["cell_muted_right"]),
            Paragraph(row["signed_display"], styles["cell_right"]),
            Paragraph(row["signed_per_sqm_display"], styles["cell_muted_right"]),
            Paragraph(row["predicted_display"], styles["cell_right"]),
            Paragraph(row["predicted_per_sqm_display"], styles["cell_muted_right"]),
            Paragraph(row["total_cost_display"], styles["cell_right_bold"]),
            Paragraph(row["total_per_sqm_display"], styles["cell_muted_right"]),
            percent_cell(row),
        ])

    # Строка «Итого» суммирует все объекты сводки — там, где выбран один
    # объект (на экране это фильтр, здесь ``show_total=False``), она не
    # отвечает ни на какой вопрос и в файл не попадает. «₽/м²» в ней —
    # средняя по выборке: сумма денег на сумму площадей, как и на экране.
    if show_total:
        total = table["total"]
        data.append([
            Paragraph(total["label"], styles["cell_label"]),
            [
                Paragraph(total["area_display"], styles["cell_right"]),
                Paragraph(f'{total["area_count"]} из {total["count"]}', styles["note"]),
            ],
            [
                Paragraph(total["estimate_display"], styles["cell_right"]),
                Paragraph(f'{total["estimate_count"]} из {total["count"]}', styles["note"]),
            ],
            Paragraph(total["estimate_per_sqm_display"], styles["cell_muted_right"]),
            [
                Paragraph(total["other_display"], styles["cell_right"]),
                Paragraph(f'{total["other_count"]} из {total["count"]}', styles["note"]),
            ],
            Paragraph(total["other_per_sqm_display"], styles["cell_muted_right"]),
            [
                Paragraph(total["signed_display"], styles["cell_right"]),
                Paragraph(f'{total["signed_count"]} из {total["count"]}', styles["note"]),
            ],
            Paragraph(total["signed_per_sqm_display"], styles["cell_muted_right"]),
            [
                Paragraph(total["predicted_display"], styles["cell_right"]),
                Paragraph(f'{total["predicted_count"]} из {total["count"]}', styles["note"]),
            ],
            Paragraph(total["predicted_per_sqm_display"], styles["cell_muted_right"]),
            [
                Paragraph(total["total_cost_display"], styles["cell_right_bold"]),
                Paragraph(f'{total["total_cost_count"]} из {total["count"]}', styles["note"]),
            ],
            Paragraph(total["total_per_sqm_display"], styles["cell_muted_right"]),
            percent_cell(total),
        ])

    tbl = Table(data, colWidths=col_widths, repeatRows=2)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (0, 1), HEAD_BG),
        ("SPAN", (0, 0), (0, 1)),
        ("VALIGN", (0, 0), (0, 1), "BOTTOM"),
        ("BACKGROUND", (1, 0), (1, 1), HEAD_BG),
        ("SPAN", (1, 0), (1, 1)),
        ("VALIGN", (1, 0), (1, 1), "BOTTOM"),
        ("BACKGROUND", (-1, 0), (-1, 1), HEAD_BG),
        ("SPAN", (-1, 0), (-1, 1)),
        ("VALIGN", (-1, 0), (-1, 1), "BOTTOM"),
        ("VALIGN", (1, 1), (-2, 1), "BOTTOM"),
        ("VALIGN", (0, 2), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    for index, (_title, _head_style, color) in enumerate(_INVESTOR_SUMMARY_GROUPS):
        col = 2 + index * 2
        style.append(("SPAN", (col, 0), (col + 1, 0)))
        style.append(("BACKGROUND", (col, 0), (col + 1, 1), _fade(color, 0.88)))
        style.append(("VALIGN", (col, 0), (col + 1, 0), "MIDDLE"))
    # Плашка "Итого" — только когда сама строка есть: без неё это была бы
    # шапка задом наперёд на последнем обычном объекте таблицы.
    if show_total:
        style.append(("BACKGROUND", (0, -1), (-1, -1), HEAD_BG))
    tbl.setStyle(TableStyle(style))
    return tbl


def _investor_detail_pdf_block(row, styles, page_width):
    """Карточка деталей одного объекта — та же, что на экране под таблицей,
    когда в фильтре выбран именно он: полоса «Смета → итоговая стоимость»
    и таблица разделов, которые дорожают по прогнозируемому удорожанию."""
    story = [Paragraph(f'{_esc(row["label"])}: смета и удорожание', styles["heading"])]

    evt = row["estimate_vs_total"]
    if evt:
        colour = RED if evt["is_overrun"] else (ACCENT if evt["is_savings"] else MUTED)
        story.append(Paragraph(
            f'{"Смета и прочие прямые договора" if row["other"] is not None else "Смета"}'
            f' → итоговая стоимость: <font color="{_hex(colour)}">'
            f'{evt["percent_display"]} ({evt["overrun_display"]})</font>',
            styles["sub"],
        ))
    else:
        story.append(Paragraph(
            "Недостаточно данных, чтобы сравнить смету с итоговой стоимостью.",
            styles["sub"],
        ))

    story.append(Paragraph(
        "Разделы сметы, которые дорожают",
        styles["subheading"],
    ))

    if not row["has_increase_data"]:
        story.append(Paragraph(
            "Не загружен ни файл удорожания, ни файл прогнозируемого удорожания.",
            styles["sub"],
        ))
        return story
    sections = row["increasing_sections"]
    if not sections:
        story.append(Paragraph(
            "По подписанному и прогнозируемому удорожанию ни один раздел сметы не дорожает.",
            styles["sub"],
        ))
        return story

    # Та же группировка «Смета / Подписанное / Прогноз / Итого», каждая своей
    # парой «Всего»/«₽/м²» и своей подложкой, что и в таблице объектов выше —
    # только по разделам сметы этого объекта, а не по объектам. «Раздел» и
    # «%» держат свой один столбец через обе строки шапки, как «Объект» там.
    label_w = min(150.0, page_width * 0.2)
    pct_w = 42.0
    rest_total = page_width - label_w - pct_w
    unit = rest_total / (len(_INVESTOR_SUMMARY_GROUPS) * (1.4 + 0.75))
    money_w, sqm_w = unit * 1.4, unit * 0.75
    col_widths = [label_w] + [money_w, sqm_w] * len(_INVESTOR_SUMMARY_GROUPS) + [pct_w]

    group_row = [Paragraph("Раздел", styles["head"])]
    subhead_row = [""]
    for title, head_style, _color in _INVESTOR_SUMMARY_GROUPS:
        group_row += [Paragraph(title, styles[head_style]), ""]
        subhead_row += [
            Paragraph("Всего", styles["subhead_right"]),
            Paragraph("₽/м²", styles["subhead_right"]),
        ]
    group_row.append(Paragraph("%", styles["head"]))
    subhead_row.append("")
    data = [group_row, subhead_row]

    for section in sections:
        data.append([
            Paragraph(_esc(section["label"]), styles["cell"]),
            Paragraph(section["estimate_display"], styles["cell_right"]),
            Paragraph(section["estimate_per_sqm_display"], styles["cell_muted_right"]),
            Paragraph(section["other_display"], styles["cell_right"]),
            Paragraph(section["other_per_sqm_display"], styles["cell_muted_right"]),
            Paragraph(section["signed_display"], styles["cell_right"]),
            Paragraph(section["signed_per_sqm_display"], styles["cell_muted_right"]),
            Paragraph(section["predicted_display"], styles["cell_right"]),
            Paragraph(section["predicted_per_sqm_display"], styles["cell_muted_right"]),
            Paragraph(section["current_display"], styles["cell_right_bold"]),
            Paragraph(section["per_sqm_display"], styles["cell_muted_right"]),
            Paragraph(section["percent_display"], styles["cell_right"]),
        ])
    data.append([
        Paragraph("Объект целиком", styles["cell_label"]),
        Paragraph(row["estimate_display"], styles["cell_right"]),
        Paragraph(row["estimate_per_sqm_display"], styles["cell_muted_right"]),
        Paragraph(row["other_display"], styles["cell_right"]),
        Paragraph(row["other_per_sqm_display"], styles["cell_muted_right"]),
        Paragraph(row["signed_display"], styles["cell_right"]),
        Paragraph(row["signed_per_sqm_display"], styles["cell_muted_right"]),
        Paragraph(row["predicted_display"], styles["cell_right"]),
        Paragraph(row["predicted_per_sqm_display"], styles["cell_muted_right"]),
        Paragraph(row["total_cost_display"], styles["cell_right_bold"]),
        Paragraph(row["total_per_sqm_display"], styles["cell_muted_right"]),
        Paragraph(evt["percent_display"] if evt else "—", styles["cell_right"]),
    ])

    tbl = Table(data, colWidths=col_widths, repeatRows=2)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (0, 1), HEAD_BG),
        ("BACKGROUND", (-1, 0), (-1, 1), HEAD_BG),
        ("SPAN", (0, 0), (0, 1)),
        ("SPAN", (-1, 0), (-1, 1)),
        ("VALIGN", (0, 0), (0, 1), "BOTTOM"),
        ("VALIGN", (-1, 0), (-1, 1), "BOTTOM"),
        ("VALIGN", (1, 1), (-2, 1), "BOTTOM"),
        ("VALIGN", (0, 2), (-1, -1), "TOP"),
        ("BACKGROUND", (0, -1), (-1, -1), HEAD_BG),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    for index, (_title, _head_style, color) in enumerate(_INVESTOR_SUMMARY_GROUPS):
        col = 1 + index * 2
        style.append(("SPAN", (col, 0), (col + 1, 0)))
        style.append(("BACKGROUND", (col, 0), (col + 1, 1), _fade(color, 0.88)))
        style.append(("VALIGN", (col, 0), (col + 1, 0), "MIDDLE"))
    tbl.setStyle(TableStyle(style))
    story.append(tbl)
    return story


def build_investor_summary_pdf(table, detail_row=None, show_total=None,
                               work_label=None, inflation_note=None) -> bytes:
    """«Сводка по удорожанию» — то же, что сейчас на экране, одним файлом.

    ``table`` — то, что вернул ``investor_summary.build_table``; вызывающий
    отвечает за то, что в нём есть хотя бы одна строка, — файл без единого
    объекта на этой странице не бывает. ``detail_row`` — строка этого же
    ``table`` для объекта, выбранного в фильтре на экране, или ``None`` для
    «Всех объектов»: с ней таблица выше идёт без строки «Итого» (как и на
    экране под тем же фильтром) и следом идёт карточка деталей объекта.
    ``show_total`` — нужна ли строка «Итого»; по умолчанию — когда нет
    ``detail_row``. ``work_label`` — вид работ, если сводка по одному виду,
    ``inflation_note`` — строка о поправке на инфляцию, если она включена.
    """
    if show_total is None:
        show_total = detail_row is None
    _ensure_fonts()
    styles = _styles()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=PAGE_SIZE, title="Сводка по удорожанию",
        leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=MARGIN,
    )
    page_width = PAGE_SIZE[0] - doc.leftMargin - doc.rightMargin

    title = "Сводка по удорожанию"
    if work_label:
        title += f": {work_label}"
    story = [
        Paragraph(_esc(title), styles["title"]),
        Paragraph(
            "По каждому объекту: смета, прочие прямые договора (работы помимо "
            "договора генподряда), подписанное и прогнозируемое удорожание из "
            "файла объекта. Итоговая стоимость — их сумма; процент удорожания "
            "считается от сметы вместе с прочими прямыми договорами.",
            styles["sub"],
        ),
    ]
    if work_label:
        story.append(Paragraph(
            f"Только вид работ «{_esc(work_label)}»; ₽/м² — на всю площадь по СП объекта.",
            styles["sub"],
        ))
    if inflation_note:
        story.append(Paragraph(_esc(inflation_note), styles["sub"]))
    story.append(_investor_summary_table_block(
        table, styles, page_width, show_total=show_total,
    ))
    if show_total and table["total"].get("excluded"):
        story.append(Paragraph(
            "Не вошли в «Итого» (год подписания неизвестен, привести смету не к чему): "
            + _esc(", ".join(table["total"]["excluded"])),
            styles["sub"],
        ))
    if detail_row is not None:
        story += _investor_detail_pdf_block(detail_row, styles, page_width)
    doc.build(story, onFirstPage=_draw_logo, onLaterPages=_draw_logo)
    return buffer.getvalue()


# --- сравнение двух объектов по видам работ ---------------------------------


def _pair_explanation(row):
    """Пояснение строки и под ним отдельным абзацем «Применяемый материал»."""
    notes = row.get("notes") or {}
    text = _esc(notes.get("calc") or row["explanation"]).replace("\n", "<br/>")
    if notes.get("lbm"):
        text += "<br/><br/>" + _esc(notes["lbm"]).replace("\n", "<br/>")
        return text
    materials = lbm_compare.as_text(row.get("materials"))
    if materials:
        lines = _esc(materials).split("\n")
        text += "<br/><br/><b>" + lines[0] + "</b><br/>" + "<br/>".join(lines[1:])
    return text


def build_pair_analysis_pdf(result, conditions) -> bytes:
    """«Сравнение двух объектов» — то же, что на экране: итог одной фразой,
    короткое табло и таблица видов работ с разложением разницы и
    пояснениями. ``result`` — то, что вернул ``pair_analysis.build``."""
    _ensure_fonts()
    styles = _styles()
    buffer = BytesIO()
    obj, base = result["object"], result["base"]
    title = f"Сравнение «{obj['name']}» и «{base['name']}»"
    doc = SimpleDocTemplate(
        buffer, pagesize=PAGE_SIZE, title=title,
        leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=MARGIN,
    )
    page_width = PAGE_SIZE[0] - doc.leftMargin - doc.rightMargin

    story = [
        Paragraph(_esc(title), styles["title"]),
        Paragraph(_esc(result["summary"]), styles["sub"]),
        Paragraph(_esc(conditions), styles["sub"]),
    ]
    notes = [f"«{side['name']}»: {'; '.join(side['notes'])}" for side in (obj, base) if side["notes"]]
    if notes:
        story.append(Paragraph(_esc(". ".join(notes)) + ".", styles["sub"]))

    board = [
        ["", Paragraph(_esc(obj["name"]), styles["head"]), Paragraph(_esc(base["name"]), styles["head"])],
        [Paragraph("Площадь по СП, м²", styles["cell"]),
         Paragraph(result["object_area_display"], styles["cell"]),
         Paragraph(result["base_area_display"], styles["cell"])],
    ]
    for label, key in (("Генподрядчик", "contractor"), ("Год подписания", "year"),
                       ("Класс", "building_class")):
        board.append([
            Paragraph(label, styles["cell"]),
            Paragraph(_esc(str(obj.get(key) or "—")), styles["cell"]),
            Paragraph(_esc(str(base.get(key) or "—")), styles["cell"]),
        ])
    board_table = Table(board, colWidths=[130, 200, 200], hAlign="LEFT")
    board_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story += [board_table, Spacer(1, 10)]

    label_w, explain_w = 105.0, 235.0
    num_w = (page_width - label_w - explain_w) / 9
    col_widths = [label_w] + [num_w] * 9 + [explain_w]
    groups = (
        (obj["name"], "head_group_blue", BLUE),
        (base["name"], "head_group_purple", PURPLE),
        ("Разница, ₽/м²", "head_group_accent", ACCENT),
    )
    group_row = [Paragraph("Вид работ", styles["head"])]
    subhead_row = [""]
    for name, style, _color in groups:
        group_row += [Paragraph(_esc(name), styles[style]), "", ""]
    for _ in range(2):
        subhead_row += [Paragraph(text, styles["subhead_right"])
                        for text in ("₽/м²", "Объём на м²", "Цена за ед.")]
    subhead_row += [Paragraph(text, styles["subhead_right"]) for text in ("Всего", "Проект", "Цена")]
    group_row.append(Paragraph("Пояснение", styles["head"]))
    subhead_row.append("")
    data = [group_row, subhead_row]
    extra_rows = []

    for row in result["rows"]:
        line = [Paragraph(_esc(row["label"]), styles["cell"])]
        for side in (row["object"], row["base"]):
            line += [
                Paragraph(side["per_sqm_display"], styles["cell_right"]),
                Paragraph(side["coef_display"], styles["cell_muted_right"]),
                Paragraph(side["unit_price_display"], styles["cell_muted_right"]),
            ]
        diff = row["diff_display"]
        if row["dearer"]:
            diff = f'<font color="{_hex(RED)}">{diff}</font>'
        line += [
            Paragraph(diff, styles["cell_right_bold"]),
            Paragraph(row["volume_display"], styles["cell_right"]),
            Paragraph(row["price_display"], styles["cell_right"]),
            Paragraph(_pair_explanation(row), styles["cell"]),
        ]
        data.append(line)
        extra = row.get("extra")
        if extra:
            extra_rows.append(len(data))
            data.append([
                Paragraph(_esc(extra["label"]), styles["cell"]),
                Paragraph(extra["object_display"], styles["cell_right"]), "", "",
                Paragraph(extra["base_display"], styles["cell_right"]), "", "",
                Paragraph(extra["diff_display"], styles["cell_right"]), "", "",
                Paragraph(_esc(extra["explanation"]), styles["cell"]),
            ])
    for total in result["totals"]:
        data.append([
            Paragraph(_esc(total["label"]), styles["cell_label"]),
            Paragraph(total["object"]["per_sqm_display"], styles["cell_right_bold"]), "", "",
            Paragraph(total["base"]["per_sqm_display"], styles["cell_right_bold"]), "", "",
            Paragraph(total["diff_display"], styles["cell_right_bold"]),
            Paragraph(total["volume_display"], styles["cell_right"]),
            Paragraph(total["price_display"], styles["cell_right"]),
            Paragraph(f"Не разложено: {total['rest_display']}", styles["cell"]),
        ])

    table = Table(data, colWidths=col_widths, repeatRows=2)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (0, 1), HEAD_BG),
        ("SPAN", (0, 0), (0, 1)),
        ("BACKGROUND", (-1, 0), (-1, 1), HEAD_BG),
        ("SPAN", (-1, 0), (-1, 1)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("BACKGROUND", (0, -len(result["totals"])), (-1, -1), HEAD_BG),
    ]
    for index, (_name, _style, color) in enumerate(groups):
        col = 1 + index * 3
        style.append(("SPAN", (col, 0), (col + 2, 0)))
        style.append(("BACKGROUND", (col, 0), (col + 2, 1), _fade(color, 0.88)))
    for line in extra_rows:
        for col in (1, 4, 7):
            style.append(("SPAN", (col, line), (col + 2, line)))
    table.setStyle(TableStyle(style))
    story += [table, Spacer(1, 6), Paragraph(
        "Объём на м² — объём вида работ на 1 м² общей площади (месяцы и лифты — на "
        "10 000 м²). «Проект» — часть разницы от другого объёма при цене базы, "
        "«Цена» — от другой цены за единицу при объёме объекта. Бетон — стоимость "
        "«Монолит + МК» на м³ бетона.",
        styles["sub"],
    )]
    doc.build(story, onFirstPage=_draw_logo, onLaterPages=_draw_logo)
    return buffer.getvalue()


# --- рейтинг предложений (Анализ КП) ----------------------------------------


def _kp_money(value):
    return cost_increase.format_number(round(value)) if value is not None else "—"


def _kp_deviation_paragraph(pct, styles, colored=True):
    """Отклонение от эталона — тем же цветом, что и на экране: до 30% выше
    янтарным, больше — красным. ``colored=False`` — второе, справочное
    отклонение рядом с главным: оно без цвета, чтобы не спорить с ним."""
    if pct is None:
        return Paragraph("—", styles["cell_muted_right"])
    text = cost_increase.format_percent(pct)
    if not colored:
        return Paragraph(text, styles["cell_right"])
    if pct > 30:
        return Paragraph(f'<font color="{_hex(RED)}"><b>{text}</b></font>', styles["cell_right"])
    if pct > 0:
        return Paragraph(f'<font color="{_hex(AMBER)}"><b>{text}</b></font>', styles["cell_right"])
    return Paragraph(text, styles["cell_right"])


def _kp_rank_table(rows, styles, page_width, overall, history=None, building_class=None,
                   reference=None, area=None, show_average=True):
    """Подрядчики от лучшего к худшему: место, имя, стоимость, ₽/м²,
    отклонение от средней; в общем рейтинге ещё — сколько разделов не
    расценено и сколько наших объектов у подрядчика, всего и в классе.

    ``reference`` — расчётная стоимость MR Group (второй сценарий): тогда
    над подрядчиками строка-эталон и колонка «К расчётной MR», и цвет
    отклонения — по ней."""
    ref = reference is not None
    headers = ["№", "Подрядчик", "Итого, ₽" if overall else "Стоимость, ₽", "₽/м²"]
    ratios = [0.05, 0.3, 0.14, 0.09]
    if ref:
        headers.append("К расчётной MR")
        ratios.append(0.1)
    if show_average:
        headers.append("К средней по классу")
        ratios.append(0.1)
    if overall:
        headers += [
            "Не расценено разделов", "Объекты MR Group, сумма договоров",
            f"Из них класса «{_esc(building_class)}»",
        ]
        ratios += [0.08, 0.13, 0.13]
    history = history or {}
    scale = page_width / sum(ratios)
    col_widths = [r * scale for r in ratios]

    data = [[
        Paragraph(h, styles["head"] if i < 2 else styles["subhead_right"])
        for i, h in enumerate(headers)
    ]]
    unpriced_rows = []
    reference_index = None
    if ref:
        reference_index = len(data)
        line = [
            Paragraph("—", styles["cell_muted"]),
            Paragraph("Расчётная стоимость MR Group", styles["cell_label"]),
            Paragraph(_kp_money(reference), styles["cell_right_bold"]),
            Paragraph(_kp_money(float(reference) / float(area)), styles["cell_muted_right"]),
            Paragraph("эталон", styles["cell_right"]),
        ]
        if show_average:
            line.append(Paragraph("—", styles["cell_muted_right"]))
        if overall:
            line += [Paragraph("—", styles["cell_muted_right"])] * 3
        data.append(line)
    for row in rows:
        line = [
            Paragraph(str(row.place) if row.place else "—", styles["cell_muted"]),
            Paragraph(_esc(row.name), styles["cell_label"]),
        ]
        if row.total is None:
            unpriced_rows.append(len(data))
            line += [Paragraph("не расценено", styles["cell_muted"])] + [""] * (
                1 + (1 if ref else 0) + (1 if show_average else 0)
            )
        else:
            line += [
                Paragraph(_kp_money(row.total), styles["cell_right_bold"]),
                Paragraph(_kp_money(row.per_sqm), styles["cell_muted_right"]),
            ]
            if ref:
                line.append(_kp_deviation_paragraph(row.ref_deviation_pct, styles))
            if show_average:
                line.append(_kp_deviation_paragraph(row.deviation_pct, styles, colored=not ref))
        if overall:
            record = history.get(row.name)
            line.append(Paragraph(str(row.unpriced) if row.unpriced else "—", styles["cell_right"]))
            for count, total in (
                (record.count, record.total) if record else (0, 0),
                (record.class_count, record.class_total) if record else (0, 0),
            ):
                text = f"{count} · {kp_analysis.format_big_money(total)}" if count else "—"
                line.append(Paragraph(text, styles["cell_muted_right"]))
        data.append(line)

    tbl = Table(data, colWidths=col_widths, repeatRows=1)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, 0), "BOTTOM"),
        ("VALIGN", (0, 1), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]
    # Лучшее предложение — подложкой акцентного цвета, как «лучшее» на экране.
    first = 2 if ref else 1
    if rows and rows[0].place == 1:
        style.append(("BACKGROUND", (0, first), (-1, first), _fade(ACCENT, 0.9)))
    if reference_index is not None:
        style.append(("BACKGROUND", (0, reference_index), (-1, reference_index), HEAD_BG))
    for index in unpriced_rows:
        style.append(("SPAN", (2, index), (3 + (1 if ref else 0) + (1 if show_average else 0), index)))
    tbl.setStyle(TableStyle(style))
    return tbl


def _kp_history_block(ranking, history, building_class, styles, page_width):
    """Объекты каждого подрядчика у нас — тот же список, что раскрывается
    на экране, по подрядчику на таблицу, в порядке рейтинга."""
    story = [
        Paragraph("Объекты MR Group", styles["heading"]),
        Paragraph(
            "Объекты базы, где подрядчик — генподрядчик (по паспорту объекта), и "
            f"цены работ по их договорам. Объекты класса «{_esc(building_class)}» выделены.",
            styles["sub"],
        ),
    ]
    col_widths = [page_width * 0.39, page_width * 0.18, page_width * 0.08,
                  page_width * 0.12, page_width * 0.23]
    for row in ranking.overall:
        record = history.get(row.name)
        if not record or not record.count:
            story.append(Paragraph(f"<b>{_esc(row.name)}</b> — у нас объектов нет.", styles["body"]))
            story.append(Spacer(1, 4))
            continue
        data = [[
            Paragraph("Объект", styles["head"]),
            Paragraph("Класс", styles["head"]),
            Paragraph("Год", styles["subhead_right"]),
            Paragraph("₽/м²", styles["subhead_right"]),
            Paragraph("Цена работ по договору, ₽", styles["subhead_right"]),
        ]]
        highlighted = []
        for obj in record.objects:
            if obj.in_class:
                highlighted.append(len(data))
            data.append([
                Paragraph(_esc(obj.name), styles["cell"]),
                Paragraph(_esc(obj.building_class or "—"), styles["cell_muted"]),
                Paragraph(obj.year or "—", styles["cell_muted_right"]),
                Paragraph(_kp_money(obj.price_per_sqm) if obj.price_per_sqm is not None else "—",
                          styles["cell_right"]),
                Paragraph(_kp_money(obj.price) if obj.price is not None else "не указана",
                          styles["cell_right"]),
            ])
        data.append([
            Paragraph("Итого", styles["cell_label"]), "", "", "",
            Paragraph(_kp_money(record.total), styles["cell_right_bold"]),
        ])
        tbl = Table(data, colWidths=col_widths, repeatRows=1)
        style = [
            ("GRID", (0, 0), (-1, -1), 0.5, GRID),
            ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
            ("BACKGROUND", (0, -1), (-1, -1), HEAD_BG),
            ("SPAN", (0, -1), (3, -1)),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]
        for index in highlighted:
            style.append(("BACKGROUND", (0, index), (-1, index), _fade(ACCENT, 0.9)))
        tbl.setStyle(TableStyle(style))
        summary = (
            f"{record.count} объект(ов) на {kp_analysis.format_big_money(record.total)}, "
            f"в классе «{_esc(building_class)}» — {record.class_count}"
        )
        if record.class_count:
            summary += f" на {kp_analysis.format_big_money(record.class_total)}"
        story.append(KeepTogether([
            Paragraph(_esc(row.name), styles["subheading"]),
            Paragraph(summary, styles["sub"]),
            tbl,
        ]))
    return story


def build_kp_ranking_pdf(ranking, building_class, area, considered, excluded,
                         file_name=None, history=None, averages=None) -> bytes:
    """«Анализ КП» — рейтинг предложений от лучшего к худшему, в целом и по
    каждому виду работ, тем же оформлением, что и остальные файлы программы.

    ``ranking`` — то, что вернул ``kp_analysis.rank``; ``considered`` и
    ``excluded`` — сколько объектов класса вошло в среднюю и какие выпали.
    ``averages`` — сама ``kp_analysis.ClassAverages``: откуда поправка на
    инфляцию и объекты без года подписания.
    """
    _ensure_fonts()
    styles = _styles()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=PAGE_SIZE, title="Анализ КП — рейтинг предложений",
        leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=MARGIN,
    )
    page_width = PAGE_SIZE[0] - doc.leftMargin - doc.rightMargin

    intro = (
        f"Класс «{_esc(building_class)}», общая площадь "
        f"{cost_increase.format_number(area)} м². Средняя ₽/м² — по {considered} "
        "объект(ам) этого класса: смета плюс подписанные и планируемые "
        "удорожания, при НДС 22%"
    )
    inflation = averages.inflation if averages is not None else None
    if inflation is not None:
        rate = f"{inflation:g}".replace(".", ",")
        intro += (
            f"; смета приведена к ценам {averages.target_year} г. по инфляции "
            f"{rate}% в год от года подписания договора, удорожание — без неё "
            "(оно подписано позже, по ценам своего времени)."
        )
    else:
        intro += ", без поправки на инфляцию."
    if file_name:
        intro = f"Файл: {_esc(file_name)}. " + intro
    story = [
        Paragraph("Анализ КП — рейтинг предложений", styles["title"]),
        Paragraph(intro, styles["sub"]),
    ]
    if excluded:
        story.append(Paragraph(
            "Не вошли в среднюю — не известна ставка НДС: " + _esc(", ".join(excluded)) + ".",
            styles["sub"],
        ))
    if averages is not None and averages.no_year:
        story.append(Paragraph(
            "Не вошли в среднюю — не известен год подписания: "
            + _esc(", ".join(averages.no_year)) + ".",
            styles["sub"],
        ))
    if inflation is not None and averages.objects:
        story.append(Paragraph(
            "Множители смет: " + "; ".join(
                f"{_esc(obj.name)} ({obj.year}) ×{obj.factor:.3f}".replace(".", ",")
                for obj in averages.objects
            ) + ".",
            styles["sub"],
        ))

    ref = ranking.reference_total is not None
    story.append(Paragraph("Рейтинг предложений", styles["heading"]))
    note = "Итог — сумма разделов, которые подрядчик расценил."
    if ref:
        note = (f"Эталон — расчётная стоимость MR Group: {_kp_money(ranking.reference_total)} ₽; "
                "цвет — по отклонению от неё. " + note)
    if ranking.expected_total:
        note += f" Ожидаемая стоимость по средней класса: {_kp_money(ranking.expected_total)} ₽."
    note += " Кто не расценил часть разделов, выглядит дешевле, чем есть, — см. последнюю колонку."
    story.append(Paragraph(note, styles["sub"]))
    story.append(_kp_rank_table(
        ranking.overall, styles, page_width, overall=True,
        history=history, building_class=building_class,
        reference=ranking.reference_total, area=area,
    ))

    story.append(Paragraph("По видам работ", styles["heading"]))
    for item in ranking.sections:
        section = item.section
        title = _esc(section.name)
        if section.label and section.label.lower() != section.name.lower():
            title += f' <font color="{_hex(MUTED)}" size="8">{_esc(section.label)}</font>'
        parts = []
        if ref:
            parts.append(
                f"Расчётная стоимость MR Group: {_kp_money(section.reference)} ₽."
                if section.reference else "Расчётная стоимость MR Group не указана."
            )
        if section.avg_per_sqm is not None:
            parts.append(f"Средняя по классу: {_kp_money(section.avg_per_sqm)} ₽/м² "
                         f"(объектов: {section.count}), ожидаемая стоимость "
                         f"{_kp_money(section.expected)} ₽.")
        elif not ref:
            parts.append("Средней по классу нет — ни у одного объекта класса нет такого "
                         "раздела, сравниваются только подрядчики между собой.")
        story.append(KeepTogether([
            Paragraph(title, styles["subheading"]),
            Paragraph(" ".join(parts), styles["sub"]),
            _kp_rank_table(
                item.rows, styles, page_width, overall=False,
                reference=section.reference if ref else None, area=area,
                show_average=not (ref and section.avg_per_sqm is None),
            ),
        ]))

    if history is not None:
        story += _kp_history_block(ranking, history, building_class, styles, page_width)

    doc.build(story, onFirstPage=_draw_logo, onLaterPages=_draw_logo)
    return buffer.getvalue()


# --- справка по одному объекту ----------------------------------------------
#
# Тот же набор карточек, что на странице проекта, минус сама смета: там,
# где смета нужна, эту справку и печатают — смотреть в файле в саму смету
# незачем, а с тысячами строк она ещё и раздула бы файл до неприличных
# размеров. Удорожание в справку входит: это не смета, а отдельный, уже
# посчитанный отчёт по видам работ.


def _project_cover_image(cover_path, max_width, max_height):
    """Картинка объекта, вписанная в отведённый прямоугольник — или None,
    если обложки нет или прочитать её не удалось (битый файл, формат без
    поддержки в Pillow). Не увеличивается сверх своего размера — маленькая
    обложка так и остаётся маленькой, а не расплывается."""
    if not cover_path:
        return None
    path = Path(cover_path)
    if not path.exists():
        return None
    try:
        with PILImage.open(path) as im:
            width_px, height_px = im.size
    except Exception:
        return None
    if not width_px or not height_px:
        return None
    ratio = min(max_width / width_px, max_height / height_px, 1.0)
    image = Image(str(path), width=width_px * ratio, height=height_px * ratio)
    image.hAlign = "LEFT"
    return image


def _label_value_table(rows, styles, page_width, label_ratio=0.42):
    """Таблица label/значение в две колонки — форма, общая у «Паспорта
    объекта», «Паспорта договора» и «Расчётных коэффициентов».

    ``label`` — всегда подпись поля из фиксированного словаря labels; сам
    экран экранировать не нужно. ``value`` — со стороны данных: то, что
    человек вписал или программа извлекла из документа, и оно экранируется
    здесь одним местом на все три вызывающих блока.
    """
    label_w = min(230.0, page_width * label_ratio)
    value_w = page_width - label_w
    data = [
        [Paragraph(label, styles["cell_label"]), Paragraph(_esc(value), styles["cell"])]
        for label, value in rows
    ]
    table = Table(data, colWidths=[label_w, value_w])
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    return table


def _project_facts_block(passport, fields, field_labels, numeric_fields,
                         format_number, price_per_sqm, styles, page_width):
    rows = []
    for field in fields:
        if field == "project_name":
            continue
        value = passport.get(field)
        if value is None:
            text = "—"
        elif field in numeric_fields:
            text = format_number(value)
        else:
            text = str(value)
        rows.append((field_labels.get(field, field), text))
        if field == "contract_price_rub":
            psqm = price_per_sqm(passport)
            rows.append((
                "Цена за м², руб.",
                format_number(psqm) if psqm is not None else "—",
            ))
    return [
        Paragraph("Паспорт объекта", styles["heading"]),
        _label_value_table(rows, styles, page_width),
    ]


def _project_terms_block(passport, has_contract_terms, contract_fields,
                         contract_field_labels, styles, page_width):
    # Shown either when a real protocol was uploaded, or when at least one
    # field already has a value from somewhere else (the portfolio Excel
    # import, typically) — the same two cases the project page itself shows
    # this card for.
    if not has_contract_terms and not any(passport.get(field) for field in contract_fields):
        return []
    rows = [
        (contract_field_labels.get(field, field), passport.get(field) or "—")
        for field in contract_fields
    ]
    return [
        Paragraph("Паспорт договора", styles["heading"]),
        _label_value_table(rows, styles, page_width),
    ]


def _project_coefficients_block(
    has_estimate, concrete_volume, concrete_coefficient,
    facade_area, facade_coefficient, rebar_coefficient,
    format_number, styles, page_width,
):
    rows = []
    if has_estimate and concrete_volume is not None:
        rows.append(("Объём монолита по смете, м³", format_number(concrete_volume)))
        rows.append((
            "Коэффициент монолита за общую площадь по СП, м³/м²",
            format_number(concrete_coefficient) if concrete_coefficient is not None else "—",
        ))
    rows.append((
        "Коэффициент арматуры (средний), кг/м³",
        format_number(rebar_coefficient) if rebar_coefficient is not None else "—",
    ))
    rows.append((
        "Площадь фасада по смете, м²",
        format_number(facade_area) if facade_area is not None else "—",
    ))
    rows.append((
        "Коэффициент фасада за общую площадь по СП, м²(фас)/м²",
        format_number(facade_coefficient) if facade_coefficient is not None else "—",
    ))
    return [
        Paragraph("Расчётные коэффициенты бетонных и фасадных конструкций", styles["heading"]),
        _label_value_table(rows, styles, page_width),
    ]


def _project_increase_block(report, format_number, format_percent, format_delta,
                            styles, page_width):
    """«Удорожание объекта» — тот же отчёт по видам работ, что на странице
    проекта. Не смета: это её отдельный посчитанный результат, и в справку
    он входит, даже когда саму смету туда класть не нужно."""
    if not report:
        return []

    if report.from_estimate:
        note = (
            'Удорожание считается от сметы: столбец «стало» против стоимости '
            'раздела в смете. К «было» программа обращается только там, где '
            '«стало» пустое.'
        )
        baseline_header = "Смета, руб."
    else:
        note = (
            'Смета не загружена, поэтому удорожание считается от столбца '
            '«было» самого файла.'
        )
        baseline_header = "Было, руб."

    # Built up in block, not story directly, and wrapped in KeepTogether
    # below: without it the heading could be the last thing that fits at
    # the bottom of a page, with the table itself starting fresh on the
    # next one.
    block = [
        Paragraph("Удорожание объекта", styles["heading"]),
        Paragraph(note, styles["sub"]),
    ]

    label_w = min(150.0, page_width * 0.3)
    columns = 4
    rest = max(page_width - label_w, 200.0) / columns
    head = [
        Paragraph("Вид работ", styles["head"]),
        Paragraph(baseline_header, styles["head"]),
        Paragraph("Стало, руб.", styles["head"]),
        Paragraph("Удорожание, руб.", styles["head"]),
        Paragraph("Удорожание, %", styles["head"]),
    ]
    data = [head]
    for row in report.rows:
        colour = RED if row.delta > 0 else (ACCENT if row.delta < 0 else MUTED)
        current_text = format_number(row.current)
        if row.source == "was":
            current_text += f' <font size="6" color="{_hex(AMBER)}">— в «стало» пусто, взято «было»</font>'
        elif row.source == "none":
            current_text += f' <font size="6" color="{_hex(AMBER)}">— в файле нет данных</font>'
        percent_text = format_percent(row.percent) if row.percent is not None else "новые работы"
        data.append([
            Paragraph(_esc(row.label), styles["cell"]),
            Paragraph(format_number(row.baseline), styles["cell_right"]),
            Paragraph(current_text, styles["cell_right"]),
            Paragraph(
                f'<font color="{_hex(colour)}">{format_delta(row.delta)}</font>',
                styles["cell_right"],
            ),
            Paragraph(
                f'<font color="{_hex(colour)}">{percent_text}</font>',
                styles["cell_right"],
            ),
        ])

    total = report.total
    total_colour = RED if total.delta > 0 else (ACCENT if total.delta < 0 else MUTED)
    data.append([
        Paragraph(total.label, styles["cell_label"]),
        Paragraph(format_number(total.baseline), styles["cell_right"]),
        Paragraph(format_number(total.current), styles["cell_right"]),
        Paragraph(
            f'<font color="{_hex(total_colour)}">{format_delta(total.delta)}</font>',
            styles["cell_right"],
        ),
        Paragraph(
            f'<font color="{_hex(total_colour)}">{format_percent(total.percent) or "—"}</font>',
            styles["cell_right"],
        ),
    ])

    table = Table(data, colWidths=[label_w] + [rest] * columns, repeatRows=1)
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("BACKGROUND", (0, -1), (-1, -1), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    block.append(table)
    story = [KeepTogether(block)]

    # report.unmatched (rows the file has no «вид работ» line for) isn't
    # listed here any more — a detailed file can name hundreds of them,
    # turning this into an unreadable wall of text. Still computed and
    # logged by cost_increase.build_report, just not printed.
    return story


def build_project_pdf(
    passport: dict, fields: list, field_labels: dict, numeric_fields=(),
    format_number=str, price_per_sqm=lambda data: None,
    has_contract_terms=False, contract_fields=(), contract_field_labels=None,
    cover_path=None,
    has_estimate=False, concrete_volume=None, concrete_coefficient=None,
    facade_area=None, facade_coefficient=None,
    cost_increase_report=None, format_percent=None, format_delta=None,
) -> bytes:
    """Справка по одному объекту — паспорт, договор, коэффициенты и
    удорожание, картинкой и одним файлом. Смета в неё не входит: кто хочет
    сверить со сметой, откроет её отдельно — здесь только то, что нужно,
    чтобы сослаться на объект, не заходя в приложение.
    """
    _ensure_fonts()
    styles = _styles()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=PROJECT_PAGE_SIZE, title=passport.get("project_name") or "Справка по объекту",
        leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=MARGIN,
    )
    page_width = PROJECT_PAGE_SIZE[0] - doc.leftMargin - doc.rightMargin

    story = [Paragraph(_esc(passport.get("project_name")) or "Справка по объекту", styles["title"])]
    cover = _project_cover_image(cover_path, min(260.0, page_width), 180.0)
    if cover is not None:
        story.append(cover)
        story.append(Spacer(1, 8))
    if passport.get("address"):
        story.append(Paragraph(_esc(passport["address"]), styles["sub"]))

    story += _project_facts_block(
        passport, fields, field_labels, numeric_fields,
        format_number, price_per_sqm, styles, page_width,
    )
    story += _project_terms_block(
        passport, has_contract_terms, contract_fields, contract_field_labels or {},
        styles, page_width,
    )
    story += _project_coefficients_block(
        has_estimate, concrete_volume, concrete_coefficient,
        facade_area, facade_coefficient, passport.get("rebar_coefficient_avg"),
        format_number, styles, page_width,
    )
    story += _project_increase_block(
        cost_increase_report, format_number, format_percent, format_delta,
        styles, page_width,
    )

    doc.build(story, onFirstPage=_draw_logo, onLaterPages=_draw_logo)
    return buffer.getvalue()
