"""Сводка для инвесторов: смета, прочие прямые договора, подписанное и
прогнозируемое удорожание по каждому объекту, и итоговая прогнозная
стоимость — их сумма.

Ничего здесь не читает файлы и не знает про Flask — словари (смета, прочие
прямые договора, отчёт по удорожанию, отчёт по прогнозируемому удорожанию)
уже собраны в
другом месте (``app.routes``, теми же функциями, что читают их для страницы
объекта и страницы сравнения), этот модуль только сводит их в строки
таблицы.
"""

from decimal import Decimal

from . import cost_increase, estimate_sections
from .passport import format_number

TOTAL_LABEL = "Итого"
# Подпись опорной строки графика у раздела с прочими прямыми договорами —
# короткий ярлык для неё заведён в app/static/waterfall.js (SHORT_LABELS).
BASE_WITH_OTHER_LABEL = "Смета и прочие договора"


def _money(value):
    if value is None:
        return "—"
    return f"{format_number(round(value))} ₽"


def _signed_money(value):
    if value is None:
        return "—"
    sign = "+" if value > 0 else "−" if value < 0 else ""
    return f"{sign}{format_number(round(abs(value)))} ₽"


def _area(value):
    """Площадь в м² целым числом с разрядами: «141 823». Единица — в шапке
    колонки, как и у «₽/м²»."""
    if not value:
        return "—"
    return format_number(round(value))


def _money_per_sqm(value):
    # No " ₽/м²" suffix: every table this feeds already headers the column
    # "₽/м²", and repeating it on each row just adds noise next to a
    # neighbouring "Всего" column that does carry its own "₽" per row.
    if value is None:
        return "—"
    return format_number(round(value))


def _estimate_total(estimate_totals):
    """Смета объекта — сумма её разделов, или ``None``, если сметы нет /
    её не удалось разобрать (пустой словарь).

    Разделы приходят ``Decimal`` (как везде — прямиком из
    ``excel_report.estimate_costs``); переводится во ``float`` здесь же,
    как и остальные деньги этого модуля, — дальше с этой цифрой ничего,
    кроме сложения с другими такими же и показа на экране, не происходит.
    """
    if not estimate_totals:
        return None
    return float(sum(estimate_totals.values()))


def _other_contracts(report):
    """Прочие прямые договора объекта — то, что строится мимо договора
    генподряда («Рублевская»: 7,5 млрд из 12,9). ``None``, если таких
    договоров у объекта нет: прочерк в колонке, а не ноль.
    """
    if report is None or not report.rows:
        return None
    return float(report.total.amount)


def _base(estimate, other):
    """От чего меряется удорожание объекта — смета вместе с прочими
    прямыми договорами. Сводная таблица считает так же: её итог — «ДГП»
    плюс прочие договора плюс ДС, и ДС прочих договоров стоят в одном ряду
    с ДС к договору генподряда. Без сметы базы нет, как нет и итоговой
    стоимости (см. ``_total_cost``).
    """
    if estimate is None:
        return None
    return estimate + (other or 0.0)


def _signed_overrun(report):
    """Подписанное удорожание — «стало минус смета» из файла удорожания
    объекта. ``None``, если файла нет, или его дельта посчитана не против
    сметы (``from_estimate`` ложно): такая цифра сравнивает файл сам с
    собой («стало» против «было»), а не с базой, общей для всех объектов
    в этой сводке.
    """
    if report is None or not report.from_estimate:
        return None
    return float(report.total.delta)


def _percent(baseline, current):
    """Мера роста в процентах — та же формула, что и у ``cost_increase``
    и ``comparison`` для той же задачи: доля, на которую ``current``
    больше ``baseline``. ``None``, когда баланс — ноль (делить не на
    что), кроме случая, где и ``current`` ноль — тогда рост нулевой, а не
    неизвестный.
    """
    if not baseline:
        return None if current else 0.0
    return (float(current) / float(baseline) - 1.0) * 100.0


