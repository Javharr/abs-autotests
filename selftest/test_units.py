"""Рекордер: очистка записи от данных, правка шагов, операции сайта."""
from __future__ import annotations

import pytest

import config
from recorder import editor, service
from recorder.sanitizer import sanitize, slugify
from recorder.service import RecorderError
from recorder.steps import describe, layout
from selftest.conftest import DEMO, RAW_LOGIN, RAW_ONLY_OPEN, RAW_PAYMENT

SLUG = "novyy_platezh"


def code_of(slug: str = SLUG) -> str:
    return service.detail(slug)["code"]


def actions(slug: str = SLUG) -> list[str]:
    return [step["action"] for step in service.detail(slug)["steps"]]


# --- очистка записи ----------------------------------------------------------
def test_slugify():
    assert slugify("Создание платежа №1") == "sozdanie_platezha_1"
    assert slugify("!!!") == ""


def test_sanitize_moves_values_out_of_code():
    result = sanitize(RAW_PAYMENT, "pay", DEMO, "Платёж")
    assert result.values == {"schet_poluchatelya": "20208000900100001001", "summa": "150000",
                             "naznachenie_platezha": "Оплата по договору"}
    for value in result.values.values():
        assert value not in result.code
    assert DEMO not in result.code and 'page.goto("/")' in result.code
    assert "def test_pay(page: Page, td) -> None:" in result.code
    assert result.warnings == []
    compile(result.code, "x", "exec")


def test_sanitize_drops_recorder_fixture():
    """Фикстура рекордера перекрыла бы conftest.py: тест остался бы без адреса стенда и без входа."""
    code = sanitize(RAW_PAYMENT, "payment", "http://127.0.0.1:8770").code
    assert "browser_context_args" not in code and "import pytest" not in code
    assert "def test_payment(page: Page, td) -> None:" in code
    compile(code, "payment", "exec")


def test_sanitize_drops_click_before_typing_only():
    result = sanitize(RAW_PAYMENT, "pay", DEMO)
    assert result.code.count(".click()") == 2  # ссылка и кнопка остались, клики по полям ушли


def test_sanitize_same_field_twice_gets_two_keys():
    raw = RAW_ONLY_OPEN + '    page.get_by_label("Поиск").fill("Центр")\n    page.get_by_label("Поиск").fill("Центральный")\n'
    assert list(sanitize(raw, "s", DEMO).values) == ["poisk", "poisk_2"]


def test_sanitize_flags_data_left_in_locators():
    raw = RAW_ONLY_OPEN + '    page.get_by_role("row", name="20208000900100001001").click()\n'
    assert any("длинное число" in line for line in sanitize(raw, "s", DEMO).warnings)
    raw = RAW_PAYMENT + '    page.get_by_text("Оплата по договору").click()\n'
    assert any("совпадает с введённым" in line for line in sanitize(raw, "s", DEMO).warnings)


def test_sanitize_keeps_clearing_a_field():
    raw = RAW_ONLY_OPEN + '    page.get_by_label("Сумма").fill("")\n'
    result = sanitize(raw, "s", DEMO)
    assert result.values == {} and result.warnings == []


# --- шаги --------------------------------------------------------------------
def test_steps_are_readable():
    steps = describe(sanitize(RAW_PAYMENT, "pay", DEMO).code)
    assert [s["action"] for s in steps] == ["Открыть страницу", "Клик", "Ввод", "Ввод", "Ввод", "Клик"]
    assert steps[2]["target"] == "поле «Счёт получателя»" and steps[2]["value"] == {"key": "schet_poluchatelya"}


