import io
from datetime import datetime
from decimal import Decimal

import pytest
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.utils import get_column_letter
from PIL import Image as PILImage

from app import cost_increase, master_import, predicted_increase, storage
from app import passport as passport_module


def _png_bytes(color="red"):
    buf = io.BytesIO()
    PILImage.new("RGB", (4, 4), color).save(buf, format="PNG")
    return buf.getvalue()


def _portfolio_workbook(shared_rows, blocks):
    """A workbook shaped like the real portfolio file.

    ``shared_rows`` is ``[(row, number, label), ...]`` for the "№" / work
    type columns — written once, since every project block reads the same
    physical cells for its row labels (only the cost columns differ).

    Each entry in ``blocks`` is ``(name, passport_row_values, cost_headers,
    cost_values)``:
    - ``passport_row_values`` maps row number -> value (year/class/GC/areas)
    - ``cost_headers`` is the list of row-24 header strings for this block
    - ``cost_values`` maps row -> list of values, aligned 1:1 with
      ``cost_headers``
    """
    wb = Workbook()
    ws = wb.active
    ws.title = master_import.SHEET_NAME

    for row, number, label in shared_rows:
        ws.cell(row=row, column=master_import.NUMBER_COLUMN, value=number)
        ws.cell(row=row, column=master_import.LABEL_COLUMN, value=label)

    # Real project blocks start two columns past the shared label column
    # (column 4 sits empty in between) — not at FIRST_PROJECT_COLUMN itself,
    # which only marks where the *search* for block starts begins.
    col = master_import.LABEL_COLUMN + 2
    for name, passport_rows, cost_headers, cost_values in blocks:
        ws.cell(row=master_import.PROJECT_NAME_ROW, column=col, value=name)
        for row, value in passport_rows.items():
            ws.cell(row=row, column=col, value=value)
        for offset, header in enumerate(cost_headers):
            ws.cell(row=master_import.ROW_VERSION_HEADER, column=col + offset, value=header)
        for row, values in cost_values.items():
            for offset, value in enumerate(values):
                ws.cell(row=row, column=col + offset, value=value)
        col += len(cost_headers) or 10
    return wb


def _save_and_reload(wb, tmp_path, name="master.xlsx"):
    path = tmp_path / name
    wb.save(path)
    return path


def test_parses_two_project_blocks(tmp_path):
    row = master_import.FIRST_COST_ROW
    shared_rows = [(row, "1", 'Разработка стадии "Р"')]
    blocks = [
        (
            "MIRA\nПроспект Мира",
            {
                master_import.ROW_YEAR_SIGNED: datetime(2025, 2, 20),
                master_import.ROW_BUILDING_CLASS: "Жилая недвижимость (Бизнес)",
                master_import.ROW_GENERAL_CONTRACTOR: "АНТТЕК",
                master_import.ROW_UNDERGROUND_AREA: 13341.3,
                master_import.ROW_ABOVEGROUND_AREA: 62399.7,
                master_import.ROW_TOTAL_AREA: 75740.9,
            },
            ["Объем", "Протокол ОУ", "Стоимость\nна 1 м² ЖК", "ДГП"],
            {row: [1000, 500, 50.5, 600]},
        ),
        (
            "Nicole 1",
            {
                master_import.ROW_YEAR_SIGNED: " Март 2024",
                master_import.ROW_BUILDING_CLASS: "Жилая недвижимость (Делюкс)",
                master_import.ROW_GENERAL_CONTRACTOR: "АО ФОДД",
                master_import.ROW_UNDERGROUND_AREA: 100.0,
                master_import.ROW_ABOVEGROUND_AREA: 200.0,
                master_import.ROW_TOTAL_AREA: 300.0,
            },
            ["Объем", "Протокол ОУ"],
            {row: [10, 20]},
        ),
    ]
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    projects = master_import.parse_workbook(path)

    assert len(projects) == 2
    mira, nicole = projects

    assert mira["raw_name"] == "MIRA / Проспект Мира"
    assert mira["name_candidates"] == ["MIRA", "Проспект Мира"]
    assert mira["passport"] == {
        "year_signed": "2025",
        "building_class": "Бизнес",
        "general_contractor": "АНТТЕК",
        "underground_area_sqm": 13341.3,
        "aboveground_area_sqm": 62399.7,
        "total_area_sqm": 75740.9,
        # No "Итого"/"2"/"2.1"/"2.2" rows in this fixture's cost table, so
        # nothing to fill in for any of these.
        "contract_price_rub": None,
        "smr_term": None,
        "advance_payment": None,
        "performance_bond_pct": None,
        "bank_guarantee": None,
        "vat": None,
    }
    assert mira["cost_table"]["primary_version"] == "Протокол ОУ"
    assert mira["cost_table"]["columns"] == [
        "Объем", "Протокол ОУ", "Протокол ОУ, руб/м²", "ДГП",
    ]
    assert mira["cost_table"]["rows"] == [{
        "number": "1",
        "label": 'Разработка стадии "Р"',
        "values": {
            "Объем": 1000, "Протокол ОУ": 500, "Протокол ОУ, руб/м²": 50.5, "ДГП": 600,
        },
    }]

    assert nicole["raw_name"] == "Nicole 1"
    assert nicole["name_candidates"] == ["Nicole 1"]
    assert nicole["passport"]["year_signed"] == "2024"
    assert nicole["passport"]["building_class"] == "Делюкс"
    assert nicole["cost_table"]["columns"] == ["Объем", "Протокол ОУ"]
    assert nicole["cost_table"]["rows"] == [{
        "number": "1",
        "label": 'Разработка стадии "Р"',
        "values": {"Объем": 10, "Протокол ОУ": 20},
    }]


def test_contract_price_comes_from_the_итого_row_not_a_sum_of_line_items(tmp_path):
    # Real case (БЦ JOIS / Силикатный): summing every numbered line gives
    # 18 553 243 164.22, but the sheet's own «Итого» row says
    # 18 464 998 172.15 — some line items (bank guarantees here) aren't
    # folded into the printed total, so only that row's own value is right.
    row1 = master_import.FIRST_COST_ROW
    row_guarantee = row1 + 1
    row_total = row1 + 2
    shared_rows = [
        (row1, "1", "Разработка стадии \"Р\""),
        (row_guarantee, "2.2", "Банковская гарантия на исполнение контракта"),
        (row_total, None, "Итого СМР, руб. с НДС 20%"),
    ]
    blocks = [(
        "БЦ JOIS\nСиликатный",
        {},
        ["Протокол ОУ", "ДГП"],
        {
            row1: [18_000_000, 17_000_000],
            row_guarantee: [500_000, None],
            row_total: [18_000_000, 17_000_000],
        },
    )]
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    projects = master_import.parse_workbook(path)

    assert projects[0]["passport"]["contract_price_rub"] == 18_000_000


