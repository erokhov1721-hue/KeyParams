import io
import re
import secrets
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote, urlencode

from flask import (
    Blueprint, Response, abort, current_app, redirect, render_template, request, send_file,
    jsonify, session, url_for,
)

from . import (
    auth, chart_render, comparison, corrections, cost_increase, estimate, estimate_sections,
    excel_report, finishing, lbm,
    extractors, history_check, investor_summary, kp_analysis, master_import, pair_analysis,
    pair_excel, pair_notes, passport as passport_module, pdf_export, pdf_reader, predicted_increase, project_filter, storage, upload_guard, upload_log,
    workbook_cache,
)
from .document_reader import DocxReadError

bp = Blueprint("main", __name__)

ALLOWED_EXTENSION = ".docx"
ALLOWED_ESTIMATE_EXTENSION = ".xlsx"
ALLOWED_KP_EXTENSION = ".xlsx"
ALLOWED_COVER_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_COVER_SIZE = 5 * 1024 * 1024
ALLOWED_CONTRACT_TERMS_EXTENSION = ".pdf"
MAX_CONTRACT_TERMS_SIZE = 15 * 1024 * 1024
MAX_COST_INCREASE_SIZE = 15 * 1024 * 1024
# A portfolio-wide workbook, not a single project's file — real ones seen
# so far run to ~25MB just from formatting across 280+ columns, well past
# the 15MB cap used for a single project's upload.
MAX_MASTER_IMPORT_SIZE = 50 * 1024 * 1024


def _projects_root():
    return current_app.config["PROJECTS_ROOT"]


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        if auth.verify_login(_projects_root(), username, password):
            session.clear()
            session["user"] = username.strip()
            session.permanent = True
            # Открытая страница, на которую метил до редиректа на /login —
            # только свой собственный путь, не произвольный внешний адрес
            # (иначе логин стал бы открытой пересылкой куда угодно).
            next_path = request.form.get("next") or ""
            if not next_path.startswith("/") or next_path.startswith("//"):
                next_path = url_for("main.index")
            return redirect(next_path)
        return render_template(
            "login.html", error="Неверный логин или пароль", next=request.form.get("next", ""),
        )
    return render_template("login.html", error=None, next=request.args.get("next", ""))


@bp.route("/upload-log")
def upload_log_page():
    """Журнал загрузок одним текстовым файлом — в браузере, а с
    ``?download=1`` скачивается. Другим аккаунтам — «не найдено», будто
    страницы нет вовсе: незачем подсказывать, что она существует."""
    if not upload_log.can_read(session.get("user")):
        abort(404)
    text = upload_log.read(_projects_root()) or "Загрузок пока не было.\n"
    disposition = "attachment" if request.args.get("download") else "inline"
    return Response(
        text,
        mimetype="text/plain",
        headers={"Content-Disposition": f"{disposition}; filename={upload_log.FILE_NAME}"},
    )


@bp.route("/lbm-status")
def lbm_status_page():
    """Техническая страница: на каких объектах загружен ЛБМ — файлы, дата
    фиксации цен, НДС и число позиций за комплект. Только для аккаунтов
    журнала загрузок; остальным — «не найдено», как у журнала."""
    if not upload_log.can_read(session.get("user")):
        abort(404)
    root = _projects_root()
    rows = []
    for slug in storage.list_project_slugs(root):
        passport = _safe_passport(root, slug)
        files = lbm.files(root, slug)
        rows.append({
            "slug": slug,
            "name": passport.get("project_name") or slug,
            "files": files,
            "count": sum(len(file.get("items") or []) for file in files),
            "broken": sum(1 for file in files if file.get("error")),
        })
    # Сначала объекты с ЛБМ, потом без — внутри по названию.
    rows.sort(key=lambda row: (not row["files"], row["name"].lower()))
    return render_template(
        "lbm_status.html",
        rows=rows,
        filled=sum(1 for row in rows if row["files"]),
        total=len(rows),
    )


@bp.route("/compare/pair/note", methods=["POST"])
def pair_note_save():
    """Сохранить пояснение «Сравнения двух объектов», исправленное вручную
    (пустой текст — вернуть автоматическое). Только редакторам; остальным —
    «не найдено»."""
    if not pair_notes.can_edit(session.get("user")):
        abort(404)
    data = request.get_json(silent=True) or {}
    root = _projects_root()
    slugs = set(storage.list_project_slugs(root))
    obj, base = data.get("obj"), data.get("base")
    key, mode = data.get("key"), data.get("mode")
    if (obj not in slugs or base not in slugs or obj == base
            or key not in estimate_sections.CATEGORY_KEYS or mode not in pair_notes.MODES):
        return jsonify({"ok": False, "error": "Неверный запрос"}), 400
    text = pair_notes.save(root, obj, base, key, mode, data.get("text"), session.get("user"))
    return jsonify({"ok": True, "text": text})


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("main.login"))


def _selected_compare_slugs(root):
    valid_slugs = set(storage.list_project_slugs(root))
    return list(dict.fromkeys(
        s for s in request.args.getlist("slug") if s in valid_slugs
    ))


def _excluded_work_keys():
    return {
        key for key in request.args.getlist("exclude_work")
        if key in estimate_sections.CATEGORY_KEYS
    }


def _safe_passport(root, slug):
    """The project's passport, or an empty one if the file can't be read.

    A passport that can't be parsed falls back rather than raising: this runs
    from the sidebar context processor and the dashboard list, so one
    corrupted file would otherwise take down every page in the app —
    including the dashboard itself, which is where the project can actually
    be deleted from. A page that reads the passport as its whole reason for
    being there (project_page and the rest) instead lets PassportReadError
    reach the errorhandler below, which says so explicitly rather than
    showing a broken project as a quietly empty one.
    """
    try:
        return passport_module.load_passport(storage.passport_path(root, slug))
    except passport_module.PassportReadError:
        return {}


def _project_name(root, slug):
    """The project's own name, falling back to its folder name."""
    return _safe_passport(root, slug).get("project_name") or slug


def _project_names(root, slugs):
    return {slug: _project_name(root, slug) for slug in slugs}


def _project_addresses(root, slugs):
    return {slug: _safe_passport(root, slug).get("address") or "" for slug in slugs}


def _project_field_map(root, slugs, field):
    return {slug: _safe_passport(root, slug).get(field) or "" for slug in slugs}


def _project_completed_search_text(root, slugs):
    """"завершен" for a completed project's sidebar row, "" otherwise — a
    literal е, not ё, so typing the word without it (as most people do)
    still matches via the plain substring search in base.html's sidebar."""
    return {
        slug: "завершен" if _safe_passport(root, slug).get("completed") else ""
        for slug in slugs
    }


def _cover_problem(cover_file):
    """Why this photo can't be used, in words, or None if it can.

    Shared by the two places a cover arrives — the create form and the camera
    button on the project list — so neither can quietly accept what the other
    refuses.
    """
    ext = Path(cover_file.filename).suffix.lower() if cover_file.filename else ""
    if ext not in ALLOWED_COVER_EXTENSIONS:
        return "Фото объекта должно быть в формате JPG, PNG или WEBP"
    if not upload_guard.is_image(cover_file, ext):
        return "Файл не похож на изображение JPG, PNG или WEBP — проверьте, что это оно"
    cover_file.seek(0, 2)
    size = cover_file.tell()
    cover_file.seek(0)
    if size > MAX_COVER_SIZE:
        return "Файл фото слишком большой — до 5 МБ"
    return None


def _cover_version(root, slug):
    path = storage.cover_path(root, slug)
    return int(path.stat().st_mtime) if path else None


def _file_date(path):
    """Дата, когда файл загружен, «16.09.2026» — или None, если его нет."""
    try:
        return date.fromtimestamp(path.stat().st_mtime).strftime("%d.%m.%Y")
    except OSError:
        return None


@bp.app_context_processor
def inject_sidebar_projects():
    root = _projects_root()
    slugs = storage.list_project_slugs(root)
    return {
        "sidebar_slugs": slugs,
        "sidebar_names": _project_names(root, slugs),
        "sidebar_addresses": _project_addresses(root, slugs),
        "sidebar_classes": _project_field_map(root, slugs, "building_class"),
        "sidebar_contractors": _project_field_map(root, slugs, "general_contractor"),
        "sidebar_years": _project_field_map(root, slugs, "year_signed"),
        "sidebar_completed": _project_completed_search_text(root, slugs),
        "sidebar_covers": {slug: _cover_version(root, slug) for slug in slugs},
        "can_read_upload_log": upload_log.can_read(session.get("user")),
        "can_edit_pair_notes": pair_notes.can_edit(session.get("user")),
    }


def _project_list_context(root):
    """Список проектов и фильтр к нему.

    Одно и то же нужно двум страницам — общему списку проектов и выбору
    проектов для сравнения. Собирается здесь, чтобы фильтр на них работал
    ровно одинаково и не мог разойтись.
    """
    slugs = storage.list_project_slugs(root)
    passports = finishing.mark(root, {slug: _safe_passport(root, slug) for slug in slugs})
    filters = project_filter.build(passports, request.args)
    return {
        "slugs": filters["slugs"],
        "project_names": {
            slug: passport.get("project_name") or slug
            for slug, passport in passports.items()
        },
        # For the inline rename form's hidden version field — the row
        # doesn't otherwise read anything else out of the passport.
        "project_versions": {
            slug: passport.get("version", 0) for slug, passport in passports.items()
        },
        "filters": filters,
        "has_projects": bool(slugs),
    }


@bp.route("/")
def index():
    root = _projects_root()
    # Finish off any delete that a file in use left unfinished. The dashboard
    # is where the user lands after deleting and every time they come back,
    # so it's the one place a retry is guaranteed to get its chance.
    storage.purge_deleted(root)
    return render_template("index.html", **_project_list_context(root))


@bp.route("/compare/select", methods=["GET"])
def compare_select():
    """Выбор проектов для сравнения — на своей странице.

    Список и фильтр здесь те же, что на главной; разница в том, что у строк
    стоят галочки, а наверху — «Сравнить проекты» и «Выгрузить в Excel».
    Заведение проектов и их сравнение начинаются с разных ссылок в боковом
    меню, и ни одна страница не делает обе работы сразу.
    """
    return render_template("compare_select.html", **_project_list_context(_projects_root()))


@bp.route("/compare", methods=["GET"])
def compare_projects():
    root = _projects_root()
    slugs = _selected_compare_slugs(root)
    if not slugs:
        # Сравнивать нечего — значит, человеку нужно выбрать проекты, и вести
        # его следует туда, где выбирают, а не на общий список.
        return redirect(url_for("main.compare_select"))

    passports = {
        slug: passport_module.load_passport(storage.passport_path(root, slug))
        for slug in slugs
    }
    adjustments = comparison.adjustments_from_args(request.args)
    costs = _section_costs(root, slugs)
    # Прочитано один раз и передаётся в таблицу разделов, если включена
    # поправка на подписанное удорожание — второе чтение тех же файлов
    # ничего нового не даёт.
    increase_reports = _increase_reports(root, slugs, costs)
    use_increase = bool(request.args.get("increase_on"))
    predicted_reports = _predicted_increase_reports(root, slugs)
    predicted_increase_sections = _predicted_increase_by_section(predicted_reports)
    use_predicted_increase = bool(request.args.get("predicted_increase_on"))
    left, right = _pair_choice(slugs)
    charts, colors = _comparison_charts(root, slugs, passports)
    group_by = _averages_group_by(request.args)
    return render_template(
        "compare.html",
        pair=comparison.build_pair_cards(left, right, passports, costs, adjustments),
        pair_left=left,
        pair_right=right,
        slugs=slugs,
        passports=passports,
        fields=passport_module.PASSPORT_FIELDS,
        field_labels=passport_module.FIELD_LABELS,
        charts=charts,
        project_colors=colors,
        numeric_fields=passport_module.NUMERIC_FIELDS,
        format_number=passport_module.format_number,
        price_per_sqm=passport_module.price_per_sqm,
        sections=comparison.build_section_table(
            slugs, passports, costs, adjustments,
            reports=increase_reports, use_increase=use_increase,
            predicted_increase_by_slug=predicted_increase_sections,
            use_predicted_increase=use_predicted_increase,
        ),
        terms=comparison.build_terms_table(slugs, passports),
        increase=comparison.build_increase_summary(
            slugs, passports,
            _increase_summary_reports(slugs, increase_reports, predicted_reports, costs),
            adjustments,
        ),
        averages=comparison.build_averages_table(
            slugs, passports, costs, adjustments, group_by=group_by,
        ),
        averages_group_by=group_by,
        averages_group_options=project_filter.GROUPS,
        adjustments=adjustments,
    )


def _comparison_charts(root, slugs, passports):
    """``(charts, project_colors)`` — коэффициенты и графики «Сравнить
    объекты» одним местом, чтобы список графиков и формулы коэффициентов
    не расходились между собой."""
    concrete_coefficients = _concrete_coefficients(root, slugs, passports)
    facade_coefficients = _facade_coefficients(root, slugs, passports)
    concrete_materials_per_m3, concrete_works_per_m3 = _concrete_cost_per_m3(
        root, slugs, passports,
    )
    charts = passport_module.build_comparison_charts(
        passports, slugs,
        concrete_coefficients=concrete_coefficients,
        facade_coefficients=facade_coefficients,
        concrete_materials_per_m3=concrete_materials_per_m3,
        concrete_works_per_m3=concrete_works_per_m3,
    )
    return charts, passport_module.project_colors(slugs)


def _averages_group_by(args):
    """Какое поле выбрано в переключателе таблицы средних, или None — вкладка
    «Все объекты». Значение из адреса, которого нет среди известных ключей
    группировки (чужой параметр, опечатка), читается как «Все объекты», а не
    как ошибка.
    """
    group_by = args.get("avg_group")
    return group_by if group_by in project_filter.GROUP_KEYS else None


def _pair_choice(slugs):
    """Which two projects the cards put head to head.

    Whatever was picked in the two selectors, as long as both are among the
    projects on the page; otherwise the first two, so the cards are there to
    look at without having to choose first.
    """
    chosen = [request.args.get("left"), request.args.get("right")]
    left, right = (slug if slug in slugs else None for slug in chosen)
    if left is None:
        left = slugs[0] if slugs else None
    if right is None:
        right = next((slug for slug in slugs if slug != left), None)
    return left, right