def _increasing_sections(report, predicted_report, estimate_totals, area, other_report=None):
    """Разделы сметы, которые дорожают — смета, подписанное и прогнозируемое
    удорожание порознь (та же разбивка, что и у объекта целиком в таблице
    выше), в том порядке, в каком разделы идут в самой смете, сверху вниз:
    так таблицу читают рядом со сметой, не ища, куда переехал нужный раздел.
    Порядок сметы — это порядок ключей ``estimate_totals``: они собираются в
    том порядке, в каком разделы встретились в файле. Разделы, которых в
    смете нет вовсе («новые работы»), идут после неё — между собой в обычном
    порядке разделов сметы (``estimate_sections.CATEGORY_KEYS``). ``[]``,
    когда нет ни одного из двух источников: сравнивать тогда не с чем.

    Подписанное удорожание считается только когда есть смета, от которой
    его дельта отмерена (``report.from_estimate``) — иначе его «стало»
    сравнивалось само с собой, а не со сметой, и складывать его с прогнозом,
    который всегда мерен от сметы, значило бы сравнивать разное как одно.
    Раздел, которого в этом файле нет вовсе (при том что файл в принципе
    есть и сравним со сметой), не подорожал по нему ни на рубль — это ноль,
    а не «неизвестно», и то же самое для прогноза.

    Прогноз сам по себе — сумма удорожания по разделу (см.
    ``predicted_increase``, там нет пары «было»/«стало»), поэтому смета
    раздела берётся отдельно как база: раздел, которого в смете нет,
    стартует с нуля, и любая прогнозируемая сумма по нему — целиком
    новая работа.

    Прочие прямые договора раздела (``other_report``) — часть той же базы:
    итог раздела и процент считаются от сметы вместе с ними, как и у
    объекта целиком.
    """
    has_signed = report is not None and report.from_estimate
    has_predicted = predicted_report is not None
    if not has_signed and not has_predicted:
        return []
    estimate_totals = {
        key: (value if isinstance(value, Decimal) else Decimal(str(value)))
        for key, value in (estimate_totals or {}).items()
    }
    signed_amounts, predicted_amounts, labels = {}, {}, {}
    if has_signed:
        for row in report.rows:
            signed_amounts[row.key] = signed_amounts.get(row.key, Decimal("0")) + row.delta
            labels[row.key] = row.label
    if has_predicted:
        for row in predicted_report.rows:
            predicted_amounts[row.key] = predicted_amounts.get(row.key, Decimal("0")) + row.amount
            labels[row.key] = row.label

    other_amounts = {}
    if other_report is not None:
        for row in other_report.rows:
            other_amounts[row.key] = other_amounts.get(row.key, Decimal("0")) + row.amount

    keys = set(signed_amounts) | set(predicted_amounts)
    totals = {
        key: signed_amounts.get(key, Decimal("0")) + predicted_amounts.get(key, Decimal("0"))
        for key in keys
    }
    candidates = []
    for key, amount in totals.items():
        if amount <= 0:
            continue
        baseline = estimate_totals.get(key, Decimal("0"))
        base = baseline + other_amounts.get(key, Decimal("0"))
        current = base + amount
        candidates.append((key, baseline, current, _percent(base, current)))
    estimate_order = {key: index for index, key in enumerate(estimate_totals)}
    standard_order = {key: index for index, key in enumerate(estimate_sections.CATEGORY_KEYS)}
    candidates.sort(key=lambda item: (
        item[0] not in estimate_order,
        estimate_order.get(item[0], 0),
        standard_order.get(item[0], len(standard_order)),
    ))

    sections = []
    for key, baseline, current, percent in candidates:
        signed = float(signed_amounts.get(key, Decimal("0"))) if has_signed else None
        predicted = float(predicted_amounts.get(key, Decimal("0"))) if has_predicted else None
        other = float(other_amounts[key]) if key in other_amounts else None
        other_per_sqm = _per_sqm(other, area)
        estimate_per_sqm = _per_sqm(float(baseline), area)
        signed_per_sqm = _per_sqm(signed, area)
        predicted_per_sqm = _per_sqm(predicted, area)
        current_per_sqm = _per_sqm(float(current), area)
        sections.append({
            "label": labels[key],
            # Сырые числа — рядом со своими же "_display" строками, не
            # вместо них: таблица продолжает читать готовый текст, а
            # график (переключатель «таблица / график» на странице) берёт
            # числа отсюда напрямую, вместо того чтобы разбирать их обратно
            # из "12 345 ₽".
            "estimate": float(baseline),
            "other": other,
            "base": float(baseline) + (other or 0.0),
            "signed": signed,
            "predicted": predicted,
            "current": float(current),
            "percent": percent,
            "estimate_per_sqm": estimate_per_sqm,
            "signed_per_sqm": signed_per_sqm,
            "predicted_per_sqm": predicted_per_sqm,
            "current_per_sqm": current_per_sqm,
            "estimate_display": _money(float(baseline)),
            "estimate_per_sqm_display": _money_per_sqm(estimate_per_sqm),
            "other_display": _money(other),
            "other_per_sqm_display": _money_per_sqm(other_per_sqm),
            "signed_display": _money(signed),
            "signed_per_sqm_display": _money_per_sqm(signed_per_sqm),
            "predicted_display": _money(predicted),
            "predicted_per_sqm_display": _money_per_sqm(predicted_per_sqm),
            "current_display": _money(float(current)),
            "per_sqm_display": _money_per_sqm(current_per_sqm),
            "percent_display": cost_increase.format_percent(percent) or "новые работы",
        })
    return sections


