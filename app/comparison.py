"""Putting the cost of different objects on one scale.

Two objects priced four years apart, one of them under a different rate of
VAT, cannot be compared by their figures alone: the difference would be
mostly about when the contract was signed. This brings them together — but
only when asked. Left alone it changes nothing, because the first question
anyone has of a project is what it cost, not what it would have cost in
today's money.
"""

import re
from dataclasses import dataclass, field as dataclass_field, replace as dataclass_replace
from datetime import date
from decimal import Decimal

from . import cost_increase, estimate_sections, extractors, passport as passport_module
from . import project_filter
from .passport import format_number

# The three ways to look at money across projects signed under different
# VAT rates — spelled out as named modes rather than left as "a rate, or
# None" for the page to puzzle out, because the third mode ("own") and the
# first ("net", a target of exactly 0%) would otherwise both have to be
# read off the same falsy-vs-None distinction a stray bug could erase.
VAT_MODE_OWN = "own"
VAT_MODE_NET = "net"
VAT_MODE_CUSTOM = "custom"

DEFAULT_VAT_RATE = 22.0
DEFAULT_INFLATION = 12.0


def default_target_year():
    """The year money gets brought to when no other year is chosen — today's,
    asked for on every request. A constant taken once at import went stale
    the moment the calendar turned: a server running since December went on
    bringing January's figures to the year before."""
    return date.today().year

NOTE_NO_ESTIMATE = "смета не загружена"
NOTE_NO_AREA = "рубли, не ₽/м²: общая площадь неизвестна"
NOTE_NO_VAT = "без поправки на НДС: ставка неизвестна"
NOTE_NO_YEAR = "без поправки на инфляцию: год подписания неизвестен"
NOTE_NO_INCREASE = "без файла удорожания"
NOTE_NO_PREDICTED_INCREASE = "нет файла прогнозируемого удорожания"

_YEAR_RE = re.compile(r"(19|20)\d{2}")


@dataclass(frozen=True)
class Adjustments:
    """What to bring the figures to. ``None`` means "leave them alone"."""

    vat_rate: float = None
    inflation: float = None
    target_year: int = dataclass_field(default_factory=default_target_year)

    @property
    def applied(self) -> bool:
        return self.vat_rate is not None or self.inflation is not None

    @property
    def vat_mode(self) -> str:
        """Which of the three scenarios this is — for the form to show the
        right radio checked. The maths itself never asks this question, only
        ``vat_rate``: ``None`` acts on nothing, any number (0 included) is a
        target every project gets carried to."""
        if self.vat_rate is None:
            return VAT_MODE_OWN
        if self.vat_rate == 0.0:
            return VAT_MODE_NET
        return VAT_MODE_CUSTOM

    @property
    def vat_display(self) -> str:
        """What to put in the field — the chosen rate, or the default when the
        correction is off, so switching it on doesn't start from an empty box."""
        return _percent_text(
            self.vat_rate if self.vat_rate is not None else DEFAULT_VAT_RATE
        )

    @property
    def inflation_display(self) -> str:
        return _percent_text(
            self.inflation if self.inflation is not None else DEFAULT_INFLATION
        )


def _percent_text(value) -> str:
    return f"{value:g}".replace(".", ",")


