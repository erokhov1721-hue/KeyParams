from decimal import Decimal

from app import cost_increase, investor_summary, predicted_increase


def _report(rows, estimate=None):
    """A cost-increase report built from ready-made (name, было, стало)
    rows, the same way tests/test_comparison.py does it — through the real
    ``cost_increase.build_report`` rather than a hand-built fake, so this
    module's tests move if the increase calculation ever does.
    """
    lines = [cost_increase.Line(name, was, now) for name, was, now in rows]
    return cost_increase.build_report(lines, estimate)


def _predicted_report(rows):
    """A predicted-increase report from ready-made (name, amount) rows,
    through the real ``predicted_increase.build_report`` for the same
    reason ``_report`` above uses the real ``cost_increase.build_report``.
    """
    lines = [predicted_increase.Line(name, Decimal(str(amount))) for name, amount in rows]
    return predicted_increase.build_report(lines)


def test_estimate_is_the_sum_of_its_sections():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0, "facade": 300.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
    )
    assert table["rows"][0]["estimate"] == 400.0


def test_missing_estimate_is_a_dash_not_zero():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
    )
    row = table["rows"][0]
    assert row["estimate"] is None
    assert row["estimate_display"] == "—"


def test_completed_flag_comes_from_completed_by_slug():
    table = investor_summary.build_table(
        ["a", "b"], {"a": "Объект А", "b": "Объект Б"},
        estimate_totals_by_slug={"a": {}, "b": {}},
        cost_increase_reports_by_slug={"a": None, "b": None},
        predicted_increase_by_slug={},
        completed_by_slug={"a": True},
    )
    rows_by_slug = {row["slug"]: row for row in table["rows"]}
    assert rows_by_slug["a"]["completed"] is True
    assert rows_by_slug["b"]["completed"] is False


def test_completed_defaults_to_false_without_completed_by_slug():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
    )
    assert table["rows"][0]["completed"] is False


def test_total_completed_sums_only_the_completed_rows():
    table = investor_summary.build_table(
        ["a", "b"], {"a": "Объект А", "b": "Объект Б"},
        estimate_totals_by_slug={"a": {"roof": 100.0}, "b": {"roof": 300.0}},
        cost_increase_reports_by_slug={"a": None, "b": None},
        predicted_increase_by_slug={},
        completed_by_slug={"a": True, "b": False},
    )
    assert table["total"]["estimate_display"] == "400 ₽"
    assert table["total"]["count"] == 2
    assert table["total_completed"]["estimate_display"] == "100 ₽"
    assert table["total_completed"]["count"] == 1


def test_total_completed_is_empty_without_any_completed_projects():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
    )
    assert table["total_completed"]["count"] == 0
    assert table["total_completed"]["estimate_display"] == "—"


def test_predicted_overrun_comes_straight_from_the_predicted_increase_map():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={"a": 500.0},
    )
    assert table["rows"][0]["predicted"] == 500.0


def test_object_with_no_predicted_increase_file_gets_a_dash():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
    )
    assert table["rows"][0]["predicted"] is None


def test_signed_overrun_is_the_reports_total_delta_against_the_estimate():
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
    )
    assert table["rows"][0]["signed"] == 30.0


def test_no_cost_increase_file_is_a_dash():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
    )
    assert table["rows"][0]["signed"] is None


def test_report_not_measured_against_an_estimate_is_a_dash_not_a_misleading_delta():
    # No estimate_totals passed to _report -> from_estimate is False, the
    # report's own delta is against "было", not comparable to the other
    # objects' figures.
    report = _report([("Кровля", 100.0, 130.0)])
    assert report.from_estimate is False
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
    )
    assert table["rows"][0]["signed"] is None


def test_total_cost_is_estimate_plus_signed_plus_predicted():
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={"a": 50.0},
    )
    # смета 100 + подписанное 30 (130 против сметы 100) + прогноз 50
    assert table["rows"][0]["total_cost"] == 180.0


def test_total_cost_without_a_missing_increase_file_is_still_known():
    # Нет файла прогноза — итог всё равно есть: смета плюс то, что известно.
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
    )
    assert table["rows"][0]["total_cost"] == 130.0