def test_contract_price_takes_the_last_of_several_итого_rows(tmp_path):
    row1 = master_import.FIRST_COST_ROW
    row_subtotal = row1 + 1
    row_extra = row1 + 2
    row_final_total = row1 + 3
    shared_rows = [
        (row1, "1", "Разработка стадии \"Р\""),
        (row_subtotal, None, "Итого СМР, руб. с НДС 20%"),
        (row_extra, "16", "SHELL & CORE"),
        (row_final_total, None, "Итого СМР, в тч Отделка и Нулевой цикл, руб. с НДС с 20%"),
    ]
    blocks = [(
        "MIRA",
        {},
        ["Протокол ОУ"],
        {
            row1: [1_000_000],
            row_subtotal: [1_000_000],
            row_extra: [200_000],
            row_final_total: [1_200_000],
        },
    )]
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    projects = master_import.parse_workbook(path)

    assert projects[0]["passport"]["contract_price_rub"] == 1_200_000


def test_contract_price_is_none_without_an_итого_row(tmp_path):
    row = master_import.FIRST_COST_ROW
    shared_rows = [(row, "1", "Разработка стадии \"Р\"")]
    blocks = [("MIRA", {}, ["Протокол ОУ"], {row: [500]})]
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    projects = master_import.parse_workbook(path)

    assert projects[0]["passport"]["contract_price_rub"] is None


def test_contract_price_falls_back_to_дгп_when_протокол_оу_is_blank(tmp_path):
    # Some blocks have no agreed «Протокол ОУ» amount yet (amendment still
    # pending) but do have a «ДГП» figure — «Цена работ» should still come
    # from there rather than showing nothing.
    row = master_import.FIRST_COST_ROW
    row_total = row + 1
    shared_rows = [
        (row, "1", "Разработка стадии \"Р\""),
        (row_total, None, "Итого СМР, руб. с НДС 20%"),
    ]
    blocks = [(
        "MIRA",
        {},
        ["Протокол ОУ", "ДГП"],
        {row: [None, 900_000], row_total: [None, 1_000_000]},
    )]
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    projects = master_import.parse_workbook(path)

    assert projects[0]["passport"]["contract_price_rub"] == 1_000_000


def test_contract_price_falls_back_to_дгп_when_протокол_оу_is_zero(tmp_path):
    # Real case (City_bay_1 and others): a block with no agreement at all
    # prints "Протокол ОУ" as a literal 0 rather than leaving the cell
    # empty — treat that the same as blank, since a real contract price is
    # never actually zero.
    row = master_import.FIRST_COST_ROW
    row_total = row + 1
    shared_rows = [
        (row, "1", "Разработка стадии \"Р\""),
        (row_total, None, "Итого СМР, руб. с НДС 20%"),
    ]
    blocks = [(
        "MIRA",
        {},
        ["Протокол ОУ", "ДГП"],
        {row: [0, 900_000], row_total: [0, 1_000_000]},
    )]
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    projects = master_import.parse_workbook(path)

    assert projects[0]["passport"]["contract_price_rub"] == 1_000_000


def test_contract_price_prefers_протокол_оу_over_дгп_when_both_present(tmp_path):
    row = master_import.FIRST_COST_ROW
    row_total = row + 1
    shared_rows = [
        (row, "1", "Разработка стадии \"Р\""),
        (row_total, None, "Итого СМР, руб. с НДС 20%"),
    ]
    blocks = [(
        "MIRA",
        {},
        ["Протокол ОУ", "ДГП"],
        {row: [500_000, 900_000], row_total: [500_000, 1_000_000]},
    )]
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    projects = master_import.parse_workbook(path)

    assert projects[0]["passport"]["contract_price_rub"] == 500_000


def _block_with_items_2(row1_extra=None, row21_volume=None, row22_volume=None, row2_volume="29 мес в тч ЗОС"):
    row1 = master_import.FIRST_COST_ROW
    row2 = row1 + 1
    row21 = row1 + 2
    row22 = row1 + 3
    shared_rows = [
        (row1, "1", "Разработка стадии \"Р\""),
        (row2, "2", "Подготовительные работы и содержание площадки"),
        (row21, "2.1", "Банковская гарантия на авансовые платежи"),
        (row22, "2.2", "Банковкская гаранития на исполнение контракта"),
    ]
    cost_values = {
        row1: [500],
        row2: [row2_volume],
        row21: [row21_volume],
        row22: [row22_volume],
    }
    if row1_extra is not None:
        cost_values[row1] = row1_extra
    blocks = [("MIRA", {}, ["Объем"], cost_values)]
    return shared_rows, blocks


def test_smr_term_and_percentages_come_from_item_2_and_its_sub_items(tmp_path):
    shared_rows, blocks = _block_with_items_2(row21_volume=0.03, row22_volume=0.025)
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    passport = master_import.parse_workbook(path)[0]["passport"]

    assert passport["smr_term"] == "29"
    assert passport["advance_payment"] == "3%"
    assert passport["performance_bond_pct"] == "2.5%"


def test_advance_payment_is_written_as_is_when_the_cell_is_текстовый_статус(tmp_path):
    # Real case: "да"/"нет"/"предоставлено" in the advance-payment
    # guarantee row is itself a meaningful answer, so it's written down
    # exactly as the sheet has it — not converted to a percent, not dropped.
    shared_rows, blocks = _block_with_items_2(row21_volume="нет")
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    passport = master_import.parse_workbook(path)[0]["passport"]

    assert passport["advance_payment"] == "нет"


def test_performance_bond_is_none_when_the_cell_is_текстовый_статус(tmp_path):
    # Unlike advance_payment, this field is specifically a percentage — a
    # "да"/"нет" placeholder means the sheet has no figure there yet.
    shared_rows, blocks = _block_with_items_2(row22_volume="да")
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    passport = master_import.parse_workbook(path)[0]["passport"]

    assert passport["performance_bond_pct"] is None


@pytest.mark.parametrize("volume, expected", [
    (0.03, "Включено"),
    ("нет", "Не включено"),
    ("да", "Включено"),
    ("предоставлено", "предоставлено"),
    (None, None),
])
def test_bank_guarantee_reads_the_same_cell_as_advance_payment(tmp_path, volume, expected):
    shared_rows, blocks = _block_with_items_2(row21_volume=volume)
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    passport = master_import.parse_workbook(path)[0]["passport"]

    assert passport["bank_guarantee"] == expected


def test_vat_is_read_from_the_итого_row_label(tmp_path):
    row1 = master_import.FIRST_COST_ROW
    row_total = row1 + 1
    shared_rows = [
        (row1, "1", "Разработка стадии \"Р\""),
        (row_total, None, "Итого СМР, руб. с НДС 20%"),
    ]
    blocks = [("MIRA", {}, ["Протокол ОУ"], {row1: [500], row_total: [500]})]
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    passport = master_import.parse_workbook(path)[0]["passport"]

    assert passport["vat"] == "20%"


def test_vat_is_none_without_an_итого_row(tmp_path):
    row = master_import.FIRST_COST_ROW
    shared_rows = [(row, "1", "Разработка стадии \"Р\"")]
    blocks = [("MIRA", {}, ["Протокол ОУ"], {row: [500]})]
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    passport = master_import.parse_workbook(path)[0]["passport"]

    assert passport["vat"] is None


def test_smr_term_rejects_an_implausible_month_count(tmp_path):
    # Real case (Jois): item 2's «Объем» cell held a stray cost figure
    # (billions) instead of a month count.
    shared_rows, blocks = _block_with_items_2(row2_volume=2089963755.27)
    wb = _portfolio_workbook(shared_rows, blocks)
    path = _save_and_reload(wb, tmp_path)

    passport = master_import.parse_workbook(path)[0]["passport"]

    assert passport["smr_term"] is None


