"""Операции рекордера. Ими пользуются и командная строка (record.py), и интерфейс (ui.py)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import config
from recorder import editor
from recorder.sanitizer import find_warnings, sanitize, slugify
from recorder.steps import layout

PLACEHOLDER = "<значение>"
LOGIN_RECORDING = config.LOGIN_RECORDING
TITLE_PREFIX = "# Тест-кейс: "
BLOCK_TITLE_PREFIX = "# Блок: "
BLOCK_DATA_PREFIX = "block:"   # ключ данных блока в testdata.json
BASE_ID, BASE_NAME = "base", "Основной"
MAX_VARIANTS = 30
PRE_HEADER = "# Предусловия:"
PRE_LINE = "#   "
DESC_HEADER = "# Описание:"
PRIORITY_PREFIX = "# Приоритет: "
LABELS_PREFIX = "# Метки: "
PRIORITIES = ["Высший", "Высокий", "Средний", "Низкий", "Низший"]
DEFAULT_PRIORITY = "Средний"
KEYS = ("Enter", "Escape", "Tab", "F5", "ArrowDown", "ArrowUp", "Backspace", "Delete")

_run_lock = threading.Lock()
_current_run: subprocess.Popen | None = None
_cancelled = False


class RecorderError(Exception):
    """Понятная пользователю ошибка (показываем текст без трейсбека)."""


# --- вспомогательное --------------------------------------------------------
def _slug(name: str) -> str:
    slug = slugify(name)
    if not slug:
        raise RecorderError("В названии должны быть буквы или цифры")
    return slug


def _file_name(slug: str) -> str:
    return f"test_{slug}.py"


def _ready(slug: str) -> Path:
    return config.RECORDINGS_DIR / _file_name(slug)


def _review(slug: str) -> Path:
    return config.REVIEW_DIR / _file_name(slug)


def _status(slug: str) -> str | None:
    if _review(slug).exists():
        return "review"
    return "ready" if _ready(slug).exists() else None


def _block(slug: str) -> Path:
    return config.BLOCKS_DIR / f"block_{slug}.py"


def _existing(slug: str, kind: str = "test") -> tuple[str, Path]:
    slug = _slug(slug)
    if kind == "block":
        if not _block(slug).exists():
            raise RecorderError("Такого блока нет")
        return slug, _block(slug)
    status = _status(slug)
    if not status:
        raise RecorderError("Такой записи нет")
    return slug, _review(slug) if status == "review" else _ready(slug)


def _dkey(kind: str, slug: str) -> str:
    """Под каким ключом лежат данные в testdata.json."""
    return BLOCK_DATA_PREFIX + slug if kind == "block" else slug


def _title(code: str, slug: str) -> str:
    first = code.split("\n", 1)[0]
    for prefix in (TITLE_PREFIX, BLOCK_TITLE_PREFIX):
        if first.startswith(prefix):
            return first[len(prefix):].strip()
    return slug


def _head_comments(lines: list[str]) -> int:
    """Сколько строк занимает шапка из комментариев в начале файла."""
    return next((i for i, line in enumerate(lines) if not line.startswith("#")), len(lines))


def _pre_span(lines: list[str], header: str = PRE_HEADER) -> tuple[int, int] | None:
    head = _head_comments(lines)
    start = next((i for i in range(head) if lines[i].rstrip() == header), None)
    if start is None:
        return None
    end = start + 1
    while end < head and (lines[end].startswith(PRE_LINE) or lines[end].rstrip() == "#"):
        end += 1
    return start, end


def _preconditions(code: str, header: str = PRE_HEADER) -> str:
    lines = code.split("\n")
    span = _pre_span(lines, header)
    if not span:
        return ""
    return "\n".join(line[len(PRE_LINE):] if line.startswith(PRE_LINE) else "" for line in lines[span[0] + 1:span[1]])


def _with_preconditions(code: str, text: str, header: str = PRE_HEADER) -> str:
    lines = code.split("\n")
    span = _pre_span(lines, header)
    if span:
        del lines[span[0]:span[1]]
    if text:
        at = _head_comments(lines)
        lines[at:at] = [header] + [PRE_LINE + line if line else "#" for line in text.split("\n")]
    return "\n".join(lines)


def _field(code: str, prefix: str) -> str:
    """Поле карточки в одну строку (приоритет, метки): комментарий в шапке файла."""
    lines = code.split("\n")
    return next((line[len(prefix):].strip() for line in lines[:_head_comments(lines)] if line.startswith(prefix)), "")


def _with_field(code: str, prefix: str, value: str) -> str:
    lines = code.split("\n")
    head = _head_comments(lines)
    lines[:head] = [line for line in lines[:head] if not line.startswith(prefix)]
    if value:
        # сразу под первыми строками шапки, выше описания и предусловий
        at = next((i for i in range(_head_comments(lines)) if lines[i].rstrip() in (DESC_HEADER, PRE_HEADER)),
                  _head_comments(lines))
        lines.insert(at, prefix + value)
    return "\n".join(lines)


def _labels(code: str) -> list[str]:
    return [label for label in (part.strip() for part in _field(code, LABELS_PREFIX).split(",")) if label]


def _priority(code: str) -> str:
    value = _field(code, PRIORITY_PREFIX)
    return value if value in PRIORITIES else DEFAULT_PRIORITY


def _carry_notes(code: str, old: str) -> str:
    """Переносит поля карточки (описание, предусловия, приоритет, метки) из прежней записи в новую."""
    for header in (DESC_HEADER, PRE_HEADER):
        code = _with_preconditions(code, _preconditions(old, header), header)
    for prefix in (LABELS_PREFIX, PRIORITY_PREFIX):
        code = _with_field(code, prefix, _field(old, prefix))
    return code


def _safe_text(kind: str, slug: str, text: str) -> None:
    """Предусловия и ожидаемые результаты попадают в код, поэтому реальных данных в них быть не должно."""
    number = re.search(r"\d{4,}", text)
    if number:
        raise RecorderError(f"В тексте длинное число ({number.group(0)}). Этот текст попадает в код, поэтому пиши "
                            "без номеров: например «счёт клиента» вместо номера счёта.")
    known = dict(config.load_testdata().get(_dkey(kind, slug), {}))
    if kind == "test":
        for row in config.load_json(config.VARIANTS_FILE).get(slug, []):
            known.update({f"{key}@{row.get('id')}": value for key, value in row.get("values", {}).items()})
    low = text.lower()
    for key, value in known.items():
        # тексты проверок (expect_...) - это надписи системы, их упоминать можно
        if not key.startswith("expect_") and len(str(value)) >= 3 and str(value).lower() in low:
            raise RecorderError(f"В тексте есть значение из тестовых данных («{value}»). Этот текст попадает в код, "
                                f"поэтому напиши название поля вместо значения: например «{key.split('@')[0]}».")


def _safe_title(title: str) -> str:
    """Название попадает в код и в имя файла, поэтому номеров счетов и документов в нём быть не должно."""
    title = " ".join(str(title).split())
    number = re.search(r"\d{4,}", title)
    if number:
        raise RecorderError(f"В названии длинное число ({number.group(0)}). Название попадает в код и в имя файла, "
                            "поэтому пиши без номеров: например «Перевод между счетами».")
    return title


def _has_actions(code: str) -> bool:
    """Есть ли в записи хоть что-то, кроме открытия страницы."""
    lay = layout(code)
    return lay is None or any(step["action"] != "Открыть страницу" for unit in lay.units for step in unit.steps)


NOTHING_RECORDED = ("Записалось только открытие страницы: действий в окне не было. Если ты кликал и вводил, "
                    "а они не записались, значит рекордер не работает на этой странице. ")


def _read(file: Path) -> str:
    return file.read_text(encoding="utf-8")


def _sync_example(dkey: str, keys) -> None:
    """В проект - только названия ключей, без значений."""
    example = config.load_json(config.EXAMPLE_DATA_FILE)
    example[dkey] = {key: PLACEHOLDER for key in keys}
    config.save_json(config.EXAMPLE_DATA_FILE, example)


def _prune_data(kind: str, slug: str, code: str) -> None:
    """Убирает из данных значения, которые больше не используются в шагах."""
    dkey, used = _dkey(kind, slug), editor.keys_used(code)
    inherited = {item["key"] for item in _block_keys(code)} - used if kind == "test" else set()
    testdata = config.load_testdata()
    current = testdata.get(dkey, {})
    kept = {key: value for key, value in current.items() if key in used or key in inherited}
    if kept != current:
        testdata[dkey] = kept
        config.save_json(config.TESTDATA_FILE, testdata)
    _sync_example(dkey, [key for key in kept if key in used])
    if kind == "test":
        variants = config.load_json(config.VARIANTS_FILE)
        for row in variants.get(slug, []):
            row["values"] = {key: value for key, value in row.get("values", {}).items()
                             if key in used or key in inherited}
        config.save_json(config.VARIANTS_FILE, variants)


def _block_keys(code: str) -> list[dict]:
    """Значения блоков, которые использует тест-кейс: их можно переопределить в его данных."""
    lay = layout(code)
    testdata = config.load_testdata()
    found, seen = [], set()
    for unit in lay.units if lay else []:
        if not unit.block or not _block(unit.block).exists():
            continue
        title = _title(_read(_block(unit.block)), unit.block)
        for key, value in testdata.get(_dkey("block", unit.block), {}).items():
            if key not in seen:
                seen.add(key)
                found.append({"key": key, "block": unit.block, "title": title, "default": value})
    return found


def _new_key(values: dict, base: str, value: str) -> str:
    key, n = base, 1
    while key in values and values[key] != value:
        n += 1
        key = f"{base}_{n}"
    values[key] = value
    return key


def _now() -> str:
    return datetime.now().strftime("%d.%m.%Y %H:%M")


def _require_base_url() -> str:
    config.ensure_secrets_dir()
    url = config.base_url()
    if not url:
        raise RecorderError("Не указан адрес стенда. Открой настройки и заполни его.")
    return url


def _codegen(raw_file: Path, url: str, extra: list[str]) -> None:
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    raw_file.unlink(missing_ok=True)
    channel = [] if config.browser() == "chromium" else ["--channel", config.browser()]
    cmd = [sys.executable, "-m", "playwright", "codegen", "--target", "python-pytest",
           "--ignore-https-errors", "-o", str(raw_file), *channel, *extra, url]
    done = subprocess.run(cmd, cwd=config.PROJECT_DIR, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace", env=_child_env())
    if done.returncode != 0:
        tail = "\n".join((done.stderr or "").strip().splitlines()[-4:])
        if "playwright install" in (done.stderr or "") or "Executable doesn't exist" in (done.stderr or ""):
            raise RecorderError(
                "Браузер для записи не установлен. Либо установи его командой\n"
                "python -m playwright install chromium\n"
                "либо выбери в настройках браузер, который уже есть на компьютере (Chrome или Edge).")
        raise RecorderError(
            "Рекордер не запустился или был закрыт с ошибкой. Если он не открывается совсем, проверь установку:\n"
            "pip install -r requirements.txt\npython -m playwright install chromium" + (f"\n\n{tail}" if tail else ""))


def _child_env() -> dict:
    """Окружение для pytest и рекордера: вывод всегда в UTF-8 (иначе на Windows русский текст ломается)."""
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


# --- настройки ---------------------------------------------------------------
def _login_meta() -> dict:
    return config.load_json(config.LOGIN_META_FILE)


def get_setup() -> dict:
    config.ensure_secrets_dir()
    login, password = config.credentials()
    meta = _login_meta()
    session_at = None
    if config.AUTH_FILE.exists():
        session_at = datetime.fromtimestamp(config.AUTH_FILE.stat().st_mtime).strftime("%d.%m.%Y %H:%M")
    url = config.base_url()
    return {
        "base_url": url,
        "login": login,
        "has_password": bool(password),
        "browser": config.browser(),
        "browsers": config.BROWSERS,
        "autologin": config.autologin(),
        "session_at": session_at,
        # вход записан на другом стенде: для текущего он не подойдёт
        "session_foreign": bool(session_at and meta.get("base_url") and meta["base_url"] != url),
        # можно ли входить автоматически: при записи входа что-то вводилось
        "can_autologin": bool(session_at and meta.get("typed")),
        "autologin_error": meta.get("error") or "",
        "can_restore_session": (config.LOGIN_PREV_DIR / "auth.json").exists(),
        "secrets_dir": str(config.SECRETS_DIR),
        "demo_url": DEMO_URL,
    }


DEMO_URL = ""  # адрес учебного стенда (его поднимает ui.py)


def save_setup(url: str, login: str | None = None, password: str | None = None,
               browser_name: str | None = None, auto_login: bool | None = None) -> dict:
    url = url.strip()
    if not re.match(r"https?://[^\s/]+", url):
        raise RecorderError("Адрес стенда должен начинаться с http:// или https://")
    if browser_name is not None and browser_name not in config.BROWSERS:
        raise RecorderError("Такой браузер не поддерживается")
    config.save_settings(url, login, password or None, browser_name, auto_login)
    return get_setup()


def open_secrets_dir() -> None:
    config.ensure_secrets_dir()
    folder = str(config.SECRETS_DIR)
    if sys.platform == "win32":
        os.startfile(folder)  # noqa: S606 - открываем свою же папку
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", folder])


# --- запись ------------------------------------------------------------------
def _login_files() -> list[Path]:
    return [config.RECORDINGS_DIR / LOGIN_RECORDING, config.REVIEW_DIR / LOGIN_RECORDING]


def _backup_login() -> None:
    """Запоминает нынешний вход целиком: сессию, запись шагов входа и введённые значения."""
    shutil.rmtree(config.LOGIN_PREV_DIR, ignore_errors=True)
    if not config.AUTH_FILE.exists():
        return
    config.LOGIN_PREV_DIR.mkdir(parents=True)
    shutil.copy2(config.AUTH_FILE, config.LOGIN_PREV_DIR / "auth.json")
    for file, name in zip(_login_files(), ("ready.py", "review.py")):
        if file.exists():
            shutil.copy2(file, config.LOGIN_PREV_DIR / name)
    config.save_json(config.LOGIN_PREV_DIR / "state.json", {
        "values": config.load_testdata().get(config.LOGIN_DATA_KEY), "meta": _login_meta()})


def restore_login() -> dict:
    """Возвращает вход, который был до последней записи (если новая запись входа не удалась)."""
    prev = config.LOGIN_PREV_DIR
    if not (prev / "auth.json").exists():
        raise RecorderError("Прежнего входа нет")
    shutil.copy2(prev / "auth.json", config.AUTH_FILE)
    for file, name in zip(_login_files(), ("ready.py", "review.py")):
        file.unlink(missing_ok=True)
        if (prev / name).exists():
            file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(prev / name, file)
    state = config.load_json(prev / "state.json")
    testdata = config.load_testdata()
    testdata.pop(config.LOGIN_DATA_KEY, None)
    if state.get("values") is not None:
        testdata[config.LOGIN_DATA_KEY] = state["values"]
    config.save_json(config.TESTDATA_FILE, testdata)
    config.save_json(config.LOGIN_META_FILE, state.get("meta") or {})
    shutil.rmtree(prev, ignore_errors=True)
    return get_setup()


def record_login() -> dict:
    """Запись входа: сохраняет сессию и шаги входа, чтобы тесты потом входили в систему сами."""
    url = _require_base_url()
    raw_file = config.RAW_DIR / LOGIN_RECORDING
    before = config.AUTH_FILE.stat().st_mtime_ns if config.AUTH_FILE.exists() else 0
    fresh = config.RAW_DIR / "auth.new.json"
    fresh.unlink(missing_ok=True)
    _codegen(raw_file, url, ["--save-storage", str(fresh)])
    if not fresh.exists():
        raise RecorderError("Сессия не сохранилась, прежний вход не тронут. Попробуй ещё раз: войди в систему "
                            "и закрой окно браузера.")
    _backup_login()  # если новая запись окажется неудачной, прежний вход можно вернуть
    os.replace(fresh, config.AUTH_FILE)

    # Запись шагов входа: по ней тесты входят в систему сами, когда сессия устаревает
    raw = _read(raw_file) if raw_file.exists() else ""
    typed, clean = False, True
    for file in _login_files():
        file.unlink(missing_ok=True)
    testdata = config.load_testdata()
    testdata.pop(config.LOGIN_DATA_KEY, None)
    if raw.strip():
        result = sanitize(raw, "login", url, "Вход в систему")
        typed, clean = bool(result.values), not result.warnings
        target = _login_files()[0 if clean else 1]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(result.code.replace('по ключу "login"', f'по ключу "{config.LOGIN_DATA_KEY}"', 1),
                          encoding="utf-8")
        testdata[config.LOGIN_DATA_KEY] = result.values
    config.save_json(config.TESTDATA_FILE, testdata)
    config.save_json(config.LOGIN_META_FILE, {"base_url": url, "typed": typed, "error": ""})
    return {"kind": "login", "typed": typed, "clean": clean}


def record(name: str, slug: str | None = None) -> dict:
    """Открывает браузер с рекордером, после закрытия очищает запись от данных.

    slug задаётся при перезаписи существующего тест-кейса.
    """
    url = _require_base_url()
    name = " ".join(name.split())
    if slug is None:
        name = _safe_title(name)
        slug = _slug(name)
        if _status(slug):
            raise RecorderError("Тест-кейс с таким названием уже есть. Открой его и нажми «Перезаписать».")
    raw_file = config.RAW_DIR / _file_name(slug)
    extra = ["--load-storage", str(config.AUTH_FILE)] if config.AUTH_FILE.exists() else []
    _codegen(raw_file, url, extra)
    if not raw_file.exists() or not raw_file.read_text(encoding="utf-8").strip():
        raise RecorderError("Запись пустая: браузер закрыт без действий." + (" Прежняя запись не тронута." if _status(slug) else ""))
    if not _has_actions(_read(raw_file)):
        raise RecorderError(NOTHING_RECORDED + ("Прежняя запись не тронута." if _status(slug) else "Тест-кейс не создан."))
    return process_raw(slug, title=name)


def rerecord(slug: str) -> dict:
    slug, file = _existing(slug)
    return record(_title(file.read_text(encoding="utf-8"), slug), slug=slug)


def process_raw(slug: str, title: str = "") -> dict:
    """Очищает сырую запись из папки секретов и раскладывает результат по местам."""
    raw_file = config.RAW_DIR / _file_name(slug)
    result = sanitize(raw_file.read_text(encoding="utf-8"), slug, config.base_url(), " ".join(title.split()))

    # Реальные значения - в папку секретов
    testdata = config.load_testdata()
    testdata[slug] = result.values
    config.save_json(config.TESTDATA_FILE, testdata)

    _sync_example(slug, result.values)

    # описание, предусловия, приоритет и метки при перезаписи остаются
    # (ожидаемые результаты уходят вместе со старыми шагами)
    old = next((file for file in (_review(slug), _ready(slug)) if file.exists()), None)
    code = _carry_notes(result.code, _read(old)) if old else result.code

    _ready(slug).unlink(missing_ok=True)
    _review(slug).unlink(missing_ok=True)
    _forget_run(slug)

    target = _review(slug) if result.warnings else _ready(slug)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code, encoding="utf-8")
    _prune_data("test", slug, code)  # в вариантах не остаётся значений от прежних шагов
    return {
        "kind": "record",
        "slug": slug,
        "status": "review" if result.warnings else "ready",
        "file": str(target),
        "keys": list(result.values),
        "warnings": result.warnings,
    }


# --- дозапись шагов ----------------------------------------------------------
def record_more(slug: str, after: int) -> dict:
    """Дозаписывает шаги в готовый тест-кейс: новые шаги встают после `after` шагов."""
    url = _require_base_url()
    slug, file = _existing(slug)
    if _status(slug) != "ready":
        raise RecorderError("Сначала подтверди запись на вкладке «Проверка кода»")
    raw_file = config.RAW_DIR / f"more_{slug}.py"
    extra = ["--load-storage", str(config.AUTH_FILE)] if config.AUTH_FILE.exists() else []
    _codegen(raw_file, url, extra)
    if not raw_file.exists() or not _read(raw_file).strip():
        raise RecorderError("Ничего не записано: браузер закрыт без действий. Тест-кейс не изменён.")

    testdata = config.load_testdata()
    old_code = _read(file)
    # названия значений блоков не занимаем: иначе новый шаг молча подменил бы значение в блоке
    reserved = {item["key"] for item in _block_keys(old_code)} - editor.keys_used(old_code)
    own = {key: value for key, value in testdata.get(slug, {}).items() if key not in reserved}
    result = sanitize(_read(raw_file), slug, url, existing=own, reserved=reserved)
    try:
        statements = editor.body_statements(result.code, skip_first_goto=after > 0)
        if not statements or not _has_actions(result.code):
            raise RecorderError(NOTHING_RECORDED + "Тест-кейс не изменён.")
        code = editor.insert(_read(file), after, statements)
    except editor.EditError as err:
        raise RecorderError(str(err)) from err

    testdata[slug] = {**testdata.get(slug, {}), **result.values}
    config.save_json(config.TESTDATA_FILE, testdata)
    _sync_example(slug, result.values)
    _forget_run(slug)
    # Если в новых шагах могли остаться данные, весь тест-кейс уходит на проверку
    target = _review(slug) if result.warnings else _ready(slug)
    _ready(slug).unlink(missing_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code, encoding="utf-8")
    return {"kind": "more", "slug": slug, "status": "review" if result.warnings else "ready"}


# --- просмотр ----------------------------------------------------------------
def _block_users(block_slug: str) -> list[dict]:
    """Тест-кейсы, в которых используется блок."""
    pattern = re.compile(r"run_block\(\s*page\s*,\s*[\"']" + re.escape(block_slug) + r"[\"']")
    users = []
    for folder in (config.RECORDINGS_DIR, config.REVIEW_DIR):
        for file in sorted(folder.glob("test_*.py")) if folder.exists() else []:
            code = _read(file)
            if pattern.search(code):
                slug = file.stem[len("test_"):]
                users.append({"slug": slug, "title": _title(code, slug)})
    return users


def _variants(slug: str, base: dict) -> list[dict]:
    names = {row["id"]: row.get("name", "") for row in config.load_json(config.VARIANTS_FILE).get(slug, [])}
    return [{"id": row_id, "name": BASE_NAME if row_id == BASE_ID else names.get(row_id) or row_id, "values": values}
            for row_id, values in config.variant_rows(slug)]


def list_tests() -> list[dict]:
    testdata = config.load_testdata()
    runs = config.load_json(config.RUNS_FILE)
    variants = config.load_json(config.VARIANTS_FILE)
    items = []
    for status, folder in (("review", config.REVIEW_DIR), ("ready", config.RECORDINGS_DIR)):
        if not folder.exists():
            continue
        for file in sorted(folder.glob("test_*.py")):
            slug = file.stem[len("test_"):]
            run = runs.get(slug)
            cases = run.get("cases", []) if run else []
            code = _read(file)
            items.append({
                "slug": slug,
                "title": _title(code, slug),
                "priority": _priority(code),
                "labels": _labels(code),
                "status": status,
                "keys": len(testdata.get(slug, {})),
                "variants": 1 + len(variants.get(slug, [])),
                "last_run": {"passed": run["passed"], "at": run["at"], "total": len(cases),
                             "failed": sum(not case["passed"] for case in cases)} if run else None,
            })
    return sorted(items, key=lambda item: item["title"].lower())


def list_blocks() -> list[dict]:
    items = []
    for file in sorted(config.BLOCKS_DIR.glob("block_*.py")) if config.BLOCKS_DIR.exists() else []:
        slug = file.stem[len("block_"):]
        code = _read(file)
        lay = layout(code)
        items.append({"slug": slug, "title": _title(code, slug), "steps": len(lay.units) if lay else 0,
                      "used": len(_block_users(slug))})
    return sorted(items, key=lambda item: item["title"].lower())


def detail(slug: str, kind: str = "test") -> dict:
    """Всё про одну запись или блок: шаги, данные, код, предупреждения, последний запуск."""
    slug, file = _existing(slug, kind)
    code = _read(file)
    status = "ready" if kind == "block" else _status(slug)
    values = config.load_testdata().get(_dkey(kind, slug), {})
    lay = layout(code)
    own_keys = editor.keys_used(code)
    block_keys = [item for item in _block_keys(code) if item["key"] not in own_keys] if kind == "test" else []
    inherited = {item["key"] for item in block_keys}
    units, steps, has_checks = [], [], False
    for unit in lay.units if lay else []:
        units.append({"optional": unit.optional, "can_optional": unit.can_optional,
                      "is_check": unit.is_check, "wait": unit.wait, "block": unit.block,
                      "expected": unit.expected})
        for step in unit.steps:
            step = dict(step)
            has_checks = has_checks or step["kind"] == "check"
            if step.get("block"):
                block_file = _block(step["block"])
                step["missing"] = not block_file.exists()
                if not step["missing"]:
                    block_code = _read(block_file)
                    block_lay = layout(block_code)
                    step["target"] = _title(block_code, step["block"])
                    step["count"] = len(block_lay.units) if block_lay else 0
                    has_checks = has_checks or any(
                        s["kind"] == "check" for u in (block_lay.units if block_lay else []) for s in u.steps)
            steps.append(step)
    if kind == "block":
        shown = f"blocks/{file.name}"
    else:
        shown = f"recordings/{_file_name(slug)}" if status == "ready" else str(file)
    return {
        "kind": kind,
        "slug": slug,
        "title": _title(code, slug),
        "status": status,
        "file": shown,
        "code": code,
        "preconditions": _preconditions(code),
        "description": _preconditions(code, DESC_HEADER),
        "priority": _priority(code),
        "priorities": PRIORITIES,
        "labels": _labels(code),
        "parsed": lay is not None,
        "warnings": find_warnings(code, values, config.base_url()) if status == "review" else [],
        "steps": steps,
        "units": units,
        "has_checks": has_checks,
        "data": {key: value for key, value in values.items() if key not in inherited},
        "block_keys": block_keys,
        "variants": _variants(slug, values) if kind == "test" else [],
        "used_in": _block_users(slug) if kind == "block" else [],
        "last_run": config.load_json(config.RUNS_FILE).get(slug) if kind == "test" else None,
    }


# --- правка ------------------------------------------------------------------
def accept(slug: str, code: str | None = None) -> dict:
    """Ты посмотрел запись глазами и подтверждаешь: реальных данных в ней нет.

    Файл переезжает из папки секретов (review) в проект (recordings).
    """
    slug = _slug(slug)
    review_file = _review(slug)
    if not review_file.exists():
        raise RecorderError("Эта запись уже не на проверке")
    if code is not None:
        try:
            compile(code, _file_name(slug), "exec")
        except SyntaxError as err:
            raise RecorderError(f"В коде ошибка (строка {err.lineno}): {err.msg}") from err
        review_file.write_text(code, encoding="utf-8")
    _ready(slug).parent.mkdir(parents=True, exist_ok=True)
    _ready(slug).write_text(_read(review_file), encoding="utf-8")
    review_file.unlink()
    return {"slug": slug, "status": "ready", "file": str(_ready(slug))}


def save_data(slug: str, rows: list, kind: str = "test") -> dict:
    """Сохраняет данные: rows[0] - основной набор, остальные - варианты (только у тест-кейсов).

    Каждая строка: {"id", "name", "values": {ключ: значение}}. Ключи остаются теми же, что в записи.
    """
    slug, file = _existing(slug, kind)
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise RecorderError("Некорректные данные")
    if kind == "test" and len(rows) - 1 > MAX_VARIANTS:
        raise RecorderError(f"Слишком много вариантов (не больше {MAX_VARIANTS})")
    dkey = _dkey(kind, slug)
    testdata = config.load_testdata()
    current = testdata.get(dkey, {})
    # значения блоков: пустое поле = "как в блоке", поэтому пустые не храним
    code = _read(file)
    inherited = ({item["key"] for item in _block_keys(code)} - editor.keys_used(code)) if kind == "test" else set()
    base_values = rows[0].get("values") or {}
    for key in [key for key in current if key not in inherited]:
        if key in base_values:
            current[key] = str(base_values[key])
    for key in inherited:
        current.pop(key, None)
        if str(base_values.get(key, "")) != "":
            current[key] = str(base_values[key])
    testdata[dkey] = current
    config.save_json(config.TESTDATA_FILE, testdata)

    if kind == "test":
        store = config.load_json(config.VARIANTS_FILE)
        numbers = [int(row["id"][1:]) for row in [*store.get(slug, []), *rows]
                   if re.fullmatch(r"v\d+", str(row.get("id", "")))]
        next_number = max(numbers, default=1) + 1
        saved, seen = [], set()
        for position, row in enumerate(rows[1:], start=2):
            row_id = str(row.get("id", ""))
            if not re.fullmatch(r"v\d+", row_id) or row_id in seen:
                row_id, next_number = f"v{next_number}", next_number + 1
            seen.add(row_id)
            name = " ".join(str(row.get("name", "")).split())[:60] or f"Вариант {position}"
            values = {key: str(value) for key, value in (row.get("values") or {}).items()
                      if (key in current and key not in inherited) or (key in inherited and str(value) != "")}
            saved.append({"id": row_id, "name": name, "values": values})
        store[slug] = saved
        config.save_json(config.VARIANTS_FILE, store)
    return detail(slug, kind)


def rename(slug: str, title: str, kind: str = "test") -> dict:
    slug, file = _existing(slug, kind)
    title = _safe_title(title)
    if not title:
        raise RecorderError("Название не может быть пустым")
    prefix = BLOCK_TITLE_PREFIX if kind == "block" else TITLE_PREFIX
    first, _, rest = _read(file).partition("\n")
    code = f"{prefix}{title}\n{rest}" if first.startswith(prefix) else f"{prefix}{title}\n{first}\n{rest}"
    file.write_text(code, encoding="utf-8")
    return {"slug": slug, "title": title}


def delete(slug: str, kind: str = "test") -> dict:
    slug, file = _existing(slug, kind)
    if kind == "block":
        users = _block_users(slug)
        if users:
            names = ", ".join(f"«{user['title']}»" for user in users[:5])
            raise RecorderError(f"Блок используется в тест-кейсах: {names}. Сначала убери его из шагов.")
        file.unlink()
    else:
        for path in (_ready(slug), _review(slug), config.RAW_DIR / _file_name(slug),
                     config.RAW_DIR / f"more_{slug}.py"):
            path.unlink(missing_ok=True)
        variants = config.load_json(config.VARIANTS_FILE)
        if variants.pop(slug, None) is not None:
            config.save_json(config.VARIANTS_FILE, variants)
        _forget_run(slug)
    for path in (config.TESTDATA_FILE, config.EXAMPLE_DATA_FILE):
        content = config.load_json(path)
        if content.pop(_dkey(kind, slug), None) is not None:
            config.save_json(path, content)
    return {"slug": slug}


# --- шаги --------------------------------------------------------------------
def _new_step(kind: str, slug: str, spec: dict) -> list[str]:
    """Строка кода для шага, добавленного в интерфейсе. Введённый текст уходит в данные, а не в код."""
    step = str(spec.get("type", ""))

    def seconds(low: int, high: int) -> int:
        try:
            value = int(spec.get("seconds"))
        except (TypeError, ValueError):
            raise RecorderError("Укажи время в секундах") from None
        if not low <= value <= high:
            raise RecorderError(f"Время должно быть от {low} до {high} секунд")
        return value

    if step in ("check_text", "check_no_text", "wait_text"):
        text = str(spec.get("text", "")).strip()
        if not text:
            raise RecorderError("Введи текст, который нужно проверить")
        testdata = config.load_testdata()
        values = testdata.setdefault(_dkey(kind, slug), {})
        key = _new_key(values, "expect_tekst", text)
        config.save_json(config.TESTDATA_FILE, testdata)
        _sync_example(_dkey(kind, slug), values)
        target = f'expect(page.get_by_text(td["{key}"]).first)'
        if step == "check_no_text":
            return [f"{target}.to_be_hidden()"]
        if step == "wait_text":
            return [f"{target}.to_be_visible(timeout={seconds(1, 600) * 1000})"]
        return [f"{target}.to_be_visible()"]
    if step == "pause":
        return [f"page.wait_for_timeout({seconds(1, 120) * 1000})"]
    if step == "press":
        if spec.get("key") not in KEYS:
            raise RecorderError("Такая клавиша не поддерживается")
        return [f'page.keyboard.press("{spec["key"]}")']
    if step == "reload":
        return ["page.reload()"]
    if step == "block":
        if kind == "block":
            raise RecorderError("Блок внутри блока не поддерживается")
        block_slug, _ = _existing(str(spec.get("block", "")), "block")
        return [f'run_block(page, "{block_slug}", td)']
    raise RecorderError("Неизвестный вид шага")


def edit_steps(slug: str, kind: str, op: str, index: int = 0, **args) -> dict:
    """Правка шагов из интерфейса: delete | up | down | optional | wait | add."""
    slug, file = _existing(slug, kind)
    code = _read(file)
    try:
        if op == "delete":
            new = editor.delete(code, index)
        elif op in ("up", "down"):
            new = editor.move(code, index, -1 if op == "up" else 1)
        elif op == "optional":
            new = editor.toggle_optional(code, index)
        elif op == "wait":
            seconds = args.get("seconds") or None
            if seconds is not None and not (isinstance(seconds, int) and 1 <= seconds <= 600):
                raise RecorderError("Время ожидания должно быть от 1 до 600 секунд")
            new = editor.set_wait(code, index, seconds)
        elif op == "add":
            new = editor.insert(code, int(args.get("after", 10 ** 6)), _new_step(kind, slug, args.get("spec") or {}))
        else:
            raise RecorderError("Неизвестное действие")
        compile(new, file.name, "exec")
    except editor.EditError as err:
        raise RecorderError(str(err)) from err
    except SyntaxError as err:
        raise RecorderError(f"Не получилось изменить шаги: {err.msg}") from err
    file.write_text(new, encoding="utf-8")
    _prune_data(kind, slug, new)
    _after_change(kind, slug)
    return detail(slug, kind)


def set_note(slug: str, kind: str, what: str, text: str, index: int = 0) -> dict:
    """Поля карточки словами: описание ("desc"), предусловия ("pre"), приоритет ("priority"),
    метки ("labels") или ожидаемый результат шага ("expect").

    На выполнение не влияет: в коде это комментарии. Поэтому результат последнего запуска не сбрасывается.
    """
    slug, file = _existing(slug, kind)
    code = _read(file)
    if what in ("pre", "desc"):
        rows = [" ".join(line.split()) for line in str(text).strip().splitlines()]
        text = "\n".join(rows)
        if len(rows) > 30 or len(text) > 2000:
            raise RecorderError("Слишком длинный текст (не больше 30 строк)")
        _safe_text(kind, slug, text)
        new = _with_preconditions(code, text, PRE_HEADER if what == "pre" else DESC_HEADER)
    elif what == "priority":
        if text not in PRIORITIES:
            raise RecorderError("Неизвестный приоритет")
        new = _with_field(code, PRIORITY_PREFIX, "" if text == DEFAULT_PRIORITY else text)
    elif what == "labels":
        labels: list[str] = []
        for part in str(text).replace(";", ",").split(","):
            label = " ".join(part.split())
            if label and label.lower() not in [known.lower() for known in labels]:
                labels.append(label)
        if len(labels) > 10 or any(len(label) > 30 for label in labels):
            raise RecorderError("Меток не больше 10, каждая не длиннее 30 символов")
        _safe_text(kind, slug, ", ".join(labels))
        new = _with_field(code, LABELS_PREFIX, ", ".join(labels))
    elif what == "expect":
        text = " ".join(str(text).split())
        if len(text) > 300:
            raise RecorderError("Слишком длинный текст (не больше 300 символов)")
        _safe_text(kind, slug, text)
        try:
            new = editor.set_expected(code, index, text)
        except editor.EditError as err:
            raise RecorderError(str(err)) from err
    else:
        raise RecorderError("Неизвестное поле")
    compile(new, file.name, "exec")
    file.write_text(new, encoding="utf-8")
    return detail(slug, kind)


def _after_change(kind: str, slug: str) -> None:
    """Шаги изменились - прежний результат запуска больше ничего не значит."""
    for user in [{"slug": slug}] if kind == "test" else _block_users(slug):
        _forget_run(user["slug"])


def make_block(slug: str, first: int, last: int, name: str) -> dict:
    """Выносит шаги first..last тест-кейса в блок, который можно вставлять в другие тест-кейсы."""
    slug, file = _existing(slug)
    if _status(slug) != "ready":
        raise RecorderError("Сначала подтверди запись на вкладке «Проверка кода»")
    name = _safe_title(name)
    if not name:
        raise RecorderError("Введи название блока")
    block_slug = _slug(name)
    if _block(block_slug).exists():
        raise RecorderError("Блок с таким названием уже есть")
    try:
        code, taken = editor.extract(_read(file), first, last, f'run_block(page, "{block_slug}", td)')
    except editor.EditError as err:
        raise RecorderError(str(err)) from err
    body = "\n".join("    " + line for line in taken)
    block_code = (
        f"{BLOCK_TITLE_PREFIX}{name}\n"
        f"# Общие шаги. В тест-кейс вставляются строкой run_block(page, \"{block_slug}\", td).\n"
        "import re\n\n"
        "from playwright.sync_api import Page, expect\n\n"
        f"{editor.HELPER_IMPORT}\n\n\n"
        f"def block_{block_slug}(page: Page, td) -> None:\n{body}\n"
    )
    compile(block_code, "block", "exec")

    # Значения, которыми пользуются вынесенные шаги, переезжают в данные блока
    testdata = config.load_testdata()
    own = testdata.get(slug, {})
    moved = {key: own[key] for key in own if key in editor.keys_used(block_code)}
    testdata[_dkey("block", block_slug)] = moved
    # В тест-кейсе эти значения больше не нужны: по умолчанию берутся из блока.
    # В вариантах оставляем только то, что отличалось от основного набора.
    still_used = editor.keys_used(code)
    testdata[slug] = {key: value for key, value in own.items() if key not in moved or key in still_used}
    config.save_json(config.TESTDATA_FILE, testdata)
    _sync_example(_dkey("block", block_slug), moved)
    variants = config.load_json(config.VARIANTS_FILE)
    for row in variants.get(slug, []):
        row["values"] = {key: value for key, value in row.get("values", {}).items()
                         if key not in moved or key in still_used or value != moved[key]}
    config.save_json(config.VARIANTS_FILE, variants)

    config.BLOCKS_DIR.mkdir(parents=True, exist_ok=True)
    init = config.BLOCKS_DIR / "__init__.py"
    if not init.exists():
        init.write_text("", encoding="utf-8")
    _block(block_slug).write_text(block_code, encoding="utf-8")
    file.write_text(code, encoding="utf-8")
    _prune_data("test", slug, code)
    _forget_run(slug)
    return {"slug": slug, "block": block_slug, "title": name}


def _forget_run(slug: str) -> None:
    runs = config.load_json(config.RUNS_FILE)
    if runs.pop(slug, None) is not None:
        config.save_json(config.RUNS_FILE, runs)
    shutil.rmtree(config.RESULTS_DIR / slug, ignore_errors=True)


# --- запуск ------------------------------------------------------------------
def _case_dir(slug: str, case: str) -> Path | None:
    """Папка с артефактами одного варианта (pytest-playwright называет её по имени теста)."""
    folder = config.RESULTS_DIR / slug
    if not folder.exists():
        return None
    dirs = [path for path in sorted(folder.iterdir()) if path.is_dir()]
    exact = [path for path in dirs if re.search(rf"-{re.escape(case)}(-[a-z]+)?$", path.name)]
    return exact[0] if exact else None


def _artifact(slug: str, pattern: str, case: str | None = None) -> Path | None:
    folder = _case_dir(slug, case) if case else config.RESULTS_DIR / slug
    return next(iter(sorted(folder.rglob(pattern))), None) if folder and folder.exists() else None


def screenshot(slug: str, case: str | None = None) -> Path | None:
    return _artifact(_slug(slug), "*.png", case or None)


def show_trace(slug: str, case: str | None = None) -> None:
    trace = _artifact(_slug(slug), "trace.zip", case or None)
    if not trace:
        raise RecorderError("Для этого запуска нет trace (он сохраняется только при падении)")
    subprocess.Popen([sys.executable, "-m", "playwright", "show-trace", str(trace)])


def _failed_step(slug: str, text: str, values: dict | None = None) -> dict | None:
    """По тексту ошибки pytest находит шаг, на котором тест остановился, и объясняет причину словами."""
    found = re.search(rf"test_{re.escape(slug)}\.py:(\d+):", text)
    lay = layout(_read(_ready(slug))) if found and _ready(slug).exists() else None
    if not lay:
        return None
    line = int(found.group(1))
    index = next((i for i, unit in enumerate(lay.units) if unit.start <= line <= unit.end), None)
    if index is None:
        return None
    unit = lay.units[index]
    step = unit.steps[0] if unit.steps else {"action": "Код", "target": ""}
    target = step.get("target") or ""
    if target == "текст на странице":  # у проверки текста это повторяло бы название действия
        target = ""
    if unit.block and _block(unit.block).exists():
        target = "«" + _title(_read(_block(unit.block)), unit.block) + "»"
    key = re.search(r"KeyError: '([^']+)'", text)
    url = re.search(r"<Page url='([^']*)'>", text)
    if key:
        hint = (f"В данных нет значения «{key.group(1)}». Открой вкладку «Данные и варианты» и заполни его.")
    elif "strict mode violation" in text:
        hint = ("На странице нашлось несколько подходящих элементов, и автотест не знает, какой выбрать. "
                "Удали этот шаг и запиши его заново кнопкой «Дозаписать шаги».")
    elif unit.is_check:
        wanted = (step.get("value") or {})
        wanted = (values or {}).get(wanted.get("key"), "") if "key" in wanted else wanted.get("text", "")
        hint = (f"Ждали: «{wanted}». " if wanted else "") + (
                f"Проверка не выполнилась за {unit.wait} с: ожидаемого результата на странице не оказалось. "
                "Если система сработала неправильно, это найденный дефект. Если она просто долго отвечает, "
                "увеличь время ожидания у этого шага. Если ожидаемый текст зависит от данных, поправь его "
                "в этом варианте на вкладке «Данные и варианты».")
    elif unit.block:
        hint = "Ошибка внутри блока. Открой блок и проверь его шаги: возможно, в системе изменился этот раздел."
    elif "Timeout" in text:
        hint = ("Автотест не дождался элемента на странице. Возможные причины: предыдущий шаг не сработал, "
                "страница изменилась или открылось окно, которого не было при записи.")
    else:
        hint = "Тест остановился на этом шаге. Подробности - в технической части ниже."
    if url and re.search(r"login|auth|signin", url.group(1), re.I) and not unit.is_check:
        hint += " Похоже, открылась страница входа: сессия истекла. Запиши вход заново в настройках."
    return {"index": index, "action": step.get("action", ""), "target": target, "hint": hint}


def _cases(slug: str, report: Path) -> list[dict]:
    """Результат по каждому варианту данных из отчёта pytest (junit xml)."""
    rows = _variants(slug, config.load_testdata().get(slug, {}))
    names = {row["id"]: row["name"] for row in rows}
    data = {row["id"]: row["values"] for row in rows}
    try:
        root = ET.parse(report).getroot()
    except (OSError, ET.ParseError):
        return []
    cases = []
    for node in root.iter("testcase"):
        params = re.search(r"\[(.+)\]$", node.get("name", ""))
        case = next((part for part in (params.group(1).split("-") if params else []) if part in names), BASE_ID)
        problem = next((child for child in node if child.tag in ("failure", "error")), None)
        text = (problem.text or problem.get("message") or "") if problem is not None else ""
        errors = [line[1:].strip() for line in text.splitlines() if line.startswith("E ")]
        cases.append({
            "id": case,
            "name": names.get(case, case),
            "passed": problem is None and not any(child.tag == "skipped" for child in node),
            "seconds": round(float(node.get("time") or 0), 1),
            "error": "\n".join(errors[:8]) or text.strip()[-600:],
            "step": _failed_step(slug, text, data.get(case)) if problem is not None else None,
            "screenshot": _artifact(slug, "*.png", case) is not None,
            "trace": _artifact(slug, "trace.zip", case) is not None,
        })
    return cases


def run_test(slug: str, headed: bool = True) -> dict:
    """Запускает одну готовую запись (все её варианты данных) через pytest и запоминает результат."""
    global _current_run
    slug = _slug(slug)
    if not _ready(slug).exists():
        raise RecorderError("Запускать можно только готовые записи (не на проверке)")
    _require_base_url()
    out_dir = config.RESULTS_DIR / slug
    shutil.rmtree(out_dir, ignore_errors=True)
    report = out_dir / "report.xml"
    cmd = [sys.executable, "-m", "pytest", str(_ready(slug)), "-q", "--no-header",
           "-p", "no:cacheprovider", "--output", str(out_dir), "--junitxml", str(report)]
    if headed:
        cmd.append("--headed")
    if config.browser() != "chromium":
        cmd += ["--browser-channel", config.browser()]

    started = time.monotonic()
    proc = subprocess.Popen(cmd, cwd=config.PROJECT_DIR, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                            env=_child_env())
    with _run_lock:
        _current_run = proc
    output, _ = proc.communicate()
    with _run_lock:
        _current_run = None

    passed = proc.returncode == 0
    cases = _cases(slug, report)
    errors = [line[1:].strip() for line in output.splitlines() if line.startswith("E ")]
    login_error = _login_meta().get("error") or ""
    run = {
        "passed": passed,
        "login_error": "" if passed else login_error,
        "at": _now(),
        "seconds": round(time.monotonic() - started, 1),
        "error": "\n".join(errors[:8]),
        "output": output[-8000:],
        "cases": cases,
    }
    if not (_cancelled and not passed):  # прерванный запуск не считаем падением
        runs = config.load_json(config.RUNS_FILE)
        runs[slug] = run
        config.save_json(config.RUNS_FILE, runs)
    return {"slug": slug, **run}


def run_many(slugs: list[str], headed: bool = True, progress=None) -> dict:
    """Запускает записи по очереди. progress(slug, state) сообщает интерфейсу, что происходит."""
    global _cancelled
    _cancelled = False
    passed = failed = 0
    for slug in slugs:
        if _cancelled:
            break
        if progress:
            progress(slug, "running")
        result = run_test(slug, headed)
        if _cancelled and not result["passed"]:
            if progress:
                progress(slug, "wait")
            break
        passed += result["passed"]
        failed += not result["passed"]
        if progress:
            progress(slug, "passed" if result["passed"] else "failed")
    return {"kind": "run", "passed": passed, "failed": failed, "total": len(slugs),
            "cancelled": _cancelled}


def cancel_run() -> None:
    global _cancelled
    _cancelled = True
    with _run_lock:
        if _current_run and _current_run.poll() is None:
            if sys.platform == "win32":  # вместе с pytest закрываем и браузер, который он открыл
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(_current_run.pid)], capture_output=True)
            else:
                _current_run.terminate()
