"""Сравнение двух объектов по видам работ: почему один дороже другого за м².

₽/м² вида работ — это k × p, где k — сколько этого вида работ приходится на
1 м² общей площади здания (объём / площадь), p — цена за единицу объёма.
Поэтому разницу объекта A против базы B можно разложить точно на две части:

- за счёт проекта (объём): (kA − kB) × pB;
- за счёт цены (подрядчик): kA × (pA − pB).

Их сумма — ровно вся разница. Где объёма нет у одного из объектов, или он
по смыслу не показателен, разница остаётся «не разложенной» и пояснение
говорит об этом прямо.

Ничего здесь не читает файлы и не знает про Flask: стоимости (уже с
поправками на НДС и инфляцию) и объёмы собирает ``app.routes``.
"""

from . import estimate_sections
from .passport import format_number

# Вид работ → (единица объёма, масштаб показа «объёма на м²», как назвать
# объём в пояснении). Масштаб 10 000: месяцы и штуки на 1 м² — крошечные
# дроби, их читают «на 10 000 м² здания».
UNITS = {
    "preparation": ("мес", 10_000, "Срок"),
    "excavation": ("м³", 1, "Котлована"),
    "waterproofing": ("м²", 1, "Гидроизоляции"),
    "concrete": ("м³", 1, "Бетона"),
    "partitions": ("м²", 1, "Перегородок и стен"),
    "facade": ("м²", 1, "Фасада"),
    "roof": ("м²", 1, "Кровли"),
    "finishing": ("м²", 1, "Отделки"),
    "lifts": ("шт", 10_000, "Лифтов"),
    "landscaping": ("м²", 1, "Благоустройства"),
    "mr_base": ("м²", 1, "Отделки MR Base"),
}

# Считаются на всю площадь здания: объём — сама площадь, разница — только в
# цене за м².
WHOLE_AREA_KEYS = {"rd", "utilities"}

# Объём на м² у двух объектов расходится больше чем во столько раз — это
# почти наверняка разные единицы (м³ у одного, м² или тыс. м³ у другого), а
# не разный проект: раскладывать такую разницу значило бы объяснять ошибку
# данных.
MAX_COMPARABLE_RATIO = 5

NON_SMR_KEYS = {"rd", "mr_base", "mr_ready", "shell_core"}
TOTALS = (
    ("Итого СМР", lambda key: key not in NON_SMR_KEYS),
    ("Итого СМР + РД", lambda key: key not in NON_SMR_KEYS or key == "rd"),
    ("Всего (с Shell & Core и отделкой MR)", lambda key: True),
)

DASH = "—"


def _money(value):
    return DASH if value is None else f"{format_number(round(value))} ₽"


def _number(value):
    return DASH if value is None else format_number(round(value))


def _signed(value, unit="₽/м²"):
    if value is None:
        return DASH
    rounded = round(value)
    sign = "+" if rounded > 0 else "−" if rounded < 0 else ""
    return f"{sign}{format_number(abs(rounded))} {unit}".strip()


def _ratio(value):
    """Объём на м² — два знака, у малых долей три: 0,08 и 0,013."""
    if value is None:
        return DASH
    digits = 3 if abs(value) < 0.1 else 2
    return f"{value:.{digits}f}".replace(".", ",")


def _percent(after, before):
    if not before or after is None:
        return ""
    change = (after / before - 1.0) * 100.0
    text = f"{change:+.0f} %".replace("-", "−")
    return text


def _side(side, key):
    """Цифры одного объекта по одному виду работ."""
    cost = side["costs"].get(key)
    area = side.get("area") or None
    qty = side.get("quantities", {}).get(key)
    unit, scale, _noun = UNITS.get(key, ("", 1, ""))
    per_sqm = cost / area if cost is not None and area else None
    coef = qty / area if qty and area else None
    unit_price = cost / qty if cost is not None and qty else None
    return {
        "cost": cost,
        "per_sqm": per_sqm,
        "qty": qty,
        "coef": coef,
        "unit_price": unit_price,
        "cost_display": _money(cost),
        "per_sqm_display": _number(per_sqm),
        "qty_display": f"{_number(qty)} {unit}".strip() if qty else DASH,
        "coef_display": _ratio(coef * scale) if coef is not None else DASH,
        "unit_price_display": _money(unit_price),
    }