def test_editor_roundtrip_keeps_code_valid():
    code = sanitize(RAW_PAYMENT, "pay", DEMO).code
    code = editor.insert(code, 99, ['expect(page.get_by_text(td["expect_tekst"]).first).to_be_visible()'])
    code = editor.set_wait(code, 6, 30)
    assert layout(code).units[6].wait == 30
    code = editor.set_wait(code, 6, None)
    assert layout(code).units[6].wait == 5
    code = editor.set_expected(code, 5, "Платёж проведён")
    assert layout(code).units[5].expected == "Платёж проведён"
    code = editor.move(code, 5, -1)
    assert layout(code).units[4].expected == "Платёж проведён"  # комментарий едет вместе с шагом
    code = editor.toggle_optional(code, 4)
    assert layout(code).units[4].optional
    code = editor.toggle_optional(code, 4)
    assert layout(code).units[4].can_optional
    code = editor.set_expected(code, 4, "")
    assert "Ожидается" not in code
    for _ in range(7):
        code = editor.delete(code, 0)
    assert layout(code).units == []
    compile(code, "x", "exec")
    code = editor.insert(code, 0, ["page.reload()"])
    assert len(layout(code).units) == 1 and "pass" not in code


def test_editor_rejects_missing_step():
    with pytest.raises(editor.EditError):
        editor.delete(sanitize(RAW_PAYMENT, "pay", DEMO).code, 50)


# --- запись ------------------------------------------------------------------
def test_record_puts_code_in_project_and_values_in_secrets(box):
    done = service.record("Новый платёж")
    assert done["status"] == "ready" and done["slug"] == SLUG
    file = config.RECORDINGS_DIR / f"test_{SLUG}.py"
    assert "20208000900100001001" not in file.read_text(encoding="utf-8")
    assert config.load_testdata()[SLUG]["summa"] == "150000"
    example = config.load_json(config.EXAMPLE_DATA_FILE)[SLUG]
    assert set(example.values()) == {service.PLACEHOLDER}


def test_record_with_only_page_open_is_refused(box):
    box.raw = RAW_ONLY_OPEN
    with pytest.raises(RecorderError, match="только открытие страницы"):
        service.record("Пустой")
    assert service.list_tests() == []


def test_record_closed_without_file_is_refused(box):
    box.raw = None
    with pytest.raises(RecorderError, match="пустая"):
        service.record("Пустой")


def test_failed_rerecord_keeps_old_test(box):
    service.record("Новый платёж")
    before = code_of()
    box.raw = RAW_ONLY_OPEN
    with pytest.raises(RecorderError, match="Прежняя запись не тронута"):
        service.rerecord(SLUG)
    assert code_of() == before and config.load_testdata()[SLUG]["summa"] == "150000"


def test_title_with_long_number_is_refused(box):
    with pytest.raises(RecorderError, match="длинное число"):
        service.record("Перевод на счёт 20208000900100001001")
    service.record("Новый платёж")
    with pytest.raises(RecorderError, match="длинное число"):
        service.rename(SLUG, "Платёж 123456")
    assert service.rename(SLUG, "Платёж срочный")["title"] == "Платёж срочный"
    assert service.detail(SLUG)["title"] == "Платёж срочный"


def test_duplicate_name_is_refused(box):
    service.record("Новый платёж")
    with pytest.raises(RecorderError, match="уже есть"):
        service.record("новый  платёж")


def test_suspicious_recording_waits_for_review(box):
    box.raw = RAW_PAYMENT + '    page.get_by_role("row", name="20208000900100001001").click()\n'
    done = service.record("Новый платёж")
    assert done["status"] == "review" and not (config.RECORDINGS_DIR / f"test_{SLUG}.py").exists()
    detail = service.detail(SLUG)
    assert detail["warnings"]
    with pytest.raises(RecorderError, match="ошибка"):
        service.accept(SLUG, "def broken(:\n")
    service.accept(SLUG, detail["code"].replace('name="20208000900100001001"', 'name="Итого"'))
    assert service.detail(SLUG)["status"] == "ready"
    assert "20208000900100001001" not in code_of()


def test_rerecord_keeps_preconditions_and_drops_stale_variant_values(box):
    service.record("Новый платёж")
    service.set_note(SLUG, "test", "pre", "Операционный день открыт\nЕсть счёт")
    rows = service.detail(SLUG)["variants"]
    rows.append({"id": None, "name": "Большая сумма", "values": {**rows[0]["values"], "summa": "900"}})
    service.save_data(SLUG, rows)
    box.raw = RAW_ONLY_OPEN + '    page.get_by_role("link", name="Платежи").click()\n'
    service.rerecord(SLUG)
    detail = service.detail(SLUG)
    assert detail["preconditions"] == "Операционный день открыт\nЕсть счёт"
    assert detail["data"] == {} and all(v["values"] == {} for v in detail["variants"])


