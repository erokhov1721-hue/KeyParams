"""«С отделкой»: есть ли в смете объекта суммы больше нуля в SHELL & CORE,
MR Base или MR Ready.

Признак не вписывается в паспорт руками — он следует из сметы (или, где
своей сметы нет, из импорта сводного файла), той же, что читают сводка по
удорожанию и Excel-выгрузка: ``excel_report.estimate_costs``.

Прочитать смету — это открыть xlsx, а фильтр «Отделка» стоит и на общем
списке проектов: читать все сметы при каждом заходе на главную нельзя (на
холодную — около секунды на объект). Поэтому ответ запоминается в файле
рядом с проектом вместе с «подписью» файлов, из которых он получен (время
изменения и размер сметы и импорта). Пока файлы те же — ответ берётся из
памяти; новая смета или новый импорт меняют подпись, и ответ считается
заново. Сказать «забудь» отдельно никому не нужно.
"""

import json

from . import estimate_sections, excel_report, storage

FIELD = "with_finishing"
KEYS = estimate_sections.MR_CATEGORY_KEYS
LABEL = "С отделкой"

_CACHE_NAME = ".finishing.json"


def _stamp(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return [stat.st_mtime_ns, stat.st_size]


def _signature(root, slug):
    return {
        "estimate": _stamp(storage.estimate_path(root, slug)),
        "import": _stamp(storage.master_import_path(root, slug)),
    }


def from_costs(costs):
    """Есть ли среди сумм по видам работ отделка больше нуля."""
    for key in KEYS:
        value = (costs or {}).get(key)
        try:
            if value is not None and float(value) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def has_finishing(root, slug):
    """С отделкой ли объект — из памяти, если смета и импорт не менялись."""
    signature = _signature(root, slug)
    cache = storage.project_dir(root, slug) / _CACHE_NAME
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("signature") == signature:
            return bool(saved.get("value"))
    except (OSError, ValueError, AttributeError):
        pass
    value = from_costs(excel_report.estimate_costs(root, slug)[0])
    if (storage.project_dir(root, slug) / storage.DELETED_MARKER).exists():
        return value   # проект удаляется — в его папку ничего не пишем
    try:
        cache.write_text(
            json.dumps({"signature": signature, "value": value}), encoding="utf-8",
        )
    except OSError:
        pass   # не записалось — посчитаем в следующий раз заново
    return value


def mark(root, passports):
    """Дописывает признак в уже прочитанные паспорта (только в память — на
    диск паспорт с ним не сохраняется): по нему работает фильтр."""
    for slug, passport in passports.items():
        passport[FIELD] = has_finishing(root, slug)
    return passports