def test_total_cost_is_a_dash_without_an_estimate():
    # Итоговая стоимость — смета плюс удорожание. Без сметы одно удорожание
    # итоговой стоимостью не является: 50 ₽ прогноза — не цена объекта.
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={"a": 50.0},
    )
    row = table["rows"][0]
    assert row["predicted"] == 50.0
    assert row["total_cost"] is None
    assert row["total_cost_display"] == "—"
    assert row["total_per_sqm"] is None


def test_portfolio_percent_ignores_increase_of_objects_without_an_estimate():
    # X: смета 100, удорожания нет. Y: сметы нет, прогноз 50. Прогноз Y не
    # может лечь на смету X — по портфелю удорожание 0%, а не «+50%».
    table = investor_summary.build_table(
        ["x", "y"], {"x": "X", "y": "Y"},
        estimate_totals_by_slug={"x": {"roof": 100.0}, "y": None},
        cost_increase_reports_by_slug={"x": None, "y": None},
        predicted_increase_by_slug={"x": None, "y": 50.0},
    )
    evt = table["total"]["estimate_vs_total"]
    assert evt["percent"] == 0.0
    assert evt["total_cost_display"] == "100 ₽"


def test_total_cost_is_a_dash_when_nothing_at_all_is_known():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
    )
    assert table["rows"][0]["total_cost"] is None
    assert table["rows"][0]["total_cost_display"] == "—"


def test_rows_are_sorted_by_project_name():
    table = investor_summary.build_table(
        ["b", "a"], {"a": "Аист", "b": "Берёза"},
        estimate_totals_by_slug={"a": {}, "b": {}},
        cost_increase_reports_by_slug={"a": None, "b": None},
        predicted_increase_by_slug={},
    )
    assert [row["slug"] for row in table["rows"]] == ["a", "b"]


def test_total_row_sums_only_known_values_and_counts_them():
    table = investor_summary.build_table(
        ["a", "b"], {"a": "А", "b": "Б"},
        estimate_totals_by_slug={"a": {"roof": 100.0}, "b": {}},
        cost_increase_reports_by_slug={"a": None, "b": None},
        predicted_increase_by_slug={"a": 10.0, "b": 20.0},
    )
    total = table["total"]
    assert total["count"] == 2
    assert total["estimate_count"] == 1
    assert total["estimate_display"] == "100 ₽"
    assert total["predicted_count"] == 2
    assert total["predicted_display"] == "30 ₽"
    # У Б нет сметы — итоговой стоимости у него нет, в сумму идёт только А.
    assert total["total_cost_count"] == 1
    assert total["total_cost_display"] == "110 ₽"


def test_total_row_is_a_dash_when_nothing_is_known_for_that_column():
    table = investor_summary.build_table(
        ["a"], {"a": "А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
    )
    total = table["total"]
    assert total["estimate_display"] == "—"
    assert total["estimate_count"] == 0


def test_empty_project_list_gives_an_empty_table():
    table = investor_summary.build_table(
        [], {}, estimate_totals_by_slug={}, cost_increase_reports_by_slug={},
        predicted_increase_by_slug={},
    )
    assert table["rows"] == []
    assert table["total"]["count"] == 0


# --- разделы, которые дорожают по прогнозируемому удорожанию ---

def test_increasing_sections_lists_only_sections_that_got_dearer():
    # Прогноз уже сам по себе — сумма удорожания по разделу, а не пара
    # «было»/«стало»: отрицательная сумма (например, оптимизация по фасаду)
    # это единственный способ у раздела в предсказании не быть подорожавшим.
    predicted = _predicted_report([("Кровля", 30.0), ("Фасадные работы", -10.0)])
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0, "facade": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={},
    )
    sections = table["rows"][0]["increasing_sections"]

    assert len(sections) == 1
    assert sections[0]["label"] == "Кровли"
    assert sections[0]["estimate_display"] == "100 ₽"
    assert sections[0]["current_display"] == "130 ₽"
    assert sections[0]["per_sqm_display"] == "—"
    assert sections[0]["percent_display"] == "+30,0 %"