def test_record_more_inserts_steps_and_keeps_data(box):
    service.record("Новый платёж")
    box.raw = RAW_ONLY_OPEN + '    page.get_by_label("Сумма").fill("777")\n    page.get_by_role("link", name="Платежи").click()\n'
    service.record_more(SLUG, 2)
    assert actions() == ["Открыть страницу", "Клик", "Ввод", "Клик", "Ввод", "Ввод", "Ввод", "Клик"]
    data = service.detail(SLUG)["data"]
    assert data["summa"] == "150000" and data["summa_2"] == "777"
    box.raw = RAW_ONLY_OPEN
    with pytest.raises(RecorderError, match="не изменён"):
        service.record_more(SLUG, 0)


# --- данные ------------------------------------------------------------------
def test_variants_are_saved_and_listed(box):
    service.record("Новый платёж")
    rows = service.detail(SLUG)["variants"]
    rows[0]["values"]["summa"] = "200"
    rows.append({"id": None, "name": "  Срочный  ", "values": {**rows[0]["values"], "summa": "5"}})
    detail = service.save_data(SLUG, rows)
    assert [v["name"] for v in detail["variants"]] == ["Основной", "Срочный"]
    assert detail["variants"][1]["values"]["summa"] == "5" and detail["data"]["summa"] == "200"
    assert config.variant_rows(SLUG)[1][1]["schet_poluchatelya"] == "20208000900100001001"
    assert service.list_tests()[0]["variants"] == 2
    with pytest.raises(RecorderError, match="много вариантов"):
        service.save_data(SLUG, rows + [{"id": None, "name": "x", "values": {}}] * 40)
    assert len(service.detail(SLUG)["variants"]) == 2


def test_unknown_keys_are_not_added(box):
    service.record("Новый платёж")
    rows = service.detail(SLUG)["variants"]
    rows[0]["values"]["hacked"] = "1"
    assert "hacked" not in service.save_data(SLUG, rows)["data"]


# --- описание словами --------------------------------------------------------
def test_notes_live_in_code_and_refuse_real_data(box):
    service.record("Новый платёж")
    service.set_note(SLUG, "test", "expect", "Открылась форма платежа", 1)
    assert "# Ожидается: Открылась форма платежа" in code_of()
    assert service.detail(SLUG)["units"][1]["expected"] == "Открылась форма платежа"
    with pytest.raises(RecorderError, match="длинное число"):
        service.set_note(SLUG, "test", "pre", "Счёт 20208000900100001001 открыт")
    with pytest.raises(RecorderError, match="значение из тестовых данных"):
        service.set_note(SLUG, "test", "expect", "Назначение: оплата по договору", 1)
    service.set_note(SLUG, "test", "expect", "", 1)
    assert "Ожидается" not in code_of()
    service.set_note(SLUG, "test", "pre", "")
    assert service.detail(SLUG)["preconditions"] == ""
    compile(code_of(), "x", "exec")


def test_card_fields_live_in_code_and_survive_rerecord(box):
    service.record("Новый платёж")
    service.set_note(SLUG, "test", "desc", "Проверяет создание платежа\nоперационистом")
    service.set_note(SLUG, "test", "pre", "Есть счёт")
    service.set_note(SLUG, "test", "priority", "Высокий")
    service.set_note(SLUG, "test", "labels", "платежи,  смоук; Платежи")
    detail = service.detail(SLUG)
    assert detail["description"] == "Проверяет создание платежа\nоперационистом"
    assert (detail["preconditions"], detail["priority"], detail["labels"]) == ("Есть счёт", "Высокий", ["платежи", "смоук"])
    assert "# Приоритет: Высокий" in code_of() and "# Метки: платежи, смоук" in code_of()
    listed = service.list_tests()[0]
    assert (listed["priority"], listed["labels"]) == ("Высокий", ["платежи", "смоук"])
    with pytest.raises(RecorderError, match="Неизвестный приоритет"):
        service.set_note(SLUG, "test", "priority", "Срочно")
    with pytest.raises(RecorderError, match="длинное число"):
        service.set_note(SLUG, "test", "labels", "счёт 20208000900100001001")
    service.rerecord(SLUG)
    detail = service.detail(SLUG)
    assert (detail["description"], detail["preconditions"], detail["priority"], detail["labels"]) == (
        "Проверяет создание платежа\nоперационистом", "Есть счёт", "Высокий", ["платежи", "смоук"])
    service.set_note(SLUG, "test", "priority", "Средний")
    service.set_note(SLUG, "test", "labels", "")
    service.set_note(SLUG, "test", "desc", "")
    assert "Приоритет" not in code_of() and "Метки" not in code_of() and "Описание" not in code_of()
    assert service.detail(SLUG)["preconditions"] == "Есть счёт"
    compile(code_of(), "x", "exec")


