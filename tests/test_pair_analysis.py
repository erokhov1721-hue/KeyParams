import pytest

from app import pair_analysis


def _side(name, area, costs, quantities=None):
    return {"slug": name, "name": name, "area": area, "costs": costs,
            "quantities": quantities or {}, "notes": []}


def _row(result, key):
    return next(row for row in result["rows"] if row["key"] == key)


def test_difference_splits_exactly_into_project_and_price():
    # Объект: кровли 0,2 м² на м² по 1 000 ₽ = 200 ₽/м².
    # База:   кровли 0,1 м² на м² по   800 ₽ =  80 ₽/м².
    obj = _side("Тушино", 1000.0, {"roof": 200_000.0}, {"roof": 200.0})
    base = _side("СБ6", 2000.0, {"roof": 160_000.0}, {"roof": 200.0})

    row = _row(pair_analysis.build(obj, base), "roof")

    assert row["diff_per_sqm"] == pytest.approx(120.0)
    assert row["volume_effect"] == pytest.approx(80.0)    # (0,2 − 0,1) × 800
    assert row["price_effect"] == pytest.approx(40.0)     # 0,2 × (1000 − 800)
    assert "Кровли на 1 м² здания: 0,20 против 0,10 м²" in row["explanation"]
    assert "+80 ₽/м²" in row["explanation"] and "+40 ₽/м²" in row["explanation"]


def test_work_only_one_object_has_is_named_not_split():
    obj = _side("Тушино", 1000.0, {"roof": 100.0})
    base = _side("СБ6", 1000.0, {})

    row = _row(pair_analysis.build(obj, base), "roof")

    assert row["explanation"] == "Есть только у «Тушино»."
    assert row["volume_effect"] is None and row["price_effect"] is None


def test_without_a_quantity_on_both_sides_the_difference_stays_unsplit():
    obj = _side("Тушино", 1000.0, {"roof": 2000.0}, {"roof": 10.0})
    base = _side("СБ6", 1000.0, {"roof": 1000.0})

    result = pair_analysis.build(obj, base)
    row = _row(result, "roof")

    assert row["volume_effect"] is None
    assert "не у обоих" in row["explanation"]
    assert result["totals"][-1]["rest"] == pytest.approx(1.0)


def test_whole_area_work_is_all_price():
    obj = _side("Тушино", 1000.0, {"utilities": 30_000.0})
    base = _side("СБ6", 1000.0, {"utilities": 20_000.0})

    row = _row(pair_analysis.build(obj, base), "utilities")

    assert row["volume_effect"] == 0.0
    assert row["price_effect"] == pytest.approx(10.0)


def test_without_an_area_nothing_is_per_sqm_and_nothing_breaks():
    obj = _side("Тушино", None, {"roof": 100.0}, {"roof": 10.0})
    base = _side("СБ6", 1000.0, {"roof": 100.0}, {"roof": 10.0})

    result = pair_analysis.build(obj, base)

    assert _row(result, "roof")["diff_display"] == "—"
    assert "Площадь не указана" in result["summary"]


def test_months_and_pieces_read_per_ten_thousand_square_metres():
    obj = _side("Тушино", 80_000.0, {"preparation": 1_600_000.0}, {"preparation": 34.0})
    base = _side("СБ6", 126_000.0, {"preparation": 2_100_000.0}, {"preparation": 33.0})

    row = _row(pair_analysis.build(obj, base), "preparation")

    assert row["coef_unit"] == "мес на 10 000 м²"
    assert "Срок: 34 против 33 мес на площади 80 000 против 126 000 м² (на 1 м² здания +" in row["explanation"]
    assert row["volume_effect"] + row["price_effect"] == pytest.approx(row["diff_per_sqm"])


def test_totals_and_summary():
    obj = _side("Тушино", 1000.0, {
        "roof": 200_000.0, "rd": 10_000.0, "shell_core": 5_000.0,
    }, {"roof": 200.0})
    base = _side("СБ6", 1000.0, {"roof": 100_000.0, "rd": 10_000.0}, {"roof": 100.0})

    result = pair_analysis.build(obj, base)
    smr, smr_rd, everything = result["totals"]

    assert smr["diff_per_sqm"] == pytest.approx(100.0)
    assert smr_rd["diff_per_sqm"] == pytest.approx(100.0)
    assert everything["diff_per_sqm"] == pytest.approx(105.0)
    assert everything["volume_effect"] == pytest.approx(100.0)
    assert everything["rest"] == pytest.approx(5.0)
    assert result["summary"].startswith("«Тушино» дороже «СБ6» на 105 ₽/м²")


def test_volumes_far_apart_are_flagged_not_split():
    # 907 м³ против 95 810 м³ котлована — разные единицы, а не проект.
    obj = _side("Тушино", 80_000.0, {"excavation": 44_000_000.0}, {"excavation": 907.0})
    base = _side("СБ6", 126_000.0, {"excavation": 293_000_000.0}, {"excavation": 95_810.0})

    row = _row(pair_analysis.build(obj, base), "excavation")

    assert row["volume_effect"] is None
    assert row["explanation"].startswith("Объёмы несопоставимы: 907 против 95 810 м³")


