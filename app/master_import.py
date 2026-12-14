"""Bulk-import projects from the hand-maintained portfolio workbook.

That workbook (one sheet, "Проекты_НДС 20%") lays projects out as column
blocks rather than rows: each project gets a name in row 4 and its own run
of columns to the next project's, holding both passport-style fields (year
signed, class, contractor, areas — fixed row numbers, shared across every
block) and a full cost-by-work-type table with as many contract-amendment
versions as that project happens to have (variable, both in count and in
what each version is called — "ДС №9", "ДС на согласовании", a specific
date...). Parsing therefore reads passport fields by fixed row number, but
reads the cost table's columns by whatever row 24 actually says for that
block, rather than assuming a fixed set of versions.
"""

import json
import re
from datetime import date, datetime
from decimal import Decimal
from zipfile import BadZipFile

import openpyxl
from openpyxl.utils.exceptions import InvalidFileException

from . import cost_increase, estimate_sections, predicted_increase, storage
from . import passport as passport_module
from .extractors import BUSINESS_PREMIUM_TOKEN
from .passport import BUILDING_CLASS_OPTIONS

# The percentage in the sheet name is the workbook's VAT rate, not a fixed
# label — a later export can just as well be "Проекты_НДС 22%". Matched by
# prefix so the rate can change between uploads without the import starting
# to reject the file; see ``_find_sheet_name``.
SHEET_NAME_PREFIX = "Проекты_НДС"
# One concrete, valid sheet name under that prefix — tests build fixture
# workbooks against this rather than the prefix alone, same as any real
# workbook would use one actual rate, not the bare prefix.
SHEET_NAME = f"{SHEET_NAME_PREFIX} 20%"

PROJECT_NAME_ROW = 4
# What ``NUMBER_COLUMN`` says on the names' own row — see ``_detect_name_row``.
NAME_ROW_MARKER = "проекты"
FIRST_PROJECT_COLUMN = 3

# The "№" / work-type-name columns are shared by the whole sheet, one pair
# of columns to the left of where the first project's own columns start —
# not part of any individual project's column block.
NUMBER_COLUMN = 2
LABEL_COLUMN = 3

ROW_YEAR_SIGNED = 6
ROW_BUILDING_CLASS = 7
ROW_GENERAL_CONTRACTOR = 19
ROW_UNDERGROUND_AREA = 20
ROW_ABOVEGROUND_AREA = 21
ROW_TOTAL_AREA = 22

ROW_VERSION_HEADER = 24
FIRST_COST_ROW = 26
LAST_COST_ROW = 48

# Among however many amendment versions a project's block turns out to
# have, this is the one to treat as the baseline everywhere the imported
# data needs just one — chosen by the user over the others (ДГП, the
# various ДС) because it is the earliest, most settled figure.
PRIMARY_VERSION_LABEL = "Протокол ОУ"

# A secondary column repeats right after its version column with this same
# header text every time — it is that version's cost per square meter, not
# a version of its own, so it gets folded into the preceding version's key
# instead of standing as one.
PER_SQM_HEADER_PREFIX = "стоимость"

# Five «Паспорт договора» fields are read out of the cost table rather than
# any of the fixed passport rows above it — matched by row number, not by
# label text, since the sheet's own labels for these have typos
# ("Банковкская гаранития") that vary block to block. Row "2" is the "Under
# way / site costs" line, whose «Объем» cell states the СМР term in months
# as free text ("29 мес в тч ЗОС"); "2.1" and "2.2" are its bank-guarantee
# sub-items, whose «Объем» cell holds the guarantee's own percentage where
# one is known ("нет"/"да"/"предоставлено" otherwise). "2.1" (advance
# payment) is written down exactly as the cell has it either way — a plain
# "да"/"нет"/"предоставлено" answer is itself meaningful there, at the
# user's own call — and the same cell also answers bank_guarantee
# ("Банковская гарантия на возврат аванса"): a number means one was agreed,
# so "Включено"; the text states its own status directly. "2.2" (performance
# bond) keeps the percent-only, "no figure yet" reading — that field is
# specifically a percentage. vat comes from a different place entirely: the
# block's own «Итого ... с НДС N%» row states it in the row's label text,
# not in any cell value.
SMR_TERM_ROW_NUMBER = "2"
ADVANCE_PAYMENT_ROW_NUMBER = "2.1"
PERFORMANCE_BOND_ROW_NUMBER = "2.2"
VOLUME_COLUMN_KEY = "Объем"

# See ``apply_import``: these, unlike every other field this import writes,
# never overwrite a value the project already has.
CONTRACT_FIELDS_FILLED_ONLY_IF_EMPTY = {
    "smr_term", "advance_payment", "performance_bond_pct", "bank_guarantee", "vat",
    # Коэффициент арматуры у объекта бывает вписан вручную на его странице —
    # там поле и заведено для уточнения; сводный файл его не перебивает.
    "rebar_coefficient_avg",
}

# The photo embedded just below a project's name (row 4) anchors at that
# project's own start column in the workbook seen so far, but sometimes one
# column earlier instead — which side of a cell boundary the image's pixel
# offset happens to round to. Both are checked; neither is assumed.
_COVER_FORMAT_EXTENSIONS = {"png": ".png", "jpeg": ".jpg", "jpg": ".jpg"}


class MasterImportError(Exception):
    """The workbook isn't shaped like the portfolio import expects."""


def _cell(grid, row, col):
    """``grid[row][col]``, 1-indexed like the sheet, out-of-range as None.

    ``grid`` is the whole sheet read once via ``iter_rows(values_only=True)``
    rather than looked up cell by cell: a read-only worksheet's ``.cell()``
    re-walks its underlying XML stream on every random-access call, so at
    this sheet's width (280+ columns) repeated point lookups took minutes
    where one bulk read takes a second.
    """
    if row - 1 >= len(grid):
        return None
    line = grid[row - 1]
    if col - 1 >= len(line):
        return None
    return line[col - 1]


def _clean_text(value):
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


_BUSINESS_PREMIUM_RE = re.compile(BUSINESS_PREMIUM_TOKEN, re.IGNORECASE)
_CLASS_CANONICAL = {option.lower(): option for option in BUILDING_CLASS_OPTIONS}
# «Жилая недвижимость (Бизнес)» — класс жилья стоит в скобках.
_RESIDENTIAL_RE = re.compile(r"жил\w*\s+недвижимость\s*\(([^)]+)\)", re.IGNORECASE)
# Подпись самой строки — «Класс здания» — в колонке объекта классом не считается.
# Школы и детсады в файле записаны по-разному — с «(СОУ) государственные» и
# без; это один класс, и пишется он одним, коротким названием.
SOCIAL_CLASS = "Социальные общеобразовательные учреждения"
_CLASS_ROW_LABEL = "класс здания"