def test_increasing_sections_follow_the_estimates_own_order():
    # Порядок — как разделы идут в самой смете, сверху вниз, а не по
    # проценту или сумме удорожания: фасад подорожал сильнее, но в смете
    # кровля стоит выше.
    predicted = _predicted_report([("Кровля", 10.0), ("Фасадные работы", 200.0)])

    def labels_for(estimate):
        table = investor_summary.build_table(
            ["a"], {"a": "Объект А"},
            estimate_totals_by_slug={"a": estimate},
            cost_increase_reports_by_slug={"a": None},
            predicted_increase_by_slug={},
            predicted_increase_reports_by_slug={"a": predicted},
            area_by_slug={},
        )
        return [s["label"] for s in table["rows"][0]["increasing_sections"]]

    assert labels_for({"roof": 100.0, "facade": 100.0}) == ["Кровли", "Фасад"]
    assert labels_for({"facade": 100.0, "roof": 100.0}) == ["Фасад", "Кровли"]


def test_increasing_sections_put_sections_missing_from_the_estimate_last():
    # Раздела нет в смете вовсе — ему нет места в её порядке; он идёт после
    # разделов сметы.
    predicted = _predicted_report([("Фасадные работы", 300.0), ("Кровля", 50.0)])
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},  # facade: nothing in the estimate
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={},
    )
    labels = [s["label"] for s in table["rows"][0]["increasing_sections"]]

    assert labels == ["Кровли", "Фасад"]


def test_sections_missing_from_the_estimate_keep_the_standard_order():
    # Несколько разделов, которых в смете нет, — между собой в обычном
    # порядке разделов сметы (фасад выше благоустройства), а не в порядке
    # строк файла удорожания.
    predicted = _predicted_report(
        [("Благоустройство, дороги", 10.0), ("Фасадные работы", 10.0), ("Кровля", 10.0)],
    )
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={},
    )
    labels = [s["label"] for s in table["rows"][0]["increasing_sections"]]

    assert labels[0] == "Кровли"
    assert labels.index("Фасад") < labels.index("Благоустройство")


def test_increasing_sections_show_cost_per_square_metre():
    predicted = _predicted_report([("Кровля", 30.0)])
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={"a": 2.0},
    )
    section = table["rows"][0]["increasing_sections"][0]

    # 100 + 30 = 130 ₽ за 2 м² -> 65 ₽/м²
    assert section["per_sqm_display"] == "65"


def test_a_section_new_to_the_estimate_is_named_new_work_not_a_dash():
    predicted = _predicted_report(
        [("Кровля", 10.0), ("Благоустройство, дороги", 5_000_000.0)],
    )
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={},
    )
    sections = {s["label"]: s for s in table["rows"][0]["increasing_sections"]}

    assert sections["Благоустройство"]["percent_display"] == "новые работы"


def test_neither_file_means_no_increasing_sections():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": None},
        area_by_slug={},
    )
    assert table["rows"][0]["increasing_sections"] == []
    assert table["rows"][0]["has_increase_data"] is False


def test_a_predicted_file_marks_the_object_as_having_data():
    predicted = _predicted_report([("Кровля", 30.0)])
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={},
    )
    assert table["rows"][0]["has_increase_data"] is True


def test_a_signed_file_without_a_predicted_one_still_lists_increasing_sections():
    # Объект вроде Veer: файл удорожания загружен, прогнозируемого — нет.
    # Карточка деталей должна показывать раздел, который подорожал по
    # подписанному файлу, а не молчать, будто данных вообще нет.
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": None},
        area_by_slug={},
    )
    row = table["rows"][0]
    assert row["has_increase_data"] is True
    sections = row["increasing_sections"]
    assert len(sections) == 1
    assert sections[0]["label"] == "Кровли"
    assert sections[0]["current_display"] == "130 ₽"
    assert sections[0]["percent_display"] == "+30,0 %"


