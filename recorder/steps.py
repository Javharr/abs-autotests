"""Перевод кода записи в понятные шаги: "Ввод | поле «Сумма» | summa".

Нужен, чтобы запись можно было прочитать и править, не зная Python.

Код теста делится на "единицы" - куски, которые в интерфейсе двигаются и удаляются целиком.
Обычно единица = одна строка кода = один шаг. Исключение: блок `with page.expect_popup()`
вместе со следующим за ним присваиванием - это одна единица из нескольких шагов.

Каждый шаг: {"unit", "kind": "nav" | "action" | "check" | "block" | "code", "action", "target", "value"}
value - либо {"key": "summa"} (значение лежит в данных), либо {"text": "Enter"}.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from urllib.parse import unquote

ROLES = {
    "button": "кнопка", "link": "ссылка", "textbox": "поле", "searchbox": "поле поиска",
    "checkbox": "флажок", "radio": "переключатель", "switch": "переключатель",
    "combobox": "список", "listbox": "список", "option": "вариант", "tab": "вкладка",
    "menuitem": "пункт меню", "row": "строка таблицы", "cell": "ячейка", "gridcell": "ячейка",
    "columnheader": "заголовок столбца", "heading": "заголовок", "dialog": "окно",
    "img": "картинка", "listitem": "пункт списка", "treeitem": "пункт дерева",
}

ACTIONS = {
    "click": "Клик", "dblclick": "Двойной клик", "fill": "Ввод", "type": "Ввод",
    "press_sequentially": "Ввод", "press": "Клавиша", "check": "Отметить флажок",
    "uncheck": "Снять флажок", "select_option": "Выбор из списка", "hover": "Навести курсор",
    "set_input_files": "Загрузка файла", "focus": "Фокус", "clear": "Очистить",
    "go_back": "Назад", "reload": "Обновить страницу", "close": "Закрыть вкладку",
}

CHECKS = {
    "to_be_visible": "видно на странице", "to_be_hidden": "нет на странице",
    "to_have_text": "текст равен", "to_contain_text": "содержит текст",
    "to_have_value": "значение равно", "to_be_checked": "отмечен", "to_be_enabled": "доступен",
    "to_be_disabled": "недоступен", "to_be_empty": "пустой", "to_have_count": "количество",
    "to_have_url": "адрес страницы", "to_have_title": "заголовок страницы",
    "to_be_editable": "редактируется", "to_have_attribute": "атрибут",
}

DEFAULT_WAIT = 5  # секунд Playwright ждёт проверку, если не сказано иначе
EXPECT_PREFIX = "# Ожидается:"  # комментарий над шагом: ожидаемый результат словами


@dataclass
class Unit:
    start: int          # первая строка единицы (с 1), включая комментарии над ней
    end: int            # последняя строка включительно
    stmt: ast.stmt      # главная инструкция
    steps: list[dict] = field(default_factory=list)
    optional: bool = False       # click_if_present(...)
    can_optional: bool = False   # обычный клик, который можно сделать необязательным
    is_check: bool = False       # expect(...) - можно менять время ожидания
    wait: int = DEFAULT_WAIT
    block: str | None = None     # run_block(page, "slug")
    expected: str = ""           # ожидаемый результат словами (комментарий над шагом)


@dataclass
class Layout:
    source: str
    lines: list[str]
    name: str            # имя функции
    indent: str          # отступ тела функции
    head_end: int        # lines[:head_end] - всё до первой единицы
    tail_start: int      # lines[tail_start:] - всё после функции
    units: list[Unit]
    head_has_code: bool  # в шапке тела есть инструкции (старый формат: td = data[...])


def _const(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _td_key(node: ast.AST) -> str | None:
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "td":
        return _const(node.slice)
    return None


def _value(node: ast.AST) -> dict:
    key = _td_key(node)
    if key is not None:
        return {"key": key}
    if isinstance(node, ast.Constant):
        return {"text": str(node.value)}
    return {"text": ast.unparse(node)}


def _target(node: ast.AST) -> tuple[str, dict | None]:
    """Человеческое описание элемента из цепочки page.get_by_...() и значение из данных, если оно там."""
    main, extra, value = "", "", None
    while True:
        if isinstance(node, ast.Attribute):  # .first / .last / page.keyboard
            node = node.value
            continue
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            break
        method, args = node.func.attr, node.args
        first = _const(args[0]) if args else None
        key = _td_key(args[0]) if args else None
        name = next((_const(kw.value) for kw in node.keywords if kw.arg == "name"), None)
        shown = f" «{first}»" if first else ""
        if not main:
            if key is not None and method.startswith("get_by_"):
                value = {"key": key}
            if method == "get_by_role":
                role = ROLES.get(first or "", f"элемент ({first})")
                main = f"{role} «{name}»" if name else role
            elif method == "get_by_label":
                main = "поле" + shown
            elif method == "get_by_placeholder":
                main = "поле с подсказкой" + shown
            elif method == "get_by_text":
                main = "текст" + (shown or " на странице")
            elif method in ("get_by_title", "get_by_alt_text"):
                main = "элемент" + shown
            elif method == "get_by_test_id":
                main = f"элемент [{first}]"
            elif method in ("locator", "frame_locator"):
                main = f"элемент {first}"
            elif method == "filter" and not extra:
                text = next((_const(kw.value) for kw in node.keywords if kw.arg == "has_text"), None)
                if text:
                    extra = f" с текстом «{text}»"
        node = node.func.value
    return ((main + extra) if main else "страница"), value


def _timeout(call: ast.Call) -> int | None:
    for kw in call.keywords:
        if kw.arg == "timeout" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, (int, float)):
            return max(1, round(kw.value.value / 1000))
    return None


def _code_step(source_line: str) -> dict:
    return {"kind": "code", "action": "Код", "target": source_line, "value": None}


def _call_step(call: ast.Call, source_line: str) -> dict:
    args = call.args
    if isinstance(call.func, ast.Name):
        if call.func.id == "click_if_present" and args:
            return {"kind": "action", "action": "Клик, если появится", "target": _target(args[0])[0], "value": None}
        if call.func.id == "run_block" and len(args) > 1 and _const(args[1]):
            return {"kind": "block", "action": "Блок", "target": _const(args[1]), "value": None,
                    "block": _const(args[1])}
        return _code_step(source_line)
    if not isinstance(call.func, ast.Attribute):
        return _code_step(source_line)
    method, receiver = call.func.attr, call.func.value

    # expect(...).to_...
    if isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Name) \
            and receiver.func.id == "expect":
        negative = method.startswith("not_")
        label = CHECKS.get(method[4:] if negative else method)
        if label:
            subject = receiver.args[0] if receiver.args else None
            if isinstance(subject, ast.Name) or subject is None:
                target, located = "страница", None
            else:
                target, located = _target(subject)
            return {"kind": "check", "action": "Проверка: " + ("не " if negative else "") + label,
                    "target": target, "value": _value(args[0]) if args else located}

    if method == "goto" and args:
        return {"kind": "nav", "action": "Открыть страницу", "target": unquote(_value(args[0])["text"]), "value": None}
    if method == "wait_for_timeout" and args and isinstance(args[0], ast.Constant) \
            and isinstance(args[0].value, (int, float)):
        return {"kind": "action", "action": "Пауза", "target": "", "value": {"text": f"{args[0].value / 1000:g} с"}}
    if method in ACTIONS:
        target, located = _target(receiver)
        return {"kind": "action", "action": ACTIONS[method], "target": target,
                "value": _value(args[0]) if args else located}
    return _code_step(source_line)


def _steps(stmt: ast.stmt, lines: list[str]) -> list[dict]:
    steps: list[dict] = []

    def walk(body: list[ast.stmt]) -> None:
        for node in body:
            line = lines[node.lineno - 1].strip()
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                steps.append(_call_step(node.value, line))
            elif isinstance(node, ast.With):
                text = ast.unparse(node.items[0].context_expr)
                if "expect_popup" in text:
                    steps.append({"kind": "nav", "action": "Открывается новое окно", "target": "", "value": None})
                elif "expect_download" in text:
                    steps.append({"kind": "nav", "action": "Скачивается файл", "target": "", "value": None})
                walk(node.body)
            elif isinstance(node, (ast.Assign, ast.Pass)):
                continue  # page1 = popup.value и т.п.
            else:
                steps.append(_code_step(line))

    walk([stmt])
    return steps


def _is_expect(call: ast.Call) -> bool:
    receiver = call.func.value if isinstance(call.func, ast.Attribute) else None
    return isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Name) and receiver.func.id == "expect"


def layout(code: str) -> Layout | None:
    """Разбирает код записи на шапку, единицы и хвост. None - если код не разбирается."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    func = next((n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name.startswith(("test", "block"))), None)
    if func is None:
        return None
    lines = code.splitlines()
    body_start = func.body[0].lineno
    head_end = body_start - 1
    cursor = body_start
    units: list[Unit] = []
    for stmt in func.body:
        if isinstance(stmt, ast.Pass):
            pass  # заглушку выбрасываем: при сборке она добавится сама, если шагов нет
        elif isinstance(stmt, ast.Assign):
            if units:
                units[-1].end = stmt.end_lineno
            else:
                head_end = stmt.end_lineno
        else:
            start = cursor
            if stmt is func.body[0]:  # комментарии над первым шагом относятся к нему, а не к шапке
                while start - 1 > func.lineno and lines[start - 2].lstrip().startswith("#"):
                    start -= 1
                head_end = start - 1
            unit = Unit(start=start, end=stmt.end_lineno, stmt=stmt, steps=_steps(stmt, lines))
            for line in lines[start - 1:stmt.lineno - 1]:
                if line.strip().startswith(EXPECT_PREFIX):
                    unit.expected = line.strip()[len(EXPECT_PREFIX):].strip()
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                call = stmt.value
                if isinstance(call.func, ast.Name) and call.func.id == "click_if_present" and call.args:
                    unit.optional = True
                elif isinstance(call.func, ast.Name) and call.func.id == "run_block" and len(call.args) > 1:
                    unit.block = _const(call.args[1])
                elif isinstance(call.func, ast.Attribute) and call.func.attr == "click" \
                        and not call.args and not call.keywords:
                    unit.can_optional = True
                elif _is_expect(call):
                    unit.is_check = True
                    unit.wait = _timeout(call) or DEFAULT_WAIT
            units.append(unit)
        cursor = stmt.end_lineno + 1
    for index, unit in enumerate(units):
        for step in unit.steps:
            step["unit"] = index
    return Layout(source=code, lines=lines, name=func.name, indent=" " * func.body[0].col_offset,
                  head_end=head_end, tail_start=func.end_lineno, units=units,
                  head_has_code=head_end >= body_start)


def describe(code: str) -> list[dict]:
    lay = layout(code)
    return [step for unit in lay.units for step in unit.steps] if lay else []