def _canonical_class(text):
    """То же слово в написании ``BUILDING_CLASS_OPTIONS`` («бизнес-премиум»
    → «Бизнес - Премиум»), или сам текст, если такого класса в списке нет."""
    if _BUSINESS_PREMIUM_RE.fullmatch(text):
        return _CLASS_CANONICAL.get("бизнес - премиум", "Бизнес - Премиум")
    return _CLASS_CANONICAL.get(text.lower(), text)


def normalize_building_class(text):
    """Класс объекта из ячейки сводного файла — так, как он там записан.

    У жилья берётся только то, что в скобках: «Жилая недвижимость
    (Бизнес)» → «Бизнес», «МФК Жилая недвижимость (Бизнес-премиум)» →
    «Бизнес - Премиум»; класс, записанный одним словом, остаётся собой.
    Всё остальное — офисы, склады — пишется целиком: «Офисная недвижимость
    (класс А)», «Складская недвижимость». Соцобъекты — одним названием,
    «Социальные общеобразовательные учреждения», с каким бы уточнением
    они ни стояли в файле. Пустая ячейка — None.
    """
    text = _clean_text(text)
    if not text or text.lower() == _CLASS_ROW_LABEL:
        return None
    match = _RESIDENTIAL_RE.search(text)
    if match:
        return _canonical_class(match.group(1).strip())
    if SOCIAL_CLASS.lower() in text.lower():
        return SOCIAL_CLASS
    return _canonical_class(text)


def extract_year(value):
    """A 4-digit year as a string, from a datetime, a bare year number, or
    free text like " Март 2024" — or None if nothing in ``value`` looks
    like one."""
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return str(value.year)
    if isinstance(value, (int, float)):
        year = int(value)
        return str(year) if 1900 <= year <= 2100 else None
    match = re.search(r"\d{4}", str(value))
    return match.group(0) if match else None


REBAR_LABEL = "арматур"


def _rebar_row(grid):
    """Строка «Коэфицент арматуры (средний)» — под таблицей стоимостей, в
    разных файлах на разной высоте, поэтому ищется по подписи в столбце
    названий, а не по номеру. None, если такой строки нет."""
    for index in range(len(grid)):
        label = _cell(grid, index + 1, LABEL_COLUMN)
        if isinstance(label, str) and label.lower().startswith("коэф") and REBAR_LABEL in label.lower():
            return index + 1
    return None


def _parse_passport(grid, col):
    passport = {
        "year_signed": extract_year(_cell(grid, ROW_YEAR_SIGNED, col)),
        "building_class": normalize_building_class(_cell(grid, ROW_BUILDING_CLASS, col)),
        "general_contractor": _clean_text(_cell(grid, ROW_GENERAL_CONTRACTOR, col)),
        "underground_area_sqm": _cell(grid, ROW_UNDERGROUND_AREA, col),
        "aboveground_area_sqm": _cell(grid, ROW_ABOVEGROUND_AREA, col),
        "total_area_sqm": _cell(grid, ROW_TOTAL_AREA, col),
    }
    # Коэффициент арматуры, кг/м³ — в столбце сразу за началом блока объекта
    # (там же, где у строк таблицы стоимость, а не объём). Только свой:
    # у объекта, где ячейка пуста, поля нет вовсе.
    rebar_row = _rebar_row(grid)
    if rebar_row is not None:
        value = _cell(grid, rebar_row, col + 1)
        if _is_number(value) and value > 0:
            passport["rebar_coefficient_avg"] = float(value)
    return passport


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _misplaced_header_problem(grid, start, end):
    """Why this block can't be trusted, in words for the import report —
    or None if its header row holds what a header row should.

    A column is named in text; a number there means the block's columns
    don't sit on the rows this parser reads them from. «SLAVA 4» in the
    22%-VAT workbook of 11.11 had «ДГП» and «ИТОГО ДС» pasted one row too
    high, the «Итого» amount landing where the name belongs: read as is,
    the block had no «ДГП» at all, and importing it replaced the object's
    correct figures with an empty смета.
    """
    for col in range(start, end):
        if _is_number(_cell(grid, ROW_VERSION_HEADER, col)):
            return (
                "в строке заголовков таблицы стоит число вместо названия колонки — "
                "похоже, часть колонок блока сдвинута на строку"
            )
    return None


def _cost_columns(grid, start, end):
    """``[(column, key), ...]`` for the cost table's header row, in order.

    A "Стоимость на 1 м² ..." column has no version of its own — it repeats
    after whichever version column it belongs to — so it's keyed off that
    version's own label rather than its own (identical, ambiguous) text.
    """
    columns = []
    last_label = None
    for col in range(start, end):
        text = _clean_text(_cell(grid, ROW_VERSION_HEADER, col))
        if text is None:
            continue
        if text.lower().startswith(PER_SQM_HEADER_PREFIX) and last_label:
            columns.append((col, f"{last_label}, руб/м²"))
        else:
            columns.append((col, text))
            last_label = text
    return columns


def _parse_cost_table(grid, start, end):
    columns = _cost_columns(grid, start, end)
    rows = []
    for row in range(FIRST_COST_ROW, LAST_COST_ROW + 1):
        label = _clean_text(_cell(grid, row, LABEL_COLUMN))
        if label is None:
            continue
        number = _cell(grid, row, NUMBER_COLUMN)
        rows.append({
            "number": str(number) if number is not None else None,
            "label": label,
            "values": {key: _cell(grid, row, col) for col, key in columns},
        })
    return {
        "primary_version": PRIMARY_VERSION_LABEL,
        "columns": [key for _, key in columns],
        "rows": rows,
    }


def _primary_version_total(cost_table):
    """The primary version's (``Протокол ОУ``, falling back to ``ДГП``) total
    cost for the whole object — «Цена работ» — or None if the block has no
    «Итого» row for either.

    Not a sum of the block's own line items: on the real sheet that sum
    disagrees with the sheet's own printed total (line items include a few
    entries, like bank guarantees, that the printed «Итого» doesn't fold
    in), so only the sheet's own total row is trustworthy. A block can
    print more than one «Итого» row (a running subtotal, then a final one
    after a few more line items) — the last one is kept, since it's the
    most complete.

    Some blocks have no agreed «Протокол ОУ» amount yet (the amendment is
    still pending) but do have a «ДГП» figure on the same row — «ДГП» is
    used there instead of leaving «Цена работ» blank, the same fallback
    already applied to «смета» (see ``estimate_column_key``). A block with
    no agreement at all prints its «Протокол ОУ» cell as a literal 0 rather
    than leaving it empty, so 0 is treated the same as "missing" here —
    a real contract is never actually priced at zero.
    """
    total = None
    for row in cost_table["rows"]:
        if "итого" not in row["label"].lower():
            continue
        value = row["values"].get(cost_table["primary_version"])
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value == 0:
            value = row["values"].get(ESTIMATE_COST_COLUMN_KEY)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            total = value
    return total