def parse_percent(text):
    """A percentage written any of the ways a person writes one."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    if text is None:
        return None
    return extractors.parse_number(str(text).replace("%", " "))


def parse_year(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        year = int(value)
        return year if 1900 <= year <= 2100 else None
    match = _YEAR_RE.search(str(value or ""))
    return int(match.group()) if match else None


# A VAT rate outside this range isn't a tax rate a person meant to type —
# it's a stray digit or an adversarial query string — and would otherwise
# sit in ``project_factor``'s numerator undisturbed.
VAT_RATE_RANGE = (0.0, 100.0)

# An inflation rate outside this range compounds, over decades, into a
# number a 64-bit float can't hold — ``(1 + rate/100) ** years`` overflows
# for an old enough signing year long before the rate itself looks absurd.
# The floor sits above -100%: at exactly -100% the base of that power goes
# to zero, and every year past the target collapses the multiplier to it.
INFLATION_RANGE = (-99.0, 500.0)


def _percent_in_range(text, low, high):
    """The figure, or None if it can't be read or doesn't land in
    ``[low, high]`` — out of range is treated exactly like unreadable: both
    are "not a usable answer to this question", not "a value to act on"."""
    value = parse_percent(text)
    if value is None or not (low <= value <= high):
        return None
    return value


def adjustments_from_args(args, year_key="year") -> Adjustments:
    """Read the settings off the page's own address.

    ``year_key`` names the target-year field: a page that also carries the
    «Год подписания» filter (whose key is ``year``) reads it under another
    name, or the filter would pick up the inflation year as its own.

    VAT reads as one of three named modes (``vat_mode`` — see
    ``VAT_MODE_OWN``/``VAT_MODE_NET``/``VAT_MODE_CUSTOM``) rather than a
    checkbox next to a figure: the three read as genuinely different
    questions ("what did it actually cost", "what would it cost with no tax
    at all", "what would it cost at one rate everyone shares") and a single
    on/off switch left the middle one reachable only by typing 0 into a box
    that looked like it was asking for the third. Missing or unrecognised
    text here — someone editing the address bar by hand — falls back to
    "own", the same as never having asked at all.

    Inflation keeps its own switch (``inflation_on``): an unticked checkbox
    submits nothing at all, which is exactly the behaviour wanted, and it
    keeps zero per cent — "bring these to one year, and tell me which ones
    have no year" — distinguishable from no correction at all.

    A switch or mode that's on with an unreadable figure beside it — or one
    outside a sane range for what it claims to be — falls back to the
    default rather than silently doing nothing, or worse, feeding the maths
    a number it can't survive.
    """
    vat_mode = args.get("vat_mode")
    if vat_mode == VAT_MODE_NET:
        vat = 0.0
    elif vat_mode == VAT_MODE_CUSTOM:
        vat = _percent_in_range(args.get("vat"), *VAT_RATE_RANGE)
        if vat is None:
            vat = DEFAULT_VAT_RATE
    else:
        vat = None

    inflation = None
    if args.get("inflation_on"):
        inflation = _percent_in_range(args.get("inflation"), *INFLATION_RANGE)
        if inflation is None:
            inflation = DEFAULT_INFLATION

    year = parse_year(args.get(year_key)) or default_target_year()
    return Adjustments(vat_rate=vat, inflation=inflation, target_year=year)


# Условия договора — те же пять, что стоят в паспорте договора на странице
# проекта, и в том же порядке. Список берётся оттуда, а не пишется здесь
# заново, чтобы новое условие появлялось в сравнении само.
TERMS_FIELDS = passport_module.CONTRACT_FIELDS

TERMS_EMPTY = "—"


def build_terms_table(slugs, passports):
    """Условия договора по проектам, или None, когда их ни у кого нет.

    Одна и та же таблица идёт и на страницу, и в PDF: собирается здесь, чтобы
    разойтись они не могли.

    Строки — постоянный список из пяти условий: прочерк напротив проекта
    сообщает, что этого условия у него не нашлось, и это тоже ответ. А вот
    таблица целиком из прочерков не сообщает ничего — там, где ни у одного
    проекта протокол не прочитан, её нет вовсе.
    """
    rows = []
    for field in TERMS_FIELDS:
        # Клетки лежат под именем cells, а не values: у словаря есть метод
        # values(), и шаблон взял бы метод вместо данных.
        cells = []
        for slug in slugs:
            value = passports[slug].get(field)
            text = str(value).strip() if value is not None else ""
            cells.append(text or TERMS_EMPTY)
        rows.append({
            "field": field,
            "label": passport_module.CONTRACT_FIELD_LABELS.get(field, field),
            "cells": cells,
        })

    if all(cell == TERMS_EMPTY for row in rows for cell in row["cells"]):
        return None
    return {"rows": rows}


def project_factor(vat, year_signed, adjustments):
    """``(multiplier, notes)`` for one project's figures.

    One multiplier serves the whole column: both corrections are a constant
    per project, so the order they are applied in doesn't matter and a
    section's share of the total is left untouched.
    """
    factor = 1.0
    notes = []

    if adjustments.vat_rate is not None:
        # Read the way a person writes the field — «НДС 20%», «без НДС» —
        # and only within 0–100%, so the divisor below is never zero or
        # negative: anything else is treated as an unread rate.
        source = passport_module.parse_vat_rate(vat)
        if source is None:
            notes.append(NOTE_NO_VAT)
        else:
            factor *= (100.0 + adjustments.vat_rate) / (100.0 + source)

    if adjustments.inflation is not None:
        year = parse_year(year_signed)
        if year is None:
            notes.append(NOTE_NO_YEAR)
        else:
            factor *= (1.0 + adjustments.inflation / 100.0) ** (
                adjustments.target_year - year
            )

    return factor, notes


def without_inflation(adjustments):
    """The same corrections minus inflation — for удорожание.

    An estimate is priced in its signing year, so inflation brings it to the
    target year. Удорожание is not: its supplementary agreements were signed
    later, at the prices of their own time, and the forecast is priced today
    — and much of it is the price growth itself. Inflating it from the
    signing year too would count the same growth twice. VAT still applies:
    it is in every rouble alike.
    """
    return dataclass_replace(adjustments, inflation=None)


def _money(value):
    return format_number(round(value)) if value is not None else None


def _as_float_costs(costs_by_slug):
    """``costs_by_slug`` (``Decimal`` money, straight from
    ``estimate_sections``/``excel_report.estimate_costs``) converted to
    plain ``float``.

    Everything this module does with a cost from here on is a ratio or a
    derived display value already — a VAT/inflation factor, a ₽/м² rate, a
    deviation from another project's figure, a share of a total — never a
    sum across many estimate lines that would compound a float's rounding
    the way the review flagged. That summation already happened upstream,
    in Decimal, where the many terms actually are; converting once at the
    door here keeps the rest of this module's arithmetic exactly what it
    was before Decimal existed anywhere in this codebase.
    """
    return {
        slug: {key: float(value) for key, value in costs.items()}
        for slug, costs in (costs_by_slug or {}).items()
    }


def _source_vat(passport):
    """The rate the estimate was priced at — the same one the Excel report
    and the project page use (``passport.effective_vat``): a rate from a
    document or a person as it stands, one guessed from the signing year
    following the year as it is now."""
    return passport_module.effective_vat(passport)


def _column(slug, passport, costs, adjustments, extra_notes=()):
    factor, notes = project_factor(
        _source_vat(passport), passport.get("year_signed"), adjustments,
    )
    vat_factor, _ = project_factor(
        _source_vat(passport), passport.get("year_signed"), without_inflation(adjustments),
    )
    area = passport.get("total_area_sqm")
    if not costs:
        notes.insert(0, NOTE_NO_ESTIMATE)
    elif not area:
        notes.insert(0, NOTE_NO_AREA)
    notes.extend(note for note in extra_notes if note)
    return {
        "slug": slug,
        "name": passport.get("project_name") or slug,
        "factor": factor,
        # Для удорожания — без инфляции (см. ``without_inflation``).
        "vat_factor": vat_factor,
        "area": area if area else None,
        "has_estimate": bool(costs),
        "per_sqm": bool(costs and area),
        "notes": notes,
    }


def _adjusted_costs(column, base, extra):
    """One project's sections with the corrections applied: the estimate
    part by the column's full factor, the удорожание part by its VAT-only
    one (see ``without_inflation``)."""
    return {
        key: base.get(key, 0.0) * column["factor"] + extra.get(key, 0.0) * column["vat_factor"]
        for key in base.keys() | extra.keys()
    }


def _cell(column, costs, key):
    """One project's figure for one section, ``costs`` already corrected
    (``_adjusted_costs``).

    Empty is not zero here: a section the estimate doesn't carry has no
    figure, while a section it carries at nought really did cost nothing.
    """
    value = costs.get(key)
    if value is None:
        return {"value": None, "display": "—", "deviation": None, "deviation_display": "",
                "per_sqm": column["per_sqm"]}
    if column["per_sqm"]:
        value = value / column["area"]
    return {"value": value, "display": _money(value), "deviation": None,
            "deviation_display": "", "per_sqm": column["per_sqm"]}


# Шкала отклонения для заливки тепловой карты, ±%. Одна на всю таблицу: если
# у каждой строки она своя, ячейки перестают сравниваться между собой и
# смысл теряется.
DEVIATION_SCALE = 50.0

# Ниже этой доли раздел приглушается. «Гидроизоляция» даёт +90%, но в деньгах
# это 503 ₽/м² при итоге 139 000 — ярко-красный процент там поднимает тревогу
# на ровном месте.
MINOR_SHARE = 1.0


# Прозрачность заливки ячейки в тепловом виде таблицы разделов. Нижняя
# граница не нулевая: у отклонения около 0% заливка должна читаться «почти
# прозрачной», а не полностью исчезать — иначе ячейка без заливки не
# отличается от «нет данных». Верхняя — не 100%: сплошная заливка сделала бы
# число под ней нечитаемым.
HEAT_MIN_MIX = 8.0
HEAT_MAX_MIX = 40.0


def _add_heat(cell):
    """Заливка ячейки по силе отклонения — тепловая карта таблицы разделов.

    ``color-mix()`` смешивает готовый цвет с прозрачностью вместо
    захардкоженного rgba, но токен для перерасхода и токен для экономии
    выбраны по разным причинам:

    - перерасход — ``--red``: «дороже» само по себе везде в этом
      приложении читается этим красным, менять тут нечего.
    - экономия — свой собственный ``--heat-savings``, а не ``--accent``.
      ``--accent`` в этой таблице до сих пор случайно совпадал с «дешевле»
      только потому, что так исторически сложилось у бара; но в теме
      «Опал» и вообще как акцентный цвет темы он означает «главное
      действие», а не «дешевле», и в других темах бывает бирюзовым или
      фиолетовым — цвет заливки перестаёт однозначно читаться как «синее
      дешевле». ``--heat-savings`` — свой фиксированный синий (см. :root),
      привязанный только к этой таблице, не к общей семантике «лучше».

    ``heat_mix`` хранит ту же силу заливки числом (0–100) рядом с готовой
    CSS-строкой: PDF рисует ту же плашку через reportlab, где `color-mix()`
    не распарсить, и берёт готовое число вместо того, чтобы пересчитывать
    формулу второй раз в другом файле.
    """
    deviation = cell["deviation"]
    if deviation is None:
        cell["heat_bg"] = None
        cell["heat_mix"] = None
        return
    magnitude = abs(deviation) * 100
    mix = HEAT_MIN_MIX + min(1.0, magnitude / DEVIATION_SCALE) * (HEAT_MAX_MIX - HEAT_MIN_MIX)
    token = "--red" if deviation > 0 else "--heat-savings"
    cell["heat_bg"] = f"color-mix(in srgb, var({token}) {mix:.1f}%, transparent)"
    cell["heat_mix"] = mix


def _add_deviations(cells):
    """How each project stands against the first one chosen.

    Against the first rather than against the cheapest: the first column is
    the one being asked about, and the rest are the yardstick.

    Only between figures in the same unit: a column with no known area stays
    in plain roubles while the base is in ₽/м² (or the other way round), and
    a million roubles against a thousand per square metre is no deviation at
    all — it read as "+99 900%" with a full red fill.
    """
    base = cells[0]["value"] if cells else None
    if base:
        for cell in cells[1:]:
            if cell["value"] is None or cell["per_sqm"] != cells[0]["per_sqm"]:
                continue
            cell["deviation"] = cell["value"] / base - 1.0
            cell["deviation_display"] = (
                f"{cell['deviation'] * 100:+.0f}%".replace("-", "−")
            )
    for cell in cells:
        _add_heat(cell)


def _percent(baseline, current):
    """Mirrors ``cost_increase._percent``: the increase as a share of
    ``baseline``, or ``None`` where there is nothing to take a share of."""
    if not baseline:
        return None if current else 0.0
    return (float(current) / float(baseline) - 1.0) * 100.0


def predicted_report_as_increase(report, estimate_totals):
    """A ``predicted_increase.Report`` reshaped into a ``cost_increase.Report``,
    so ``build_increase_summary`` below can read predicted figures with the
    exact same code that reads signed ones.

    A predicted-increase row already states its own increase (no "было"/
    "стало" pair to compare) — it names ``estimate_totals``'s matching
    section as the baseline and its amount as the delta straight off,
    the same arithmetic ``cost_increase.build_report`` does once it has
    ``baseline`` and ``current``. ``estimate_totals`` empty (no estimate to
    measure from) leaves every baseline at zero, so the report comes back
    with ``from_estimate=False`` and no percentage — same as a signed report
    with no estimate, except there is no "было" left to fall back to.

    Every section the estimate prices gets a row here, not only the ones the
    predicted-increase file happens to mention: a section the file is silent
    about hasn't been forecast to move, which is a delta of zero against its
    own baseline, not an absence — dropping it would understate the total
    baseline this report measures its percentage against, and inflate every
    percentage that comes out of it.
    """
    estimate_totals = {
        key: (value if isinstance(value, Decimal) else Decimal(str(value)))
        for key, value in (estimate_totals or {}).items()
    }
    from_estimate = bool(estimate_totals)
    by_key = {row.key: row for row in report.rows}

    rows = []
    for key in estimate_sections.CATEGORY_KEYS:
        if key not in by_key and key not in estimate_totals:
            continue
        source_row = by_key.get(key)
        amount = source_row.amount if source_row else Decimal("0")
        baseline = estimate_totals.get(key, Decimal("0"))
        current = baseline + amount
        rows.append(cost_increase.Row(
            key=key,
            label=source_row.label if source_row else estimate_sections.CATEGORY_LABELS.get(key, key),
            sources=source_row.sources if source_row else [],
            was=baseline, now=current, estimate=estimate_totals.get(key),
            baseline=baseline, current=current, delta=amount,
            percent=_percent(baseline, current), source=cost_increase.FROM_NOW,
        ))

    baseline_total = sum((row.baseline for row in rows), Decimal("0"))
    current_total = sum((row.current for row in rows), Decimal("0"))
    total = cost_increase.Row(
        key=None, label="Итого", sources=[],
        was=baseline_total, now=current_total,
        estimate=(
            sum((row.estimate or Decimal("0") for row in rows), Decimal("0"))
            if from_estimate else None
        ),
        baseline=baseline_total, current=current_total,
        delta=current_total - baseline_total,
        percent=_percent(baseline_total, current_total), source=cost_increase.FROM_NOW,
    )
    return cost_increase.Report(
        rows=rows, total=total, unmatched=report.unmatched, from_estimate=from_estimate,
    )


def combine_increase_reports(signed_report, predicted_report):
    """Подписанное и прогнозируемое удорожание одного проекта, сложенные в
    один отчёт для блока «Удорожание проектов» — та же «смета → итоговая
    стоимость», что и в инвестор-сводке (``investor_summary._row``), только
    по разделам сметы, а не одной суммой.

    Оба отчёта уже измерены от одной и той же сметы (``signed_report`` —
    настоящий отчёт по файлу удорожания, ``predicted_report`` —
    ``predicted_report_as_increase`` того же проекта), так что база раздела
    в них совпадает и складывать нужно только дельту. ``None`` только там,
    где нет ни одного из двух отчётов — тогда и складывать нечего.
    """
    reports = [r for r in (signed_report, predicted_report) if r is not None]
    if not reports:
        return None

    by_key = {}
    for report in reports:
        for row in report.rows:
            entry = by_key.get(row.key)
            if entry is None:
                by_key[row.key] = {
                    "label": row.label, "sources": list(row.sources),
                    "baseline": row.baseline, "delta": row.delta,
                }
            else:
                entry["sources"] += list(row.sources)
                entry["delta"] += row.delta

    from_estimate = any(report.from_estimate for report in reports)
    rows = []
    for key in estimate_sections.CATEGORY_KEYS:
        entry = by_key.get(key)
        if entry is None:
            continue
        baseline, delta = entry["baseline"], entry["delta"]
        current = baseline + delta
        rows.append(cost_increase.Row(
            key=key, label=entry["label"], sources=entry["sources"],
            was=baseline, now=current, estimate=baseline if from_estimate else None,
            baseline=baseline, current=current, delta=delta,
            percent=_percent(baseline, current), source=cost_increase.FROM_NOW,
        ))

    baseline_total = sum((row.baseline for row in rows), Decimal("0"))
    current_total = sum((row.current for row in rows), Decimal("0"))
    total = cost_increase.Row(
        key=None, label="Итого", sources=[],
        was=baseline_total, now=current_total,
        estimate=baseline_total if from_estimate else None,
        baseline=baseline_total, current=current_total,
        delta=current_total - baseline_total,
        percent=_percent(baseline_total, current_total), source=cost_increase.FROM_NOW,
    )
    unmatched = [name for report in reports for name in report.unmatched]
    return cost_increase.Report(
        rows=rows, total=total, unmatched=unmatched, from_estimate=from_estimate,
    )


def _apply_increase(slugs, base_by_slug, extra_by_slug, reports):
    """``(base_by_slug, extra_by_slug, notes)`` with every section the
    cost-increase workbook covers brought to its figure — the workbook's
    "стало" where a section was restated, the estimate's own figure
    everywhere else — so "with additional works" means exactly the same
    thing here as it does on the удорожание block.

    The figure stays in two parts: what it is measured from (the estimate,
    or "было" without one) in ``base`` and the change on top in ``extra`` —
    they are corrected differently (see ``without_inflation``).

    A project with no cost-increase file keeps its estimate figures as they
    are (there is nothing to add them to) and gets ``NOTE_NO_INCREASE`` so
    the unchanged number isn't mistaken for "no additional works happened".
    """
    reports = reports or {}
    base_by_slug, extra_by_slug = dict(base_by_slug), dict(extra_by_slug)
    notes = {}
    for slug in slugs:
        costs = base_by_slug.get(slug)
        report = reports.get(slug)
        if report is None:
            if costs:
                notes[slug] = NOTE_NO_INCREASE
            continue
        base = dict(costs or {})
        extra = dict(extra_by_slug.get(slug) or {})
        for row in report.rows:
            base[row.key] = float(row.baseline)
            extra[row.key] = extra.get(row.key, 0.0) + float(row.delta)
        base_by_slug[slug], extra_by_slug[slug] = base, extra
    return base_by_slug, extra_by_slug, notes


def _apply_predicted_increase(slugs, base_by_slug, extra_by_slug, predicted_increase_by_slug):
    """``(extra_by_slug, notes)`` with each project's predicted cost-increase
    file (``{slug: {section_key: Decimal}}``, straight from
    ``predicted_increase.Report.rows``) added onto the matching sections —
    into the удорожание part, since a forecast is priced today —
    unlike the old VIS claims registry, this file prices every kind of work
    it covers, not just engineering systems, so each figure lands on its own
    line rather than all of it going to one.

    A project with no predicted-increase file keeps its section figures as
    they are and gets ``NOTE_NO_PREDICTED_INCREASE``, the same way a project
    with no cost-increase file is noted under ``_apply_increase`` rather
    than left looking untouched by coincidence.
    """
    predicted_increase_by_slug = predicted_increase_by_slug or {}
    extra_by_slug = dict(extra_by_slug)
    notes = {}
    for slug in slugs:
        by_section = predicted_increase_by_slug.get(slug)
        if not by_section:
            if base_by_slug.get(slug) or extra_by_slug.get(slug):
                notes[slug] = NOTE_NO_PREDICTED_INCREASE
            continue
        extra = dict(extra_by_slug.get(slug) or {})
        for key, amount in by_section.items():
            extra[key] = extra.get(key, 0.0) + float(amount)
        extra_by_slug[slug] = extra
    return extra_by_slug, notes


def build_section_table(
    slugs, passports, costs_by_slug, adjustments, reports=None, use_increase=False,
    predicted_increase_by_slug=None, use_predicted_increase=False,
):
    """The section-by-section comparison, or None when there is nothing to show.

    Returns None if not one of the chosen projects has an estimate: a table of
    nothing but dashes only takes up the screen.

    ``use_increase`` swaps each project's estimate figures for its
    cost-increase workbook's current ones (see ``_apply_increase``) — the
    same underlying figures the удорожание block already computes from
    ``reports``, just folded into this table instead of shown apart from it.

    ``use_predicted_increase`` adds each project's predicted cost-increase
    file onto the sections it prices (see ``_apply_predicted_increase``) —
    independent of ``use_increase``: on top of the swapped "стало" figure
    where both are on, on top of the plain estimate where only this one is.
    """
    base_by_slug = _as_float_costs(costs_by_slug)
    extra_by_slug = {}
    increase_notes = {}
    if use_increase:
        base_by_slug, extra_by_slug, increase_notes = _apply_increase(
            slugs, base_by_slug, extra_by_slug, reports,
        )
    predicted_notes = {}
    if use_predicted_increase:
        extra_by_slug, predicted_notes = _apply_predicted_increase(
            slugs, base_by_slug, extra_by_slug, predicted_increase_by_slug,
        )
    if not any(base_by_slug.get(slug) or extra_by_slug.get(slug) for slug in slugs):
        return None

    columns = [
        _column(
            slug, passports[slug],
            {**(base_by_slug.get(slug) or {}), **(extra_by_slug.get(slug) or {})},
            adjustments,
            extra_notes=(increase_notes.get(slug), predicted_notes.get(slug)),
        )
        for slug in slugs
    ]
    # Already corrected: the estimate part by the full factor, удорожание by
    # the VAT-only one — one rouble figure per section from here on.
    costs_by_slug = {
        column["slug"]: _adjusted_costs(
            column,
            base_by_slug.get(column["slug"]) or {},
            extra_by_slug.get(column["slug"]) or {},
        )
        for column in columns
    }

    rows = []
    for key in estimate_sections.CATEGORY_KEYS:
        cells = [_cell(column, costs_by_slug.get(column["slug"]) or {}, key)
                 for column in columns]
        if all(cell["value"] is None for cell in cells):
            # A section none of the estimates carries is a row of dashes, and
            # seventeen rows is already a lot to read.
            continue
        _add_deviations(cells)
        rows.append({
            "key": key,
            "label": estimate_sections.CATEGORY_LABELS[key],
            "cells": cells,
        })

    total = []
    for column in columns:
        costs = costs_by_slug.get(column["slug"]) or {}
        if not costs:
            total.append({"value": None, "display": "—", "deviation": None,
                          "deviation_display": "", "per_sqm": column["per_sqm"]})
            continue
        value = sum(costs.values())
        if column["per_sqm"]:
            value = value / column["area"]
        total.append({"value": value, "display": _money(value), "deviation": None,
                      "deviation_display": "", "per_sqm": column["per_sqm"]})
    _add_deviations(total)
    # По убыванию доли, а не в порядке из сметы: первым идёт то, из чего
    # стоимость в основном и складывается. Итоговая строка живёт отдельно и
    # в сортировке не участвует — она всегда последняя.
    rows.sort(
        key=lambda row: (
            row["cells"][0]["value"] if row["cells"][0]["value"] is not None else -1.0
        ),
        reverse=True,
    )
    _add_weights(rows, total[0]["value"] if total else None)
    return {
        "columns": columns,
        "rows": rows,
        "total": {"label": "Итого СМР", "cells": total},
        "adjustments": adjustments,
        "use_increase": use_increase,
        "use_predicted_increase": use_predicted_increase,
    }


UNIT_MONEY = "money"
UNIT_PER_SQM = "per_sqm"
UNIT_AREA = "area"

# What the two cards put side by side. Money is corrected for VAT and
# inflation like everything else on the page; areas are not — a square metre
# in 2020 is a square metre in 2026.
PAIR_METRICS = [
    ("contract_price", "Цена работ по договору", UNIT_MONEY),
    ("contract_per_sqm", "Цена работ на 1 м²", UNIT_PER_SQM),
    ("total_area", "Общая площадь комплекса", UNIT_AREA),
    ("underground_area", "Площадь подземной части", UNIT_AREA),
    ("aboveground_area", "Площадь надземной части", UNIT_AREA),
    ("estimate_total", "Итого СМР по смете", UNIT_MONEY),
    ("estimate_per_sqm", "Итого СМР на 1 м²", UNIT_PER_SQM),
]


def _format_metric(value, unit):
    if value is None:
        return "—"
    if unit == UNIT_MONEY:
        # Полным числом, а не в миллионах: цену договора и итог сметы сверяют
        # с самими документами, а «18 364 млн ₽» прячет ровно те знаки, по
        # которым сверяют. Копейки — до целых рублей: на десяти знаках они
        # ничего не решают, как и десятая метра на площади ниже.
        return f"{format_number(round(value))} ₽"
    if unit == UNIT_PER_SQM:
        return f"{format_number(round(value))} ₽/м²"
    # Whole square metres: a tenth of a metre on a building of a hundred
    # thousand is noise, and "131 940.40 м²" reads worse than the figure is
    # worth.
    return f"{format_number(round(value))} м²"


def _signed(value, unit):
    if value is None:
        return ""
    sign = "+" if value > 0 else "−" if value < 0 else ""
    return f"{sign}{_format_metric(abs(value), unit)}"


def _metric_values(passport, costs, factor):
    """Every figure the cards can show, for one project."""
    area = passport.get("total_area_sqm") or None
    price = passport.get("contract_price_rub")
    price = price * factor if price is not None else None
    estimate = sum(costs.values()) * factor if costs else None
    return {
        "contract_price": price,
        "contract_per_sqm": price / area if price is not None and area else None,
        "total_area": area,
        "underground_area": passport.get("underground_area_sqm"),
        "aboveground_area": passport.get("aboveground_area_sqm"),
        "estimate_total": estimate,
        "estimate_per_sqm": estimate / area if estimate is not None and area else None,
    }


def build_pair_cards(left, right, passports, costs_by_slug, adjustments):
    """Two objects head to head, or None when there aren't two to compare.

    The difference is read left to right — how the right-hand object stands
    against the left-hand one — because that is the order they are chosen in.
    Money is coloured (dearer is red), area is not: a bigger building is
    neither better nor worse.
    """
    if not left or not right or left == right:
        return None
    if left not in passports or right not in passports:
        return None

    costs_by_slug = _as_float_costs(costs_by_slug)
    sides = []
    for slug in (left, right):
        passport = passports[slug]
        factor, notes = project_factor(
            _source_vat(passport), passport.get("year_signed"), adjustments,
        )
        costs = costs_by_slug.get(slug) or {}
        sides.append({
            "slug": slug,
            "name": passport.get("project_name") or slug,
            "notes": notes,
            "values": _metric_values(passport, costs, factor),
            "costs": {key: value * factor for key, value in costs.items()},
            "area": passport.get("total_area_sqm") or None,
        })

    metrics = []
    for key, label, unit in PAIR_METRICS:
        a, b = sides[0]["values"][key], sides[1]["values"][key]
        metrics.append({
            "label": label,
            "unit": unit,
            "left": _format_metric(a, unit),
            "right": _format_metric(b, unit),
            "delta_display": _percent_change(a, b),
            "diff_display": _signed(b - a, unit) if a is not None and b is not None else "",
            "dearer": None if a is None or b is None or unit == UNIT_AREA else b > a,
        })

    sections = _section_deltas(sides)
    # Для строки «Итого» в waterfall-виде того же блока — тем же _signed,
    # что и у каждой строки выше, чтобы формат (знак, пробел-разделитель,
    # единица) не разъехался между строкой и итогом. Сама sections не
    # трогается: это отдельное поле, бары-вид его не читает.
    sections_per_sqm = bool(sides[0]["area"] and sides[1]["area"])
    sections_total_display = _signed(
        sum(row["difference"] for row in sections),
        UNIT_PER_SQM if sections_per_sqm else UNIT_MONEY,
    ) if sections else ""

    return {
        "left": sides[0],
        "right": sides[1],
        "metrics": metrics,
        "sections": sections,
        "sections_total_display": sections_total_display,
    }


def _percent_change(before, after):
    if before is None or after is None or not before:
        return ""
    change = after / before - 1.0
    return f"{change * 100:+.1f} %".replace("-", "−").replace(".", ",")


def _section_deltas(sides):
    """Where the right-hand object's money goes that the left-hand one's does
    not, section by section, biggest difference first.

    Compared per square metre wherever both objects have an area — two
    buildings of different size have little to say to each other in roubles.
    """
    per_sqm = bool(sides[0]["area"] and sides[1]["area"])

    rows = []
    for key in estimate_sections.CATEGORY_KEYS:
        values = []
        for side in sides:
            value = side["costs"].get(key)
            if value is not None and per_sqm:
                value = value / side["area"]
            values.append(value)
        if values[0] is None and values[1] is None:
            continue
        difference = (values[1] or 0.0) - (values[0] or 0.0)
        rows.append({
            "key": key,
            "label": estimate_sections.CATEGORY_LABELS[key],
            "difference": difference,
            "display": _signed(difference, UNIT_PER_SQM if per_sqm else UNIT_MONEY),
            "dearer": difference > 0,
        })

    peak = max((abs(row["difference"]) for row in rows), default=0.0)
    for row in rows:
        row["width_pct"] = round(abs(row["difference"]) / peak * 100, 1) if peak else 0
    rows.sort(key=lambda row: abs(row["difference"]), reverse=True)
    return rows


def _share_text(share):
    """Долю пишем с одним знаком, пока она меньше десяти процентов: разница
    между 0,4% и 1,6% там существеннее, чем между 28% и 28,4%."""
    if share is None:
        return ""
    if share < 10:
        return f"{share:.1f}%".replace(".", ",")
    return f"{share:.0f}%"


def _add_weights(rows, base_total):
    """Полоска доли раздела — по колонке базового проекта, и только по ней.

    Самый дорогой раздел базы занимает трек целиком, остальные — сколько
    приходится на них. Масштаб именно от крупнейшего раздела, а не от итога:
    иначе даже фасад со своими 28% занимал бы четверть трека, а всё, что
    меньше пяти процентов, слилось бы в точку.

    Раньше ширина бралась как максимум по всем колонкам сразу — и раздел,
    дорогой у соседнего проекта, рисовался длинной полоской, хотя у базы там
    стояла мелочь: гидроизоляция занимала 15% трека при доле в 0,4%.
    """
    values = [row["cells"][0]["value"] for row in rows]
    peak = max((value for value in values if value is not None), default=0.0)

    for row, value in zip(rows, values):
        row["width_pct"] = (
            round(value / peak * 100, 1) if value is not None and peak else 0
        )
        row["share"] = (
            value / base_total * 100 if value is not None and base_total else None
        )
        row["share_display"] = _share_text(row["share"])
        row["minor"] = row["share"] is not None and row["share"] < MINOR_SHARE


# --- удорожание по проектам ------------------------------------------------

# Порог, ниже которого движение считается округлением, а не удорожанием. Тот
# же рубль, что и в чтении файла удорожания: считать раздел «подорожавшим»
# из-за копейки нельзя, иначе частота «дорожает в 5 из 5» перестанет что-то
# значить.
INCREASE_EPSILON = 1.0


def _project_increase(slug, passport, report, factor):
    """Удорожание одного проекта — одной строкой для диаграммы.

    Деньги приводятся к выбранному НДС, как и всё остальное на странице, но
    не на инфляцию (см. ``without_inflation``): удорожание подписано позже
    договора, по ценам своего времени, и во многом само и есть рост цен. И
    смета, от которой здесь мерен процент, приводится тем же множителем,
    чтобы процент по сумме оставался настоящим отношением. Процент
    множитель не задевает — он отношение внутри одного проекта, и поправка
    сокращается. Площадь — тоже: квадратный метр 2020 года это квадратный метр
    2026-го, поправляется только то, что в рублях.

    ``factor`` — None, когда включённую поправку к проекту применить нельзя
    (см. ``_project_factor_or_exclude``). Тогда рублей у него нет вовсе:
    непересчитанная сумма рядом с пересчитанными читалась бы как
    пересчитанная. Процент остаётся — поправка в нём всё равно сокращается.
    """
    total = report.total
    area = passport.get("total_area_sqm") or None
    if factor is None:
        baseline = delta = per_sqm = None
    else:
        # cost_increase.Row's money fields are Decimal (see
        # cost_increase._amount) — converted to float here, at the door into
        # this module's own ratio-and-factor arithmetic, same as
        # _as_float_costs does for estimate costs.
        baseline = float(total.baseline) * factor
        delta = float(total.delta) * factor
        per_sqm = delta / area if area else None
    return {
        "slug": slug,
        "name": passport.get("project_name") or slug,
        "baseline": baseline,
        "delta": delta,
        "area": area,
        "per_sqm": per_sqm,
        "per_sqm_display": _signed(per_sqm, UNIT_PER_SQM) if per_sqm is not None else "—",
        "percent": total.percent,
        "percent_display": cost_increase.format_percent(total.percent) or "—",
        "money_display": _signed(delta, UNIT_MONEY) if delta is not None else "—",
        "dearer": total.delta > INCREASE_EPSILON,
        "from_estimate": report.from_estimate,
    }


def _work_rows(slugs, reports, factors, areas):
    """Виды работ по всем проектам сразу: как часто дорожают и на сколько.

    Частота считается от числа проектов, у которых этот вид работ вообще есть,
    а не от всех выбранных: раздела, которого у проекта нет, он не удорожал и
    не удержал, и записывать его в знаменатель нечестно.

    ₽/м² — по той же причине от площади только тех проектов, где этот вид
    работ есть. Делить на площадь всей выборки значило бы размазывать
    удорожание одного проекта по метрам остальных.

    Проект, к которому включённую поправку применить нельзя (его множитель в
    ``factors`` — None), идёт в частоту и в средний процент — поправка в них
    не участвует, — но не в рубли и не в ₽/м²: складывать его непересчитанную
    сумму с пересчитанными значило бы смешать деньги разных лет.
    """
    gathered = {}
    for slug in slugs:
        report = reports.get(slug)
        if report is None:
            continue
        factor = factors[slug]
        for row in report.rows:
            entry = gathered.setdefault(row.key, {
                "key": row.key,
                "label": estimate_sections.CATEGORY_LABELS.get(row.key, row.key),
                "delta": 0.0,
                # Сколько пересчитанных проектов легло в сумму: ни одного —
                # суммы у вида работ нет, а не ноль.
                "counted": 0,
                "area": 0.0,
                # Площадь известна у всех проектов, где этот вид работ есть.
                # Стоит хоть одному её не иметь — ₽/м² не считается вовсе:
                # сумма удорожания по всем проектам, поделённая на площадь
                # части из них, это не рубли на метр, а просто большое число.
                "areas_known": True,
                "projects_total": 0,
                "projects_up": 0,
                "percents": [],
            })
            if factor is not None:
                entry["delta"] += float(row.delta) * factor
                entry["counted"] += 1
                entry["area"] += areas.get(slug) or 0.0
                entry["areas_known"] = entry["areas_known"] and bool(areas.get(slug))
            entry["projects_total"] += 1
            if row.delta > INCREASE_EPSILON:
                entry["projects_up"] += 1
            if row.percent is not None:
                entry["percents"].append(row.percent)

    rows = list(gathered.values())
    for row in rows:
        if not row.pop("counted"):
            row["delta"] = None
        percents = row.pop("percents")
        row["avg_percent"] = sum(percents) / len(percents) if percents else None
        if row["avg_percent"] is not None:
            row["avg_percent_display"] = cost_increase.format_percent(row["avg_percent"])
        elif row["delta"] is not None and row["delta"] > INCREASE_EPSILON:
            # Работ, которых в сметах не было, ни у одного проекта: процента нет
            # ни у одной строки, и прочерк рядом с суммой в четыреста миллионов
            # читался бы как «неизвестно», а известно как раз всё.
            row["avg_percent_display"] = "новые работы"
        else:
            row["avg_percent_display"] = "—"
        row["frequency"] = row["projects_up"] / row["projects_total"]
        row["frequency_display"] = f'{row["projects_up"]} из {row["projects_total"]}'
        row["frequency_pct"] = round(row["frequency"] * 100, 1)
        row["delta_display"] = (
            _signed(row["delta"], UNIT_MONEY) if row["delta"] is not None else "—"
        )
        area = row.pop("area") if row.pop("areas_known") else None
        row["per_sqm"] = (
            row["delta"] / area if area and row["delta"] is not None else None
        )
        row["per_sqm_display"] = (
            _signed(row["per_sqm"], UNIT_PER_SQM) if row["per_sqm"] is not None else "—"
        )
        row["dearer"] = row["delta"] is not None and row["delta"] > INCREASE_EPSILON

    _scale(rows, "delta", "width_pct")
    # Сначала то, что дороже всего обошлось, — это и есть ответ на «какие работы
    # максимально ведут к удорожанию». Частота стоит рядом отдельным столбцом, и
    # по ней таблицу можно переупорядочить на месте. Вид работ без суммы — в
    # конце: сравнивать его с остальными по рублям нечем.
    rows.sort(
        key=lambda row: row["delta"] if row["delta"] is not None else float("-inf"),
        reverse=True,
    )
    return rows


def _scale(rows, value_key, width_key):
    """Ширины полосок по крупнейшему значению в выборке."""
    peak = max(
        (abs(row[value_key]) for row in rows if row[value_key] is not None),
        default=0.0,
    )
    for row in rows:
        row[width_key] = (
            round(abs(row[value_key]) / peak * 100, 1)
            if row[value_key] is not None and peak else 0
        )


def build_increase_summary(slugs, passports, reports, adjustments):
    """Удорожание по выбранным проектам, или None, когда его не с чего считать.

    ``reports`` — ``{slug: cost_increase.Report | None}``: у проекта без файла
    удорожания его нет, и в расчёт он не идёт. Ни одного файла на всю выборку —
    блока на странице нет вовсе: таблица из прочерков не сообщает ничего.
    """
    reports = reports or {}
    with_data = [slug for slug in slugs if reports.get(slug) is not None]
    if not with_data:
        return None

    # Только НДС, без инфляции (см. ``without_inflation``). Множитель None —
    # включённую поправку на НДС к проекту применить нельзя. Его рубли не
    # идут ни в один итог, как и в таблице средних, а процент идёт: поправка
    # в нём сокращается, и он верен и без неё.
    vat_only = without_inflation(adjustments)
    factors = {
        slug: _project_factor_or_exclude(passports[slug], vat_only)
        for slug in with_data
    }
    adjusted = [slug for slug in with_data if factors[slug] is not None]
    projects = [
        _project_increase(slug, passports[slug], reports[slug], factors[slug])
        for slug in with_data
    ]

    # Шкала — по крупнейшему значению в выборке: самый подорожавший проект
    # занимает свою половину трека целиком, остальные — сколько приходится на
    # них. Фиксированная шкала здесь не годится, потому что удорожание бывает и
    # в один процент, и в сорок. У процента и у ₽/м² шкалы свои: это разные
    # величины, и мерить их одной линейкой нечем.
    _scale(projects, "percent", "width_pct")
    _scale(projects, "per_sqm", "per_sqm_width_pct")

    percents = [p["percent"] for p in projects if p["percent"] is not None]
    average_percent = sum(percents) / len(percents) if percents else None
    counted = [p for p in projects if p["delta"] is not None]
    total_delta = sum(p["delta"] for p in counted) if counted else None
    total_baseline = sum(p["baseline"] for p in counted)
    weighted = (total_delta / total_baseline * 100) if total_baseline else None

    # ₽/м² — только когда площадь известна у всех учтённых в рублях проектов.
    # Иначе в одном столбце стояли бы рубли на метр и рубли просто, а итог
    # считался бы по части выборки и выглядел бы как по всей.
    areas = {slug: passports[slug].get("total_area_sqm") or None for slug in adjusted}
    per_sqm = bool(adjusted) and all(areas.values())
    total_area = sum(areas.values()) if per_sqm else None
    total_per_sqm = total_delta / total_area if total_area else None

    return {
        "projects": projects,
        "works": _work_rows(with_data, reports, factors, areas),
        "per_sqm": per_sqm,
        "total_per_sqm": total_per_sqm,
        "total_per_sqm_display": (
            _signed(total_per_sqm, UNIT_PER_SQM) if total_per_sqm is not None else "—"
        ),
        "total_area": total_area,
        "average_percent": average_percent,
        "average_percent_display": cost_increase.format_percent(average_percent) or "—",
        "total_delta": total_delta,
        "total_delta_display": (
            _signed(total_delta, UNIT_MONEY) if total_delta is not None else "—"
        ),
        # Средний процент и процент по сумме — разные числа, и разойтись они
        # могут сильно: маленький проект, подорожавший вдвое, тянет средний
        # вверх, а на сумму почти не влияет. Поэтому оба, и каждый подписан.
        "weighted_percent": weighted,
        "weighted_percent_display": cost_increase.format_percent(weighted) or "—",
        "projects_with_data": len(with_data),
        "projects_total": len(slugs),
        "without_estimate": [
            p["name"] for p in projects if not p["from_estimate"]
        ],
        # Не учтены в рублях: включённую поправку к ним применить нельзя.
        "unadjusted": [p["name"] for p in projects if p["delta"] is None],
        # Инфляция на странице включена, но к удорожанию не применялась.
        "inflation_skipped": adjustments.inflation is not None,
    }


# --- средние по объектам ----------------------------------------------------

GROUP_LABEL_ALL = "Все объекты"


def _grouped_slugs(slugs, passports, group_by):
    """``[(подпись строки, [слаги])]`` — одна строка на всю выборку без
    группировки, иначе одна на каждое встретившееся значение поля.

    Использует то же поле, ту же нормализацию года и то же «Не указано», что
    и фильтр списка проектов (``project_filter``) — переключатель этой
    таблицы и галочки там задают один и тот же вопрос, и отвечать на него
    по-разному было бы только путать.
    """
    if group_by is None:
        return [(GROUP_LABEL_ALL, list(slugs))]

    field, order = next(
        (field, order) for key, field, _label, order in project_filter.GROUPS
        if key == group_by
    )
    by_value = {}
    for slug in slugs:
        value = project_filter._value(passports[slug], field)
        by_value.setdefault(value, []).append(slug)

    return [
        (
            project_filter.display_label(group_by, value),
            by_value[value],
        )
        for value in project_filter._sorted_values(by_value, order)
    ]


def _average(values):
    return sum(values) / len(values) if values else None


def _project_factor_or_exclude(passport, adjustments):
    """The project's factor, or None if a correction is switched on but
    can't actually be applied to this object.

    ``project_factor`` itself never refuses — a project with no known
    signing year still gets a factor back, just 1.0, with the reason
    recorded as a note rather than acted on. That is right for a single
    project's own column, where the note sits right next to its own figure.
    An average mixes several projects into one number, and a 1.0 sitting
    quietly among genuinely adjusted factors doesn't read as "not adjusted"
    — it reads as "adjusted to no change", which is a different, wrong,
    claim. So here the note is not decoration: it means the object cannot
    honestly stand next to the others in this particular average, and the
    caller drops it — visibly, not silently — instead of blending it in.
    """
    factor, notes = project_factor(
        _source_vat(passport), passport.get("year_signed"), adjustments,
    )
    return None if notes else factor


def _averages_row(label, group_slugs, passports, costs_by_slug, adjustments):
    """Среднее за м² по смете и среднее по цене договора для одной строки
    таблицы.

    За м² — портфельное: сумма стоимости работ по всем объектам, у которых
    есть смета и площадь, делённая на сумму их площадей, а не среднее из
    отдельных ставок объектов. Простое среднее ставок даёт маленькому
    дорогому объекту тот же вес, что и крупному, и тянет число туда, где
    реальных денег на фоне остальных почти нет; портфельное отвечает на
    вопрос «сколько в среднем стоит квадратный метр во всей этой выборке
    денег», а не «какая тут типичная ставка».

    Цена по договору — всё ещё простое среднее по объектам, где она вписана:
    это не ставка на единицу чего-либо, портфельно взвешивать её не на что.

    Объект без сметы или без площади не участвует в среднем за м², но не
    выпадает из среднего по договору, если цена там есть, — и наоборот: это
    два разных вопроса, и у каждого свой знаменатель, отдельный от размера
    группы (``count``) — он остаётся её паспортом, а не подменяет собой ни
    один из знаменателей.
    """
    total_cost = 0.0
    total_area = 0.0
    per_sqm_count = 0
    contract_values = []
    excluded = []
    for slug in group_slugs:
        passport = passports[slug]
        factor = _project_factor_or_exclude(passport, adjustments)
        if factor is None:
            excluded.append(passport.get("project_name") or slug)
            continue
        costs = costs_by_slug.get(slug) or {}
        area = passport.get("total_area_sqm") or None
        if costs and area:
            total_cost += sum(costs.values()) * factor
            total_area += area
            per_sqm_count += 1
        price = passport.get("contract_price_rub")
        if price is not None:
            contract_values.append(price * factor)

    per_sqm_avg = total_cost / total_area if total_area else None
    contract_avg = _average(contract_values)
    return {
        "label": label,
        "count": len(group_slugs),
        "per_sqm_avg": per_sqm_avg,
        "per_sqm_display": _format_metric(per_sqm_avg, UNIT_PER_SQM),
        "per_sqm_count": per_sqm_count,
        "contract_avg": contract_avg,
        "contract_display": _format_metric(contract_avg, UNIT_MONEY),
        "contract_count": len(contract_values),
        "excluded": excluded,
    }


def _average_work_rows(slugs, passports, costs_by_slug, adjustments):
    """Средний ₽/м² по каждому виду работ, по всей выборке целиком — не
    зависит от переключателя группировки, который делит только строки выше.

    Портфельное, как и средняя за м² в строке выше: сумма стоимости этого
    вида работ по объектам, где он нашёлся в смете, делённая на сумму их
    площадей — не среднее из отдельных ставок объектов.

    «N из M»: M — у скольких выбранных объектов вообще есть смета (и, если
    поправки включены, применимая к ним), N — у скольких из них этот вид
    работ в смете нашёлся. M одно и то же для каждой строки — знаменатель
    не сокращается сам собой до строк, где вид работ и так уже нашёлся,
    иначе единственный объект с этим разделом читался бы как «1 из 1», то
    есть как стопроцентное покрытие вместо «1 из 10».
    """
    considered = []
    for slug in slugs:
        costs = costs_by_slug.get(slug)
        if not costs:
            continue
        passport = passports[slug]
        factor = _project_factor_or_exclude(passport, adjustments)
        if factor is None:
            continue
        considered.append((passport, costs, factor))

    total = len(considered)
    gathered = {}
    for passport, costs, factor in considered:
        area = passport.get("total_area_sqm") or None
        for key, amount in costs.items():
            entry = gathered.setdefault(
                key, {"key": key, "total_cost": 0.0, "total_area": 0.0, "with_section": 0},
            )
            entry["with_section"] += 1
            if area:
                entry["total_cost"] += amount * factor
                entry["total_area"] += area

    rows = []
    for entry in gathered.values():
        avg = entry["total_cost"] / entry["total_area"] if entry["total_area"] else None
        rows.append({
            "key": entry["key"],
            "label": estimate_sections.CATEGORY_LABELS[entry["key"]],
            "avg_per_sqm": avg,
            "avg_per_sqm_display": _format_metric(avg, UNIT_PER_SQM),
            "frequency_display": f'{entry["with_section"]} из {total}',
        })

    # Сначала то, что в среднем обходится дороже всего — как и в остальных
    # таблицах этой страницы, отсортированных по стоимости.
    rows.sort(
        key=lambda row: row["avg_per_sqm"] if row["avg_per_sqm"] is not None else -1.0,
        reverse=True,
    )
    return rows


def build_averages_table(slugs, passports, costs_by_slug, adjustments, group_by=None):
    """Средние показатели по выбранным объектам — за м² по смете и по цене
    договора, — плюс разбивка по видам работ на всю выборку.

    ``group_by`` — один из ``project_filter.GROUP_KEYS`` ("contractor",
    "class", "year"), чтобы разбить строки по генподрядчику, классу или году
    подписания вместо одной строки на всю выборку; None — одна строка.

    ``excluded`` — имена объектов, для которых включённая поправка (НДС или
    инфляция) неприменима: год подписания или ставка неизвестны. Такой
    объект убран из каждого среднего на этой странице, а не оставлен в нём
    со множителем 1.0 — иначе номинальная цифра тихо встала бы рядом с
    приведёнными, и среднее перестало бы отвечать на какой-либо один вопрос.

    None вместо таблицы, когда сравнивать нечего — список проектов пуст.
    """
    if not slugs:
        return None

    costs_by_slug = _as_float_costs(costs_by_slug)
    groups = _grouped_slugs(slugs, passports, group_by)
    rows = [
        _averages_row(label, group_slugs, passports, costs_by_slug, adjustments)
        for label, group_slugs in groups
    ]
    # Ungrouped, this already is the one row above — no separate figure to
    # compute. Grouped, it's the same aggregate the group rows split into
    # pieces, recomputed across all of them: what the collapsed table still
    # shows once the per-group breakdown is hidden.
    total = rows[0] if group_by is None else _averages_row(
        GROUP_LABEL_ALL, slugs, passports, costs_by_slug, adjustments
    )
    excluded = sorted({name for row in rows for name in row["excluded"]} | set(total["excluded"]))

    return {
        "group_by": group_by,
        "rows": rows,
        "total": total,
        "works": _average_work_rows(slugs, passports, costs_by_slug, adjustments),
        "excluded": excluded,
    }


def _deviation(own_value, peer_avg):
    """How far ``own_value`` sits from ``peer_avg``, as a percentage —
    positive above the average, negative below.

    Same "no basis for a ratio" case as удорожание's own percentage: a zero
    or unknown average isn't a 0% or 100% difference, it is no difference
    that can honestly be stated at all.
    """
    if own_value is None or not peer_avg:
        return {"deviation_pct": None, "deviation_display": "—"}
    pct = (own_value / peer_avg - 1.0) * 100.0
    return {"deviation_pct": pct, "deviation_display": cost_increase.format_percent(pct)}


def build_class_average_comparison(
    slug, passports, costs_by_slug, adjustments, excluded_work_keys=None,
):
    """One object's own cost against the portfolio average of every other
    object sharing its building class — "Средняя стоимость за м²" and each
    work type's ₽/м², each with the object's own figure and how many
    percent above or below the average it sits.

    The peer group is every other loaded project (``passports`` is expected
    to already carry all of them, not just a chosen few) with the same
    ``building_class`` — a "бизнес" object is only ever measured against
    other "бизнес" objects, never the whole portfolio at once, which would
    average across price tiers that were never meant to be compared.

    ``excluded_work_keys`` — work-type keys (``estimate_sections.CATEGORY_KEYS``)
    dropped from every project's estimate before anything on this page is
    computed — as if that section had never been in the smeta at all. Not
    just the row in the per-work-type table (and its bar on the chart):
    "Стоимость за м²" is rebuilt the same way, so a checked-off work type
    disappears from every figure on the page at once. Comparing "at equal
    terms" — some system a peer's estimate happens to be missing, say —
    means removing it everywhere, not leaving it baked into one number
    while it vanishes from another right next to it.

    None if the object itself carries no building class (nothing to match
    peers by) or no other loaded project shares it — there is then no
    average to hold it against, and a table of dashes would read as a
    computed answer rather than as "this can't be answered yet".
    """
    passport = passports[slug]
    building_class = passport.get("building_class")
    if not building_class:
        return None

    peer_slugs = [
        s for s in passports
        if s != slug and passports[s].get("building_class") == building_class
    ]
    if not peer_slugs:
        return None

    costs_by_slug = _as_float_costs(costs_by_slug)
    if excluded_work_keys:
        costs_by_slug = {
            s: {k: v for k, v in costs.items() if k not in excluded_work_keys}
            for s, costs in costs_by_slug.items()
        }
    peer_average = _averages_row(
        building_class, peer_slugs, passports, costs_by_slug, adjustments,
    )
    own = _averages_row(
        passport.get("project_name") or slug, [slug], passports, costs_by_slug, adjustments,
    )
    peer_works = {
        row["key"]: row
        for row in _average_work_rows(peer_slugs, passports, costs_by_slug, adjustments)
    }
    own_works = {
        row["key"]: row
        for row in _average_work_rows([slug], passports, costs_by_slug, adjustments)
    }

    work_rows = []
    for key in set(peer_works) | set(own_works):
        peer_row, own_row = peer_works.get(key), own_works.get(key)
        peer_value = peer_row["avg_per_sqm"] if peer_row else None
        own_value = own_row["avg_per_sqm"] if own_row else None
        work_rows.append({
            "key": key,
            "label": estimate_sections.CATEGORY_LABELS[key],
            "peer_avg": peer_value,
            "peer_avg_display": _format_metric(peer_value, UNIT_PER_SQM),
            "own_value": own_value,
            "own_display": _format_metric(own_value, UNIT_PER_SQM),
            **_deviation(own_value, peer_value),
        })
    work_rows.sort(
        key=lambda row: row["peer_avg"] if row["peer_avg"] is not None else -1.0,
        reverse=True,
    )

    per_sqm = {
        "peer_avg": peer_average["per_sqm_avg"],
        "peer_avg_display": peer_average["per_sqm_display"],
        "peer_avg_count": peer_average["per_sqm_count"],
        "own_value": own["per_sqm_avg"],
        "own_display": own["per_sqm_display"],
        **_deviation(own["per_sqm_avg"], peer_average["per_sqm_avg"]),
    }

    return {
        "building_class": building_class,
        "peer_count": len(peer_slugs),
        "per_sqm": per_sqm,
        "works": work_rows,
        "chart": _class_average_chart_rows(per_sqm, work_rows),
        "excluded": sorted(set(peer_average["excluded"]) | set(own["excluded"])),
    }


def _class_average_chart_rows(per_sqm, work_rows):
    """Bar-chart-ready rows for the class-average comparison — the same
    figures as its two tables (the ₽/м² summary, then every work type in
    the table's own order), each bar's height scaled against the single
    highest value on the page rather than its own row, so every pair of
    bars is honestly comparable to every other by eye.
    """
    rows = [{"key": "per_sqm", "label": "Стоимость за м²", **per_sqm}] + [
        {"key": row["key"], "label": row["label"], **row} for row in work_rows
    ]
    values = [
        v for row in rows for v in (row["peer_avg"], row["own_value"]) if v is not None
    ]
    max_value = max(values) if values else 1.0

    chart = []
    for row in rows:
        peer, own = row["peer_avg"], row["own_value"]
        chart.append({
            "key": row["key"],
            "label": row["label"],
            "peer_value": peer,
            "peer_display": row["peer_avg_display"],
            "peer_pct": round(peer / max_value * 100, 1) if peer else 0,
            "own_value": own,
            "own_display": row["own_display"],
            "own_pct": round(own / max_value * 100, 1) if own else 0,
            "deviation_pct": row.get("deviation_pct"),
            "deviation_display": row.get("deviation_display"),
        })
    return chart
