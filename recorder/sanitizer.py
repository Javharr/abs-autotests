"""Очистка записи Playwright codegen от тестовых данных.

На входе - сырой код, который записал codegen (в нём реальные логины, счета, суммы).
На выходе:
  code     - тот же код, где значения заменены на td["ключ"]
  values   - словарь {ключ: реальное значение} (уходит в папку секретов)
  warnings - места, где данные могли остаться (их надо посмотреть глазами)
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

# Методы, в которые человек вводит данные
INPUT_METHODS = {"fill", "type", "press_sequentially", "select_option"}
# Проверки, в которых записано ожидаемое значение
EXPECT_METHODS = {"to_have_value", "to_have_text", "to_contain_text"}
# Методы поиска элемента - из них берём название поля для ключа
LOCATOR_METHODS = {
    "get_by_label", "get_by_placeholder", "get_by_test_id", "get_by_role",
    "get_by_text", "get_by_title", "get_by_alt_text", "locator", "frame_locator",
}

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya", "ў": "u", "қ": "q", "ғ": "g", "ҳ": "h",
}


def slugify(text: str, max_len: int = 40) -> str:
    """'Создание платежа №1' -> 'sozdanie_platezha_1' (годится для имени файла и ключа)."""
    text = "".join(_TRANSLIT.get(ch, ch) for ch in text.lower())
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return text[:max_len].strip("_")


@dataclass
class Result:
    code: str
    values: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _is_str(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _locator_hint(node: ast.AST) -> str:
    """Название поля из цепочки вида page.get_by_label("Сумма") или expect(...)."""
    role = ""
    while isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id == "expect" and node.args:
            node = node.args[0]
            continue
        if not isinstance(func, ast.Attribute):
            break
        if func.attr in LOCATOR_METHODS:
            for kw in node.keywords:
                if kw.arg == "name" and _is_str(kw.value):
                    return kw.value.value
            if node.args and _is_str(node.args[0]):
                if func.attr != "get_by_role":
                    return node.args[0].value
                role = role or node.args[0].value
        node = func.value
    return role


def _apply(source: str, edits: list[tuple[ast.AST, str]]) -> str:
    """Заменяет в исходнике куски, соответствующие узлам ast (смещения ast - в байтах UTF-8)."""
    raw = source.encode("utf-8")
    starts, pos = [], 0
    for line in raw.splitlines(keepends=True):
        starts.append(pos)
        pos += len(line)
    spans = [
        (starts[n.lineno - 1] + n.col_offset, starts[n.end_lineno - 1] + n.end_col_offset, text)
        for n, text in edits
    ]
    for begin, end, text in sorted(spans, reverse=True):
        raw = raw[:begin] + text.encode("utf-8") + raw[end:]
    return raw.decode("utf-8")


def find_warnings(code: str, values: dict[str, str], base_url: str = "") -> list[str]:
    """Ищет в (уже очищенном) коде строки, где могли остаться реальные данные."""
    try:
        tree = ast.parse(code)
    except SyntaxError as err:
        return [f"строка {err.lineno}: код не разбирается ({err.msg})"]
    lines = code.splitlines()
    host = urlsplit(base_url).netloc if base_url else ""
    known = {v for v in values.values() if len(v) >= 3}

    skip: set[int] = set()  # ключи td["..."] / data["..."] - это не данные
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) \
                and node.value.id in ("td", "data"):
            skip.add(id(node.slice))

    found: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "set_input_files":
                found.setdefault(node.lineno, "путь к файлу")
            elif node.func.attr in INPUT_METHODS | EXPECT_METHODS and node.args \
                    and not isinstance(node.args[0], ast.Subscript) \
                    and not (_is_str(node.args[0]) and node.args[0].value == ""):
                found.setdefault(node.lineno, "значение не вынесено в данные")
        if not _is_str(node) or id(node) in skip:
            continue
        text = node.value
        if any(v in text for v in known):
            found[node.lineno] = "совпадает с введённым значением"
        elif host and host in text:
            found.setdefault(node.lineno, "адрес стенда")
        elif re.search(r"\d{4,}", text):
            found.setdefault(node.lineno, "длинное число (счёт? ИНН? номер документа?)")
        elif re.match(r"https?://", text):
            found.setdefault(node.lineno, "внешний адрес")
    return [f"строка {n}: {why}: {lines[n - 1].strip()}" for n, why in sorted(found.items())]


def drop_focus_clicks(source: str) -> str:
    """Убирает клик по полю, если сразу за ним идёт ввод в это же поле.

    Рекордер записывает такой клик перед каждым вводом. Для теста он лишний (ввод сам ставит курсор),
    а сценарий из-за него получается вдвое длиннее.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source

    def call(stmt: ast.stmt, methods: set[str]) -> ast.Call | None:
        value = stmt.value if isinstance(stmt, ast.Expr) else None
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr in methods \
                and stmt.lineno == stmt.end_lineno:
            return value
        return None

    drop: set[int] = set()
    for func in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        for first, second in zip(func.body, func.body[1:]):
            click, typed = call(first, {"click"}), call(second, {"fill", "type", "press_sequentially"})
            if click and typed and not click.args and not click.keywords \
                    and ast.dump(click.func.value) == ast.dump(typed.func.value):
                drop.add(first.lineno)
    if not drop:
        return source
    return "".join(line for number, line in enumerate(source.splitlines(keepends=True), start=1) if number not in drop)