def test_one_kind_of_work_narrows_the_table_and_the_summary():
    obj = _side("Тушино", 1000.0, {"roof": 200_000.0, "facade": 900_000.0}, {"roof": 200.0})
    base = _side("СБ6", 1000.0, {"roof": 100_000.0, "facade": 100_000.0}, {"roof": 100.0})

    result = pair_analysis.build(obj, base, work_keys=["roof"])

    assert [row["key"] for row in result["rows"]] == ["roof"]
    assert len(result["totals"]) == 1
    assert result["totals"][0]["diff_per_sqm"] == pytest.approx(100.0)
    assert result["summary"].startswith("«Тушино» дороже «СБ6» на 100 ₽/м²")


def test_several_kinds_of_work_keep_their_order_and_one_total():
    costs = {"roof": 200_000.0, "facade": 900_000.0, "concrete": 50_000.0}
    obj = _side("Тушино", 1000.0, costs)
    base = _side("СБ6", 1000.0, {key: 100_000.0 for key in costs})

    result = pair_analysis.build(obj, base, work_keys=["roof", "facade"])

    keys = [row["key"] for row in result["rows"]]
    # В порядке видов работ сметы, а не в порядке галочек.
    assert keys == [key for key in pair_analysis.estimate_sections.CATEGORY_KEYS
                    if key in ("roof", "facade")]
    assert len(result["totals"]) == 1
    assert result["totals"][0]["label"] == "Итого по выбранным видам работ"
    assert result["totals"][0]["diff_per_sqm"] == pytest.approx(900.0)


def test_concrete_carries_the_rebar_coefficient_line():
    obj = _side("Тушино", 1000.0, {"concrete": 600_000.0}, {"concrete": 10.0})
    base = _side("СБ6", 1000.0, {"concrete": 500_000.0}, {"concrete": 10.0})
    obj["rebar"], base["rebar"] = 185.0, 163.0

    row = _row(pair_analysis.build(obj, base), "concrete")

    assert row["extra"]["object_display"] == "185"
    assert row["extra"]["diff_display"] == "+22 кг/м³"
    assert "185 против 163 кг/м³ (+13 %)" in row["extra"]["explanation"]


def test_rebar_line_shows_even_without_a_coefficient():
    obj = _side("Тушино", 1000.0, {"concrete": 600_000.0, "roof": 1.0})
    base = _side("СБ6", 1000.0, {"concrete": 500_000.0})

    result = pair_analysis.build(obj, base)

    assert _row(result, "concrete")["extra"]["explanation"] == "Коэффициент не указан у «Тушино» и «СБ6»."
    assert _row(result, "roof")["extra"] is None


def test_facade_carries_the_facade_coefficient_line():
    obj = _side("Тушино", 1000.0, {"facade": 600_000.0}, {"facade": 610.0})
    base = _side("СБ6", 1000.0, {"facade": 500_000.0}, {"facade": 550.0})
    obj["facade_coef"], base["facade_coef"] = 0.61, 0.55

    row = _row(pair_analysis.build(obj, base), "facade")

    assert row["extra"]["label"] == "Коэффициент фасада за общую площадь по СП, м²(фас)/м²"
    assert row["extra"]["object_display"] == "0,61"
    assert row["extra"]["diff_display"] == "+0,06"
    assert "0,61 против 0,55" in row["extra"]["explanation"]
    assert "(+11 %)" in row["extra"]["explanation"]


def test_facade_coefficient_line_shows_even_without_a_value():
    obj = _side("Тушино", 1000.0, {"facade": 600_000.0, "concrete": 1.0})
    base = _side("СБ6", 1000.0, {"facade": 500_000.0})

    result = pair_analysis.build(obj, base)

    assert _row(result, "facade")["extra"]["explanation"] == "Коэффициент не указан у «Тушино» и «СБ6»."
    assert _row(result, "concrete")["extra"]["label"].startswith("Коэффициент арматуры")


def test_difference_cells_carry_hints_with_the_rows_own_numbers():
    obj = _side("Тушино", 1000.0, {"roof": 200_000.0}, {"roof": 200.0})
    base = _side("СБ6", 2000.0, {"roof": 160_000.0}, {"roof": 200.0})

    result = pair_analysis.build(obj, base)
    tips = _row(result, "roof")["tips"]

    assert "200 − 80 = +120 ₽/м²" in tips["total"]
    assert "(0,20 − 0,10) м² × 800 ₽ = +80 ₽/м²" in tips["volume"]
    assert "0,20 м² × (1 000 ₽ − 800 ₽) = +40 ₽/м²" in tips["price"]
    assert "сумма столбца «Проект»" in result["totals"][0]["tips"]["volume"]