def _explain(key, obj, base, a, b, diff, names):
    """``(за счёт проекта, за счёт цены, пояснение)`` для одного вида работ."""
    if a["cost"] is None or b["cost"] is None:
        owner = names[0] if a["cost"] is not None else names[1]
        return None, None, f"Есть только у «{owner}»."
    if diff is None:
        return None, None, "Площадь не указана — сравнить за м² нельзя."
    if key in WHOLE_AREA_KEYS:
        return 0.0, diff, (
            "Считается на всю площадь здания — разница только в цене за м²: "
            f"{_signed(diff)}."
        )
    if key not in UNITS:
        return None, None, "Объёма для сравнения нет — разница не разложена."
    if a["coef"] is None or b["coef"] is None:
        return None, None, "Объём указан не у обоих объектов — разложить нельзя."
    if max(a["coef"], b["coef"]) > MAX_COMPARABLE_RATIO * min(a["coef"], b["coef"]):
        unit = UNITS[key][0]
        return None, None, (
            f"Объёмы несопоставимы: {_number(a['qty'])} против {_number(b['qty'])} {unit} — "
            "похоже, записаны в разных единицах. Проверьте объёмы в сводном файле; "
            "пока разница не разложена."
        )

    unit, scale, noun = UNITS[key]
    volume_effect = (a["coef"] - b["coef"]) * b["unit_price"]
    price_effect = a["coef"] * (a["unit_price"] - b["unit_price"])
    if scale == 1:
        volume_text = (
            f"{noun} на 1 м² здания: {_ratio(a['coef'])} против {_ratio(b['coef'])} {unit}"
        )
    else:
        volume_text = (
            f"{noun}: {_number(a['qty'])} против {_number(b['qty'])} {unit} "
            f"на площади {_number(obj['area'])} против {_number(base['area'])} м²"
        )
    volume_pct = _percent(a["coef"], b["coef"])
    if volume_pct and scale != 1:
        volume_pct = f"на 1 м² здания {volume_pct}"
    price_pct = _percent(a["unit_price"], b["unit_price"])
    text = (
        f"{volume_text}{f' ({volume_pct})' if volume_pct else ''} → {_signed(volume_effect)}. "
        f"Цена за {unit}: {_money(a['unit_price'])} против {_money(b['unit_price'])}"
        f"{f' ({price_pct})' if price_pct else ''} → {_signed(price_effect)}."
    )
    return volume_effect, price_effect, text


REBAR_LABEL = "Коэффициент арматуры (средний), кг/м³"
FACADE_LABEL = "Коэффициент фасада за общую площадь по СП, м²(фас)/м²"


def _signed_ratio(value):
    if value is None:
        return DASH
    text = f"{abs(value):.2f}".replace(".", ",")
    if text == "0,00":
        return text
    return ("+" if value > 0 else "−") + text


# Показатель, который стоит строкой под видом работ: у «Монолит + МК» —
# арматура на 1 м³ бетона, у «Фасада» — площадь фасада на 1 м² общей площади.
# (поле стороны, подпись, как писать число, как писать разницу, начало
# пояснения, хвост пояснения)
EXTRA_LINES = {
    "concrete": (
        "rebar", REBAR_LABEL, _number, lambda diff: _signed(diff, "кг/м³"),
        lambda a, b: f"Арматуры на 1 м³ бетона: {_number(a)} против {_number(b)} кг/м³",
        "Входит в цену м³ бетона выше.",
    ),
    "facade": (
        "facade_coef", FACADE_LABEL, _ratio, _signed_ratio,
        lambda a, b: (
            f"Фасада на 1 м² общей площади здания: {_ratio(a)} против {_ratio(b)} м²"
        ),
        "Чем больше фасада на м² здания, тем дороже фасад в пересчёте на м².",
    ),
}