# --- правка шагов ------------------------------------------------------------
def test_added_check_keeps_its_text_in_data(box):
    service.record("Новый платёж")
    assert service.detail(SLUG)["has_checks"] is False
    detail = service.edit_steps(SLUG, "test", "add", spec={"type": "check_text", "text": "Платёж проведён"})
    assert detail["has_checks"] and detail["data"]["expect_tekst"] == "Платёж проведён"
    assert "Платёж проведён" not in detail["code"]
    detail = service.edit_steps(SLUG, "test", "wait", 6, seconds=60)
    assert detail["units"][6]["wait"] == 60
    with pytest.raises(RecorderError, match="от 1 до 600"):
        service.edit_steps(SLUG, "test", "wait", 6, seconds=100000)
    detail = service.edit_steps(SLUG, "test", "delete", 6)
    assert "expect_tekst" not in detail["data"]  # значение удалённого шага не остаётся в данных


def test_step_options_and_order(box):
    service.record("Новый платёж")
    detail = service.edit_steps(SLUG, "test", "optional", 1)
    assert detail["units"][1]["optional"] and detail["steps"][1]["action"] == "Клик, если появится"
    detail = service.edit_steps(SLUG, "test", "down", 1)
    assert detail["steps"][2]["action"] == "Клик, если появится"
    with pytest.raises(RecorderError):
        service.edit_steps(SLUG, "test", "optional", 3)
    for spec in ({"type": "pause", "seconds": 2}, {"type": "press", "key": "Enter"}, {"type": "reload"}):
        service.edit_steps(SLUG, "test", "add", spec=spec)
    assert actions()[-3:] == ["Пауза", "Клавиша", "Обновить страницу"]
    for bad in ({"type": "pause", "seconds": 0}, {"type": "press", "key": "F13"}, {"type": "check_text", "text": " "},
                {"type": "nope"}):
        with pytest.raises(RecorderError):
            service.edit_steps(SLUG, "test", "add", spec=bad)
    compile(code_of(), "x", "exec")


def test_block_takes_steps_and_their_values(box):
    service.record("Новый платёж")
    service.make_block(SLUG, 2, 4, "Заполнить платёж")
    detail = service.detail(SLUG)
    assert [s["action"] for s in detail["steps"]] == ["Открыть страницу", "Клик", "Блок", "Клик"]
    assert detail["data"] == {} and [k["key"] for k in detail["block_keys"]] == ["schet_poluchatelya", "summa", "naznachenie_platezha"]
    block = service.detail("zapolnit_platezh", "block")
    assert block["data"]["summa"] == "150000" and block["used_in"][0]["slug"] == SLUG
    # значение блока можно заменить в тест-кейсе
    rows = detail["variants"]
    rows[0]["values"]["summa"] = "42"
    assert service.save_data(SLUG, rows)["variants"][0]["values"]["summa"] == "42"
    with pytest.raises(RecorderError, match="используется"):
        service.delete("zapolnit_platezh", "block")
    with pytest.raises(RecorderError, match="Блок внутри блока"):
        service.make_block(SLUG, 1, 2, "Ещё блок")
    service.edit_steps(SLUG, "test", "delete", 2)
    service.delete("zapolnit_platezh", "block")
    assert service.list_blocks() == []


