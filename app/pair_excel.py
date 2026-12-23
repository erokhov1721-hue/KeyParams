"""«Сравнение двух объектов» в Excel — то же, что на экране, одной таблицей,
с настоящими числами в ячейках (а не текстом), чтобы файл можно было
дальше считать и править руками.
"""

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import lbm_compare

MONEY = '#,##0" ₽"'
NUMBER = "#,##0"
RATIO = "0.000"
HEAD_FILL = PatternFill("solid", fgColor="E8EEF0")
GROUP_FILLS = ("DCE8F7", "EDE4F7", "F7EBD9")
THIN = Side(style="thin", color="C9D1D3")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WRAP = Alignment(wrap_text=True, vertical="top")

# Вид работ | по объекту: ₽, ₽/м², объём, объём на м², цена за ед. | то же
# по базе | разница: всего, проект, цена | пояснение.
SIDE_COLUMNS = ("Стоимость, ₽", "₽/м²", "Объём", "Объём на м²", "Цена за ед., ₽")
DIFF_COLUMNS = ("Всего", "Проект", "Цена")


def _put(ws, row, col, value, fmt=None, bold=False, fill=None, wrap=False):
    cell = ws.cell(row=row, column=col, value=value)
    cell.border = BORDER
    if fmt:
        cell.number_format = fmt
    if bold:
        cell.font = Font(bold=True)
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)
    if wrap:
        cell.alignment = WRAP
    return cell


def _side_values(side):
    return (side["cost"], side["per_sqm"], side["qty"], side["coef"], side["unit_price"])


def build_workbook(result, conditions) -> bytes:
    obj, base = result["object"], result["base"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Сравнение"

    ws.cell(row=1, column=1, value=f"Сравнение «{obj['name']}» и «{base['name']}»").font = Font(
        bold=True, size=14,
    )
    ws.cell(row=2, column=1, value=result["summary"])
    ws.cell(row=3, column=1, value=conditions)

    board = (
        ("Площадь по СП, м²", obj.get("area"), base.get("area")),
        ("Генподрядчик", obj.get("contractor"), base.get("contractor")),
        ("Год подписания", obj.get("year"), base.get("year")),
        ("Класс", obj.get("building_class"), base.get("building_class")),
    )
    _put(ws, 5, 1, "Показатель", bold=True, fill="E8EEF0")
    _put(ws, 5, 2, obj["name"], bold=True, fill="E8EEF0")
    _put(ws, 5, 3, base["name"], bold=True, fill="E8EEF0")
    for index, (label, left, right) in enumerate(board, start=6):
        _put(ws, index, 1, label)
        _put(ws, index, 2, left, NUMBER if isinstance(left, (int, float)) else None)
        _put(ws, index, 3, right, NUMBER if isinstance(right, (int, float)) else None)

    head = 11
    groups = ((obj["name"], SIDE_COLUMNS), (base["name"], SIDE_COLUMNS),
              ("Разница, ₽/м²", DIFF_COLUMNS))
    _put(ws, head, 1, "Вид работ", bold=True, fill="E8EEF0")
    ws.merge_cells(start_row=head, start_column=1, end_row=head + 1, end_column=1)
    col = 2
    for (title, columns), fill in zip(groups, GROUP_FILLS):
        _put(ws, head, col, title, bold=True, fill=fill)
        ws.merge_cells(start_row=head, start_column=col, end_row=head,
                       end_column=col + len(columns) - 1)
        for offset, name in enumerate(columns):
            _put(ws, head + 1, col + offset, name, bold=True, fill=fill, wrap=True)
        col += len(columns)
    explain_col = col
    _put(ws, head, explain_col, "Пояснение", bold=True, fill="E8EEF0")
    ws.merge_cells(start_row=head, start_column=explain_col, end_row=head + 1,
                   end_column=explain_col)

    formats = (MONEY, NUMBER, NUMBER, RATIO, MONEY)
    row_index = head + 2
    for row in result["rows"]:
        _put(ws, row_index, 1, row["label"], wrap=True)
        col = 2
        for side in (row["object"], row["base"]):
            for value, fmt in zip(_side_values(side), formats):
                _put(ws, row_index, col, value, fmt)
                col += 1
        for value in (row["diff_per_sqm"], row["volume_effect"], row["price_effect"]):
            _put(ws, row_index, col, value, NUMBER)
            col += 1
        notes = row.get("notes") or {}
        explanation = notes.get("calc") or row["explanation"]
        materials = notes.get("lbm") or lbm_compare.as_text(row.get("materials"))
        if materials:
            explanation += "\n\n" + materials
        _put(ws, row_index, explain_col, explanation, wrap=True)
        row_index += 1
        extra = row.get("extra")
        if extra:
            _put(ws, row_index, 1, extra["label"], wrap=True)
            # Коэффициент — под «объёмом на м²» каждого объекта, разница —
            # под «Всего» разницы.
            for col in range(2, explain_col):
                _put(ws, row_index, col, None)
            _put(ws, row_index, 2 + 3, extra["object"], NUMBER)
            _put(ws, row_index, 2 + 5 + 3, extra["base"], NUMBER)
            _put(ws, row_index, 2 + 10, extra["diff"], NUMBER)
            _put(ws, row_index, explain_col, extra["explanation"], wrap=True)
            row_index += 1

    for total in result["totals"]:
        _put(ws, row_index, 1, total["label"], bold=True, fill="E8EEF0")
        values = (
            total["object"]["cost"], None, None, None, None,
            total["base"]["cost"], None, None, None, None,
            total["diff_per_sqm"], total["volume_effect"], total["price_effect"],
        )
        for offset, value in enumerate(values):
            fmt = MONEY if offset in (0, 5) else NUMBER
            _put(ws, row_index, 2 + offset, value, fmt, bold=True, fill="E8EEF0")
        # ₽/м² итога — из суммы и площади, как на экране.
        for col, side in ((3, obj), (8, base)):
            cost = total["object" if col == 3 else "base"]["cost"]
            area = side.get("area")
            ws.cell(row=row_index, column=col).value = cost / area if cost is not None and area else None
        _put(ws, row_index, explain_col, f"Не разложено: {total['rest_display']}",
             bold=True, fill="E8EEF0", wrap=True)
        row_index += 1

    ws.cell(row=row_index + 1, column=1, value=(
        "Объём на м² — объём вида работ на 1 м² общей площади. «Проект» — часть "
        "разницы от другого объёма при цене базы, «Цена» — от другой цены за "
        "единицу при объёме объекта. Бетон — стоимость «Монолит + МК» на м³ бетона."
    ))

    ws.column_dimensions["A"].width = 42
    for col in range(2, explain_col):
        ws.column_dimensions[get_column_letter(col)].width = 15
    ws.column_dimensions[get_column_letter(explain_col)].width = 70
    ws.freeze_panes = ws.cell(row=head + 2, column=2)

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
