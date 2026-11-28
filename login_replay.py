"""Автоматический вход: повторяет записанные шаги входа и сохраняет свежую сессию.

Сессия в банковских системах живёт недолго. Чтобы не записывать вход руками каждый раз,
перед запуском тестов шаги из записи входа (кнопка «Записать вход») проигрываются заново.
Если автоматический вход не удался, тесты идут с прежней сохранённой сессией.
"""
from __future__ import annotations

import importlib.util
import time

import config


def _recording():
    """Функция с шагами входа из записи (или None, если записи нет)."""
    for folder in (config.RECORDINGS_DIR, config.REVIEW_DIR):
        file = folder / config.LOGIN_RECORDING
        if file.exists():
            spec = importlib.util.spec_from_file_location("abs_login_recording", file)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return getattr(module, "test_login", None)
    return None


def _remember(error: str) -> None:
    meta = config.load_json(config.LOGIN_META_FILE)
    if meta.get("error", "") != error:
        meta["error"] = error
        config.save_json(config.LOGIN_META_FILE, meta)


def needed() -> bool:
    """Нужно ли входить заново: автовход включён, есть что повторять и сессия не свежая."""
    meta = config.load_json(config.LOGIN_META_FILE)
    if not config.autologin() or not meta.get("typed") or meta.get("base_url") != config.base_url():
        return False
    if not config.AUTH_FILE.exists():
        return True
    return time.time() - config.AUTH_FILE.stat().st_mtime > config.RELOGIN_AFTER


def refresh(browser, base_url: str) -> bool:
    """Входит в систему по записи и сохраняет сессию. Возвращает True, если получилось."""
    if not needed():
        return False
    try:
        steps = _recording()
        values = config.load_testdata().get(config.LOGIN_DATA_KEY)
    except Exception as err:  # запись входа испорчена - работаем с прежней сессией
        _remember(f"Запись входа не читается: {err}")
        return False
    if steps is None or not values:
        return False
    context = browser.new_context(base_url=base_url, ignore_https_errors=True)
    context.set_default_timeout(15000)
    try:
        page = context.new_page()
        steps(page, values)
        try:  # даём системе закончить вход: дождаться ответов сервера
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        page.wait_for_timeout(500)
        context.storage_state(path=str(config.AUTH_FILE))
    except Exception as err:
        first_line = (str(err).strip().splitlines() or [type(err).__name__])[0]
        _remember(f"{type(err).__name__}: {first_line[:300]}")
        return False
    finally:
        context.close()
    _remember("")
    return True