def test_contract_terms_fields_never_overwrite_an_existing_value(tmp_path):
    slug = storage.create_project(tmp_path, "MIRA")
    existing = passport_module.build_passport("MIRA")
    existing["smr_term"] = "33"
    passport_module.save_passport(existing, storage.passport_path(tmp_path, slug))

    parsed = [{
        "raw_name": "MIRA",
        "name_candidates": ["MIRA"],
        "passport": {
            "year_signed": None, "building_class": None, "general_contractor": None,
            "underground_area_sqm": None, "aboveground_area_sqm": None, "total_area_sqm": None,
            "contract_price_rub": None, "smr_term": "29", "advance_payment": "3%",
            "performance_bond_pct": None,
        },
        "cost_table": {"primary_version": "Протокол ОУ", "columns": [], "rows": []},
    }]

    master_import.apply_import(tmp_path, parsed)

    data = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert data["smr_term"] == "33"
    assert data["advance_payment"] == "3%"


def test_parses_cover_photo_anchored_at_project_start(tmp_path):
    shared_rows = [(master_import.FIRST_COST_ROW, "1", "Фундамент")]
    blocks = [
        (
            "MIRA\nПроспект Мира",
            {master_import.ROW_YEAR_SIGNED: datetime(2025, 2, 20)},
            ["Протокол ОУ"],
            {master_import.FIRST_COST_ROW: [500]},
        ),
        (
            "Nicole 1",
            {master_import.ROW_YEAR_SIGNED: datetime(2024, 6, 1)},
            ["Протокол ОУ"],
            {master_import.FIRST_COST_ROW: [20]},
        ),
    ]
    wb = _portfolio_workbook(shared_rows, blocks)
    ws = wb[master_import.SHEET_NAME]
    first_col = master_import.LABEL_COLUMN + 2  # MIRA's own start column, matching _portfolio_workbook
    photo = XLImage(io.BytesIO(_png_bytes()))
    # A cell reference at column ``first_col`` (1-indexed) anchors at
    # 0-indexed column ``first_col - 1`` — the "one column before its own
    # start" case observed in the real file.
    ws.add_image(photo, f"{get_column_letter(first_col)}{master_import.PROJECT_NAME_ROW + 1}")
    path = _save_and_reload(wb, tmp_path)

    projects = master_import.parse_workbook(path)

    mira, nicole = projects
    assert mira["cover"] is not None
    assert mira["cover"]["ext"] == ".png"
    assert mira["cover"]["data"].startswith(b"\x89PNG")
    assert nicole["cover"] is None


def test_missing_sheet_raises(tmp_path):
    wb = Workbook()
    path = _save_and_reload(wb, tmp_path)
    with pytest.raises(master_import.MasterImportError):
        master_import.parse_workbook(path)


def test_not_an_xlsx_raises(tmp_path):
    path = tmp_path / "not_excel.xlsx"
    path.write_bytes(b"this is not a zip file")
    with pytest.raises(master_import.MasterImportError):
        master_import.parse_workbook(path)


@pytest.mark.parametrize("text, expected", [
    ("Жилая недвижимость (Бизнес)", "Бизнес"),
    ("Жилая недвижимость (Бизнес-премиум)", "Бизнес - Премиум"),
    ("Жилая недвижимость (Комфорт)", "Комфорт"),
    ("Жилая недвижимость (Делюкс)", "Делюкс"),
    # Класс жилья одним словом — как есть, в написании списка.
    ("Бизнес", "Бизнес"),
    ("комфорт", "Комфорт"),
    # Офисы, соцобъекты, склады — целиком, как в файле.
    ("Офисная недвижимость (класс А)", "Офисная недвижимость (класс А)"),
    ("Офисная недвижимость (класс Б)", "Офисная недвижимость (класс Б)"),
    ("Офисная недвижимость (класс Prime)", "Офисная недвижимость (класс Prime)"),
    ("Складская недвижимость", "Складская недвижимость"),
    # Соцобъекты — одним названием, что бы ни стояло после него в файле.
    ("Социальные общеобразовательные учреждения (СОУ) государственные",
     "Социальные общеобразовательные учреждения"),
    ("  Социальные   общеобразовательные учреждения ", "Социальные общеобразовательные учреждения"),
    # Подпись строки и пустая ячейка — не класс.
    ("МФК Жилая недвижимость (Бизнес-премиум)", "Бизнес - Премиум"),
    ("Школа на 1950 мест Социальные общеобразовательные учреждения (СОУ) государственные",
     "Социальные общеобразовательные учреждения"),
    ("Класс здания", None),
    ("   ", None),
    (None, None),
])
def test_normalize_building_class(text, expected):
    assert master_import.normalize_building_class(text) == expected


@pytest.mark.parametrize("value, expected", [
    (datetime(2025, 2, 20), "2025"),
    (" Март 2024", "2024"),
    (44440, None),  # out of the plausible-year range, not a real year
    (2021, "2021"),
    (None, None),
    ("no year here", None),
])
def test_extract_year(value, expected):
    assert master_import.extract_year(value) == expected


@pytest.mark.parametrize("candidates, existing, expected_matches", [
    (["MIRA", "Проспект Мира"], "Проспект Мира", True),
    (["ТУШИНО 1", "ЖК CITYZEN"], "CITYZEN", True),
    (["ЖК JOIS 1", "Силикатный"], "JOIS 1", True),
    (["Nicole 1"], "Nicole 2", False),
    (["Слава 2,3"], "Совсем другой проект", False),
])
def test_match_existing_slug(candidates, existing, expected_matches):
    project_names = {"slug-1": existing}
    result = master_import.match_existing_slug(candidates, project_names)
    assert result == ("slug-1" if expected_matches else None)


def test_match_existing_slug_no_projects():
    assert master_import.match_existing_slug(["Anything"], {}) is None


def _passport_with_name(name):
    data = passport_module.build_passport(name)
    return data


def test_apply_import_creates_new_project(tmp_path):
    parsed = [{
        "raw_name": "MIRA / Проспект Мира",
        "name_candidates": ["MIRA", "Проспект Мира"],
        "passport": {
            "year_signed": "2025", "building_class": "Бизнес",
            "general_contractor": "АНТТЕК", "underground_area_sqm": 100.0,
            "aboveground_area_sqm": 200.0, "total_area_sqm": 300.0,
        },
        "cost_table": {"primary_version": "Протокол ОУ", "columns": [], "rows": []},
    }]

    report = master_import.apply_import(tmp_path, parsed)

    assert len(report) == 1
    assert report[0]["action"] == "created"
    slug = report[0]["slug"]
    data = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert data["project_name"] == "MIRA / Проспект Мира"
    assert data["year_signed"] == "2025"
    assert data["building_class"] == "Бизнес"
    assert data["general_contractor"] == "АНТТЕК"
    assert data["total_area_sqm"] == 300.0
    assert data["address"] is None
    assert storage.master_import_path(tmp_path, slug).exists()


