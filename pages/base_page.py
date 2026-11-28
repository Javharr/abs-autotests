"""Базовая страница: общие действия, которые нужны на любой странице системы.

Page Object - это класс, который описывает одну страницу сайта:
где на ней кнопки и поля (селекторы) и что с ними можно делать (методы).
Тесты не знают селекторов - они вызывают методы страницы.
Когда вёрстка меняется, правим только файл страницы, а тесты не трогаем.
"""
from __future__ import annotations

import re

from playwright.sync_api import Locator, Page, expect


class BasePage:
    PATH = "/"  # адрес страницы относительно стенда

    def __init__(self, page: Page) -> None:
        self.page = page

    def open(self):
        self.page.goto(self.PATH)
        return self

    # --- действия ---------------------------------------------------------
    def click_button(self, name: str) -> None:
        self.page.get_by_role("button", name=name).click()

    def fill_field(self, label: str, value: str) -> None:
        self.page.get_by_label(label).fill(value)

    def table_row(self, text: str) -> Locator:
        """Строка таблицы, в которой есть указанный текст."""
        return self.page.get_by_role("row").filter(has_text=text)

    # --- проверки ---------------------------------------------------------
    def expect_text(self, text: str) -> None:
        expect(self.page.get_by_text(text).first).to_be_visible()

    def expect_url_contains(self, part: str) -> None:
        expect(self.page).to_have_url(re.compile(re.escape(part)))