def test_delete_removes_everything(box):
    service.record("Новый платёж")
    service.delete(SLUG)
    assert service.list_tests() == [] and SLUG not in config.load_testdata()
    assert SLUG not in config.load_json(config.EXAMPLE_DATA_FILE)
    with pytest.raises(RecorderError, match="нет"):
        service.detail(SLUG)


# --- вход --------------------------------------------------------------------
def test_login_recording_enables_autologin_and_can_be_undone(box):
    box.raw = RAW_LOGIN
    done = service.record_login()
    assert done == {"kind": "login", "typed": True, "clean": True}
    setup = service.get_setup()
    assert setup["session_at"] and setup["can_autologin"] and not setup["session_foreign"] and not setup["can_restore_session"]
    assert config.load_testdata()[config.LOGIN_DATA_KEY] == {"login": "demo", "parol": "demo"}
    login_code = (config.RECORDINGS_DIR / config.LOGIN_RECORDING).read_text(encoding="utf-8")
    assert "demo" not in login_code.replace("demo/", "")

    # вторая запись: окно закрыли, не войдя
    box.raw, box.session = RAW_ONLY_OPEN, '{"cookies": [], "origins": [], "second": true}'
    assert service.record_login()["typed"] is False
    setup = service.get_setup()
    assert not setup["can_autologin"] and setup["can_restore_session"]
    setup = service.restore_login()
    assert setup["can_autologin"] and not setup["can_restore_session"]
    assert "second" not in config.AUTH_FILE.read_text(encoding="utf-8")
    assert config.load_testdata()[config.LOGIN_DATA_KEY]["parol"] == "demo"
    assert "Пароль" in (config.RECORDINGS_DIR / config.LOGIN_RECORDING).read_text(encoding="utf-8")


def test_login_without_saved_session_keeps_old_one(box):
    box.raw = RAW_LOGIN
    service.record_login()
    old = config.AUTH_FILE.read_text(encoding="utf-8")
    box.session = None
    with pytest.raises(RecorderError, match="прежний вход не тронут"):
        service.record_login()
    assert config.AUTH_FILE.read_text(encoding="utf-8") == old and service.get_setup()["can_autologin"]


def test_session_from_another_stand_is_noticed(box):
    box.raw = RAW_LOGIN
    service.record_login()
    assert service.save_setup("https://other.example")["session_foreign"] is True


def test_settings_validation(box):
    with pytest.raises(RecorderError, match="http"):
        service.save_setup("стенд")
    with pytest.raises(RecorderError, match="браузер"):
        service.save_setup(DEMO, browser_name="netscape")
    setup = service.save_setup(DEMO + "/", browser_name="chrome", auto_login=False)
    assert (setup["base_url"], setup["browser"], setup["autologin"]) == (DEMO, "chrome", False)
    config.save_settings(password="it's a \\ secret")
    assert config.credentials()[1] == "it's a \\ secret" and config.base_url() == DEMO


def test_broken_data_file_gives_clear_message(box):
    config.TESTDATA_FILE.write_text("{oops", encoding="utf-8")
    with pytest.raises(config.BrokenFile, match="повреждён"):
        service.list_tests()


# --- разбор падения ----------------------------------------------------------
def test_failure_is_explained_in_plain_words(box):
    service.record("Новый платёж")
    service.edit_steps(SLUG, "test", "add", spec={"type": "check_text", "text": "Платёж проведён"})
    lay = layout(code_of())
    report = f"recordings/test_{SLUG}.py:{lay.units[6].start}: in test\nE   AssertionError: Locator expected to be visible"
    step = service._failed_step(SLUG, report, {"expect_tekst": "Платёж проведён"})
    assert step["index"] == 6 and "Ждали: «Платёж проведён»" in step["hint"]
    report = f"recordings/test_{SLUG}.py:{lay.units[1].start}: in test\nE   TimeoutError: Timeout 30000ms exceeded.\n<Page url='http://x/login'>"
    step = service._failed_step(SLUG, report)
    assert step["index"] == 1 and "не дождался" in step["hint"] and "страница входа" in step["hint"]
    assert service._failed_step(SLUG, "no traceback here") is None