def test_apply_import_saves_cover_photo_when_present(tmp_path):
    parsed = [{
        "raw_name": "MIRA / Проспект Мира",
        "name_candidates": ["MIRA", "Проспект Мира"],
        "passport": {
            "year_signed": None, "building_class": None, "general_contractor": None,
            "underground_area_sqm": None, "aboveground_area_sqm": None, "total_area_sqm": None,
        },
        "cost_table": {"primary_version": "Протокол ОУ", "columns": [], "rows": []},
        "cover": {"data": _png_bytes(), "ext": ".png"},
    }]

    report = master_import.apply_import(tmp_path, parsed)

    cover_path = storage.cover_path(tmp_path, report[0]["slug"])
    assert cover_path is not None
    assert cover_path.suffix == ".png"
    assert cover_path.read_bytes().startswith(b"\x89PNG")


def test_apply_import_without_cover_key_does_not_fail(tmp_path):
    # Hand-built parsed entries (as opposed to ones from parse_workbook)
    # may omit "cover" entirely — apply_import must not require it.
    parsed = [{
        "raw_name": "Без фото",
        "name_candidates": ["Без фото"],
        "passport": {
            "year_signed": None, "building_class": None, "general_contractor": None,
            "underground_area_sqm": None, "aboveground_area_sqm": None, "total_area_sqm": None,
        },
        "cost_table": {"primary_version": "Протокол ОУ", "columns": [], "rows": []},
    }]

    report = master_import.apply_import(tmp_path, parsed)

    assert storage.cover_path(tmp_path, report[0]["slug"]) is None


def test_apply_import_updates_existing_project_without_touching_address(tmp_path):
    slug = storage.create_project(tmp_path, "Проспект Мира")
    existing = _passport_with_name("Проспект Мира")
    existing["address"] = "г. Москва, вручную вписанный адрес"
    existing["year_signed"] = "2020"  # to be overwritten
    passport_module.save_passport(existing, storage.passport_path(tmp_path, slug))

    parsed = [{
        "raw_name": "MIRA / Проспект Мира",
        "name_candidates": ["MIRA", "Проспект Мира"],
        "passport": {
            "year_signed": "2025", "building_class": "Бизнес",
            "general_contractor": "АНТТЕК", "underground_area_sqm": 100.0,
            "aboveground_area_sqm": 200.0, "total_area_sqm": 300.0,
        },
        "cost_table": {"primary_version": "Протокол ОУ", "columns": [], "rows": []},
    }]

    report = master_import.apply_import(tmp_path, parsed)

    assert report[0]["action"] == "updated"
    assert report[0]["slug"] == slug
    data = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert data["year_signed"] == "2025"
    assert data["address"] == "г. Москва, вручную вписанный адрес"
    assert data["project_name"] == "Проспект Мира"


def test_apply_import_does_not_merge_two_new_projects_sharing_a_name_line(tmp_path):
    # Real case from the portfolio file: "ВЕРЕЙСКАЯ UB2 / ЖК SET" and
    # "ВЕРЕЙСКАЯ UB3c / ЖК SET" are two different buildings that share their
    # second name line. On an empty root, both must become new projects —
    # matching the second against the first (freshly created a moment
    # earlier, in the same run) would silently lose one of them.
    parsed = [
        {
            "raw_name": "ВЕРЕЙСКАЯ UB2 / ЖК SET",
            "name_candidates": ["ВЕРЕЙСКАЯ UB2", "ЖК SET"],
            "passport": {
                "year_signed": "2024", "building_class": None, "general_contractor": None,
                "underground_area_sqm": None, "aboveground_area_sqm": None,
                "total_area_sqm": None,
            },
            "cost_table": {"primary_version": "Протокол ОУ", "columns": [], "rows": []},
        },
        {
            "raw_name": "ВЕРЕЙСКАЯ UB3c / ЖК SET",
            "name_candidates": ["ВЕРЕЙСКАЯ UB3c", "ЖК SET"],
            "passport": {
                "year_signed": "2025", "building_class": None, "general_contractor": None,
                "underground_area_sqm": None, "aboveground_area_sqm": None,
                "total_area_sqm": None,
            },
            "cost_table": {"primary_version": "Протокол ОУ", "columns": [], "rows": []},
        },
    ]

    report = master_import.apply_import(tmp_path, parsed)

    assert [r["action"] for r in report] == ["created", "created"]
    assert len(set(r["slug"] for r in report)) == 2
    assert len(storage.list_project_slugs(tmp_path)) == 2


def test_apply_import_leaves_none_fields_untouched(tmp_path):
    slug = storage.create_project(tmp_path, "Проспект Мира")
    existing = _passport_with_name("Проспект Мира")
    existing["general_contractor"] = "ООО «АНТТЕК»"
    passport_module.save_passport(existing, storage.passport_path(tmp_path, slug))

    parsed = [{
        "raw_name": "Проспект Мира",
        "name_candidates": ["Проспект Мира"],
        "passport": {
            "year_signed": None, "building_class": None,
            "general_contractor": None, "underground_area_sqm": None,
            "aboveground_area_sqm": None, "total_area_sqm": None,
        },
        "cost_table": {"primary_version": "Протокол ОУ", "columns": [], "rows": []},
    }]

    master_import.apply_import(tmp_path, parsed)

    data = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert data["general_contractor"] == "ООО «АНТТЕК»"


# --- Reading the saved cost table back for смета/удорожание/coefficients ---

def _cost_table(rows):
    return {
        "primary_version": "Протокол ОУ",
        "columns": ["Объем", "Протокол ОУ", "ДГП", "ИТОГО ДС", "Предполагаемое ДС"],
        "rows": rows,
    }


_SAMPLE_ROWS = [
    {
        "number": "5", "label": "Ж/Б конструкции",
        "values": {"Объем": 65536.05, "ДГП": 3922867565.29, "ИТОГО ДС": 4000000000.0,
                   "Предполагаемое ДС": 4100000000.0},
    },
    {
        "number": "6", "label": "Металлические конструкции",
        "values": {"Объем": 161.6, "ДГП": 50907060.14, "ИТОГО ДС": 51000000.0,
                   "Предполагаемое ДС": None},
    },
    {
        "number": "8", "label": "Фасад",
        "values": {"Объем": 94342.98, "ДГП": 4630308322.51, "ИТОГО ДС": 4700000000.0,
                   "Предполагаемое ДС": 4800000000.0},
    },
    {
        "number": "2.1", "label": "Банковская гарантия на авансовые платежи",
        "values": {"Объем": "нет", "ДГП": None, "ИТОГО ДС": None, "Предполагаемое ДС": None},
    },
    {
        "number": None, "label": "Итого СМР, руб. с НДС с 20%",
        "values": {"Объем": None, "ДГП": 8604082947.94, "ИТОГО ДС": 8751000000.0,
                   "Предполагаемое ДС": 8900000000.0},
    },
]


def test_estimate_sections_from_cost_table_reads_the_дгп_column(tmp_path):
    sections = master_import.estimate_sections_from_cost_table(_cost_table(_SAMPLE_ROWS))

    by_key = {s.key: s.amount for s in sections}
    # Ж/Б конструкции and Металлические конструкции both classify as
    # "concrete" — kept as two Section entries here (routes.py/excel_report
    # sum them), matching how a real смета with two such rows would look.
    assert sorted(s.key for s in sections) == ["concrete", "concrete", "facade"]
    assert by_key["facade"] == Decimal("4630308322.51")
    # The bank-guarantee row and the «Итого» row both classify() to None,
    # same as they would coming from a real смета — left out entirely.
    assert not any("Банковская" in s.name for s in sections)
    assert not any("Итого" in s.name for s in sections)