def test_a_signed_file_without_an_estimate_does_not_count_toward_increasing_sections():
    # Без сметы «стало» подписанного файла сравнивается само с собой
    # («было»/«стало»), а не со сметой — той же базой, что и у прогноза.
    # Смешивать эту дельту с прогнозной значило бы складывать разное как одно.
    report = _report([("Кровля", 100.0, 130.0)], estimate=None)
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": None},
        area_by_slug={},
    )
    row = table["rows"][0]
    assert row["has_increase_data"] is False
    assert row["increasing_sections"] == []


def test_signed_and_predicted_increase_combine_on_the_same_section():
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    predicted = _predicted_report([("Кровля", 20.0)])
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={},
    )
    sections = table["rows"][0]["increasing_sections"]

    assert len(sections) == 1
    # 30 подписанных + 20 прогноза против сметы в 100 -> 150, +50 %.
    assert sections[0]["current_display"] == "150 ₽"
    assert sections[0]["percent_display"] == "+50,0 %"
    # Каждая цифра ещё и порознь — как в таблице объектов, только по разделу.
    assert sections[0]["estimate_display"] == "100 ₽"
    assert sections[0]["signed_display"] == "30 ₽"
    assert sections[0]["predicted_display"] == "20 ₽"


def test_increasing_sections_show_signed_and_predicted_per_sqm_separately():
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    predicted = _predicted_report([("Кровля", 20.0)])
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={"a": 2.0},
    )
    section = table["rows"][0]["increasing_sections"][0]

    # смета 100/2 -> 50; подписанное 30/2 -> 15; прогноз 20/2 -> 10.
    assert section["estimate_per_sqm_display"] == "50"
    assert section["signed_per_sqm_display"] == "15"
    assert section["predicted_per_sqm_display"] == "10"


def test_increasing_section_with_no_signed_file_shows_a_dash_not_zero():
    # Файла удорожания вовсе нет — «подписанное» по разделу неизвестно, а не
    # ноль: ноль означало бы «файл есть и в нём для этого раздела пусто».
    predicted = _predicted_report([("Кровля", 30.0)])
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={},
    )
    section = table["rows"][0]["increasing_sections"][0]

    assert section["signed_display"] == "—"
    assert section["signed_per_sqm_display"] == "—"


def test_increasing_section_untouched_by_the_signed_file_is_a_zero_not_a_dash():
    # Файл удорожания есть и сравним со сметой, но про раздел «Благоустройство»
    # ничего не говорит (в нём нет такой строки, и в смете раздела тоже нет) —
    # по нему ноль подписанного удорожания, а не «неизвестно».
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    predicted = _predicted_report(
        [("Кровля", 10.0), ("Благоустройство, дороги", 50.0)],
    )
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
        predicted_increase_reports_by_slug={"a": predicted},
        area_by_slug={},
    )
    sections = {s["label"]: s for s in table["rows"][0]["increasing_sections"]}

    assert sections["Благоустройство"]["signed_display"] == "0 ₽"


# --- смета против итоговой стоимости ---

def test_estimate_vs_total_is_an_overrun_when_the_total_is_bigger():
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={"a": 50.0},
    )
    evt = table["rows"][0]["estimate_vs_total"]

    # смета 100, подписанное 30, прогноз 50 -> итог 180, перерасход 80 (+80%)
    assert evt["overrun_display"] == "+80 ₽"
    assert evt["percent_display"] == "+80,0 %"
    assert evt["is_overrun"] is True
    assert evt["is_savings"] is False


def test_estimate_vs_total_is_savings_when_the_total_is_smaller():
    report = _report([("Кровля", 100.0, 60.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
    )
    evt = table["rows"][0]["estimate_vs_total"]

    # смета 100, подписанное −40 -> итог 60, экономия 40 (−40%)
    assert evt["overrun_display"] == "−40 ₽"
    assert evt["percent_display"].startswith("−")
    assert evt["is_overrun"] is False
    assert evt["is_savings"] is True


def test_estimate_vs_total_is_none_without_an_estimate():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={"a": 50.0},
    )
    assert table["rows"][0]["estimate_vs_total"] is None


# --- итоговая стоимость объекта за м² ---

def test_total_per_sqm_is_the_total_cost_over_the_objects_area():
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
        area_by_slug={"a": 2.0},
    )
    # смета 100 + подписанное 30 = итог 130 ₽ за 2 м² -> 65 ₽/м²
    assert table["rows"][0]["total_per_sqm_display"] == "65"


