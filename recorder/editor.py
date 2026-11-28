"""Правка шагов записи без ручного редактирования кода.

Все функции принимают код и возвращают новый код. Номера единиц - с нуля (см. recorder/steps.py).
"""
from __future__ import annotations

import ast

from recorder.steps import EXPECT_PREFIX, Layout, layout

HELPER_IMPORT = "from helpers import click_if_present, run_block"
BLOCK_NAMES = {"page", "td", "expect", "re", "click_if_present"}  # что можно использовать в блоке


class EditError(Exception):
    pass


def _layout(code: str) -> Layout:
    lay = layout(code)
    if lay is None:
        raise EditError("Код записи не разбирается. Поправь его на вкладке «Код».")
    return lay


def _unit_lines(lay: Layout, index: int) -> list[str]:
    unit = lay.units[index]
    return lay.lines[unit.start - 1:unit.end]


def _build(lay: Layout, units: list[list[str]]) -> str:
    body = [line for unit in units for line in unit]
    if not body and not lay.head_has_code:
        body = [lay.indent + "pass"]
    return "\n".join(lay.lines[:lay.head_end] + body + lay.lines[lay.tail_start:]) + "\n"


def _check(lay: Layout, index: int) -> None:
    if not 0 <= index < len(lay.units):
        raise EditError("Такого шага уже нет. Обнови страницу.")


def ensure_import(code: str) -> str:
    """Добавляет импорт помощников (нужен для необязательных кликов и блоков)."""
    if HELPER_IMPORT in code:
        return code
    lines = code.splitlines()
    at = next((i + 1 for i, line in enumerate(lines) if line.startswith("from playwright")), None)
    if at is None:
        at = next((i for i, line in enumerate(lines) if line.startswith("def ")), 0)
    lines.insert(at, HELPER_IMPORT)
    return "\n".join(lines) + "\n"


def keys_used(code: str) -> set[str]:
    """Ключи данных td["..."], которые встречаются в коде."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set()
    return {
        node.slice.value for node in ast.walk(tree)
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "td"
        and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)
    }


def body_statements(code: str, skip_first_goto: bool = False) -> list[str]:
    """Строки тела записи без отступа (для вставки в другую запись)."""
    lay = _layout(code)
    units = list(range(len(lay.units)))
    if skip_first_goto and units and lay.units[0].steps and lay.units[0].steps[0]["action"] == "Открыть страницу":
        units = units[1:]
    cut = len(lay.indent)
    return [line[cut:] if line.startswith(lay.indent) else line.lstrip()
            for index in units for line in _unit_lines(lay, index) if line.strip()]


def delete(code: str, index: int) -> str:
    lay = _layout(code)
    _check(lay, index)
    return _build(lay, [_unit_lines(lay, i) for i in range(len(lay.units)) if i != index])


def move(code: str, index: int, delta: int) -> str:
    lay = _layout(code)
    _check(lay, index)
    other = index + delta
    if not 0 <= other < len(lay.units):
        return code
    units = [_unit_lines(lay, i) for i in range(len(lay.units))]
    units[index], units[other] = units[other], units[index]
    return _build(lay, units)


def insert(code: str, after: int, statements: list[str]) -> str:
    """Вставляет строки кода (без отступа) после `after` единиц; after=0 - в начало."""
    lay = _layout(code)
    after = max(0, min(after, len(lay.units)))
    units = [_unit_lines(lay, i) for i in range(len(lay.units))]
    units.insert(after, [lay.indent + line if line.strip() else "" for line in statements])
    return ensure_import(_build(lay, units))


def _replace_statement(lay: Layout, index: int, text: str) -> str:
    unit = lay.units[index]
    new = lay.lines[unit.start - 1:unit.stmt.lineno - 1] + (lay.indent + text).split("\n") \
        + lay.lines[unit.stmt.end_lineno:unit.end]
    units = [_unit_lines(lay, i) for i in range(len(lay.units))]
    units[index] = new
    return _build(lay, units)


def toggle_optional(code: str, index: int) -> str:
    """Обычный клик <-> клик, который пропускается, если элемент не появился."""
    lay = _layout(code)
    _check(lay, index)
    unit = lay.units[index]
    call = unit.stmt.value if isinstance(unit.stmt, ast.Expr) else None
    if unit.optional:
        text = ast.get_source_segment(lay.source, call.args[0]) + ".click()"
    elif unit.can_optional:
        text = "click_if_present(" + ast.get_source_segment(lay.source, call.func.value) + ")"
    else:
        raise EditError("Необязательным можно сделать только обычный клик")
    return ensure_import(_replace_statement(lay, index, text))


def set_wait(code: str, index: int, seconds: int | None) -> str:
    """Сколько секунд проверка ждёт результата. None - стандартное время."""
    lay = _layout(code)
    _check(lay, index)
    unit = lay.units[index]
    if not unit.is_check:
        raise EditError("Время ожидания задаётся только для проверок")
    call = unit.stmt.value
    call.keywords = [kw for kw in call.keywords if kw.arg != "timeout"]
    if seconds:
        call.keywords.append(ast.keyword(arg="timeout", value=ast.Constant(value=int(seconds) * 1000)))
    return _replace_statement(lay, index, ast.unparse(call))


def set_expected(code: str, index: int, text: str) -> str:
    """Ожидаемый результат шага словами. Хранится комментарием над шагом, на выполнение не влияет."""
    lay = _layout(code)
    _check(lay, index)
    unit = lay.units[index]
    lead = [line for line in lay.lines[unit.start - 1:unit.stmt.lineno - 1]
            if not line.strip().startswith(EXPECT_PREFIX)]
    if text:
        lead.append(f"{lay.indent}{EXPECT_PREFIX} {text}")
    units = [_unit_lines(lay, i) for i in range(len(lay.units))]
    units[index] = lead + lay.lines[unit.stmt.lineno - 1:unit.end]
    return _build(lay, units)


def extract(code: str, first: int, last: int, call: str) -> tuple[str, list[str]]:
    """Вырезает единицы first..last и ставит на их место строку `call`.

    Возвращает (новый код, вырезанные строки без отступа).
    """
    lay = _layout(code)
    _check(lay, first)
    _check(lay, last)
    if first > last:
        raise EditError("Первый шаг должен быть не позже последнего")
    taken: list[str] = []
    cut = len(lay.indent)
    for index in range(first, last + 1):
        unit = lay.units[index]
        if unit.block:
            raise EditError("Среди выбранных шагов уже есть блок. Блок внутри блока не поддерживается.")
        names = {node.id for node in ast.walk(unit.stmt) if isinstance(node, ast.Name)}
        if not names <= BLOCK_NAMES or unit.end != unit.stmt.end_lineno:
            raise EditError(f"Шаг {index + 1} работает с отдельным окном или содержит особый код. "
                            "Такие шаги в блок не выносятся.")
        taken += [line[cut:] if line.startswith(lay.indent) else line.lstrip()
                  for line in _unit_lines(lay, index) if line.strip()]
    units = [_unit_lines(lay, i) for i in range(first)] + [[lay.indent + call]] \
        + [_unit_lines(lay, i) for i in range(last + 1, len(lay.units))]
    return ensure_import(_build(lay, units)), taken