_MONTHS_RE = re.compile(r"\d+")
# A construction term has to be within some plausible range of months — the
# real sheet has at least one block where this cell holds a stray cost
# figure (in the billions) instead of a month count, and that's obviously
# not a term to write down.
_PLAUSIBLE_SMR_MONTHS = range(1, 121)


def _smr_term_months(volume):
    """"29 мес в тч ЗОС" -> "29", or None if there's no number in ``volume``
    or it isn't a plausible month count."""
    if volume is None or isinstance(volume, bool):
        return None
    if isinstance(volume, (int, float)):
        months = int(volume)
    else:
        match = _MONTHS_RE.search(str(volume))
        if match is None:
            return None
        months = int(match.group())
    return str(months) if months in _PLAUSIBLE_SMR_MONTHS else None


def _volume_percent(volume):
    """"0.03" -> "3%" — a fraction read as a percentage. Text like
    "да"/"нет"/"предоставлено" means the sheet has no percentage there yet,
    so it's left for manual entry rather than guessed at."""
    if isinstance(volume, bool) or not isinstance(volume, (int, float)):
        return None
    return f"{volume * 100:g}%"


def _advance_payment_value(volume):
    """The advance-payment guarantee row's «Объем» cell, as the sheet has
    it: "0.03" -> "3%" when it's a fraction, or the cell's own text
    ("да"/"нет"/"предоставлено") unchanged when it isn't. Unlike the
    performance-bond row, a plain yes/no answer here is meaningful on its
    own rather than standing in for a missing percentage — at the user's
    own call.
    """
    if volume is None or isinstance(volume, bool):
        return None
    if isinstance(volume, (int, float)):
        return f"{volume * 100:g}%"
    return _clean_text(volume)


def _bank_guarantee_status(volume):
    """"Банковская гарантия на возврат аванса", off the same «Объем» cell as
    advance_payment (2.1): a number means a guarantee percentage was
    actually agreed, hence "Включено"; text states its own status
    directly ("нет..." -> "Не включено", "включ.../да..." -> "Включено",
    anything else kept as written — "предоставлено" is already an answer
    on its own).
    """
    if volume is None or isinstance(volume, bool):
        return None
    if isinstance(volume, (int, float)):
        return "Включено"
    text = _clean_text(volume)
    if text is None:
        return None
    normalized = text.lower()
    if normalized.startswith(("не включ", "нет")):
        return "Не включено"
    if normalized.startswith(("включ", "да")):
        return "Включено"
    return text


_VAT_IN_LABEL_RE = re.compile(r"ндс\D{0,4}(\d+(?:[.,]\d+)?)\s*%", re.IGNORECASE)


def _vat_from_итого_row(cost_table):
    """The rate named in the block's own «Итого ... с НДС N%» row label —
    the only place a VAT rate is stated per block. Same row-selection as
    ``_primary_version_total`` (the last «Итого» row, if there's more than
    one), since it's the label of that same row being read here, just its
    text rather than its value.
    """
    label = None
    for row in cost_table["rows"]:
        if "итого" in row["label"].lower():
            label = row["label"]
    if label is None:
        return None
    match = _VAT_IN_LABEL_RE.search(label)
    return f"{match.group(1).replace(',', '.')}%" if match else None


def _row_by_number(cost_table, number):
    for row in cost_table["rows"]:
        if row["number"] == number:
            return row
    return None


def _contract_fields_from_cost_table(cost_table):
    smr_row = _row_by_number(cost_table, SMR_TERM_ROW_NUMBER)
    advance_row = _row_by_number(cost_table, ADVANCE_PAYMENT_ROW_NUMBER)
    bond_row = _row_by_number(cost_table, PERFORMANCE_BOND_ROW_NUMBER)
    advance_volume = advance_row["values"].get(VOLUME_COLUMN_KEY) if advance_row else None
    return {
        "smr_term": _smr_term_months(smr_row["values"].get(VOLUME_COLUMN_KEY)) if smr_row else None,
        "advance_payment": _advance_payment_value(advance_volume),
        "performance_bond_pct": (
            _volume_percent(bond_row["values"].get(VOLUME_COLUMN_KEY)) if bond_row else None
        ),
        "bank_guarantee": _bank_guarantee_status(advance_volume),
        "vat": _vat_from_итого_row(cost_table),
    }


def _parse_project_block(grid, start, end, cover=None, name_row=PROJECT_NAME_ROW):
    raw_name = _cell(grid, name_row, start)
    lines = [line.strip() for line in str(raw_name).splitlines() if line.strip()]
    passport = _parse_passport(grid, start)
    cost_table = _parse_cost_table(grid, start, end)
    passport["contract_price_rub"] = _primary_version_total(cost_table)
    passport.update(_contract_fields_from_cost_table(cost_table))
    block = {
        "raw_name": " / ".join(lines) if lines else str(raw_name).strip(),
        "name_candidates": lines or [str(raw_name).strip()],
        "passport": passport,
        "cost_table": cost_table,
        "cover": cover,
    }
    problem = _misplaced_header_problem(grid, start, end)
    if problem is not None:
        block["problem"] = problem
    return block


def _covers_by_start(ws, starts):
    """``{start_column: {"data": bytes, "ext": str}}`` for every project
    block that has a photo anchored at or one column before its own start —
    reading images at all requires the workbook loaded normally, not
    ``read_only``, which is why ``parse_workbook`` no longer uses that mode.
    """
    by_column = {}
    for image in getattr(ws, "_images", []):
        anchor_from = getattr(image.anchor, "_from", None)
        if anchor_from is None:
            continue
        by_column.setdefault(anchor_from.col, []).append(image)

    covers = {}
    for start in starts:
        image = None
        # Verified against the real workbook: an anchor's own column number
        # lands on ``start`` exactly about half the time and ``start - 1``
        # the other half, depending on which side of a cell boundary the
        # image's pixel offset rounds to — never anywhere else.
        for anchor_col in (start, start - 1):
            candidates = by_column.get(anchor_col)
            if candidates:
                image = candidates[0]
                break
        if image is None:
            continue
        ext = _COVER_FORMAT_EXTENSIONS.get(image.format)
        if ext is None:
            continue
        covers[start] = {"data": image._data(), "ext": ext}
    return covers


def _find_sheet_name(wb):
    """The one sheet whose name starts with ``SHEET_NAME_PREFIX``, or None.

    Takes the first match in workbook order — a real file has exactly one
    ("Проекты_НДС 20%", "Проекты_НДС 22%", ...) alongside sheets of
    unrelated data (a sales summary, a raw GP export) that don't share the
    prefix at all.
    """
    for name in wb.sheetnames:
        if name.startswith(SHEET_NAME_PREFIX):
            return name
    return None