def test_concrete_volume_from_cost_table_is_the_жб_rows_own_объем(tmp_path):
    volume = master_import.concrete_volume_from_cost_table(_cost_table(_SAMPLE_ROWS))
    # Not the "Металлические конструкции" row, which shares the "concrete"
    # category but has no concrete volume of its own (161.6 would be
    # implausibly small next to 65536.05 m³, a different unit entirely).
    assert volume == 65536.05


def test_facade_area_from_cost_table_is_the_фасад_rows_own_объем(tmp_path):
    area = master_import.facade_area_from_cost_table(_cost_table(_SAMPLE_ROWS))
    assert area == 94342.98


def test_cost_increase_lines_from_cost_table_reads_итого_дс(tmp_path):
    lines = master_import.cost_increase_lines_from_cost_table(_cost_table(_SAMPLE_ROWS))

    assert all(isinstance(line, cost_increase.AmountLine) for line in lines)
    amounts = {line.name: line.amount for line in lines}
    assert amounts["Ж/Б конструкции"] == Decimal("4000000000.0")
    assert amounts["Металлические конструкции"] == Decimal("51000000.0")
    assert "Банковская гарантия на авансовые платежи" not in amounts


def test_predicted_increase_lines_from_cost_table_reads_предполагаемое_дс(tmp_path):
    lines = master_import.predicted_increase_lines_from_cost_table(_cost_table(_SAMPLE_ROWS))

    assert all(isinstance(line, predicted_increase.Line) for line in lines)
    amounts = {line.name: line.amount for line in lines}
    assert amounts["Ж/Б конструкции"] == Decimal("4100000000.0")
    # None in the source cell (no предполагаемое ДС for this row yet) means
    # no line for it — not a line worth zero.
    assert "Металлические конструкции" not in amounts


def test_load_cost_table_round_trips_what_apply_import_wrote(tmp_path):
    parsed = [{
        "raw_name": "MIRA", "name_candidates": ["MIRA"],
        "passport": {
            "year_signed": None, "building_class": None, "general_contractor": None,
            "underground_area_sqm": None, "aboveground_area_sqm": None, "total_area_sqm": None,
            "contract_price_rub": None, "smr_term": None, "advance_payment": None,
            "performance_bond_pct": None, "bank_guarantee": None, "vat": None,
        },
        "cost_table": _cost_table(_SAMPLE_ROWS),
    }]
    report = master_import.apply_import(tmp_path, parsed)

    loaded = master_import.load_cost_table(tmp_path, report[0]["slug"])
    assert loaded == _cost_table(_SAMPLE_ROWS)


def test_load_cost_table_is_none_when_never_imported(tmp_path):
    slug = storage.create_project(tmp_path, "Без импорта")
    assert master_import.load_cost_table(tmp_path, slug) is None


# --- Matching workbook blocks to existing projects: real mix-ups seen on
# the server after importing «ГП для AI_НДС 20%» ----------------------------

def _parsed_block(raw_name, total_area):
    lines = [part.strip() for part in raw_name.split(" / ")]
    return {
        "raw_name": raw_name,
        "name_candidates": lines,
        "passport": {"total_area_sqm": total_area},
        "cost_table": {"primary_version": "Протокол ОУ", "columns": [], "rows": []},
    }


def _area_of_project_named(root, name):
    for slug in storage.list_project_slugs(root):
        data = passport_module.load_passport(storage.passport_path(root, slug))
        if data["project_name"] == name:
            return data.get("total_area_sqm")
    raise AssertionError(f"no project named {name!r}")


def test_apply_import_does_not_swap_two_blocks_sharing_a_name_line(tmp_path):
    # Both blocks' second line is «Силикатный»: the ЖК block used to land in
    # whichever existing project came first that contained «Силикатный» —
    # the БЦ one — and the БЦ block then took the ЖК project.
    for name in ("БЦ JOIS / Силикатный", "ЖК JOIS 1 / Силикатный"):
        slug = storage.create_project(tmp_path, name)
        passport_module.save_passport(
            passport_module.build_passport(name), storage.passport_path(tmp_path, slug),
        )

    report = master_import.apply_import(tmp_path, [
        _parsed_block("ЖК JOIS 1 / Силикатный", 131940.5),
        _parsed_block("БЦ JOIS / Силикатный", 130556.5),
    ])

    assert [r["action"] for r in report] == ["updated", "updated"]
    assert _area_of_project_named(tmp_path, "ЖК JOIS 1 / Силикатный") == 131940.5
    assert _area_of_project_named(tmp_path, "БЦ JOIS / Силикатный") == 130556.5


def test_apply_import_prefers_the_project_with_the_same_name(tmp_path):
    # «ЖК CITYZEN» (prefix stripped: «CITYZEN») is contained in the other
    # project's name too — the one actually named like the block must win.
    for name in ("Cityzen Tr. 1 UB8b / Тушино", "ТУШИНО 1 / ЖК CITYZEN"):
        slug = storage.create_project(tmp_path, name)
        passport_module.save_passport(
            passport_module.build_passport(name), storage.passport_path(tmp_path, slug),
        )

    master_import.apply_import(tmp_path, [_parsed_block("ТУШИНО 1 / ЖК CITYZEN", 149164.7)])

    assert _area_of_project_named(tmp_path, "ТУШИНО 1 / ЖК CITYZEN") == 149164.7
    assert _area_of_project_named(tmp_path, "Cityzen Tr. 1 UB8b / Тушино") is None


@pytest.mark.parametrize("block_name, existing_name", [
    # A school is not the residential stage whose short name its own
    # name merely contains.
    ("City Bay 3 очередь 2 этап Школа / Волоколамское ш.", "City bay 3"),
    ("Метрополия 2 очередь 2 Этап Школа", "Метрополия 2 очередь 2 Этап"),
    # «МЫ.С» is a brand shared by several objects, not a project's name.
    ("МЫ.С / UB 1 и 2", "ЛИКИНО / 12 Этап ИЖС Коттеджы / МЫ.С"),
])
def test_apply_import_never_overwrites_a_merely_similar_project(tmp_path, block_name, existing_name):
    slug = storage.create_project(tmp_path, existing_name)
    passport_module.save_passport(
        passport_module.build_passport(existing_name), storage.passport_path(tmp_path, slug),
    )

    report = master_import.apply_import(tmp_path, [_parsed_block(block_name, 16465.0)])

    assert report[0]["action"] == "created"
    assert report[0]["slug"] != slug
    assert _area_of_project_named(tmp_path, existing_name) is None


def test_apply_import_does_not_match_on_a_line_two_blocks_share(tmp_path):
    # An existing project named just «Силикатный» can't tell which of the
    # two Силикатный blocks it is — neither may claim it.
    slug = storage.create_project(tmp_path, "Силикатный")
    passport_module.save_passport(
        passport_module.build_passport("Силикатный"), storage.passport_path(tmp_path, slug),
    )

    report = master_import.apply_import(tmp_path, [
        _parsed_block("ЖК JOIS 1 / Силикатный", 1.0),
        _parsed_block("БЦ JOIS / Силикатный", 2.0),
    ])

    assert [r["action"] for r in report] == ["created", "created"]


