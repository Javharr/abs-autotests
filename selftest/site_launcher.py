"""Запускает сайт для проверок (pytest selftest).

Вместо окна рекордера подставляется готовая запись из папки ABS_FAKE_DIR:
  raw.py      - что "записал" рекордер (нет файла = окно закрыли без действий)
  no_session  - если файл есть, при записи входа сессия "не сохраняется"
Всё остальное - настоящее: сайт, правка шагов, запуск тестов на учебном стенде.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
os.chdir(PROJECT)

import ui  # noqa: E402
from demo import stand  # noqa: E402
from recorder import service  # noqa: E402

FAKE = Path(os.environ["ABS_FAKE_DIR"])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def demo_session() -> dict:
    """Настоящий вход на учебный стенд: возвращает сессию в формате Playwright."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(f"http://{stand.HOST}:{stand.PORT}/login",
                                     data=f"login={stand.LOGIN}&password={stand.PASSWORD}".encode())
    try:
        opener.open(request)
        raise RuntimeError("стенд не ответил перенаправлением")
    except urllib.error.HTTPError as response:
        sid = response.headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
    return {"cookies": [{"name": "sid", "value": sid, "domain": stand.HOST, "path": "/", "expires": -1,
                         "httpOnly": True, "secure": False, "sameSite": "Lax"}], "origins": []}


def fake_recorder(raw_file: Path, url: str, extra: list[str]) -> None:
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    raw_file.unlink(missing_ok=True)
    source = FAKE / "raw.py"
    if source.exists():
        raw_file.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    if "--save-storage" in extra and not (FAKE / "no_session").exists():
        target = Path(extra[extra.index("--save-storage") + 1])
        target.write_text(json.dumps(demo_session()), encoding="utf-8")


service._codegen = fake_recorder
sys.argv = ["ui.py", "--no-browser"]
ui.main()