def drop_context_fixture(source: str) -> str:
    """Убирает фикстуру browser_context_args, которую рекордер дописывает в запись.

    Рекордер запускается с параметрами (например, --ignore-https-errors) и переносит их в запись
    в виде своей фикстуры. Она перекрывает общую из conftest.py, и тест остаётся без адреса стенда
    и без входа: page.goto("/") падает. Параметры вкладки задаются в одном месте - в conftest.py.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    drop: set[int] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "browser_context_args":
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            drop.update(range(first, node.end_lineno + 1))
    if not drop:
        return source
    lines = [line for number, line in enumerate(source.splitlines(keepends=True), start=1) if number not in drop]
    code = re.sub(r"\n{4,}", "\n\n\n", "".join(lines))
    if not re.search(r"\bpytest\.", code):
        code = re.sub(r"^import pytest\n", "", code, count=1, flags=re.M)
    return code


def sanitize(source: str, slug: str, base_url: str = "", title: str = "",
             existing: dict[str, str] | None = None, reserved: set[str] | None = None) -> Result:
    """existing - уже занятые ключи данных (при дозаписи шагов в готовый тест-кейс),
    reserved - названия, которые занимать нельзя (ключи блоков)."""
    source = drop_focus_clicks(drop_context_fixture(source))
    tree = ast.parse(source)
    calls = sorted(
        (n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)),
        key=lambda n: (n.lineno, n.col_offset),
    )

    values: dict[str, str] = dict(existing or {})
    edits: list[tuple[ast.AST, str]] = []

    def key_for(base: str, value: str) -> str:
        key, n = base, 1
        while key in (reserved or ()) or (key in values and values[key] != value):
            n += 1
            key = f"{base}_{n}"
        values[key] = value
        return key

    for call in calls:
        method = call.func.attr
        if not call.args or not _is_str(call.args[0]):
            continue
        arg = call.args[0]
        if method in INPUT_METHODS | EXPECT_METHODS:
            if arg.value == "":
                continue  # fill("") - это очистка поля, не данные
            base = slugify(_locator_hint(call.func.value)) or "value"
            if method in EXPECT_METHODS:
                base = f"expect_{base}"
            edits.append((arg, f'td["{key_for(base, arg.value)}"]'))
        elif method == "goto" and base_url and arg.value.startswith(base_url):
            path = arg.value[len(base_url):] or "/"
            edits.append((arg, repr(path if path.startswith("/") else "/" + path).replace("'", '"')))

    code = _apply(source, edits)

    # Заголовок теста: своё имя + фикстура td (набор данных этого теста)
    header = f"def test_{slug}(page: Page, td) -> None:"
    code, replaced = re.subn(r"def test_\w+\(page: Page\) -> None:", lambda _: header, code, count=1)
    code = code.replace("from playwright.sync_api import Page, expect\n",
                        "from playwright.sync_api import Page, expect\n\nfrom helpers import click_if_present, run_block\n", 1)
    note = f"# Тест-кейс: {title or slug}\n# Записано рекордером. Данные лежат в testdata.json по ключу \"{slug}\".\n"
    code = note + code

    warnings = find_warnings(code, values, base_url)
    if not replaced:
        warnings.insert(0, "заголовок теста не найден - запись в неожиданном формате")
    return Result(code=code, values=values, warnings=warnings)
