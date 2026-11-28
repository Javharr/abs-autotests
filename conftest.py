"""Общие фикстуры для всех тестов (и в tests/, и в recordings/).

Фикстура - это "заготовка", которую pytest сам передаёт в тест по имени аргумента:
  page  - открытая вкладка браузера (уже с выполненным входом)
  td    - данные этого теста (набор значений); если наборов несколько, тест запускается на каждом
  data  - все тестовые данные из файла testdata.json в папке секретов
"""
from __future__ import annotations

import pytest

import config
import login_replay
from pages.login_page import LoginPage


def pytest_configure(config: pytest.Config) -> None:  # noqa: F811 (имя задаёт pytest)
    # Скриншоты и trace упавших тестов содержат реальные данные с экрана,
    # поэтому складываем их в папку секретов, а не в проект.
    import config as project_config

    project_config.ensure_secrets_dir()
    # (если папку результатов задали явно, например из интерфейса, - не трогаем)
    if getattr(config.option, "output", None) == "test-results":
        config.option.output = str(project_config.RESULTS_DIR)


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Тест с аргументом td запускается по разу на каждый вариант данных."""
    if "td" in metafunc.fixturenames:
        slug = metafunc.function.__name__.removeprefix("test_")
        rows = config.variant_rows(slug)
        metafunc.parametrize("td", [pytest.param(values, id=row_id) for row_id, values in rows])


@pytest.fixture(scope="session")
def base_url() -> str:
    """Адрес стенда. Благодаря ему в тестах пишем page.goto("/путь") без хоста."""
    url = config.base_url()
    if not url:
        pytest.exit(f"Не задан ABS_BASE_URL. Заполни файл {config.ENV_FILE}", returncode=2)
    return url


@pytest.fixture(scope="session")
def data() -> dict:
    """Все тестовые данные. В тесте: td = data["имя_теста"]; td["ключ"]."""
    return config.load_testdata()


@pytest.fixture(scope="session")
def auth_state(browser, base_url) -> str | None:
    """Вход в систему один раз на весь запуск.

    Если есть запись входа (кнопка «Записать вход») и сессия не свежая, шаги входа повторяются
    автоматически. Если запись входа не подходит (или автовход выключен), берётся сохранённая сессия.
    Для тестов, написанных руками, можно вместо этого заполнить селекторы в pages/login_page.py.
    """
    login, password = config.credentials()
    if LoginPage.is_configured() and login and password:
        context = browser.new_context(base_url=base_url, ignore_https_errors=True)
        page = context.new_page()
        LoginPage(page).open().login(login, password)
        context.storage_state(path=str(config.AUTH_FILE))
        context.close()
    else:
        login_replay.refresh(browser, base_url)
    return str(config.AUTH_FILE) if config.AUTH_FILE.exists() else None


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args, auth_state) -> dict:
    """Параметры каждой новой вкладки: сессия после входа + внутренние сертификаты."""
    args = {**browser_context_args, "ignore_https_errors": True}
    if auth_state:
        args["storage_state"] = auth_state
    return args


@pytest.fixture
def anon_page(browser, base_url):
    """Вкладка БЕЗ входа в систему - для тестов самой страницы логина."""
    context = browser.new_context(base_url=base_url, ignore_https_errors=True)
    page = context.new_page()
    yield page
    context.close()
