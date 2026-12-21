from app import lbm_compare


def _item(name, price, section="Инженерные системы", maker="", currency="RUB"):
    return {"name": name, "price": price, "section": section, "maker": maker,
            "currency": currency, "unit": "руб/компл"}


def _side(name, items, vats=(22,)):
    return {"name": name, "lbm": items, "lbm_vats": list(vats)}


def test_sections_go_to_their_lines():
    assert lbm_compare.work_key("Лифты") == "lifts"
    assert lbm_compare.work_key("Инженерные системы") == "utilities"
    assert lbm_compare.work_key("Устройство фасадов (Все цены на стекло основаны на евро)") == "facade"
    assert lbm_compare.work_key("Отделка") == "finishing"
    assert lbm_compare.work_key("Несущие конструкции здания") == "concrete"
    assert lbm_compare.work_key("Благоустройство и наружное освещение") == "landscaping"
    assert lbm_compare.work_key("Что-то своё") is None


def test_same_material_differently_named_is_matched():
    same = [
        ("СУСС", "Система усиления сотовой связи(СУСС)"),
        ("Шинопровод (вся система)", "Шинопровод"),
        ("Лифты (Материалы+Работы)", "Лифты (Материал+Работ)"),
        ("Чиллер с водяным охлаждением", "Холодильная машина, с водяным охлаждением"),
        ("Драйкулер", "Выносной сухой охладитель"),
        ("Kанальны вентиляторы", "Вентустановки моноблок"),
    ]
    for one, other in same:
        assert lbm_compare.kind(one)[0] == lbm_compare.kind(other)[0], (one, other)
    assert lbm_compare.kind("Обрамления лифтового портала")[0] != lbm_compare.kind("Лифты")[0]
    assert lbm_compare.kind("Клапаны огнезадерживающие/дымоудаления")[0] != \
        lbm_compare.kind("Вентиляторы подпорные и дымоудаления")[0]


def test_only_shared_materials_and_sums_of_one_kind():
    obj = _side("А", [
        _item("Вентустановки моноблок", 20_000_000, maker="Shuft"),
        _item("Kанальны вентиляторы", 5_000_000, maker="Shuft"),
        _item("Чиллер", 90_000_000),
        _item("Лифты", 500_000_000, section="Лифты"),
    ])
    base = _side("Б", [
        _item("Вентустановки моноблок, Kанальны вентиляторы", 20_000_000, maker="Shuft"),
    ])

    result = lbm_compare.compare("utilities", obj, base)

    assert result["title"] == "Применяемый материал"
    assert [line["label"] for line in result["lines"]] == ["Вентустановки и канальные вентиляторы"]
    line = result["lines"][0]
    assert line["text"] == "25,0 млн ₽ (2 поз.) против 20,0 млн ₽ за компл. (+25 %)"
    assert line["makers"] == "Shuft у обоих"
    assert result["note"] is None
    assert [side["name"] for side in result["only"]] == ["А"]  # чиллер только у А
    assert result["only"][0]["lines"][0]["text"] == "90,0 млн ₽ за компл."
    lifts = lbm_compare.compare("lifts", obj, base)             # лифты только у А
    assert lifts["lines"] == [] and lifts["only"][0]["name"] == "А"
    assert lbm_compare.as_text(lifts) == ""                     # в выгрузку не идёт
    assert lbm_compare.compare("roof", obj, base) is None


def test_different_currencies_and_vats_are_not_mixed():
    obj = _side("А", [_item("Наружный блок", 4083, currency="USD")], vats=(20,))
    base = _side("Б", [_item("Наружный блок", 300_000)], vats=(22,))

    result = lbm_compare.compare("utilities", obj, base)

    assert result["lines"][0]["text"] == "4 083 $ против 300 000 ₽ за компл."
    assert "НДС 20 % у «А» и 22 % у «Б»" in result["note"]
    assert "Применяемый материал:" in lbm_compare.as_text(result)