def _increase_reports(root, slugs, costs):
    """Удорожание каждого проекта — ``{slug: отчёт | None}``.

    None у проекта без файла удорожания (и без данных импорта сводного
    файла ему на замену) и у проекта, чей файл прочитать не удалось:
    сравнение из-за одного испорченного файла падать не должно, а в расчёт
    такой проект всё равно не идёт.

    Смета берётся уже прочитанная — та же, что легла в таблицу разделов, —
    чтобы удорожание на этой странице считалось от той же базы, что и цифры
    рядом с ним. Через ``_cost_increase_report``, чтобы у этой страницы и у
    страницы одного проекта был ровно один источник правды, включая
    запасной вариант из импорта сводного файла.
    """
    return {
        slug: _cost_increase_report(root, slug, costs.get(slug) or {})
        for slug in slugs
    }


def _section_costs(root, slugs):
    """Each project's estimate, read into the report's cost lines.

    Goes through the same reader the Excel export uses, so a figure on the
    page and the same figure in the downloaded workbook cannot disagree.
    """
    return {slug: excel_report.estimate_costs(root, slug)[0] for slug in slugs}


def _predicted_increase_reports(root, slugs):
    """Each project's predicted cost-increase report, or None for a project
    with no file (and no import data to fall back on), or one that
    couldn't be read — same shape as ``_increase_reports``, and for the
    same reason: one broken file must not take the whole comparison or
    investor summary down with it. Through ``_predicted_increase_report``,
    same as ``_increase_reports`` does for the paired file.
    """
    return {slug: _predicted_increase_report(root, slug) for slug in slugs}


def _other_contracts_report(root, slug):
    """Прочие прямые договора объекта по видам работ, или None, если их у
    объекта нет: колонка «Прочие прямые договора» (она же «Прочие договора»,
    «Прямые договора СМР») импорта сводного файла — то, что строится мимо
    договора генподряда. Своего файла у этих сумм нет, источник один.

    Отчёт той же формы, что и у прогнозируемого удорожания — вид работ и
    сумма, — и собирается тем же ``predicted_increase.build_report``.
    """
    cost_table = master_import.load_cost_table(root, slug)
    if cost_table is None:
        return None
    lines = master_import.other_contracts_lines_from_cost_table(cost_table)
    if not lines:
        return None
    report = predicted_increase.build_report(lines)
    return report if report.rows else None


def _other_contracts_title(root, slug):
    """Как эти договора названы в самом сводном файле — заголовком над их
    таблицей на странице объекта. None, если колонки нет."""
    cost_table = master_import.load_cost_table(root, slug)
    return master_import.other_contracts_title(cost_table) if cost_table else None


def _predicted_increase_by_section(reports):
    """``{slug: {section_key: Decimal}}`` from ``_predicted_increase_reports``
    — what ``comparison.build_section_table`` adds onto each section."""
    return {
        slug: {row.key: row.amount for row in report.rows}
        for slug, report in reports.items() if report
    }


def _predicted_increase_totals(reports):
    """``{slug: Decimal}`` — each project's predicted-increase grand total,
    what the investor summary shows."""
    return {slug: report.total.amount for slug, report in reports.items() if report}


def _predicted_increase_as_cost_increase(reports, costs):
    """``{slug: cost_increase.Report | None}`` from predicted-increase
    reports, measured against the same смета totals as the section table
    (``costs``), so this figure and the one next to it never disagree.
    """
    return {
        slug: (
            comparison.predicted_report_as_increase(report, costs.get(slug) or {})
            if report is not None else None
        )
        for slug, report in reports.items()
    }


def _increase_summary_reports(slugs, increase_reports, predicted_reports, costs):
    """Подписанное и прогнозируемое удорожание каждого проекта, сложенные в
    один отчёт — то, что читает блок «Удорожание проектов» на странице
    сравнения, той же базой, что и итоговая стоимость в инвестор-сводке
    (смета + подписанное + прогнозируемое), а не одним прогнозом без учёта
    уже подписанных допников.
    """
    predicted_as_increase = _predicted_increase_as_cost_increase(predicted_reports, costs)
    return {
        slug: comparison.combine_increase_reports(
            increase_reports.get(slug), predicted_as_increase.get(slug),
        )
        for slug in slugs
    }


@bp.route("/compare/pdf", methods=["GET"])
def compare_projects_pdf():
    root = _projects_root()
    slugs = _selected_compare_slugs(root)
    if not slugs:
        return redirect(url_for("main.compare_select"))

    passports = {
        slug: passport_module.load_passport(storage.passport_path(root, slug))
        for slug in slugs
    }
    # Ровно то же, что собирает страница сравнения, и из того же места: файл
    # должен показывать её целиком, включая поправки на НДС и инфляцию и
    # выбранную пару объектов, — иначе цифра на экране и цифра в файле
    # расходятся, а виновата в этом выгрузка.
    adjustments = comparison.adjustments_from_args(request.args)
    costs = _section_costs(root, slugs)
    increase_reports = _increase_reports(root, slugs, costs)
    use_increase = bool(request.args.get("increase_on"))
    predicted_reports = _predicted_increase_reports(root, slugs)
    predicted_increase_sections = _predicted_increase_by_section(predicted_reports)
    use_predicted_increase = bool(request.args.get("predicted_increase_on"))
    left, right = _pair_choice(slugs)
    concrete_coefficients = _concrete_coefficients(root, slugs, passports)
    facade_coefficients = _facade_coefficients(root, slugs, passports)
    concrete_materials_per_m3, concrete_works_per_m3 = _concrete_cost_per_m3(
        root, slugs, passports,
    )
    pdf_bytes = pdf_export.build_compare_pdf(
        passports, slugs,
        passport_module.PASSPORT_FIELDS, passport_module.FIELD_LABELS,
        passport_module.build_comparison_charts(
            passports, slugs,
            concrete_coefficients=concrete_coefficients,
            facade_coefficients=facade_coefficients,
            concrete_materials_per_m3=concrete_materials_per_m3,
            concrete_works_per_m3=concrete_works_per_m3,
        ),
        numeric_fields=passport_module.NUMERIC_FIELDS,
        format_number=passport_module.format_number,
        price_per_sqm=passport_module.price_per_sqm,
        sections=comparison.build_section_table(
            slugs, passports, costs, adjustments,
            reports=increase_reports, use_increase=use_increase,
            predicted_increase_by_slug=predicted_increase_sections,
            use_predicted_increase=use_predicted_increase,
        ),
        pair=comparison.build_pair_cards(left, right, passports, costs, adjustments),
        terms=comparison.build_terms_table(slugs, passports),
        increase=comparison.build_increase_summary(
            slugs, passports,
            _increase_summary_reports(slugs, increase_reports, predicted_reports, costs),
            adjustments,
        ),
        averages=comparison.build_averages_table(
            slugs, passports, costs, adjustments,
            group_by=_averages_group_by(request.args),
        ),
        project_colors=passport_module.project_colors(slugs),
    )
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": "attachment; filename=sravnenie_proektov.pdf"},
    )


@bp.route("/compare/vs-average", methods=["GET"])
def compare_vs_average():
    """Один объект против среднего по всем остальным загруженным объектам
    того же класса дома — не за то, что кто-то отметил на выборе объектов,
    а за все проекты в системе. Оценивается только против своего класса:
    у «бизнеса» и «комфорта» разные ценовые уровни, и усреднять их вместе
    значило бы отвечать не на тот вопрос.
    """
    root = _projects_root()
    all_slugs = storage.list_project_slugs(root)
    passports = {slug: _safe_passport(root, slug) for slug in all_slugs}
    project_names = {
        slug: passports[slug].get("project_name") or slug for slug in all_slugs
    }
    slug = request.args.get("slug")
    if slug not in passports:
        slug = None

    adjustments = comparison.adjustments_from_args(request.args)
    excluded_work_keys = _excluded_work_keys()
    result = None
    chart_data = None
    if slug is not None:
        costs = _section_costs(root, all_slugs)
        result = comparison.build_class_average_comparison(
            slug, passports, costs, adjustments, excluded_work_keys,
        )
        if result is not None:
            chart_data = chart_render.class_average_chart_data(
                result["chart"], project_names[slug],
            )

    return render_template(
        "compare_vs_average.html",
        slugs=sorted(all_slugs, key=lambda s: project_names[s].lower()),
        project_names=project_names,
        selected_slug=slug,
        selected_name=project_names.get(slug) if slug else None,
        selected_building_class=passports[slug].get("building_class") if slug else None,
        result=result,
        chart_data=chart_data,
        adjustments=adjustments,
        excluded_work_keys=excluded_work_keys,
        has_projects=bool(all_slugs),
    )


@bp.route("/compare/vs-average/pdf", methods=["GET"])
def compare_vs_average_pdf():
    root = _projects_root()
    all_slugs = storage.list_project_slugs(root)
    passports = {slug: _safe_passport(root, slug) for slug in all_slugs}
    slug = request.args.get("slug")
    if slug not in passports:
        return redirect(url_for("main.compare_vs_average"))

    adjustments = comparison.adjustments_from_args(request.args)
    costs = _section_costs(root, all_slugs)
    result = comparison.build_class_average_comparison(
        slug, passports, costs, adjustments, _excluded_work_keys(),
    )
    if result is None:
        # Нечего класть в файл — назад на страницу, она сама объяснит, почему
        # (нет класса дома или пар того же класса), а не отдаст пустой PDF.
        return redirect(url_for("main.compare_vs_average", slug=slug))

    project_name = passports[slug].get("project_name") or slug
    pdf_bytes = pdf_export.build_class_average_pdf(result, project_name)
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": "attachment; filename=sravnenie_so_srednim.pdf"},
    )


def _investor_summary_table(root, slugs, work_key=None, inflation=None):
    """Строки инвесторской сводки для ``slugs`` — общая для страницы и
    PDF-выгрузки, чтобы цифры в них не могли разойтись.

    ``work_key`` — один вид работ вместо объекта целиком. ``inflation`` —
    процент в год, на который смета приводится к ценам текущего года от
    года подписания; ``None`` — цифры как есть. Только смета: удорожание
    подписано позже, в ценах своего времени (см.
    ``comparison.without_inflation``).
    """
    passports = {slug: _safe_passport(root, slug) for slug in slugs}
    # Смета читается один раз на объект и переиспользуется для отчёта по
    # удорожанию (ему нужна та же цифра как база для сравнения) — иначе
    # тяжёлый xlsx на каждый объект разбирался бы дважды подряд. То же для
    # отчёта по прогнозируемому удорожанию: итог идёт в основную таблицу,
    # разбивка по разделам — в карточку деталей объекта.
    estimate_totals = {slug: _estimate_totals(root, slug) for slug in slugs}
    predicted_reports = _predicted_increase_reports(root, slugs)
    # Удорожание меряется от сметы как она есть — до поправки на инфляцию.
    increase_reports = {
        slug: _cost_increase_report(root, slug, estimate_totals[slug]) for slug in slugs
    }
    notes = {}
    if inflation is not None:
        adjustments = comparison.Adjustments(inflation=inflation)
        for slug in slugs:
            factor, factor_notes = comparison.project_factor(
                None, passports[slug].get("year_signed"), adjustments,
            )
            if factor_notes:
                notes[slug] = "без инфляции: год подписания неизвестен"
            elif estimate_totals[slug]:
                multiplier = Decimal(str(factor))
                estimate_totals[slug] = {
                    key: Decimal(str(value)) * multiplier
                    for key, value in estimate_totals[slug].items()
                }
    table = investor_summary.build_table(
        slugs,
        {slug: passports[slug].get("project_name") or slug for slug in slugs},
        estimate_totals,
        increase_reports,
        _predicted_increase_totals(predicted_reports),
        predicted_reports,
        {slug: passports[slug].get("total_area_sqm") for slug in slugs},
        {slug: bool(passports[slug].get("completed")) for slug in slugs},
        {slug: _other_contracts_report(root, slug) for slug in slugs},
        work_key=work_key,
        notes_by_slug=notes,
    )
    # Отметка «С отделкой» у строки — как «Завершён».
    for row in table["rows"]:
        row["with_finishing"] = finishing.has_finishing(root, row["slug"])
    return table


def _pair_analysis_adjustments():
    """Поправки страницы «Сравнение двух объектов»: при первом заходе (в
    адресе нет ``set``) — единая ставка НДС 22 %, без инфляции; дальше — что
    выбрано в форме. Год, к которому приводится смета, едет в адресе как
    ``to_year``: ``year`` занят фильтром «Год подписания договора»."""
    if request.args.get("set"):
        return comparison.adjustments_from_args(request.args, year_key="to_year")
    return comparison.Adjustments(vat_rate=comparison.DEFAULT_VAT_RATE)


def _pair_analysis_side(root, slug, passport, costs, extra, adjustments):
    """Один объект для ``pair_analysis.build``: стоимости по видам работ с
    поправками (смета — НДС и инфляция, удорожание — только НДС) и объёмы."""
    vat = comparison._source_vat(passport)
    factor, notes = comparison.project_factor(vat, passport.get("year_signed"), adjustments)
    vat_factor, _ = comparison.project_factor(
        vat, passport.get("year_signed"), comparison.without_inflation(adjustments),
    )
    base = {key: float(value) for key, value in (costs or {}).items()}
    extra = extra or {}
    adjusted = {
        key: base.get(key, 0.0) * factor + extra.get(key, 0.0) * vat_factor
        for key in base.keys() | extra.keys()
    }
    cost_table = master_import.load_cost_table(root, slug)
    quantities = master_import.quantities_from_cost_table(cost_table) if cost_table else {}
    facade_area = _facade_area(root, slug, passport)
    for key, value in (
        ("concrete", _concrete_volume(root, slug, passport)),
        ("facade", facade_area),
    ):
        if value:
            quantities[key] = float(value)
    return {
        "slug": slug,
        "name": passport.get("project_name") or slug,
        "area": passport.get("total_area_sqm") or None,
        "costs": adjusted,
        "quantities": quantities,
        "notes": notes,
        "contractor": passport.get("general_contractor"),
        "year": passport.get("year_signed"),
        "building_class": passport.get("building_class"),
        "rebar": passport.get(passport_module.REBAR_COEFFICIENT_FIELD),
        **_pair_lbm(root, slug),
    }


