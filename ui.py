"""Интерфейс рекордера: локальная страница в браузере.

  python ui.py

Страница работает только на этом компьютере (127.0.0.1), наружу ничего не отправляет.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import config
from demo import stand
from recorder import service
from recorder.service import RecorderError

HOST, PORT = "127.0.0.1", int(os.environ.get("ABS_UI_PORT") or 8765)
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
PAGE = config.PROJECT_DIR / "recorder" / "ui.html"

# Долгие действия (запись, запуск тестов) идут в фоне по одному, страница опрашивает статус.
_lock = threading.Lock()
_job: dict = {"id": 0, "state": "idle"}  # idle | running | done | error


def start_job(kind: str, title: str, func, items: list[dict] | None = None, slug: str = "") -> None:
    global _job
    with _lock:
        if _job["state"] == "running":
            raise RecorderError("Сначала дождись окончания текущего действия")
        _job = {"id": _job["id"] + 1, "state": "running", "kind": kind, "title": title,
                "items": items or [], "slug": slug}
        job = _job

    def work() -> None:
        try:
            update = {"state": "done", "result": func()}
        except (RecorderError, config.BrokenFile) as err:
            update = {"state": "error", "error": str(err)}
        except Exception as err:  # показываем в интерфейсе, а не роняем сервер
            update = {"state": "error", "error": f"{type(err).__name__}: {err}"}
        with _lock:
            job.update(update)

    threading.Thread(target=work, daemon=True).start()


def check_free(slug: str = "", kind: str = "test") -> None:
    """Не даёт менять то, что прямо сейчас записывается или запускается (иначе результат будет неверным)."""
    with _lock:
        if _job["state"] != "running":
            return
        taken = {item["slug"] for item in _job.get("items", [])} | {_job.get("slug") or ""}
        whole = _job["kind"] in ("login",)
    if not slug:  # настройки и вход: их нельзя менять во время любой записи или запуска
        raise RecorderError("Сначала дождись окончания записи или запуска")
    slug = service.slugify(slug)
    affected = {user["slug"] for user in service._block_users(slug)} if kind == "block" else {slug}
    if whole or taken & affected:
        raise RecorderError("Этот тест-кейс сейчас записывается или запускается. Дождись окончания, потом меняй.")


def start_run(slugs: list[str], headed: bool) -> None:
    titles = {item["slug"]: item["title"] for item in service.list_tests() if item["status"] == "ready"}
    slugs = [slug for slug in slugs if slug in titles]
    if not slugs:
        raise RecorderError("Нет готовых записей для запуска")
    items = [{"slug": slug, "title": titles[slug], "state": "wait"} for slug in slugs]

    def progress(slug: str, state: str) -> None:
        with _lock:
            for item in items:
                if item["slug"] == slug:
                    item["state"] = state

    title = titles[slugs[0]] if len(slugs) == 1 else f"{len(slugs)} тестов"
    start_job("run", title, lambda: service.run_many(slugs, headed, progress), items)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # не шумим в консоли
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status: int = 200) -> None:
        self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _local_only(self) -> bool:
        """Отсекаем запросы с чужих сайтов: страница управляет браузером и тестами."""
        if self.headers.get("Host") not in ALLOWED_HOSTS:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in {f"http://{h}" for h in ALLOWED_HOSTS}

    def do_GET(self) -> None:
        if not self._local_only():
            return self._json({"error": "forbidden"}, 403)
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        slug = query.get("slug", [""])[0]
        kind = "block" if query.get("kind", [""])[0] == "block" else "test"
        try:
            if url.path == "/":
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/state":
                with _lock:
                    job = json.loads(json.dumps(_job))
                self._json({"tests": service.list_tests(), "blocks": service.list_blocks(), "job": job,
                            "setup": service.get_setup(), "keys": service.KEYS})
            elif url.path == "/api/test":
                self._json(service.detail(slug, kind))
            elif url.path == "/api/screenshot":
                image = service.screenshot(slug, query.get("case", [""])[0])
                if image:
                    self._send(200, image.read_bytes(), "image/png")
                else:
                    self._json({"error": "not found"}, 404)
            else:
                self._json({"error": "not found"}, 404)
        except (RecorderError, config.BrokenFile) as err:
            self._json({"error": str(err)}, 400)
        except Exception as err:  # страница покажет причину, а сервер продолжит работать
            self._json({"error": f"Внутренняя ошибка: {type(err).__name__}: {err}"}, 500)

    def do_POST(self) -> None:
        if not self._local_only():
            return self._json({"error": "forbidden"}, 403)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body")
            slug = str(body.get("slug", ""))
            kind = "block" if body.get("kind") == "block" else "test"
            result: dict = {"ok": True}

            if self.path in ("/api/step", "/api/note", "/api/block", "/api/accept", "/api/data",
                             "/api/rename", "/api/delete"):
                check_free(slug, kind)
            elif self.path in ("/api/settings", "/api/demo", "/api/login-restore"):
                check_free()

            if self.path == "/api/settings":
                result = service.save_setup(
                    str(body.get("base_url", "")),
                    None if body.get("login") is None else str(body["login"]),
                    body.get("password") or None,
                    None if body.get("browser") is None else str(body["browser"]),
                    None if body.get("autologin") is None else bool(body["autologin"]))
            elif self.path == "/api/demo":
                result = service.save_setup(service.DEMO_URL)
            elif self.path == "/api/open-secrets":
                service.open_secrets_dir()
            elif self.path == "/api/login":
                start_job("login", "Вход в систему", service.record_login)
            elif self.path == "/api/login-restore":
                result = service.restore_login()
            elif self.path == "/api/record":
                name = service._safe_title(body.get("name", ""))
                if not name:
                    raise RecorderError("Введи название тест-кейса")
                # проверяем заранее, чтобы ошибка показалась сразу, а не после открытия браузера
                if service._status(service._slug(name)):
                    raise RecorderError("Тест-кейс с таким названием уже есть. "
                                        "Открой его и нажми «Перезаписать».")
                start_job("record", name, lambda: service.record(name), slug=service._slug(name))
            elif self.path == "/api/rerecord":
                title = service.detail(slug)["title"]
                start_job("record", title, lambda: service.rerecord(slug), slug=service.slugify(slug))
            elif self.path == "/api/record-more":
                title = service.detail(slug)["title"]
                after = int(body.get("after", 10 ** 6))
                start_job("more", title, lambda: service.record_more(slug, after), slug=service.slugify(slug))
            elif self.path == "/api/step":
                result = service.edit_steps(slug, kind, str(body.get("op", "")), int(body.get("index", 0)),
                                            seconds=body.get("seconds"), after=body.get("after", 10 ** 6),
                                            spec=body.get("spec"))
            elif self.path == "/api/note":
                result = service.set_note(slug, kind, str(body.get("what", "")), str(body.get("text", "")),
                                          int(body.get("index", 0)))
            elif self.path == "/api/block":
                result = service.make_block(slug, int(body.get("first", 0)), int(body.get("last", 0)),
                                            str(body.get("name", "")))
            elif self.path == "/api/run":
                start_run([str(s) for s in body.get("slugs", [])], bool(body.get("headed", True)))
            elif self.path == "/api/cancel":
                service.cancel_run()
            elif self.path == "/api/accept":
                result = service.accept(slug, body.get("code"))
            elif self.path == "/api/data":
                result = service.save_data(slug, body.get("rows"), kind)
            elif self.path == "/api/rename":
                result = service.rename(slug, str(body.get("title", "")), kind)
            elif self.path == "/api/delete":
                result = service.delete(slug, kind)
            elif self.path == "/api/trace":
                service.show_trace(slug, str(body.get("case", "")))
            else:
                return self._json({"error": "not found"}, 404)
            self._json(result)
        except (RecorderError, config.BrokenFile) as err:
            self._json({"error": str(err)}, 400)
        except (ValueError, TypeError, json.JSONDecodeError):
            self._json({"error": "Некорректный запрос"}, 400)
        except Exception as err:  # страница покажет причину, а сервер продолжит работать
            self._json({"error": f"Внутренняя ошибка: {type(err).__name__}: {err}"}, 500)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    config.ensure_secrets_dir()
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print(f"Порт {PORT} занят. Скорее всего, интерфейс уже запущен: http://{HOST}:{PORT}")
        return
    address = f"http://{HOST}:{PORT}"
    stand.start()  # учебный стенд для тренировки (если порт занят, значит он уже запущен)
    service.DEMO_URL = f"http://{stand.HOST}:{stand.PORT}"
    print(f"Интерфейс рекордера: {address}\nУчебный стенд: {service.DEMO_URL}\nОстановить: Ctrl+C")
    if "--no-browser" not in sys.argv:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")


if __name__ == "__main__":
    main()