def _detect_row_offset(grid):
    """How many rows later than every ``ROW_*``/``*_ROW`` constant above
    assumes the sheet's shared rows actually start — 0 for a workbook laid
    out exactly like the one those constants were read off, negative if a
    newer export has since dropped a row somewhere above them (the first
    22%-VAT workbook received this way had its header at row 23, not the
    row 24 every constant above assumes — one row lost somewhere in 1-22,
    everything below shifted up with it).

    Found by searching ``NUMBER_COLUMN`` for the header row's own "№"
    marker — the one label that hasn't changed between the two layouts
    seen so far even though its neighbour has (``LABEL_COLUMN`` on that
    same row went from "Стоимость по видам работ/расход:" to "Наименование
    разделов"): whatever that row's exact wording, "№" heads its number
    column in both.
    """
    col = NUMBER_COLUMN - 1
    for row_idx, line in enumerate(grid, start=1):
        if col < len(line) and str(line[col] or "").strip() == "№":
            return row_idx - ROW_VERSION_HEADER
    return 0


def _detect_name_row(grid):
    """The row the project names are on, in ``grid`` as already reindexed
    by ``_apply_row_offset`` — the one ``NUMBER_COLUMN`` labels «Проекты»,
    or ``PROJECT_NAME_ROW`` where nothing is labelled so.

    The names don't always move with the rows under them. The first
    22%-VAT workbook had lost a row above the names, so they shifted up
    together with everything else; the one of 11.11 lost the empty row
    right *below* them instead — same header at row 23, names still at
    row 4 — and, read one row too high, came back as a sheet with no
    projects in it at all.
    """
    col = NUMBER_COLUMN - 1
    for row_idx, line in enumerate(grid[:ROW_VERSION_HEADER], start=1):
        if col < len(line) and str(line[col] or "").strip().lower() == NAME_ROW_MARKER:
            return row_idx
    return PROJECT_NAME_ROW


def _apply_row_offset(grid, offset):
    """``grid``, reindexed so every fixed ``ROW_*`` constant keeps pointing
    at the right sheet row despite ``offset`` (see ``_detect_row_offset``).
    A no-op for the layout those constants already assume.
    """
    if offset > 0:
        return grid[offset:]
    if offset < 0:
        return [()] * (-offset) + grid
    return grid


def parse_workbook(file) -> list:
    """Every project block on the portfolio sheet, in sheet order.

    ``file`` is anything ``openpyxl.load_workbook`` accepts (a path or a
    file-like object such as an uploaded file's stream). Raises
    ``MasterImportError`` if the file can't be opened as an .xlsx or lacks
    the expected sheet — never for a row or column this parser doesn't
    recognise, which it simply skips.
    """
    try:
        wb = openpyxl.load_workbook(file, data_only=True)
    except (InvalidFileException, BadZipFile, KeyError, OSError) as e:
        raise MasterImportError(f"Не удалось открыть файл как .xlsx: {e}") from e
    sheet_name = _find_sheet_name(wb)
    if sheet_name is None:
        raise MasterImportError(f"В файле нет листа, начинающегося с «{SHEET_NAME_PREFIX}»")
    ws = wb[sheet_name]
    max_column = ws.max_column
    grid = list(ws.iter_rows(
        min_row=1, max_row=ws.max_row, max_col=max_column, values_only=True,
    ))
    offset = _detect_row_offset(grid)
    grid = _apply_row_offset(grid, offset)

    name_row = _detect_name_row(grid)
    starts = [
        col for col in range(FIRST_PROJECT_COLUMN, max_column + 1)
        if _cell(grid, name_row, col) not in (None, "")
    ]
    covers = _covers_by_start(ws, starts)

    def end_of(start):
        later = [col for col in starts if col > start]
        return later[0] if later else max_column + 1

    # Объекты, записанные одним блоком на несколько (см. ``_parse_group``).
    spread = _merged_header(ws, starts, offset, name_row)
    split = {}
    for members in _shared_groups(starts, spread):
        group_blocks = _parse_group(grid, members, end_of(members[-1]), spread, covers, name_row)
        if group_blocks is not None:
            split.update(zip(members, group_blocks))

    blocks = []
    for start in starts:
        if start in split:
            blocks.append(split[start])
        else:
            blocks.append(_parse_project_block(grid, start, end_of(start), covers.get(start), name_row))
    return blocks


# --- Несколько объектов одним блоком -----------------------------------------
#
# Ликино (МЫ.С) в файле 22 % записано так: у каждой очереди свои колонки
# шапки — название, класс, подземная и надземная площадь, — а год, подрядчик
# и общая площадь стоят одной объединённой ячейкой на все очереди. Таблица
# стоимости под ними одна, и в ней у каждой очереди свой столбец «ДГП
# <очередь>» («ДГП Таунхаусы», «ДГП КД 8,9,10»...). Прочитанная по обычным
# правилам, такая группа превращалась в чепуху: первая очередь получала всю
# общую площадь и «Протокол ОУ» всей группы, следующие — чужие столбцы.
#
# Группа узнаётся по объединённой ячейке шапки, накрывающей начала
# нескольких объектов, и разбирается на объекты, только если у каждого есть
# свой столбец «ДГП ...»: иначе делить стоимость не по чему, и группа
# читается как раньше.

# «ДГП Таунхаусы» — столбец ДГП одного объекта группы (не «ДГП» всей группы,
# не «ДГП+ДС+...» и не «ДГП* В процессе заключения»).
_OWN_DGP_RE = re.compile(r"^ДГП\s+(.+)$")
# Насколько общая площадь группы может разойтись с суммой площадей её
# объектов, чтобы считаться той же суммой, м².
AREA_SUM_TOLERANCE = 1.0


def _merged_header(ws, starts, offset, name_row):
    """Объединённые ячейки шапки, накрывающие начала нескольких объектов:
    ``{(строка, start): (значение, (start, ...))}`` — для каждого накрытого
    объекта, строка в нумерации ``grid`` (см. ``_apply_row_offset``)."""
    spread = {}
    for rng in ws.merged_cells.ranges:
        row = rng.min_row - offset
        if not name_row < row <= ROW_TOTAL_AREA:
            continue
        inside = tuple(start for start in starts if rng.min_col <= start <= rng.max_col)
        if len(inside) < 2:
            continue
        value = ws.cell(rng.min_row, rng.min_col).value
        for start in inside:
            spread[(row, start)] = (value, inside)
    return spread


def _shared_groups(starts, spread):
    """Группы объектов, связанных общими ячейками шапки, — списки start'ов
    по порядку листа."""
    group_of = {}
    for _value, inside in spread.values():
        members = set(inside)
        for start in inside:
            members |= group_of.get(start, set())
        for start in members:
            group_of[start] = members
    groups = []
    for start in starts:
        members = group_of.get(start)
        if members and min(members) == start:
            groups.append(sorted(members))
    return groups