def _extra(key, obj, base):
    """Строка под видом работ (см. ``EXTRA_LINES``) — показывается всегда,
    когда есть сам вид работ, и прочерком, если показатель не указан."""
    if key not in EXTRA_LINES:
        return None
    field, label, show, show_diff, compare, tail = EXTRA_LINES[key]
    a, b = obj.get(field), base.get(field)
    diff = a - b if a is not None and b is not None else None
    if diff is None:
        missing = [side["name"] for side, value in ((obj, a), (base, b)) if value is None]
        explanation = "Коэффициент не указан у «" + "» и «".join(missing) + "»."
    else:
        pct = _percent(a, b)
        explanation = f"{compare(a, b)}{f' ({pct})' if pct else ''}. {tail}"
    return {
        "label": label,
        "object": a,
        "base": b,
        "object_display": show(a),
        "base_display": show(b),
        "diff": diff,
        "diff_display": show_diff(diff),
        "explanation": explanation,
    }


def _tips(key, a, b, diff, volume_effect, price_effect, names):
    """Подсказки к трём клеткам разницы: что это за цифра и как получена,
    на числах этой строки."""
    obj_name, base_name = names
    if diff is None:
        total = "Разница ₽/м² — посчитать нельзя: нет ₽/м² у одного из объектов."
    else:
        total = (
            f"Насколько ₽/м² «{obj_name}» больше или меньше, чем у «{base_name}»: "
            f"{a['per_sqm_display']} − {b['per_sqm_display']} = {_signed(diff)}. "
            "«Проект» + «Цена» + не разложенное = эта цифра."
        )
    unit, scale, _noun = UNITS.get(key, ("", 1, ""))
    if volume_effect is None:
        volume = "За счёт проекта — не посчитано: объёма для разложения нет (см. пояснение)."
        price = "За счёт цены — не посчитано: объёма для разложения нет (см. пояснение)."
    elif key in WHOLE_AREA_KEYS:
        volume = "За счёт проекта — 0: этот вид работ считается на всю площадь здания."
        price = f"За счёт цены — вся разница в цене за м² здания: {_signed(price_effect)}."
    elif scale == 1:
        volume = (
            "За счёт проекта — часть разницы от другого объёма на м² здания при "
            f"цене базы: ({_ratio(a['coef'])} − {_ratio(b['coef'])}) {unit} × "
            f"{_money(b['unit_price'])} = {_signed(volume_effect)}."
        )
        price = (
            "За счёт цены — часть разницы от другой цены за единицу при объёме "
            f"объекта: {_ratio(a['coef'])} {unit} × ({_money(a['unit_price'])} − "
            f"{_money(b['unit_price'])}) = {_signed(price_effect)}."
        )
    else:
        volume = (
            "За счёт проекта — часть разницы оттого, что на м² здания приходится "
            f"другое количество ({unit}), при цене базы: {_signed(volume_effect)}."
        )
        price = (
            f"За счёт цены — часть разницы от другой цены за {unit} при объёме "
            f"объекта: {_signed(price_effect)}."
        )
    return {"total": total, "volume": volume, "price": price}


def _sum(values):
    values = [value for value in values if value is not None]
    return sum(values) if values else None


def _total(label, rows, obj, base, keep):
    chosen = [row for row in rows if keep(row["key"])]
    cost_a = _sum(row["object"]["cost"] for row in chosen)
    cost_b = _sum(row["base"]["cost"] for row in chosen)
    per_a = cost_a / obj["area"] if cost_a is not None and obj.get("area") else None
    per_b = cost_b / base["area"] if cost_b is not None and base.get("area") else None
    diff = per_a - per_b if per_a is not None and per_b is not None else None
    volume = sum(row["volume_effect"] or 0.0 for row in chosen)
    price = sum(row["price_effect"] or 0.0 for row in chosen)
    rest = diff - volume - price if diff is not None else None
    return {
        "label": label,
        "object": {"cost": cost_a, "cost_display": _money(cost_a), "per_sqm_display": _number(per_a)},
        "base": {"cost": cost_b, "cost_display": _money(cost_b), "per_sqm_display": _number(per_b)},
        "diff_per_sqm": diff,
        "volume_effect": volume,
        "price_effect": price,
        "rest": rest,
        "diff_display": _signed(diff),
        "volume_display": _signed(volume),
        "price_display": _signed(price),
        "tips": {
            "total": (
                f"Разница итоговых ₽/м² по этим видам работ: {_number(per_a)} − "
                f"{_number(per_b)} = {_signed(diff)}."
                if diff is not None else "Разница — посчитать нельзя: нет площади у одного из объектов."
            ),
            "volume": "За счёт проекта — сумма столбца «Проект» по видам работ выше.",
            "price": "За счёт цены — сумма столбца «Цена» по видам работ выше.",
        },
        "rest_display": _signed(rest),
    }