def test_total_per_sqm_is_a_dash_without_an_area():
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={},
    )
    assert table["rows"][0]["total_per_sqm_display"] == "—"


# --- смета, подписанное и прогнозируемое удорожание за м² ---

def test_estimate_signed_and_predicted_per_sqm_are_each_over_the_objects_area():
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={"a": 40.0},
        area_by_slug={"a": 2.0},
    )
    row = table["rows"][0]
    # смета 100 / 2 м² -> 50 ₽/м²; подписанное 30 / 2 -> 15 ₽/м²;
    # прогноз 40 / 2 -> 20 ₽/м².
    assert row["estimate_per_sqm"] == 50.0
    assert row["estimate_per_sqm_display"] == "50"
    assert row["signed_per_sqm"] == 15.0
    assert row["signed_per_sqm_display"] == "15"
    assert row["predicted_per_sqm"] == 20.0
    assert row["predicted_per_sqm_display"] == "20"


def test_estimate_signed_and_predicted_per_sqm_are_dashes_without_an_area():
    report = _report([("Кровля", 100.0, 130.0)], {"roof": 100.0})
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"roof": 100.0}},
        cost_increase_reports_by_slug={"a": report},
        predicted_increase_by_slug={"a": 40.0},
    )
    row = table["rows"][0]
    assert row["estimate_per_sqm"] is None
    assert row["estimate_per_sqm_display"] == "—"
    assert row["signed_per_sqm"] is None
    assert row["signed_per_sqm_display"] == "—"
    assert row["predicted_per_sqm"] is None
    assert row["predicted_per_sqm_display"] == "—"


def test_per_sqm_is_a_dash_without_the_underlying_figure():
    # Без файла удорожания «подписанное» — прочерк, и его ₽/м² тоже, даже
    # когда площадь известна.
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        area_by_slug={"a": 2.0},
    )
    row = table["rows"][0]
    assert row["signed_per_sqm"] is None
    assert row["signed_per_sqm_display"] == "—"


def test_each_row_shows_the_objects_total_area():
    table = investor_summary.build_table(
        ["a", "b"], {"a": "Объект А", "b": "Объект Б"},
        estimate_totals_by_slug={},
        cost_increase_reports_by_slug={"a": None, "b": None},
        predicted_increase_by_slug={},
        area_by_slug={"a": 141823.4, "b": None},
    )
    rows = {row["slug"]: row for row in table["rows"]}
    assert rows["a"]["area_display"] == "141 823"
    assert rows["b"]["area_display"] == "—"


def test_the_total_row_sums_the_known_areas():
    table = investor_summary.build_table(
        ["a", "b", "c"], {"a": "А", "b": "Б", "c": "В"},
        estimate_totals_by_slug={},
        cost_increase_reports_by_slug={"a": None, "b": None, "c": None},
        predicted_increase_by_slug={},
        area_by_slug={"a": 1000.0, "b": 2500.0, "c": None},
    )
    assert table["total"]["area_display"] == "3 500"
    assert table["total"]["area_count"] == 2


def _other_report(rows):
    """Прочие прямые договора по видам работ — отчёт той же формы, что и
    прогнозируемое удорожание (вид работ и сумма), и собирается так же."""
    return _predicted_report(rows)


def test_other_contracts_get_their_own_column_and_stay_out_of_the_estimate():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"facade": 400.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        other_contracts_reports_by_slug={"a": _other_report([("Фасад", 100), ("Кровли", 50)])},
        area_by_slug={"a": 10.0},
    )
    row = table["rows"][0]
    assert row["estimate"] == 400.0
    assert row["other"] == 150.0
    assert row["other_display"] == "150 ₽"
    assert row["other_per_sqm"] == 15.0


def test_an_object_without_other_contracts_gets_a_dash_there():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"facade": 400.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
    )
    row = table["rows"][0]
    assert row["other"] is None
    assert row["other_display"] == "—"