def _estimate_vs_total(estimate, total_cost):
    """Смета против итоговой стоимости — для полосы под таблицей, когда на
    странице выбран один объект. ``None``, если смета или итоговая
    стоимость неизвестны: сравнивать тогда не с чем.

    ``estimate`` здесь — база удорожания целиком (``_base``): у объекта с
    прочими прямыми договорами это смета вместе с ними.
    """
    if estimate is None or total_cost is None:
        return None
    overrun = total_cost - estimate
    percent = (total_cost / estimate - 1.0) * 100.0 if estimate else None
    return {
        "estimate_display": _money(estimate),
        "total_cost_display": _money(total_cost),
        "overrun_display": _signed_money(overrun),
        "percent": percent,
        "percent_display": cost_increase.format_percent(percent) or "—",
        "is_overrun": overrun > 0,
        "is_savings": overrun < 0,
    }


def _total_cost(estimate, signed, predicted, other=None):
    """Итоговая стоимость — смета плюс прочие прямые договора, плюс
    подписанное и прогнозируемое удорожание, из тех, что известны:
    отсутствие файла удорожания не должно превращать всю итоговую
    стоимость в прочерк.

    Без сметы — ``None``: удорожание без базы, к которой оно прибавляется,
    стоимостью объекта не является. Иначе один прогноз встал бы в колонку
    итоговой стоимости, а в «Итого» лёг бы поверх смет других объектов и
    раздул портфельный процент удорожания.
    """
    if estimate is None:
        return None
    return estimate + sum(v for v in (other, signed, predicted) if v is not None)


def _sum_known(rows, key):
    """Сумма известных значений колонки и их количество — раздельно от
    общего числа объектов: объект без цифры не тянет сумму к нулю и не
    портит средний градус происходящего, но виден в счётчике «N из
    всего»."""
    values = [row[key] for row in rows if row[key] is not None]
    return (sum(values) if values else None), len(values)


def _per_sqm(value, area):
    return value / area if value is not None and area else None


