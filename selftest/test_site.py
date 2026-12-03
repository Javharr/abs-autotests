"""Сайт целиком: открываем его в браузере и проходим путь человека, который не пишет код.

Рекордер подменён готовой записью (selftest/site_launcher.py), всё остальное настоящее:
страница, сервер, правка шагов, запуск тестов на учебном стенде.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from selftest.conftest import RAW_LOGIN, RAW_ONLY_OPEN, RAW_PAYMENT

PROJECT = Path(__file__).resolve().parent.parent
COPIED = ("config.py", "conftest.py", "helpers.py", "login_replay.py", "pytest.ini", "ui.py", "record.py",
          "recorder", "demo", "pages", "selftest")


class Site:
    def __init__(self, root: Path, port: int) -> None:
        self.root, self.url = root, f"http://127.0.0.1:{port}"
        self.project, self.secrets, self.fake = root / "project", root / "secrets", root / "fake"

    def will_record(self, raw: str | None) -> None:
        (self.fake / "raw.py").unlink(missing_ok=True)
        if raw is not None:
            (self.fake / "raw.py").write_text(raw, encoding="utf-8")

    def api(self, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as err:
            return {"http": err.code, **json.loads(err.read())}

    def code(self, slug: str) -> str:
        return (self.project / "recordings" / f"test_{slug}.py").read_text(encoding="utf-8")

    def data(self) -> dict:
        return json.loads((self.secrets / "testdata.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("site")
    made = Site(root, _free_port())
    for name in COPIED:
        source = PROJECT / name
        if source.is_dir():
            shutil.copytree(source, made.project / name, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            made.project.mkdir(exist_ok=True)
            shutil.copy2(source, made.project / name)
    for folder in ("recordings", "blocks", "data", "tests"):
        (made.project / folder).mkdir()
    (made.project / "blocks" / "__init__.py").write_text("", encoding="utf-8")
    made.fake.mkdir()
    env = {**os.environ, "ABS_SECRETS_DIR": str(made.secrets), "ABS_FAKE_DIR": str(made.fake),
           "ABS_UI_PORT": made.url.rsplit(":", 1)[1], "PYTHONUTF8": "1"}
    for key in ("ABS_BASE_URL", "ABS_BROWSER", "ABS_AUTOLOGIN"):
        env.pop(key, None)
    process = subprocess.Popen([sys.executable, str(made.project / "selftest" / "site_launcher.py")], env=env,
                               cwd=made.project, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(made.url + "/api/state")
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("сайт не запустился")
        yield made
    finally:
        process.terminate()
        process.wait(timeout=10)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def ui(site: Site, page: Page):
    """Открытая страница сайта. Любая ошибка JavaScript на странице роняет проверку."""
    problems: list[str] = []
    page.on("pageerror", lambda err: problems.append(str(err)))
    # отказ сервера (400) браузер тоже пишет в консоль; это не ошибка страницы, такие случаи проверяются отдельно
    page.on("console", lambda msg: problems.append(msg.text)
            if msg.type == "error" and "Failed to load resource" not in msg.text else None)
    page.set_default_timeout(10000)
    page.goto(site.url)
    expect(page.locator("#fact-stand")).not_to_be_empty()
    yield page
    assert not problems, problems


def strip(page: Page):
    return page.locator("#strip")


def record(site: Site, page: Page, name: str, raw: str = RAW_PAYMENT) -> None:
    site.will_record(raw)
    page.get_by_label("Новый тест-кейс").fill(name)
    page.get_by_role("button", name="Записать", exact=True).click()
    expect(page.locator(".head h1")).to_have_text(name)


def wait_idle(site: Site) -> None:
    for _ in range(600):
        if site.api("/api/state")["job"]["state"] != "running":
            return
        time.sleep(0.1)
    raise AssertionError("действие не закончилось за минуту")


def run_and_wait(site: Site, page: Page) -> None:
    page.locator(".head").get_by_role("button", name=re.compile("^Запустить")).click()
    expect(strip(page)).to_contain_text("Идёт запуск")
    expect(strip(page)).to_contain_text(re.compile("прошёл|упал|Прошло"), timeout=90000)


# --- первый запуск -----------------------------------------------------------
def test_first_steps_lead_to_a_recorded_login(site: Site, ui: Page):
    expect(ui.get_by_role("heading", name="Автотесты без кода")).to_be_visible()
    expect(ui.locator("#fact-stand")).to_contain_text("не указан")
    ui.get_by_role("button", name="Записать", exact=True).click()
    expect(strip(ui)).to_contain_text("Сначала введи название")
    ui.get_by_label("Новый тест-кейс").fill("Рано")
    ui.get_by_role("button", name="Записать", exact=True).click()
    expect(strip(ui)).to_contain_text("Не указан адрес стенда")

    ui.get_by_role("button", name="Учебный стенд").click()
    expect(ui.locator("#fact-stand")).to_contain_text("учебный")
    expect(strip(ui)).to_contain_text("Логин demo")

    site.will_record(RAW_LOGIN)
    ui.get_by_role("button", name="Записать вход").click()
    expect(strip(ui)).to_contain_text("Вход записан")
    expect(ui.locator("#fact-session")).to_contain_text("записан")
    assert site.data()["_login"] == {"login": "demo", "parol": "demo"}


def test_settings(site: Site, ui: Page):
    ui.get_by_role("button", name="Настройки").click()
    address = ui.get_by_label("Адрес тестового стенда")
    address.fill("стенд")
    ui.keyboard.press("Enter")
    # браузер сам не пропускает адрес без http(s); на сервер такой запрос не уходит
    assert site.api("/api/settings", {"base_url": "стенд"})["http"] == 400
    address.fill("http://127.0.0.1:8770/")
    ui.get_by_role("button", name="Сохранить").click()
    expect(strip(ui)).to_contain_text("сохранён")
    expect(ui.get_by_text("Перед запуском тестов сайт сам входит")).to_be_visible()

    ui.get_by_label("Браузер", exact=True).select_option("chrome")
    expect(ui.locator(".toast")).to_have_text("Сохранено")
    assert site.api("/api/state")["setup"]["browser"] == "chrome"
    ui.get_by_label("Браузер", exact=True).select_option("chromium")
    expect(ui.get_by_label("Браузер", exact=True)).to_have_value("chromium")
    auto = ui.get_by_label("Входить в систему автоматически")
    auto.uncheck()
    expect(ui.get_by_text("Перед запуском тестов сайт сам входит")).to_be_hidden()
    ui.get_by_label("Входить в систему автоматически").check()
    wait_for = lambda: site.api("/api/state")["setup"]["autologin"]  # noqa: E731
    expect(ui.get_by_text("Перед запуском тестов сайт сам входит")).to_be_visible()
    assert wait_for() is True

    # вход от другого стенда замечаем
    address = ui.get_by_label("Адрес тестового стенда")
    address.fill("https://other.example")
    ui.get_by_role("button", name="Сохранить").click()
    expect(ui.locator("#fact-session")).to_contain_text("от другого стенда")
    ui.get_by_role("button", name="Учебный стенд").click()
    expect(ui.locator("#fact-session")).to_contain_text("записан")


def test_failed_login_recording_can_be_undone(site: Site, ui: Page):
    ui.get_by_role("button", name="Настройки").click()
    site.will_record(RAW_ONLY_OPEN)
    ui.get_by_role("button", name="Записать вход заново").click()
    expect(strip(ui)).to_contain_text("ничего не вводилось")
    ui.get_by_role("button", name="Настройки").click()
    expect(ui.get_by_text("автоматически входить нечем")).to_be_visible()
    ui.get_by_role("button", name="Вернуть прежний вход").click()
    expect(strip(ui)).to_contain_text("Прежний вход возвращён")
    expect(ui.get_by_text("Перед запуском тестов сайт сам входит")).to_be_visible()
    expect(ui.get_by_role("button", name="Вернуть прежний вход")).to_be_hidden()

    (site.fake / "no_session").write_text("", encoding="utf-8")
    try:
        ui.get_by_role("button", name="Записать вход заново").click()
        expect(strip(ui)).to_contain_text("прежний вход не тронут")
    finally:
        (site.fake / "no_session").unlink()
    assert site.api("/api/state")["setup"]["can_autologin"]


def test_help_page(ui: Page):
    ui.get_by_role("button", name="Как пользоваться").click()
    expect(ui.get_by_role("heading", name="Как пользоваться")).to_be_visible()
    ui.get_by_text("Тест упал, хотя руками всё работает").click()
    expect(ui.get_by_text("Чаще всего система отвечала дольше")).to_be_visible()
    ui.get_by_title("На главную").click()
    expect(ui.locator(".hero")).to_be_visible()


# --- запись и правка ---------------------------------------------------------
def test_record_edit_and_run(site: Site, ui: Page):
    record(site, ui, "Платёж обычный")
    slug = "platezh_obychnyy"
    expect(strip(ui)).to_contain_text("Вынесено значений в данные: 3")
    expect(ui.locator("table.steps tbody tr")).to_have_count(6)
    expect(ui.get_by_text("нет ни одной автопроверки")).to_be_visible()
    expect(ui.get_by_label("Значение summa")).to_have_value("150000")
    assert "150000" not in site.code(slug)

    # проверка: пустой текст не принимается, нормальный добавляет шаг
    ui.get_by_role("button", name="Добавить шаг").first.click()
    ui.get_by_role("button", name="Добавить шаг").last.click()
    expect(ui.locator("table.steps tbody tr")).to_have_count(6)
    ui.get_by_placeholder("например: Документ проведён").fill("Платёж проведён")
    ui.keyboard.press("Enter")
    expect(ui.locator("table.steps tbody tr")).to_have_count(7)
    expect(ui.get_by_text("нет ни одной автопроверки")).to_be_hidden()
    expect(ui.get_by_text("Автопроверка", exact=True)).to_be_visible()

    # описание словами сохраняется само и попадает в код комментарием
    ui.get_by_label("Предусловия").fill("Пользователь вошёл в систему")
    ui.get_by_label("Шаг 6: ожидаемый результат").fill("Открылась карточка платежа")
    ui.keyboard.press("Enter")
    expect(ui.locator(".toast")).to_have_text("Сохранено")
    code = site.code(slug)
    assert "#   Пользователь вошёл в систему" in code and "# Ожидается: Открылась карточка платежа" in code
    # поля карточки как в трекере задач: описание, приоритет, метки
    ui.get_by_label("Описание").fill("Проверяет создание платежа")
    ui.get_by_label("Метки").fill("платежи, смоук")
    ui.keyboard.press("Enter")
    expect(ui.locator(".tags .loz")).to_have_text(["платежи", "смоук"])
    ui.get_by_label("Приоритет").select_option("Высокий")
    expect(ui.locator("#list .item svg title")).to_have_text("Приоритет: Высокий")
    code = site.code(slug)
    assert "#   Проверяет создание платежа" in code and "# Приоритет: Высокий" in code and "# Метки: платежи, смоук" in code
    # реальные данные в описание не пускаем
    note = ui.get_by_label("Шаг 2: ожидаемый результат")
    note.fill("Счёт 20208000900100001001 найден")
    ui.keyboard.press("Enter")
    expect(strip(ui)).to_contain_text("длинное число")
    expect(note).to_have_class(re.compile("err"))
    assert "20208000900100001001" not in site.code(slug)
    note.fill("")
    ui.keyboard.press("Enter")
    expect(note).not_to_have_class(re.compile("err"))

    run_and_wait(site, ui)
    expect(strip(ui)).to_contain_text("прошёл")
    expect(ui.locator(".facts-card .loz >> nth=0")).to_have_text("Прошёл")

    # меняем данные прямо в шаге: тест должен упасть на проверке стенда, и сайт объясняет где
    ui.get_by_label("Значение schet_poluchatelya").fill("123")
    ui.keyboard.press("Enter")
    expect(ui.locator(".toast")).to_have_text("Сохранено")
    assert site.data()[slug]["schet_poluchatelya"] == "123"
    run_and_wait(site, ui)
    expect(strip(ui)).to_contain_text("упал")
    expect(ui.get_by_text("Остановился на шаге 7")).to_be_visible()
    expect(ui.get_by_text("Ждали: «Платёж проведён»")).to_be_visible()
    expect(ui.get_by_alt_text("Скриншот страницы в момент падения теста")).to_be_visible()
    ui.get_by_role("button", name="Показать шаг").click()
    expect(ui.locator("tr.failed")).to_have_count(1)
    expect(ui.locator("#list .loz")).to_contain_text(["Упал"])
    ui.get_by_title("На главную").click()
    expect(ui.get_by_role("button", name=re.compile("Перезапустить упавшие"))).to_be_visible()
    expect(ui.locator(".counts .bad b")).to_have_text("1")


def test_step_buttons(site: Site, ui: Page):
    record(site, ui, "Платёж для правок")
    rows = ui.locator("table.steps tbody tr")
    expect(rows.nth(1)).to_contain_text("ссылка «Новый платёж»")
    ui.get_by_label("Шаг 2: ниже").click()
    expect(rows.nth(2)).to_contain_text("ссылка «Новый платёж»")
    ui.get_by_label("Шаг 3: выше").click()
    expect(rows.nth(1)).to_contain_text("ссылка «Новый платёж»")
    rows.nth(1).get_by_label("если появится").check()
    expect(rows.nth(1)).to_contain_text("Клик, если появится")
    assert "click_if_present(" in site.code("platezh_dlya_pravok")

    ui.get_by_label("Шаг 4: удалить").click()
    dialog = ui.get_by_role("dialog")
    expect(dialog).to_contain_text("Удалить шаг 4?")
    dialog.get_by_role("button", name="Отмена").click()
    expect(rows).to_have_count(6)
    ui.get_by_label("Шаг 4: удалить").click()
    ui.get_by_role("dialog").get_by_role("button", name="Удалить").click()
    expect(rows).to_have_count(5)
    assert "summa" not in site.data()["platezh_dlya_pravok"]

    # остальные виды шагов
    for kind, shown in (("Пауза", "Пауза"), ("Нажать клавишу", "Клавиша"), ("Обновить страницу", "Обновить страницу"),
                        ("Дождаться, пока появится текст", "Проверка: видно на странице")):
        ui.get_by_role("button", name="Добавить шаг").first.click()
        ui.get_by_label("Что добавить").select_option(label=kind)
        if "текст" in kind:
            ui.get_by_placeholder("например: Документ проведён").fill("Платежи")
        ui.get_by_role("button", name="Добавить шаг").last.click()
        expect(rows.last).to_contain_text(shown)
    expect(rows.last.get_by_label("Сколько ждать результата")).to_have_value("30")
    rows.last.get_by_label("Сколько ждать результата").select_option("60")
    expect(rows.last.get_by_label("Сколько ждать результата")).to_have_value("60")
    assert "timeout=60000" in site.code("platezh_dlya_pravok")
    compile(site.code("platezh_dlya_pravok"), "x", "exec")


def test_variants_save_themselves_and_each_runs(site: Site, ui: Page):
    record(site, ui, "Платёж с вариантами")
    slug = "platezh_s_variantami"
    ui.get_by_role("button", name="Добавить шаг").first.click()
    ui.get_by_placeholder("например: Документ проведён").fill("Платёж проведён")
    ui.keyboard.press("Enter")
    ui.get_by_role("tab", name=re.compile("Данные и варианты")).click()
    ui.get_by_role("button", name="Добавить вариант").click()
    expect(ui.get_by_role("tab", name="Данные и варианты (2)")).to_be_visible()
    name = ui.get_by_label("Название варианта")
    expect(name).to_be_focused()
    name.fill("Плохой счёт")
    ui.get_by_label("schet_poluchatelya, Плохой счёт").fill("77")
    ui.get_by_label("summa, Плохой счёт").click()
    expect(ui.locator(".toast")).to_have_text("Сохранено")
    ui.reload()
    ui.get_by_text("Платёж с вариантами").first.click()
    ui.get_by_role("tab", name=re.compile("Данные и варианты")).click()
    expect(ui.get_by_label("schet_poluchatelya, Плохой счёт")).to_have_value("77")
    expect(ui.get_by_label("Название варианта")).to_have_value("Плохой счёт")

    run_and_wait(site, ui)
    expect(strip(ui)).to_contain_text("упал")
    expect(ui.get_by_text("Упало 1 из 2")).to_be_visible()
    expect(ui.get_by_text("Вариант «Плохой счёт»: что пошло не так")).to_be_visible()
    expect(ui.locator("#list")).to_contain_text("1 из 2")

    ui.get_by_role("tab", name=re.compile("Данные и варианты")).click()
    ui.get_by_label("Удалить вариант Плохой счёт").click()
    ui.get_by_role("dialog").get_by_role("button", name="Удалить").click()
    expect(ui.get_by_role("tab", name="Данные и варианты (1)")).to_be_visible()
    assert json.loads((site.secrets / "variants.json").read_text(encoding="utf-8"))[slug] == []


def test_blocks(site: Site, ui: Page):
    record(site, ui, "Платёж с блоком")
    ui.get_by_role("button", name="Вынести шаги в блок").click()
    ui.get_by_label("С какого шага").select_option("2")
    ui.get_by_label("По какой шаг").select_option("4")
    ui.get_by_label("Название блока").fill("Заполнить форму платежа")
    ui.get_by_role("button", name="Создать блок").click()
    expect(strip(ui)).to_contain_text("Блок «Заполнить форму платежа» создан")
    rows = ui.locator("table.steps tbody tr")
    expect(rows).to_have_count(4)
    expect(rows.nth(2)).to_contain_text("Блок")
    rows.nth(2).get_by_role("button", name="Заполнить форму платежа").click()
    expect(ui.locator(".crumbs")).to_contain_text("Блоки")
    expect(ui.locator("table.steps tbody tr")).to_have_count(3)
    expect(ui.get_by_label("Значение summa")).to_have_value("150000")
    ui.get_by_role("button", name="Удалить", exact=True).click()
    ui.get_by_role("dialog").get_by_role("button", name="Удалить").click()
    expect(strip(ui)).to_contain_text("Блок используется")

    # блок вставляется в другой тест-кейс, и тот проходит
    record(site, ui, "Платёж из блока", RAW_ONLY_OPEN + '    page.get_by_role("navigation").get_by_role("link", name="Новый платёж").click()\n')
    for kind, text in (("Вставить блок", None), ("Проверка: на странице виден текст", "Сумма должна быть больше нуля")):
        ui.get_by_role("button", name="Добавить шаг").first.click()
        ui.get_by_label("Что добавить").select_option(label=kind)
        if text:
            ui.get_by_placeholder("например: Документ проведён").fill(text)
        ui.get_by_role("button", name="Добавить шаг").last.click()
    ui.get_by_role("button", name="Добавить шаг").first.click()
    ui.get_by_label("Что добавить").select_option(label="Нажать клавишу")
    ui.get_by_label("Куда поставить").select_option(label="после шага 3")
    ui.get_by_role("button", name="Добавить шаг").last.click()
    expect(ui.locator("table.steps tbody tr")).to_have_count(5)
    ui.get_by_role("tab", name=re.compile("Данные и варианты")).click()
    expect(ui.get_by_text("Значения блока «Заполнить форму платежа»")).to_be_visible()
    ui.get_by_label("summa, Основной").fill("0")
    ui.get_by_label("naznachenie_platezha, Основной").click()
    expect(ui.locator(".toast")).to_have_text("Сохранено")
    run_and_wait(site, ui)
    expect(strip(ui)).to_contain_text("прошёл")


def test_suspicious_recording_goes_to_review(site: Site, ui: Page):
    record(site, ui, "Платёж подозрительный", RAW_PAYMENT + '    page.get_by_role("row", name="20208000900100001001").click()\n')
    expect(strip(ui)).to_contain_text("пока не попала в проект")
    expect(ui.get_by_text("совпадает с введённым значением")).to_be_visible()
    expect(ui.locator(".head").get_by_role("button", name="Запустить")).to_be_hidden()
    assert not (site.project / "recordings" / "test_platezh_podozritelnyy.py").exists()
    editor = ui.get_by_label("Код записи")
    editor.fill(editor.input_value().replace('name="20208000900100001001"', 'name="Итого"'))
    ui.get_by_role("button", name="Реальных данных нет, сохранить в проект").click()
    expect(strip(ui)).to_contain_text("сохранена в проект")
    assert "20208000900100001001" not in site.code("platezh_podozritelnyy")


def test_bad_recordings_and_names_are_refused(site: Site, ui: Page):
    before = len(site.api("/api/state")["tests"])
    site.will_record(RAW_ONLY_OPEN)
    ui.get_by_label("Новый тест-кейс").fill("Пустая запись")
    ui.get_by_role("button", name="Записать", exact=True).click()
    expect(strip(ui)).to_contain_text("только открытие страницы")
    site.will_record(None)
    ui.get_by_label("Новый тест-кейс").fill("Пустая запись")
    ui.get_by_role("button", name="Записать", exact=True).click()
    expect(strip(ui)).to_contain_text("Запись пустая")
    ui.get_by_label("Новый тест-кейс").fill("Перевод 20208000900100001001")
    ui.get_by_role("button", name="Записать", exact=True).click()
    expect(strip(ui)).to_contain_text("В названии длинное число")
    assert len(site.api("/api/state")["tests"]) == before


def test_rename_rerecord_more_and_delete(site: Site, ui: Page):
    record(site, ui, "Платёж временный")
    ui.get_by_role("button", name="Переименовать").click()
    ui.get_by_label("Название", exact=True).fill("Платёж постоянный")
    ui.keyboard.press("Enter")
    expect(ui.locator(".head h1")).to_have_text("Платёж постоянный")
    expect(ui.locator("#list")).to_contain_text("Платёж постоянный")

    site.will_record(RAW_ONLY_OPEN + '    page.get_by_role("link", name="Платежи").first.click()\n')
    ui.get_by_role("button", name="Дозаписать шаги").click()
    ui.get_by_role("button", name="Открыть браузер и записать").click()
    expect(strip(ui)).to_contain_text("Новые шаги добавлены")
    expect(ui.locator("table.steps tbody tr")).to_have_count(7)

    site.will_record(RAW_ONLY_OPEN)
    ui.get_by_role("button", name="Перезаписать").click()
    ui.get_by_role("dialog").get_by_role("button", name="Перезаписать").click()
    expect(strip(ui)).to_contain_text("Прежняя запись не тронута")
    expect(ui.locator("table.steps tbody tr")).to_have_count(7)

    ui.get_by_role("button", name="Удалить", exact=True).click()
    ui.get_by_role("dialog").get_by_role("button", name="Удалить").click()
    expect(strip(ui)).to_contain_text("удалён")
    expect(ui.locator("#list")).not_to_contain_text("Платёж постоянный")
    assert "platezh_vremennyy" not in site.data()


def test_search_and_filters(site: Site, ui: Page):
    ui.get_by_placeholder("Поиск по названию").fill("вариантами")
    expect(ui.locator("#list .item")).to_have_count(1)
    ui.get_by_placeholder("Поиск по названию").fill("такого нет")
    expect(ui.locator("#list")).to_contain_text("ничего не подходит")
    ui.get_by_placeholder("Поиск по названию").fill("")
    ui.locator("#filters").get_by_role("button", name=re.compile("Блоки")).click()
    expect(ui.locator("#list")).to_contain_text("Заполнить форму платежа")
    ui.locator("#filters").get_by_role("button", name=re.compile("Все")).click()


# --- защита и вход -----------------------------------------------------------
def test_test_case_cannot_be_changed_while_it_runs(site: Site, ui: Page):
    record(site, ui, "Платёж долгий")
    ui.get_by_role("button", name="Добавить шаг").first.click()
    ui.get_by_label("Что добавить").select_option(label="Пауза")
    ui.get_by_label("Сколько секунд подождать").fill("3")
    ui.get_by_role("button", name="Добавить шаг").last.click()
    expect(ui.locator("table.steps tbody tr")).to_have_count(7)
    ui.locator(".head").get_by_role("button", name="Запустить").click()
    expect(strip(ui)).to_contain_text("Идёт запуск")
    refused = site.api("/api/step", {"slug": "platezh_dolgiy", "op": "delete", "index": 0})
    assert refused["http"] == 400 and "Дождись окончания" in refused["error"]
    assert site.api("/api/settings", {"base_url": "http://x.example"})["http"] == 400
    ui.get_by_role("button", name="Остановить").click()
    expect(strip(ui)).to_contain_text("Запуск остановлен", timeout=30000)
    wait_idle(site)
    assert site.api("/api/test?slug=platezh_dolgiy")["last_run"] is None  # прерванный запуск не считается падением


def test_tests_log_in_by_themselves_when_session_is_stale(site: Site, ui: Page):
    """Сессия протухла (её нет на стенде, и файл старый) - перед запуском сайт входит заново сам."""
    record(site, ui, "Платёж после перерыва")
    ui.get_by_role("button", name="Добавить шаг").first.click()
    ui.get_by_placeholder("например: Документ проведён").fill("Платёж проведён")
    ui.keyboard.press("Enter")
    auth = site.secrets / "auth.json"
    auth.write_text('{"cookies": [], "origins": []}', encoding="utf-8")
    os.utime(auth, (time.time() - 3600, time.time() - 3600))
    run_and_wait(site, ui)
    expect(strip(ui)).to_contain_text("прошёл")
    assert "sid" in auth.read_text(encoding="utf-8")

    # автовход не удался (пароль сменили): тест падает, и сайт говорит почему
    data = site.data()
    data["_login"]["parol"] = "wrong"
    (site.secrets / "testdata.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    auth.write_text('{"cookies": [], "origins": []}', encoding="utf-8")
    os.utime(auth, (time.time() - 3600, time.time() - 3600))
    run_and_wait(site, ui)
    expect(strip(ui)).to_contain_text("упал")
    expect(ui.get_by_text("страница входа")).to_be_visible()
    data["_login"]["parol"] = "demo"
    (site.secrets / "testdata.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_foreign_requests_are_refused(site: Site):
    request = urllib.request.Request(site.url + "/api/state", headers={"Host": "evil.example"})
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(request)
    assert caught.value.code == 403
    request = urllib.request.Request(site.url + "/api/delete", data=b"{}", headers={"Origin": "http://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(request)
    assert caught.value.code == 403
    refused = site.api("/api/step", {})
    assert refused["http"] == 400, refused
    request = urllib.request.Request(site.url + "/api/step", data=b"[1]", headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(request)
    assert caught.value.code == 400


def test_small_screen_and_dark_theme_do_not_break(site: Site, ui: Page):
    ui.emulate_media(color_scheme="dark")
    ui.set_viewport_size({"width": 390, "height": 800})
    ui.get_by_text("Платёж обычный").first.click()
    expect(ui.locator(".head h1")).to_have_text("Платёж обычный")
    assert ui.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
