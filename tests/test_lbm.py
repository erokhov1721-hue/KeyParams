import io

import openpyxl
import pytest

from app import lbm


def _workbook(rows, title="ЛБМ", extra_sheets=()):
    wb = openpyxl.Workbook()
    for name, sheet_rows in extra_sheets:
        ws = wb.create_sheet(name, 0)
        for row in sheet_rows:
            ws.append(row)
    ws = wb.active if not extra_sheets else wb.worksheets[-1]
    ws.title = title
    for row in rows:
        ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


_HEAD = [None, "№", "НАИМЕНОВАНИЕ", "ПРОИЗВОДИТЕЛЬ / МАРКА / ДОП.ИНФО",
         "ЦЕНА МАТЕРИАЛА\n(Fixed Price)", "Ед. изм.", "ИСТОЧНИК ОПРЕДЕЛЕНИЯ ЦЕНЫ"]


def test_only_kompl_positions_with_their_numbered_sections():
    data = _workbook([
        [None, "ДАТА ФИКСАЦИИ СТОИМОСТИ МАТЕРИАЛОВ: 01.02.2024"],
        _HEAD,
        [None, "5", "Лифты"],
        [None, "5.1", "Лифты (Материалы+Работы)", None, 620_000_000, "компл", "включая работы"],
        [None, "6", "Инженерные системы"],
        [None, "6.1", "Основное оборудование электрических систем"],
        [None, "6.1.1", "Шинопровод (вся система)", "EAE", 8_301_433.58, "руб/компл"],
        [None, "6.1.2", "Кабель 5х35", None, 1200, "руб./м"],
        [None, "6.1.3", "Комплект шлагбаума", None, 108_455, "руб/шт"],
        [None, "Примечание:"],
        [None, "7.1", "После примечания", None, 1, "компл"],
    ])

    parsed = lbm.read(data, "Объект_LBM_22%_01012026.xlsx")

    assert parsed["date"] == "01.02.2024"
    assert parsed["vat"] == 22
    assert [item["name"] for item in parsed["items"]] == [
        "Лифты (Материалы+Работы)", "Шинопровод (вся система)",
    ]
    lifts, busbar = parsed["items"]
    assert (lifts["section"], lifts["subsection"]) == ("Лифты", "")
    assert lifts["comment"] == "включая работы"
    assert busbar["section"] == "Инженерные системы"
    assert busbar["subsection"] == "Основное оборудование электрических систем"
    assert busbar["maker"] == "EAE"
    assert busbar["price"] == pytest.approx(8_301_433.58)
    assert busbar["currency"] == "RUB"


def test_unnumbered_headings_and_usd_prices():
    data = _workbook([
        _HEAD,
        [None, None, "Инженерные системы"],
        [None, None, "Наружный блок AVWT-76", None, 4083, "USD/компл", "Hisense"],
        [None, None, "Насосы"],
        [None, None, "Насосы Водоснабжение", "Wilo", 2_957_233.02, "руб./компл"],
        [None, None, "Отделка"],
        [None, None, "Отделка паркинга"],
        [None, None, "Навигация", None, 2_000_000, "руб/компл"],
    ])

    items = lbm.read(data)["items"]

    assert items[0]["currency"] == "USD"
    assert (items[0]["section"], items[0]["subsection"]) == ("Инженерные системы", "")
    assert (items[1]["section"], items[1]["subsection"]) == ("Инженерные системы", "Насосы")
    # «Отделка паркинга» — подраздел отделки, а не новый верхний раздел.
    assert (items[2]["section"], items[2]["subsection"]) == ("Отделка", "Отделка паркинга")


def test_nested_subsections_keep_their_parent():
    data = _workbook([
        _HEAD,
        [None, "4", "Отделка"],
        [None, "4.1", "Паркинг"],
        [None, "4.1.6", "Навигация"],
        [None, None, "Навигация (на секцию)", None, 254_166.67, "руб/компл"],
        [None, "4.2", "Лобби"],
        [None, "4.2.6", "Навигация"],
        [None, None, "Навигация по проекту", None, 305_000, "руб/компл"],
    ])

    items = lbm.read(data)["items"]

    assert [item["subsection"] for item in items] == ["Паркинг → Навигация", "Лобби → Навигация"]


def test_currency_column_and_two_price_columns_take_the_first_price():
    head = [None, "№", "НАИМЕНОВАНИЕ", "ПРОИЗВОДИТЕЛЬ", "ЦЕНА МАТЕРИАЛА НДС 22%",
            "ЦЕНА МАТЕРИАЛА НДС 20%", "Валюта", "Ед. изм."]
    data = _workbook([
        head,
        [None, "5", "Лифты"],
        [None, "5.1", "Лифты", None, 532_679_116.53, 523_946_672, "RUB", "руб/компл"],
    ])

    item = lbm.read(data)["items"][0]

    assert item["price"] == pytest.approx(532_679_116.53)
    assert item["unit"] == "руб/компл"


def test_a_sheet_without_material_prices_is_skipped():
    protocol = [[None, "№ п/п", "Наименование", None, "Условия"], [None, 1, "Аванс", None, "20 %"]]
    data = _workbook(
        [_HEAD, [None, "5", "Лифты"], [None, "5.1", "Лифты", None, 1, "компл"]],
        title="Лист Базовой стоимости", extra_sheets=[("Протокол ОУ", protocol)],
    )

    parsed = lbm.read(data)

    assert parsed["sheet"] == "Лист Базовой стоимости"
    assert len(parsed["items"]) == 1


def test_not_an_lbm_file_is_refused():
    data = _workbook([["Просто", "таблица"], [1, 2]])

    with pytest.raises(lbm.LbmError):
        lbm.read(data)


def test_save_list_and_delete(tmp_path):
    from app import storage

    slug = "obj"
    storage.raw_dir(tmp_path, slug).mkdir(parents=True)
    data = _workbook([_HEAD, [None, "5", "Лифты"], [None, "5.1", "Лифты", None, 1, "компл"]])

    lbm.save(tmp_path, slug, "C:\\fakepath\\1.Объект_LBM_20%_01012025.xlsx", data)
    lbm.save(tmp_path, slug, "2.Объект_LBM_20%_01012025.xlsx", data)

    files = lbm.files(tmp_path, slug)
    assert [f["name"] for f in files] == [
        "1.Объект_LBM_20%_01012025.xlsx", "2.Объект_LBM_20%_01012025.xlsx",
    ]
    assert files[0]["vat"] == 20 and len(files[0]["items"]) == 1

    assert lbm.delete(tmp_path, slug, "1.Объект_LBM_20%_01012025.xlsx") is True
    assert [f["name"] for f in lbm.files(tmp_path, slug)] == ["2.Объект_LBM_20%_01012025.xlsx"]
    # Путь в имени не выводит за папку ЛБМ.
    assert lbm.safe_filename("../../passport.json") == "passport.json"
