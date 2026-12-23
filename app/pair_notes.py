"""Пояснения «Сравнения двух объектов», исправленные вручную.

Пояснение программа пишет сама, но редактор (аккаунт из ``EDITORS``) может
заменить его своим текстом — для конкретной пары объектов (в этом порядке:
объект против базы), конкретной строки (вида работ) и конкретного режима
пояснения: «Расчёт», «ЛБМ» или «Проектные решения». Исправленный текст видят
все, он же идёт в Excel и PDF. Пустой текст — вернуть автоматический.

Файл лежит рядом с папкой проектов, как журнал загрузок
(``app/upload_log.py``): переживает пересборку контейнера и попадает в
резервные копии вместе с данными.
"""

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

FILE_NAME = "pair_notes.json"

# Кто может править пояснения — логины, как их хранит ``auth``.
EDITORS = {"erokhov"}

MODES = ("calc", "lbm", "solutions")

MAX_LENGTH = 5000

_lock = threading.Lock()


def notes_path(root) -> Path:
    return Path(root).parent / FILE_NAME


def can_edit(user) -> bool:
    return (user or "").strip().lower() in EDITORS


def _pair_key(obj, base):
    return f"{obj}|{base}"


def _load(root):
    try:
        data = json.loads(notes_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def for_pair(root, obj, base):
    """``{вид работ: {режим: текст}}`` для пары ``obj`` против ``base``."""
    pair = _load(root).get(_pair_key(obj, base)) or {}
    result = {}
    for key, modes in pair.items():
        if isinstance(modes, dict):
            texts = {
                mode: entry.get("text")
                for mode, entry in modes.items()
                if mode in MODES and isinstance(entry, dict) and entry.get("text")
            }
            if texts:
                result[key] = texts
    return result


def save(root, obj, base, key, mode, text, user, now=None):
    """Записать (или, если ``text`` пустой, убрать) ручное пояснение."""
    if mode not in MODES:
        raise ValueError(mode)
    text = (text or "").replace("\r\n", "\n").strip()[:MAX_LENGTH]
    moment = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    path = notes_path(root)
    with _lock:
        data = _load(root)
        pair = data.setdefault(_pair_key(obj, base), {})
        modes = pair.setdefault(key, {})
        if text:
            modes[mode] = {"text": text, "user": user, "at": moment}
        else:
            modes.pop(mode, None)
            if not modes:
                pair.pop(key, None)
            if not pair:
                data.pop(_pair_key(obj, base), None)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    return text
