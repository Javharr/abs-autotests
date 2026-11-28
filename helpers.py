"""Помощники, которыми пользуются записи (recordings/) и блоки (blocks/).

Эти строки появляются в коде, когда шаг добавлен или изменён в интерфейсе:
  click_if_present(...)   клик, который пропускается, если элемент не появился
  run_block(page, "имя", td)  выполнить общий блок шагов из папки blocks/
"""
from __future__ import annotations

import importlib

from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

import config

BLOCK_DATA_PREFIX = "block:"


def click_if_present(locator: Locator, seconds: float = 3) -> bool:
    """Кликает по элементу, если он появился за `seconds` секунд. Иначе идёт дальше.

    Для окон, которые появляются не всегда: подтверждения, подсказки, предупреждения.
    """
    target = locator.first
    try:
        target.wait_for(state="visible", timeout=seconds * 1000)
    except PlaywrightTimeoutError:
        return False
    target.click()
    return True


def run_block(page: Page, name: str, td: dict | None = None) -> None:
    """Выполняет блок шагов blocks/block_<name>.py.

    У блока свои значения по умолчанию (testdata.json, ключ "block:<name>").
    Если в данных тест-кейса (td) есть непустое значение с тем же названием, берётся оно:
    так один блок работает с разными данными в разных тест-кейсах и вариантах.
    """
    module = importlib.import_module(f"blocks.block_{name}")
    values = dict(config.load_testdata().get(BLOCK_DATA_PREFIX + name, {}))
    for key in values:
        if (td or {}).get(key, "") != "":
            values[key] = td[key]
    getattr(module, f"block_{name}")(page, values)
