"""ЛБМ — лист базовых материалов (ведомость цен на базовые материалы,
приложение к договору генподряда).

Файл — таблица «№ / Наименование / Производитель / Цена материала / Ед. изм.
/ Комментарий», поделённая строками-заголовками на разделы («5 Лифты», «6
Инженерные системы», «6.1 Основное оборудование механических систем»).
Номера разделов есть не везде: в части файлов заголовки идут без номера, и
верхний уровень тогда узнаётся по названию («Инженерные системы», «Лифты»).

Нужны позиции, цена которых указана за комплект — единица измерения «компл»,
«руб./компл», «руб/компл», «USD/компл», «комплект»: лифты, насосы,
вентустановки, шинопровод, щитовое оборудование, СУСС. Это крупные суммы
целиком, и именно их потом сравнивают между объектами. У каждой позиции
запоминается раздел, в котором она стоит.

Колонки ищутся по шапке, а не по номеру: в одних файлах между ценой и
единицей стоит «Валюта», в других — две цены (с НДС 22 % и 20 %, берётся
первая). Листы без колонки цены материала (протокол ОУ, оптимизация) —
не ЛБМ и пропускаются.
"""

import datetime
import io
import json
import re
from pathlib import Path

import openpyxl

# Меняется, когда меняется то, что читается из файла: сохранённый разбор
# старой версии читается заново.
PARSER_VERSION = 2

_KOMPL_RE = re.compile(r"компл", re.IGNORECASE)
_TOP_NUMBER_RE = re.compile(r"^\d+\.?$")
_SUB_NUMBER_RE = re.compile(r"^\d+(\.\d+)+\.?$")
_DATE_RE = re.compile(r"ДАТА ФИКСАЦИИ[^:]*:\s*(.+)", re.IGNORECASE)
_VAT_RE = re.compile(r"_(\d{2})%_")

# Конец таблицы: дальше примечания и подписи.
_END_MARKERS = ("примечание", "подписи сторон", "(*)")

# Верхние разделы ЛБМ — по ним узнаётся верхний уровень там, где у
# заголовков нет номеров.
_TOP_SECTIONS = (
    "несущие конструкции", "перегородки", "устройство фасадов", "фасады",
    "отделка", "лифты", "инженерные системы", "благоустройство", "тх",
    "кровля", "гидроизоляция", "виброизоляция", "изделия индивидуального",
    "сантехнические приборы", "зип",
)


class LbmError(Exception):
    """Файл не похож на ЛБМ: не нашлось листа с наименованием и ценой."""


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.strftime("%d.%m.%Y")
    return re.sub(r"\s+", " ", str(value)).strip()


def _is_top_heading(number, name):
    if number and _TOP_NUMBER_RE.match(number):
        return True
    if number:
        return False
    lowered = name.lower()
    # «Отделка паркинга» — подраздел отделки, а не новый верхний раздел.
    return any(
        lowered == top or (lowered.startswith(top) and top not in ("отделка",))
        for top in _TOP_SECTIONS
    )


def _columns(header):
    """Номера колонок по шапке: ``{number, name, maker, price, currency,
    unit, comment}`` — или None, если это не шапка ЛБМ."""
    found = {}
    for index, value in enumerate(header):
        text = _text(value).lower()
        if not text:
            continue
        if "number" not in found and text.startswith("№"):
            found["number"] = index
        elif "name" not in found and text.startswith("наименование"):
            found["name"] = index
        elif "maker" not in found and text.startswith("производитель"):
            found["maker"] = index
        elif "price" not in found and text.startswith("цена материала"):
            found["price"] = index
        elif "currency" not in found and text.startswith("валют"):
            found["currency"] = index
        elif "unit" not in found and text.startswith("ед"):
            found["unit"] = index
        elif "comment" not in found and "unit" in found and (
            "источник" in text or "комментар" in text
        ):
            found["comment"] = index
    if "name" in found and "price" in found and "unit" in found:
        return found
    return None


def _cell(row, columns, key):
    index = columns.get(key)
    if index is None or index >= len(row):
        return None
    return row[index]