# Форма, которую ждёт статический app/static/waterfall.js для одной группы
# водопадной диаграммы «Разделы сметы, которые дорожают»: опорная строка
# («Смета») плюс пары «дельта → нарастающий итог» для подписанного и
# прогнозируемого удорожания. У раздела с прочими прямыми договорами опорных
# строк две — «Смета» и «Смета и прочие договора», — и приросты идут от
# второй. ``nativeUnit: "rub"`` говорит движку, что
# значения уже в рублях (не в процентах, как у его собственного тестового
# набора) — переключатель единиц «%»/«на м²» тогда переводит их через
# ``dgpAmount``/``areaSqm``, а не наоборот.
def _waterfall_groups(sections, area):
    return [
        {
            "name": section["label"],
            "bases": [{"label": "Смета", "value": section["estimate"]}] + (
                [{"label": BASE_WITH_OTHER_LABEL, "value": section["base"]}]
                if section["other"] is not None else []
            ),
            "deltas": [
                {
                    "deltaLabel": "Подписанное удорожание",
                    "cumulativeLabel": "с учётом подписанного удорожания",
                    "delta": section["signed"],
                    "color": "amber",
                },
                {
                    "deltaLabel": "Прогнозируемое удорожание",
                    "cumulativeLabel": "Итоговая стоимость",
                    "delta": section["predicted"],
                    "color": "danger",
                },
            ],
            "nativeUnit": "rub",
            "dgpAmount": section["base"],
            "areaSqm": area,
        }
        for section in sections
    ]


def _sum_of_key(rows, key, field):
    """Сумма поля ``field`` по строкам отчёта с видом работ ``key``, или
    ``None``, если такого вида работ в отчёте нет."""
    values = [getattr(row, field) for row in rows if row.key == key]
    values = [value for value in values if value is not None]
    return float(sum(values)) if values else None


def _work_figures(work_key, estimate_totals, report, predicted_report, other_report):
    """Смета, прочие прямые договора, подписанное и прогнозируемое
    удорожание объекта по одному виду работ — те же четыре цифры, что у
    объекта целиком, только срезанные по ``work_key``.

    Те же правила, что и у разделов в карточке объекта
    (``_increasing_sections``): файл удорожания есть, а этого вида работ в
    нём нет — удорожание по нему ноль, а не «неизвестно»; файла нет — прочерк.
    Сметы по этому виду работ нет — прочерк: без базы нет и итоговой
    стоимости (см. ``_total_cost``), как и у объекта без сметы.
    """
    estimate = None
    if estimate_totals and work_key in estimate_totals:
        estimate = float(estimate_totals[work_key])
    other = _sum_of_key(other_report.rows, work_key, "amount") if other_report else None
    signed = None
    if report is not None and report.from_estimate:
        signed = _sum_of_key(report.rows, work_key, "delta") or 0.0
    predicted = None
    if predicted_report is not None:
        predicted = _sum_of_key(predicted_report.rows, work_key, "amount") or 0.0
    return estimate, other, signed, predicted