# --- Reading amounts out of a block whose columns differ from the usual ----

def test_estimate_skips_a_row_with_no_дгп_when_the_block_has_дгп():
    # «Рублевская»: «Металлические конструкции» priced only in «Протокол ОУ»
    # (350 млн) — dropped from ДГП, not missing from it. Counting it put the
    # смета 900 млн above the block's own printed ДГП total.
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["Объем", "Протокол ОУ", "ДГП"],
        "rows": [
            {"number": "5", "label": "Ж/Б конструкции",
             "values": {"Протокол ОУ": 1621.55, "ДГП": 1942.62}},
            {"number": "6", "label": "Металлические конструкции",
             "values": {"Протокол ОУ": 350.2, "ДГП": None}},
        ],
    }

    sections = master_import.estimate_sections_from_cost_table(table)

    assert [s.amount for s in sections] == [Decimal("1942.62")]


def test_estimate_falls_back_to_протокол_оу_when_the_block_has_no_дгп_at_all():
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["Объем", "Протокол ОУ", "ДГП"],
        "rows": [
            {"number": "5", "label": "Ж/Б конструкции",
             "values": {"Протокол ОУ": 100.0, "ДГП": None}},
            {"number": "8", "label": "Фасад",
             "values": {"Протокол ОУ": 50.0, "ДГП": 0}},
        ],
    }

    sections = master_import.estimate_sections_from_cost_table(table)

    assert sorted(s.amount for s in sections) == [Decimal("50.0"), Decimal("100.0")]


def test_cost_increase_reads_a_lone_дс_column_when_there_is_no_итого_дс():
    # «Nicole 2»: one amendment column headed just «ДС», no «ИТОГО ДС».
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["Объем", "Протокол ОУ", "ДГП", "ДС", "ДС, руб/м²", "Предполагаемое ДС"],
        "rows": [
            {"number": "5", "label": "Ж/Б конструкции",
             "values": {"ДГП": 963.15, "ДС": 162.13, "ДС, руб/м²": 5.6}},
        ],
    }

    lines = master_import.cost_increase_lines_from_cost_table(table)

    assert [line.amount for line in lines] == [Decimal("162.13")]


def test_cost_increase_does_not_count_the_parts_of_предполагаемое_дс_as_signed():
    # «CITY BAY 6»: «ДС» is the signed total (empty so far); «ДС1» and
    # «ДС Пересчет ...» after it are what «Предполагаемое ДС» is made of.
    recount = "ДС Пересчет разницы м/у Протоколом ОУ и ДГП"
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["Объем", "Протокол ОУ", "ДГП", "ДС", "ДС1", recount, "Предполагаемое ДС"],
        "rows": [
            {"number": "3", "label": "Устройство котлована",
             "values": {"ДГП": 293.18, "ДС": None, "ДС1": 22.8, recount: 0.5,
                        "Предполагаемое ДС": 23.3}},
            {"number": "8", "label": "Фасад",
             "values": {"ДГП": 5823.57, "ДС": 10.0, "ДС1": None, recount: 147.92,
                        "Предполагаемое ДС": 147.92}},
        ],
    }

    signed = master_import.cost_increase_lines_from_cost_table(table)
    predicted = master_import.predicted_increase_lines_from_cost_table(table)

    assert [line.amount for line in signed] == [Decimal("10.0")]
    assert [line.amount for line in predicted] == [Decimal("23.3"), Decimal("147.92")]


def test_cost_increase_adds_up_numbered_дс_columns_with_no_total_of_their_own():
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["ДГП", "ДС №1", "ДС №2", "Предполагаемое ДС"],
        "rows": [
            {"number": "5", "label": "Ж/Б конструкции",
             "values": {"ДГП": 100.0, "ДС №1": 1.5, "ДС №2": 2.5}},
        ],
    }

    lines = master_import.cost_increase_lines_from_cost_table(table)

    assert [line.amount for line in lines] == [Decimal("4.0")]


def test_predicted_increase_reads_a_column_with_a_longer_header():
    # «Рублевская»: «Предполагаемое ДС ДС16 на согласовании».
    key = "Предполагаемое ДС ДС16 на согласовании"
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["Объем", "ДГП", key, f"{key}, руб/м²"],
        "rows": [
            {"number": "5", "label": "Ж/Б конструкции",
             "values": {"ДГП": 1942.62, key: 28.91, f"{key}, руб/м²": 1.0}},
        ],
    }

    lines = master_import.predicted_increase_lines_from_cost_table(table)

    assert [line.amount for line in lines] == [Decimal("28.91")]


def test_predicted_increase_prefers_the_plain_column_over_a_team_estimate():
    # «ВЕРЕЙСКАЯ UB9»: both «Предполагаемое ДС от команды проекта» and
    # «Предполагаемое ДС»; the plain one is the figure the sheet totals.
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["ДГП", "Предполагаемое ДС от команды проекта", "Предполагаемое ДС"],
        "rows": [
            {"number": "5", "label": "Ж/Б конструкции",
             "values": {"Предполагаемое ДС от команды проекта": 1.0, "Предполагаемое ДС": 2.0}},
        ],
    }

    lines = master_import.predicted_increase_lines_from_cost_table(table)

    assert [line.amount for line in lines] == [Decimal("2.0")]


def test_names_stay_on_their_row_when_only_the_rows_below_them_move_up(tmp_path):
    # The 22%-VAT workbook of 11.11: the empty row under the names is gone,
    # so the header sits one row higher — but the names are where they were.
    row = master_import.FIRST_COST_ROW
    wb = _portfolio_workbook(
        [(row, "5", "Ж/Б конструкции")],
        [(
            "BELL\nЯмского поля",
            {master_import.ROW_GENERAL_CONTRACTOR: "АНТТЕК", master_import.ROW_TOTAL_AREA: 88657.9},
            ["Объем", "ДГП"],
            {row: [1, 200.0]},
        )],
    )
    ws = wb.active
    ws.cell(row=master_import.PROJECT_NAME_ROW, column=master_import.NUMBER_COLUMN, value="Проекты")
    ws.cell(row=master_import.ROW_VERSION_HEADER, column=master_import.NUMBER_COLUMN, value="№")
    ws.delete_rows(master_import.PROJECT_NAME_ROW + 1)

    projects = master_import.parse_workbook(_save_and_reload(wb, tmp_path))

    assert [p["raw_name"] for p in projects] == ["BELL / Ямского поля"]
    assert projects[0]["passport"]["general_contractor"] == "АНТТЕК"
    assert projects[0]["passport"]["total_area_sqm"] == 88657.9
    assert projects[0]["cost_table"]["rows"][0]["values"] == {"Объем": 1, "ДГП": 200.0}