def build(obj, base, work_keys=None):
    """Сравнение ``obj`` против ``base``.

    Каждый — словарь: ``slug``, ``name``, ``area`` (м², может быть None),
    ``costs`` — ``{вид работ: ₽}`` уже с поправками, ``quantities`` —
    ``{вид работ: объём}``, ``notes`` — почему поправка не применена.
    ``work_keys`` — сравнить только эти виды работ: в таблице только они (в
    порядке сметы), а итог и фраза сверху — по ним одним.
    """
    names = (obj["name"], base["name"])
    rows = []
    chosen = set(work_keys or ())
    keys = [key for key in estimate_sections.CATEGORY_KEYS if not chosen or key in chosen]
    for key in keys:
        if obj["costs"].get(key) is None and base["costs"].get(key) is None:
            continue
        a, b = _side(obj, key), _side(base, key)
        diff = None
        if a["per_sqm"] is not None and b["per_sqm"] is not None:
            diff = a["per_sqm"] - b["per_sqm"]
        volume_effect, price_effect, explanation = _explain(key, obj, base, a, b, diff, names)
        tips = _tips(key, a, b, diff, volume_effect, price_effect, names)
        unit, scale, _noun = UNITS.get(key, ("", 1, ""))
        rows.append({
            "key": key,
            "label": estimate_sections.CATEGORY_LABELS[key],
            "unit": unit,
            "coef_unit": (
                f"{unit} на 10 000 м²" if scale != 1 else f"{unit} на 1 м²"
            ) if unit else "",
            "object": a,
            "base": b,
            "diff_per_sqm": diff,
            "volume_effect": volume_effect,
            "price_effect": price_effect,
            "explanation": explanation,
            "diff_display": _signed(diff),
            "volume_display": _signed(volume_effect),
            "price_display": _signed(price_effect),
            "dearer": diff is not None and diff > 0,
            "extra": _extra(key, obj, base),
            "tips": tips,
        })

    if chosen:
        if len(chosen) == 1:
            only = next(iter(chosen))
            label = f"Итого: {estimate_sections.CATEGORY_LABELS.get(only, only)}"
        else:
            label = "Итого по выбранным видам работ"
        totals = [_total(label, rows, obj, base, lambda key: True)]
    else:
        totals = [_total(label, rows, obj, base, keep) for label, keep in TOTALS]
    grand = totals[-1]
    return {
        "object": obj,
        "base": base,
        "object_area_display": _number(obj.get("area")),
        "base_area_display": _number(base.get("area")),
        "rows": rows,
        "totals": totals,
        "summary": _summary(grand, names),
    }


def _summary(total, names):
    """Одна фраза над таблицей: насколько объект дороже базы и почему."""
    diff = total["diff_per_sqm"]
    if diff is None:
        return "Площадь не указана у одного из объектов — сравнить за м² нельзя."
    if round(diff) == 0:
        return f"«{names[0]}» за м² стоит столько же, сколько «{names[1]}»."
    word = "дороже" if diff > 0 else "дешевле"
    return (
        f"«{names[0]}» {word} «{names[1]}» на {format_number(round(abs(diff)))} ₽/м²: "
        f"за счёт проекта (объёмов) {_signed(total['volume_effect'])}, "
        f"за счёт цен {_signed(total['price_effect'])}, "
        f"не разложено {_signed(total['rest'])}."
    )