def _pair_lbm(root, slug):
    """Позиции ЛБМ объекта (все его файлы) и НДС этих файлов — для
    «Применяемого материала» в пояснении."""
    items, vats = [], []
    for data in lbm.files(root, slug):
        items += data.get("items") or []
        if data.get("vat") and data.get("items"):
            vats.append(data["vat"])
    return {"lbm": items, "lbm_vats": vats}


# Параметры расчёта страницы «Сравнение двух объектов» в адресе.
_PAIR_CALC_KEYS = {"set", "vat_mode", "vat", "inflation_on", "inflation", "to_year", "increase_on"}


def _pair_board_side(passport):
    """Площадь, генподрядчик, год и класс объекта — для табло над таблицей."""
    area = passport.get("total_area_sqm")
    return {
        "area_display": passport_module.format_number(round(area)) if area else "—",
        "contractor": passport.get("general_contractor") or "—",
        "year": passport.get("year_signed") or "—",
        "building_class": passport.get("building_class") or "—",
    }


def _pair_analysis_result():
    """``(выбор на странице, результат или None)`` — общее для страницы и
    обеих выгрузок, чтобы цифры в них не расходились."""
    root = _projects_root()
    slugs = storage.list_project_slugs(root)
    passports = finishing.mark(root, {slug: _safe_passport(root, slug) for slug in slugs})
    names = {slug: passports[slug].get("project_name") or slug for slug in slugs}
    # Тот же фильтр по генподрядчику, классу, году и статусу, что у «Сводки
    # по удорожанию»: сужает оба списка объектов.
    filters = project_filter.build(passports, request.args)
    allowed = set(filters["slugs"])
    obj, base = request.args.get("obj"), request.args.get("base")
    obj = obj if obj in allowed else None
    base = base if base in allowed else None
    # Видов работ можно выбрать несколько; незнакомые ключи — мимо.
    asked = set(request.args.getlist("work"))
    work_keys = [key for key in estimate_sections.CATEGORY_KEYS if key in asked]
    adjustments = _pair_analysis_adjustments()
    use_increase = bool(request.args.get("increase_on"))
    result = None
    if obj and base and obj != base:
        pair = [obj, base]
        costs = _section_costs(root, pair)
        extra = _history_increase_by_section(root, pair, costs) if use_increase else {}
        sides = [
            _pair_analysis_side(root, slug, passports[slug], costs.get(slug), extra.get(slug),
                                adjustments)
            for slug in pair
        ]
        result = pair_analysis.build(*sides, work_keys=work_keys)
        # Пояснения, исправленные вручную, — поверх автоматических.
        notes = pair_notes.for_pair(root, obj, base)
        for row in result["rows"]:
            row["notes"] = notes.get(row["key"], {})
    choice = {
        "slugs": sorted(filters["slugs"], key=lambda slug: names[slug].lower()),
        "filters": filters,
        "work_keys": work_keys,
        "work_choices": [
            (key, estimate_sections.CATEGORY_LABELS[key])
            for key in estimate_sections.CATEGORY_KEYS
        ],
        "names": names,
        "obj": obj,
        "base": base,
        # Данные объектов над таблицей — и до того, как выбраны оба.
        "board": [_pair_board_side(passports[slug]) if slug else None for slug in (obj, base)],
        "adjustments": adjustments,
        "use_increase": use_increase,
        "has_projects": bool(slugs),
    }
    return choice, result


@bp.route("/compare/pair", methods=["GET"])
def pair_analysis_page():
    """Сравнение двух объектов по видам работ: почему один дороже другого
    за м² — за счёт проекта (объёмов) или за счёт цен."""
    choice, result = _pair_analysis_result()
    query = request.args.to_dict(flat=False)
    # Всё, что держит адрес помимо фильтра (объекты, вид работ, поправки), —
    # чтобы фильтр, его чипы и «Сбросить» этого не теряли.
    keep = [
        (name, value)
        for name, values in query.items() if name not in project_filter.GROUP_KEYS
        for value in values
    ]
    # Всё, кроме видов работ, — для окошка выбора видов работ: оно меняет
    # только их, а объекты, фильтр и поправки оставляет как есть.
    work_keep = [
        (name, value) for name, values in query.items() if name != "work" for value in values
    ]
    calc_keep = [
        (name, value) for name, values in query.items()
        if name not in _PAIR_CALC_KEYS for value in values
    ]
    return render_template(
        "pair_analysis.html", result=result, query=query, **choice,
        work_keep=work_keep,
        # Адрес этой страницы со всем выбранным — чтобы со страницы объекта
        # вернуться к тому же сравнению.
        pair_back_url=request.full_path.rstrip("?"),
        # «Сбросить» в параметрах расчёта: всё, кроме самих параметров, —
        # страница вернётся к обычным (НДС 22 %, без инфляции и удорожания).
        calc_reset_url=url_for("main.pair_analysis_page") + (
            "?" + urlencode(calc_keep) if calc_keep else ""
        ),
        work_reset_url=url_for("main.pair_analysis_page") + (
            "?" + urlencode(work_keep) if work_keep else ""
        ),
        list_url=url_for("main.pair_analysis_page"),
        filter_keep=keep,
        filter_keep_query=urlencode(keep),
        filter_params=_filter_params(choice["filters"]),
    )


@bp.route("/compare/pair/pdf", methods=["GET"])
def pair_analysis_pdf():
    choice, result = _pair_analysis_result()
    if result is None:
        return redirect(url_for("main.pair_analysis_page", **request.args.to_dict(flat=False)))
    pdf_bytes = pdf_export.build_pair_analysis_pdf(
        result, _pair_analysis_conditions(choice),
    )
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": "attachment; filename=sravnenie_dvuh_obektov.pdf"},
    )


@bp.route("/compare/pair/xlsx", methods=["GET"])
def pair_analysis_xlsx():
    choice, result = _pair_analysis_result()
    if result is None:
        return redirect(url_for("main.pair_analysis_page", **request.args.to_dict(flat=False)))
    data = pair_excel.build_workbook(result, _pair_analysis_conditions(choice))
    return send_file(
        io.BytesIO(data),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=(
            f"Сравнение {result['object']['name']} и {result['base']['name']}.xlsx"
            .replace("/", "-")
        ),
    )


def _pair_analysis_conditions(choice):
    """Как посчитано — одной строкой, для подзаголовка выгрузок."""
    adjustments = choice["adjustments"]
    parts = []
    if adjustments.vat_rate is None:
        parts.append("НДС — у каждого объекта свой")
    elif adjustments.vat_rate == 0:
        parts.append("без НДС")
    else:
        parts.append(f"НДС приведён к {comparison._percent_text(adjustments.vat_rate)} %")
    if adjustments.inflation is not None:
        parts.append(
            f"смета приведена к ценам {adjustments.target_year} года, инфляция "
            f"{comparison._percent_text(adjustments.inflation)} % в год"
        )
    parts.append("с подписанным и прогнозируемым удорожанием" if choice["use_increase"]
                 else "по смете (ДГП), без удорожания")
    labels = [estimate_sections.CATEGORY_LABELS[key] for key in choice["work_keys"]]
    if len(labels) == 1:
        parts.append(f"только вид работ «{labels[0]}»")
    elif labels:
        parts.append("только виды работ: " + ", ".join(f"«{label}»" for label in labels))
    return "; ".join(parts) + "."


def _investor_summary_options():
    """Что выбрано над таблицей сводки: вид работ (``None`` — объект
    целиком) и инфляция (``None`` — цены как есть), и те же значения парами
    для адреса — чтобы фильтр, чипы и PDF их не теряли."""
    work_key = request.args.get("work") or None
    if work_key not in estimate_sections.CATEGORY_LABELS:
        work_key = None
    inflation = None
    if request.args.get("inflation_on"):
        inflation = comparison._percent_in_range(
            request.args.get("inflation"), *comparison.INFLATION_RANGE,
        )
        if inflation is None:
            inflation = comparison.DEFAULT_INFLATION
    params = []
    if work_key:
        params.append(("work", work_key))
    if inflation is not None:
        params += [("inflation_on", "1"), ("inflation", comparison._percent_text(inflation))]
    return {
        "work_key": work_key,
        "work_label": estimate_sections.CATEGORY_LABELS.get(work_key) if work_key else None,
        "work_choices": [
            (key, estimate_sections.CATEGORY_LABELS[key])
            for key in estimate_sections.CATEGORY_KEYS
        ],
        "inflation": inflation,
        "inflation_text": comparison._percent_text(
            inflation if inflation is not None else comparison.DEFAULT_INFLATION
        ),
        "target_year": comparison.default_target_year(),
        "params": params,
    }


def _history_check_adjustments():
    """К чему привести цены на странице «Проверка по истории».

    Зашли на страницу впервые (в адресе нет отметки ``set``) — поправки уже
    включены: единая ставка НДС и инфляция к сегодняшнему году. Без них
    объект 2018 года рядом с объектом 2026-го всегда выглядел бы
    подозрительно дешёвым, и страница подсвечивала бы возраст договора, а не
    странности в цене. Дальше — что выбрано в форме, включая «ничего».
    """
    if request.args.get("set"):
        return comparison.adjustments_from_args(request.args)
    return comparison.Adjustments(
        vat_rate=comparison.DEFAULT_VAT_RATE, inflation=comparison.DEFAULT_INFLATION,
    )


def _history_growth_rate(name, default):
    """Ставка роста цен для сценария прогноза на годы вперёд — из адреса
    страницы; нечитаемая или вне разумных границ заменяется обычной."""
    value = comparison._percent_in_range(request.args.get(name), *comparison.INFLATION_RANGE)
    return default if value is None else value


def _history_float(value):
    return float(value) if value is not None else None


def _history_increase_by_section(root, slugs, costs):
    """``{slug: {вид работ: доплата, ₽}}`` — подписанное и прогнозируемое
    удорожание объекта, сложенные по видам работ; из этого «Проверка по
    истории» строит зоны риска. Объекта, у которого нет ни того, ни
    другого, в словаре нет: «данных нет» и «не подорожало» — разное.
    """
    signed = _increase_reports(root, slugs, costs)
    predicted = _predicted_increase_reports(root, slugs)
    result = {}
    for slug in slugs:
        signed_report, predicted_report = signed.get(slug), predicted.get(slug)
        if not signed_report and not predicted_report:
            continue
        extra = {}
        for row in (signed_report.rows if signed_report else []):
            if row.delta is not None:
                extra[row.key] = extra.get(row.key, 0.0) + float(row.delta)
        for row in (predicted_report.rows if predicted_report else []):
            extra[row.key] = extra.get(row.key, 0.0) + float(row.amount)
        result[slug] = extra
    return result


@bp.route("/history-check", methods=["GET"])
def history_check_page():
    """Проверка по истории: все объекты разом против остальных объектов
    своего класса — пробелы в данных, цена за м², виды работ, удорожание.
    Сметы и удорожание читаются теми же функциями, что у «Сравнить со
    средним» и «Сводки по удорожанию».
    """
    root = _projects_root()
    slugs = storage.list_project_slugs(root)
    passports = {slug: _safe_passport(root, slug) for slug in slugs}
    adjustments = _history_check_adjustments()
    summary = _investor_summary_table(root, slugs) if slugs else None
    costs = _section_costs(root, slugs)
    summary_rows = {row["slug"]: row for row in summary["rows"]} if summary else {}
    report = history_check.build(
        passports, costs, adjustments, summary_rows, request.args.get("class") or None,
    )
    # Прогноз для нового объекта: класс и площадь — из формы на вкладке.
    new_area_text = (request.args.get("new_area") or "").strip()
    low_growth = _history_growth_rate("fc_low", history_check.DEFAULT_LOW_GROWTH)
    high_growth = _history_growth_rate("fc_high", history_check.DEFAULT_HIGH_GROWTH)
    new_class = request.args.get("new_class") or None
    # Что известно о самом новом объекте, кроме площади, — для сравнения с
    # ближайшим объектом класса. Поля необязательные.
    new_texts = {
        name: (request.args.get(name) or "").strip()
        for name in ("new_above", "new_concrete", "new_facade")
    }

    def new_number(name):
        return extractors.parse_number(new_texts[name]) if new_texts[name] else None

    # Объём бетона и площадь фасада читаются из смет — только по объектам
    # выбранного класса: остальным в сравнении делать нечего.
    class_slugs = [
        slug for slug in slugs
        if new_class and (passports[slug].get("building_class") or None) == new_class
    ]
    metrics = {
        slug: {
            "concrete_volume": _history_float(_concrete_volume(root, slug, passports[slug])),
            "facade_area": _history_float(_facade_area(root, slug, passports[slug])),
        }
        for slug in class_slugs
    }
    forecast = history_check.build_forecast(
        passports, costs, adjustments, summary_rows,
        new_class,
        extractors.parse_number(new_area_text) if new_area_text else None,
        low_growth, high_growth,
        _history_increase_by_section(root, slugs, costs),
        metrics,
        {
            "aboveground_area": new_number("new_above"),
            "concrete_volume": new_number("new_concrete"),
            "facade_area": new_number("new_facade"),
        },
    )
    return render_template(
        "history_check.html",
        report=report,
        forecast=forecast,
        new_area_text=new_area_text,
        new_texts=new_texts,
        low_growth_text=comparison._percent_text(low_growth),
        high_growth_text=comparison._percent_text(high_growth),
        adjustments=adjustments,
        has_projects=bool(slugs),
    )


