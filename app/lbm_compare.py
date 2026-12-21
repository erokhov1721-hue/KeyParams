"""«Применяемый материал» в пояснении «Сравнения двух объектов».

Позиции ЛБМ (цена за комплект, см. ``lbm``) раскладываются по строкам
сравнения по своему разделу в файле («Лифты» → лифты, «Инженерные системы» →
инженерные системы, «Устройство фасадов» → фасад…). Внутри строки материал
одного объекта ставится против такого же материала другого — по виду, а не по
точному названию: одно и то же оборудование в разных файлах записано
по-разному («СУСС» и «Система усиления сотовой связи», «Шинопровод» и
«Шинопровод (вся система)»).

Несколько позиций одного вида у объекта складываются: навигация по лобби и
паркингу, вентустановки и канальные вентиляторы — в одном файле это две
строки, в другом одна.

Если общих материалов в строке нет, сравнивать нечего и блока нет.
"""

import re

# Раздел ЛБМ → строка сравнения (ключ вида работ). Первое совпадение.
_SECTION_KEYS = (
    ("несущ", "concrete"),
    ("перегород", "partitions"),
    ("фасад", "facade"),
    ("кровл", "roof"),
    ("гидроизол", "waterproofing"),
    ("виброизол", "waterproofing"),
    ("отделк", "finishing"),
    ("лифт", "lifts"),
    ("инженерн", "utilities"),
    ("благоустр", "landscaping"),
    ("технолог", "technology"),
    ("тх", "technology"),
    ("зип", "other"),
)

# Вид материала: (как назвать, шаблон по названию позиции). Первое
# совпадение — порядок важен: «обрамление лифтового портала» не лифт,
# «клапаны дымоудаления» не вентилятор, «щитовое оборудование с ЗИП» не ЗИП.
_KINDS = [
    ("Обрамление лифтового портала", r"портал"),
    ("Клапаны", r"клапан"),
    ("Шинопровод", r"шинопровод"),
    ("Щитовое оборудование", r"щитов"),
    ("СУСС (усиление сотовой связи)", r"\bсусс\b|сотовой связи"),
    ("Вентустановки и канальные вентиляторы", r"вентустановк|анальн\w* вентилятор"),
    ("Вентиляторы подпора и дымоудаления", r"дымоудал|подпор"),
    ("Насосы пожаротушения", r"пожаротуш"),
    ("Насосы водоснабжения", r"водоснабж"),
    ("Насосы", r"насос"),
    ("Холодильные машины (чиллеры)", r"чиллер|холодильн"),
    ("Сухие охладители (драйкулеры)", r"сух\w* охлад|драйкулер"),
    ("Градирни", r"градирн"),
    ("Теплообменники", r"теплообмен"),
    ("Гидромодули", r"гидромодул"),
    ("Наружные блоки", r"наружн\w* блок"),
    ("Внутренние блоки", r"внутренн\w* блок"),
    ("Конвекторы", r"конвектор"),
    ("Фасадное освещение", r"фасадн\w* осветит"),
    ("Наружное освещение", r"наружн\w* освещ"),
    ("ЕСЦЗ", r"есцз"),
    ("СОФ (система обслуживания фасада)", r"\bсоф\b|обслуж\w* фасад"),
    ("Фурнитура", r"фурнитур"),
    ("Стеклопакеты", r"стеклопакет"),
    ("Навигация", r"навигац"),
    ("Сантехника", r"сантехник"),
    ("Лифты", r"лифт"),
    ("ДГУ", r"\bдгу\b"),
    ("Турникеты", r"турникет"),
]
_KIND_RES = [(label, re.compile(pattern, re.IGNORECASE)) for label, pattern in _KINDS]

_CURRENCY_SIGNS = {"RUB": "₽", "USD": "$", "EUR": "€"}


def work_key(section):
    """Строка сравнения для раздела ЛБМ — или None, если раздел ни к одной
    не относится."""
    lowered = (section or "").lower()
    for stem, key in _SECTION_KEYS:
        if stem == "тх":
            if re.search(r"\bтх\b", lowered):
                return key
        elif stem in lowered:
            return key
    return None


def _normal(name):
    # Латинская «K» в «Kанальны» встречается в настоящих файлах.
    text = name.lower().replace("k", "к").replace("c", "с").replace("o", "о")
    text = re.sub(r"\([^)]*\)", " ", text)
    return re.sub(r"[\s.,;:]+", " ", text).strip()


def kind(name):
    """``(ключ, подпись)`` вида материала по названию позиции."""
    normal = _normal(name)
    full = name.lower().replace("k", "к")
    for label, pattern in _KIND_RES:
        if pattern.search(full):
            return label, label
    return normal, name.strip()