def _own_dgp_keys(columns, names_by_start):
    """``{start: ключ своего столбца «ДГП ...»}`` — по тому, какая строка
    названия объекта содержит то, что стоит после «ДГП». None, если хоть у
    одного объекта такого столбца нет или он не единственный."""
    suffixes = {}
    for key in columns:
        match = _OWN_DGP_RE.match(key)
        if match:
            suffixes[key] = _match_key(match.group(1))
    own = {}
    for start, lines in names_by_start.items():
        line_keys = [_match_key(line) for line in lines]
        found = [key for key, suffix in suffixes.items()
                 if suffix and any(suffix in line for line in line_keys)]
        if len(found) != 1:
            return None
        own[start] = found[0]
    if len(set(own.values())) != len(own):
        return None
    return own


def _number(value):
    return value if _is_number(value) else None


def _overall_share(shared, own_key, own_keys):
    """Доля объекта в ДГП группы — по последней строке «Итого», а без неё
    по сумме строк."""
    total_row = None
    for row in shared["rows"]:
        if "итого" in row["label"].lower():
            total_row = row
    rows = [total_row] if total_row else [
        row for row in shared["rows"] if not estimate_sections.is_total_marker(row["label"])
    ]
    own = sum(_number(row["values"].get(own_key)) or 0.0 for row in rows)
    whole = sum(_number(row["values"].get(key)) or 0.0 for row in rows for key in own_keys)
    return own / whole if whole else 1.0 / len(own_keys)


def _row_share(values, own_key, own_keys, overall):
    whole = sum(_number(values.get(key)) or 0.0 for key in own_keys)
    if whole:
        return (_number(values.get(own_key)) or 0.0) / whole
    return overall


def _scaled(value, share):
    if not _is_number(value):
        return value
    return value * share if share else None


def _member_cost_table(shared, own_key, own_keys):
    """Таблица стоимости одного объекта группы: его собственный столбец
    «ДГП ...» становится его «ДГП»; «ДС», «Предполагаемое ДС» и прочие
    столбцы всей группы делятся построчно в той же доле, в какой объект
    стоит в ДГП этой строки; так же — объём работ. «Протокол ОУ» и «ДГП»
    всей группы объекту не достаются: у него есть свой ДГП."""
    excluded = set(own_keys) | {PRIMARY_VERSION_LABEL, ESTIMATE_COST_COLUMN_KEY, VOLUME_COLUMN_KEY}
    split = [key for key in _version_columns(shared) if key not in excluded]
    own_sqm = f"{own_key}, руб/м²"
    has_volume = VOLUME_COLUMN_KEY in shared["columns"]
    overall = _overall_share(shared, own_key, own_keys)
    rows = []
    for row in shared["rows"]:
        values = row["values"]
        share = _row_share(values, own_key, own_keys, overall)
        is_work = (
            not estimate_sections.is_total_marker(row["label"])
            and estimate_sections.classify(row["label"]) is not None
        )
        new = {}
        if has_volume:
            volume = values.get(VOLUME_COLUMN_KEY)
            # Объём работы — её доля, как и деньги; текст («24 мес»,
            # «предоставлено») и проценты строк гарантий — как есть.
            new[VOLUME_COLUMN_KEY] = _scaled(volume, share) if is_work else volume
        new[ESTIMATE_COST_COLUMN_KEY] = values.get(own_key)
        new[f"{ESTIMATE_COST_COLUMN_KEY}, руб/м²"] = values.get(own_sqm)
        for key in split:
            new[key] = _scaled(values.get(key), share)
        rows.append({"number": row["number"], "label": row["label"], "values": new})
    columns = ([VOLUME_COLUMN_KEY] if has_volume else []) + [
        ESTIMATE_COST_COLUMN_KEY, f"{ESTIMATE_COST_COLUMN_KEY}, руб/м²",
    ] + split
    return {"primary_version": PRIMARY_VERSION_LABEL, "columns": columns, "rows": rows}


def _name_lines(raw_name):
    lines = [line.strip() for line in str(raw_name).splitlines() if line.strip()]
    return lines or [str(raw_name).strip()]


def _parse_group(grid, members, end, spread, covers, name_row):
    """Объекты группы по отдельности, или None, если делить её не по чему
    (тогда она читается по обычным правилам)."""
    shared = _parse_cost_table(grid, members[0], end)
    names = {start: _name_lines(_cell(grid, name_row, start)) for start in members}
    own = _own_dgp_keys(_version_columns(shared), names)
    if own is None:
        return None
    problem = _misplaced_header_problem(grid, members[0], end)
    own_keys = list(own.values())
    blocks = []
    for start in members:
        passport = _parse_passport(grid, start)
        # Общие для группы год, класс и подрядчик — каждому объекту.
        for row, field, read in (
            (ROW_YEAR_SIGNED, "year_signed", extract_year),
            (ROW_BUILDING_CLASS, "building_class", normalize_building_class),
            (ROW_GENERAL_CONTRACTOR, "general_contractor", _clean_text),
        ):
            if (row, start) in spread:
                passport[field] = read(spread[(row, start)][0])
        # Площадь частей, объединённая на всю группу, — ничья в отдельности.
        for row, field in ((ROW_UNDERGROUND_AREA, "underground_area_sqm"),
                           (ROW_ABOVEGROUND_AREA, "aboveground_area_sqm")):
            if (row, start) in spread:
                passport[field] = None
        # Общая площадь, объединённая на группу, — своя у каждого: подземная
        # плюс надземная, если их сумма по группе сходится с общей.
        if (ROW_TOTAL_AREA, start) in spread:
            value, inside = spread[(ROW_TOTAL_AREA, start)]
            parts = {}
            for member in inside:
                under = _cell(grid, ROW_UNDERGROUND_AREA, member)
                above = _cell(grid, ROW_ABOVEGROUND_AREA, member)
                if (ROW_UNDERGROUND_AREA, member) in spread or (ROW_ABOVEGROUND_AREA, member) in spread:
                    under = above = None
                if _is_number(under) and _is_number(above):
                    parts[member] = under + above
            agrees = (
                _is_number(value) and len(parts) == len(inside)
                and abs(sum(parts.values()) - value) <= AREA_SUM_TOLERANCE
            )
            passport["total_area_sqm"] = parts[start] if agrees else None
        cost_table = _member_cost_table(shared, own[start], own_keys)
        passport["contract_price_rub"] = _primary_version_total(cost_table)
        passport.update(_contract_fields_from_cost_table(cost_table))
        lines = names[start]
        block = {
            "raw_name": " / ".join(lines),
            "name_candidates": lines,
            "passport": passport,
            "cost_table": cost_table,
            "cover": covers.get(start),
        }
        if problem is not None:
            block["problem"] = problem
        blocks.append(block)
    return blocks


# A project-type word the sheet sometimes puts on one side of the name and
# an existing project's own title may put on the other (or drop entirely) —
# stripped before comparing so it doesn't count as a mismatch.
_PROJECT_TYPE_PREFIX_RE = re.compile(r"^(жк|бц|мфк|тц|трц)\s+", re.IGNORECASE)
_NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)