@bp.route("/investors", methods=["GET"])
def investor_summary_page():
    """Сводка для инвесторов: смета, прогнозируемое и подписанное
    удорожание по каждому объекту, и дельта между ними — по всем
    объектам сразу, а не только по выбранным для сравнения.
    """
    root = _projects_root()
    slugs = storage.list_project_slugs(root)
    filters = _investor_summary_filters(root, slugs)
    options = _investor_summary_options()
    table = _investor_summary_table(
        root, filters["slugs"], options["work_key"], options["inflation"],
    )
    return render_template(
        "investor_summary.html",
        table=table,
        has_projects=bool(slugs),
        filters=filters,
        options=options,
        inflation_note=_inflation_note(options),
        slugs=filters["slugs"],
        list_url=url_for("main.investor_summary_page"),
        # Вид работ и инфляция переживают фильтр: панель несёт их скрытыми
        # полями, чипы и «Сбросить» — в адресе.
        filter_keep=options["params"],
        filter_keep_query=urlencode(options["params"]),
        filter_params=_filter_params(filters),
        # «Сохранить в PDF» несёт тот же фильтр, что сейчас на экране.
        pdf_url=_with_filter_query(
            url_for("main.investor_summary_pdf"), filters, options["params"],
        ),
    )


def _investor_summary_filters(root, slugs):
    """Тот же фильтр по генподрядчику, классу, году и статусу, что у списка
    проектов, — для сводки по удорожанию и её PDF. Отбор на сервере, а не в
    браузере: так строка «Итого» считается по отобранным объектам, а не по
    всем сразу."""
    passports = finishing.mark(root, {slug: _safe_passport(root, slug) for slug in slugs})
    return project_filter.build(passports, request.args)


def _inflation_note(options):
    """Строка о поправке на инфляцию для подзаголовка, или ``None``."""
    if options["inflation"] is None:
        return None
    return (
        f'Смета приведена к ценам {options["target_year"]} года: инфляция '
        f'{options["inflation_text"]} % в год от года подписания. '
        "Прочие договора и удорожание — как есть."
    )


def _filter_params(filters):
    """Выбранные значения фильтра парами «имя — значение»."""
    return [
        (group["key"], option["value"])
        for group in filters["groups"]
        for option in group["options"]
        if option["checked"]
    ]


def _with_filter_query(url, filters, extra=()):
    """``url`` с выбранными значениями фильтра (и ``extra``) в адресе."""
    params = _filter_params(filters) + list(extra)
    return url + ("?" + urlencode(params) if params else "")


# Сводная тендерная таблица — тот же порядок размера, что и портфельный файл
# импорта (сотни колонок оформления на тысячу с лишним строк).
MAX_KP_ANALYSIS_SIZE = 50 * 1024 * 1024
# Сколько готовый файл анализа ждёт, пока его скачают.
KP_ANALYSIS_KEEP_SECONDS = 24 * 60 * 60
_KP_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")


def _building_class_choices(root):
    """Классы для выпадающих списков — постоянный набор и то, что сверх
    него записано в паспортах объектов."""
    return passport_module.building_class_choices(
        _safe_passport(root, slug) for slug in storage.list_project_slugs(root)
    )


def _kp_form(error=None, status=200, **values):
    return render_template(
        "kp_analysis.html",
        building_classes=_building_class_choices(_projects_root()),
        error=error,
        building_class=values.get("building_class"),
        area_text=values.get("area_text", ""),
        inflation_text=(
            values["inflation_text"] if values.get("inflation_text")
            else comparison._percent_text(comparison.DEFAULT_INFLATION)
        ),
        analysis=values.get("analysis"),
        ranking=values.get("ranking"),
        history=values.get("history") or {},
        averages=values.get("averages"),
        area=values.get("area"),
        token=values.get("token"),
        file_name=values.get("file_name"),
        format_number=passport_module.format_number,
        format_percent=cost_increase.format_percent,
        format_big_money=kp_analysis.format_big_money,
    ), status


def _kp_class_projects(root, passports, building_class):
    """Объекты выбранного класса со сметой и обоими отчётами по удорожанию —
    теми же функциями, что у «Сводки по удорожанию», чтобы средняя здесь и
    цифры там считались из одного и того же. ``passports`` — {slug: паспорт}
    всех объектов базы."""
    projects = []
    for slug, passport in passports.items():
        if passport.get("building_class") != building_class:
            continue
        estimate_totals = _estimate_totals(root, slug)
        projects.append(kp_analysis.Project(
            name=passport.get("project_name") or slug,
            passport=passport,
            estimate=estimate_totals,
            signed_report=_cost_increase_report(root, slug, estimate_totals),
            predicted_report=_predicted_increase_report(root, slug),
        ))
    return projects


def _drop_stale_kp_results(folder):
    now = time.time()
    for path in folder.glob("*.xlsx"):
        try:
            if now - path.stat().st_mtime > KP_ANALYSIS_KEEP_SECONDS:
                path.unlink()
                path.with_suffix(".name").unlink(missing_ok=True)
                path.with_suffix(".pdf").unlink(missing_ok=True)
        except OSError:
            pass  # занят или уже удалён — уберётся при следующем анализе


@bp.route("/kp-analysis", methods=["GET"])
def kp_analysis_page():
    return _kp_form()


@bp.route("/kp-analysis", methods=["POST"])
def run_kp_analysis():
    """Сводная тендерная таблица против средней по классу: страница с
    результатом и тот же файл с заполненными «Комментариями» и «Ожидаемой
    стоимостью» на скачивание."""
    root = _projects_root()
    building_class = request.form.get("building_class") or ""
    area_text = (request.form.get("area") or "").strip()
    values = {"building_class": building_class, "area_text": area_text}

    offer_file = request.files.get("offer_file")
    if not offer_file or not offer_file.filename:
        return _kp_form("Выберите файл .xlsx со сводной таблицей предложений", 400, **values)
    if not offer_file.filename.lower().endswith(ALLOWED_KP_EXTENSION):
        return _kp_form("Файл должен быть в формате .xlsx", 400, **values)
    if building_class not in _building_class_choices(root):
        return _kp_form("Выберите класс жилья", 400, **values)
    area = extractors.parse_number(area_text)
    if area is None or area <= 0:
        return _kp_form("Укажите общую площадь объекта числом, в м²", 400, **values)
    # Поле приходит заполненным ставкой по умолчанию; пустое — та же ставка,
    # а 0 — «без поправки на инфляцию».
    inflation_text = (request.form.get("inflation") or "").strip()
    values["inflation_text"] = inflation_text
    inflation = comparison.DEFAULT_INFLATION
    if inflation_text:
        inflation = comparison._percent_in_range(inflation_text, *comparison.INFLATION_RANGE)
        if inflation is None:
            return _kp_form("Укажите инфляцию числом, в % в год — например, 12", 400, **values)
    if inflation == 0:
        inflation = None

    data = offer_file.read()
    if len(data) > MAX_KP_ANALYSIS_SIZE:
        return _kp_form("Файл слишком большой — до 50 МБ", 400, **values)
    if not upload_guard.is_office_zip(io.BytesIO(data)):
        return _kp_form("Файл повреждён или не является настоящим .xlsx", 400, **values)
    try:
        offer = kp_analysis.parse_offer(io.BytesIO(data))
    except kp_analysis.OfferError as e:
        current_app.logger.warning("Анализ КП отклонён: %s", e)
        return _kp_form(str(e), 400, **values)

    passports = {slug: _safe_passport(root, slug) for slug in storage.list_project_slugs(root)}
    averages = kp_analysis.class_averages(
        _kp_class_projects(root, passports, building_class), building_class,
        inflation=inflation,
    )
    analysis = kp_analysis.analyze(offer, averages, area)
    ranking = kp_analysis.rank(analysis, area)
    history = kp_analysis.contractor_history(
        analysis.contractors, list(passports.values()), building_class,
    )

    folder = storage.kp_analysis_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    _drop_stale_kp_results(folder)
    token = secrets.token_hex(16)
    (folder / f"{token}.xlsx").write_bytes(
        kp_analysis.write_remarks(data, analysis.remarks, analysis.new_columns),
    )
    file_name = f"{Path(offer_file.filename).stem} — анализ.xlsx"
    (folder / f"{token}.name").write_text(file_name, encoding="utf-8")
    (folder / f"{token}.pdf").write_bytes(pdf_export.build_kp_ranking_pdf(
        ranking, building_class, area, averages.considered, averages.excluded,
        offer_file.filename, history, averages=averages,
    ))
    current_app.logger.info(
        "Анализ КП: %d подрядчиков, %d разделов, класс %s, %s м²",
        len(analysis.contractors), len(analysis.sections), building_class, area_text,
    )
    return _kp_form(
        analysis=analysis, ranking=ranking, history=history, averages=averages,
        area=area, token=token, file_name=file_name, **values,
    )


@bp.route("/kp-analysis/download/<token>", methods=["GET"])
def download_kp_analysis(token):
    if not _KP_TOKEN_RE.match(token):
        abort(404)
    folder = storage.kp_analysis_dir(_projects_root())
    path = folder / f"{token}.xlsx"
    if not path.exists():
        abort(404)
    name_path = folder / f"{token}.name"
    file_name = name_path.read_text(encoding="utf-8") if name_path.exists() else "анализ КП.xlsx"
    return send_file(
        io.BytesIO(path.read_bytes()),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=file_name,
    )


@bp.route("/kp-analysis/download/<token>/pdf", methods=["GET"])
def download_kp_ranking_pdf(token):
    """Рейтинг предложений того же анализа — PDF, собранный вместе с
    отработанным файлом, чтобы не разбирать таблицу и объекты второй раз."""
    if not _KP_TOKEN_RE.match(token):
        abort(404)
    folder = storage.kp_analysis_dir(_projects_root())
    path = folder / f"{token}.pdf"
    if not path.exists():
        abort(404)
    name_path = folder / f"{token}.name"
    stem = (
        name_path.read_text(encoding="utf-8").removesuffix(" — анализ.xlsx")
        if name_path.exists() else "КП"
    )
    return send_file(
        io.BytesIO(path.read_bytes()),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"{stem} — рейтинг предложений.pdf",
    )


@bp.route("/investors/pdf", methods=["GET"])
def investor_summary_pdf():
    """PDF повторяет то, что сейчас на экране: без ``?slug=`` — вся сводка
    (с тем же фильтром по генподрядчику, классу и прочему, что на странице),
    с ним — тот же один объект и та же карточка деталей под ним, что
    показывал фильтр на странице."""
    root = _projects_root()
    slugs = storage.list_project_slugs(root)
    if not slugs:
        # Нечего класть в файл — назад на страницу, она сама объяснит, что
        # объектов пока нет, а не отдаст пустой PDF.
        return redirect(url_for("main.investor_summary_page"))
    slugs = _investor_summary_filters(root, slugs)["slugs"]
    options = _investor_summary_options()
    work_key, inflation = options["work_key"], options["inflation"]
    selected_slug = request.args.get("slug")
    show_total = True
    if selected_slug in slugs:
        table = _investor_summary_table(root, [selected_slug], work_key, inflation)
        show_total = False
        # По одному виду работ карточки деталей нет — как и на экране.
        detail_row = table["rows"][0] if work_key is None else None
    else:
        table = _investor_summary_table(root, slugs, work_key, inflation)
        detail_row = None
    pdf_bytes = pdf_export.build_investor_summary_pdf(
        table, detail_row, show_total=show_total,
        work_label=options["work_label"],
        inflation_note=_inflation_note(options),
    )
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": "attachment; filename=svodka_po_udorozhaniyu.pdf"},
    )


@bp.route("/projects/new", methods=["GET"])
def new_project_form():
    return render_template("new_project.html", error=None)


@bp.route("/master-import", methods=["GET"])
def master_import_form():
    return render_template("master_import.html", error=None, report=None)


@bp.route("/master-import", methods=["POST"])
def run_master_import():
    """Create or update a project for every project block in the uploaded
    portfolio workbook. Overwrites passport fields it finds on existing
    projects outright — no partial-merge protection — because that's what
    was asked for in exchange for keeping this simple; see
    ``master_import.apply_import`` for exactly which fields that covers.
    """
    root = _projects_root()
    xlsx_file = request.files.get("workbook_file")
    if not xlsx_file or not xlsx_file.filename:
        return render_template(
            "master_import.html", error="Выберите файл .xlsx", report=None,
        ), 400
    if not xlsx_file.filename.lower().endswith(ALLOWED_ESTIMATE_EXTENSION):
        return render_template(
            "master_import.html", error="Файл должен быть в формате .xlsx", report=None,
        ), 400
    data = xlsx_file.read()
    if len(data) > MAX_MASTER_IMPORT_SIZE:
        return render_template(
            "master_import.html", error="Файл слишком большой — до 50 МБ", report=None,
        ), 400
    if not upload_guard.is_office_zip(io.BytesIO(data)):
        return render_template(
            "master_import.html",
            error="Файл повреждён или не является настоящим .xlsx", report=None,
        ), 400
    try:
        parsed = master_import.parse_workbook(io.BytesIO(data))
    except master_import.MasterImportError as e:
        current_app.logger.warning("Импорт из сводного файла отклонён: %s", e)
        return render_template("master_import.html", error=str(e), report=None), 400

    report = master_import.apply_import(root, parsed)
    created = [r["name"] for r in report if r["action"] == "created"]
    updated = [r["name"] for r in report if r["action"] == "updated"]
    skipped = [r for r in report if r["action"] == "skipped"]
    _log_upload(
        root, f"Импорт из сводного файла «{xlsx_file.filename}»",
        [f"Создано: {len(created)}, обновлено: {len(updated)}"
         + (f", пропущено: {len(skipped)}" if skipped else "")]
        + [f"+ создан: {name}" for name in created]
        + [f"~ обновлён: {name}" for name in updated]
        + [f"! пропущен: {r['name']} — {r['problem']}" for r in skipped],
    )
    current_app.logger.info(
        "Импорт из сводного файла: %d проектов (создано %d, обновлено %d)",
        len(report),
        sum(1 for r in report if r["action"] == "created"),
        sum(1 for r in report if r["action"] == "updated"),
    )
    return render_template("master_import.html", error=None, report=report)