def test_estimate_leaves_out_what_is_contracted_past_the_general_contractor():
    # «Рублевская»: «Прямые договора СМР» sums the direct contractors
    # before it. Shown on its own, next to the смета — not in it.
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["ДГП", "АРМО-ГРУПП", "Р-Инжиниринг", "Прямые договора СМР",
                    "ДГП+ДС+Предполагаемое ДС+Прочие Договора"],
        "rows": [
            {"number": "5", "label": "Ж/Б конструкции",
             "values": {"ДГП": 100.0, "АРМО-ГРУПП": 30.0, "Р-Инжиниринг": 20.0,
                        "Прямые договора СМР": 50.0,
                        "ДГП+ДС+Предполагаемое ДС+Прочие Договора": 150.0}},
            {"number": "8", "label": "Фасад",
             "values": {"ДГП": None, "Прямые договора СМР": 7.5}},
            {"number": "9", "label": "Кровли", "values": {"ДГП": 3.0}},
        ],
    }

    sections = master_import.estimate_sections_from_cost_table(table)
    other = master_import.other_contracts_lines_from_cost_table(table)

    assert [s.amount for s in sections] == [Decimal("100.0"), Decimal("3.0")]
    assert [(line.name, line.amount) for line in other] == [
        ("Ж/Б конструкции", Decimal("50.0")), ("Фасад", Decimal("7.5")),
    ]
    assert master_import.other_contracts_title(table) == "Прямые договора СМР"


@pytest.mark.parametrize("header", [
    "Прочие прямые договора", "Прочие договора", "Прочиее договора", "Прямые договора СМР",
])
def test_other_contracts_are_read_however_the_sheet_heads_them(header):
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["ДГП", header, f"{header}, руб/м²", "ДС прочие договора",
                    "Предполагаемое ДС по Прочим Договорам", "ИТОГО ДС ДГП+ДС прочие договора",
                    "ДГП+ДС+Предполагаемое ДС+Прочие Договора"],
        "rows": [{
            "number": "13", "label": "Благоустройство",
            "values": {"ДГП": 10.0, header: 1.5, f"{header}, руб/м²": 0.1,
                       "ДС прочие договора": 4.0, "Предполагаемое ДС по Прочим Договорам": 5.0,
                       "ИТОГО ДС ДГП+ДС прочие договора": 6.0,
                       "ДГП+ДС+Предполагаемое ДС+Прочие Договора": 26.5},
        }],
    }

    lines = master_import.other_contracts_lines_from_cost_table(table)

    assert [line.amount for line in lines] == [Decimal("1.5")]
    assert master_import.estimate_row_amount(table["rows"][0], "ДГП") == 10.0
    assert master_import.other_contracts_title(table) == header


def test_a_block_without_other_contracts_has_no_such_lines_and_no_title():
    table = _cost_table(_SAMPLE_ROWS)

    assert master_import.other_contracts_lines_from_cost_table(table) == []
    assert master_import.other_contracts_title(table) is None


def test_cost_increase_reads_the_one_total_headed_longer_than_итого_дс():
    # «City Bay 3 ... Школа»: the amendments to the contract and to the
    # other contracts, then their total — which no longer reads «ИТОГО ДС».
    total = "ИТОГО ДС ДГП+ДС прочие договора"
    table = {
        "primary_version": "Протокол ОУ",
        "columns": ["ДГП", "Прочие договора", "ДС прочие договора", "ДС ДГП", total],
        "rows": [
            {"number": "9", "label": "Кровли",
             "values": {"ДГП": 46.1, "ДС прочие договора": None, "ДС ДГП": 50.7, total: 54.9}},
        ],
    }

    lines = master_import.cost_increase_lines_from_cost_table(table)

    assert [line.amount for line in lines] == [Decimal("54.9")]


def _shifted_block_workbook():
    """«SLAVA 4» as the 22%-VAT workbook of 11.11 carries it: «ДГП» and its
    figures pasted one row too high, so the header row holds the «Итого»
    amount where the column's name belongs."""
    row = master_import.FIRST_COST_ROW
    wb = _portfolio_workbook(
        [(row, "5", "Ж/Б конструкции")],
        [
            ("SLAVA 4 очередь", {master_import.ROW_TOTAL_AREA: 141823.4},
             ["Объем", "Протокол ОУ", 18090000000.0, "ДГП+ДС"], {row: [1, 0, 232.2, 261.6]}),
            ("BELL", {master_import.ROW_TOTAL_AREA: 88657.9}, ["Объем", "ДГП"], {row: [1, 200.0]}),
        ],
    )
    wb.active.cell(row=master_import.ROW_VERSION_HEADER - 1, column=master_import.LABEL_COLUMN + 4,
                   value="ДГП")
    return wb


def test_a_block_with_a_number_for_a_column_name_is_flagged(tmp_path):
    slava, bell = master_import.parse_workbook(_save_and_reload(_shifted_block_workbook(), tmp_path))

    assert "problem" not in bell
    assert "вместо названия колонки" in slava["problem"]


def test_a_flagged_block_leaves_its_project_untouched(tmp_path):
    slug = storage.create_project(tmp_path, "SLAVA 4 очередь")
    passport_data = passport_module.build_passport("SLAVA 4 очередь")
    passport_data["total_area_sqm"] = 1.0
    passport_module.save_passport(passport_data, storage.passport_path(tmp_path, slug))
    storage.master_import_path(tmp_path, slug).write_text('{"kept": true}', encoding="utf-8")
    parsed = master_import.parse_workbook(_save_and_reload(_shifted_block_workbook(), tmp_path))

    report = master_import.apply_import(tmp_path, parsed)

    assert [(r["name"], r["action"]) for r in report] == [
        ("SLAVA 4 очередь", "skipped"), ("BELL", "created"),
    ]
    assert report[0]["problem"] == parsed[0]["problem"]
    assert storage.master_import_path(tmp_path, slug).read_text(encoding="utf-8") == '{"kept": true}'
    kept = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert kept["total_area_sqm"] == 1.0
    assert len(storage.list_project_slugs(tmp_path)) == 2


# --- несколько объектов одним блоком (Ликино / МЫ.С в файле 22 %) ---

def _group_workbook(tmp_path, total_area=600.0, own_columns=True):
    """Три очереди одним блоком: у каждой свои название, класс и площади
    частей; год, подрядчик и общая площадь — объединённой ячейкой на всех;
    таблица стоимости одна, со своим столбцом «ДГП ...» у каждой."""
    mi = master_import
    wb = Workbook()
    ws = wb.active
    ws.title = mi.SHEET_NAME
    first_row, total_row = mi.FIRST_COST_ROW, mi.FIRST_COST_ROW + 1
    ws.cell(row=first_row, column=mi.NUMBER_COLUMN, value="1")
    ws.cell(row=first_row, column=mi.LABEL_COLUMN, value="Фасад")
    ws.cell(row=total_row, column=mi.LABEL_COLUMN, value="Итого с НДС 22%")

    starts = (5, 8, 11)
    parts = ((100.0, 50.0), (0.0, 200.0), (0.0, 250.0))
    for start, name, (under, above) in zip(
        starts, ("ЛИКИНО\nКД 8,9,10\nМЫ.С", "ЛИКИНО\n12 Этап ИЖС Коттеджы\nМЫ.С", "ЛИКИНО\n13 Этап Таунхаусы\nМЫ.С"),
        parts,
    ):
        ws.cell(row=mi.PROJECT_NAME_ROW, column=start, value=name)
        ws.cell(row=mi.ROW_BUILDING_CLASS, column=start, value="Жилая недвижимость (Комфорт)")
        ws.cell(row=mi.ROW_UNDERGROUND_AREA, column=start, value=under)
        ws.cell(row=mi.ROW_ABOVEGROUND_AREA, column=start, value=above)
    last = 17
    for row, value in ((mi.ROW_YEAR_SIGNED, datetime(2026, 9, 1)),
                       (mi.ROW_GENERAL_CONTRACTOR, 'ООО "КАРКАС МОНОЛИТ"'),
                       (mi.ROW_TOTAL_AREA, total_area)):
        ws.cell(row=row, column=5, value=value)
        ws.merge_cells(start_row=row, start_column=5, end_row=row, end_column=last)

    own = ["ДГП\nКД 8,9,10", "ДГП\nИЖС Коттеджы", "ДГП\nТаунхаусы"] if own_columns else ["ДГП", "ДГП", "ДГП"]
    headers = ["Объем", "Протокол ОУ", "Стоимость\nна 1 м²",
               own[0], "Стоимость\nна 1 м²", own[1], "Стоимость\nна 1 м²", own[2], "Стоимость\nна 1 м²",
               "ДГП", "Стоимость\nна 1 м²", "ДС", "Стоимость\nна 1 м²"]
    facade = [900.0, 5000.0, None, 1000.0, None, 3000.0, None, 2000.0, None, 6000.0, None, 600.0, None]
    total = [None, 5000.0, None, 1000.0, None, 3000.0, None, 2000.0, None, 6000.0, None, 600.0, None]
    for offset, (header, f, t) in enumerate(zip(headers, facade, total)):
        ws.cell(row=mi.ROW_VERSION_HEADER, column=5 + offset, value=header)
        ws.cell(row=first_row, column=5 + offset, value=f)
        ws.cell(row=total_row, column=5 + offset, value=t)
    return _save_and_reload(wb, tmp_path, "group.xlsx")