def _money(value, currency):
    sign = _CURRENCY_SIGNS.get(currency, currency)
    if abs(value) >= 1_000_000:
        text = f"{value / 1_000_000:,.1f}".replace(",", " ").replace(".", ",")
        return f"{text} млн {sign}"
    text = f"{value:,.0f}".replace(",", " ")
    return f"{text} {sign}"


def _by_kind(items, key):
    """``{вид: {"label", "sums": {валюта: сумма}, "count", "makers"}}`` для
    позиций одной строки сравнения, в порядке файла."""
    kinds = {}
    for item in items:
        if work_key(item.get("section")) != key or item.get("price") is None:
            continue
        kind_key, label = kind(item.get("name") or "")
        entry = kinds.setdefault(kind_key, {"label": label, "sums": {}, "count": 0, "makers": []})
        currency = item.get("currency") or "RUB"
        entry["sums"][currency] = entry["sums"].get(currency, 0.0) + float(item["price"])
        entry["count"] += 1
        maker = (item.get("maker") or "").strip()
        if maker and maker not in entry["makers"]:
            entry["makers"].append(maker)
    return kinds


def _side_text(entry):
    text = " + ".join(_money(value, currency) for currency, value in entry["sums"].items())
    if entry["count"] > 1:
        text += f" ({entry['count']} поз.)"
    return text


def _percent(a, b):
    if not b:
        return ""
    change = (a / b - 1.0) * 100.0
    if round(change) == 0:
        return "столько же"
    return f"{change:+.0f} %".replace("-", "−")


def _makers(a, b, a_name, b_name):
    """Производители (как в колонке файла) обоих объектов одной фразой."""
    a, b = ", ".join(a), ", ".join(b)
    if a and a == b:
        return f"{a} у обоих"
    if a and b:
        return f"{a} против {b}"
    if a:
        return f"{a} у «{a_name}»"
    if b:
        return f"{b} у «{b_name}»"
    return ""


def compare(key, obj, base):
    """Блок «Применяемый материал» для строки ``key`` — или None.

    ``obj``/``base`` — стороны сравнения с ``lbm`` (список позиций) и
    ``lbm_vats`` (НДС файлов)."""
    a_kinds = _by_kind(obj.get("lbm") or [], key)
    b_kinds = _by_kind(base.get("lbm") or [], key)
    lines = []
    for kind_key, a in a_kinds.items():
        b = b_kinds.get(kind_key)
        if b is None:
            continue
        text = f"{_side_text(a)} против {_side_text(b)} за компл."
        if len(a["sums"]) == 1 and a["sums"].keys() == b["sums"].keys():
            currency = next(iter(a["sums"]))
            pct = _percent(a["sums"][currency], b["sums"][currency])
            if pct:
                text += f" ({pct})"
        makers = _makers(a["makers"], b["makers"], obj["name"], base["name"])
        lines.append({"label": a["label"], "text": text, "makers": makers})
    # Материалы, которых у другого объекта в этой строке нет: сравнивать не
    # с чем, но в режиме «ЛБМ» их видно — «Только у «…»».
    only = []
    for side, kinds, other in ((obj, a_kinds, b_kinds), (base, b_kinds, a_kinds)):
        alone = [
            {"label": entry["label"], "text": f"{_side_text(entry)} за компл.",
             "makers": ", ".join(entry["makers"])}
            for kind_key, entry in kinds.items() if kind_key not in other
        ]
        if alone:
            only.append({"name": side["name"], "lines": alone})
    if not lines and not only:
        return None
    note = None
    a_vats = sorted(set(obj.get("lbm_vats") or ()))
    b_vats = sorted(set(base.get("lbm_vats") or ()))
    if a_vats and b_vats and a_vats != b_vats:
        note = (
            f"Цены из ЛБМ как в файлах: НДС {', '.join(map(str, a_vats))} % у «{obj['name']}» "
            f"и {', '.join(map(str, b_vats))} % у «{base['name']}»."
        )
    if not lines:
        note = None   # сравнения нет — и оговорка о НДС ни к чему
    return {"title": "Применяемый материал", "lines": lines, "only": only, "note": note}


def as_text(materials):
    """Сравнение общих материалов текстом — для Excel и PDF. Материалы
    только одного объекта сюда не входят: в выгрузке — то, что сравнивается."""
    if not materials or not materials["lines"]:
        return ""
    parts = [f"{materials['title']}:"]
    for line in materials["lines"]:
        makers = f" ({line['makers']})" if line["makers"] else ""
        parts.append(f"• {line['label']}{makers}: {line['text']}")
    if materials["note"]:
        parts.append(materials["note"])
    return "\n".join(parts)