@bp.route("/projects", methods=["POST"])
def create_project():
    root = _projects_root()
    project_name = request.form.get("project_name", "").strip()
    dgp_file = request.files.get("dgp_file")
    tz_file = request.files.get("tz_file")
    smeta_file = request.files.get("smeta_file")
    kp_file = request.files.get("kp_file")
    contract_terms_file = request.files.get("contract_terms_file")
    cover_file = request.files.get("cover_file")
    cost_increase_file = request.files.get("cost_increase_file")
    predicted_increase_file = request.files.get("predicted_increase_file")

    if not project_name:
        return render_template("new_project.html", error="Введите название проекта"), 400
    # ДГП и ТЗ are what the passport is auto-filled from, but neither is
    # required to create a project: a project started with nothing but a
    # name gets an empty passport, filled in by hand, and either file can be
    # added afterwards from the project page (``upload_dgp``/``upload_tz``).
    has_dgp = bool(dgp_file and dgp_file.filename)
    if has_dgp and not dgp_file.filename.lower().endswith(ALLOWED_EXTENSION):
        return render_template("new_project.html", error="Договор должен быть в формате .docx"), 400
    if has_dgp and not upload_guard.is_office_zip(dgp_file):
        return render_template(
            "new_project.html",
            error="Файл Договора повреждён или не является настоящим .docx",
        ), 400
    has_tz = bool(tz_file and tz_file.filename)
    if has_tz and not tz_file.filename.lower().endswith(ALLOWED_EXTENSION):
        return render_template("new_project.html", error="ТЗ должно быть в формате .docx"), 400
    if has_tz and not upload_guard.is_office_zip(tz_file):
        return render_template(
            "new_project.html", error="Файл ТЗ повреждён или не является настоящим .docx",
        ), 400
    has_smeta = bool(smeta_file and smeta_file.filename)
    if has_smeta and not smeta_file.filename.lower().endswith(ALLOWED_ESTIMATE_EXTENSION):
        return render_template("new_project.html", error="Смета должна быть в формате .xlsx"), 400
    if has_smeta and not upload_guard.is_office_zip(smeta_file):
        return render_template(
            "new_project.html", error="Файл сметы повреждён или не является настоящим .xlsx",
        ), 400
    has_kp = bool(kp_file and kp_file.filename)
    if has_kp and not kp_file.filename.lower().endswith(ALLOWED_KP_EXTENSION):
        return render_template("new_project.html", error="КП должно быть в формате .xlsx"), 400
    if has_kp and not upload_guard.is_office_zip(kp_file):
        return render_template(
            "new_project.html", error="Файл КП повреждён или не является настоящим .xlsx",
        ), 400
    has_contract_terms = bool(contract_terms_file and contract_terms_file.filename)
    if has_contract_terms:
        if not contract_terms_file.filename.lower().endswith(ALLOWED_CONTRACT_TERMS_EXTENSION):
            return render_template(
                "new_project.html",
                error="Протокол окончательных условий должен быть в формате PDF",
            ), 400
        if not upload_guard.is_pdf(contract_terms_file):
            return render_template(
                "new_project.html",
                error="Файл протокола повреждён или не является настоящим PDF",
            ), 400
        contract_terms_file.seek(0, 2)
        if contract_terms_file.tell() > MAX_CONTRACT_TERMS_SIZE:
            contract_terms_file.seek(0)
            return render_template(
                "new_project.html",
                error="Файл протокола слишком большой — до 15 МБ",
            ), 400
        contract_terms_file.seek(0)
    has_cover = bool(cover_file and cover_file.filename)
    if has_cover:
        problem = _cover_problem(cover_file)
        if problem:
            return render_template("new_project.html", error=problem), 400

    has_cost_increase = bool(cost_increase_file and cost_increase_file.filename)
    cost_increase_data = None
    cost_increase_lines = None
    if has_cost_increase:
        if not cost_increase_file.filename.lower().endswith(ALLOWED_ESTIMATE_EXTENSION):
            return render_template(
                "new_project.html", error="Файл удорожания должен быть в формате .xlsx",
            ), 400
        cost_increase_data = cost_increase_file.read()
        if len(cost_increase_data) > MAX_COST_INCREASE_SIZE:
            return render_template(
                "new_project.html", error="Файл удорожания слишком большой — до 15 МБ",
            ), 400
        if not upload_guard.is_office_zip(io.BytesIO(cost_increase_data)):
            return render_template(
                "new_project.html",
                error="Файл удорожания повреждён или не является настоящим .xlsx",
            ), 400
        try:
            cost_increase_lines = cost_increase.read_lines(io.BytesIO(cost_increase_data))
        except cost_increase.CostIncreaseError as e:
            current_app.logger.warning("Файл удорожания отклонён: %s", e)
            return render_template(
                "new_project.html",
                error="Не удалось прочитать файл удорожания — нужна таблица со столбцами «было» и «стало»",
            ), 400

    has_predicted_increase = bool(predicted_increase_file and predicted_increase_file.filename)
    predicted_increase_data = None
    predicted_increase_lines = None
    if has_predicted_increase:
        if not predicted_increase_file.filename.lower().endswith(ALLOWED_ESTIMATE_EXTENSION):
            return render_template(
                "new_project.html",
                error="Файл прогнозируемого удорожания должен быть в формате .xlsx",
            ), 400
        predicted_increase_data = predicted_increase_file.read()
        if len(predicted_increase_data) > MAX_COST_INCREASE_SIZE:
            return render_template(
                "new_project.html",
                error="Файл прогнозируемого удорожания слишком большой — до 15 МБ",
            ), 400
        if not upload_guard.is_office_zip(io.BytesIO(predicted_increase_data)):
            return render_template(
                "new_project.html",
                error="Файл прогнозируемого удорожания повреждён или не является настоящим .xlsx",
            ), 400
        try:
            predicted_increase_lines = predicted_increase.read_lines(
                io.BytesIO(predicted_increase_data)
            )
        except predicted_increase.PredictedIncreaseError as e:
            current_app.logger.warning("Файл прогнозируемого удорожания отклонён: %s", e)
            return render_template(
                "new_project.html",
                error=(
                    "Не удалось прочитать файл прогнозируемого удорожания — нужна "
                    "таблица со столбцом «Предполагаемое ДС» по видам работ"
                ),
            ), 400

    try:
        slug, staging_root = storage.begin_project(root, project_name)
    except ValueError:
        # The name is non-empty but consists only of characters slugify
        # strips (e.g. "***"), so there is no usable folder name for it.
        return render_template(
            "new_project.html",
            error="Название проекта должно содержать хотя бы одну букву или цифру",
        ), 400

    # Built in a staging directory — root/.staging/<slug>, not root/<slug> —
    # and published by rename only once the passport is written. A creation
    # that fails partway (a corrupt upload, a crash) then leaves its debris
    # in staging, invisible to list_project_slugs and swept away on the next
    # restart, rather than a half-built project sitting in the real project
    # list with documents on disk and no way to reach it through the UI.
    raw = storage.raw_dir(staging_root, slug)
    dgp_path = raw / "dgp.docx"
    tz_path = raw / "tz.docx"
    if has_dgp:
        dgp_file.save(dgp_path)
    if has_tz:
        tz_file.save(tz_path)

    if has_cover:
        storage.save_cover(
            staging_root, slug, cover_file, Path(cover_file.filename).suffix.lower(),
        )

    if has_smeta:
        smeta_path = storage.estimate_path(staging_root, slug)
        smeta_file.save(smeta_path)
        try:
            estimate.read_estimate(smeta_path)
        except estimate.EstimateReadError as e:
            current_app.logger.warning("Не удалось разобрать смету: %s", e)
            storage.discard_staging(staging_root, slug)
            return render_template(
                "new_project.html",
                error="Не удалось прочитать смету — убедитесь, что это корректный файл .xlsx",
            ), 400

    if has_kp:
        kp_file.save(storage.kp_path(staging_root, slug))

    if has_cost_increase:
        # Same logging as the standalone upload: if the number on the page
        # is ever questioned, the log shows what the program got from this
        # file at upload time.
        report = cost_increase.build_report(
            cost_increase_lines, _estimate_totals(staging_root, slug),
        )
        current_app.logger.info(
            "Проект «%s»: удорожание %.2f руб. от %s",
            project_name, report.total.delta,
            "сметы" if report.from_estimate else "столбца «было»",
        )
        storage.cost_increase_path(staging_root, slug).write_bytes(cost_increase_data)

    if has_predicted_increase:
        report = predicted_increase.build_report(predicted_increase_lines)
        current_app.logger.info(
            "Проект «%s»: прогнозируемое удорожание %.2f руб.",
            project_name, report.total.amount,
        )
        storage.predicted_increase_path(staging_root, slug).write_bytes(
            predicted_increase_data
        )

    try:
        data = passport_module.build_passport(
            project_name, dgp_path if has_dgp else None, tz_path if has_tz else None,
        )
    except DocxReadError as e:
        current_app.logger.warning("Не удалось разобрать загруженный файл: %s", e)
        storage.discard_staging(staging_root, slug)
        return render_template(
            "new_project.html",
            error="Не удалось прочитать файл — убедитесь, что это корректный .docx",
        ), 400

    problem = None
    if has_contract_terms:
        # Built after the passport so the VAT rule has the signing year.
        dest = storage.contract_terms_path(staging_root, slug)
        contract_terms_file.save(dest)
        started = time.monotonic()
        try:
            extracted, filled, problem = passport_module.build_contract_terms(
                dest, year_signed=data.get("year_signed"), project_name=project_name,
            )
        except passport_module.RecognitionBusy:
            # The project is created all the same, its protocol kept on file
            # to be read again with "Заменить файл протокола".
            current_app.logger.warning("Протокол нового проекта не распознан: сервер занят")
            extracted, filled = {}, []
            problem = passport_module.CONTRACT_PROBLEM_BUSY_NEW
        except pdf_reader.PdfReadError as e:
            current_app.logger.warning("Не удалось прочитать протокол: %s", e)
            storage.discard_staging(staging_root, slug)
            return render_template(
                "new_project.html",
                error="Не удалось прочитать протокол — убедитесь, что это корректный PDF",
            ), 400
        data.update(extracted)
        data["contract_auto_fields"] = filled
        _log_recognition(
            root, slug, project_name, dest, "create", extracted, problem, started,
        )

    passport_module.save_passport(data, storage.passport_path(staging_root, slug))
    storage.publish_project(root, slug, staging_root)
    _log_upload(root, f"Новый проект «{project_name}»", [
        f"{label}: {request.files[field].filename}"
        for field, label in _NEW_PROJECT_FILE_LABELS
        if request.files.get(field) and request.files[field].filename
    ])
    return redirect(url_for("main.project_page", slug=slug, problem=problem))


def _log_recognition(root, slug, project_name, file_path, mode, extracted, problem, started):
    """One line in the local recognition log (see ``app/corrections.py``) —
    what was found, by what, how long it took. A log that can't be written
    must not cost the upload: it is reported and the request goes on."""
    try:
        corrections.record_recognition(
            root, project=slug, project_name=project_name, file_path=file_path,
            mode=mode, data=extracted, problem=problem,
            scan_order=passport_module.contract_scan_order(),
            seconds=time.monotonic() - started,
        )
    except OSError:
        current_app.logger.exception("Журнал распознаваний не записан")


def _log_upload(root, title, lines=()):
    """Одна запись в журнале загрузок (``app/upload_log.py``). Журнал, который
    не удалось записать, не должен стоить загрузки: ошибка уходит в лог
    сервера, а запрос идёт дальше."""
    try:
        upload_log.record(root, session.get("user"), title, lines)
    except OSError:
        current_app.logger.exception("Журнал загрузок не записан")


def _log_project_file(root, slug, what, upload):
    """«Проект «…» обновлён» и строка «что: имя файла» под ней."""
    name = _safe_passport(root, slug).get("project_name") or slug
    _log_upload(root, f"Проект «{name}» обновлён", [f"{what}: {upload.filename}"])


# Подписи файлов нового проекта в журнале загрузок — по полям формы.
_NEW_PROJECT_FILE_LABELS = (
    ("dgp_file", "ДГП"),
    ("tz_file", "ТЗ"),
    ("smeta_file", "Смета"),
    ("kp_file", "КП"),
    ("contract_terms_file", "Протокол условий договора"),
    ("cost_increase_file", "Удорожание"),
    ("predicted_increase_file", "Прогнозируемое удорожание"),
    ("cover_file", "Обложка"),
)


def _estimate_totals(root, slug):
    """Стоимость по видам работ из сметы проекта — то, с чем сверяется столбец
    «было» файла удорожания. Пустой словарь, если сметы нет или её не удалось
    разобрать: тогда сверять просто не с чем, и об этом честно говорится на
    странице, а не выдаётся за сошедшуюся проверку.

    Читается тем же кодом, что и сравнение проектов, — иначе одна и та же
    смета давала бы здесь одни цифры, а там другие.
    """
    return excel_report.estimate_costs(root, slug)[0]


def _estimate_unmatched_sections(root, slug):
    """Названия разделов сметы, которым не нашлось строки в отчёте — то же,
    что тихо уходит в лог estimate_sections, но здесь для показа на
    странице: раздел, пропавший из отчёта, не должен быть виден только
    тому, кто читает лог продакшна.
    """
    return excel_report.estimate_costs(root, slug)[2]


def _estimate_from_master_import(root, slug):
    """``[{"label", "volume", "amount"}, ...]`` — вид работ, объём и сумма
    из импорта сводного файла (колонки «Объем» и «ДГП», либо «Протокол ОУ»,
    если «ДГП» в блоке нет вовсе — см. ``master_import.estimate_column_key``), одна строка на
    строку сводного файла, для показа в «Смете» там, где своего файла
    сметы нет, но данные импорта есть. None, если для проекта не было
    импорта или в нём нет ни одной подходящей строки.

    Строки не группируются по виду работ, в отличие от того, что считается
    для сравнения объектов и коэффициентов (там «Ж/Б конструкции» и
    «Металлические конструкции» складываются в одну «Монолит + МК») —
    объёмы этих двух строк в разных единицах измерения, складывать их было
    бы неверно, а показывать сумму денег без объёма после того, как объём
    попросили, тоже не дело.
    """
    cost_table = master_import.load_cost_table(root, slug)
    if cost_table is None:
        return None
    column_key = master_import.estimate_column_key(cost_table)
    rows = []
    for row in cost_table["rows"]:
        # Excluded explicitly, not left to classify() returning None on its
        # own — see estimate_sections_from_cost_table in master_import.py
        # for the workbook line this let through before ("Итого СМР, в тч
        # Отделка и Нулевой цикл..." reads as "SHELL & CORE").
        if estimate_sections.is_total_marker(row["label"]):
            continue
        if estimate_sections.classify(row["label"]) is None:
            continue
        amount = master_import.estimate_row_amount(row, column_key)
        if amount is None:
            continue
        volume = row["values"].get(master_import.VOLUME_COLUMN_KEY)
        if isinstance(volume, bool) or not isinstance(volume, (int, float)):
            volume = None
        rows.append({"label": row["label"], "volume": volume, "amount": amount})
    return rows or None