def _price(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = _text(value).replace(" ", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _currency(unit, currency_cell):
    explicit = _text(currency_cell).upper()
    if explicit in ("USD", "EUR", "RUB", "CNY", "YUAN"):
        return "RUB" if explicit == "RUB" else explicit
    head = unit.split("/")[0].strip().upper()
    if head in ("USD", "EUR"):
        return head
    return "RUB"


def _read_sheet(ws):
    """``(items, date)`` по одному листу, или None — лист не ЛБМ."""
    columns = None
    date = None
    items = []
    top = ""
    # Подразделы под верхним разделом: ``[(глубина, название)]``. Глубина —
    # по номеру («4.1» — 2, «4.1.6» — 3); у заголовка без номера — сразу
    # под верхним разделом.
    subs = []
    for row in ws.iter_rows(values_only=True):
        row = list(row)
        joined = " ".join(_text(v) for v in row if v is not None)
        if columns is None:
            match = _DATE_RE.search(joined)
            if match and not date:
                date = match.group(1).strip() or None
            columns = _columns(row)
            continue
        if not joined:
            continue
        match = _DATE_RE.search(joined)
        if match and not date:
            date = match.group(1).strip() or None
        number = _text(_cell(row, columns, "number"))
        name = _text(_cell(row, columns, "name"))
        lead = (number or name).lower()
        if any(lead.startswith(marker) for marker in _END_MARKERS):
            break
        price_cell = _cell(row, columns, "price")
        unit = _text(_cell(row, columns, "unit"))
        price = _price(price_cell)
        if not name:
            continue
        if price is None and not unit:
            # Заголовок раздела.
            if _is_top_heading(number, name):
                top, subs = name, []
            else:
                depth = number.count(".") + 1 if _SUB_NUMBER_RE.match(number) else 2
                subs = [(d, n) for d, n in subs if d < depth] + [(depth, name)]
            continue
        if not _KOMPL_RE.search(unit):
            continue
        items.append({
            "number": number,
            "name": name,
            "maker": _text(_cell(row, columns, "maker")),
            "price": price,
            "currency": _currency(unit, _cell(row, columns, "currency")),
            "unit": unit,
            "comment": _text(_cell(row, columns, "comment")),
            "section": top,
            "subsection": " → ".join(n for _d, n in subs),
        })
    if columns is None:
        return None
    return items, date


def read(source, filename=""):
    """Разбор ЛБМ: ``{sheet, date, vat, items}``. ``source`` — путь или
    байты файла. Бросает LbmError, если ни один лист не похож на ЛБМ."""
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    try:
        workbook = openpyxl.load_workbook(source, read_only=True, data_only=True)
    except Exception as error:   # повреждённый или не тот файл
        raise LbmError(f"не удалось открыть файл: {error}") from error
    try:
        for ws in workbook.worksheets:
            result = _read_sheet(ws)
            if result is None:
                continue
            items, date = result
            vat = _VAT_RE.search(filename or "")
            return {
                "sheet": ws.title,
                "date": date,
                "vat": int(vat.group(1)) if vat else None,
                "items": items,
            }
    finally:
        workbook.close()
    raise LbmError("не найден лист с колонками «Наименование», «Цена материала» и «Ед. изм.»")


# --- Файлы проекта ---------------------------------------------------------

_SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_filename(name):
    """Имя файла без пути и запрещённых знаков — под ним файл и хранится."""
    name = Path(str(name).replace("\\", "/")).name
    name = _SAFE_NAME_RE.sub("_", name).strip(" .")
    return name or "lbm.xlsx"


def lbm_dir(root, slug):
    from . import storage
    return storage.raw_dir(root, slug) / "lbm"


def _parsed_path(path):
    return path.with_name(path.name + ".json")


def save(root, slug, filename, data):
    """Сохранить файл ЛБМ (заменяет файл с тем же именем) вместе с разбором.
    Сначала разбор — файл, который не читается, не сохраняется вовсе."""
    name = safe_filename(filename)
    parsed = read(data, name)
    folder = lbm_dir(root, slug)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    _parsed_path(path).write_text(
        json.dumps({"version": PARSER_VERSION, **parsed}, ensure_ascii=False),
        encoding="utf-8",
    )
    return name, parsed


def delete(root, slug, filename):
    """Удалить файл ЛБМ вместе с его разбором. True — файла больше нет."""
    path = lbm_dir(root, slug) / safe_filename(filename)
    for target in (path, _parsed_path(path)):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            return False
    return not path.exists()


def files(root, slug):
    """Файлы ЛБМ проекта с разбором: ``[{name, sheet, date, vat, items}]``,
    по имени. Разбор старой версии (или потерянный) делается заново."""
    folder = lbm_dir(root, slug)
    if not folder.is_dir():
        return []
    result = []
    for path in sorted(folder.glob("*.xlsx"), key=lambda p: p.name.lower()):
        if path.name.startswith("~$"):
            continue
        parsed = None
        try:
            stored = json.loads(_parsed_path(path).read_text(encoding="utf-8"))
            if stored.get("version") == PARSER_VERSION:
                parsed = stored
        except (OSError, ValueError):
            pass
        if parsed is None:
            try:
                parsed = read(path, path.name)
            except LbmError:
                parsed = {"sheet": None, "date": None, "vat": None, "items": [], "error": True}
            else:
                try:
                    _parsed_path(path).write_text(
                        json.dumps({"version": PARSER_VERSION, **parsed}, ensure_ascii=False),
                        encoding="utf-8",
                    )
                except OSError:
                    pass
        result.append({"name": path.name, **parsed})
    return result


def grouped(items):
    """Позиции по разделам для таблицы: ``[(раздел, [(подраздел, [позиции])])]``
    в порядке файла."""
    sections = []
    for item in items:
        section = item.get("section") or "Без раздела"
        if not sections or sections[-1][0] != section:
            sections.append((section, []))
        subs = sections[-1][1]
        sub = item.get("subsection") or ""
        if not subs or subs[-1][0] != sub:
            subs.append((sub, []))
        subs[-1][1].append(item)
    return sections
