"""Настройки проекта.

Главное правило: всё секретное (адрес стенда, логин, пароль, реальные тестовые
данные, сессия, скриншоты упавших тестов) лежит ВНЕ папки проекта,
в отдельной "папке секретов". В самом проекте реальных данных нет.

По умолчанию папка секретов: <домашняя папка>/abs-secrets
Поменять можно переменной окружения ABS_SECRETS_DIR.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from dotenv import dotenv_values

PROJECT_DIR = Path(__file__).resolve().parent
RECORDINGS_DIR = PROJECT_DIR / "recordings"
BLOCKS_DIR = PROJECT_DIR / "blocks"      # общие куски сценариев
EXAMPLE_DATA_FILE = PROJECT_DIR / "data" / "testdata.example.json"

SECRETS_DIR = Path(os.environ.get("ABS_SECRETS_DIR") or Path.home() / "abs-secrets")
ENV_FILE = SECRETS_DIR / ".env"
TESTDATA_FILE = SECRETS_DIR / "testdata.json"
AUTH_FILE = SECRETS_DIR / "auth.json"
RAW_DIR = SECRETS_DIR / "raw"          # сырые записи codegen (с реальными данными)
REVIEW_DIR = SECRETS_DIR / "review"    # записи, которые надо проверить глазами
RESULTS_DIR = SECRETS_DIR / "test-results"  # скриншоты и trace упавших тестов
RUNS_FILE = SECRETS_DIR / "runs.json"  # результаты последних запусков
VARIANTS_FILE = SECRETS_DIR / "variants.json"  # варианты данных: один сценарий, несколько наборов значений
LOGIN_META_FILE = SECRETS_DIR / "login.json"   # для какого стенда записан вход и чем кончился последний автовход
LOGIN_PREV_DIR = SECRETS_DIR / "login.prev"    # прежний вход (на случай неудачной записи нового)

LOGIN_RECORDING = "_login_recording.py"  # запись шагов входа: по ней тесты входят в систему сами
LOGIN_DATA_KEY = "_login"                # под этим ключом в testdata.json лежит то, что вводилось при входе
RELOGIN_AFTER = 5 * 60                   # секунд: сессию старше этого перед запуском обновляем

KEY_URL, KEY_LOGIN, KEY_PASSWORD = "ABS_BASE_URL", "ABS_LOGIN", "ABS_PASSWORD"
KEY_BROWSER, KEY_AUTOLOGIN = "ABS_BROWSER", "ABS_AUTOLOGIN"
BROWSERS = {"chromium": "Встроенный Chromium", "chrome": "Google Chrome", "msedge": "Microsoft Edge"}


class BrokenFile(Exception):
    """Файл в папке секретов не читается (его правили руками и ошиблись)."""


def ensure_secrets_dir() -> None:
    """Создаёт папку секретов и заготовки файлов."""
    for folder in (SECRETS_DIR, RAW_DIR, REVIEW_DIR, RESULTS_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    if not ENV_FILE.exists():
        save_settings("", "", "")
    if not TESTDATA_FILE.exists():
        TESTDATA_FILE.write_text("{}\n", encoding="utf-8")


def _setting(key: str) -> str:
    """Значение из .env в папке секретов (переменная окружения с тем же именем важнее)."""
    file_values = dotenv_values(ENV_FILE) if ENV_FILE.exists() else {}
    return (os.environ.get(key) or file_values.get(key) or "").strip()


def base_url() -> str:
    return _setting(KEY_URL).rstrip("/")


def credentials() -> tuple[str, str]:
    return _setting(KEY_LOGIN), _setting(KEY_PASSWORD)


def browser() -> str:
    """Каким браузером записывать и запускать: chromium (ставится вместе с Playwright), chrome или msedge."""
    value = _setting(KEY_BROWSER)
    return value if value in BROWSERS else "chromium"


def autologin() -> bool:
    """Входить в систему заново перед запуском тестов (по записи входа)."""
    return _setting(KEY_AUTOLOGIN) != "0"


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def save_settings(url: str | None = None, login: str | None = None, password: str | None = None,
                  browser_name: str | None = None, auto_login: bool | None = None) -> None:
    """Записывает .env. None означает "оставить как было"."""
    old_login, old_password = credentials()
    url = base_url() if url is None else url.strip().rstrip("/")
    login = old_login if login is None else login.strip()
    password = old_password if password is None else password
    browser_name = browser() if browser_name is None else browser_name
    auto_login = autologin() if auto_login is None else auto_login
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    ENV_FILE.write_text(
        "# Адрес тестового стенда и настройки автотестов.\n"
        "# Этот файл нельзя никому отправлять.\n"
        f"{KEY_URL}={_quote(url)}\n"
        f"{KEY_LOGIN}={_quote(login)}\n"
        f"{KEY_PASSWORD}={_quote(password)}\n"
        f"{KEY_BROWSER}={_quote(browser_name)}\n"
        f"{KEY_AUTOLOGIN}={_quote('1' if auto_login else '0')}\n",
        encoding="utf-8",
    )


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8-sig").strip()  # utf-8-sig: файл могли править в Блокноте
    try:
        value = json.loads(text) if text else {}
    except json.JSONDecodeError as err:
        raise BrokenFile(f"Файл {path} повреждён (строка {err.lineno}): {err.msg}. "
                         "Исправь его или удали, если правил вручную.") from err
    return value if isinstance(value, dict) else {}


def save_json(path: Path, value: dict) -> None:
    """Пишет через временный файл: если запись оборвётся, прежний файл останется целым."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def load_testdata() -> dict:
    return load_json(TESTDATA_FILE)


def variant_rows(slug: str) -> list[tuple[str, dict]]:
    """Наборы данных одного тест-кейса: [(id, значения)]. Первый - основной ("base").

    Вариант хранит только свои значения; чего в нём нет, берётся из основного набора.
    Каждый набор - отдельный запуск того же сценария.
    """
    base = load_testdata().get(slug, {})
    rows = [("base", base)]
    for variant in load_json(VARIANTS_FILE).get(slug, []):
        rows.append((variant["id"], {**base, **variant.get("values", {})}))
    return rows