def _concrete_volume_from_estimate(root, slug):
    """Объём монолита по смете проекта, в м³ — «Предлагаемое количество» из
    раздела «Возведение несущих конструкций здания». None, если сметы нет, её
    не удалось разобрать, или в ней нет такого раздела: коэффициент бетона
    тогда посчитать не из чего, и страница должна честно об этом сказать, а
    не подставлять ноль.
    """
    path = storage.estimate_path(root, slug)
    if not excel_report.estimate_file_is_current(root, slug):
        return None
    try:
        return estimate_sections.read_concrete_volume(path)
    except estimate_sections.EstimateSectionsError as e:
        current_app.logger.warning("Не удалось прочитать смету: %s", e)
        return None


def _concrete_volume_from_master_import(root, slug):
    cost_table = master_import.load_cost_table(root, slug)
    if cost_table is None:
        return None
    return master_import.concrete_volume_from_cost_table(cost_table)


def _concrete_volume(root, slug, passport_data):
    """Действующий объём монолита: вписанный вручную в паспорте, а если там
    пусто — тот, что нашёлся в смете, а если и сметы нет — тот, что пришёл
    из импорта сводного файла. Ручное значение важнее смeтного — оно и
    существует ради тех случаев, где разбор смет ошибается, смета устроена не
    так, как он ожидает, или её вовсе нет; смета важнее импорта, потому что
    она про сам проект, а сводный файл — портфельная сводка.
    """
    manual = passport_data.get(passport_module.CONCRETE_VOLUME_FIELD)
    if manual is not None:
        return manual
    from_estimate = _concrete_volume_from_estimate(root, slug)
    if from_estimate is not None:
        return from_estimate
    return _concrete_volume_from_master_import(root, slug)


def _concrete_coefficients(root, slugs, passports):
    """``{slug: коэффициент}`` для сравнения проектов — та же формула, что и
    на странице проекта, посчитанная для каждого выбранного проекта."""
    return {
        slug: passport_module.concrete_coefficient(
            passports[slug], _concrete_volume(root, slug, passports[slug])
        )
        for slug in slugs
    }


def _facade_area_from_estimate(root, slug):
    """Площадь фасада по смете проекта, в м² — «Предлагаемое количество» из
    раздела сметы, в заголовке которого встречается «фасад». None, если
    сметы нет, её не удалось разобрать, или в ней нет такого раздела."""
    path = storage.estimate_path(root, slug)
    if not excel_report.estimate_file_is_current(root, slug):
        return None
    try:
        return estimate_sections.read_facade_area(path)
    except estimate_sections.EstimateSectionsError as e:
        current_app.logger.warning("Не удалось прочитать смету: %s", e)
        return None


def _facade_area_from_master_import(root, slug):
    cost_table = master_import.load_cost_table(root, slug)
    if cost_table is None:
        return None
    return master_import.facade_area_from_cost_table(cost_table)


def _facade_area(root, slug, passport_data):
    """Действующая площадь фасада: вписанная вручную в паспорте, а если там
    пусто — та, что нашлась в смете, а если и сметы нет — та, что пришла из
    импорта сводного файла. Тот же порядок приоритета, что и у
    ``_concrete_volume``.
    """
    manual = passport_data.get(passport_module.FACADE_AREA_FIELD)
    if manual is not None:
        return manual
    from_estimate = _facade_area_from_estimate(root, slug)
    if from_estimate is not None:
        return from_estimate
    return _facade_area_from_master_import(root, slug)


def _facade_coefficients(root, slugs, passports):
    """``{slug: коэффициент}`` для сравнения проектов — та же формула, что и
    на странице проекта, посчитанная для каждого выбранного проекта."""
    return {
        slug: passport_module.facade_coefficient(
            passports[slug], _facade_area(root, slug, passports[slug])
        )
        for slug in slugs
    }


def _concrete_cost_breakdown(root, slug):
    """Материалы и СМР по позиции «4» классификатора сметы («Возведение
    несущих конструкций здания»), за вычетом позиции «4.3»
    (металлоконструкции), в рублях — ``(None, None)``, если смету не
    удалось разобрать, её нет, или в ней нет такой позиции."""
    path = storage.estimate_path(root, slug)
    if not excel_report.estimate_file_is_current(root, slug):
        return None, None
    try:
        return estimate_sections.read_concrete_cost_breakdown(path)
    except estimate_sections.EstimateSectionsError as e:
        current_app.logger.warning("Не удалось прочитать смету: %s", e)
        return None, None


def _concrete_cost_per_m3(root, slugs, passports):
    """``({slug: материалы, ₽/м³}, {slug: СМР, ₽/м³})`` для сравнения
    проектов: стоимость по классификатору (см. ``_concrete_cost_breakdown``),
    делённая на действующий объём монолита. Проект без сметного разбиения,
    без объёма монолита, или с нулевым объёмом — в оба словаря не попадает,
    а не встаёт туда с ложным нулём или делением на ноль."""
    materials_by_slug, works_by_slug = {}, {}
    for slug in slugs:
        volume = _concrete_volume(root, slug, passports[slug])
        if not volume:
            continue
        materials, works = _concrete_cost_breakdown(root, slug)
        # Decimal for the division itself (volume converted to match, so the
        # divide doesn't mix types) but float once the ratio is final — the
        # PDF chart machinery downstream does plain float arithmetic on
        # width_pct, and a stray Decimal there fails with a TypeError
        # rather than a wrong number.
        if materials is not None:
            materials_by_slug[slug] = float(materials / Decimal(str(volume)))
        if works is not None:
            works_by_slug[slug] = float(works / Decimal(str(volume)))
    return materials_by_slug, works_by_slug


def _cost_increase_file_is_current(root, slug):
    """Загруженный файл удорожания — тот, что надо читать, а не колонка
    «ИТОГО ДС» импорта: побеждает то, что загружено позже (см.
    ``master_import.own_file_is_current``)."""
    return master_import.own_file_is_current(
        root, slug, storage.cost_increase_path(root, slug),
        master_import.cost_increase_lines_from_cost_table,
    )


def _predicted_increase_file_is_current(root, slug):
    """То же, что ``_cost_increase_file_is_current``, для прогнозируемого
    удорожания и колонки «Предполагаемое ДС»."""
    return master_import.own_file_is_current(
        root, slug, storage.predicted_increase_path(root, slug),
        master_import.predicted_increase_lines_from_cost_table,
    )


def _cost_increase_report(root, slug, estimate_totals=None):
    """Удорожание по видам работ, или None, если читать нечего.

    None и там, где файл есть, но прочитать его не удалось: файл, который
    после загрузки успели поправить в Excel, не должен ронять всю страницу
    проекта — на ней, кроме удорожания, есть и паспорт, и смета.

    ``estimate_totals`` — сюда можно передать уже прочитанную смету
    проекта, если вызывающий код и так её только что читал (страница
    сводки по удорожанию читает смету каждого объекта отдельно): смета
    — тяжёлый xlsx, и второй раз его разбирать ради той же цифры незачем.
    Не передан — читается здесь же, как раньше.

    Файла нет — пробуем собрать тот же отчёт из колонки «ИТОГО ДС» импорта
    сводного файла, если он для этого проекта был. Свой загруженный файл
    удорожания важнее: если он есть, импорт даже не смотрится.
    """
    path = storage.cost_increase_path(root, slug)
    if _cost_increase_file_is_current(root, slug):
        if estimate_totals is None:
            estimate_totals = _estimate_totals(root, slug)
        try:
            return cost_increase.read_report(path, estimate_totals)
        except cost_increase.CostIncreaseError as e:
            current_app.logger.warning("Не удалось прочитать файл удорожания: %s", e)
            return None

    cost_table = master_import.load_cost_table(root, slug)
    if cost_table is None:
        return None
    lines = master_import.cost_increase_lines_from_cost_table(cost_table)
    if not lines:
        return None
    if estimate_totals is None:
        estimate_totals = _estimate_totals(root, slug)
    return cost_increase.build_report(lines, estimate_totals)


def _predicted_increase_report(root, slug):
    """Прогнозируемое удорожание по видам работ для одного проекта, или
    None, если файла нет или прочитать его не удалось — та же логика, что
    и у ``_cost_increase_report``, для того же файла, только про
    предполагаемую, а не подписанную сумму.

    Файла нет — тот же запасной источник, что и у ``_cost_increase_report``:
    колонка «Предполагаемое ДС» импорта сводного файла, если он был.
    """
    path = storage.predicted_increase_path(root, slug)
    if _predicted_increase_file_is_current(root, slug):
        try:
            return predicted_increase.read_report(path)
        except predicted_increase.PredictedIncreaseError as e:
            current_app.logger.warning(
                "Не удалось прочитать файл прогнозируемого удорожания: %s", e
            )
            return None

    cost_table = master_import.load_cost_table(root, slug)
    if cost_table is None:
        return None
    lines = master_import.predicted_increase_lines_from_cost_table(cost_table)
    if not lines:
        return None
    return predicted_increase.build_report(lines)


def _back_to_pair():
    """Куда ведёт «Вернуться к сравнению двух объектов» на странице проекта:
    адрес сравнения, с которого сюда пришли (``back``), — только если это и
    правда страница сравнения на этом же сайте, иначе кнопки нет."""
    back = request.args.get("back") or ""
    pair = url_for("main.pair_analysis_page")
    if back == pair or back.startswith(pair + "?"):
        return back
    return None


@bp.route("/projects/<slug>", methods=["GET"])
def project_page(slug):
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    path = storage.passport_path(root, slug)
    if not path.exists():
        abort(404)
    data = passport_module.load_passport(path)
    estimate_file = storage.estimate_path(root, slug)
    has_estimate = excel_report.estimate_file_is_current(root, slug)
    concrete_volume = _concrete_volume(root, slug, data)
    concrete_coefficient = passport_module.concrete_coefficient(data, concrete_volume)
    facade_area = _facade_area(root, slug, data)
    facade_coefficient = passport_module.facade_coefficient(data, facade_area)
    estimate_unmatched_sections = (
        _estimate_unmatched_sections(root, slug) if has_estimate else []
    )
    manual_coefficients_date = passport_module.manual_coefficients_date_display(data)
    lbm_files = lbm.files(root, slug)
    return render_template(
        "project.html",
        slug=slug,
        passport=data,
        with_finishing=finishing.has_finishing(root, slug),
        back_to_pair=_back_to_pair(),
        fields=passport_module.PASSPORT_FIELDS,
        field_labels=passport_module.FIELD_LABELS,
        ocr_fields=data.get("ocr_fields", []),
        ai_fields=data.get("ai_fields", []),
        price_per_sqm=passport_module.price_per_sqm(data),
        building_class_options=_building_class_choices(root),
        numeric_fields=passport_module.NUMERIC_FIELDS,
        format_number=passport_module.format_number,
        has_estimate=has_estimate,
        sheets=estimate.read_estimate(estimate_file) if has_estimate else [],
        estimate_from_master_import=(
            None if has_estimate else _estimate_from_master_import(root, slug)
        ),
        # Своя смета загружена, но импорт сводного файла новее — на
        # странице сказано, почему её не видно.
        estimate_superseded_on=(
            _file_date(estimate_file)
            if not has_estimate and estimate_file.exists() else None
        ),
        concrete_volume=concrete_volume,
        concrete_coefficient=concrete_coefficient,
        facade_area=facade_area,
        facade_coefficient=facade_coefficient,
        estimate_unmatched_sections=estimate_unmatched_sections,
        manual_coefficients_date=manual_coefficients_date,
        cover_version=_cover_version(root, slug),
        has_contract_terms=storage.contract_terms_path(root, slug).exists(),
        # A project can have some of these fields filled from the portfolio
        # Excel import despite never having had a protocol PDF uploaded —
        # the "Паспорт договора" card should still offer to show/edit them
        # rather than showing only the upload prompt.
        has_contract_fields=any(data.get(field) for field in passport_module.CONTRACT_FIELDS),
        has_cost_increase=_cost_increase_file_is_current(root, slug),
        cost_increase_report=_cost_increase_report(root, slug),
        format_percent=cost_increase.format_percent,
        format_delta=cost_increase.format_delta,
        cost_increase_problem=cost_increase.PROBLEM_MESSAGES.get(
            request.args.get("increase")
        ),
        has_predicted_increase=_predicted_increase_file_is_current(root, slug),
        predicted_increase_report=_predicted_increase_report(root, slug),
        other_contracts_report=_other_contracts_report(root, slug),
        other_contracts_title=_other_contracts_title(root, slug),
        predicted_increase_problem=predicted_increase.PROBLEM_MESSAGES.get(
            request.args.get("predicted_increase")
        ),
        lbm_files=lbm_files,
        lbm_count=sum(len(file["items"]) for file in lbm_files),
        lbm_grouped=lbm.grouped,
        lbm_problem=LBM_PROBLEM_MESSAGES.get(request.args.get("lbm")),
        has_dgp=storage.dgp_path(root, slug).exists(),
        has_tz=storage.tz_path(root, slug).exists(),
        dgp_problem=passport_module.DGP_PROBLEM_MESSAGES.get(request.args.get("dgp")),
        tz_problem=passport_module.TZ_PROBLEM_MESSAGES.get(request.args.get("tz")),
        estimate_problem=estimate.PROBLEM_MESSAGES.get(request.args.get("estimate")),
        contract_fields=passport_module.CONTRACT_FIELDS,
        contract_field_labels=passport_module.CONTRACT_FIELD_LABELS,
        contract_auto_fields=data.get("contract_auto_fields", []),
        vat_unreadable=(
            str(data.get("vat") or "").strip() != ""
            and passport_module.parse_vat_rate(data.get("vat")) is None
        ),
        contract_sources=data.get("contract_sources") or {},
        contract_review=data.get("contract_review") or {},
        contract_notes=data.get("contract_notes") or [],
        contract_method_labels=passport_module.METHOD_LABELS,
        contract_review_note=passport_module.CONTRACT_REVIEW_NOTE,
        contract_review_items=passport_module.contract_review_items,
        # Looked up in a fixed table, so an arbitrary ?problem=... value
        # renders nothing rather than reaching the page.
        contract_problem=passport_module.CONTRACT_PROBLEM_MESSAGES.get(
            request.args.get("problem")
        ),
    )