def test_objects_written_as_one_block_are_read_each_on_its_own(tmp_path):
    projects = master_import.parse_workbook(_group_workbook(tmp_path))

    by_name = {p["raw_name"]: p for p in projects}
    assert list(by_name) == [
        "ЛИКИНО / КД 8,9,10 / МЫ.С", "ЛИКИНО / 12 Этап ИЖС Коттеджы / МЫ.С",
        "ЛИКИНО / 13 Этап Таунхаусы / МЫ.С",
    ]
    kd, cottages, townhouses = by_name.values()
    # Своя общая площадь — подземная плюс надземная, их сумма сходится с общей.
    assert [p["passport"]["total_area_sqm"] for p in (kd, cottages, townhouses)] == [150.0, 200.0, 250.0]
    # Общие год и подрядчик — у каждого.
    for p in (kd, cottages, townhouses):
        assert p["passport"]["year_signed"] == "2026"
        assert p["passport"]["general_contractor"] == 'ООО "КАРКАС МОНОЛИТ"'
        assert p["passport"]["building_class"] == "Комфорт"
        assert p["passport"]["vat"] == "22%"
    # Своя цена — свой столбец «ДГП ...», не «Протокол ОУ» и не ДГП всей группы.
    assert [p["passport"]["contract_price_rub"] for p in (kd, cottages, townhouses)] == [1000.0, 3000.0, 2000.0]


def test_group_columns_are_split_by_each_objects_share(tmp_path):
    projects = master_import.parse_workbook(_group_workbook(tmp_path))

    kd = projects[0]["cost_table"]
    facade = kd["rows"][0]["values"]
    assert facade["ДГП"] == 1000.0
    # ДС и объём всей группы — в доле объекта в ДГП этой строки: 1000 из 6000.
    assert facade["ДС"] == pytest.approx(100.0)
    assert facade["Объем"] == pytest.approx(150.0)
    assert "Протокол ОУ" not in kd["columns"]
    lines = master_import.cost_increase_lines_from_cost_table(kd)
    assert [float(line.amount) for line in lines] == [pytest.approx(100.0)]


def test_a_shared_total_area_that_does_not_add_up_is_left_empty(tmp_path):
    projects = master_import.parse_workbook(_group_workbook(tmp_path, total_area=999.0))

    assert [p["passport"]["total_area_sqm"] for p in projects] == [None, None, None]


def test_a_shared_block_without_own_columns_is_read_as_before(tmp_path):
    projects = master_import.parse_workbook(_group_workbook(tmp_path, own_columns=False))

    # Делить стоимость не по чему — группа читается по обычным правилам.
    assert projects[0]["passport"]["total_area_sqm"] == 600.0
    assert projects[1]["passport"]["total_area_sqm"] is None


def _quantity_table(rows):
    return {"columns": ["Объем", "ДГП"], "rows": [
        {"number": number, "label": label, "values": {"Объем": volume, "ДГП": 1.0}}
        for number, label, volume in rows
    ]}


def test_quantities_from_cost_table_read_each_kind_of_works_own_объем():
    table = _quantity_table([
        ("2", "Подготовительные работы и содержание площадки", "34 мес в тч ЗОС"),
        ("2.1", "Банковская гарантия на авансовые платежи", "да"),
        ("5", "Ж/Б конструкции", 48526.71),
        ("6", "Металлические конструкции", 204.2),
        ("9", "Кровли", 10264.5),
        ("13", "Благоустройство", "да"),
        (None, "Итого СМР, руб. с НДС с 22%", 1.0),
    ])

    quantities = master_import.quantities_from_cost_table(table)

    assert quantities["preparation"] == 34.0
    assert quantities["concrete"] == 48526.71
    assert quantities["roof"] == 10264.5
    assert "landscaping" not in quantities


def test_rebar_coefficient_is_read_from_its_labelled_row(tmp_path):
    # «Коэфицент арматуры (средний)» стоит ниже таблицы стоимостей, на
    # разных строках в разных файлах; значение — в столбце сразу за началом
    # блока объекта.
    row = master_import.FIRST_COST_ROW
    wb = _portfolio_workbook(
        [(row, "5", "Ж/Б конструкции")],
        [
            ("Первый", {master_import.ROW_TOTAL_AREA: 100.0}, ["Объем", "ДГП"], {row: [1, 200.0]}),
            ("Второй", {master_import.ROW_TOTAL_AREA: 100.0}, ["Объем", "ДГП"], {row: [1, 300.0]}),
        ],
    )
    ws = wb.active
    rebar_row = row + 20
    ws.cell(row=rebar_row, column=master_import.LABEL_COLUMN, value="Коэфицент арматуры (средний)")
    first_start = master_import.LABEL_COLUMN + 2
    ws.cell(row=rebar_row, column=first_start + 1, value=165.41)

    first, second = master_import.parse_workbook(_save_and_reload(wb, tmp_path))

    assert first["passport"]["rebar_coefficient_avg"] == 165.41
    assert "rebar_coefficient_avg" not in second["passport"]


def test_rebar_coefficient_does_not_overwrite_a_hand_typed_one(tmp_path):
    from app import passport as passport_module

    slug = storage.create_project(tmp_path, "BELL")
    path = storage.passport_path(tmp_path, slug)
    data = passport_module.build_passport("BELL")
    data["rebar_coefficient_avg"] = 195.0
    passport_module.save_passport(data, path)
    parsed = [{
        "raw_name": "BELL", "name_candidates": ["BELL"],
        "passport": {"rebar_coefficient_avg": 150.0},
        "cost_table": {"columns": [], "rows": []},
    }]

    master_import.apply_import(tmp_path, parsed)

    assert passport_module.load_passport(path)["rebar_coefficient_avg"] == 195.0
