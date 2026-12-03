"""Проверки самого рекордера и сайта (не автотесты стенда).

  pytest selftest

Работают в отдельной временной папке: настоящая папка секретов и записи проекта не затрагиваются.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import config
from recorder import service

DEMO = "http://127.0.0.1:8770"

# Как у настоящего рекордера: он дописывает в запись свою фикстуру с параметрами запуска.
RAW_PAYMENT = '''import pytest
import re
from playwright.sync_api import Page, expect


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args, playwright):
    return {"ignore_https_errors": True}


def test_example(page: Page) -> None:
    page.goto("http://127.0.0.1:8770/")
    page.get_by_role("navigation").get_by_role("link", name="Новый платёж").click()
    page.get_by_role("textbox", name="Счёт получателя").click()
    page.get_by_role("textbox", name="Счёт получателя").fill("20208000900100001001")
    page.get_by_role("textbox", name="Сумма").click()
    page.get_by_role("textbox", name="Сумма").fill("150000")
    page.get_by_role("textbox", name="Назначение платежа").click()
    page.get_by_role("textbox", name="Назначение платежа").fill("Оплата по договору")
    page.get_by_role("button", name="Провести").click()
'''

RAW_LOGIN = '''import re
from playwright.sync_api import Page, expect


def test_example(page: Page) -> None:
    page.goto("http://127.0.0.1:8770/")
    page.get_by_role("textbox", name="Логин").click()
    page.get_by_role("textbox", name="Логин").fill("demo")
    page.get_by_role("textbox", name="Пароль").click()
    page.get_by_role("textbox", name="Пароль").fill("demo")
    page.get_by_role("button", name="Войти").click()
'''

RAW_ONLY_OPEN = '''import re
from playwright.sync_api import Page, expect


def test_example(page: Page) -> None:
    page.goto("http://127.0.0.1:8770/")
'''


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Пустой проект и пустая папка секретов во временной папке."""
    secrets, project = tmp_path / "secrets", tmp_path / "project"
    paths = {
        "PROJECT_DIR": project, "RECORDINGS_DIR": project / "recordings", "BLOCKS_DIR": project / "blocks",
        "EXAMPLE_DATA_FILE": project / "data" / "testdata.example.json",
        "SECRETS_DIR": secrets, "ENV_FILE": secrets / ".env", "TESTDATA_FILE": secrets / "testdata.json",
        "AUTH_FILE": secrets / "auth.json", "RAW_DIR": secrets / "raw", "REVIEW_DIR": secrets / "review",
        "RESULTS_DIR": secrets / "test-results", "RUNS_FILE": secrets / "runs.json",
        "VARIANTS_FILE": secrets / "variants.json", "LOGIN_META_FILE": secrets / "login.json",
        "LOGIN_PREV_DIR": secrets / "login.prev",
    }
    for name, value in paths.items():
        monkeypatch.setattr(config, name, value)
    for key in (config.KEY_URL, config.KEY_LOGIN, config.KEY_PASSWORD, config.KEY_BROWSER, config.KEY_AUTOLOGIN):
        monkeypatch.delenv(key, raising=False)
    (project / "recordings").mkdir(parents=True)
    config.ensure_secrets_dir()
    config.save_settings(DEMO, "", "")

    class Box:
        raw = RAW_PAYMENT          # что "запишет" рекордер при следующем вызове
        session = '{"cookies": [], "origins": []}'

        def recorder(self, raw_file: Path, url: str, extra: list[str]) -> None:
            raw_file.parent.mkdir(parents=True, exist_ok=True)
            if self.raw is None:
                raw_file.unlink(missing_ok=True)
            else:
                raw_file.write_text(self.raw, encoding="utf-8")
            if "--save-storage" in extra and self.session is not None:
                Path(extra[extra.index("--save-storage") + 1]).write_text(self.session, encoding="utf-8")

    made = Box()
    monkeypatch.setattr(service, "_codegen", made.recorder)
    return made


# --- сайт целиком (selftest/test_site.py) -------------------------------------
@pytest.fixture(scope="session")
def base_url() -> str:  # в проверках сайта адрес стенда из настроек не нужен
    return ""


@pytest.fixture(scope="session")
def auth_state() -> None:
    return None


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args) -> dict:
    return {**browser_context_args, "viewport": {"width": 1440, "height": 900}}
