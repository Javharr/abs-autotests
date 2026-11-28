"""Тест-образец: вход в систему.

Так выглядит "правильный" тест: короткий, без селекторов и без данных в коде.
"""
import pytest

import config
from pages.login_page import LoginPage


@pytest.mark.smoke
def test_login_success(anon_page) -> None:
    if not LoginPage.is_configured():
        pytest.skip("Селекторы в pages/login_page.py ещё не заполнены")
    login, password = config.credentials()

    login_page = LoginPage(anon_page).open()
    login_page.login(login, password)

    login_page.expect_logged_in()