def _match_key(name):
    text = _PROJECT_TYPE_PREFIX_RE.sub("", name.strip().lower())
    return _NON_WORD_RE.sub("", text)


def _full_key(name_candidates):
    return _match_key(" ".join(c for c in name_candidates if c))


def _line_keys(name_candidates):
    return {key for key in (_match_key(c) for c in name_candidates if c) if key}


def _slug_named(key, project_names):
    for slug, existing_name in project_names.items():
        if existing_name and _match_key(existing_name) == key:
            return slug
    return None


def match_existing_slug(name_candidates, project_names, shared_line_keys=frozenset(),
                        whole_name_only=False):
    """The slug in ``project_names`` (``{slug: project_name}``) that
    ``name_candidates`` refers to, or None if it names a project that
    doesn't exist yet.

    Only an equal normalised name counts — first the block's whole name
    (all its lines together), then any single line of it on its own,
    since the workbook splits a name across two lines in no consistent
    order and a project may have been created under just one of them.
    Containment of one name in the other used to count too, and on the
    real portfolio sheet it silently wrote one object's figures into
    another: «City Bay 3 ... Школа» contains «City bay 3», «ЖК JOIS 1 /
    Силикатный» and «БЦ JOIS / Силикатный» both contain «Силикатный»,
    «МЫ.С» is in every Ликино stage's name. A missed match only costs a
    duplicate project to clean up by hand; a wrong one overwrites a real
    project's data, so the strict rule is the right failure mode.

    ``shared_line_keys`` are lines that more than one block of the same
    workbook carries (a district, a brand) — they name no single project,
    so they never match on their own. ``whole_name_only`` skips the
    single-line step altogether; see ``apply_import`` for why.
    """
    slug = _slug_named(_full_key(name_candidates), project_names)
    if slug is not None or whole_name_only:
        return slug
    for key in sorted(_line_keys(name_candidates) - set(shared_line_keys)):
        slug = _slug_named(key, project_names)
        if slug is not None:
            return slug
    return None


def _plan_matches(parsed_projects, project_names):
    """For each parsed block, in order, the existing slug it updates or
    None to create a new one — every whole-name match settled first,
    across the whole workbook, before any single-line match is tried, so
    a looser match from an earlier block can never take the project a
    later block is named exactly like. Each slug is claimed at most once.
    """
    line_counts = {}
    for parsed in parsed_projects:
        for key in _line_keys(parsed["name_candidates"]):
            line_counts[key] = line_counts.get(key, 0) + 1
    shared = {key for key, count in line_counts.items() if count > 1}

    pool = dict(project_names)
    plan = [None] * len(parsed_projects)
    for whole_name_only in (True, False):
        for i, parsed in enumerate(parsed_projects):
            if plan[i] is not None:
                continue
            slug = match_existing_slug(
                parsed["name_candidates"], pool, shared, whole_name_only=whole_name_only,
            )
            if slug is not None:
                plan[i] = slug
                del pool[slug]
    return plan


def apply_import(root, parsed_projects) -> list:
    """Create or update a project for each entry ``parse_workbook``
    returned, matching by name against whatever is already in ``root``.

    Passport fields found in the workbook overwrite whatever was there
    before without checking who set it last — the user chose this
    deliberately, to keep the import simple, over protecting hand-verified
    fields the way a document re-upload does. ``address`` is never among
    the fields this import writes, since the workbook has none: an
    existing project's address is therefore never touched by it.
    ``contract_price_rub`` ("Цена работ") and the five «Паспорт договора»
    fields in ``CONTRACT_FIELDS_FILLED_ONLY_IF_EMPTY`` are the ones read out
    of the cost table rather than the fixed passport rows — see
    ``_primary_version_total`` and ``_contract_fields_from_cost_table``. The
    full cost-by-work-type table besides those numbers lands in its own file
    (``storage.master_import_path``), not mixed into ``passport.json`` or
    any real uploaded smeta. A cover photo, if the workbook had one for that
    project, replaces whatever cover the project already had — the same
    overwrite-outright choice as for the passport fields.

    The five «Паспорт договора» fields are the one exception to the
    overwrite-outright rule: they're filled only where the project doesn't
    already have a value, never overwriting one. Unlike the passport fields
    above, an existing value there most likely came from the project's own
    signed contract-terms protocol — a single, authoritative document this
    portfolio-wide summary sheet shouldn't second-guess.

    A block the parser flagged (``"problem"`` — see
    ``_misplaced_header_problem``) writes nothing at all: its figures
    aren't where they're read from, and the project it names keeps
    whatever it had.

    Returns one report entry per block: ``{"name", "slug", "action"}``,
    ``action`` being ``"created"``, ``"updated"``, or ``"skipped"`` — the
    last with ``slug`` None and the reason under ``"problem"``.
    """
    # Matched against a snapshot of projects that existed *before* this run,
    # all at once before anything is written (see ``_plan_matches``) — so
    # neither a project this run creates nor the order blocks come in can
    # decide which existing project another block lands in.
    existing_names = {
        slug: passport_module.load_passport(storage.passport_path(root, slug)).get("project_name")
        for slug in storage.list_project_slugs(root)
    }
    plan = _plan_matches(parsed_projects, existing_names)
    report = []
    for parsed, slug in zip(parsed_projects, plan):
        if parsed.get("problem"):
            report.append({
                "name": parsed["raw_name"], "slug": None, "action": "skipped",
                "problem": parsed["problem"],
            })
            continue
        if slug is None:
            name = parsed["raw_name"]
            slug = storage.create_project(root, name)
            passport_data = passport_module.build_passport(name)
            action = "created"
        else:
            passport_data = passport_module.load_passport(storage.passport_path(root, slug))
            action = "updated"
        for field, value in parsed["passport"].items():
            if value is None:
                continue
            if field in CONTRACT_FIELDS_FILLED_ONLY_IF_EMPTY and passport_data.get(field) is not None:
                continue
            passport_data[field] = value
        passport_module.save_passport(passport_data, storage.passport_path(root, slug))
        storage.master_import_path(root, slug).write_text(
            json.dumps(parsed["cost_table"], ensure_ascii=False, indent=2), encoding="utf-8",
        )
        cover = parsed.get("cover")
        if cover is not None:
            storage.save_cover_bytes(root, slug, cover["data"], cover["ext"])
        report.append({"name": passport_data.get("project_name") or slug, "slug": slug, "action": action})
    return report