def _pdf_download_headers(project_name):
    """``Content-Disposition`` for the справка PDF, named after the object
    instead of a bare "spravka_obekta.pdf" for every project.

    Not the slug itself: it can contain characters a plain ``filename=``
    can't carry (Cyrillic, in particular). So this sends both forms — an
    ASCII-only ``filename`` a client with no RFC 5987 support falls back
    to, and the real (possibly Cyrillic) name as ``filename*``, which every
    modern browser prefers.
    """
    base = "spravka_obekta"
    try:
        safe_name = storage.slugify(project_name) if project_name else ""
    except ValueError:
        safe_name = ""
    ascii_name = safe_name.encode("ascii", "ignore").decode("ascii").strip("_")
    ascii_filename = f"{base}_{ascii_name}.pdf" if ascii_name else f"{base}.pdf"
    full_filename = f"{base}_{safe_name}.pdf" if safe_name else f"{base}.pdf"
    return {
        "Content-Disposition": (
            f'attachment; filename="{ascii_filename}"; '
            f"filename*=UTF-8''{quote(full_filename)}"
        ),
    }


@bp.route("/projects/<slug>/pdf", methods=["GET"])
def project_pdf(slug):
    """Справка по объекту одним файлом — то же, что и на странице, кроме
    самой сметы: она нужна отдельно, а тысячи её строк только раздули бы
    файл.
    """
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    path = storage.passport_path(root, slug)
    if not path.exists():
        abort(404)
    data = passport_module.load_passport(path)
    has_estimate = excel_report.estimate_file_is_current(root, slug)
    concrete_volume = _concrete_volume(root, slug, data)
    concrete_coefficient = passport_module.concrete_coefficient(data, concrete_volume)
    facade_area = _facade_area(root, slug, data)
    facade_coefficient = passport_module.facade_coefficient(data, facade_area)
    pdf_bytes = pdf_export.build_project_pdf(
        data,
        passport_module.PASSPORT_FIELDS, passport_module.FIELD_LABELS,
        numeric_fields=passport_module.NUMERIC_FIELDS,
        format_number=passport_module.format_number,
        price_per_sqm=passport_module.price_per_sqm,
        has_contract_terms=storage.contract_terms_path(root, slug).exists(),
        contract_fields=passport_module.CONTRACT_FIELDS,
        contract_field_labels=passport_module.CONTRACT_FIELD_LABELS,
        cover_path=storage.cover_path(root, slug),
        has_estimate=has_estimate,
        concrete_volume=concrete_volume,
        concrete_coefficient=concrete_coefficient,
        facade_area=facade_area,
        facade_coefficient=facade_coefficient,
        cost_increase_report=_cost_increase_report(root, slug),
        format_percent=cost_increase.format_percent,
        format_delta=cost_increase.format_delta,
    )
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers=_pdf_download_headers(data.get("project_name")),
    )


@bp.route("/projects/<slug>/cover", methods=["GET"])
def project_cover(slug):
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    path = storage.cover_path(root, slug)
    if not path:
        abort(404)
    return send_file(path)


@bp.route("/projects/<slug>/cover", methods=["POST"])
def upload_project_cover(slug):
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)

    cover_file = request.files.get("cover_file")
    if not cover_file or not cover_file.filename or _cover_problem(cover_file):
        abort(400)

    storage.save_cover(root, slug, cover_file, Path(cover_file.filename).suffix.lower())
    _log_project_file(root, slug, "Обложка", cover_file)
    return redirect(url_for("main.project_page", slug=slug))


@bp.route("/projects/<slug>/contract-terms", methods=["POST"])
def upload_contract_terms(slug):
    """Заменить протокол условий.

    Файл сначала разбирается во временном месте и только при успехе занимает
    место старого — как и у ДГП со сметой: файл, чья подпись PDF настоящая,
    но содержимое повреждено, не должен стирать протокол, который уже
    успешно читался.
    """
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)

    pdf_file = request.files.get("contract_terms_file")
    if not pdf_file or not pdf_file.filename.lower().endswith(ALLOWED_CONTRACT_TERMS_EXTENSION):
        abort(400)
    if not upload_guard.is_pdf(pdf_file):
        abort(400)

    pdf_file.seek(0, 2)
    size = pdf_file.tell()
    pdf_file.seek(0)
    if size > MAX_CONTRACT_TERMS_SIZE:
        abort(400)

    dest = storage.contract_terms_path(root, slug)
    tmp = dest.with_name(dest.name + ".upload")
    pdf_file.save(tmp)

    expected_version = _expected_version()
    path = storage.passport_path(root, slug)
    data = passport_module.load_passport(path)
    started = time.monotonic()
    try:
        extracted, filled, problem = passport_module.build_contract_terms(
            tmp, year_signed=data.get("year_signed"), project_name=data.get("project_name"),
        )
    except passport_module.RecognitionBusy:
        current_app.logger.warning("Замена протокола отклонена: сервер занят распознаванием")
        _log_recognition(
            root, slug, data.get("project_name"), tmp, "replace", {},
            passport_module.CONTRACT_PROBLEM_BUSY, started,
        )
        tmp.unlink(missing_ok=True)
        return redirect(url_for(
            "main.project_page", slug=slug,
            problem=passport_module.CONTRACT_PROBLEM_BUSY,
        ))
    except pdf_reader.PdfReadError as e:
        current_app.logger.warning("Протокол отклонён: %s", e)
        tmp.unlink(missing_ok=True)
        return redirect(url_for(
            "main.project_page", slug=slug,
            problem=passport_module.CONTRACT_PROBLEM_UNREADABLE,
        ))

    _log_recognition(
        root, slug, data.get("project_name"), tmp, "replace", extracted, problem, started,
    )
    storage.replace_file(tmp, dest)
    data.update(extracted)
    data["contract_auto_fields"] = filled
    passport_module.save_passport_checked(data, path, expected_version)
    # A problem code travels back as a query parameter rather than a flash
    # message: flashing would need a SECRET_KEY, which this app doesn't set.
    _log_project_file(root, slug, "Протокол условий договора", pdf_file)
    return redirect(url_for("main.project_page", slug=slug, problem=problem))


@bp.route("/projects/<slug>/cost-increase", methods=["POST"])
def upload_cost_increase(slug):
    """Загрузить или заменить файл удорожания.

    Файл сначала читается и только потом сохраняется. Иначе неудачная замена —
    не тот файл, испорченный файл — стирала бы прежний, рабочий, и человек
    оставался бы вообще без удорожания вместо того, чтобы просто повторить
    загрузку.
    """
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)

    xlsx_file = request.files.get("cost_increase_file")
    if not xlsx_file or not xlsx_file.filename:
        abort(400)

    def refuse(code):
        return redirect(url_for("main.project_page", slug=slug, increase=code))

    if not xlsx_file.filename.lower().endswith(ALLOWED_ESTIMATE_EXTENSION):
        return refuse("format")

    data = xlsx_file.read()
    if len(data) > MAX_COST_INCREASE_SIZE:
        return refuse("too_big")
    if not upload_guard.is_office_zip(io.BytesIO(data)):
        return refuse("format")
    try:
        lines = cost_increase.read_lines(io.BytesIO(data))
    except cost_increase.CostIncreaseError as e:
        current_app.logger.warning("Файл удорожания отклонён: %s", e)
        return refuse("unreadable")

    # Удорожание считается здесь же, при загрузке, и попадает в журнал: если
    # цифра на странице потом вызовет вопросы, будет видно, что программа
    # получила из этого файла в момент загрузки.
    report = cost_increase.build_report(lines, _estimate_totals(root, slug))
    current_app.logger.info(
        "Проект «%s»: удорожание %.2f руб. от %s",
        slug, report.total.delta,
        "сметы" if report.from_estimate else "столбца «было»",
    )

    dest = storage.cost_increase_path(root, slug)
    dest.write_bytes(data)
    # (path, mtime, size) само по себе могло бы в редком случае совпасть с
    # только что заменённым файлом — сброс кэша убирает эту случайность.
    workbook_cache.invalidate(dest)
    _log_project_file(root, slug, "Удорожание", xlsx_file)
    return redirect(url_for("main.project_page", slug=slug))


@bp.route("/projects/<slug>/predicted-increase", methods=["POST"])
def upload_predicted_increase(slug):
    """Загрузить или заменить файл прогнозируемого удорожания.

    Тот же порядок, что и у файла удорожания: файл сначала читается и
    только потом сохраняется, чтобы неудачная замена не стирала прежний,
    рабочий файл.
    """
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)

    xlsx_file = request.files.get("predicted_increase_file")
    if not xlsx_file or not xlsx_file.filename:
        abort(400)

    def refuse(code):
        return redirect(url_for("main.project_page", slug=slug, predicted_increase=code))

    if not xlsx_file.filename.lower().endswith(ALLOWED_ESTIMATE_EXTENSION):
        return refuse("format")

    data = xlsx_file.read()
    if len(data) > MAX_COST_INCREASE_SIZE:
        return refuse("too_big")
    if not upload_guard.is_office_zip(io.BytesIO(data)):
        return refuse("format")
    try:
        lines = predicted_increase.read_lines(io.BytesIO(data))
    except predicted_increase.PredictedIncreaseError as e:
        current_app.logger.warning("Файл прогнозируемого удорожания отклонён: %s", e)
        return refuse("unreadable")

    report = predicted_increase.build_report(lines)
    current_app.logger.info(
        "Проект «%s»: прогнозируемое удорожание %.2f руб.", slug, report.total.amount,
    )

    dest = storage.predicted_increase_path(root, slug)
    dest.write_bytes(data)
    workbook_cache.invalidate(dest)
    _log_project_file(root, slug, "Прогнозируемое удорожание", xlsx_file)
    return redirect(url_for("main.project_page", slug=slug))


LBM_PROBLEM_MESSAGES = {
    "format": "Файл ЛБМ должен быть в формате .xlsx",
    "too_big": "Файл ЛБМ слишком большой — до 15 МБ",
    "unreadable": (
        "Не удалось прочитать файл ЛБМ — нужен лист с колонками «Наименование», "
        "«Цена материала» и «Ед. изм.». Прежние файлы оставлены на месте."
    ),
    "not_deleted": "Файл ЛБМ не удалось удалить — попробуйте ещё раз чуть позже.",
}


@bp.route("/projects/<slug>/lbm", methods=["POST"])
def upload_lbm(slug):
    """Загрузить файлы ЛБМ — один или несколько сразу (у объекта их бывает
    два: «1.» и «2.»). Файл с тем же именем заменяется. Каждый файл сначала
    читается и сохраняется, только если прочитался."""
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    uploads = [f for f in request.files.getlist("lbm_files") if f and f.filename]
    if not uploads:
        abort(400)

    def refuse(code):
        return redirect(url_for("main.project_page", slug=slug, lbm=code, _anchor="lbm"))

    checked = []
    for upload in uploads:
        if not upload.filename.lower().endswith(ALLOWED_ESTIMATE_EXTENSION):
            return refuse("format")
        data = upload.read()
        if len(data) > MAX_COST_INCREASE_SIZE:
            return refuse("too_big")
        if not upload_guard.is_office_zip(io.BytesIO(data)):
            return refuse("format")
        try:
            lbm.read(data, upload.filename)
        except lbm.LbmError as e:
            current_app.logger.warning("Файл ЛБМ отклонён: %s", e)
            return refuse("unreadable")
        checked.append((upload, data))
    for upload, data in checked:
        lbm.save(root, slug, upload.filename, data)
        _log_project_file(root, slug, "ЛБМ", upload)
    return redirect(url_for("main.project_page", slug=slug, _anchor="lbm"))


@bp.route("/projects/<slug>/lbm/delete", methods=["POST"])
def delete_lbm(slug):
    """Удалить один файл ЛБМ проекта."""
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    name = request.form.get("name") or ""
    if not name:
        abort(400)
    if not lbm.delete(root, slug, name):
        return redirect(url_for("main.project_page", slug=slug, lbm="not_deleted", _anchor="lbm"))
    return redirect(url_for("main.project_page", slug=slug, _anchor="lbm"))


