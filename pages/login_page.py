"""Страница входа: нужна только для тестов, написанных руками (папка tests/).

Записанные тест-кейсы входят в систему сами, по записи входа (кнопка «Записать вход»
на сайте), и этот файл им не нужен. Если хочешь описать вход кодом, заполни селекторы ниже:
пока они равны None, используется запись входа.
"""
from __future__ import annotations

from playwright.sync_api import expect

from pages.base_page import BasePage


class LoginPage(BasePage):
    PATH = "/"

    # Селекторы. Примеры: "#username", "input[name='password']", "button[type='submit']"
    LOGIN_INPUT: str | None = None
    PASSWORD_INPUT: str | None = None
    SUBMIT_BUTTON: str | None = None
    # Элемент, который виден только после успешного входа (меню, имя пользователя и т.п.)
    LOGGED_IN_MARKER: str | None = None

    @classmethod
    def is_configured(cls) -> bool:
        return all((cls.LOGIN_INPUT, cls.PASSWORD_INPUT, cls.SUBMIT_BUTTON, cls.LOGGED_IN_MARKER))

    def login(self, login: str, password: str) -> None:
        self.page.locator(self.LOGIN_INPUT).fill(login)
        self.page.locator(self.PASSWORD_INPUT).fill(password)
        self.page.locator(self.SUBMIT_BUTTON).click()
        self.expect_logged_in()

    def expect_logged_in(self) -> None:
        expect(self.page.locator(self.LOGGED_IN_MARKER)).to_be_visible()
