import io
import json
import re

from openpyxl import Workbook

from app import create_app
from tests.helpers import build_docx_bytes, document_xml


def _dgp_bytes():
    return build_docx_bytes(document_xml(paragraphs=[
        "Общество с ограниченной ответственностью «Ромашка» (ООО «Ромашка»), "
        "именуемое в дальнейшем «Генподрядчик», с третьей стороны,"
    ]))


def _tz_bytes():
    return build_docx_bytes(document_xml(tables=[[["1", "Площадь подземной части", "м2", "1 000"]]]))


def _smeta_bytes():
    wb = Workbook()
    wb.active.append(["Раздел", "Сумма"])
    wb.active.append(["Фундамент", 1000])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _valid_zip_with_wrong_contents():
    """A real, well-formed zip archive — passes the upload's own "is this
    even the right shape of file" check — that isn't a real .docx or .xlsx
    once something actually tries to read it as one. For exercising the
    "file opened fine but couldn't be understood" path specifically, as
    opposed to "this isn't the claimed format at all".
    """
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("not_an_office_document.txt", "just some text")
    return buf.getvalue()


def test_index_page_loads_when_empty(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.get("/")
    assert resp.status_code == 200


def test_new_project_form_loads(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.get("/projects/new")
    assert resp.status_code == 200


def test_the_top_bar_does_not_duplicate_the_sidebar_link(tmp_path):
    # Заводить проект — одна ссылка, в левом меню. Кнопка посреди верхней
    # панели повторяла её и больше ничего не делала.
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Тест")
    storage.passport_path(tmp_path, slug).write_text("{}", encoding="utf-8")

    for path in ("/", "/compare/select", f"/projects/{slug}"):
        body = client.get(path).get_data(as_text=True)
        assert "+ Создать проект" not in body, path
        assert "Добавить проект" in body, path


def test_every_page_offers_the_theme_toggle(tmp_path):
    # The toggle lives in the shared layout, so a page that renders its own
    # header block must not end up without it.
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Тест")
    storage.passport_path(tmp_path, slug).write_text("{}", encoding="utf-8")

    for path in ("/", "/projects/new", "/compare/select", f"/projects/{slug}"):
        body = client.get(path).get_data(as_text=True)
        assert 'id="theme-toggle"' in body, path


def test_native_dropdowns_follow_the_theme(tmp_path):
    # The popup of a <select> is drawn by the browser, not by this
    # stylesheet. With no colour scheme declared it opens on white while its
    # options inherit the field's near-white text, which left the list of
    # building classes unreadable in the dark theme.
    app = create_app(tmp_path)
    client = app.test_client()

    css = client.get("/static/style.css").get_data(as_text=True)

    assert "color-scheme: dark" in css
    assert "color-scheme: light" in css
    assert "select option" in css


def test_the_header_height_is_one_value_used_once(tmp_path):
    # Высота панели не должна зависеть от того, сколько на странице кнопок:
    # min-height или auto поднимали её от содержимого, и полоса гуляла от
    # страницы к странице. Кнопки в панели больше не выравниваются абсолютом —
    # иначе они снова перестанут задавать её высоту и наедут на края.
    app = create_app(tmp_path)
    client = app.test_client()

    css = client.get("/static/style.css").get_data(as_text=True)
    topbar = css.split(".topbar {", 1)[1].split("}", 1)[0]
    actions = css.split(".topbar-actions {", 1)[1].split("}", 1)[0]

    assert "--header-height: 64px" in css
    assert "height: var(--header-height)" in topbar
    assert "min-height" not in topbar
    assert "position: absolute" not in actions
    assert "gap: 12px" in actions


def test_theme_choice_is_applied_before_the_page_paints(tmp_path):
    # The saved theme has to be read in <head>: doing it lower down makes a
    # light-theme user watch the dark theme flash on every single load.
    app = create_app(tmp_path)
    client = app.test_client()

    body = client.get("/").get_data(as_text=True)
    head = body.split("</head>")[0]

    assert "localStorage.getItem('theme')" in head


def test_create_project_rejects_missing_name(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 400


def test_create_project_rejects_non_docx(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Тест",
        "dgp_file": (io.BytesIO(b"not docx"), "dgp.txt"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 400


def test_create_project_rejects_corrupted_docx(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Тест",
        "dgp_file": (io.BytesIO(b"this has a .docx name but is not a real zip"), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 400


def test_create_project_works_without_dgp_or_tz(tmp_path):
    # Neither document is required: a project can start as just a name, with
    # everything else filled in by hand or added later from its own page.
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Без документов",
    }, content_type="multipart/form-data")
    assert resp.status_code == 302

    body = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Загрузить ДГП" in body
    assert "Загрузить ТЗ" in body


def test_create_project_with_only_a_dgp_extracts_what_it_can(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Только ДГП",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 302

    body = client.get(resp.headers["Location"]).get_data(as_text=True)
    # ДГП's own field (general contractor) comes through; ТЗ's fields do not
    # since there is no ТЗ, and the page offers to add one.
    assert "ООО «Ромашка»" in body
    assert "Загрузить ТЗ" in body


def test_create_project_then_view_passport(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Тестовый проект",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 302

    page = client.get(resp.headers["Location"])
    assert page.status_code == 200
    assert "ООО «Ромашка»".encode("utf-8") in page.data


def test_index_lists_created_project(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    client.post("/projects", data={
        "project_name": "Видимый проект",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    resp = client.get("/")
    # Именно название, а не имя папки: в списке стоит то, как проект назвали.
    assert "Видимый проект".encode("utf-8") in resp.data


def test_update_project_saves_manual_field(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    create_resp = client.post("/projects", data={
        "project_name": "Правка",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    project_url = create_resp.headers["Location"]
    slug = "Правка"

    update_resp = client.post(project_url, data={
        "year_signed": "2025",
        "building_class": "Бизнес",
        "general_contractor": "ООО «Ромашка»",
        "underground_area_sqm": "1000",
        "aboveground_area_sqm": "2000",
        "total_area_sqm": "3000",
    })
    assert update_resp.status_code == 302

    from app import passport, storage
    saved = passport.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["building_class"] == "Бизнес"
    assert saved["aboveground_area_sqm"] == 2000.0


def test_a_second_edit_from_a_stale_version_is_refused(tmp_path):
    # Two tabs open on the same project, both loaded at version 0: the
    # first save wins and moves it to version 1, and the second — still
    # holding version 0 in the form it submits — must be refused rather
    # than silently overwrite it with nothing to show it ever happened.
    from app import passport, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "СПравкой")

    first = client.post(f"/projects/{slug}", data={
        "version": "0", "general_contractor": "Первая правка",
    })
    assert first.status_code == 302
    assert "conflict" not in first.headers["Location"]

    second = client.post(f"/projects/{slug}", data={
        "version": "0", "general_contractor": "Вторая правка — должна быть отклонена",
    })
    assert second.status_code == 302
    assert "conflict=1" in second.headers["Location"]

    saved = passport.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["general_contractor"] == "Первая правка"

    body = client.get(second.headers["Location"]).get_data(as_text=True)
    assert "Кто-то другой уже изменил" in body


def test_the_page_carries_the_current_version_forward_after_a_save(tmp_path):
    # Proves the template wiring, not just save_passport_checked itself: a
    # real edit-reload-edit sequence through the actual rendered form must
    # keep succeeding, not just the first one.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "СВерсией")

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert 'name="version" value="0"' in body

    client.post(f"/projects/{slug}", data={"version": "0", "general_contractor": "А"})

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert 'name="version" value="1"' in body

    second = client.post(f"/projects/{slug}", data={"version": "1", "general_contractor": "Б"})
    assert "conflict" not in second.headers["Location"]


def test_a_stale_manual_coefficients_edit_is_also_refused(tmp_path):
    # Same protection on a different form — the version check lives in
    # save_passport_checked, shared by every route that edits the passport.
    from app import passport, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "СКоэффициентами")

    client.post(f"/projects/{slug}", data={"version": "0", "general_contractor": "Кто-то"})

    resp = client.post(f"/projects/{slug}/manual-coefficients", data={
        "version": "0", "rebar_coefficient_avg": "0.15",
        "facade_area_manual": "", "concrete_volume_manual": "",
    })

    assert "conflict=1" in resp.headers["Location"]
    saved = passport.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["rebar_coefficient_avg"] is None


def test_update_project_rejects_a_negative_area(tmp_path):
    # A negative area isn't a typo the parser should shrug off — it feeds
    # straight into ₽/м² math downstream, so accepting it either flips a
    # sign somewhere or divides by something that should never be negative.
    app = create_app(tmp_path)
    client = app.test_client()
    create_resp = client.post("/projects", data={
        "project_name": "Минус",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    project_url = create_resp.headers["Location"]
    slug = "Минус"

    client.post(project_url, data={"total_area_sqm": "-500"})

    from app import passport, storage
    saved = passport.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["total_area_sqm"] is None


def test_manual_coefficients_reject_a_negative_volume(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    create_resp = client.post("/projects", data={
        "project_name": "Минус2",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    project_url = create_resp.headers["Location"]
    slug = "Минус2"

    client.post(f"{project_url}/manual-coefficients", data={
        "concrete_volume_manual": "-100",
    })

    from app import passport, storage
    saved = passport.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["concrete_volume_manual"] is None


def _root_with_passport_above(tmp_path):
    """Projects root with a real passport.json planted one level above it.

    Without the slug whitelist guard, the slug ".." would resolve to that
    planted file, so the route would answer 200 instead of 404.
    """
    root = tmp_path / "projects"
    root.mkdir()
    (tmp_path / "passport.json").write_text(
        '{"project_name": "Похищенный"}', encoding="utf-8"
    )
    return root


def test_path_traversal_blocked_on_get(tmp_path):
    root = _root_with_passport_above(tmp_path)
    assert (root / ".." / "passport.json").exists(), "test setup must be a real repro"

    client = create_app(root).test_client()
    resp = client.get("/projects/..")
    assert resp.status_code == 404


def test_path_traversal_blocked_on_post(tmp_path):
    root = _root_with_passport_above(tmp_path)
    assert (root / ".." / "passport.json").exists(), "test setup must be a real repro"

    client = create_app(root).test_client()
    resp = client.post("/projects/..", data={"building_class": "Бизнес"})
    assert resp.status_code == 404
    # The planted passport must be untouched.
    assert "Похищенный" in (tmp_path / "passport.json").read_text(encoding="utf-8")


def test_create_project_with_name_that_slugifies_to_empty(tmp_path):
    """A name made only of stripped characters is a 400, not a 500."""
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": '???',
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 400

    from app import storage
    assert storage.list_project_slugs(tmp_path) == []


def test_create_project_with_hash_in_name_redirect_is_followable(tmp_path):
    """A '#' in the project name must not truncate the redirect target."""
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Дом #5 100%",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 302

    page = client.get(resp.headers["Location"])
    assert page.status_code == 200


def test_docx_error_message_hides_server_paths(tmp_path):
    """The user-facing error must not leak absolute filesystem paths."""
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Тест",
        "dgp_file": (io.BytesIO(b"this has a .docx name but is not a real zip"), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 400
    body = resp.data.decode("utf-8")
    assert "dgp.docx" not in body
    assert str(tmp_path) not in body


def test_no_orphan_on_corrupted_docx(tmp_path):
    """Verify that a failed project creation doesn't leave an orphaned directory."""
    app = create_app(tmp_path)
    client = app.test_client()
    project_name = "Проверка"

    client.post("/projects", data={
        "project_name": project_name,
        "dgp_file": (io.BytesIO(b"this has a .docx name but is not a real zip"), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")

    from app import storage
    slugs = storage.list_project_slugs(tmp_path)
    assert len(slugs) == 0, "Expected no projects after failed upload"


def test_delete_project_removes_it_and_redirects_to_index(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Тест")
    storage.passport_path(tmp_path, slug).write_text("{}", encoding="utf-8")

    resp = client.post(f"/projects/{slug}/delete", follow_redirects=True)

    assert resp.status_code == 200
    assert slug not in storage.list_project_slugs(tmp_path)
    assert not (tmp_path / slug).exists()


def test_delete_project_unknown_slug_redirects_instead_of_404(tmp_path):
    # Deleting what isn't there already got the user what they wanted, so it
    # sends them back to the dashboard. A double-click on the delete button
    # used to land the second POST on a bare "Not Found" page with no way back.
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects/does-not-exist/delete")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/")


def test_dashboard_sweeps_up_a_delete_that_could_not_finish(tmp_path):
    # Whatever the user deletes has to end up actually deleted, even when a
    # file was in use at the time and the removal had to be left for later.
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Недоудалённый")
    storage.estimate_path(tmp_path, slug).write_bytes(b"PK\x03\x04")
    (tmp_path / slug / storage.DELETED_MARKER).write_bytes(b"")

    resp = client.get("/")

    assert resp.status_code == 200
    assert not (tmp_path / slug).exists()


def test_rename_project_updates_name_and_redirects_to_index(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Старое имя")
    passport_module.save_passport(
        {"project_name": "Старое имя"}, storage.passport_path(tmp_path, slug),
    )

    resp = client.post(f"/projects/{slug}/rename", data={"project_name": "Новое имя"}, follow_redirects=True)

    assert resp.status_code == 200
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["project_name"] == "Новое имя"


def test_toggle_project_completed_flips_the_flag_and_redirects_back(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    resp = client.post(f"/projects/{slug}/completed", follow_redirects=True)
    assert resp.status_code == 200
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["completed"] is True

    client.post(f"/projects/{slug}/completed")
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["completed"] is False


def test_toggle_project_completed_ignores_a_stale_version_in_the_form(tmp_path):
    # Unlike every other passport edit, this toggle must never be refused
    # for a version mismatch: it flips whatever is on disk right now, not
    # something built from the page's own (possibly stale) form data — a
    # double-click, a second open tab, or someone else's unrelated edit
    # landing in between shouldn't make the button silently do nothing.
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    # Move the on-disk version ahead of what a freshly rendered page would
    # have submitted, simulating an edit that landed in between.
    client.post(f"/projects/{slug}/rename", data={"project_name": "Переименован"})

    resp = client.post(f"/projects/{slug}/completed", data={"version": "0"}, follow_redirects=True)
    assert resp.status_code == 200
    assert "conflict=1" not in resp.request.path
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["completed"] is True


def test_a_stale_rename_is_refused_too(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Старое имя")
    passport_module.save_passport(
        {"project_name": "Старое имя"}, storage.passport_path(tmp_path, slug),
    )
    client.post(f"/projects/{slug}", data={"version": "0", "general_contractor": "Кто-то"})

    resp = client.post(f"/projects/{slug}/rename", data={
        "version": "0", "project_name": "Отклонённое имя",
    })

    assert "conflict=1" in resp.headers["Location"]
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["project_name"] == "Старое имя"


def test_rename_project_rejects_empty_name(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Старое имя")
    passport_module.save_passport(
        {"project_name": "Старое имя"}, storage.passport_path(tmp_path, slug),
    )

    resp = client.post(f"/projects/{slug}/rename", data={"project_name": "   "})

    assert resp.status_code == 400
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["project_name"] == "Старое имя"


def test_rename_project_unknown_slug_404s(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects/does-not-exist/rename", data={"project_name": "Новое имя"})
    assert resp.status_code == 404


def test_index_page_shows_project_name_instead_of_slug(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Проспект Мира")
    passport_module.save_passport(
        {"project_name": "Проспект Мира — очень длинное имя"},
        storage.passport_path(tmp_path, slug),
    )

    resp = client.get("/")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Проспект Мира — очень длинное имя" in body


def _bar_chart_data(body, chart_key):
    """The rows/colors payload a compare-page bar chart hands its canvas —
    the values a Chart.js chart draws never land in the response body as
    plain text the way the old CSS bars did, so tests read them back out of
    the JSON data island instead."""
    match = re.search(
        r'<script id="chart-' + re.escape(chart_key) + r'-data" type="application/json">'
        r'(.*?)</script>',
        body, re.DOTALL,
    )
    assert match is not None, f"no chart data island for {chart_key!r}"
    return json.loads(match.group(1))


def _make_project_with_passport(root, name, **fields):
    from app import storage, passport as passport_module

    slug = storage.create_project(root, name)
    data = {
        "project_name": name, "year_signed": None, "building_class": None,
        "general_contractor": None, "underground_area_sqm": None,
        "aboveground_area_sqm": None, "total_area_sqm": None, "ocr_fields": [],
    }
    data.update(fields)
    passport_module.save_passport(data, storage.passport_path(root, slug))
    return slug


def test_correcting_the_year_moves_a_vat_rate_guessed_from_it(tmp_path):
    # Протокол загрузили при годе 2025 — программа проставила 20% по году.
    # Год исправили на 2026: на странице должно стать 22%, как в расчётах.
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(
        tmp_path, "СменаГода", year_signed="2025", vat="20%",
        contract_auto_fields=["vat"],
        contract_sources={"vat": passport_module.METHOD_RULE},
    )

    client.post(f"/projects/{slug}", data={"version": "0", "year_signed": "2026"})

    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["vat"] == "22%"
    assert saved["contract_sources"]["vat"] == passport_module.METHOD_RULE


def test_correcting_the_year_leaves_a_vat_rate_a_person_typed(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "РучнаяСтавка", year_signed="2025", vat="0%")

    client.post(f"/projects/{slug}", data={"version": "0", "year_signed": "2026"})

    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["vat"] == "0%"


def test_clearing_the_year_clears_a_vat_rate_guessed_from_it(tmp_path):
    # Года больше нет — угадывать ставку не из чего, и поле должно читаться
    # как «ставка неизвестна», а не как ставка, которую кто-то указал.
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(
        tmp_path, "БезГода", year_signed="2025", vat="20%",
        contract_auto_fields=["vat"],
        contract_sources={"vat": passport_module.METHOD_RULE},
    )

    client.post(f"/projects/{slug}", data={"version": "0", "year_signed": ""})

    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["vat"] is None
    assert "vat" not in saved["contract_auto_fields"]
    assert "vat" not in saved["contract_sources"]


def test_an_unreadable_vat_rate_is_pointed_out_on_the_project_page(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Нечитаемо", vat="двадцать")
    readable = _make_project_with_passport(tmp_path, "Читаемо", vat="НДС 20%")

    assert "Ставка не распознана" in client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "Ставка не распознана" not in client.get(
        f"/projects/{readable}").get_data(as_text=True)


def test_compare_projects_shows_selected_projects_side_by_side(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug1 = _make_project_with_passport(tmp_path, "ПроектА", total_area_sqm=1000.0)
    slug2 = _make_project_with_passport(tmp_path, "ПроектБ", total_area_sqm=2000.0)

    resp = client.get(f"/compare?slug={slug1}&slug={slug2}")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "ПроектА" in body
    assert "ПроектБ" in body
    assert "1 000" in body
    assert "2 000" in body


def test_compare_projects_table_shows_price_per_sqm_row(tmp_path):
    from app import passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(
        tmp_path, "ПроектА", contract_price_rub=10067050887.72, total_area_sqm=67413.0,
    )

    resp = client.get(f"/compare?slug={slug}")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Цена за м²" in body
    expected = passport_module.format_number(10067050887.72 / 67413.0)
    assert expected in body


def test_compare_projects_table_shows_dash_for_price_per_sqm_when_area_missing(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА", contract_price_rub=100.0)

    resp = client.get(f"/compare?slug={slug}")

    assert resp.status_code == 200
    assert "Цена за м²" in resp.data.decode("utf-8")


def test_compare_projects_ignores_unknown_slug(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    resp = client.get(f"/compare?slug={slug}&slug=does-not-exist")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "ПроектА" in body
    assert "does-not-exist" not in body


def test_compare_projects_shows_price_charts(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug1 = _make_project_with_passport(
        tmp_path, "ПроектА", contract_price_rub=100.0, year_signed="2024",
        building_class="Бизнес", total_area_sqm=1.0,
    )
    slug2 = _make_project_with_passport(
        tmp_path, "ПроектБ", contract_price_rub=200.0, year_signed="2023",
        building_class="Комфорт", total_area_sqm=1.0,
    )

    resp = client.get(f"/compare?slug={slug1}&slug={slug2}")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Цена работ по году подписания" in body
    assert "Цена работ по классу жилья" in body
    assert "Цена работ по проектам" in body
    assert "Цена за м² по проектам" in body
    by_year_labels = [row["label"] for row in _bar_chart_data(body, "price_by_year")["rows"]]
    by_class_labels = [row["label"] for row in _bar_chart_data(body, "price_by_class")["rows"]]
    assert "ПроектА (2024)" in by_year_labels
    assert "ПроектБ (Комфорт)" in by_class_labels


def test_compare_projects_shows_empty_chart_message_without_data(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    resp = client.get(f"/compare?slug={slug}")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Недостаточно данных" in body


def test_compare_projects_price_charts_share_one_card_with_tabs(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug1 = _make_project_with_passport(
        tmp_path, "ПроектА", contract_price_rub=100.0, year_signed="2024",
        building_class="Бизнес", total_area_sqm=1.0,
    )
    slug2 = _make_project_with_passport(
        tmp_path, "ПроектБ", contract_price_rub=200.0, year_signed="2023",
        building_class="Комфорт", total_area_sqm=1.0,
    )

    body = client.get(f"/compare?slug={slug1}&slug={slug2}").get_data(as_text=True)

    assert 'data-chart-tab="price"' in body
    assert 'data-chart-tab="price_by_year"' in body
    assert 'data-chart-tab="price_by_class"' in body
    # Полное описание переехало в подсказку вкладки, а не пропало совсем.
    assert 'title="Цена работ по году подписания договора"' in body


def test_compare_projects_shows_a_color_legend_for_each_project(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug1 = _make_project_with_passport(tmp_path, "ПроектА")
    slug2 = _make_project_with_passport(tmp_path, "ПроектБ")

    body = client.get(f"/compare?slug={slug1}&slug={slug2}").get_data(as_text=True)

    assert "project-legend" in body
    assert "#059669" in body
    assert "#4f46e5" in body


def test_compare_projects_price_per_sqm_renders_as_a_bar_chart_like_the_rest(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug1 = _make_project_with_passport(
        tmp_path, "ПроектА", contract_price_rub=100.0, total_area_sqm=1.0,
    )
    slug2 = _make_project_with_passport(
        tmp_path, "ПроектБ", contract_price_rub=150.0, total_area_sqm=1.0,
    )

    body = client.get(f"/compare?slug={slug1}&slug={slug2}").get_data(as_text=True)

    assert "kpi-tile" not in body
    assert 'id="chart-price_per_sqm"' in body
    chart_data = _bar_chart_data(body, "price_per_sqm")
    displays = [row["display"] for row in chart_data["rows"]]
    assert "150 ₽" in displays
    assert "100 ₽" in displays
    assert len(chart_data["rows"]) == 2
    assert chart_data["lower_is_better"] is True
    # При ровно 2 проектах charts.js подписывает разницу между ними в %
    # в этот элемент — сам текст (знак, цвет) считается в JS, не сервером.
    assert 'id="chart-price_per_sqm-diff"' in body


def test_compare_projects_chart_data_has_one_row_per_project_for_three_or_more(tmp_path):
    # Один и тот же ранговый вид на любое число проектов — здесь только
    # проверяется, что сервер кладёт ровно одну строку на проект, сам вид
    # (charts.js) от их числа не зависит.
    app = create_app(tmp_path)
    client = app.test_client()
    slugs = [
        _make_project_with_passport(
            tmp_path, f"Проект{i}", contract_price_rub=float(100 + i), total_area_sqm=1.0,
        )
        for i in range(3)
    ]
    query = "&".join(f"slug={slug}" for slug in slugs)

    body = client.get(f"/compare?{query}").get_data(as_text=True)

    chart_data = _bar_chart_data(body, "price_per_sqm")
    assert len(chart_data["rows"]) == 3


def test_compare_page_shows_the_terms_table(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _make_project_with_passport(
        tmp_path, "ПроектА", smr_term="33 (тридцать три месяца)",
        performance_bond_pct="3%",
    )
    b = _make_project_with_passport(tmp_path, "ПроектБ", vat="20%")

    body = client.get(f"/compare?slug={a}&slug={b}").data.decode("utf-8")

    assert "Условия" in body
    assert "Срок СМР" in body
    assert "33 (тридцать три месяца)" in body
    assert "Performance bond, %" in body


def test_compare_page_hides_the_terms_table_without_a_protocol(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _make_project_with_passport(tmp_path, "ПроектА")
    b = _make_project_with_passport(tmp_path, "ПроектБ")

    body = client.get(f"/compare?slug={a}&slug={b}").data.decode("utf-8")

    assert "Срок СМР" not in body


def test_compare_pdf_carries_the_terms_table(tmp_path):
    # PDF повторяет страницу целиком, поэтому «Условия» должны дойти и до него.
    from app import routes

    seen = {}
    original = routes.pdf_export.build_compare_pdf

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return original(*args, **kwargs)

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА", smr_term="33 мес")
    routes.pdf_export.build_compare_pdf = spy
    try:
        resp = client.get(f"/compare/pdf?slug={slug}")
    finally:
        routes.pdf_export.build_compare_pdf = original

    assert resp.status_code == 200
    assert seen["terms"]["rows"][0]["cells"] == ["33 мес"]


def test_concrete_cost_per_m3_returns_plain_floats(tmp_path, monkeypatch):
    # Regression: the ratio used to stay a Decimal (from dividing the
    # Decimal-money cost breakdown by a Decimal-converted volume), and nothing
    # here ever turned it back into a float — it only surfaced once a project
    # actually had this data and the PDF chart code, which does plain float
    # arithmetic on width_pct, hit a real Decimal and raised a TypeError.
    from decimal import Decimal

    from app import routes

    monkeypatch.setattr(routes, "_concrete_volume", lambda root, slug, passport: 100.0)
    monkeypatch.setattr(
        routes, "_concrete_cost_breakdown",
        lambda root, slug: (Decimal("500000"), Decimal("300000")),
    )

    materials, works = routes._concrete_cost_per_m3(tmp_path, ["a"], {"a": {}})

    assert materials == {"a": 5000.0}
    assert works == {"a": 3000.0}
    assert isinstance(materials["a"], float)
    assert isinstance(works["a"], float)


def test_compare_projects_pdf_returns_pdf_file(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug1 = _make_project_with_passport(
        tmp_path, "ПроектА", contract_price_rub=100.0, year_signed="2024", total_area_sqm=1.0,
    )
    slug2 = _make_project_with_passport(
        tmp_path, "ПроектБ", contract_price_rub=200.0, year_signed="2023", total_area_sqm=1.0,
    )

    resp = client.get(f"/compare/pdf?slug={slug1}&slug={slug2}")

    assert resp.status_code == 200
    assert resp.content_type == "application/pdf"
    assert "attachment" in resp.headers["Content-Disposition"]
    assert resp.data[:4] == b"%PDF"


def test_compare_projects_pdf_redirects_to_the_selection_when_none_chosen(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.get("/compare/pdf", follow_redirects=True)

    assert resp.status_code == 200
    assert resp.request.path == "/compare/select"


def test_compare_projects_redirects_to_the_selection_when_none_chosen(tmp_path):
    # Нечего сравнивать — значит, проекты ещё не выбраны, и вести надо туда,
    # где их выбирают, а не на общий список.
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.get("/compare", follow_redirects=True)

    assert resp.status_code == 200
    assert resp.request.path == "/compare/select"


# --- выбор проектов для сравнения живёт на своей странице ---


def test_compare_select_page_lists_projects_with_checkboxes(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    resp = client.get("/compare/select")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "ПроектА" in body
    assert f'name="slug" value="{slug}"' in body


def test_compare_select_page_offers_comparison_and_excel(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "ПроектА")

    body = client.get("/compare/select").data.decode("utf-8")

    assert "Сравнить проекты" in body
    assert 'action="/compare"' in body
    assert "/report/excel" in body


def test_compare_select_page_narrows_the_list_by_filter(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "Старый", year_signed="2024")
    _make_project_with_passport(tmp_path, "Новый", year_signed="2026")

    body = client.get("/compare/select?year=2026").data.decode("utf-8")

    assert "Новый" in body
    assert 'value="Старый"' not in body


def test_compare_select_page_narrows_the_list_by_completed_filter(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "Готовый", completed=True)
    _make_project_with_passport(tmp_path, "Строится", completed=False)

    body = client.get("/compare/select?completed=yes").data.decode("utf-8")

    assert "Готовый" in body
    assert 'value="Строится"' not in body


def test_index_page_leaves_comparison_to_its_own_page(tmp_path):
    # Две задачи — заведение проектов и их сравнение — разведены по разным
    # страницам. Галочки и кнопка сравнения на общем списке означали бы, что
    # разделения не случилось.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    body = client.get("/").data.decode("utf-8")

    assert "ПроектА" in body
    assert "Сравнить проекты" not in body
    assert f'name="slug" value="{slug}"' not in body


def test_sidebar_leads_to_both_adding_and_comparing(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "ПроектА")

    body = client.get("/").data.decode("utf-8")

    assert "Добавить проект" in body
    assert "Сравнить объекты" in body
    assert 'href="/projects/new"' in body
    assert 'href="/compare/select"' in body


def test_sidebar_search_data_covers_class_contractor_and_year(tmp_path):
    # Поле поиска в сайдбаре ищет не только по имени и адресу — по классу,
    # генподрядчику и году подписания тоже, значит эти значения должны быть
    # в data-атрибутах каждого пункта списка, где их видит JS-фильтр.
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(
        tmp_path, "ПроектА",
        building_class="Бизнес", general_contractor="ООО «Ромашка»", year_signed="2024",
    )

    body = client.get("/").data.decode("utf-8")

    assert 'data-class="Бизнес"' in body
    assert 'data-contractor="ООО «Ромашка»"' in body
    assert 'data-year="2024"' in body


def test_sidebar_search_data_covers_completed_status(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "Готовый", completed=True)
    _make_project_with_passport(tmp_path, "Строится", completed=False)

    body = client.get("/").data.decode("utf-8")

    assert 'data-completed="завершен"' in body
    assert 'data-completed=""' in body


def test_compare_select_page_offers_renaming_and_deleting(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    body = client.get("/compare/select").data.decode("utf-8")

    assert "btn-edit" in body
    assert "btn-delete" in body
    assert f"/rename" in body
    assert f"/delete" in body


def test_index_keeps_its_row_actions(tmp_path):
    # Кнопки в строках общего списка — те же самые, и фото правится только там.
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "ПроектА")

    body = client.get("/").data.decode("utf-8")

    assert "btn-edit" in body
    assert "btn-delete" in body
    assert "btn-cover-upload" in body


def test_compare_select_page_has_no_cover_button(tmp_path):
    # На выборе проектов нужны только карандаш и урна. Проверяется сама
    # кнопка, а не имя класса: обработчик фото лежит в общем скрипте обеих
    # страниц и упоминает его безобидно.
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "ПроектА")

    body = client.get("/compare/select").data.decode("utf-8")

    assert "btn-cover-upload" not in body


def test_deleting_from_the_selection_returns_to_the_selection(tmp_path):
    # Удалил проект, выбирая, что с чем сравнить, — и остался там же, а не
    # уехал на общий список.
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    resp = client.post(f"/projects/{slug}/delete", data={"back": "select"})

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/compare/select")
    assert slug not in storage.list_project_slugs(tmp_path)


def test_renaming_from_the_selection_returns_to_the_selection(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    resp = client.post(
        f"/projects/{slug}/rename", data={"project_name": "Новое", "back": "select"},
    )

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/compare/select")


def test_an_unknown_return_page_leads_to_the_project_list(tmp_path):
    # В форму можно подставить что угодно, поэтому «куда вернуться» — это
    # название страницы из короткого списка, а не адрес: увести человека на
    # чужой сайт так нельзя.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")

    resp = client.post(
        f"/projects/{slug}/rename",
        data={"project_name": "Новое", "back": "https://example.com/"},
    )

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/")


def test_project_page_shows_a_long_value_in_full_on_hover(tmp_path):
    # Условия из протокола приходят строкой длиной с абзац, а поле узкое:
    # видно только начало. Окошко с полным текстом и его обработчик страница
    # обязана нести — иначе подсказка тихо исчезнет при правке шаблона.
    long_value = (
        "Срок выполнения работ, мес.: 33 (тридцать три месяца) до момента "
        "получения разрешения на ввод объекта в эксплуатацию"
    )
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА", smr_term=long_value)
    # Паспорт договора показывается и без него (когда поля уже заполнены
    # откуда-то ещё), но именно эта подсказка про badge «Найдено в
    # протоколе» относится только к полям из настоящего протокола.
    storage.contract_terms_path(tmp_path, slug).write_bytes(b"%PDF-fake")

    body = client.get(f"/projects/{slug}").data.decode("utf-8")

    assert 'class="value-hint"' in body
    assert "mouseenter" in body
    assert long_value in body


def test_project_page_shows_contract_fields_filled_without_an_uploaded_protocol(tmp_path):
    # A project imported from the portfolio Excel file can have smr_term
    # (and friends) filled in despite never having had a protocol PDF —
    # the card should offer to view/edit them anyway, not just the upload
    # prompt as if nothing were there.
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Проект из Excel")
    passport_module.save_passport({
        "project_name": "Проект из Excel", "year_signed": None, "building_class": None,
        "general_contractor": None, "underground_area_sqm": None,
        "aboveground_area_sqm": None, "total_area_sqm": None, "ocr_fields": [],
        "smr_term": "29",
    }, storage.passport_path(tmp_path, slug))

    body = client.get(f"/projects/{slug}").data.decode("utf-8")

    assert 'name="smr_term"' in body
    assert 'value="29"' in body
    # The upload control is still there, just as a first upload rather than
    # a replace — the underlying upload/overwrite logic isn't touched.
    assert "Загрузить протокол условий (PDF)" in body
    assert "Заменить файл протокола (PDF)" not in body


def test_project_page_offers_only_the_upload_prompt_with_nothing_filled(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Пустой проект")

    body = client.get(f"/projects/{slug}").data.decode("utf-8")

    assert 'name="smr_term"' not in body
    assert "Загрузить протокол условий (PDF)" in body


def test_project_page_flags_ocr_filled_field(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "ОКР проект")
    passport_module.save_passport({
        "project_name": "ОКР проект",
        "year_signed": None,
        "building_class": None,
        "general_contractor": None,
        "underground_area_sqm": None,
        "aboveground_area_sqm": None,
        "total_area_sqm": 67413.0,
        "ocr_fields": ["total_area_sqm"],
    }, storage.passport_path(tmp_path, slug))

    resp = client.get(f"/projects/{slug}")
    assert resp.status_code == 200
    assert "С картинки".encode("utf-8") in resp.data


def test_project_page_shows_numeric_field_with_thousands_spaces(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Проект с суммой")
    passport_module.save_passport({
        "project_name": "Проект с суммой", "year_signed": None, "building_class": None,
        "general_contractor": None, "contract_price_rub": 10067050887.72,
        "underground_area_sqm": None, "aboveground_area_sqm": None,
        "total_area_sqm": None, "ocr_fields": [],
    }, storage.passport_path(tmp_path, slug))

    resp = client.get(f"/projects/{slug}")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'value="10 067 050 887.72"' in body


def test_project_page_building_class_is_a_dropdown_with_fixed_options(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Проект без класса")
    passport_module.save_passport({
        "project_name": "Проект без класса", "year_signed": None, "building_class": None,
        "general_contractor": None, "contract_price_rub": None,
        "underground_area_sqm": None, "aboveground_area_sqm": None,
        "total_area_sqm": None, "ocr_fields": [],
    }, storage.passport_path(tmp_path, slug))

    resp = client.get(f"/projects/{slug}")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert '<select name="building_class">' in body
    for option in passport_module.BUILDING_CLASS_OPTIONS:
        assert f">{option}<" in body


def test_project_page_building_class_dropdown_preselects_current_value(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Проект с классом")
    passport_module.save_passport({
        "project_name": "Проект с классом", "year_signed": None, "building_class": "Бизнес",
        "general_contractor": None, "contract_price_rub": None,
        "underground_area_sqm": None, "aboveground_area_sqm": None,
        "total_area_sqm": None, "ocr_fields": [],
    }, storage.passport_path(tmp_path, slug))

    resp = client.get(f"/projects/{slug}")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert '<option value="Бизнес" selected>Бизнес</option>' in body


def test_project_page_shows_computed_price_per_sqm(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Проект с ценой")
    passport_module.save_passport({
        "project_name": "Проект с ценой",
        "year_signed": None,
        "building_class": None,
        "general_contractor": None,
        "contract_price_rub": 10067050887.72,
        "underground_area_sqm": None,
        "aboveground_area_sqm": None,
        "total_area_sqm": 67413.0,
        "ocr_fields": [],
    }, storage.passport_path(tmp_path, slug))

    resp = client.get(f"/projects/{slug}")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Цена за м²" in body
    expected = passport_module.format_number(10067050887.72 / 67413.0)
    assert expected in body


def test_project_page_shows_dash_for_price_per_sqm_when_area_missing(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "Проект без площади")
    passport_module.save_passport({
        "project_name": "Проект без площади",
        "year_signed": None,
        "building_class": None,
        "general_contractor": None,
        "contract_price_rub": 10067050887.72,
        "underground_area_sqm": None,
        "aboveground_area_sqm": None,
        "total_area_sqm": None,
        "ocr_fields": [],
    }, storage.passport_path(tmp_path, slug))

    resp = client.get(f"/projects/{slug}")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Цена за м²" in body


def test_update_project_clears_ocr_flag_when_value_changed(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "ОКР правка")
    path = storage.passport_path(tmp_path, slug)
    passport_module.save_passport({
        "project_name": "ОКР правка",
        "year_signed": None,
        "building_class": None,
        "general_contractor": None,
        "underground_area_sqm": None,
        "aboveground_area_sqm": None,
        "total_area_sqm": 67413.0,
        "ocr_fields": ["total_area_sqm"],
    }, path)

    client.post(f"/projects/{slug}", data={"total_area_sqm": "70000"})

    saved = passport_module.load_passport(path)
    assert saved["total_area_sqm"] == 70000.0
    assert saved["ocr_fields"] == []


def test_update_project_keeps_ocr_flag_when_value_unchanged(tmp_path):
    from app import storage, passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = storage.create_project(tmp_path, "ОКР без правки")
    path = storage.passport_path(tmp_path, slug)
    passport_module.save_passport({
        "project_name": "ОКР без правки",
        "year_signed": None,
        "building_class": None,
        "general_contractor": None,
        "underground_area_sqm": None,
        "aboveground_area_sqm": None,
        "total_area_sqm": 67413.0,
        "ocr_fields": ["total_area_sqm"],
    }, path)

    client.post(f"/projects/{slug}", data={"total_area_sqm": "67413"})

    saved = passport_module.load_passport(path)
    assert saved["ocr_fields"] == ["total_area_sqm"]


def test_project_page_shows_ai_badge_for_ai_filled_field(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    from app import storage, passport as passport_module

    slug = storage.create_project(tmp_path, "Проект с AI-полем")
    passport_module.save_passport({
        "project_name": "Проект с AI-полем",
        "year_signed": None,
        "building_class": None,
        "general_contractor": "ООО «Из AI»",
        "underground_area_sqm": None,
        "aboveground_area_sqm": None,
        "total_area_sqm": None,
        "ocr_fields": [],
        "ai_fields": ["general_contractor"],
    }, storage.passport_path(tmp_path, slug))

    resp = client.get(f"/projects/{slug}")

    assert resp.status_code == 200
    assert "Найдено через AI".encode("utf-8") in resp.data


def test_update_project_clears_ai_flag_when_value_changes(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    from app import storage, passport as passport_module

    slug = storage.create_project(tmp_path, "Проект с AI-полем")
    path = storage.passport_path(tmp_path, slug)
    passport_module.save_passport({
        "project_name": "Проект с AI-полем",
        "year_signed": None,
        "building_class": None,
        "general_contractor": None,
        "underground_area_sqm": None,
        "aboveground_area_sqm": None,
        "total_area_sqm": 67413.0,
        "ocr_fields": [],
        "ai_fields": ["total_area_sqm"],
    }, path)

    client.post(f"/projects/{slug}", data={"total_area_sqm": "70000"})

    saved = passport_module.load_passport(path)
    assert saved["total_area_sqm"] == 70000.0
    assert saved["ai_fields"] == []


def test_update_project_keeps_ai_flag_when_value_unchanged(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    from app import storage, passport as passport_module

    slug = storage.create_project(tmp_path, "Проект с AI-полем")
    path = storage.passport_path(tmp_path, slug)
    passport_module.save_passport({
        "project_name": "Проект с AI-полем",
        "year_signed": None,
        "building_class": None,
        "general_contractor": None,
        "underground_area_sqm": None,
        "aboveground_area_sqm": None,
        "total_area_sqm": 67413.0,
        "ocr_fields": [],
        "ai_fields": ["total_area_sqm"],
    }, path)

    client.post(f"/projects/{slug}", data={"total_area_sqm": "67413"})

    saved = passport_module.load_passport(path)
    assert saved["ai_fields"] == ["total_area_sqm"]


def test_create_project_with_estimate_saves_and_serves_it(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Со сметой",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "smeta_file": (io.BytesIO(_smeta_bytes()), "smeta.xlsx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 302
    slug = "Со_сметой"

    from app import storage
    assert storage.estimate_path(tmp_path, slug).exists()

    page = client.get(f"/projects/{slug}")
    assert page.status_code == 200
    assert "Фундамент".encode("utf-8") in page.data


def test_project_page_says_so_when_there_is_no_estimate(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Без сметы",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 302
    slug = "Без_сметы"

    page = client.get(f"/projects/{slug}")

    assert page.status_code == 200
    assert "Смета не загружена".encode("utf-8") in page.data


def test_create_project_rejects_non_xlsx_estimate(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Плохая смета",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "smeta_file": (io.BytesIO(b"not excel"), "smeta.txt"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 400

    from app import storage
    assert storage.list_project_slugs(tmp_path) == []


def test_an_oversized_upload_is_rejected_rather_than_loaded_whole(tmp_path):
    from app import MAX_CONTENT_LENGTH
    app = create_app(tmp_path)
    client = app.test_client()
    too_big = b"0" * (MAX_CONTENT_LENGTH + 1)

    resp = client.post("/projects", data={
        "project_name": "Слишком большой файл",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "smeta_file": (io.BytesIO(too_big), "smeta.xlsx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 413

    from app import storage
    assert storage.list_project_slugs(tmp_path) == []


def test_new_project_form_has_optional_estimate_field(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.get("/projects/new")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'name="smeta_file"' in body
    assert 'accept=".xlsx"' in body


def test_new_project_form_has_kp_field(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.get("/projects/new")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'name="kp_file"' in body


def test_create_project_with_kp_saves_it(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "С КП",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "kp_file": (io.BytesIO(_smeta_bytes()), "kp.xlsx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 302
    slug = storage.list_project_slugs(tmp_path)[0]
    assert storage.kp_path(tmp_path, slug).exists()


def test_create_project_works_without_kp(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Без КП",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 302
    slug = storage.list_project_slugs(tmp_path)[0]
    assert not storage.kp_path(tmp_path, slug).exists()


def test_create_project_rejects_non_xlsx_kp(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Плохое КП",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "kp_file": (io.BytesIO(b"not excel"), "kp.txt"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 400
    assert storage.list_project_slugs(tmp_path) == []


def test_create_project_rejects_corrupted_kp(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Битое КП",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "kp_file": (io.BytesIO(b"this is not a real xlsx file"), "kp.xlsx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 400
    assert storage.list_project_slugs(tmp_path) == []


# --- 3-й этап создания: подписанное и прогнозируемое удорожание ---

def _predicted_increase_bytes(rows, *, header_row=1):
    """Файл прогнозируемого удорожания той же формы, что настоящий:
    названия работ в одном столбце, суммы — под заголовком, содержащим
    «Предполагаемое»."""
    wb = Workbook()
    ws = wb.active
    ws.cell(row=header_row, column=1, value="№")
    ws.cell(row=header_row, column=2, value="Стоимость по видам работ/расход:")
    ws.cell(row=header_row, column=3, value="Предполагаемое ДС")
    for offset, (name, amount) in enumerate(rows):
        row = header_row + 1 + offset
        ws.cell(row=row, column=1, value=offset + 1)
        ws.cell(row=row, column=2, value=name)
        ws.cell(row=row, column=3, value=amount)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_new_project_form_has_stage_three_fields(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.get("/projects/new")

    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'name="cost_increase_file"' in body
    assert 'name="predicted_increase_file"' in body


def test_create_project_with_cost_increase_saves_it(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "С удорожанием",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "cost_increase_file": (
            io.BytesIO(_increase_bytes([("Фундамент", 1000, 1200)])), "udorozhanie.xlsx",
        ),
    }, content_type="multipart/form-data")

    assert resp.status_code == 302
    slug = storage.list_project_slugs(tmp_path)[0]
    assert storage.cost_increase_path(tmp_path, slug).exists()


def test_create_project_works_without_cost_increase(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Без удорожания",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 302
    slug = storage.list_project_slugs(tmp_path)[0]
    assert not storage.cost_increase_path(tmp_path, slug).exists()


def test_create_project_rejects_unreadable_cost_increase(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Битое удорожание",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "cost_increase_file": (io.BytesIO(b"not excel"), "udorozhanie.xlsx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 400
    assert storage.list_project_slugs(tmp_path) == []


def test_create_project_with_predicted_increase_saves_it(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "С прогнозом",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "predicted_increase_file": (
            io.BytesIO(_predicted_increase_bytes([("Фасад", 500)])), "predicted.xlsx",
        ),
    }, content_type="multipart/form-data")

    assert resp.status_code == 302
    slug = storage.list_project_slugs(tmp_path)[0]
    assert storage.predicted_increase_path(tmp_path, slug).exists()


def test_create_project_works_without_predicted_increase(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Без прогноза",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 302
    slug = storage.list_project_slugs(tmp_path)[0]
    assert not storage.predicted_increase_path(tmp_path, slug).exists()


def test_create_project_rejects_unreadable_predicted_increase(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Битый прогноз",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "predicted_increase_file": (io.BytesIO(b"not excel"), "predicted.xlsx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 400
    assert storage.list_project_slugs(tmp_path) == []


def test_create_project_with_a_failed_dgp_leaves_no_orphan_predicted_increase_file(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Провал",
        "dgp_file": (io.BytesIO(b"not a real docx"), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "predicted_increase_file": (
            io.BytesIO(_predicted_increase_bytes([("Фасад", 500)])), "predicted.xlsx",
        ),
    }, content_type="multipart/form-data")

    assert resp.status_code == 400
    assert not any(tmp_path.rglob("predicted_increase.xlsx"))


def test_project_page_shows_the_estimate_itself_when_file_present(tmp_path):
    # Смета живёт в гармошке на самой странице проекта — одним входом, а не
    # ссылкой на отдельную страницу с той же таблицей.
    app = create_app(tmp_path)
    client = app.test_client()
    client.post("/projects", data={
        "project_name": "Есть смета",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "smeta_file": (io.BytesIO(_smeta_bytes()), "smeta.xlsx"),
    }, content_type="multipart/form-data")

    page = client.get("/projects/Есть_смета")

    assert page.status_code == 200
    body = page.data.decode("utf-8")
    assert 'class="estimate-table"' in body
    assert "Фундамент" in body


def test_project_page_has_no_estimate_table_without_a_file(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    client.post("/projects", data={
        "project_name": "Нет сметы",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")

    page = client.get("/projects/Нет_сметы")

    assert page.status_code == 200
    assert 'class="estimate-table"' not in page.data.decode("utf-8")


def _offer_with_concrete_quantity(volume_m3):
    """Смета с разделом «Возведение несущих конструкций здания» и колонкой
    «Предлагаемое количество»: как в настоящей оферте, объём монолита сидит в
    строке-детали под разделом, а не на его собственной строке."""
    wb = Workbook()
    ws = wb.active
    ws.cell(row=9, column=1, value="№ п/п")
    ws.cell(row=9, column=2, value="№ раздела")
    ws.cell(row=9, column=3, value="Статья СМР")
    ws.cell(row=9, column=4, value="Наименование работ")
    ws.cell(row=9, column=7, value="Ед. изм")
    ws.cell(row=10, column=10, value="Предлагаемое количество")
    ws.cell(row=9, column=12, value="Стоимость всего")
    ws.cell(row=10, column=12, value="Всего")

    ws.cell(row=11, column=2, value=4)
    ws.cell(row=11, column=3, value="4. Конструктивные решения")
    ws.cell(row=11, column=4, value="Возведение несущих конструкций здания")
    ws.cell(row=11, column=7, value="м3")
    ws.cell(row=11, column=12, value=1)

    ws.cell(row=12, column=4, value="Фундаментная плита")
    ws.cell(row=12, column=7, value="м3")
    ws.cell(row=12, column=10, value=volume_m3)
    ws.cell(row=12, column=12, value=1)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _offer_with_facade_quantity(area_m2):
    """Смета с фасадным разделом и колонкой «Предлагаемое количество»,
    построенная так же, как ``_offer_with_concrete_quantity``, но для
    площади фасада."""
    wb = Workbook()
    ws = wb.active
    ws.cell(row=9, column=1, value="№ п/п")
    ws.cell(row=9, column=2, value="№ раздела")
    ws.cell(row=9, column=3, value="Статья СМР")
    ws.cell(row=9, column=4, value="Наименование работ")
    ws.cell(row=9, column=7, value="Ед. изм")
    ws.cell(row=10, column=10, value="Предлагаемое количество")
    ws.cell(row=9, column=12, value="Стоимость всего")
    ws.cell(row=10, column=12, value="Всего")

    ws.cell(row=11, column=2, value=6)
    ws.cell(row=11, column=3, value="6. Устройство фасадов")
    ws.cell(row=11, column=4, value="Устройство фасадов")
    ws.cell(row=11, column=7, value="м2")
    ws.cell(row=11, column=12, value=1)

    ws.cell(row=12, column=3, value="Устройство облицовки фасада")
    ws.cell(row=12, column=4, value="Панель навесного фасада")
    ws.cell(row=12, column=7, value="м2")
    ws.cell(row=12, column=10, value=area_m2)
    ws.cell(row=12, column=12, value=1)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _offer_with_concrete_and_facade_quantity(volume_m3, area_m2):
    """One estimate carrying both a concrete and a facade section, so a
    project can show every coefficient at once."""
    wb = Workbook()
    ws = wb.active
    ws.cell(row=9, column=1, value="№ п/п")
    ws.cell(row=9, column=2, value="№ раздела")
    ws.cell(row=9, column=3, value="Статья СМР")
    ws.cell(row=9, column=4, value="Наименование работ")
    ws.cell(row=9, column=7, value="Ед. изм")
    ws.cell(row=10, column=10, value="Предлагаемое количество")
    ws.cell(row=9, column=12, value="Стоимость всего")
    ws.cell(row=10, column=12, value="Всего")

    ws.cell(row=11, column=2, value=4)
    ws.cell(row=11, column=3, value="4. Конструктивные решения")
    ws.cell(row=11, column=4, value="Возведение несущих конструкций здания")
    ws.cell(row=11, column=7, value="м3")
    ws.cell(row=11, column=12, value=1)
    ws.cell(row=12, column=4, value="Фундаментная плита")
    ws.cell(row=12, column=7, value="м3")
    ws.cell(row=12, column=10, value=volume_m3)
    ws.cell(row=12, column=12, value=1)

    ws.cell(row=13, column=2, value=6)
    ws.cell(row=13, column=3, value="6. Устройство фасадов")
    ws.cell(row=13, column=4, value="Устройство фасадов")
    ws.cell(row=13, column=7, value="м2")
    ws.cell(row=13, column=12, value=1)
    ws.cell(row=14, column=3, value="Устройство облицовки фасада")
    ws.cell(row=14, column=4, value="Панель навесного фасада")
    ws.cell(row=14, column=7, value="м2")
    ws.cell(row=14, column=10, value=area_m2)
    ws.cell(row=14, column=12, value=1)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _offer_with_concrete_cost_and_volume(
    materials, works, volume_m3, *, exclude_materials=0.0, exclude_works=0.0,
):
    """One estimate whose concrete position ("4") states a Материалы/СМР
    split, with a steelwork subsection ("4.3") to be excluded from it, plus
    a proposed quantity leaf so the cost can be divided by a volume."""
    wb = Workbook()
    ws = wb.active
    ws.cell(row=9, column=1, value="№ п/п")
    ws.cell(row=9, column=2, value="№ раздела")
    ws.cell(row=9, column=3, value="Статья СМР")
    ws.cell(row=9, column=4, value="Наименование работ")
    ws.cell(row=9, column=7, value="Ед. изм")
    ws.cell(row=10, column=10, value="Предлагаемое количество")
    ws.cell(row=9, column=15, value="Стоимость всего")
    ws.cell(row=10, column=15, value="Материалы")
    ws.cell(row=10, column=16, value="СМР")
    ws.cell(row=10, column=17, value="Косвенные расходы")
    ws.cell(row=10, column=18, value="Всего")

    ws.cell(row=11, column=2, value=4)
    ws.cell(row=11, column=3, value="4")
    ws.cell(row=11, column=4, value="Возведение несущих конструкций здания")
    ws.cell(row=11, column=7, value="м3")
    ws.cell(row=11, column=15, value=materials)
    ws.cell(row=11, column=16, value=works)
    ws.cell(row=11, column=18, value=materials + works)

    ws.cell(row=12, column=4, value="Фундаментная плита")
    ws.cell(row=12, column=7, value="м3")
    ws.cell(row=12, column=10, value=volume_m3)
    ws.cell(row=12, column=18, value=materials + works)

    ws.cell(row=13, column=3, value="4.3")
    ws.cell(row=13, column=4, value="Металлические конструкции")
    ws.cell(row=13, column=15, value=exclude_materials)
    ws.cell(row=13, column=16, value=exclude_works)
    ws.cell(row=13, column=18, value=exclude_materials + exclude_works)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_compare_page_shows_the_concrete_materials_and_works_per_m3_charts(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "СМатериаламиИСМР", total_area_sqm=1000.0)
    storage.estimate_path(tmp_path, slug).write_bytes(
        _offer_with_concrete_cost_and_volume(
            700.0, 300.0, 50.0, exclude_materials=50.0, exclude_works=20.0,
        )
    )

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    assert "Материалы за 1 м³ бетона, ₽/м³" in body
    assert "СМР за 1 м³ бетона, ₽/м³" in body
    # (700-50)/50 = 13 ₽/м³ материалов; (300-20)/50 = 5.6 -> округляется до 6 ₽/м³ СМР
    materials = [row["display"] for row in _bar_chart_data(body, "concrete_materials_per_m3")["rows"]]
    works = [row["display"] for row in _bar_chart_data(body, "concrete_works_per_m3")["rows"]]
    assert "13 ₽" in materials
    assert "6 ₽" in works


def test_project_page_shows_the_concrete_coefficient(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "СБетоном", total_area_sqm=1000.0)
    storage.estimate_path(tmp_path, slug).write_bytes(_offer_with_concrete_quantity(500.0))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Расчётные коэффициенты бетонных и фасадных конструкций" in body
    assert "Коэффициент монолита за общую площадь по СП" in body
    assert passport_module.format_number(500.0) in body   # объём монолита
    assert passport_module.format_number(0.5) in body     # 500 м³ / 1000 м²


def test_project_page_explains_missing_concrete_section_instead_of_a_blank(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "БезБетона", total_area_sqm=1000.0)
    storage.estimate_path(tmp_path, slug).write_bytes(_smeta_bytes())

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Расчётные коэффициенты бетонных и фасадных конструкций" in body
    assert "нет раздела" in body


def test_project_page_shows_the_facade_coefficient(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "СФасадом", total_area_sqm=1000.0)
    storage.estimate_path(tmp_path, slug).write_bytes(_offer_with_facade_quantity(2500.0))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Расчётные коэффициенты бетонных и фасадных конструкций" in body
    assert "Коэффициент фасада за общую площадь по СП, м²(фас)/м²" in body
    assert passport_module.format_number(2500.0) in body   # площадь фасада
    assert passport_module.format_number(2.5) in body      # 2500 м² / 1000 м²


def test_project_page_explains_missing_facade_section_instead_of_a_blank(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "БезФасада", total_area_sqm=1000.0)
    storage.estimate_path(tmp_path, slug).write_bytes(_smeta_bytes())

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Расчётные коэффициенты бетонных и фасадных конструкций" in body
    assert "Площадь фасада по смете" in body
    assert "впишите площадь вручную" in body


def test_manual_coefficients_form_saves_all_three_values(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "САрматурой")

    resp = client.post(
        f"/projects/{slug}/manual-coefficients",
        data={
            "rebar_coefficient_avg": "0,12", "facade_area_manual": "1 500,5",
            "concrete_volume_manual": "600,25",
        },
    )

    assert resp.status_code == 302
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["rebar_coefficient_avg"] == 0.12
    assert saved["facade_area_manual"] == 1500.5
    assert saved["concrete_volume_manual"] == 600.25

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "Коэффициент арматуры (средний)" in body
    assert passport_module.format_number(0.12) in body
    assert passport_module.format_number(1500.5) in body
    assert passport_module.format_number(600.25) in body


def test_manual_coefficients_clear_on_an_empty_submit(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(
        tmp_path, "БезАрматуры", rebar_coefficient_avg=0.2, facade_area_manual=1000.0,
        concrete_volume_manual=500.0,
    )

    client.post(
        f"/projects/{slug}/manual-coefficients",
        data={"rebar_coefficient_avg": "", "facade_area_manual": "", "concrete_volume_manual": ""},
    )

    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["rebar_coefficient_avg"] is None
    assert saved["facade_area_manual"] is None
    assert saved["concrete_volume_manual"] is None


def test_manual_coefficients_form_records_the_date(tmp_path):
    from datetime import date

    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "САрматурой")

    client.post(
        f"/projects/{slug}/manual-coefficients",
        data={"rebar_coefficient_avg": "0.12", "facade_area_manual": "", "concrete_volume_manual": ""},
    )

    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved[passport_module.MANUAL_COEFFICIENTS_UPDATED_AT_FIELD] == date.today().isoformat()

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert date.today().strftime("%d.%m.%Y") in body


def test_clearing_every_manual_coefficient_clears_the_date_too(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(
        tmp_path, "БезАрматуры", rebar_coefficient_avg=0.2,
        manual_coefficients_updated_at="2026-01-01",
    )

    client.post(
        f"/projects/{slug}/manual-coefficients",
        data={"rebar_coefficient_avg": "", "facade_area_manual": "", "concrete_volume_manual": ""},
    )

    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved[passport_module.MANUAL_COEFFICIENTS_UPDATED_AT_FIELD] is None


def test_manual_concrete_volume_overrides_the_one_read_from_the_estimate(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "СРучнымОбъёмом", total_area_sqm=1000.0)
    storage.estimate_path(tmp_path, slug).write_bytes(_offer_with_concrete_quantity(500.0))

    client.post(
        f"/projects/{slug}/manual-coefficients",
        data={"rebar_coefficient_avg": "", "facade_area_manual": "", "concrete_volume_manual": "700"},
    )

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert passport_module.format_number(700.0) in body   # ручное значение
    assert passport_module.format_number(0.7) in body     # 700 м³ / 1000 м²


def test_concrete_volume_falls_back_to_the_estimate_once_the_manual_value_is_cleared(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(
        tmp_path, "СОчищеннымОбъёмом", total_area_sqm=1000.0, concrete_volume_manual=700.0,
    )
    storage.estimate_path(tmp_path, slug).write_bytes(_offer_with_concrete_quantity(500.0))

    client.post(
        f"/projects/{slug}/manual-coefficients",
        data={"rebar_coefficient_avg": "", "facade_area_manual": "", "concrete_volume_manual": ""},
    )

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert passport_module.format_number(500.0) in body   # снова из сметы


def _apply_master_import_with_rows(tmp_path, project_name, rows, total_area_sqm=1000.0,
                                   columns=("Объем", "ДГП", "ИТОГО ДС", "Предполагаемое ДС")):
    from app import master_import

    parsed = [{
        "raw_name": project_name, "name_candidates": [project_name],
        "passport": {
            "year_signed": None, "building_class": None, "general_contractor": None,
            "underground_area_sqm": None, "aboveground_area_sqm": None,
            "total_area_sqm": total_area_sqm, "contract_price_rub": None, "smr_term": None,
            "advance_payment": None, "performance_bond_pct": None,
            "bank_guarantee": None, "vat": None,
        },
        "cost_table": {
            "primary_version": "Протокол ОУ",
            "columns": list(columns),
            "rows": rows,
        },
    }]
    return master_import.apply_import(tmp_path, parsed)[0]["slug"]


def test_concrete_volume_falls_back_to_master_import_without_an_estimate(tmp_path):
    from app import passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "ИзExcel", [{
        "number": "5", "label": "Ж/Б конструкции",
        "values": {"Объем": 500.0, "ДГП": 1_000_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": None},
    }])

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert passport_module.format_number(500.0) in body


def test_estimate_still_overrides_master_import_for_concrete_volume(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "ИзExcelИСметой", [{
        "number": "5", "label": "Ж/Б конструкции",
        "values": {"Объем": 500.0, "ДГП": 1_000_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": None},
    }])
    storage.estimate_path(tmp_path, slug).write_bytes(_offer_with_concrete_quantity(321.0))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert passport_module.format_number(321.0) in body
    assert passport_module.format_number(500.0) not in body


def test_cost_increase_table_falls_back_to_master_import_without_a_file(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "ИзExcelУдорожание", [{
        "number": "8", "label": "Фасад",
        "values": {"Объем": 500.0, "ДГП": 1_000_000.0, "ИТОГО ДС": 1_200_000.0, "Предполагаемое ДС": None},
    }])

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Удорожание объекта" in body
    assert "Фасад" in body


def test_predicted_increase_table_falls_back_to_master_import_without_a_file(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "ИзExcelПрогноз", [{
        "number": "8", "label": "Фасад",
        "values": {"Объем": 500.0, "ДГП": 1_000_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": 1_300_000.0},
    }])

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Прогнозируемое удорожание объекта" in body
    assert "Фасад" in body


def test_cost_increase_file_still_overrides_master_import(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "ИзExcelИФайлом", [{
        "number": "8", "label": "Фасад",
        "values": {"Объем": 500.0, "ДГП": 1_000_000.0, "ИТОГО ДС": 1_200_000.0, "Предполагаемое ДС": None},
    }])
    _upload_increase(client, slug, _increase_bytes([("Фасад", 1_000_000.0, 1_555_555.0)]))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    from app import passport as passport_module
    assert passport_module.format_number(1555555.0) in body
    # The значение импорта (1 200 000) shouldn't be the one shown once a
    # real удорожание file exists.
    assert passport_module.format_number(1200000.0) not in body


def test_estimate_tab_shows_work_type_volume_and_amount_from_master_import(tmp_path):
    from app import passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "СметаИзExcel", [
        {
            "number": "5", "label": "Ж/Б конструкции",
            "values": {"Объем": 13570.81, "ДГП": 775682206.08, "ИТОГО ДС": None, "Предполагаемое ДС": None},
        },
        {
            # Банковская гарантия — не вид работ, не должна попасть в таблицу.
            "number": "2.1", "label": "Банковская гарантия на авансовые платежи",
            "values": {"Объем": "да", "ДГП": None, "ИТОГО ДС": None, "Предполагаемое ДС": None},
        },
    ])

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Ж/Б конструкции" in body
    assert passport_module.format_number(13570.81) in body
    assert passport_module.format_number(775682206.08) in body
    assert "Банковская гарантия" not in body


def test_project_page_explains_missing_concrete_estimate_instead_of_a_blank(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "БезСметы", total_area_sqm=1000.0)

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Расчётные коэффициенты бетонных и фасадных конструкций" in body
    assert "Объём монолита по смете" in body
    assert "впишите объём вручную" in body


def test_manual_facade_area_overrides_the_one_read_from_the_estimate(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "СРучнымФасадом", total_area_sqm=1000.0)
    storage.estimate_path(tmp_path, slug).write_bytes(_offer_with_facade_quantity(2500.0))

    client.post(
        f"/projects/{slug}/manual-coefficients",
        data={"rebar_coefficient_avg": "", "facade_area_manual": "3000"},
    )

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert passport_module.format_number(3000.0) in body   # ручное значение
    assert passport_module.format_number(3.0) in body      # 3000 м² / 1000 м²


def test_facade_area_falls_back_to_the_estimate_once_the_manual_value_is_cleared(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(
        tmp_path, "СОчищеннымФасадом", total_area_sqm=1000.0, facade_area_manual=3000.0,
    )
    storage.estimate_path(tmp_path, slug).write_bytes(_offer_with_facade_quantity(2500.0))

    client.post(
        f"/projects/{slug}/manual-coefficients",
        data={"rebar_coefficient_avg": "", "facade_area_manual": ""},
    )

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert passport_module.format_number(2500.0) in body   # снова из сметы


def test_compare_page_shows_the_concrete_facade_and_rebar_coefficient_charts(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(
        tmp_path, "СКоэффициентами", total_area_sqm=1000.0, rebar_coefficient_avg=120.5,
    )
    storage.estimate_path(tmp_path, slug).write_bytes(
        _offer_with_concrete_and_facade_quantity(500.0, 2500.0)
    )

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    assert "Коэффициент монолита за общую площадь по СП, м³/м²" in body
    assert "Коэффициент фасада за общую площадь по СП, м²(фас)/м²" in body
    assert "Коэффициент арматуры (средний), кг/м³" in body
    concrete = _bar_chart_data(body, "concrete_coefficient")["rows"]
    facade = _bar_chart_data(body, "facade_coefficient")["rows"]
    rebar = _bar_chart_data(body, "rebar_coefficient")["rows"]
    assert passport_module.format_number(0.5) in [row["display"] for row in concrete]  # 500 м³ / 1000 м²
    assert passport_module.format_number(2.5) in [row["display"] for row in facade]    # 2500 м² / 1000 м²
    assert passport_module.format_number(120.5) in [row["display"] for row in rebar]
    # Больше не дублируется строкой в «Общих сведениях» — только график.
    assert body.count("Коэффициент монолита за общую площадь по СП, м³/м²") == 1


def test_compare_projects_facade_coefficient_zero_shows_placeholder_not_bar(tmp_path):
    # 0.00 — настоящее значение (площадь фасада вписана нулём), а не "нет
    # данных": в саму гистограмму нулевая строка не идёт (полоска нулевой
    # длины рядом с обычными выглядела бы как баг), а перечисляется отдельной
    # строкой текстом под графиком.
    app = create_app(tmp_path)
    client = app.test_client()
    slug1 = _make_project_with_passport(
        tmp_path, "ПроектА", total_area_sqm=1000.0, facade_area_manual=0.0,
    )
    slug2 = _make_project_with_passport(
        tmp_path, "ПроектБ", total_area_sqm=1000.0, facade_area_manual=2000.0,
    )

    body = client.get(f"/compare?slug={slug1}&slug={slug2}").get_data(as_text=True)

    assert 'class="chart-zero-note"' in body
    assert "«ПроектА» — 0.00" in body
    rows = _bar_chart_data(body, "facade_coefficient")["rows"]
    assert [row["label"] for row in rows] == ["ПроектБ"]


def test_compare_page_coefficient_charts_say_so_when_data_is_missing(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "БезКоэффициентов")

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    assert "Коэффициент монолита за общую площадь по СП, м³/м²" in body
    assert "Коэффициент фасада за общую площадь по СП, м²(фас)/м²" in body
    assert "Коэффициент арматуры (средний), кг/м³" in body
    assert "Недостаточно данных для этого графика." in body


def test_project_page_renders_multiple_estimate_sheets_as_tabs(tmp_path):
    wb = Workbook()
    wb.active.title = "Смета"
    wb.active["A1"] = "Итого"
    wb.create_sheet("Материалы")["A1"] = "Цемент"
    buf = io.BytesIO()
    wb.save(buf)

    app = create_app(tmp_path)
    client = app.test_client()
    client.post("/projects", data={
        "project_name": "Многолистовая",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "smeta_file": (io.BytesIO(buf.getvalue()), "smeta.xlsx"),
    }, content_type="multipart/form-data")

    page = client.get("/projects/Многолистовая")

    assert page.status_code == 200
    body = page.data.decode("utf-8")
    assert "Итого" in body
    assert "Цемент" in body
    assert "Материалы" in body


def test_create_project_rejects_corrupted_estimate(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Битая смета",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "smeta_file": (io.BytesIO(b"this is not a real xlsx file"), "smeta.xlsx"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 400

    from app import storage
    assert storage.list_project_slugs(tmp_path) == []


def _zip_bomb_bytes():
    """A tiny archive that expands to a lot of data — the shape checked for
    regardless of what real corruption looks like, since a genuine zip bomb
    named .xlsx is otherwise a perfectly well-formed zip file."""
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("bomb.xml", "A" * 50_000_000)
    return buf.getvalue()


def test_create_project_rejects_a_zip_bomb_disguised_as_dgp(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.post("/projects", data={
        "project_name": "Бомба",
        "dgp_file": (io.BytesIO(_zip_bomb_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 400
    from app import storage
    assert storage.list_project_slugs(tmp_path) == []


def test_create_project_rejects_a_renamed_text_file_as_the_estimate(tmp_path):
    # Plain text with an .xlsx name — the shape a mislabelled or malicious
    # upload takes far more often than an actual zip bomb.
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.post("/projects", data={
        "project_name": "Не смета",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "smeta_file": (io.BytesIO(b"Section,Total\nFoundation,1000\n"), "smeta.xlsx"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 400
    from app import storage
    assert storage.list_project_slugs(tmp_path) == []


# --- contract-terms upload: the page explains why nothing was filled ---

def _upload_contract_terms(client, slug, follow=True):
    return client.post(
        f"/projects/{slug}/contract-terms",
        data={"contract_terms_file": (io.BytesIO(b"%PDF-fake"), "protocol.pdf")},
        content_type="multipart/form-data",
        follow_redirects=follow,
    )


def _stub_scan_returning(monkeypatch, fields, problem):
    """Make the upload path behave as a scan whose recognition gave this result."""
    from app import passport as passport_module

    monkeypatch.setattr(passport_module.pdf_reader, "read_pdf_text", lambda path: "")
    monkeypatch.setattr(
        passport_module.pdf_reader, "render_pages_to_images",
        lambda path, **kwargs: [b"png"],
    )
    monkeypatch.setattr(
        passport_module.ai_extractor, "extract_contract_terms_from_images",
        # project_name: Claude is told which object's column to read.
        lambda images, project_name=None: (fields, problem),
    )


def test_contract_terms_upload_explains_missing_api_key(tmp_path, monkeypatch):
    from app import ai_extractor

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")
    _stub_scan_returning(monkeypatch, {}, ai_extractor.PROBLEM_NO_KEY)

    resp = _upload_contract_terms(client, slug)

    assert resp.status_code == 200
    assert "ANTHROPIC_API_KEY" in resp.data.decode("utf-8")


def test_contract_terms_upload_explains_empty_balance(tmp_path, monkeypatch):
    from app import ai_extractor

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")
    _stub_scan_returning(monkeypatch, {}, ai_extractor.PROBLEM_NO_CREDIT)

    resp = _upload_contract_terms(client, slug)

    # "Plans & Billing" renders escaped, so assert on plain-text wording.
    assert "нет средств" in resp.data.decode("utf-8")


def test_contract_terms_upload_says_nothing_recognized_when_read_but_empty(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")
    _stub_scan_returning(monkeypatch, {}, None)

    resp = _upload_contract_terms(client, slug)

    assert "распознать не удалось" in resp.data.decode("utf-8")


def test_contract_terms_upload_shows_no_warning_when_fields_were_filled(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")
    _stub_scan_returning(monkeypatch, {"performance_bond_pct": "3%"}, None)

    resp = _upload_contract_terms(client, slug)

    body = resp.data.decode("utf-8")
    assert "3%" in body
    assert "распознать не удалось" not in body
    assert "ANTHROPIC_API_KEY" not in body


def test_contract_terms_upload_saves_vat_from_recognition(tmp_path, monkeypatch):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")
    _stub_scan_returning(monkeypatch, {"vat": "20%"}, None)

    _upload_contract_terms(client, slug)

    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["vat"] == "20%"
    assert "vat" in saved["contract_auto_fields"]


def test_an_unreadable_contract_terms_upload_is_refused_and_the_old_one_kept(tmp_path, monkeypatch):
    # The file passes the signature check (it starts with "%PDF") but is not
    # a real PDF underneath, so pdfplumber itself fails once the upload gets
    # to build_contract_terms — that must not be allowed to replace a
    # protocol that was already read successfully.
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА")
    _stub_scan_returning(monkeypatch, {"performance_bond_pct": "3%"}, None)
    _upload_contract_terms(client, slug)
    dest = storage.contract_terms_path(tmp_path, slug)
    original = dest.read_bytes()
    saved_before = passport_module.load_passport(storage.passport_path(tmp_path, slug))

    def broken_read(path):
        raise passport_module.pdf_reader.PdfReadError("boom")
    monkeypatch.setattr(passport_module.pdf_reader, "read_pdf_text", broken_read)

    resp = _upload_contract_terms(client, slug, follow=False)

    assert f"problem={passport_module.CONTRACT_PROBLEM_UNREADABLE}" in resp.headers["Location"]
    assert dest.read_bytes() == original
    assert not dest.with_name(dest.name + ".upload").exists()
    saved_after = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved_after == saved_before

    body = client.get(f"/projects/{slug}?problem={passport_module.CONTRACT_PROBLEM_UNREADABLE}") \
        .get_data(as_text=True)
    assert "Прежний протокол оставлен на месте" in body


# --- contract-terms PDF as part of project creation ---

def _dgp_bytes_signed_in(year):
    return build_docx_bytes(document_xml(paragraphs=[
        "Общество с ограниченной ответственностью «Ромашка» (ООО «Ромашка»), "
        "именуемое в дальнейшем «Генподрядчик», с третьей стороны,",
        f"{year} год",
    ]))


def _create_data(dgp=None, contract_terms=None):
    data = {
        "project_name": "ПроектА",
        "dgp_file": (io.BytesIO(dgp or _dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }
    if contract_terms is not None:
        data["contract_terms_file"] = contract_terms
    return data


def test_create_project_with_an_unreadable_protocol_leaves_no_orphan_files(tmp_path, monkeypatch):
    # The file passes the signature check but pdfplumber can't parse it —
    # build_contract_terms used to raise this uncaught, after the dgp/tz/
    # protocol were already written straight into the real project root:
    # no passport.json (invisible in the UI, undeletable through it), but
    # the uploaded documents themselves sitting there regardless.
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()

    def broken_read(path):
        raise passport_module.pdf_reader.PdfReadError("boom")
    monkeypatch.setattr(passport_module.pdf_reader, "read_pdf_text", broken_read)

    resp = client.post("/projects", data=_create_data(
        contract_terms=(io.BytesIO(b"%PDF-fake"), "protocol.pdf"),
    ), content_type="multipart/form-data")

    assert resp.status_code == 400
    assert storage.list_project_slugs(tmp_path) == []
    assert not any(tmp_path.rglob("dgp.docx"))
    assert not any(tmp_path.rglob("protocol.pdf"))


def test_create_project_accepts_optional_contract_terms_pdf(tmp_path, monkeypatch):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    _stub_scan_returning(monkeypatch, {"performance_bond_pct": "3%"}, None)

    resp = client.post("/projects", data=_create_data(
        contract_terms=(io.BytesIO(b"%PDF-fake"), "protocol.pdf"),
    ), content_type="multipart/form-data", follow_redirects=True)

    assert resp.status_code == 200
    slug = storage.list_project_slugs(tmp_path)[0]
    assert storage.contract_terms_path(tmp_path, slug).exists()
    assert "3%" in resp.data.decode("utf-8")


def test_create_project_works_without_contract_terms(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.post(
        "/projects", data=_create_data(), content_type="multipart/form-data",
    )

    assert resp.status_code == 302
    slug = storage.list_project_slugs(tmp_path)[0]
    assert not storage.contract_terms_path(tmp_path, slug).exists()
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["vat"] is None


def test_create_project_rejects_contract_terms_that_is_not_pdf(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.post("/projects", data=_create_data(
        contract_terms=(io.BytesIO(b"not a pdf"), "protocol.docx"),
    ), content_type="multipart/form-data")

    assert resp.status_code == 400
    assert "PDF" in resp.data.decode("utf-8")


def test_create_project_rejects_oversized_contract_terms(tmp_path):
    from app import routes

    app = create_app(tmp_path)
    client = app.test_client()
    too_big = b"x" * (routes.MAX_CONTRACT_TERMS_SIZE + 1)

    resp = client.post("/projects", data=_create_data(
        contract_terms=(io.BytesIO(too_big), "protocol.pdf"),
    ), content_type="multipart/form-data")

    assert resp.status_code == 400


def test_create_project_sets_vat_from_signing_year_2026(tmp_path, monkeypatch):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    _stub_scan_returning(monkeypatch, {"performance_bond_pct": "3%"}, None)

    client.post("/projects", data=_create_data(
        dgp=_dgp_bytes_signed_in(2026),
        contract_terms=(io.BytesIO(b"%PDF-fake"), "protocol.pdf"),
    ), content_type="multipart/form-data")

    slug = storage.list_project_slugs(tmp_path)[0]
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["year_signed"] == "2026"
    assert saved["vat"] == "22%"


def test_create_project_sets_vat_from_signing_year_2025(tmp_path, monkeypatch):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    _stub_scan_returning(monkeypatch, {"performance_bond_pct": "3%"}, None)

    client.post("/projects", data=_create_data(
        dgp=_dgp_bytes_signed_in(2025),
        contract_terms=(io.BytesIO(b"%PDF-fake"), "protocol.pdf"),
    ), content_type="multipart/form-data")

    slug = storage.list_project_slugs(tmp_path)[0]
    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["vat"] == "20%"


def test_create_project_explains_contract_terms_problem(tmp_path, monkeypatch):
    from app import ai_extractor

    app = create_app(tmp_path)
    client = app.test_client()
    _stub_scan_returning(monkeypatch, {}, ai_extractor.PROBLEM_NO_KEY)

    resp = client.post("/projects", data=_create_data(
        contract_terms=(io.BytesIO(b"%PDF-fake"), "protocol.pdf"),
    ), content_type="multipart/form-data", follow_redirects=True)

    assert "ANTHROPIC_API_KEY" in resp.data.decode("utf-8")


def test_contract_terms_upload_sets_vat_from_passport_year(tmp_path, monkeypatch):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "ПроектА", year_signed="2026")
    _stub_scan_returning(monkeypatch, {"performance_bond_pct": "3%"}, None)

    _upload_contract_terms(client, slug)

    saved = passport_module.load_passport(storage.passport_path(tmp_path, slug))
    assert saved["vat"] == "22%"


def test_new_project_form_offers_a_contract_terms_field(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    body = client.get("/projects/new").data.decode("utf-8")

    assert 'name="contract_terms_file"' in body


# --- фото объекта на форме создания проекта ---

def _cover_bytes(size=64):
    return b"\x89PNG\r\n\x1a\n" + b"x" * size


def test_new_project_form_offers_a_cover_field(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    body = client.get("/projects/new").data.decode("utf-8")

    assert 'name="cover_file"' in body
    assert "Фото объекта" in body


def test_create_project_with_a_cover_saves_and_serves_it(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.post("/projects", data={
        "project_name": "С фото",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "cover_file": (io.BytesIO(_cover_bytes()), "photo.PNG"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 302
    slug = "С_фото"
    assert storage.cover_path(tmp_path, slug) is not None
    assert client.get(f"/projects/{slug}/cover").status_code == 200


def test_create_project_without_a_cover_leaves_the_project_without_one(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()

    client.post("/projects", data={
        "project_name": "Без фото",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")

    assert storage.cover_path(tmp_path, "Без_фото") is None
    assert client.get("/projects/Без_фото/cover").status_code == 404


def test_create_project_rejects_a_cover_in_the_wrong_format(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.post("/projects", data={
        "project_name": "Плохое фото",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "cover_file": (io.BytesIO(b"not a picture"), "photo.txt"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 400
    assert "JPG, PNG или WEBP" in resp.data.decode("utf-8")
    # Отказ до создания: нерабочей папки после него не остаётся.
    assert not (tmp_path / "Плохое_фото").exists()


def test_create_project_rejects_an_oversized_cover(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    too_big = b"\x89PNG\r\n\x1a\n" + b"x" * (5 * 1024 * 1024)

    resp = client.post("/projects", data={
        "project_name": "Тяжёлое фото",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
        "cover_file": (io.BytesIO(too_big), "photo.png"),
    }, content_type="multipart/form-data")

    assert resp.status_code == 400
    assert "до 5 МБ" in resp.data.decode("utf-8")


def test_cover_upload_from_the_project_list_still_works(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Проект")

    resp = client.post(
        f"/projects/{slug}/cover",
        data={"cover_file": (io.BytesIO(_cover_bytes()), "photo.png")},
        content_type="multipart/form-data",
    )

    assert resp.status_code == 302
    assert storage.cover_path(tmp_path, slug).name == "cover.png"


def test_cover_upload_from_the_project_list_refuses_a_wrong_format(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Проект")

    resp = client.post(
        f"/projects/{slug}/cover",
        data={"cover_file": (io.BytesIO(b"nope"), "photo.txt")},
        content_type="multipart/form-data",
    )

    assert resp.status_code == 400


# --- сравнение по разделам сметы ---

def _offer_bytes(sections):
    """Смета, похожая на настоящую оферту: разделы с номерами и итогами."""
    wb = Workbook()
    ws = wb.active
    ws.cell(row=1, column=1, value="№ п/п")
    ws.cell(row=1, column=2, value="№ раздела")
    ws.cell(row=1, column=3, value="Статья СМР")
    ws.cell(row=1, column=4, value="Наименование работ")
    ws.cell(row=1, column=5, value="Стоимость всего, RUB, с учетом НДС 20%")
    ws.merge_cells(start_row=1, start_column=5, end_row=1, end_column=6)
    ws.cell(row=2, column=6, value="Всего")
    for offset, (article, total) in enumerate(sections):
        row = 3 + offset
        ws.cell(row=row, column=1, value=offset + 1)
        ws.cell(row=row, column=2, value=offset + 1)
        ws.cell(row=row, column=3, value=article)
        ws.cell(row=row, column=6, value=total)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _project_with_offer(root, name, sections, **fields):
    from app import passport as passport_module, storage

    slug = storage.create_project(root, name)
    data = {"project_name": name, "year_signed": "2025", "total_area_sqm": 1000.0}
    data.update(fields)
    passport_module.save_passport(data, storage.passport_path(root, slug))
    storage.estimate_path(root, slug).write_bytes(_offer_bytes(sections))
    return slug


def test_compare_page_shows_the_section_table(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "СоСметой", [("6. Фасадные работы", 3_000_000.0)],
    )

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    assert "Стоимость по разделам" in body
    assert "Фасад" in body
    assert "3 000" in body           # 3 000 000 ₽ / 1 000 м²
    assert "Итого СМР" in body


def test_compare_page_shows_the_section_table_as_a_heatmap(tmp_path):
    # Тепловая карта — единственный вид этой таблицы, без переключателя и
    # без подписи, называющей его тепловой картой.
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(tmp_path, "ПроектА", [("6. Фасадные работы", 1_000_000.0)])
    b = _project_with_offer(tmp_path, "ПроектБ", [("6. Фасадные работы", 1_500_000.0)])

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    assert 'data-sections-view="heatmap"' in body
    assert "Индикаторы" not in body
    assert "Тепловая карта" not in body
    assert "--heat-bg: color-mix(in srgb, var(--red) 40.0%, transparent);" in body
    # Число и процент — раздельные span'ы внутри одной плитки, не одна
    # строка текста и не число + отдельная подпись рядом с баром.
    assert re.search(
        r'<span class="sections-heat-number">[^<]*</span>\s*'
        r'<span class="sections-heat-percent">\+50%</span>',
        body,
    )
    # Легенда — с названием базового проекта, не общей фразой.
    assert "sections-heat-legend" in body
    assert "экономия относительно «ПроектА»" in body
    assert "перерасход относительно «ПроектА»" in body


def test_the_totals_row_gets_a_heat_chip_in_heatmap_view(tmp_path):
    # «Итого СМР» рендерится в tfoot, отдельным блоком разметки от обычных
    # разделов в tbody — раньше этот блок не получал ни --heat-bg, ни
    # .sections-heat-value, и в тепловом режиме строка оставалась с одним
    # голым "+50%" без числа и без плашки (число прятало общее правило
    # .sections-number, а замены ему не было).
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(tmp_path, "База", [("6. Фасадные работы", 1_000_000.0)])
    b = _project_with_offer(tmp_path, "Дороже", [("6. Фасадные работы", 1_500_000.0)])

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    tfoot = body[body.index("<tfoot>"):body.index("</tfoot>")]
    assert "--heat-bg: color-mix(in srgb, var(--red)" in tfoot
    assert re.search(r'<span class="sections-heat-percent">\+50%</span>', tfoot)


def test_the_heatmap_view_has_no_plain_number_or_indicator_bar_markup(tmp_path):
    # Тепловая карта — единственный вид ячейки, поэтому в разметке не должно
    # остаться ни числа без заливки, ни двустороннего бара рядом с ним.
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(tmp_path, "ПроектА", [("6. Фасадные работы", 1_000_000.0)])
    b = _project_with_offer(tmp_path, "ПроектБ", [("6. Фасадные работы", 1_500_000.0)])

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)
    sections = body[body.index('class="card sections-card"'):body.index("</table>")]

    assert "sections-number" not in sections
    assert 'class="dev"' not in sections


def test_the_heatmap_fill_is_a_padded_chip_not_the_whole_cell(tmp_path):
    # Заливка — на внутренней плашке (с паддингом и скруглением), не на
    # самой <td>: иначе соседние строки сливаются в сплошную цветную полосу
    # без зазора между ними.
    app = create_app(tmp_path)
    client = app.test_client()

    css = client.get("/static/style.css").get_data(as_text=True)
    chip_rule = css.split(".sections-heat-value {", 1)[1].split("}", 1)[0]

    assert "background: var(--heat-bg" in chip_rule
    assert "padding:" in chip_rule
    assert "border-radius:" in chip_rule
    # А вот у самой ячейки (.sections-value = <td>) заливки быть не должно.
    td_rule = css.split(
        '.sections-card[data-sections-view="heatmap"] .sections-value {', 1,
    )
    assert len(td_rule) == 1, "the <td> itself should not have its own heatmap background rule"


def test_the_heatmap_chip_has_a_fixed_width_not_content_width(tmp_path):
    # Плитки в одном столбце должны быть одной ширины независимо от длины
    # текста внутри — иначе у "0 −100%" и "16 912 +53%" разная ширина, и
    # правые края плиток в столбце не выровнены.
    app = create_app(tmp_path)
    client = app.test_client()

    css = client.get("/static/style.css").get_data(as_text=True)
    chip_rule = css.split(".sections-heat-value {", 1)[1].split("}", 1)[0]

    assert re.search(r"width:\s*\d+px;", chip_rule)
    assert "width: auto" not in chip_rule
    assert "text-align: right" in chip_rule


def test_the_heatmap_number_and_percent_are_not_bold(tmp_path):
    # Ни число, ни процент, ни значение базового проекта не должны быть
    # жирнее обычного текста — жирным остаётся только заголовок колонки в
    # шапке таблицы (.sections-table thead th), это к строкам с данными не
    # относится.
    app = create_app(tmp_path)
    client = app.test_client()

    css = client.get("/static/style.css").get_data(as_text=True)
    number_rule = css.split(".sections-heat-number {", 1)[1].split("}", 1)[0]
    percent_rule = css.split(".sections-heat-percent {", 1)[1].split("}", 1)[0]

    assert "font-weight: 400" in number_rule
    assert "font-weight: 400" in percent_rule
    for rule in (number_rule, percent_rule):
        assert "font-weight: 500" not in rule
        assert "font-weight: 600" not in rule
        assert "font-weight: 700" not in rule
    # Процент — приглушённым цветом, не насыщенным красным/синим тоном
    # отклонения: это уже несёт заливка самой плитки.
    assert "var(--text-500)" in percent_rule or "var(--text-600)" in percent_rule
    assert "var(--red)" not in percent_rule
    assert "var(--heat-savings)" not in percent_rule


def test_adjacent_sections_cards_get_extra_breathing_room(tmp_path):
    # «Стоимость по разделам» и «Средние показатели по объектам» — соседние
    # карточки с одним и тем же классом ячейки (.sections-value); без
    # разницы в оформлении (тепловая карта у первой, не у второй) стык между
    # ними легко принять за ещё одну строку первой таблицы, что и произошло
    # на практике.
    app = create_app(tmp_path)
    client = app.test_client()

    css = client.get("/static/style.css").get_data(as_text=True)
    rule = css.split(".sections-card + .sections-card {", 1)[1].split("}", 1)[0]

    assert re.search(r"margin-top:\s*\d+px;", rule)


def test_project_columns_have_a_fixed_width(tmp_path):
    # table-layout: fixed делит остаток ширины между колонками поровну,
    # ориентируясь на первую строку (заголовок), а той нечем подсказать
    # браузеру, сколько реально нужно плитке тепловой карты в теле таблицы.
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(tmp_path, "ПроектА", [("6. Фасадные работы", 1_000_000.0)])
    b = _project_with_offer(tmp_path, "ПроектБ", [("6. Фасадные работы", 1_500_000.0)])

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)
    assert 'class="sections-project-col"' in body

    css = client.get("/static/style.css").get_data(as_text=True)
    rule = css.split(".sections-project-col {", 1)[1].split("}", 1)[0]
    assert re.search(r"width:\s*\d+px;", rule)


def test_compare_page_heatmap_supports_more_than_two_projects(tmp_path):
    # 3+ проектов — просто ещё колонки после базовой, каждая со своей
    # заливкой относительно того же базового проекта (первого в списке).
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(tmp_path, "База", [("6. Фасадные работы", 1_000_000.0)])
    b = _project_with_offer(tmp_path, "Дороже", [("6. Фасадные работы", 1_500_000.0)])
    c = _project_with_offer(tmp_path, "Дешевле", [("6. Фасадные работы", 500_000.0)])

    body = client.get(f"/compare?slug={a}&slug={b}&slug={c}").get_data(as_text=True)

    assert "--heat-bg: color-mix(in srgb, var(--red) 40.0%, transparent);" in body
    assert "--heat-bg: color-mix(in srgb, var(--heat-savings) 40.0%, transparent);" in body


def test_compare_page_has_no_section_table_without_estimates(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "БезСметы", total_area_sqm=1000.0)

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    assert "Стоимость по разделам" not in body


def test_compare_page_shows_the_averages_table(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "Проект", [("6. Фасадные работы", 3_000_000.0)],
        contract_price_rub=5_000_000.0,
    )

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    assert "Средние показатели по объектам" in body
    assert "3 000" in body           # 3 000 000 ₽ / 1 000 м²
    assert "5 000 000" in body       # средняя цена по договору
    assert "Средняя стоимость по видам работ" in body


def test_the_averages_table_splits_into_rows_by_general_contractor(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(
        tmp_path, "А", [], general_contractor="ООО «АНТТЕК»",
    )
    b = _project_with_offer(
        tmp_path, "Б", [], general_contractor="ООО «ГЭС»",
    )

    body = client.get(
        f"/compare?slug={a}&slug={b}&avg_group=contractor",
    ).get_data(as_text=True)

    assert "ООО «АНТТЕК»" in body
    assert "ООО «ГЭС»" in body


# --- сравнение объекта со средним по классу ---

def test_compare_vs_average_page_lists_every_loaded_project_in_the_picker(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "ПроектА")
    _make_project_with_passport(tmp_path, "ПроектБ")

    body = client.get("/compare/vs-average").get_data(as_text=True)

    assert "ПроектА" in body
    assert "ПроектБ" in body


def test_compare_vs_average_shows_the_class_comparison_for_the_chosen_project(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(
        tmp_path, "Проспект мира", [("6. Фасадные работы", 1_500_000.0)],
        building_class="Бизнес",
    )
    _project_with_offer(
        tmp_path, "Б", [("6. Фасадные работы", 1_000_000.0)], building_class="Бизнес",
    )
    # Другой класс — не должен попасть в среднее по «Бизнесу».
    _project_with_offer(
        tmp_path, "В", [("6. Фасадные работы", 10_000_000.0)], building_class="Комфорт",
    )

    body = client.get(f"/compare/vs-average?slug={a}").get_data(as_text=True)

    assert "против среднего по классу «Бизнес»" in body
    assert "1 500 ₽/м²" in body   # свой показатель — 1 500 000 / 1000
    assert "1 000 ₽/м²" in body   # средний по перам (только "Б", не "В")
    assert "+50,0 %" in body


def test_compare_vs_average_shows_a_chart_canvas_below_the_tables(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(
        tmp_path, "Проспект мира", [("6. Фасадные работы", 1_500_000.0)],
        building_class="Бизнес",
    )
    _project_with_offer(
        tmp_path, "Б", [("6. Фасадные работы", 1_000_000.0)], building_class="Бизнес",
    )

    body = client.get(f"/compare/vs-average?slug={a}").get_data(as_text=True)

    assert "Стоимость за м²" in body
    assert 'id="class-average-chart"' in body

    match = re.search(
        r'<script id="class-average-chart-data" type="application/json">(.*?)</script>',
        body, re.DOTALL,
    )
    assert match is not None
    chart_data = json.loads(match.group(1))
    assert chart_data["own_name"] == "Проспект мира"
    count = len(chart_data["labels"])
    assert count >= 1
    assert len(chart_data["peer_pct"]) == count
    assert len(chart_data["own_pct"]) == count
    assert len(chart_data["deviation_pct"]) == count


def test_compare_vs_average_chart_starts_collapsed_behind_a_button(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(
        tmp_path, "Проспект мира", [("6. Фасадные работы", 1_500_000.0)],
        building_class="Бизнес",
    )
    _project_with_offer(
        tmp_path, "Б", [("6. Фасадные работы", 1_000_000.0)], building_class="Бизнес",
    )

    body = client.get(f"/compare/vs-average?slug={a}").get_data(as_text=True)

    panel = re.search(
        r'<div class="compare-chart-wrap"[^>]*id="compare-chart-panel"[^>]*>', body,
    )
    assert panel is not None
    assert "hidden" in panel.group()
    assert 'class="btn btn-secondary chart-toggle-btn"' in body
    assert 'aria-controls="compare-chart-panel"' in body


def test_compare_vs_average_explains_when_the_object_has_no_class(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "БезКласса", building_class=None)

    body = client.get(f"/compare/vs-average?slug={slug}").get_data(as_text=True)

    assert "не указан класс дома" in body


def test_compare_vs_average_explains_when_there_are_no_peers_of_the_class(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Одинокий", building_class="Элит")

    body = client.get(f"/compare/vs-average?slug={slug}").get_data(as_text=True)

    assert "нет ни одного того же класса" in body


def test_compare_vs_average_page_offers_a_pdf_download_only_with_data(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(
        tmp_path, "А", [("6. Фасадные работы", 1_500_000.0)], building_class="Бизнес",
    )
    _project_with_offer(
        tmp_path, "Б", [("6. Фасадные работы", 1_000_000.0)], building_class="Бизнес",
    )
    lonely = _make_project_with_passport(tmp_path, "Одинокий", building_class="Элит")

    with_data = client.get(f"/compare/vs-average?slug={a}").get_data(as_text=True)
    without_data = client.get(f"/compare/vs-average?slug={lonely}").get_data(as_text=True)
    no_selection = client.get("/compare/vs-average").get_data(as_text=True)

    assert "Сохранить в PDF" in with_data
    assert "Сохранить в PDF" not in without_data
    assert "Сохранить в PDF" not in no_selection


def test_compare_vs_average_pdf_returns_a_pdf_file(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(
        tmp_path, "А", [("6. Фасадные работы", 1_500_000.0)], building_class="Бизнес",
    )
    _project_with_offer(
        tmp_path, "Б", [("6. Фасадные работы", 1_000_000.0)], building_class="Бизнес",
    )

    resp = client.get(f"/compare/vs-average/pdf?slug={a}")

    assert resp.status_code == 200
    assert resp.mimetype == "application/pdf"
    assert resp.data.startswith(b"%PDF")


def test_compare_vs_average_pdf_redirects_without_a_valid_selection(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    lonely = _make_project_with_passport(tmp_path, "Одинокий", building_class="Элит")

    no_slug = client.get("/compare/vs-average/pdf")
    no_peers = client.get(f"/compare/vs-average/pdf?slug={lonely}")

    assert no_slug.status_code == 302
    assert no_peers.status_code == 302


def test_investor_summary_shows_estimate_signed_and_predicted_from_master_import(tmp_path):
    # No smeta.xlsx, udorozhanie.xlsx or predicted_increase.xlsx for this
    # project at all — everything on this page should still come from the
    # portfolio Excel import (ДГП for the смета baseline, «ИТОГО ДС» for
    # подписанное удорожание, «Предполагаемое ДС» for прогнозируемое),
    # exactly as it already does on the project's own page.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "ИзExcelСводка", [{
        "number": "8", "label": "Фасад",
        "values": {
            "Объем": 500.0, "ДГП": 10_000_000.0,
            "ИТОГО ДС": 11_000_000.0, "Предполагаемое ДС": 12_000_000.0,
        },
    }])

    body = client.get("/investors").get_data(as_text=True)

    from app import passport as passport_module
    assert passport_module.format_number(10_000_000.0) in body   # смета
    assert passport_module.format_number(11_000_000.0) in body   # подписанное
    assert passport_module.format_number(12_000_000.0) in body   # прогнозируемое


_OTHER_CONTRACTS_ROW = {
    "number": "8", "label": "Фасад",
    "values": {
        "Объем": 500.0, "ДГП": 10_000_000.0, "Прочие прямые договора": 3_000_000.0,
        "ИТОГО ДС": 1_000_000.0, "Предполагаемое ДС": 2_000_000.0,
    },
}


_OTHER_CONTRACTS_COLUMNS = (
    "Объем", "ДГП", "Прочие прямые договора", "ИТОГО ДС", "Предполагаемое ДС",
)


def test_investor_summary_shows_other_contracts_and_counts_them_in_the_total(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _apply_master_import_with_rows(
        tmp_path, "СПрочими", [_OTHER_CONTRACTS_ROW], columns=_OTHER_CONTRACTS_COLUMNS,
    )

    body = client.get("/investors").get_data(as_text=True)

    from app import passport as passport_module
    assert "Прочие прямые договора" in body
    assert f"{passport_module.format_number(10_000_000)} ₽" in body   # смета — без прочих
    assert f"{passport_module.format_number(3_000_000)} ₽" in body    # прочие прямые договора
    assert f"{passport_module.format_number(16_000_000)} ₽" in body   # итог: 10 + 3 + 1 + 2
    # 3 млн удорожания на базу 13 млн, а не на 10.
    assert "+23,1" in body


def test_investor_summary_pdf_builds_with_other_contracts(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(
        tmp_path, "СПрочими", [_OTHER_CONTRACTS_ROW], columns=_OTHER_CONTRACTS_COLUMNS,
    )

    whole = client.get("/investors/pdf")
    one = client.get(f"/investors/pdf?slug={slug}")

    assert whole.status_code == 200 and whole.data.startswith(b"%PDF")
    assert one.status_code == 200 and one.data.startswith(b"%PDF")


def test_project_page_shows_other_contracts_in_their_own_accordion(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(
        tmp_path, "СПрочими", [_OTHER_CONTRACTS_ROW], columns=_OTHER_CONTRACTS_COLUMNS,
    )

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    from app import passport as passport_module
    assert "<span>Прочие прямые договора</span>" in body
    panel = body[body.index("<span>Прочие прямые договора</span>"):body.index("<span>Удорожание объекта</span>")]
    assert passport_module.format_number(3_000_000.0) in panel
    assert "Фасад" in panel


def test_project_page_has_no_other_contracts_accordion_without_such_a_column(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "БезПрочих", [{
        "number": "8", "label": "Фасад", "values": {"Объем": 500.0, "ДГП": 10_000_000.0},
    }])

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "<span>Прочие прямые договора</span>" not in body


def test_kp_analysis_page_offers_the_upload_form(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    body = client.get("/kp-analysis").get_data(as_text=True)

    assert "Анализ КП" in body
    assert 'name="offer_file"' in body
    assert 'name="building_class"' in body
    assert 'name="area"' in body


def test_kp_analysis_link_is_in_the_sidebar(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    body = client.get("/").get_data(as_text=True)

    assert 'href="/kp-analysis"' in body


def test_investor_summary_page_offers_to_save_the_pdf(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "Тест")

    body = client.get("/investors").get_data(as_text=True)

    assert "Сохранить в PDF" in body
    assert "/investors/pdf" in body


def test_investor_summary_page_marks_completed_projects(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "Готовый", completed=True)
    _make_project_with_passport(tmp_path, "Строится", completed=False)

    body = client.get("/investors").get_data(as_text=True)

    assert "Завершённые" in body
    assert 'data-completed="1"' in body
    assert 'data-completed="0"' in body


def test_investor_summary_page_has_a_totals_row_for_completed_projects_too(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "Готовый", completed=True)
    _make_project_with_passport(tmp_path, "Строится", completed=False)

    body = client.get("/investors").get_data(as_text=True)

    assert 'data-total-for="all"' in body
    assert 'data-total-for="completed"' in body
    # The completed-only totals row starts hidden — only "Все объекты" is
    # shown until the picker is switched to "Завершённые".
    assert re.search(r'<tr data-total-for="completed" hidden>', body)


def test_investor_summary_pdf_returns_a_pdf_file(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "Тест")

    resp = client.get("/investors/pdf")

    assert resp.status_code == 200
    assert resp.mimetype == "application/pdf"
    assert resp.data.startswith(b"%PDF")


def test_investor_summary_pdf_redirects_when_there_are_no_projects(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.get("/investors/pdf")

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/investors")


def _pdf_text(pdf_bytes):
    import pdfplumber

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def test_investor_summary_pdf_with_a_selected_object_matches_the_filtered_screen(tmp_path):
    # PDF повторяет то, что сейчас на экране: с ?slug= — тот один объект,
    # без строки «Итого», и следом та же карточка деталей.
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(tmp_path, "Левый", [("8. Кровля", 100.0)])
    _project_with_offer(tmp_path, "Правый", [("8. Кровля", 100.0)])
    _upload_increase(client, a, _increase_bytes([("Кровля", 100.0, 130.0)]))

    resp = client.get(f"/investors/pdf?slug={a}")
    text = _pdf_text(resp.data)

    assert resp.status_code == 200
    assert "Левый: смета и удорожание" in text
    assert "Правый" not in text
    assert "из 2" not in text


def test_investor_summary_pdf_ignores_an_unknown_slug(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _project_with_offer(tmp_path, "Левый", [("8. Кровля", 100.0)])
    _project_with_offer(tmp_path, "Правый", [("8. Кровля", 100.0)])

    resp = client.get("/investors/pdf?slug=нет-такого")
    text = _pdf_text(resp.data)

    assert resp.status_code == 200
    assert "Левый" in text
    assert "Правый" in text
    assert "из 2" in text


def test_investor_summary_has_a_hidden_detail_panel_per_object(tmp_path):
    # Панель под таблицей — про смету, итоговую стоимость и подорожавшие
    # разделы одного объекта, поэтому спрятана, пока в фильтре не выбран
    # именно он.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Объект", [("8. Кровля", 100.0)])
    _upload_increase(client, slug, _increase_bytes([("Кровля", 100.0, 130.0)]))

    body = client.get("/investors").get_data(as_text=True)

    assert f'<div class="card investor-detail" data-slug="{slug}" hidden>' in body
    assert "Смета → итоговая стоимость" in body
    assert "Разделы сметы, которые дорожают" in body


def test_investor_summary_detail_lists_only_sections_that_got_dearer(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "Объект", [("8. Кровля", 100.0), ("6. Фасадные работы", 100.0)],
    )
    _upload_predicted_increase(
        client, slug,
        _predicted_increase_bytes([("Кровля", 30.0), ("Фасадные работы", -10.0)]),
    )

    body = client.get("/investors").get_data(as_text=True)
    detail = body[body.index('class="card investor-detail"'):]

    assert "Кровли" in detail
    assert "Фасад" not in detail.split("</table>")[0]
    assert "130 ₽" in detail
    assert "+30,0 %" in detail


def test_investor_summary_detail_offers_a_table_chart_toggle_with_raw_numbers(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "Объект", [("8. Кровля", 100.0), ("6. Фасадные работы", 100.0)],
    )
    _upload_predicted_increase(
        client, slug,
        _predicted_increase_bytes([("Кровля", 30.0), ("Фасадные работы", -10.0)]),
    )

    body = client.get("/investors").get_data(as_text=True)
    detail = body[body.index('class="card investor-detail"'):]

    assert 'data-sections-view="table"' in detail
    assert 'data-sections-view="chart"' in detail
    assert f'id="waterfall-{slug}-data"' in detail
    payload_start = detail.index(f'waterfall-{slug}-data" type="application/json">')
    payload = detail[payload_start:detail.index("</script>", payload_start)]
    data = json.loads(payload.split(">", 1)[1])

    assert [group["name"] for group in data["groups"]] == ["Кровли"]
    group = data["groups"][0]
    assert group["bases"] == [{"label": "Смета", "value": 100.0}]
    assert group["deltas"][0]["delta"] is None  # подписанного файла нет
    assert group["deltas"][1]["delta"] == 30.0  # прогнозируемое


def test_investor_summary_detail_says_when_there_is_no_increase_file(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _project_with_offer(tmp_path, "БезУдорожания", [("8. Кровля", 100.0)])

    body = client.get("/investors").get_data(as_text=True)
    detail = body[body.index('class="card investor-detail"'):]

    assert "Не загружен ни файл удорожания, ни файл прогнозируемого удорожания." in detail


def test_investor_summary_detail_lists_sections_from_a_signed_file_without_a_predicted_one(tmp_path):
    # Как объект Veer: файл удорожания загружен, прогнозируемого — нет.
    # Карточка деталей должна всё равно показать подорожавший раздел.
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(tmp_path, "Слева", [("8. Кровля", 100.0)])
    _upload_increase(client, a, _increase_bytes([("Кровля", 100.0, 130.0)]))

    body = client.get("/investors").get_data(as_text=True)
    detail = body[body.index('class="card investor-detail"'):]

    assert "Кровли" in detail
    assert "130 ₽" in detail
    assert "+30,0 %" in detail


def test_investor_summary_detail_shows_the_estimate_vs_total_bar(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Объект", [("8. Кровля", 100.0)])
    _upload_increase(client, slug, _increase_bytes([("Кровля", 100.0, 130.0)]))

    body = client.get("/investors").get_data(as_text=True)
    detail = body[body.index('class="card investor-detail"'):]

    assert "delta-value" in detail
    assert "+30 ₽" in detail


def test_section_table_corrections_are_off_by_default(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "Проект", [("6. Фасадные работы", 1_200_000.0)], year_signed="2020",
    )

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    assert "1 200" in body


def test_section_table_applies_inflation_from_the_address(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "Проект", [("6. Фасадные работы", 1_000_000.0)], year_signed="2024",
    )

    body = client.get(
        f"/compare?slug={slug}&inflation_on=1&inflation=10&year=2026"
    ).get_data(as_text=True)

    assert "1 210" in body          # 1 000 × 1,1²


def test_section_table_applies_vat_from_the_address(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "Проект", [("6. Фасадные работы", 1_200_000.0)], year_signed="2025",
    )

    body = client.get(f"/compare?slug={slug}&vat_mode=custom&vat=22").get_data(as_text=True)

    assert "1 220" in body          # 1 200 × 122/120


def test_section_table_strips_vat_to_the_net_amount_in_the_net_of_vat_mode(tmp_path):
    # The "без НДС" scenario — its own radio value, not a 0 typed into the
    # "единая ставка" figure. A project signed in 2025 defaults to the
    # pre-2026 20% rate (see passport.VAT_RATE_CHANGE_YEAR). Shown per m²
    # like the sibling test above (the fixture's 1 000 m² makes that read
    # the same as the raw total here), net-of-VAT works out to 1 000.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "Проект", [("6. Фасадные работы", 1_200_000.0)], year_signed="2025",
    )

    body = client.get(f"/compare?slug={slug}&vat_mode=net").get_data(as_text=True)

    assert "1 000" in body          # 1 200 ₽/м² × 100/120


def test_section_table_marks_a_project_whose_year_is_unknown(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "Проект", [("6. Фасадные работы", 1_000_000.0)], year_signed=None,
    )

    body = client.get(
        f"/compare?slug={slug}&inflation_on=1&inflation=10"
    ).get_data(as_text=True)

    assert "без поправки на инфляцию" in body


def test_compare_page_shows_the_pair_cards(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(
        tmp_path, "Левый", [("6. Фасадные работы", 1_000_000_000.0)],
        contract_price_rub=1_000_000_000.0,
    )
    b = _project_with_offer(
        tmp_path, "Правый", [("6. Фасадные работы", 2_000_000_000.0)],
        contract_price_rub=2_000_000_000.0,
    )

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    assert "Сравнение двух объектов" in body
    assert "Цена работ по договору" in body
    assert "1 000 000 000 ₽" in body
    assert "2 000 000 000 ₽" in body
    assert "+100,0 %" in body
    assert "Дельта по разделам" in body
    delta_heading = body.index("Дельта по разделам")
    delta_row = body.index('class="delta-row"', delta_heading)
    toggle = body.index("sections-collapse-toggle", delta_heading)
    assert delta_heading < toggle < delta_row


def test_compare_page_offers_a_waterfall_view_of_the_section_delta(tmp_path):
    # По разделам остаётся видом по умолчанию — накопительно добавлен
    # рядом переключателем, та же pair.sections, без пересчёта на сервере.
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(
        tmp_path, "Левый", [("6. Фасадные работы", 100_000.0), ("8. Кровля", 50_000.0)],
    )
    b = _project_with_offer(
        tmp_path, "Правый", [("6. Фасадные работы", 300_000.0), ("8. Кровля", 40_000.0)],
    )

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    assert 'data-sections-view="bars"' in body
    assert 'data-sections-view="waterfall"' in body
    assert 'id="pair-sections-waterfall"' in body
    assert 'data-sections-panel="bars"' in body
    assert 'data-sections-panel="waterfall"' in body

    match = re.search(
        r'<script id="pair-sections-waterfall-data" type="application/json">(.*?)</script>',
        body, re.DOTALL,
    )
    assert match is not None
    payload = json.loads(match.group(1))
    assert payload["right_name"] == "Правый"
    assert [row["key"] for row in payload["rows"]] == ["facade", "roof"]
    # 190 ₽/м² — та же сумма, что и в comparison.py::build_pair_cards.
    assert payload["total_display"] == "+190 ₽/м²"


def test_the_pair_can_be_chosen_from_the_page(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slugs = [
        _project_with_offer(tmp_path, f"П{i}", [("6. Фасадные работы", i * 1_000_000_000.0)],
                            contract_price_rub=i * 1_000_000_000.0)
        for i in (1, 2, 3)
    ]
    query = "&".join(f"slug={slug}" for slug in slugs)

    body = client.get(f"/compare?{query}&left={slugs[0]}&right={slugs[2]}").get_data(as_text=True)

    assert "3 000 000 000 ₽" in body
    assert "+200,0 %" in body


def test_one_project_alone_gets_no_pair_cards(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Один", [("6. Фасадные работы", 1.0)])

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    # Блок пары на самой странице; одноимённый пункт меню слева — не он.
    assert 'id="compare-pair"' not in body


# --- удорожание объекта ----------------------------------------------------

def _increase_bytes(rows, *, header_row=1):
    """Файл удорожания той же формы, что настоящий: названия работ — в столбце
    без заголовка, деньги — под «было» и «стало»."""
    wb = Workbook()
    ws = wb.active
    ws.cell(row=header_row, column=3, value="было")
    ws.cell(row=header_row, column=4, value="стало")
    for offset, (name, was, now) in enumerate(rows):
        row = header_row + 1 + offset
        ws.cell(row=row, column=1, value=offset + 1)
        ws.cell(row=row, column=2, value=name)
        ws.cell(row=row, column=3, value=was)
        ws.cell(row=row, column=4, value=now)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _upload_increase(client, slug, data, filename="udorozhanie.xlsx"):
    return client.post(
        f"/projects/{slug}/cost-increase",
        data={"cost_increase_file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
    )


# --- справка по объекту в PDF -----------------------------------------------

def test_the_project_page_offers_to_save_the_pdf_summary(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Сохранить справку в PDF" in body


def test_the_project_pdf_route_returns_a_pdf(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    resp = client.get(f"/projects/{slug}/pdf")

    assert resp.status_code == 200
    assert resp.data.startswith(b"%PDF")


def test_the_project_pdf_filename_includes_the_project_name(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Nicole 1")

    resp = client.get(f"/projects/{slug}/pdf")

    disposition = resp.headers["Content-Disposition"]
    assert 'filename="spravka_obekta_Nicole_1.pdf"' in disposition
    assert "filename*=UTF-8''spravka_obekta_Nicole_1.pdf" in disposition


def test_the_project_pdf_filename_falls_back_to_ascii_for_a_cyrillic_name(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Проспект Мира")

    resp = client.get(f"/projects/{slug}/pdf")

    disposition = resp.headers["Content-Disposition"]
    assert 'filename="spravka_obekta.pdf"' in disposition
    assert "filename*=UTF-8''spravka_obekta_%D0%9F%D1%80%D0%BE%D1%81%D0%BF%D0%B5%D0%BA%D1%82_%D0%9C%D0%B8%D1%80%D0%B0.pdf" in disposition


def test_the_project_pdf_for_an_unknown_project_is_not_found(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = client.get("/projects/нет-такого/pdf")

    assert resp.status_code == 404


def test_the_project_pdf_route_works_with_estimate_and_increase(tmp_path):
    slug = _project_with_offer(tmp_path, "Тест", [("8. Кровля", 1_000_000.0)])
    app = create_app(tmp_path)
    client = app.test_client()
    _upload_increase(client, slug, _increase_bytes([("Кровля", 1_100_000.0, 1_300_000.0)]))

    resp = client.get(f"/projects/{slug}/pdf")

    assert resp.status_code == 200
    assert resp.data.startswith(b"%PDF")


def test_the_project_page_offers_to_upload_a_cost_increase_file(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Удорожание объекта" in body
    assert "Загрузить файл удорожания" in body


def test_an_uploaded_cost_increase_file_shows_a_percentage_per_kind_of_work(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    resp = _upload_increase(client, slug, _increase_bytes([
        ("Устройство гидроизоляции подземной части здания", 110099464.84, 123439548.48),
        ("Кровля", 145926597.99, 145926597.99),
    ]))

    assert resp.status_code == 302
    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "Гидроизоляция подземной части" in body
    assert "+12,1 %" in body
    assert "+13 340 083.64" in body
    # Кровля не сдвинулась — и это видно как «0 %», а не как «+0,0 %».
    assert "0 %" in body
    assert "Заменить файл удорожания" in body


def test_the_two_vis_rows_are_shown_as_one_line_of_engineering_systems(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    _upload_increase(client, slug, _increase_bytes([
        ("ВИС - механические системы", 1120700487.64, 1120700487.64),
        ("ВИС - Электрические и слаботочные системы", 819317798.55, 819317798.55),
    ]))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "1 940 018 286.19" in body
    # Одна строка, а не две: суммы отдельных «ВИС» на странице нет.
    assert "1 120 700 487.64" not in body


def test_work_that_was_not_in_the_estimate_is_shown_as_new_work(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    _upload_increase(client, slug, _increase_bytes([("Благоустройство, дороги", 0, 207987892.97)]))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "новые работы" in body
    assert "+207 987 892.97" in body


def test_uploading_a_newer_cost_increase_file_replaces_the_previous_one(tmp_path):
    # Файл накопительный: в новой версии уже учтено всё, что было в прежней,
    # поэтому она её заменяет, а не дополняет.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    _upload_increase(client, slug, _increase_bytes([("Кровля", 100.0, 110.0)]))
    _upload_increase(client, slug, _increase_bytes([("Кровля", 100.0, 130.0)]))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "+30,0 %" in body
    assert "+10,0 %" not in body


def test_an_unreadable_cost_increase_file_is_refused_and_the_old_one_kept(tmp_path):
    # Замена, которая не удалась, не должна оставлять человека вообще без
    # удорожания: прежний файл на месте, а сказано ровно то, что произошло.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")
    _upload_increase(client, slug, _increase_bytes([("Кровля", 100.0, 110.0)]))

    resp = _upload_increase(client, slug, _valid_zip_with_wrong_contents())

    assert resp.status_code == 302
    assert "increase=unreadable" in resp.headers["Location"]
    body = client.get(f"/projects/{slug}?increase=unreadable").get_data(as_text=True)
    assert "Прежний файл оставлен на месте" in body
    assert "+10,0 %" in body


def test_a_cost_increase_file_without_the_money_columns_is_refused(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    wb = Workbook()
    wb.active.append(["Раздел", "Сумма"])
    wb.active.append(["Кровля", 100])
    buf = io.BytesIO()
    wb.save(buf)

    resp = _upload_increase(client, slug, buf.getvalue())

    assert "increase=unreadable" in resp.headers["Location"]


def test_a_cost_increase_file_in_the_wrong_format_is_refused(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    resp = _upload_increase(client, slug, b"whatever", filename="udorozhanie.pdf")

    assert "increase=format" in resp.headers["Location"]
    body = client.get(f"/projects/{slug}?increase=format").get_data(as_text=True)
    assert "должен быть в формате .xlsx" in body


def test_an_oversized_cost_increase_file_is_refused(tmp_path):
    from app import routes

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    resp = _upload_increase(client, slug, b"x" * (routes.MAX_COST_INCREASE_SIZE + 1))

    assert "increase=too_big" in resp.headers["Location"]


def test_uploading_a_cost_increase_file_to_an_unknown_project_is_not_found(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = _upload_increase(client, "нет-такого", _increase_bytes([("Кровля", 1.0, 2.0)]))

    assert resp.status_code == 404


# --- прогнозируемое удорожание объекта ---

def _upload_predicted_increase(client, slug, data, filename="predicted.xlsx"):
    return client.post(
        f"/projects/{slug}/predicted-increase",
        data={"predicted_increase_file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
    )


def test_the_project_page_offers_to_upload_a_predicted_increase_file(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Прогнозируемое удорожание объекта" in body
    assert "Загрузить файл прогнозируемого удорожания" in body


def test_an_uploaded_predicted_increase_file_shows_a_sum_per_kind_of_work(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    resp = _upload_predicted_increase(client, slug, _predicted_increase_bytes([
        ("Фасад", 7753581), ("Ж/Б конструкции", 97736329),
    ]))

    assert resp.status_code == 302
    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "Фасад" in body
    assert "7 753 581" in body
    assert "Монолит + МК" in body
    assert "97 736 329" in body
    assert "Заменить файл прогнозируемого удорожания" in body


def test_uploading_a_newer_predicted_increase_file_replaces_the_previous_one(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    _upload_predicted_increase(client, slug, _predicted_increase_bytes([("Фасад", 100)]))
    _upload_predicted_increase(client, slug, _predicted_increase_bytes([("Фасад", 300)]))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "300" in body


def test_an_unreadable_predicted_increase_file_is_refused_and_the_old_one_kept(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")
    _upload_predicted_increase(client, slug, _predicted_increase_bytes([("Фасад", 100)]))

    resp = _upload_predicted_increase(client, slug, _valid_zip_with_wrong_contents())

    assert resp.status_code == 302
    assert "predicted_increase=unreadable" in resp.headers["Location"]
    body = client.get(
        f"/projects/{slug}?predicted_increase=unreadable"
    ).get_data(as_text=True)
    assert "Прежний файл оставлен на месте" in body
    assert "Фасад" in body


def test_a_predicted_increase_file_in_the_wrong_format_is_refused(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    resp = _upload_predicted_increase(client, slug, b"whatever", filename="predicted.pdf")

    assert "predicted_increase=format" in resp.headers["Location"]
    body = client.get(f"/projects/{slug}?predicted_increase=format").get_data(as_text=True)
    assert "должен быть в формате .xlsx" in body


def test_an_oversized_predicted_increase_file_is_refused(tmp_path):
    from app import routes

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    resp = _upload_predicted_increase(client, slug, b"x" * (routes.MAX_COST_INCREASE_SIZE + 1))

    assert "predicted_increase=too_big" in resp.headers["Location"]


def test_uploading_a_predicted_increase_file_to_an_unknown_project_is_not_found(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = _upload_predicted_increase(
        client, "нет-такого", _predicted_increase_bytes([("Фасад", 1.0)]),
    )

    assert resp.status_code == 404


def test_rows_of_the_cost_increase_file_with_no_line_in_the_report_are_not_listed_on_the_page(tmp_path):
    # A detailed file can leave hundreds of rows unmatched, and listing them
    # all turned the page into an unreadable wall of text — so unlike
    # before, an unmatched row's name is no longer printed on the page.
    # (The matched "Кровля" line still shows normally, in the table.)
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    _upload_increase(client, slug, _increase_bytes([
        ("Кровля", 100.0, 110.0),
        ("Аренда вертолётной площадки", 50.0, 60.0),
    ]))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "Кровля" in body
    assert "Аренда вертолётной площадки" not in body


def test_a_cost_increase_file_broken_after_it_was_saved_does_not_break_the_page(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")
    storage.cost_increase_path(tmp_path, slug).write_bytes(b"no longer a workbook")

    resp = client.get(f"/projects/{slug}")

    assert resp.status_code == 200
    assert "прочитать его не удалось" in resp.get_data(as_text=True)


# --- удорожание считается от сметы ------------------------------------------

def test_without_an_estimate_the_page_says_the_baseline_is_the_file_itself(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")
    _upload_increase(client, slug, _increase_bytes([("Кровля", 100.0, 110.0)]))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Смета не загружена, поэтому удорожание считается от столбца «было»" in body
    assert "Было, руб." in body


def test_with_an_estimate_the_increase_is_stalo_against_the_estimate(tmp_path):
    # Ровно то правило, ради которого всё это и делается: база — смета,
    # «стало» — сколько работы стоят теперь.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Тест", [("8. Кровля", 1_000_000.0)])

    _upload_increase(client, slug, _increase_bytes([("Кровля", 1_100_000.0, 1_300_000.0)]))
    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Удорожание считается от сметы" in body
    assert "Смета, руб." in body
    # 1 300 000 против 1 000 000 по смете, а не против 1 100 000 из «было».
    assert "+300 000" in body
    assert "+30,0 %" in body
    assert "+200 000" not in body


def test_an_empty_stalo_is_taken_from_was_and_said_so(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Тест", [("8. Кровля", 1_000_000.0)])

    # Пустая ячейка, а не 0: ноль в «стало» — снятые работы, и «было» за него
    # не подставляется.
    _upload_increase(client, slug, _increase_bytes([("Кровля", 1_100_000.0, None)]))
    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "взято «было»" in body
    assert "+100 000" in body


def test_a_section_of_the_estimate_absent_from_the_file_is_shown_unchanged(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(
        tmp_path, "Тест",
        [("8. Кровля", 100.0), ("6. Фасадные работы", 3_000_000.0)],
    )

    _upload_increase(client, slug, _increase_bytes([("Кровля", 100.0, 110.0)]))
    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Фасад" in body
    assert "в файле нет данных" in body
    # И стоимость раздела осталась на месте, а не прочиталась как экономия.
    assert "3 000 000" in body
    assert "−3 000 000" not in body


def test_work_the_estimate_never_priced_reads_as_new_work(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Тест", [("8. Кровля", 100.0)])

    _upload_increase(client, slug, _increase_bytes([
        ("Кровля", 100.0, 100.0),
        ("Благоустройство, дороги", 0, 5_000_000.0),
    ]))
    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "новые работы" in body
    assert "+5 000 000" in body


def test_the_upload_is_never_refused_over_the_estimate(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Тест", [("8. Кровля", 1_000_000.0)])

    resp = _upload_increase(client, slug, _increase_bytes([("Кровля", 1_100_000.0, 1_200_000.0)]))

    assert resp.status_code == 302
    assert "increase=" not in resp.headers["Location"]
    assert storage.cost_increase_path(tmp_path, slug).exists()


def test_an_estimate_of_nothing_does_not_put_the_word_none_on_the_page(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Тест", [("8. Кровля", 0.0)])

    _upload_increase(client, slug, _increase_bytes([("Кровля", 100.0, 110.0)]))
    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "+110" in body
    assert "None" not in body


# --- страница сравнения не прыгает наверх после выбора значений -------------

def test_reload_triggering_controls_point_back_to_their_own_block(tmp_path):
    # Форма НДС/инфляции/удорожания, выбор пары объектов и вкладки группировки
    # средних все перегружают страницу через обычный GET — без якоря в адресе
    # браузер после такой перезагрузки прокручивает страницу наверх, а не туда,
    # где человек только что что-то выбрал.
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(tmp_path, "Левый", [("8. Кровля", 100.0)])
    b = _project_with_offer(tmp_path, "Правый", [("8. Кровля", 100.0)])

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    assert 'id="compare-sections"' in body
    assert 'action="/compare#compare-sections"' in body
    assert 'id="compare-averages"' in body
    assert '#compare-averages">Все объекты</a>' in body
    assert 'id="compare-pair"' in body
    assert 'action="/compare#compare-pair"' in body


# --- удорожание на странице сравнения ---------------------------------------

def _project_with_increase(root, client, name, sections, rows, **fields):
    """Проект со сметой и загруженным файлом прогнозируемого удорожания —
    без подписанного удорожания, для тестов, которым нужен только прогноз.
    ``rows`` — ``(название, сумма предполагаемого удорожания)``.
    """
    slug = _project_with_offer(root, name, sections, **fields)
    _upload_predicted_increase(client, slug, _predicted_increase_bytes(rows))
    return slug


def test_the_comparison_shows_the_increase_block(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_increase(
        tmp_path, client, "Левый", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 300_000.0)],
    )
    b = _project_with_increase(
        tmp_path, client, "Правый", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 100_000.0)],
    )

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    assert "Удорожание проектов" in body
    # Плитки: средний процент и сумма по всем проектам.
    assert "Средний % удорожания" in body
    assert "+20,0 %" in body
    assert "Удорожание по всем проектам" in body
    assert "+400 000 ₽" in body
    # Диаграмма по проектам и таблица видов работ.
    assert "Общее увеличение стоимости по проектам" in body
    assert "Виды работ, которые делают смету дороже" in body
    assert "+30,0 %" in body
    assert "+10,0 %" in body


def test_the_increase_block_combines_signed_and_predicted_increase(tmp_path):
    # Средний % здесь должен совпадать по смыслу с инвестор-сводкой: она
    # складывает подписанное и прогнозируемое удорожание в одну итоговую
    # стоимость, а не считает только прогноз без уже подписанных допников.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Один", [("8. Кровля", 1_000_000.0)])
    _upload_increase(client, slug, _increase_bytes([("Кровля", 1_000_000.0, 1_100_000.0)]))
    _upload_predicted_increase(client, slug, _predicted_increase_bytes([("Кровля", 200_000.0)]))

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    # 100 000 подписанных + 200 000 прогноза против сметы в 1 000 000 — 30 %.
    assert "+30,0 %" in body


def test_the_works_table_has_its_own_collapse_toggle(tmp_path):
    # Своя кнопка сворачивания у самой таблицы, а не у всей карточки
    # «Удорожание проектов» — плитки и диаграмма выше неё сворачиваться не
    # должны, только длинная таблица видов работ.
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_increase(
        tmp_path, client, "Левый", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 300_000.0)],
    )
    b = _project_with_increase(
        tmp_path, client, "Правый", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 100_000.0)],
    )

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    # У «Средней стоимости по видам работ» (блок средних, выше по странице)
    # тот же класс works-table — поиск таблицы должен идти от заголовка, а
    # не с начала страницы, иначе найдётся не та таблица.
    works_heading = body.index("Виды работ, которые делают смету дороже")
    table_start = body.index('class="sections-table works-table"', works_heading)
    toggle = body.index("sections-collapse-toggle", works_heading)
    assert works_heading < toggle < table_start


def test_the_works_table_says_how_often_a_kind_of_work_gets_dearer(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    # Фасад — на обоих объектах ненулевое, но ниже порога «подорожало»
    # (INCREASE_EPSILON = 1 ₽): строка остаётся в таблице частот, но
    # не считается подорожанием ни у одного из двух.
    a = _project_with_increase(
        tmp_path, client, "Левый",
        [("8. Кровля", 100.0), ("6. Фасадные работы", 100.0)],
        [("Кровля", 10.0), ("Фасадные работы", 0.5)],
    )
    b = _project_with_increase(
        tmp_path, client, "Правый",
        [("8. Кровля", 100.0), ("6. Фасадные работы", 100.0)],
        [("Кровля", 20.0), ("Фасадные работы", 0.3)],
    )

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    assert "2 из 2" in body
    assert "0 из 2" in body


def test_without_any_cost_increase_file_the_comparison_has_no_such_block(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_offer(tmp_path, "Левый", [("8. Кровля", 100.0)])
    b = _project_with_offer(tmp_path, "Правый", [("8. Кровля", 100.0)])

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    assert "Удорожание проектов" not in body


def test_a_single_project_gets_the_figures_without_a_one_bar_chart(tmp_path):
    # Одно число диаграммой не рисуют: плитки остаются, полоска по проектам —
    # нет, потому что сравнивать её не с чем.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_increase(
        tmp_path, client, "Один", [("8. Кровля", 100.0)], [("Кровля", 10.0)],
    )

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    assert "Средний % удорожания" in body
    assert "Общее увеличение стоимости по проектам" not in body


def test_a_broken_predicted_increase_file_does_not_break_the_comparison(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_increase(
        tmp_path, client, "Целый", [("8. Кровля", 100.0)], [("Кровля", 10.0)],
    )
    b = _project_with_offer(tmp_path, "Битый", [("8. Кровля", 100.0)])
    storage.predicted_increase_path(tmp_path, b).write_bytes(b"not a workbook")

    resp = client.get(f"/compare?slug={a}&slug={b}")

    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Удорожание проектов" in body
    assert "Учтены 1 из 2" in body


def test_the_pdf_carries_the_increase_block_too(tmp_path):
    # Файл показывает страницу целиком — иначе цифра на экране и цифра в файле
    # расходятся, а виновата в этом выгрузка.
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_increase(
        tmp_path, client, "Левый", [("8. Кровля", 100.0)], [("Кровля", 30.0)],
    )
    b = _project_with_increase(
        tmp_path, client, "Правый", [("8. Кровля", 100.0)], [("Кровля", 10.0)],
    )

    resp = client.get(f"/compare/pdf?slug={a}&slug={b}")

    assert resp.status_code == 200
    assert resp.data.startswith(b"%PDF")


def test_the_works_table_is_sortable_like_the_sections_one(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_increase(
        tmp_path, client, "Один", [("8. Кровля", 100.0)], [("Кровля", 10.0)],
    )

    body = client.get(f"/compare?slug={slug}").get_data(as_text=True)

    # Обработчик сортировки один на все таблицы страницы, а не только на первую.
    assert "document.querySelectorAll('.sections-table')" in body
    assert "works-table" in body


def test_everything_in_a_table_card_starts_on_the_same_line(tmp_path):
    # У карточки с таблицей боковых отступов нет — их держат ячейки. Значит
    # всё остальное, что в ней лежит, должно отодвинуться само и ровно на ту
    # же величину. Иначе плитки, подзаголовки и диаграмма блока удорожания
    # прижимаются к краю карточки, а колонки таблицы отступают, и один блок
    # читается как два, сдвинутых друг относительно друга.
    app = create_app(tmp_path)
    client = app.test_client()

    css = client.get("/static/style.css").get_data(as_text=True)
    block = css.split(".sections-card > .sections-head,", 1)[1].split("}", 1)[0]

    assert "margin-inline: var(--table-edge)" in block
    for selector in (
        ".sections-card > .adjust-form",
        ".sections-card > .stat-tiles",
        ".sections-card > .pair-subtitle",
        ".sections-card > .delta-list",
        ".sections-card > .sections-heat-legend",
    ):
        assert selector in block, selector
    # Сама таблица в этот список не входит: край она держит своими ячейками, и
    # внешний отступ сложился бы с ними вдвое.
    assert "sections-table-wrap" not in block


def test_the_works_table_keeps_the_shared_cell_padding(tmp_path):
    # Таблица удорожания стоит в сравнении рядом с таблицей стоимости по
    # разделам, и отступы в ячейках у них должны быть одни. Поэтому своих
    # отступов у неё нет вовсе — она берёт общие для .sections-table.
    import re

    app = create_app(tmp_path)
    client = app.test_client()

    css = client.get("/static/style.css").get_data(as_text=True)
    shared = css.split(".sections-table th,", 1)[1].split("{", 1)[1].split("}", 1)[0]
    works_rules = re.findall(r"\.works-table[^{]*\{([^}]*)\}", css)

    assert "padding: var(--table-pad-y) var(--table-pad-x)" in shared
    assert works_rules, "у таблицы удорожания должны быть свои правила"
    assert not any("padding" in rule for rule in works_rules)


def test_the_comparison_shows_the_increase_per_square_metre(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_increase(
        tmp_path, client, "Левый", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 300_000.0)], total_area_sqm=1000.0,
    )
    b = _project_with_increase(
        tmp_path, client, "Правый", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 100_000.0)], total_area_sqm=1000.0,
    )

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    # Плитка, отдельная диаграмма и столбец в таблице видов работ.
    assert "Удорожание на м²" in body
    assert "Удорожание на м² по проектам" in body
    assert "удорожание на м²" in body
    # 400 000 ₽ на 2000 м² — это 200 ₽/м².
    assert "+200 ₽/м²" in body
    assert "+300 ₽/м²" in body
    assert "+100 ₽/м²" in body


def test_a_project_without_an_area_leaves_the_per_metre_figures_out(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_increase(
        tmp_path, client, "С площадью", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 300_000.0)], total_area_sqm=1000.0,
    )
    b = _project_with_increase(
        tmp_path, client, "Без площади", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 100_000.0)], total_area_sqm=None,
    )

    body = client.get(f"/compare?slug={a}&slug={b}").get_data(as_text=True)

    assert "Удорожание проектов" in body
    assert "Удорожание на м²" not in body
    # Только внутри самого блока: ниже идёт сравнение двух объектов, и там
    # «₽/м²» стоит по праву — это цена работ на метр, а не удорожание.
    block = body.split("Удорожание проектов", 1)[1].split("Сравнение двух объектов", 1)[0]
    assert "₽/м²" not in block


def test_the_pdf_carries_the_per_metre_figures_too(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a = _project_with_increase(
        tmp_path, client, "Левый", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 300_000.0)], total_area_sqm=1000.0,
    )
    b = _project_with_increase(
        tmp_path, client, "Правый", [("8. Кровля", 1_000_000.0)],
        [("Кровля", 100_000.0)], total_area_sqm=1000.0,
    )

    resp = client.get(f"/compare/pdf?slug={a}&slug={b}")

    assert resp.status_code == 200
    assert resp.data.startswith(b"%PDF")


# --- заменить ДГП ------------------------------------------------------------

def _dgp_bytes_alt():
    return build_docx_bytes(document_xml(paragraphs=[
        "Общество с ограниченной ответственностью «Вектор» (ООО «Вектор»), "
        "именуемое в дальнейшем «Генподрядчик», с третьей стороны,"
    ]))


def _create_full_project(client, name):
    resp = client.post("/projects", data={
        "project_name": name,
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
        "tz_file": (io.BytesIO(_tz_bytes()), "tz.docx"),
    }, content_type="multipart/form-data")
    return resp.headers["Location"].rsplit("/", 1)[-1]


def _upload_dgp(client, slug, data, filename="dgp.docx"):
    return client.post(
        f"/projects/{slug}/dgp",
        data={"dgp_file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
    )


def test_the_passport_offers_to_replace_the_dgp(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _create_full_project(client, "Тест")

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Заменить ДГП" in body


def test_replacing_the_dgp_rebuilds_the_passport_fields(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _create_full_project(client, "Тест")

    resp = _upload_dgp(client, slug, _dgp_bytes_alt())

    assert resp.status_code == 302
    assert "dgp=" not in resp.headers["Location"]
    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "ООО «Вектор»" in body
    assert "ООО «Ромашка»" not in body


def test_a_dgp_in_the_wrong_format_is_refused(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _create_full_project(client, "Тест")

    resp = _upload_dgp(client, slug, b"whatever", filename="dgp.txt")

    assert "dgp=format" in resp.headers["Location"]
    body = client.get(f"/projects/{slug}?dgp=format").get_data(as_text=True)
    assert "формате .docx" in body


def test_an_unreadable_dgp_is_refused_and_the_old_one_kept(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _create_full_project(client, "Тест")

    resp = _upload_dgp(client, slug, _valid_zip_with_wrong_contents())

    assert "dgp=unreadable" in resp.headers["Location"]
    body = client.get(f"/projects/{slug}?dgp=unreadable").get_data(as_text=True)
    assert "Прежний ДГП оставлен на месте" in body
    # Паспорт не тронут — старый генподрядчик по-прежнему на странице.
    assert "ООО «Ромашка»" in body


def test_replacing_the_dgp_for_an_unknown_project_is_not_found(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = _upload_dgp(client, "нет-такого", _dgp_bytes_alt())

    assert resp.status_code == 404


def test_uploading_a_dgp_works_for_a_project_with_no_tz(tmp_path):
    # A project started with neither document still rebuilds its passport
    # off the ДГП alone once one is added — the ТЗ-only fields just stay
    # unset rather than the upload being refused outright.
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={"project_name": "Без ТЗ"}, content_type="multipart/form-data")
    slug = resp.headers["Location"].rsplit("/", 1)[-1]

    resp = _upload_dgp(client, slug, _dgp_bytes_alt())

    assert resp.status_code == 302
    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "ООО «Вектор»" in body
    assert "Заменить ДГП" in body
    assert "Загрузить ТЗ" in body


# --- заменить/добавить ТЗ -----------------------------------------------------

def _tz_bytes_alt():
    return build_docx_bytes(document_xml(
        tables=[[["1", "Площадь подземной части", "м2", "2 000"]]],
    ))


def _upload_tz(client, slug, data, filename="tz.docx"):
    return client.post(
        f"/projects/{slug}/tz",
        data={"tz_file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
    )


def test_the_passport_offers_to_replace_the_tz(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _create_full_project(client, "Тест")

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Заменить ТЗ" in body


def test_uploading_a_tz_for_a_project_that_had_none_fills_the_passport(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    resp = client.post("/projects", data={
        "project_name": "Без ТЗ 2",
        "dgp_file": (io.BytesIO(_dgp_bytes()), "dgp.docx"),
    }, content_type="multipart/form-data")
    slug = resp.headers["Location"].rsplit("/", 1)[-1]

    resp = _upload_tz(client, slug, _tz_bytes())

    assert resp.status_code == 302
    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "1 000" in body
    assert "Заменить ТЗ" in body


def test_replacing_the_tz_rebuilds_the_passport_fields(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _create_full_project(client, "Тест")

    resp = _upload_tz(client, slug, _tz_bytes_alt())

    assert resp.status_code == 302
    assert "tz=" not in resp.headers["Location"]
    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "2 000" in body


def test_a_tz_in_the_wrong_format_is_refused(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _create_full_project(client, "Тест")

    resp = _upload_tz(client, slug, b"whatever", filename="tz.txt")

    assert "tz=format" in resp.headers["Location"]
    body = client.get(f"/projects/{slug}?tz=format").get_data(as_text=True)
    assert "формате .docx" in body


def test_an_unreadable_tz_is_refused_and_the_old_one_kept(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _create_full_project(client, "Тест")

    resp = _upload_tz(client, slug, _valid_zip_with_wrong_contents())

    assert "tz=unreadable" in resp.headers["Location"]
    body = client.get(f"/projects/{slug}?tz=unreadable").get_data(as_text=True)
    assert "Прежний ТЗ оставлен на месте" in body


def test_uploading_tz_for_an_unknown_project_is_not_found(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = _upload_tz(client, "нет-такого", _tz_bytes_alt())

    assert resp.status_code == 404


# --- заменить смету -----------------------------------------------------------

def _upload_estimate(client, slug, data, filename="smeta.xlsx"):
    return client.post(
        f"/projects/{slug}/estimate",
        data={"estimate_file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
    )


# --- a corrupted passport.json gives one consistent, diagnosable result ---

def _corrupt_passport(tmp_path, slug):
    from app import storage
    storage.passport_path(tmp_path, slug).write_text("{not valid json", encoding="utf-8")


def test_project_page_with_a_corrupted_passport_explains_rather_than_500s(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")
    _corrupt_passport(tmp_path, slug)

    resp = client.get(f"/projects/{slug}")

    assert resp.status_code == 500
    body = resp.get_data(as_text=True)
    assert "повреждён" in body


def test_the_corrupted_project_error_page_offers_to_delete_it(tmp_path):
    from app import storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")
    _corrupt_passport(tmp_path, slug)

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "btn-delete" in body
    assert "/delete" in body

    resp = client.post(f"/projects/{slug}/delete", follow_redirects=True)
    assert resp.status_code == 200
    assert slug not in storage.list_project_slugs(tmp_path)


def test_dashboard_still_works_when_one_project_has_a_corrupted_passport(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Сломанный")
    _corrupt_passport(tmp_path, slug)

    resp = client.get("/")

    assert resp.status_code == 200


def test_the_estimate_accordion_offers_to_upload_when_there_is_none(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Загрузить смету" in body


def test_project_page_warns_about_an_unmatched_estimate_section(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Тест", [
        ("8. Кровля", 1_000_000.0),
        ("99. Содержание вертолётной площадки", 50_000.0),
    ])

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "не попал" in body
    assert "Содержание вертолётной площадки" in body


def test_project_page_has_no_warning_when_every_section_matches(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _project_with_offer(tmp_path, "Тест", [("8. Кровля", 1_000_000.0)])

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "не попал" not in body


def test_uploading_an_estimate_offers_to_replace_it_afterwards(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    resp = _upload_estimate(client, slug, _offer_bytes([("8. Кровля", 1_000_000.0)]))

    assert resp.status_code == 302
    assert "estimate=" not in resp.headers["Location"]
    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "Заменить смету" in body


def test_uploading_a_newer_estimate_replaces_the_previous_one(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")
    _upload_estimate(client, slug, _offer_bytes([("8. Кровля", 1_000_000.0)]))

    _upload_estimate(client, slug, _offer_bytes([("6. Фасадные работы", 3_000_000.0)]))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "Фасадные работы" in body
    assert "Кровля" not in body


def test_an_estimate_in_the_wrong_format_is_refused(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")

    resp = _upload_estimate(client, slug, b"whatever", filename="smeta.pdf")

    assert "estimate=format" in resp.headers["Location"]
    body = client.get(f"/projects/{slug}?estimate=format").get_data(as_text=True)
    assert "формате .xlsx" in body


def test_an_unreadable_estimate_is_refused_and_the_old_one_kept(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")
    _upload_estimate(client, slug, _offer_bytes([("8. Кровля", 1_000_000.0)]))

    resp = _upload_estimate(client, slug, _valid_zip_with_wrong_contents())

    assert "estimate=unreadable" in resp.headers["Location"]
    body = client.get(f"/projects/{slug}?estimate=unreadable").get_data(as_text=True)
    assert "Прежняя смета оставлена на месте" in body
    assert "Кровля" in body


def test_replacing_the_estimate_for_an_unknown_project_is_not_found(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()

    resp = _upload_estimate(client, "нет-такого", _offer_bytes([("8. Кровля", 1.0)]))

    assert resp.status_code == 404


def test_replacing_the_estimate_recalculates_the_cost_increase(tmp_path):
    # Удорожание считается от сметы — значит, после замены сметы цифры на
    # странице обязаны отвечать новой смете, а не той, что была при загрузке
    # файла удорожания.
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _make_project_with_passport(tmp_path, "Тест")
    _upload_estimate(client, slug, _offer_bytes([("8. Кровля", 1_000_000.0)]))
    _upload_increase(client, slug, _increase_bytes([("Кровля", 1_100_000.0, 1_300_000.0)]))
    before = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "+300 000" in before

    _upload_estimate(client, slug, _offer_bytes([("8. Кровля", 1_200_000.0)]))
    after = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "+100 000" in after
    assert "+300 000" not in after



def test_investor_summary_filters_objects_by_class_and_contractor(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "Бизнес-АНТТЕК", building_class="Бизнес",
                                general_contractor="АНТТЕК")
    _make_project_with_passport(tmp_path, "Комфорт-АНТТЕК", building_class="Комфорт",
                                general_contractor="АНТТЕК")
    _make_project_with_passport(tmp_path, "Бизнес-СУ10", building_class="Бизнес",
                                general_contractor="СУ-10")

    body = client.get("/investors?class=Бизнес&contractor=АНТТЕК").get_data(as_text=True)

    # The same «Фильтры» button and checkbox panel as on the project list,
    # instead of the old free-text search box.
    assert 'id="filter-toggle"' in body
    assert 'id="filter-panel"' in body
    assert 'id="investor-summary-search"' not in body
    # Only the table: the sidebar lists every project regardless of filter.
    table = body[body.index('id="investor-summary-table"'):]
    table = table[:table.index("</table>")]
    # Names are shown in capitals on this page, as in the sidebar.
    assert ">БИЗНЕС-АНТТЕК<" in table
    assert "КОМФОРТ-АНТТЕК" not in table
    assert "БИЗНЕС-СУ10" not in table
    # The ticked options stay ticked after the page reloads.
    assert re.search(r'name="class" value="Бизнес"\s+checked', body)


def test_investor_summary_filter_counts_the_totals_over_the_matches_only(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "А", building_class="Бизнес")
    _make_project_with_passport(tmp_path, "Б", building_class="Комфорт")
    _make_project_with_passport(tmp_path, "В", building_class="Комфорт")

    body = client.get("/investors?class=Комфорт").get_data(as_text=True)

    # «N из M» under the totals: M is the number of objects that passed the
    # filter, not all objects in the base.
    assert "из 2<" in body
    assert "из 3<" not in body


def test_investor_summary_filter_with_no_matches_says_so(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "А", building_class="Бизнес")

    body = client.get("/investors?class=Премиум").get_data(as_text=True)

    assert "Под фильтр не подошёл ни один проект" in body
    assert 'id="investor-summary-table"' not in body


def test_investor_summary_pdf_follows_the_filter(tmp_path, monkeypatch):
    from app import routes

    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "Бизнес-объект", building_class="Бизнес")
    _make_project_with_passport(tmp_path, "Комфорт-объект", building_class="Комфорт")
    seen = {}

    def fake_pdf(table, detail_row, **_options):
        seen["labels"] = [row["label"] for row in table["rows"]]
        return b"%PDF-fake"

    monkeypatch.setattr(routes.pdf_export, "build_investor_summary_pdf", fake_pdf)

    page = client.get("/investors?class=Бизнес").get_data(as_text=True)
    resp = client.get("/investors/pdf?class=Бизнес")

    assert resp.status_code == 200
    assert seen["labels"] == ["Бизнес-объект"]
    # The «Сохранить в PDF» link on the filtered page carries the same filter.
    assert re.search(r'id="investor-summary-pdf-link"\s+href="/investors/pdf\?class=', page)


def test_every_page_has_the_drawing_pencil_with_undo_and_redo(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "А")

    for url in ("/", "/investors", "/compare/select"):
        body = client.get(url).get_data(as_text=True)
        assert 'id="draw-toggle"' in body, url
        assert 'id="draw-undo"' in body, url
        assert 'id="draw-redo"' in body, url
        assert 'id="draw-clear"' in body, url
        assert "draw.js" in body, url


def test_investor_summary_has_a_total_area_column_before_the_estimate(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "А", total_area_sqm=141823.4)

    body = client.get("/investors").get_data(as_text=True)

    head = body[body.index('id="investor-summary-table"'):]
    assert head.index("Площадь по СП, м²") < head.index("Смета")
    assert "141 823" in head


def test_kp_contractor_objects_table_has_a_price_per_sqm_column():
    from pathlib import Path
    body = Path("app/templates/kp_analysis.html").read_text(encoding="utf-8")
    head = body[body.index('<th class="kp-name">Класс</th>'):]
    assert head.index("₽/м²") < head.index("Цена работ по договору")


def test_kp_contractor_objects_table_has_a_year_column():
    from pathlib import Path
    body = Path("app/templates/kp_analysis.html").read_text(encoding="utf-8")
    head = body[body.index('<th class="kp-name">Класс</th>'):]
    assert head.index("Год") < head.index("₽/м²")


# --- A later portfolio import replaces older files of the project's own -----
#
# «Форум» on the server: its own смета and удорожание were uploaded on
# 16.09, the portfolio file re-imported on 20.10 — and the сводка по
# удорожанию kept showing the September figures, since an own file used to
# win no matter how old it was.

def _make_older_than_the_import(tmp_path, slug, path):
    import os
    from app import storage

    imported = storage.master_import_path(tmp_path, slug).stat().st_mtime
    os.utime(path, (imported - 3600, imported - 3600))


_FACADE_ROW = {
    "number": "8", "label": "Фасад",
    "values": {"Объем": 500.0, "ДГП": 1_000_000.0, "ИТОГО ДС": 1_200_000.0,
               "Предполагаемое ДС": 1_300_000.0},
}


def test_a_later_import_replaces_an_older_cost_increase_file(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "ФайлСтарееИмпорта", [_FACADE_ROW])
    _upload_increase(client, slug, _increase_bytes([("Фасад", 1_000_000.0, 1_555_555.0)]))
    _make_older_than_the_import(tmp_path, slug, storage.cost_increase_path(tmp_path, slug))

    for page in (f"/projects/{slug}", "/investors"):
        body = client.get(page).get_data(as_text=True)
        assert passport_module.format_number(1_200_000.0) in body, page
        assert passport_module.format_number(555_555.0) not in body, page
        assert "прочитать его не удалось" not in body


def test_a_later_import_replaces_an_older_estimate(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "СметаСтарееИмпорта", [{
        "number": "5", "label": "Ж/Б конструкции",
        "values": {"Объем": 500.0, "ДГП": 1_000_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": None},
    }])
    path = storage.estimate_path(tmp_path, slug)
    path.write_bytes(_offer_with_concrete_quantity(321.0))
    _make_older_than_the_import(tmp_path, slug, path)

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert passport_module.format_number(500.0) in body        # объём из импорта
    assert passport_module.format_number(321.0) not in body
    assert 'class="estimate-table"' not in body                # старая смета не показана
    assert "старее" in body                                     # и сказано почему

    summary = client.get("/investors").get_data(as_text=True)
    assert passport_module.format_number(1_000_000.0) in summary


def test_an_older_own_file_still_counts_when_the_import_has_nothing_of_that_kind(tmp_path):
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "ИмпортБезУдорожания", [{
        "number": "8", "label": "Фасад",
        "values": {"Объем": 500.0, "ДГП": 1_000_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": None},
    }])
    _upload_increase(client, slug, _increase_bytes([("Фасад", 1_000_000.0, 1_555_555.0)]))
    _make_older_than_the_import(tmp_path, slug, storage.cost_increase_path(tmp_path, slug))

    body = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert passport_module.format_number(1_555_555.0) in body


# --- проверка по истории ---

def _history_class(root, rates, building_class="Бизнес"):
    return [
        _project_with_offer(
            root, f"Объект{i}", [("6. Фасадные работы", rate * 1000.0)],
            building_class=building_class,
        )
        for i, rate in enumerate(rates)
    ]


def test_the_sidebar_links_to_the_history_check(tmp_path):
    client = create_app(tmp_path).test_client()

    body = client.get("/").get_data(as_text=True)

    assert "Проверка по истории" in body
    assert 'href="/history-check"' in body


def test_history_check_flags_the_object_that_stands_out_of_its_class(tmp_path):
    client = create_app(tmp_path).test_client()
    _history_class(tmp_path, [1000, 1000, 1000, 1000, 1500])

    body = client.get("/history-check").get_data(as_text=True)

    assert "Объекты против своего класса" in body
    assert "+50,0 %" in body
    assert 'class="history-row is-alert"' in body


def test_history_check_says_so_when_a_class_has_too_few_objects(tmp_path):
    client = create_app(tmp_path).test_client()
    _history_class(tmp_path, [1000, 3000])

    body = client.get("/history-check").get_data(as_text=True)

    assert "мало объектов для сравнения" in body
    assert 'class="history-row is-alert"' not in body


def test_history_check_lists_an_object_without_a_class_among_the_data_gaps(tmp_path):
    client = create_app(tmp_path).test_client()
    _project_with_offer(tmp_path, "Безклассовый", [("6. Фасадные работы", 1_000_000.0)])

    body = client.get("/history-check").get_data(as_text=True)

    assert "Не указан класс объекта" in body
    assert "Безклассовый" in body


def test_history_check_starts_with_inflation_on_and_remembers_when_it_is_switched_off(tmp_path):
    client = create_app(tmp_path).test_client()
    _history_class(tmp_path, [1000, 1000, 1000, 1000])

    first = client.get("/history-check").get_data(as_text=True)
    switched_off = client.get("/history-check?set=1&vat_mode=own").get_data(as_text=True)

    assert 'name="inflation_on" value="1" checked' in first
    assert 'name="inflation_on" value="1" checked' not in switched_off


def test_history_check_on_an_empty_base_offers_to_create_a_project(tmp_path):
    client = create_app(tmp_path).test_client()

    response = client.get("/history-check")

    assert response.status_code == 200
    assert "Проверять пока нечего" in response.get_data(as_text=True)


def test_history_check_forecasts_a_new_object_by_work_type(tmp_path):
    client = create_app(tmp_path).test_client()
    _history_class(tmp_path, [1000, 1000, 1000, 1000, 1000])

    body = client.get(
        "/history-check?set=1&vat_mode=own&new_class=Бизнес&new_area=2 000",
    ).get_data(as_text=True)

    assert "Сколько будет стоить новый объект" in body
    assert "Итого смета" in body
    assert "Фасад" in body
    assert "2 000 000 ₽" in body      # 1000 ₽/м² × 2000 м²
    assert "Проверка на прошлых объектах" in body


def test_history_check_refuses_a_forecast_for_a_class_with_too_few_objects(tmp_path):
    client = create_app(tmp_path).test_client()
    _history_class(tmp_path, [1000, 1000])

    body = client.get(
        "/history-check?set=1&vat_mode=own&new_class=Бизнес&new_area=2000",
    ).get_data(as_text=True)

    assert "по трём" in body and "последним объектам класса" in body
    assert "Итого смета" not in body


def test_history_check_asks_for_the_area_when_it_is_not_a_number(tmp_path):
    client = create_app(tmp_path).test_client()
    _history_class(tmp_path, [1000, 1000, 1000, 1000])

    response = client.get("/history-check?set=1&new_class=Бизнес&new_area=много")

    assert response.status_code == 200
    assert "Укажите общую площадь нового объекта числом" in response.get_data(as_text=True)


def test_history_check_forecast_shows_the_cost_for_later_years_of_signing(tmp_path):
    client = create_app(tmp_path).test_client()
    _history_class(tmp_path, [1000, 1000, 1000, 1000, 1000])

    body = client.get(
        "/history-check?set=1&vat_mode=own&inflation_on=1&inflation=10&year=2025"
        "&new_class=Бизнес&new_area=1000",
    ).get_data(as_text=True)

    assert "Если договор подписать позже" in body
    assert "<th>2028</th>" in body
    assert "1 331 000 ₽" in body      # 1 000 000 × 1,1³
    # Низкий и высокий сценарии с формы убраны: одна ставка — инфляция страницы.
    assert "fc_low" not in body
    assert "низкий рост цен" not in body


def test_history_check_forecast_compares_the_new_object_with_the_nearest_one(tmp_path):
    client = create_app(tmp_path).test_client()
    _history_class(tmp_path, [1000, 1000, 1000, 1000, 1000])

    body = client.get(
        "/history-check?set=1&vat_mode=own&new_class=Бизнес&new_area=1000"
        "&new_above=800&new_concrete=600&new_facade=700",
    ).get_data(as_text=True)

    assert "1. Сравнение с ближайшим объектом класса" in body
    assert "Бетон на м² общей площади" in body
    assert "0,600" in body                      # 600 м³ на 1000 м²
    assert 'name="new_concrete"' in body and 'value="600"' in body


def test_history_check_warns_when_the_forecast_could_not_be_checked_on_the_past(tmp_path):
    client = create_app(tmp_path).test_client()
    _history_class(tmp_path, [1000, 1000, 1000])

    body = client.get(
        "/history-check?set=1&vat_mode=own&new_class=Бизнес&new_area=2000",
    ).get_data(as_text=True)

    assert "Итого смета" in body
    assert "Насколько прогноз точен, неизвестно" in body


# --- Сводка по удорожанию: один вид работ, инфляция --------------------------


_TWO_WORKS_ROWS = [
    {
        "number": "3", "label": "Устройство котлована",
        "values": {"Объем": 1.0, "ДГП": 2_000_000.0, "ИТОГО ДС": 2_500_000.0,
                   "Предполагаемое ДС": 2_700_000.0},
    },
    {
        "number": "8", "label": "Фасад",
        "values": {"Объем": 1.0, "ДГП": 10_000_000.0, "ИТОГО ДС": 11_000_000.0,
                   "Предполагаемое ДС": 12_000_000.0},
    },
]


def test_investor_summary_by_one_kind_of_work_shows_only_its_figures(tmp_path):
    from app import passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    _apply_master_import_with_rows(tmp_path, "ДваВида", _TWO_WORKS_ROWS)

    body = client.get("/investors?work=excavation").get_data(as_text=True)

    assert '<option value="excavation" selected>Устройство котлована</option>' in body
    assert f"{passport_module.format_number(2_000_000)} ₽" in body   # смета котлована
    assert f"{passport_module.format_number(2_700_000)} ₽" in body   # итог котлована
    assert f"{passport_module.format_number(10_000_000)} ₽" not in body  # фасада нет
    # Карточки «смета и удорожание» объекта по одному виду работ нет.
    assert 'class="card investor-detail"' not in body
    # PDF несёт тот же вид работ.
    assert "work=excavation" in body


def test_investor_summary_ignores_an_unknown_kind_of_work(tmp_path):
    from app import passport as passport_module

    app = create_app(tmp_path)
    client = app.test_client()
    _apply_master_import_with_rows(tmp_path, "ДваВида", _TWO_WORKS_ROWS)

    body = client.get("/investors?work=нет-такого").get_data(as_text=True)

    assert f"{passport_module.format_number(12_000_000)} ₽" in body   # смета целиком


def test_investor_summary_total_shows_the_average_per_sqm(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _apply_master_import_with_rows(tmp_path, "ДваВида", _TWO_WORKS_ROWS, total_area_sqm=1000.0)

    body = client.get("/investors?work=excavation").get_data(as_text=True)
    footer = body[body.index("<tfoot>"):body.index("</tfoot>")]

    # 2 000 000 ₽ сметы котлована на 1 000 м².
    assert ">2 000<" in footer.replace(" ", " ").replace(" ", " ")


def test_investor_summary_inflation_brings_only_the_estimate_to_this_year(tmp_path):
    from app import comparison, passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "СГодом", _TWO_WORKS_ROWS)
    path = storage.passport_path(tmp_path, slug)
    data = passport_module.load_passport(path)
    data["year_signed"] = str(comparison.default_target_year() - 1)
    passport_module.save_passport(data, path)

    body = client.get(
        "/investors?work=excavation&inflation_on=1&inflation=10"
    ).get_data(as_text=True)

    # Смета 2 млн × 1,1 = 2,2 млн; удорожание (2,5 и 2,7 млн) — как есть:
    # итог 2,2 + 2,5 + 2,7 = 7,4 млн, а не 7,2.
    assert f"{passport_module.format_number(2_200_000)} ₽" in body
    assert f"{passport_module.format_number(7_400_000)} ₽" in body
    assert "инфляция 10 %" in body


def test_investor_summary_inflation_leaves_objects_without_a_year_out_of_the_total(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _apply_master_import_with_rows(tmp_path, "БезГода", _TWO_WORKS_ROWS)

    body = client.get("/investors?inflation_on=1").get_data(as_text=True)

    assert "Без инфляции" in body
    assert "Не вошли в «Итого»" in body


def test_investor_summary_filter_keeps_the_kind_of_work(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _apply_master_import_with_rows(tmp_path, "ДваВида", _TWO_WORKS_ROWS)

    body = client.get("/investors?work=excavation").get_data(as_text=True)
    panel = body[body.index('id="filter-panel"'):]
    panel = panel[:panel.index("</form>")]

    assert '<input type="hidden" name="work" value="excavation">' in panel


def test_investor_summary_pdf_by_one_kind_of_work(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "ДваВида", _TWO_WORKS_ROWS)

    whole = client.get("/investors/pdf?work=excavation&inflation_on=1")
    one = client.get(f"/investors/pdf?work=excavation&slug={slug}")

    assert whole.status_code == 200 and whole.data.startswith(b"%PDF")
    assert one.status_code == 200 and one.data.startswith(b"%PDF")


# --- Сравнение двух объектов --------------------------------------------------


_PAIR_ROWS_A = [
    {"number": "9", "label": "Кровли",
     "values": {"Объем": 200.0, "ДГП": 200_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": None}},
    {"number": "12", "label": "Инженерные системы",
     "values": {"Объем": 1000.0, "ДГП": 30_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": None}},
]
_PAIR_ROWS_B = [
    {"number": "9", "label": "Кровли",
     "values": {"Объем": 200.0, "ДГП": 160_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": None}},
    {"number": "12", "label": "Инженерные системы",
     "values": {"Объем": 2000.0, "ДГП": 40_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": None}},
]


def _pair_objects(tmp_path):
    a = _apply_master_import_with_rows(tmp_path, "ОбъектА", _PAIR_ROWS_A, total_area_sqm=1000.0)
    b = _apply_master_import_with_rows(tmp_path, "ОбъектБ", _PAIR_ROWS_B, total_area_sqm=2000.0)
    return a, b


def test_pair_analysis_is_in_the_menu(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    _make_project_with_passport(tmp_path, "А")

    body = client.get("/").get_data(as_text=True)

    assert "Сравнение двух объектов" in body
    assert "/compare/pair" in body


def test_pair_analysis_explains_the_difference(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)

    body = client.get(f"/compare/pair?obj={a}&base={b}").get_data(as_text=True)

    # Кровля: 0,2 против 0,1 м² на м², 1 000 против 800 ₽ за м².
    assert "Кровли на 1 м² здания: 0,20 против 0,10 м²" in body
    assert "Считается на всю площадь здания" in body
    assert "«ОбъектА» дороже «ОбъектБ»" in body
    assert "Сохранить в Excel" in body


def test_pair_analysis_asks_for_two_different_objects(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a, _b = _pair_objects(tmp_path)

    same = client.get(f"/compare/pair?obj={a}&base={a}").get_data(as_text=True)
    none = client.get("/compare/pair?obj=нет-такого").get_data(as_text=True)

    assert "Выбран один и тот же объект" in same
    assert "Выберите два объекта" in none


def test_pair_analysis_exports_pdf_and_excel(tmp_path):
    import io
    import openpyxl

    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)

    pdf = client.get(f"/compare/pair/pdf?obj={a}&base={b}")
    xlsx = client.get(f"/compare/pair/xlsx?obj={a}&base={b}")
    missing = client.get("/compare/pair/pdf")

    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    assert xlsx.status_code == 200
    ws = openpyxl.load_workbook(io.BytesIO(xlsx.data)).active
    texts = [str(cell.value) for row in ws.iter_rows() for cell in row if cell.value]
    assert any("Кровли на 1 м² здания" in text for text in texts)
    assert missing.status_code == 302


def _set_contractor(root, slug, contractor):
    from app import passport as passport_module, storage

    path = storage.passport_path(root, slug)
    data = passport_module.load_passport(path)
    data["general_contractor"] = contractor
    passport_module.save_passport(data, path)


def test_pair_analysis_filter_narrows_the_object_lists(tmp_path):
    from app import project_filter

    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)
    _set_contractor(tmp_path, a, "АНТТЕК")
    _set_contractor(tmp_path, b, "ГЭС")
    key = next(k for k, field, _l, _o in project_filter.GROUPS if field == "general_contractor")

    body = client.get(f"/compare/pair?{key}=АНТТЕК").get_data(as_text=True)
    picker = body[body.index('id="pair-obj"'):body.index('id="pair-base"')]

    assert f'value="{a}"' in picker
    assert f'value="{b}"' not in picker
    assert 'id="filter-panel"' in body


def test_pair_analysis_inflation_year_is_not_the_filter_year(tmp_path):
    """Год, к которому приводится смета, — не фильтр «Год подписания»:
    отправка формы не должна сама добавлять фильтр по году и выкидывать
    выбранные объекты из списков."""
    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)

    body = client.get(
        f"/compare/pair?set=1&obj={a}&base={b}&vat_mode=custom&vat=22"
        f"&inflation=8&to_year=2026"
    ).get_data(as_text=True)
    picker = body[body.index('id="pair-obj"'):body.index('id="pair-base"')]

    assert 'name="year"' not in body[:body.index('id="filter-panel"')]
    assert 'name="to_year"' in body
    assert f'value="{a}" selected' in picker
    assert 'class="filter-chip"' not in body   # фильтр сам не появился


def test_pair_analysis_calculation_settings_fold_into_a_button(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)

    body = client.get(
        f"/compare/pair?set=1&obj={a}&base={b}&vat_mode=custom&vat=22&increase_on=1&work=roof"
    ).get_data(as_text=True)
    panel = body[body.index('id="pair-calc-panel"'):]
    from urllib.parse import quote

    reset = re.search(r'href="([^"]+)">Сбросить</a>', panel).group(1)

    assert "Расчёт: НДС 22 % · Удорожание" in body
    assert "Параметры расчёта" in panel
    # «Сбросить» убирает только параметры расчёта: объекты и вид работ — на месте.
    assert "increase_on" not in reset and "vat_mode" not in reset
    assert f"obj={quote(a)}" in reset and "work=roof" in reset


def test_pair_analysis_inflation_target_year_is_read(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)

    body = client.get(
        f"/compare/pair?set=1&obj={a}&base={b}&inflation_on=1&inflation=8&to_year=2030"
    ).get_data(as_text=True)

    assert 'name="to_year" form="pair-picker" inputmode="numeric" value="2030"' in body


def test_pair_analysis_by_one_kind_of_work(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)

    body = client.get(f"/compare/pair?obj={a}&base={b}&work=roof").get_data(as_text=True)
    xlsx = client.get(f"/compare/pair/xlsx?obj={a}&base={b}&work=roof")

    assert 'name="work" value="roof" checked' in body
    assert "Кровли на 1 м² здания" in body
    assert "Считается на всю площадь здания" not in body   # инженерные системы ушли
    assert "Итого: Кровли" in body
    assert xlsx.status_code == 200


def test_pair_analysis_by_several_kinds_of_work(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)

    body = client.get(f"/compare/pair?obj={a}&base={b}&work=roof&work=bogus").get_data(as_text=True)
    picker = body[body.index('id="pair-picker"'):body.index('pair-analysis-card')]
    both = client.get(f"/compare/pair?obj={a}&base={b}&work=roof&work=facade").get_data(as_text=True)
    pdf = client.get(f"/compare/pair/pdf?obj={a}&base={b}&work=roof&work=facade")

    # Выбор едет с формой объектов: смена объекта его не сбрасывает.
    assert '<input type="hidden" name="work" value="roof">' in picker
    assert 'id="pair-work-filter"' in body
    # Окошко видов работ меняет только их — объекты едут с ним как есть.
    work_form = body[body.index('id="pair-work-filter"'):]
    assert f'<input type="hidden" name="obj" value="{a}">' in work_form
    assert 'name="work" value="roof" checked' in both
    assert 'name="work" value="facade" checked' in both
    assert "Итого по выбранным видам работ" in both
    assert pdf.data.startswith(b"%PDF")


def test_pair_analysis_facade_has_no_duplicate_coefficient_line(tmp_path):
    import io
    import openpyxl
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    facade = [{"number": "7", "label": "Фасад",
               "values": {"Объем": None, "ДГП": 9_000_000.0, "ИТОГО ДС": None,
                          "Предполагаемое ДС": None}}]
    a = _apply_master_import_with_rows(tmp_path, "ФасадА", facade, total_area_sqm=1000.0)
    b = _apply_master_import_with_rows(tmp_path, "ФасадБ", facade, total_area_sqm=1000.0)
    for slug, value in ((a, 610.0), (b, 550.0)):
        path = storage.passport_path(tmp_path, slug)
        data = passport_module.load_passport(path)
        data[passport_module.FACADE_AREA_FIELD] = value
        passport_module.save_passport(data, path)

    body = client.get(f"/compare/pair?obj={a}&base={b}&work=facade").get_data(as_text=True)
    pdf = client.get(f"/compare/pair/pdf?obj={a}&base={b}")
    xlsx = client.get(f"/compare/pair/xlsx?obj={a}&base={b}")

    phrase = "Чем больше фасада на м² здания, тем дороже фасад в пересчёте на м²."
    assert "Коэффициент фасада за общую площадь" not in body
    assert "0,61 против 0,55" in body
    assert phrase in body
    assert pdf.data.startswith(b"%PDF")
    ws = openpyxl.load_workbook(io.BytesIO(xlsx.data)).active
    texts = [str(cell.value) for row in ws.iter_rows() for cell in row if cell.value is not None]
    assert not any("Коэффициент фасада" in text for text in texts)
    assert any(phrase in text for text in texts)


def test_pair_analysis_shows_the_rebar_coefficient_under_concrete(tmp_path):
    import io
    import openpyxl
    from app import passport as passport_module, storage

    app = create_app(tmp_path)
    client = app.test_client()
    concrete = [{"number": "5", "label": "Ж/Б конструкции",
                 "values": {"Объем": 500.0, "ДГП": 30_000_000.0, "ИТОГО ДС": None,
                            "Предполагаемое ДС": None}}]
    a = _apply_master_import_with_rows(tmp_path, "БетонА", concrete, total_area_sqm=1000.0)
    b = _apply_master_import_with_rows(tmp_path, "БетонБ", concrete, total_area_sqm=1000.0)
    for slug, value in ((a, 185.0), (b, 163.0)):
        path = storage.passport_path(tmp_path, slug)
        data = passport_module.load_passport(path)
        data["rebar_coefficient_avg"] = value
        passport_module.save_passport(data, path)

    body = client.get(f"/compare/pair?obj={a}&base={b}&work=concrete").get_data(as_text=True)
    pdf = client.get(f"/compare/pair/pdf?obj={a}&base={b}")
    xlsx = client.get(f"/compare/pair/xlsx?obj={a}&base={b}")

    assert "Коэффициент арматуры (средний), кг/м³" in body
    assert "+22 кг/м³" in body
    assert pdf.data.startswith(b"%PDF")
    ws = openpyxl.load_workbook(io.BytesIO(xlsx.data)).active
    texts = [str(cell.value) for row in ws.iter_rows() for cell in row if cell.value is not None]
    assert "Коэффициент арматуры (средний), кг/м³" in texts


# --- «С отделкой» -----------------------------------------------------------

def _finishing_row(label, amount):
    return {"number": "15", "label": label,
            "values": {"Объем": None, "ДГП": amount, "ИТОГО ДС": None, "Предполагаемое ДС": None}}


_ROOF_ONLY = {"number": "9", "label": "Кровли",
              "values": {"Объем": 100.0, "ДГП": 100_000.0, "ИТОГО ДС": None, "Предполагаемое ДС": None}}


def test_with_finishing_follows_the_estimates_mr_lines(tmp_path):
    from app import finishing

    create_app(tmp_path)
    finished = _apply_master_import_with_rows(
        tmp_path, "СОтделкой", [_ROOF_ONLY, _finishing_row("MR Base", 5_000_000.0)])
    zero = _apply_master_import_with_rows(
        tmp_path, "НульОтделки", [_ROOF_ONLY, _finishing_row("MR Ready", 0.0)])
    bare = _apply_master_import_with_rows(tmp_path, "БезОтделки", [_ROOF_ONLY])

    assert finishing.has_finishing(tmp_path, finished) is True
    assert finishing.has_finishing(tmp_path, zero) is False
    assert finishing.has_finishing(tmp_path, bare) is False
    # Второй раз — из памяти, ответ тот же.
    assert finishing.has_finishing(tmp_path, finished) is True


def test_with_finishing_is_recounted_after_a_new_import(tmp_path):
    import os
    from app import finishing, storage

    create_app(tmp_path)
    slug = _apply_master_import_with_rows(tmp_path, "Объект", [_ROOF_ONLY])
    assert finishing.has_finishing(tmp_path, slug) is False

    _apply_master_import_with_rows(
        tmp_path, "Объект", [_ROOF_ONLY, _finishing_row("SHELL & CORE", 1_000_000.0)])
    path = storage.master_import_path(tmp_path, slug)
    later = path.stat().st_mtime_ns + 10_000_000
    os.utime(path, ns=(later, later))

    assert finishing.has_finishing(tmp_path, slug) is True


def test_project_page_and_investor_summary_mark_with_finishing(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    finished = _apply_master_import_with_rows(
        tmp_path, "СОтделкой", [_ROOF_ONLY, _finishing_row("MR Base", 5_000_000.0)])
    bare = _apply_master_import_with_rows(tmp_path, "БезОтделки", [_ROOF_ONLY])

    page = client.get(f"/projects/{finished}").get_data(as_text=True)
    other = client.get(f"/projects/{bare}").get_data(as_text=True)
    summary = client.get("/investors").get_data(as_text=True)
    row = summary[summary.index(f'data-slug="{finished}"'):]
    row = row[:row.index("</tr>")]
    bare_row = summary[summary.index(f'data-slug="{bare}"'):]
    bare_row = bare_row[:bare_row.index("</tr>")]

    assert ">С отделкой</span>" in page
    assert ">С отделкой</span>" not in other
    assert ">С отделкой</span>" in row
    assert ">С отделкой</span>" not in bare_row


def test_every_filter_has_with_finishing(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    finished = _apply_master_import_with_rows(
        tmp_path, "СОтделкой", [_ROOF_ONLY, _finishing_row("MR Base", 5_000_000.0)])
    bare = _apply_master_import_with_rows(tmp_path, "БезОтделки", [_ROOF_ONLY])

    for url in ("/", "/investors", "/compare/pair"):
        body = client.get(url + "?finishing=yes").get_data(as_text=True)
        assert 'name="finishing" value="yes"' in body, url
        assert "С отделкой" in body, url

    pair = client.get("/compare/pair?finishing=yes").get_data(as_text=True)
    picker = pair[pair.index('id="pair-obj"'):pair.index('id="pair-base"')]
    assert f'value="{finished}"' in picker
    assert f'value="{bare}"' not in picker


def test_pair_analysis_links_to_the_project_and_back(tmp_path):
    import html
    from urllib.parse import quote

    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)
    pair_url = f"/compare/pair?obj={quote(a)}&base={quote(b)}&work=roof"

    body = client.get(pair_url).get_data(as_text=True)
    link = re.search(rf'href="(/projects/{re.escape(quote(a))}\?back=[^"]+)"', body).group(1)
    page = client.get(html.unescape(link)).get_data(as_text=True)
    back = re.search(r'class="btn btn-secondary back-to-pair" href="([^"]+)"', page).group(1)
    plain = client.get(f"/projects/{a}").get_data(as_text=True)
    foreign = client.get(f"/projects/{a}?back=https://example.com/").get_data(as_text=True)

    assert html.unescape(back) == pair_url
    assert "Вернуться к сравнению двух объектов" not in plain
    assert "Вернуться к сравнению двух объектов" not in foreign


# --- ЛБМ ---------------------------------------------------------------------

def _lbm_bytes(rows):
    import io
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([None, "№", "НАИМЕНОВАНИЕ", "ПРОИЗВОДИТЕЛЬ", "ЦЕНА МАТЕРИАЛА", "Ед. изм.", "КОММЕНТАРИЙ"])
    for row in rows:
        ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_project_page_lbm_upload_show_and_delete(tmp_path):
    import io

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "СЛБМ", [_ROOF_ONLY])
    first = _lbm_bytes([
        [None, "5", "Лифты"],
        [None, "5.1", "Лифты (Материалы+Работы)", None, 620_000_000, "компл", "включая работы"],
        [None, "6.1.2", "Кабель 5х35", None, 1200, "руб./м"],
    ])
    second = _lbm_bytes([
        [None, "6", "Инженерные системы"],
        [None, "6.1", "Основное оборудование электрических систем"],
        [None, "6.1.1", "Шинопровод (вся система)", "EAE", 8_301_433.58, "руб/компл"],
    ])

    empty = client.get(f"/projects/{slug}").get_data(as_text=True)
    response = client.post(f"/projects/{slug}/lbm", data={"lbm_files": [
        (io.BytesIO(first), "1.Объект_LBM_22%_01012026.xlsx"),
        (io.BytesIO(second), "2.Объект_LBM_22%_01012026.xlsx"),
    ]}, content_type="multipart/form-data")
    page = client.get(f"/projects/{slug}").get_data(as_text=True)

    assert "Загрузить файлы ЛБМ (Excel)" in empty
    assert response.status_code == 302
    assert "(2 поз. за комплект)" in page
    assert "Лифты (Материалы+Работы)" in page
    assert "Шинопровод (вся система)" in page
    assert "Основное оборудование электрических систем" in page
    assert "Кабель 5х35" not in page   # не за комплект

    client.post(f"/projects/{slug}/lbm/delete", data={"name": "1.Объект_LBM_22%_01012026.xlsx"})
    after = client.get(f"/projects/{slug}").get_data(as_text=True)
    assert "Лифты (Материалы+Работы)" not in after
    assert "Шинопровод (вся система)" in after


def test_project_page_lbm_refuses_a_file_that_is_not_lbm(tmp_path):
    import io

    app = create_app(tmp_path)
    client = app.test_client()
    slug = _apply_master_import_with_rows(tmp_path, "СЛБМ", [_ROOF_ONLY])
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.append(["Просто", "таблица"])
    buffer = io.BytesIO()
    wb.save(buffer)

    response = client.post(f"/projects/{slug}/lbm", data={"lbm_files": [
        (io.BytesIO(buffer.getvalue()), "не_лбм.xlsx"),
    ]}, content_type="multipart/form-data")
    page = client.get(response.headers["Location"]).get_data(as_text=True)

    assert "Не удалось прочитать файл ЛБМ" in page
    assert "не_лбм.xlsx" not in page


def test_pair_analysis_explains_the_material_from_lbm(tmp_path):
    import io
    import openpyxl

    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)
    files = {
        a: _lbm_bytes([
            [None, "6", "Инженерные системы"],
            [None, "6.1", "Основное оборудование электрических систем"],
            [None, "6.1.1", "Шинопровод (вся система)", "EAE", 12_000_000, "руб/компл"],
            [None, "6.1.2", "СУСС", None, 40_000_000, "руб/компл"],
        ]),
        b: _lbm_bytes([
            [None, "6", "Инженерные системы"],
            [None, "6.1", "Шинопровод", None, 8_000_000, "руб/компл"],
            [None, "6.2", "Чиллер", None, 90_000_000, "руб/компл"],
        ]),
    }
    for slug, data in files.items():
        client.post(f"/projects/{slug}/lbm", data={"lbm_files": [
            (io.BytesIO(data), "Объект_LBM_22%_01012026.xlsx"),
        ]}, content_type="multipart/form-data")

    body = client.get(f"/compare/pair?obj={a}&base={b}").get_data(as_text=True)
    xlsx = client.get(f"/compare/pair/xlsx?obj={a}&base={b}")
    pdf = client.get(f"/compare/pair/pdf?obj={a}&base={b}")

    assert body.count('class="pair-materials-title">Применяемый материал') == 1  # только инженерные системы
    assert "Применяемый материал" in body
    assert "Шинопровод" in body and "12,0 млн ₽ против 8,0 млн ₽ за компл. (+50 %)" in body
    assert "EAE у «ОбъектА»" in body
    # Есть только у одного — не сравнивается, а видно в «Проектных решениях».
    assert 'data-explain-mode="solutions"' in body
    assert "Есть только у «ОбъектА»" in body and "СУСС (усиление сотовой связи)</b>: 40,0 млн ₽ за компл." in body
    assert "Есть только у «ОбъектБ»" in body and "Холодильные машины (чиллеры)</b>: 90,0 млн ₽ за компл." in body
    # Переключатель «Расчёт | ЛБМ» в заголовке; у строки без общих материалов
    # в режиме ЛБМ — пометка, что сравнивать нечего.
    assert 'data-explain-mode="calc"' in body and 'data-explain-mode="lbm"' in body
    assert "Одинаковых материалов в ЛБМ нет." in body
    plain = client.get(f"/compare/pair?obj={a}&base={b}&work=roof").get_data(as_text=True)
    assert 'data-explain-mode="lbm"' not in plain
    assert "Одинаковых материалов в ЛБМ нет." not in plain
    texts = [str(c.value) for row in openpyxl.load_workbook(io.BytesIO(xlsx.data)).active.iter_rows()
             for c in row if c.value is not None]
    assert any("Применяемый материал:" in t and "Шинопровод" in t for t in texts)
    assert not any("Только у" in t for t in texts)            # в выгрузке — только сравнение
    assert pdf.data.startswith(b"%PDF")


def test_lbm_status_page_only_for_erokhov(tmp_path):
    import io

    app = create_app(tmp_path)
    client = app.test_client()
    filled = _apply_master_import_with_rows(tmp_path, "СЛБМ", [_ROOF_ONLY])
    _apply_master_import_with_rows(tmp_path, "БезЛБМ", [_ROOF_ONLY])
    client.post(f"/projects/{filled}/lbm", data={"lbm_files": [(io.BytesIO(_lbm_bytes([
        [None, "5", "Лифты"],
        [None, "5.1", "Лифты (Материалы+Работы)", None, 620_000_000, "компл"],
    ])), "Объект_LBM_22%_01012026.xlsx")]}, content_type="multipart/form-data")

    with client.session_transaction() as sess:
        sess["user"] = "Erokhov"
    page = client.get("/lbm-status").get_data(as_text=True)
    settings = client.get("/").get_data(as_text=True)
    with client.session_transaction() as sess:
        sess["user"] = "someone"
    other = client.get("/lbm-status")
    other_settings = client.get("/").get_data(as_text=True)

    assert "ЛБМ загружен у 1 из 2 объектов" in page
    assert "Объект_LBM_22%_01012026.xlsx" in page and "НДС 22 %" in page
    assert "не загружен" in page
    assert "Где заполнен ЛБМ" in settings
    assert other.status_code == 404
    assert "Где заполнен ЛБМ" not in other_settings


def test_pair_analysis_shows_lbm_of_one_object_when_nothing_is_shared(tmp_path):
    import io

    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)
    client.post(f"/projects/{a}/lbm", data={"lbm_files": [(io.BytesIO(_lbm_bytes([
        [None, "6", "Инженерные системы"],
        [None, "6.1", "Чиллер", None, 90_000_000, "руб/компл"],
    ])), "Объект_LBM_22%_01012026.xlsx")]}, content_type="multipart/form-data")

    body = client.get(f"/compare/pair?obj={a}&base={b}").get_data(as_text=True)

    assert 'data-explain-mode="solutions"' in body
    assert "Есть только у «ОбъектА»" in body
    assert "Применяемый материал" not in body
    assert "Одинаковых материалов в ЛБМ нет." in body


def test_pair_analysis_explanation_edited_by_hand(tmp_path):
    import io
    import openpyxl

    app = create_app(tmp_path)
    client = app.test_client()
    a, b = _pair_objects(tmp_path)
    url = f"/compare/pair?obj={a}&base={b}"
    note = {"obj": a, "base": b, "key": "roof", "mode": "calc",
            "text": "Кровля дороже: у А\nинверсионная кровля."}

    anonymous = client.post("/compare/pair/note", json=note)
    with client.session_transaction() as sess:
        sess["user"] = "someone"
    other = client.post("/compare/pair/note", json=note)
    other_page = client.get(url).get_data(as_text=True)
    with client.session_transaction() as sess:
        sess["user"] = "Erokhov"
    page_before = client.get(url).get_data(as_text=True)
    saved = client.post("/compare/pair/note", json=note)
    bad = client.post("/compare/pair/note", json={**note, "key": "нет такого"})
    page = client.get(url).get_data(as_text=True)
    swapped = client.get(f"/compare/pair?obj={b}&base={a}").get_data(as_text=True)
    xlsx = client.get(f"/compare/pair/xlsx?obj={a}&base={b}")
    pdf = client.get(f"/compare/pair/pdf?obj={a}&base={b}")
    client.post("/compare/pair/note", json={**note, "text": ""})
    reverted = client.get(url).get_data(as_text=True)

    assert anonymous.status_code == 404 and other.status_code == 404
    assert "pair-note-edit" not in other_page and "Редактор пояснений" not in other_page
    assert "pair-note-edit" in page_before and "Редактор пояснений" in page_before
    assert saved.get_json() == {"ok": True, "text": note["text"]}
    assert bad.status_code == 400
    assert note["text"] in page and "исправлено вручную" in page
    assert note["text"] not in swapped                    # только для этой пары в этом порядке
    texts = [str(c.value) for row in openpyxl.load_workbook(io.BytesIO(xlsx.data)).active.iter_rows()
             for c in row if c.value is not None]
    assert note["text"] in texts
    assert pdf.data.startswith(b"%PDF")
    assert note["text"] not in reverted and "исправлено вручную" not in reverted