@bp.route("/projects/<slug>/dgp", methods=["POST"])
def upload_dgp(slug):
    """Добавить или заменить ДГП и пересобрать паспорт заново — из нового
    ДГП и ТЗ, если оно у проекта есть, тем же способом, что при создании.

    Новый файл сначала разбирается во временном месте и только при успехе
    занимает место старого — как и у файла удорожания: неудачная попытка
    (не тот файл, испорченный файл) не должна оставлять проект без
    рабочего ДГП. Перезапись полная: как и у протокола, новый файл
    считается верным целиком, а не сверяется построчно со старыми
    значениями — включая те, что были поправлены вручную.
    """
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)

    dgp_file = request.files.get("dgp_file")
    if not dgp_file or not dgp_file.filename:
        abort(400)

    def refuse(code):
        return redirect(url_for("main.project_page", slug=slug, dgp=code))

    if not dgp_file.filename.lower().endswith(ALLOWED_EXTENSION):
        return refuse("format")
    if not upload_guard.is_office_zip(dgp_file):
        return refuse("format")

    # Missing rather than aborting: a project created without a ТЗ is meant
    # to be completed one document at a time, and the passport still rebuilds
    # fine off the ДГП alone — the fields only ТЗ supplies just stay unset.
    tz = storage.tz_path(root, slug)
    tz_path = tz if tz.exists() else None

    expected_version = _expected_version()
    path = storage.passport_path(root, slug)
    data = passport_module.load_passport(path)

    dest = storage.dgp_path(root, slug)
    # Расширение настоящее — не .tmp: пока это только ДГП не заметит разницы
    # (zipfile её не проверяет), но смета ниже читается openpyxl, а он
    # отказывается открывать файл не по расширению, даже если содержимое
    # ровно то же самое.
    tmp = dest.with_stem(dest.stem + "_upload")
    dgp_file.save(tmp)
    try:
        fresh = passport_module.build_passport(data.get("project_name") or slug, tmp, tz_path)
    except DocxReadError as e:
        current_app.logger.warning("ДГП отклонён: %s", e)
        tmp.unlink(missing_ok=True)
        return refuse("unreadable")

    storage.replace_file(tmp, dest)
    data.update(fresh)
    passport_module.save_passport_checked(data, path, expected_version)
    _log_project_file(root, slug, "ДГП", dgp_file)
    return redirect(url_for("main.project_page", slug=slug))


@bp.route("/projects/<slug>/tz", methods=["POST"])
def upload_tz(slug):
    """Добавить или заменить ТЗ — тот же приём, что и у ``upload_dgp``, с
    заменёнными местами документами."""
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)

    tz_file = request.files.get("tz_file")
    if not tz_file or not tz_file.filename:
        abort(400)

    def refuse(code):
        return redirect(url_for("main.project_page", slug=slug, tz=code))

    if not tz_file.filename.lower().endswith(ALLOWED_EXTENSION):
        return refuse("format")
    if not upload_guard.is_office_zip(tz_file):
        return refuse("format")

    dgp = storage.dgp_path(root, slug)
    dgp_path = dgp if dgp.exists() else None

    expected_version = _expected_version()
    path = storage.passport_path(root, slug)
    data = passport_module.load_passport(path)

    dest = storage.tz_path(root, slug)
    tmp = dest.with_stem(dest.stem + "_upload")
    tz_file.save(tmp)
    try:
        fresh = passport_module.build_passport(data.get("project_name") or slug, dgp_path, tmp)
    except DocxReadError as e:
        current_app.logger.warning("ТЗ отклонён: %s", e)
        tmp.unlink(missing_ok=True)
        return refuse("unreadable")

    storage.replace_file(tmp, dest)
    data.update(fresh)
    passport_module.save_passport_checked(data, path, expected_version)
    _log_project_file(root, slug, "ТЗ", tz_file)
    return redirect(url_for("main.project_page", slug=slug))


@bp.route("/projects/<slug>/estimate", methods=["POST"])
def upload_estimate(slug):
    """Заменить смету проекта.

    Файл сначала разбирается во временном месте и только при успехе
    занимает место старой сметы — как и у файла удорожания: неудачная
    попытка не должна оставлять проект без рабочей сметы. Само удорожание
    отдельного пересчёта не требует: страница читает смету заново при
    каждой загрузке (``_estimate_totals``), так что новые суммы подхватятся
    сами на следующем же открытии страницы.
    """
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)

    xlsx_file = request.files.get("estimate_file")
    if not xlsx_file or not xlsx_file.filename:
        abort(400)

    def refuse(code):
        return redirect(url_for("main.project_page", slug=slug, estimate=code))

    if not xlsx_file.filename.lower().endswith(ALLOWED_ESTIMATE_EXTENSION):
        return refuse("format")
    if not upload_guard.is_office_zip(xlsx_file):
        return refuse("format")

    dest = storage.estimate_path(root, slug)
    # Расширение настоящее, не .tmp: openpyxl отказывается открывать файл не
    # по расширению, даже когда содержимое — рабочая книга как рабочая книга.
    tmp = dest.with_stem(dest.stem + "_upload")
    xlsx_file.save(tmp)
    try:
        estimate.read_estimate(tmp)
    except estimate.EstimateReadError as e:
        current_app.logger.warning("Смета отклонена: %s", e)
        tmp.unlink(missing_ok=True)
        return refuse("unreadable")

    storage.replace_file(tmp, dest)
    # (path, mtime, size) alone could in principle still match the estimate
    # this just replaced; dropping the cache outright is what actually
    # guarantees the next read reflects the new file, not a coincidence.
    workbook_cache.invalidate(dest)
    _log_project_file(root, slug, "Смета", xlsx_file)
    return redirect(url_for("main.project_page", slug=slug))


@bp.route("/projects/<slug>/contract", methods=["POST"])
def update_contract_terms(slug):
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    path = storage.passport_path(root, slug)
    if not path.exists():
        abort(404)

    expected_version = _expected_version()
    data = passport_module.load_passport(path)
    auto_fields = list(data.get("contract_auto_fields", []))
    sources = dict(data.get("contract_sources") or {})
    review = dict(data.get("contract_review") or {})
    corrected = []
    for field in passport_module.CONTRACT_FIELDS:
        old_value = data.get(field)
        new_value = request.form.get(field, "").strip() or None
        data[field] = new_value
        if new_value != old_value:
            if field in auto_fields:
                corrected.append({
                    "field": field, "found": old_value, "corrected": new_value,
                    "method": sources.get(field),
                    "review": [
                        item["reason"]
                        for item in passport_module.contract_review_items(review, field)
                    ],
                })
            # A value a person typed is theirs: neither "found by Tesseract"
            # nor "non-standard — check it" applies to it any more.
            if field in auto_fields:
                auto_fields.remove(field)
            sources.pop(field, None)
            review.pop(field, None)
    data["contract_auto_fields"] = auto_fields
    data["contract_sources"] = sources
    data["contract_review"] = review
    passport_module.save_passport_checked(data, path, expected_version)
    # Logged only once the edit is saved — a refused stale edit corrects
    # nothing. The log feeds new golden protocols; it stays on this machine.
    if corrected:
        try:
            file_hash = corrections.file_sha256(storage.contract_terms_path(root, slug))
            for item in corrected:
                corrections.record(root, {
                    "project": slug, "project_name": data.get("project_name"),
                    "file_sha256": file_hash, **item,
                })
        except OSError:
            # The edit itself is saved; a log that can't be written is
            # reported, not allowed to turn a successful save into an error.
            current_app.logger.exception("Журнал исправлений не записан")
    return redirect(url_for("main.project_page", slug=slug))


# Все три поля вписываются вручную в одной форме «Расчётных коэффициентов»
# — арматуру считать пока не из чего вовсе, а объём монолита и площадь
# фасада иногда проще поправить самому, чем чинить разбор смет (или смету
# вовсе не загружать ради одной цифры).
MANUAL_COEFFICIENT_FIELDS = (
    passport_module.REBAR_COEFFICIENT_FIELD, passport_module.FACADE_AREA_FIELD,
    passport_module.CONCRETE_VOLUME_FIELD,
)


@bp.route("/projects/<slug>/manual-coefficients", methods=["POST"])
def update_manual_coefficients(slug):
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    path = storage.passport_path(root, slug)
    if not path.exists():
        abort(404)

    expected_version = _expected_version()
    data = passport_module.load_passport(path)
    for field in MANUAL_COEFFICIENT_FIELDS:
        raw_value = request.form.get(field, "").strip()
        value = extractors.parse_number(raw_value) if raw_value else None
        data[field] = _non_negative(value)
    # No login here to record a name against — there's no SSO front-door for
    # this app — but the date at least says how fresh a hand-entered
    # coefficient is, which is worth having: the whole report's
    # plausibility rides on these once they're set. Cleared when every
    # field in the form comes back empty, so a stale date doesn't linger
    # once nothing manual is actually in effect any more.
    data[passport_module.MANUAL_COEFFICIENTS_UPDATED_AT_FIELD] = (
        date.today().isoformat()
        if any(data[field] is not None for field in MANUAL_COEFFICIENT_FIELDS)
        else None
    )
    passport_module.save_passport_checked(data, path, expected_version)
    return redirect(url_for("main.project_page", slug=slug))


# Куда вернуть человека после правки в списке. Значение в форме — название
# страницы из этого короткого списка, а не адрес: подставить в форму чужой
# адрес и увести куда угодно так нельзя.
RETURN_PAGES = {"select": "main.compare_select"}


def _back_to(default="main.index"):
    """На ту страницу, где человек и был, — или на общий список.

    Переименовать и удалить проект можно из двух списков, и выбрасывать со
    страницы выбора на главную только потому, что там правили название, не за
    что.
    """
    return redirect(url_for(RETURN_PAGES.get(request.form.get("back"), default)))


@bp.route("/projects/<slug>/delete", methods=["POST"])
def delete_project(slug):
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        # Nothing to delete means the user already got what they asked for,
        # so send them back where they were. Aborting here put a repeated
        # delete — a double-clicked button, a re-submitted form — on a bare
        # "Not Found" page with no way back.
        return _back_to()
    storage.delete_project(root, slug)
    return _back_to()


@bp.route("/projects/<slug>/rename", methods=["POST"])
def rename_project(slug):
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    new_name = request.form.get("project_name", "").strip()
    if not new_name:
        abort(400)
    expected_version = _expected_version()
    path = storage.passport_path(root, slug)
    data = passport_module.load_passport(path)
    data["project_name"] = new_name
    passport_module.save_passport_checked(data, path, expected_version)
    return _back_to()


@bp.route("/projects/<slug>/completed", methods=["POST"])
def toggle_project_completed(slug):
    """Flips the flag on whatever is on disk right now — not on the version
    the page happened to be rendered with, unlike every other passport edit.

    Every other edit here goes through ``save_passport_checked`` with the
    *page's own* version so a save built from stale form data can't clobber
    a newer one — that protection matters when the save carries unsaved
    typed-in field values. This toggle carries none: it only flips one
    boolean read fresh from disk, so there's nothing stale to protect
    against, and requiring the page's version bought nothing but a
    confusing silent refusal — a double-click, a second open tab, or simply
    someone else's unrelated edit landing in between would make this button
    quietly do nothing instead of the one thing it's for.
    """
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    path = storage.passport_path(root, slug)
    data = passport_module.load_passport(path)
    data[passport_module.COMPLETED_FIELD] = not data.get(passport_module.COMPLETED_FIELD)
    passport_module.save_passport_checked(data, path, expected_version=data["version"])
    return redirect(url_for("main.project_page", slug=slug))


def _non_negative(value):
    """The value, or None if it's negative — an area, a volume, or a price
    can't be, and a negative one downstream turns a ₽/м² figure negative or
    flips a comparison's sign rather than raising anything a person would
    notice. Treated the same as unreadable input: the field goes back to
    empty rather than keeping a number that can't be true."""
    return value if value is None or value >= 0 else None


def _expected_version():
    """The passport version the submitted form was rendered with —
    save_passport_checked compares this against what's on disk now, so a
    save built from a page that was already stale by the time it was
    submitted is refused rather than silently overwriting a newer save.
    Missing or unparseable defaults to 0: the version a passport never
    saved through save_passport_checked before is backfilled to, so a
    form genuinely missing the field only succeeds against an
    untouched passport rather than clobbering one that has moved on."""
    try:
        return int(request.form.get("version", 0))
    except (TypeError, ValueError):
        return 0


@bp.route("/projects/<slug>", methods=["POST"])
def update_project(slug):
    root = _projects_root()
    if slug not in storage.list_project_slugs(root):
        abort(404)
    path = storage.passport_path(root, slug)
    if not path.exists():
        abort(404)
    expected_version = _expected_version()
    data = passport_module.load_passport(path)
    ocr_fields = list(data.get("ocr_fields", []))
    ai_fields = list(data.get("ai_fields", []))
    for field in passport_module.PASSPORT_FIELDS:
        if field == "project_name":
            continue
        old_value = data.get(field)
        raw_value = request.form.get(field, "").strip()
        if not raw_value:
            new_value = None
        elif field in passport_module.NUMERIC_FIELDS:
            new_value = _non_negative(extractors.parse_number(raw_value))
        else:
            new_value = raw_value
        data[field] = new_value
        if new_value != old_value and field in ocr_fields:
            ocr_fields.remove(field)
        if new_value != old_value and field in ai_fields:
            ai_fields.remove(field)
    data["ocr_fields"] = ocr_fields
    data["ai_fields"] = ai_fields
    # A rate the program filled in from the signing year follows the year
    # the person just saved; a rate from a document or a person stays put.
    passport_module.refresh_rule_vat(data)
    passport_module.save_passport_checked(data, path, expected_version)
    return redirect(url_for("main.project_page", slug=slug))


@bp.errorhandler(passport_module.PassportReadError)
def _passport_read_error(exc):
    """One outcome for a corrupted passport.json, wherever it's hit.

    Before this, whether a broken passport 500'd or quietly showed an empty
    project depended on which of routes.py's ten load_passport call sites
    happened to run — project_page and friends never caught it at all,
    _safe_passport swallowed it into {} for the dashboard and sidebar only.
    Routing every uncaught PassportReadError here instead gives the same
    diagnosable page everywhere: what's broken, and a way to delete the
    project (which only needs the slug to exist on disk, not its passport
    to parse) rather than being stuck with it forever.
    """
    slug = request.view_args.get("slug") if request.view_args else None
    current_app.logger.error("Паспорт проекта «%s» повреждён: %s", slug or "?", exc)
    return render_template("passport_broken.html", slug=slug), 500


@bp.errorhandler(passport_module.PassportConflictError)
def _passport_conflict_error(exc):
    """One outcome for two edits landing on the same passport at once.

    Every route that loads the passport, changes a field and saves it back
    goes through save_passport_checked, which raises this instead of
    silently overwriting a version newer than the one the edit started
    from. Routed here rather than caught in each of those six routes
    individually — the same reasoning as the read-error handler above.
    """
    slug = request.view_args.get("slug") if request.view_args else None
    current_app.logger.warning("Конфликт правки паспорта «%s»: %s", slug or "?", exc)
    if not slug:
        return redirect(url_for("main.index"))
    return redirect(url_for("main.project_page", slug=slug, conflict=1))