def _row(slug, label, estimate_totals, report, predicted, predicted_report, area, completed=False,
         other_report=None, work_key=None, note=None):
    if work_key is None:
        estimate = _estimate_total(estimate_totals)
        other = _other_contracts(other_report)
        signed = _signed_overrun(report)
        # Прогноз приходит ``Decimal`` из отчёта по прогнозируемому
        # удорожанию — тот же перевод, что и у сметы и у подписанного
        # удорожания выше.
        predicted = float(predicted) if predicted is not None else None
    else:
        estimate, other, signed, predicted = _work_figures(
            work_key, estimate_totals, report, predicted_report, other_report,
        )
    base = _base(estimate, other)
    total_cost = _total_cost(estimate, signed, predicted, other)
    estimate_per_sqm = _per_sqm(estimate, area)
    other_per_sqm = _per_sqm(other, area)
    predicted_per_sqm = _per_sqm(predicted, area)
    signed_per_sqm = _per_sqm(signed, area)
    total_per_sqm = _per_sqm(total_cost, area)
    # По одному виду работ карточка «Разделы сметы, которые дорожают» не
    # строится: вся история этого вида работ — уже сама строка таблицы.
    sections = [] if work_key is not None else _increasing_sections(
        report, predicted_report, estimate_totals, area, other_report,
    )
    return {
        "slug": slug,
        "label": label,
        "completed": completed,
        # Почему цифры объекта не приведены, как у остальных (нет года
        # подписания при включённой инфляции), или ``None``. Такой объект в
        # «Итого» не идёт: неприведённая цифра среди приведённых читалась бы
        # как приведённая.
        "note": note,
        # Площадь объекта как есть — переключатель единиц «на м²» на
        # графике разделов делит на неё сам, тем же способом, что и
        # ``_per_sqm`` здесь, вместо того чтобы заново разбирать уже
        # готовые "_per_sqm_display" строки на странице.
        "area": area,
        "area_display": _area(area),
        "estimate": estimate,
        "estimate_display": _money(estimate),
        "estimate_per_sqm": estimate_per_sqm,
        "estimate_per_sqm_display": _money_per_sqm(estimate_per_sqm),
        "other": other,
        "other_display": _money(other),
        "other_per_sqm": other_per_sqm,
        "other_per_sqm_display": _money_per_sqm(other_per_sqm),
        # База удорожания — смета вместе с прочими прямыми договорами: от
        # неё процент объекта, и её же складывает «Итого» для портфельного.
        "base": base,
        "predicted": predicted,
        "predicted_display": _money(predicted),
        "predicted_per_sqm": predicted_per_sqm,
        "predicted_per_sqm_display": _money_per_sqm(predicted_per_sqm),
        "signed": signed,
        "signed_display": _money(signed),
        "signed_per_sqm": signed_per_sqm,
        "signed_per_sqm_display": _money_per_sqm(signed_per_sqm),
        "total_cost": total_cost,
        "total_cost_display": _money(total_cost),
        "total_per_sqm": total_per_sqm,
        "total_per_sqm_display": _money_per_sqm(total_per_sqm),
        "estimate_vs_total": _estimate_vs_total(base, total_cost),
        "has_increase_data": predicted_report is not None or (
            report is not None and report.from_estimate
        ),
        "increasing_sections": sections,
        "waterfall_groups": _waterfall_groups(sections, area),
    }


def _average_per_sqm(rows, key):
    """Средняя цена за м² по колонке — портфельная, как и на странице
    «Сравнить со средним»: сумма денег объектов, у которых есть и цифра, и
    площадь, делённая на сумму их площадей. Не среднее из ставок объектов:
    маленький дорогой объект не должен весить столько же, сколько крупный.
    """
    pairs = [(row[key], row["area"]) for row in rows if row[key] is not None and row["area"]]
    area = sum(area for _value, area in pairs)
    return sum(value for value, _area in pairs) / area if area else None


def _total_row(rows):
    # Объекты, чьи цифры не удалось привести, как остальные, в «Итого» не
    # идут вовсе — и называются под таблицей.
    excluded = [row["label"] for row in rows if row.get("note")]
    rows = [row for row in rows if not row.get("note")]
    # Площадь, у которой нет числа или стоит ноль, в сумму не идёт и в
    # счётчике «N из всего» не засчитывается — как и пустая смета.
    areas = [row["area"] for row in rows if row["area"]]
    area_total, area_count = (sum(areas) if areas else None), len(areas)
    estimate_total, estimate_count = _sum_known(rows, "estimate")
    other_total, other_count = _sum_known(rows, "other")
    base_total, _base_count = _sum_known(rows, "base")
    predicted_total, predicted_count = _sum_known(rows, "predicted")
    signed_total, signed_count = _sum_known(rows, "signed")
    total_cost_total, total_cost_count = _sum_known(rows, "total_cost")
    averages = {
        f"{key}_per_sqm_display": _money_per_sqm(_average_per_sqm(rows, key))
        for key in ("estimate", "other", "signed", "predicted")
    }
    averages["total_per_sqm_display"] = _money_per_sqm(_average_per_sqm(rows, "total_cost"))
    return {
        "label": TOTAL_LABEL,
        "count": len(rows),
        "excluded": excluded,
        # Средняя за м² по каждой колонке — см. ``_average_per_sqm``.
        **averages,
        "area_display": _area(area_total),
        "area_count": area_count,
        "estimate_display": _money(estimate_total),
        "estimate_count": estimate_count,
        "other_display": _money(other_total),
        "other_count": other_count,
        "predicted_display": _money(predicted_total),
        "predicted_count": predicted_count,
        "signed_display": _money(signed_total),
        "signed_count": signed_count,
        "total_cost_display": _money(total_cost_total),
        "total_cost_count": total_cost_count,
        # Портфельный % удорожания — по суммам всех объектов сразу, а не
        # среднее их собственных процентов. Обе суммы — по одним и тем же
        # объектам: итоговая стоимость есть ровно у тех, у кого есть смета
        # (см. ``_total_cost``), так что удорожание объекта без сметы не
        # ложится поверх чужих смет.
        "estimate_vs_total": _estimate_vs_total(base_total, total_cost_total),
    }