# --- Reading the saved cost table back, as a fallback source for the
# project's смета/удорожание/coefficients -----------------------------------
#
# Everything below reads ``storage.master_import_path`` (written above by
# ``apply_import``) back into the same shapes the real per-project files
# would produce — ``estimate_sections.Section``, ``cost_increase.AmountLine``,
# ``predicted_increase.Line`` — so the callers in routes.py/excel_report.py
# can drop them in as one more source to try, behind the project's own real
# smeta/удорожание/prediction files and any hand-typed values, exactly the
# way ``CONTRACT_FIELDS_FILLED_ONLY_IF_EMPTY`` already defers to whatever's
# there first. Nothing here is ever the *only* source for anything; it only
# fires where the project has nothing more specific of its own.

# The version column the «смета» and «Итого ДС»/«Предполагаемое ДС» figures
# come from — not the primary version used for «Цена работ»: ДГП is what the
# user asked for here specifically, since it is the amount actually built
# into the current contract, where «Протокол ОУ» is the original one.
ESTIMATE_COST_COLUMN_KEY = "ДГП"
COST_INCREASE_COLUMN_KEY = "ИТОГО ДС"
SIGNED_TOTAL_COLUMN_KEY = "ДС"
PREDICTED_INCREASE_COLUMN_KEY = "Предполагаемое ДС"


def load_cost_table(root, slug):
    """The project's cost-by-work-type table as last imported, or None if
    it was never imported or the file can't be read. Never raises: this
    file is written only by ``apply_import`` itself, so a read failure
    means something odd happened to it after the fact, not a bad upload to
    explain to anyone.
    """
    path = storage.master_import_path(root, slug)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def own_file_is_current(root, slug, path, read_from_import):
    """Whether the project's own uploaded file at ``path`` (смета,
    удорожание, прогноз) is the one to read — rather than the same kind of
    figures from the portfolio import.

    Whichever was uploaded last wins. The import used to be only a
    fallback for a project with no file of its own, so an own file kept
    winning however stale it was: «Форум»'s смета and удорожание from
    16.09 went on showing on the сводка по удорожанию after the portfolio
    file was re-imported on 20.10 with different figures. Now a newer
    import takes over — but only where it actually has figures of that
    kind (``read_from_import(cost_table)`` returns something), since an
    import with no удорожание column says nothing against an удорожание
    file.
    """
    if not path.exists():
        return False
    try:
        imported_at = storage.master_import_path(root, slug).stat().st_mtime_ns
        uploaded_at = path.stat().st_mtime_ns
    except OSError:
        return True
    if uploaded_at >= imported_at:
        return True
    cost_table = load_cost_table(root, slug)
    return cost_table is None or not read_from_import(cost_table)