def test_total_cost_adds_other_contracts_to_the_estimate_and_both_increases():
    estimate = {"facade": Decimal("400")}
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": estimate},
        cost_increase_reports_by_slug={"a": _report([("Фасад", 400, 430)], estimate)},
        predicted_increase_by_slug={"a": Decimal("20")},
        other_contracts_reports_by_slug={"a": _other_report([("Фасад", 100)])},
    )
    assert table["rows"][0]["total_cost"] == 400.0 + 100.0 + 30.0 + 20.0


def test_percent_is_measured_from_the_estimate_together_with_other_contracts():
    # «Рублевская»: 3,5 млрд по договору генподряда и 7,5 млрд прямых
    # договоров. Удорожание в процентах — от всей этой базы, а не от трети.
    estimate = {"facade": Decimal("400")}
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": estimate},
        cost_increase_reports_by_slug={"a": _report([("Фасад", 400, 450)], estimate)},
        predicted_increase_by_slug={},
        other_contracts_reports_by_slug={"a": _other_report([("Кровли", 600)])},
    )
    evt = table["rows"][0]["estimate_vs_total"]
    assert round(evt["percent"], 6) == 5.0
    assert evt["overrun_display"] == "+50 ₽"


def test_other_contracts_without_an_estimate_do_not_make_a_total_cost():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        other_contracts_reports_by_slug={"a": _other_report([("Кровли", 600)])},
    )
    assert table["rows"][0]["total_cost"] is None


def test_total_row_sums_other_contracts_and_counts_the_objects_that_have_them():
    estimate = {"facade": Decimal("400")}
    table = investor_summary.build_table(
        ["a", "b"], {"a": "Объект А", "b": "Объект Б"},
        estimate_totals_by_slug={"a": estimate, "b": {"roof": Decimal("600")}},
        cost_increase_reports_by_slug={"a": _report([("Фасад", 400, 450)], estimate), "b": None},
        predicted_increase_by_slug={},
        other_contracts_reports_by_slug={"a": _other_report([("Кровли", 1000)])},
    )
    total = table["total"]
    assert total["other_display"] == "1 000 ₽"
    assert total["other_count"] == 1
    assert total["total_cost_display"] == "2 050 ₽"
    # 50 удорожания на базу 400 + 1000 + 600.
    assert round(total["estimate_vs_total"]["percent"], 6) == 2.5


def test_increasing_section_carries_its_own_share_of_other_contracts():
    estimate = {"facade": Decimal("400"), "roof": Decimal("100")}
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": estimate},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={"a": Decimal("60")},
        predicted_increase_reports_by_slug={"a": _predicted_report([("Фасад", 50), ("Кровли", 10)])},
        other_contracts_reports_by_slug={"a": _other_report([("Фасад", 100)])},
        area_by_slug={"a": 10.0},
    )
    facade, roof = table["rows"][0]["increasing_sections"]
    assert facade["other"] == 100.0
    assert facade["other_display"] == "100 ₽"
    assert facade["other_per_sqm_display"] == "10"
    assert facade["current"] == 550.0
    assert round(facade["percent"], 6) == 10.0
    assert roof["other"] is None
    assert roof["other_display"] == "—"
    assert roof["current"] == 110.0


def test_waterfall_starts_from_the_estimate_with_other_contracts_where_there_are_some():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"facade": Decimal("400"), "roof": Decimal("100")}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={"a": Decimal("60")},
        predicted_increase_reports_by_slug={"a": _predicted_report([("Фасад", 50), ("Кровли", 10)])},
        other_contracts_reports_by_slug={"a": _other_report([("Фасад", 100)])},
    )
    facade, roof = table["rows"][0]["waterfall_groups"]
    assert facade["bases"] == [
        {"label": "Смета", "value": 400.0},
        {"label": "Смета и прочие договора", "value": 500.0},
    ]
    assert facade["dgpAmount"] == 500.0
    assert roof["bases"] == [{"label": "Смета", "value": 100.0}]


# --- Сравнение по одному виду работ -----------------------------------------