def build_table(slugs, project_names, estimate_totals_by_slug,
                 cost_increase_reports_by_slug, predicted_increase_by_slug,
                 predicted_increase_reports_by_slug=None, area_by_slug=None,
                 completed_by_slug=None, other_contracts_reports_by_slug=None,
                 work_key=None, notes_by_slug=None):
    """Строки инвесторской сводки, отсортированные по названию объекта, и
    итоговая строка под ними.

    ``project_names`` — ``{slug: имя}``. ``estimate_totals_by_slug`` —
    ``{slug: {раздел: сумма}}``, как отдаёт ``excel_report.estimate_costs``.
    ``cost_increase_reports_by_slug`` — ``{slug: cost_increase.Report |
    None}``. ``predicted_increase_by_slug`` — ``{slug: Decimal}``, итог
    ``predicted_increase.Report`` для объектов, у которых загружен файл
    прогнозируемого удорожания. ``predicted_increase_reports_by_slug`` —
    ``{slug: predicted_increase.Report | None}``, тот же отчёт целиком, по
    разделам — для карточки объекта, какие разделы дорожают. ``area_by_slug``
    — ``{slug: total_area_sqm | None}``, для ₽/м² там же. ``completed_by_slug``
    — ``{slug: bool}``, отметка «проект завершён» с его паспорта.
    ``other_contracts_reports_by_slug`` — ``{slug: predicted_increase.Report
    | None}``: прочие прямые договора объекта по видам работ, отчёт той же
    формы, что и у прогнозируемого удорожания.

    ``work_key`` — вид работ (ключ из ``estimate_sections.CATEGORY_KEYS``):
    с ним каждая цифра строки — только по этому виду работ, ₽/м² — на всю
    площадь объекта. ``None`` — объект целиком. ``notes_by_slug`` —
    ``{slug: почему цифры объекта не приведены}``: такие объекты в «Итого»
    не идут.
    """
    notes_by_slug = notes_by_slug or {}
    predicted_increase_reports_by_slug = predicted_increase_reports_by_slug or {}
    area_by_slug = area_by_slug or {}
    completed_by_slug = completed_by_slug or {}
    other_contracts_reports_by_slug = other_contracts_reports_by_slug or {}
    rows = [
        _row(
            slug, project_names.get(slug, slug),
            estimate_totals_by_slug.get(slug), cost_increase_reports_by_slug.get(slug),
            predicted_increase_by_slug.get(slug),
            predicted_increase_reports_by_slug.get(slug), area_by_slug.get(slug),
            completed_by_slug.get(slug, False),
            other_contracts_reports_by_slug.get(slug),
            work_key, notes_by_slug.get(slug),
        )
        for slug in slugs
    ]
    rows.sort(key=lambda row: row["label"])
    return {
        "rows": rows,
        "total": _total_row(rows),
        # Тот же «Итого», только по завершённым объектам — для строки под
        # таблицей, когда на странице выбран фильтр «Завершённые», той же
        # формой, что и «Итого» по всем объектам, а не средним чужих
        # процентов (см. комментарий у _total_row про портфельный %).
        "total_completed": _total_row([row for row in rows if row["completed"]]),
    }