def _row_amount(row, column_key):
    value = row["values"].get(column_key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def estimate_column_key(cost_table):
    """The column the «смета» figures come from — «ДГП» if the block has
    one anywhere, else «Протокол ОУ».

    Decided once for the whole block, never row by row. A block still
    waiting on its amendment has no «ДГП» at all, and without the fallback
    the whole project showed no смета on the сводка по удорожанию despite
    «Протокол ОУ» sitting right there. But in a block that does have
    «ДГП», an empty «ДГП» cell means that work was dropped from the
    contract, not that its figure is missing: «Рублевская» priced
    «Металлические конструкции» (350 млн) and «Благоустройство» only in
    «Протокол ОУ», and borrowing those per row put the смета 900 млн above
    the sheet's own «ДГП» total.
    """
    for row in cost_table["rows"]:
        if estimate_sections.is_total_marker(row["label"]):
            continue
        if _row_amount(row, ESTIMATE_COST_COLUMN_KEY):
            return ESTIMATE_COST_COLUMN_KEY
    return PRIMARY_VERSION_LABEL


def estimate_row_amount(row, column_key):
    """The row's own «смета» figure from ``column_key`` — see
    ``estimate_column_key`` for which column that is.

    The general contract alone. What the block prices under other
    contracts is read apart from it, by
    ``other_contracts_lines_from_cost_table``: for a week those were added
    in here, and «Рублевская» then compared at three times its own
    contract per square metre against every other object.
    """
    return _row_amount(row, column_key)


# «Прочие прямые договора», «Прочие договора» (and the sheet's own typo,
# «Прочиее договора»), «Прямые договора СМР» — the header changes from one
# workbook to the next and between blocks of the same one.
_OTHER_CONTRACTS_RE = re.compile(
    r"^(прочи\w*(\s+прямые)?|прямые)\s+договора(\s|$)", re.IGNORECASE,
)


def _other_contracts_column_keys(cost_table):
    """The block's columns pricing work contracted past the general
    contractor — «Рублевская» builds 7.5 млрд of its 12.9 that way, both
    schools carry such a column too. Not «ДС прочие договора» or
    «Предполагаемое ДС по Прочим Договорам» next to it: those are these
    contracts' amendments, which the sheet already counts in the block's
    signed and predicted totals.
    """
    return [key for key in _version_columns(cost_table) if _OTHER_CONTRACTS_RE.match(key)]


def other_contracts_title(cost_table):
    """What the block itself calls its other contracts, for the heading
    over them — or None if it has none."""
    keys = _other_contracts_column_keys(cost_table)
    return keys[0] if keys else None


def other_contracts_lines_from_cost_table(cost_table):
    """``[predicted_increase.Line, ...]`` — one per kind of work priced
    under other contracts, ``[]`` for a block with no such column.

    The same kind-of-work-and-amount shape as the predicted increase, so
    ``predicted_increase.build_report`` adds these up by kind of work the
    same way. The sheet's own total is «ДГП» plus this, plus the signed
    and the predicted increase.
    """
    return _amount_lines_from_cost_table(
        cost_table, _other_contracts_column_keys(cost_table), predicted_increase.Line,
    )


def estimate_sections_from_cost_table(cost_table):
    """``[estimate_sections.Section, ...]`` from the table's own «ДГП»
    column (or «Протокол ОУ» for a block with no «ДГП» at all — see
    ``estimate_column_key``), one per row — classified into a вид работ by
    ``estimate_sections.classify`` exactly the way a real смета's row names
    are, so a row this doesn't recognise (the bank-guarantee lines, the
    «Итого» row itself) is simply left out, the same as an unclassified
    смета row would be.

    The «Итого» rows are excluded explicitly, before ``classify`` ever sees
    them — not left to it returning ``None`` on its own. One workbook's
    closing line, «Итого СМР, в тч Отделка и Нулевой цикл...», contains
    «нулевой цикл» — one of ``shell_core``'s own match words — so without
    this check it read as that section, and the whole project's total got
    counted a second time as if it were «SHELL & CORE»'s own cost. Same
    failure mode ``read_sections`` already guards against in a real смета
    (see its own use of ``is_total_marker``), just reached from a different
    row shape.
    """
    column_key = estimate_column_key(cost_table)
    sections = []
    for row in cost_table["rows"]:
        if estimate_sections.is_total_marker(row["label"]):
            continue
        key = estimate_sections.classify(row["label"])
        if key is None:
            continue
        amount = estimate_row_amount(row, column_key)
        if amount is None:
            continue
        sections.append(estimate_sections.Section(
            key=key, name=row["label"], amount=Decimal(str(amount)),
        ))
    return sections


def _volume_for_category(cost_table, category_key, label_hint):
    """The «Объем» cell of the one row that's both ``category_key`` and
    whose own label contains ``label_hint`` — a category can cover more
    than one row (``concrete`` also covers «Металлические конструкции»,
    which has no concrete volume of its own), so the category alone isn't a
    specific enough match.
    """
    for row in cost_table["rows"]:
        if estimate_sections.is_total_marker(row["label"]):
            continue
        if estimate_sections.classify(row["label"]) != category_key:
            continue
        if label_hint not in row["label"].lower():
            continue
        return _row_amount(row, VOLUME_COLUMN_KEY)
    return None


def concrete_volume_from_cost_table(cost_table):
    """Объём монолита, м³ — the «Ж/Б конструкции» row's own «Объем» cell."""
    return _volume_for_category(cost_table, "concrete", "ж/б")


def facade_area_from_cost_table(cost_table):
    """Площадь фасада, м² — the «Фасад» row's own «Объем» cell."""
    return _volume_for_category(cost_table, "facade", "фасад")


_LEADING_FIGURE_RE = re.compile(r"\d+(?:[.,]\d+)?")


def quantities_from_cost_table(cost_table):
    """``{вид работ: объём}`` — колонка «Объем» по строке каждого вида работ:
    то, на что делится стоимость вида работ, чтобы получить цену за единицу.

    Бетон — строка «Ж/Б конструкции», без металлоконструкций (у них тонны,
    а не м³). Подготовительные работы — срок: число месяцев из текста вроде
    «33 мес в тч ЗОС». У остальных — первая строка вида работ с числом;
    текст («да», «Исключено…») объёмом не считается.
    """
    quantities = {}
    for row in cost_table.get("rows", []):
        label = row.get("label") or ""
        if estimate_sections.is_total_marker(label):
            continue
        key = estimate_sections.classify(label)
        if key is None or key in quantities:
            continue
        if key == "concrete" and "ж/б" not in label.lower():
            continue
        value = row.get("values", {}).get(VOLUME_COLUMN_KEY)
        if key == "preparation" and isinstance(value, str):
            match = _LEADING_FIGURE_RE.search(value)
            value = float(match.group().replace(",", ".")) if match else None
        amount = _row_amount({"values": {VOLUME_COLUMN_KEY: value}}, VOLUME_COLUMN_KEY)
        if amount:
            quantities[key] = float(amount)
    return quantities


def _version_columns(cost_table):
    """The block's own version columns, without the «..., руб/м²» ones
    that only repeat a version per square meter."""
    return [
        key for key in cost_table.get("columns", [])
        if not key.endswith(", руб/м²")
    ]


def _cost_increase_column_keys(cost_table):
    """«ИТОГО ДС» where the block has it (or its one column headed
    «ИТОГО ДС ...»); failing that the column headed just «ДС»; failing
    that every «ДС ...» column it does have, added up.

    «Nicole 2» carries its one amendment in a column headed just «ДС»,
    with no «ИТОГО ДС» after it, and read as «ИТОГО ДС» only it showed no
    удорожание at all. The 22%-VAT workbook then made the plain «ДС» the
    signed total of every block, and in «CITY BAY 6» followed it with
    «ДС1» and «ДС Пересчет ...» — the amendments still being agreed, which
    the sheet adds up into «Предполагаемое ДС». Summing every «ДС ...»
    column there counted that 1.9 млрд twice, once as signed and once as
    predicted, 1.9 млрд over the sheet's own total.
    """
    columns = _version_columns(cost_table)
    if COST_INCREASE_COLUMN_KEY in columns:
        return [COST_INCREASE_COLUMN_KEY]
    # «City Bay 3 ... Школа»: «ИТОГО ДС ДГП+ДС прочие договора» — the one
    # total, under a longer header. Several such («Фили Сити 2» has one per
    # contractor) say nothing about which is the block's own.
    prefix = COST_INCREASE_COLUMN_KEY.lower()
    totals = [key for key in columns if key.lower().startswith(prefix)]
    if len(totals) == 1:
        return totals
    if SIGNED_TOTAL_COLUMN_KEY in columns:
        return [SIGNED_TOTAL_COLUMN_KEY]
    return [key for key in columns if key.upper().startswith("ДС")]


def _predicted_increase_column_keys(cost_table):
    """«Предполагаемое ДС» where the block has a column headed exactly
    that — «ВЕРЕЙСКАЯ UB9» also has «Предполагаемое ДС от команды
    проекта», which the sheet's own totals don't use. Otherwise the one
    column whose header starts that way («Рублевская»: «Предполагаемое ДС
    ДС16 на согласовании»); none if there are several, since then there's
    no telling which one is meant.
    """
    columns = _version_columns(cost_table)
    if PREDICTED_INCREASE_COLUMN_KEY in columns:
        return [PREDICTED_INCREASE_COLUMN_KEY]
    prefix = PREDICTED_INCREASE_COLUMN_KEY.lower()
    matching = [key for key in columns if key.lower().startswith(prefix)]
    return matching if len(matching) == 1 else []


def _amount_lines_from_cost_table(cost_table, column_keys, line_cls):
    """One line per classified row: the sum of its ``column_keys`` cells
    that hold a number, no line where none does. See
    ``estimate_sections_from_cost_table`` for why «Итого» rows are
    excluded before ``classify`` runs, not left to it alone."""
    lines = []
    for row in cost_table["rows"]:
        if estimate_sections.is_total_marker(row["label"]):
            continue
        key = estimate_sections.classify(row["label"])
        if key is None:
            continue
        amounts = [_row_amount(row, column_key) for column_key in column_keys]
        amounts = [Decimal(str(a)) for a in amounts if a is not None]
        if not amounts:
            continue
        lines.append(line_cls(row["label"], sum(amounts)))
    return lines


def cost_increase_lines_from_cost_table(cost_table):
    """``[cost_increase.AmountLine, ...]`` from the «ИТОГО ДС» column (see
    ``_cost_increase_column_keys``) — the same shape
    ``cost_increase.build_report`` already accepts for a real «Итого
    ДС»-style удорожание file."""
    return _amount_lines_from_cost_table(
        cost_table, _cost_increase_column_keys(cost_table), cost_increase.AmountLine,
    )


def predicted_increase_lines_from_cost_table(cost_table):
    """``[predicted_increase.Line, ...]`` from the «Предполагаемое ДС»
    column (see ``_predicted_increase_column_keys``) — the same shape
    ``predicted_increase.build_report`` already accepts for a real
    прогнозируемое удорожание file."""
    return _amount_lines_from_cost_table(
        cost_table, _predicted_increase_column_keys(cost_table), predicted_increase.Line,
    )
