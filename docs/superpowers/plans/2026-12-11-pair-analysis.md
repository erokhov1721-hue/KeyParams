# Сравнение двух объектов по видам работ — план

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Страница «Сравнение двух объектов»: по каждому виду работ разница ₽/м², разложенная на «проект» и «цена», с пояснением; выгрузка в Excel и PDF.

**Architecture:** Расчёт — новый чистый модуль `app/pair_analysis.py` (без Flask и файлов). Объёмы из сводного файла — новая функция в `app/master_import.py`. Маршруты, шаблон, выгрузки — по образцу «Сравнить со средним».

**Tech Stack:** Flask, Jinja, openpyxl, reportlab, pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-pair-analysis-design.md`

## Global Constraints
- Разница читается «объект минус база»; за счёт проекта `(kA − kB) × pB`, за счёт цены `kA × (pA − pB)`.
- Инфляция — только смета; удорожание — только поправка НДС (`comparison.without_inflation`).
- По умолчанию (без `set` в адресе) НДС приводится к 22 %, инфляция выключена.
- Площадь — `total_area_sqm` паспорта.
- Не разлагаются: `rd`, `utilities`, `technology`, `other`, `demolition`, `restoration`, `shell_core`, `mr_ready`.

## Review Focus
- Объект без площади — ₽/м² и разложение прочерком, страница не падает.
- Вид работ есть только у одного объекта — фраза «есть только у …».
- Объём у одного объекта есть, у другого нет — вся разница «не разложить».
- Выбраны одинаковые объекты или неизвестный slug — подсказка выбрать, а не ошибка.
- Текстовый объём («да», «Исключено…») — не число, объёма нет.

---

### Task 1: Объёмы из сводного файла
**Files:** Modify `app/master_import.py`; Test `tests/test_master_import.py`
**Produces:** `quantities_from_cost_table(cost_table) -> dict[str, float]` — `{вид работ: объём}`; бетон — строка «ж/б»; подготовительные — первое число из текста («33 мес …» → 33.0); остальные — первое числовое «Объем» по виду работ; итоговые строки пропускаются.
- [ ] Тесты: числовой объём кровли; месяцы из «34 мес в тч ЗОС»; бетон без МК; «да» → нет ключа.
- [ ] Реализация, тесты зелёные.

### Task 2: Расчёт сравнения
**Files:** Create `app/pair_analysis.py`; Test `tests/test_pair_analysis.py`
**Produces:** `build(obj, base) -> dict`, где `obj`/`base` — `{"slug","name","area","costs":{key: float ₽}, "quantities":{key: float}, "notes":[str], "contractor", "year"}` (деньги уже с поправками). Результат: `{"object","base","rows":[...],"totals":[...],"summary":{...}}`; строка: `key,label,unit,scale, obj/base: {cost,per_sqm,qty,coef,unit_price, *_display}, diff_per_sqm, volume_effect, price_effect, explanation, *_display`.
- [ ] Тесты: разложение суммируется в разницу; только у одного объекта; без объёма; без площади; итоги СМР / +РД / всего; сводка «объяснено проектом / ценой».
- [ ] Реализация, тесты зелёные.

### Task 3: Страница
**Files:** Modify `app/routes.py`, `app/templates/base.html`, `app/static/style.css`; Create `app/templates/pair_analysis.html`; Test `tests/test_routes.py`
**Consumes:** Task 1, 2; `_section_costs`, `_concrete_volume`, `_facade_area`, `_history_increase_by_section`, `comparison.project_factor`.
- [ ] Маршрут `GET /compare/pair` (`main.pair_analysis_page`), параметры `obj`, `base`, `vat_mode`, `vat`, `inflation_on`, `inflation`, `year`, `increase_on`, `set`.
- [ ] Тесты: пункт меню; пояснение по кровле на странице; одинаковые объекты — подсказка.

### Task 4: Выгрузки
**Files:** Modify `app/pdf_export.py`, `app/routes.py`; Create `app/pair_excel.py`; Test `tests/test_routes.py`
- [ ] `GET /compare/pair/pdf`, `GET /compare/pair/xlsx` с теми же параметрами; без пары — назад на страницу.
- [ ] Тесты: PDF начинается с `%PDF`; xlsx открывается openpyxl и содержит пояснение.
- [ ] Полный прогон, коммит, выкладка.