def test_work_key_slices_every_column_to_that_kind_of_work():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"excavation": 100.0, "facade": 400.0}},
        cost_increase_reports_by_slug={"a": _report(
            [("Котлован", 100, 130), ("Фасад", 400, 500)],
            {"excavation": 100.0, "facade": 400.0},
        )},
        predicted_increase_by_slug={"a": Decimal("70")},
        predicted_increase_reports_by_slug={"a": _predicted_report([("Котлован", 20), ("Фасад", 50)])},
        other_contracts_reports_by_slug={"a": _other_report([("Котлован", 10), ("Фасад", 5)])},
        area_by_slug={"a": 10.0},
        work_key="excavation",
    )
    row = table["rows"][0]
    assert row["estimate"] == 100.0
    assert row["other"] == 10.0
    assert row["signed"] == 30.0
    assert row["predicted"] == 20.0
    assert row["total_cost"] == 160.0
    assert row["total_per_sqm"] == 16.0
    # 50 удорожания на базу 110 (смета вместе с прочими договорами).
    assert round(row["estimate_vs_total"]["percent"], 1) == 45.5
    assert row["increasing_sections"] == []


def test_work_missing_from_the_files_is_zero_increase_and_a_dash_estimate():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"facade": 400.0}},
        cost_increase_reports_by_slug={"a": _report([("Фасад", 400, 500)], {"facade": 400.0})},
        predicted_increase_by_slug={"a": Decimal("50")},
        predicted_increase_reports_by_slug={"a": _predicted_report([("Фасад", 50)])},
        work_key="excavation",
    )
    row = table["rows"][0]
    assert row["estimate"] is None
    assert row["other"] is None
    assert row["signed"] == 0.0
    assert row["predicted"] == 0.0
    assert row["total_cost"] is None


def test_work_without_increase_files_is_a_dash_not_zero():
    table = investor_summary.build_table(
        ["a"], {"a": "Объект А"},
        estimate_totals_by_slug={"a": {"excavation": 100.0}},
        cost_increase_reports_by_slug={"a": None},
        predicted_increase_by_slug={},
        work_key="excavation",
    )
    row = table["rows"][0]
    assert row["signed"] is None
    assert row["predicted"] is None
    assert row["total_cost"] == 100.0


def test_total_row_gives_the_portfolio_average_per_sqm():
    # 100 ₽ на 10 м² и 900 ₽ на 90 м²: в среднем 1000 / 100 = 10 ₽/м², а не
    # среднее ставок (10 и 10 тут совпадают — берём разные).
    table = investor_summary.build_table(
        ["a", "b", "c"], {"a": "А", "b": "Б", "c": "В"},
        estimate_totals_by_slug={"a": {"roof": 100.0}, "b": {"roof": 1800.0}, "c": {"roof": 50.0}},
        cost_increase_reports_by_slug={"a": None, "b": None, "c": None},
        predicted_increase_by_slug={},
        area_by_slug={"a": 10.0, "b": 90.0, "c": None},
    )
    total = table["total"]
    # (100 + 1800) / (10 + 90) = 19; объект без площади в среднее не идёт.
    assert total["estimate_per_sqm_display"] == "19"
    assert total["total_per_sqm_display"] == "19"
    assert total["signed_per_sqm_display"] == "—"


def test_objects_with_a_note_stay_in_the_table_but_out_of_the_total():
    table = investor_summary.build_table(
        ["a", "b"], {"a": "А", "b": "Б"},
        estimate_totals_by_slug={"a": {"roof": 100.0}, "b": {"roof": 500.0}},
        cost_increase_reports_by_slug={"a": None, "b": None},
        predicted_increase_by_slug={},
        notes_by_slug={"b": "без инфляции: год подписания неизвестен"},
    )
    rows = {row["slug"]: row for row in table["rows"]}
    assert rows["b"]["note"] == "без инфляции: год подписания неизвестен"
    assert rows["a"]["note"] is None
    assert table["total"]["estimate_display"] == "100 ₽"
    assert table["total"]["count"] == 1
    assert table["total"]["excluded"] == ["Б"]
