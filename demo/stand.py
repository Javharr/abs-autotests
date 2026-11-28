"""Учебный стенд: маленькая "банковская система" для тренировки записи автотестов.

  python demo/stand.py

Откроется на http://127.0.0.1:8770. Логин demo, пароль demo.
Настоящих данных здесь нет: всё, что вводится, живёт в памяти до остановки стенда.
Интерфейс рекордера (python ui.py) поднимает этот стенд сам.
"""
from __future__ import annotations

import html
import secrets
import threading
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

HOST, PORT = "127.0.0.1", 8770
LOGIN, PASSWORD = "demo", "demo"

_lock = threading.Lock()
_sessions: set[str] = set()
_payments: list[dict] = []

STYLE = """
*{box-sizing:border-box} body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;background:#f2f4f7;color:#1b2430}
header{background:#12324a;color:#fff;display:flex;gap:24px;align-items:center;padding:0 24px;height:56px}
header b{font-size:17px} header nav{display:flex;gap:4px;flex:1} header a{color:#d6e4ee;text-decoration:none;padding:8px 12px;border-radius:8px}
header a:hover,header a.on{background:#1f4a69;color:#fff} header span{color:#a9c0d0;font-size:13px}
main{max-width:860px;margin:28px auto;padding:0 20px} h1{font-size:24px;margin:0 0 16px}
.card{background:#fff;border:1px solid #dde3ea;border-radius:12px;padding:22px}
form{display:grid;gap:14px;max-width:440px} label{display:grid;gap:5px;font-weight:600}
input,select{font:inherit;height:40px;padding:0 12px;border:1px solid #c5ced8;border-radius:8px;background:#fff;color:inherit}
input:focus,select:focus{outline:2px solid #1f7ae0;outline-offset:-1px}
button{font:inherit;font-weight:600;height:40px;padding:0 18px;border:0;border-radius:8px;background:#1f7ae0;color:#fff;cursor:pointer}
button:hover{background:#1667c4} .err{background:#fde8e6;color:#a8231a;border-radius:8px;padding:10px 12px}
.ok{background:#e1f5e8;color:#11663a;border-radius:8px;padding:12px 14px;font-weight:600;margin-bottom:16px}
table{width:100%;border-collapse:collapse} th,td{text-align:left;padding:10px 8px;border-bottom:1px solid #e6ebf0} th{font-size:13px;color:#637184}
dl{display:grid;grid-template-columns:180px 1fr;gap:8px 16px;margin:0} dt{color:#637184} dd{margin:0}
.login{max-width:400px;margin:80px auto} .hint{color:#637184;font-size:13px;margin-top:14px} .tiles{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.tiles a{display:block;text-decoration:none;color:inherit} .tiles b{display:block;font-size:17px;margin-bottom:4px} .muted{color:#637184}
"""


def _page(title: str, body: str, active: str = "", logged_in: bool = True) -> bytes:
    nav = ""
    if logged_in:
        links = [("/", "Главная"), ("/payments", "Платежи"), ("/payments/new", "Новый платёж")]
        nav = ('<header><b>Учебный банк</b><nav>'
               + "".join(f'<a href="{href}"{" class=on" if href == active else ""}>{text}</a>' for href, text in links)
               + '</nav><span>Демо Операционист</span><a href="/logout">Выйти</a></header>')
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<title>{html.escape(title)} · Учебный банк</title><style>{STYLE}</style></head>'
            f'<body>{nav}<main>{body}</main></body></html>').encode("utf-8")


def _login_page(error: str = "") -> bytes:
    problem = f'<div class="err" role="alert">{html.escape(error)}</div>' if error else ""
    return _page("Вход", f'''<div class="login card"><h1>Вход в систему</h1>
<form method="post" action="/login">{problem}
<label for="login">Логин<input id="login" name="login" autocomplete="off" autofocus></label>
<label for="password">Пароль<input id="password" name="password" type="password" autocomplete="off"></label>
<button type="submit">Войти</button></form>
<p class="hint">Учебный стенд. Логин <b>demo</b>, пароль <b>demo</b>.</p></div>''', logged_in=False)


def _payment_form(values: dict | None = None, error: str = "") -> bytes:
    values = values or {}
    field = lambda name: html.escape(values.get(name, ""), quote=True)  # noqa: E731
    problem = f'<div class="err" role="alert">{html.escape(error)}</div>' if error else ""
    urgent = " selected" if values.get("kind") == "Срочный" else ""
    return _page("Новый платёж", f'''<h1>Новый платёж</h1><div class="card">
<form method="post" action="/payments/new">{problem}
<label for="account">Счёт получателя<input id="account" name="account" value="{field("account")}" autocomplete="off" inputmode="numeric"></label>
<label for="amount">Сумма<input id="amount" name="amount" value="{field("amount")}" autocomplete="off" inputmode="decimal"></label>
<label for="purpose">Назначение платежа<input id="purpose" name="purpose" value="{field("purpose")}" autocomplete="off"></label>
<label for="kind">Тип платежа<select id="kind" name="kind"><option>Обычный</option><option{urgent}>Срочный</option></select></label>
<div><button type="submit">Провести</button></div></form></div>''', active="/payments/new")


def _payment_card(payment: dict, created: bool) -> bytes:
    banner = '<div class="ok" role="status">Платёж проведён</div>' if created else ""
    rows = [("Номер документа", payment["id"]), ("Статус", "Проведён"), ("Счёт получателя", payment["account"]),
            ("Сумма", payment["amount"]), ("Назначение платежа", payment["purpose"]), ("Тип платежа", payment["kind"]),
            ("Дата", payment["at"])]
    items = "".join(f"<dt>{html.escape(name)}</dt><dd>{html.escape(str(value))}</dd>" for name, value in rows)
    return _page(f"Платёж {payment['id']}", f'<h1>Платёж № {payment["id"]}</h1>{banner}<div class="card"><dl>{items}</dl></div>'
                 '<p><a href="/payments">К списку платежей</a></p>', active="/payments")


def _payments_page() -> bytes:
    with _lock:
        payments = list(reversed(_payments))
    if not payments:
        body = '<div class="card muted">Платежей пока нет. Создай первый: «Новый платёж».</div>'
    else:
        rows = "".join(
            f'<tr><td><a href="/payments/{p["id"]}">{p["id"]}</a></td><td>{html.escape(p["account"])}</td>'
            f'<td>{html.escape(p["amount"])}</td><td>{html.escape(p["purpose"])}</td><td>Проведён</td></tr>' for p in payments)
        body = ('<div class="card"><table><thead><tr><th>№</th><th>Счёт получателя</th><th>Сумма</th><th>Назначение</th>'
                f'<th>Статус</th></tr></thead><tbody>{rows}</tbody></table></div>')
    return _page("Платежи", f"<h1>Платежи</h1>{body}", active="/payments")


def _home_page() -> bytes:
    return _page("Главная", '''<h1>Добро пожаловать</h1><div class="tiles">
<a class="card" href="/payments/new"><b>Новый платёж</b><span class="muted">Создать и провести платёжный документ</span></a>
<a class="card" href="/payments"><b>Платежи</b><span class="muted">Список проведённых документов</span></a></div>''', active="/")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _logged_in(self) -> bool:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return "sid" in cookie and cookie["sid"].value in _sessions

    def _send(self, body: bytes, status: int = 200, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, to: str, headers: dict | None = None) -> None:
        self._send(b"", 303, {"Location": to, **(headers or {})})

    def _form(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        data = parse_qs(self.rfile.read(length).decode("utf-8", "replace"), keep_blank_values=True)
        return {key: " ".join(values[0].split()) for key, values in data.items()}

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/logout":
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            if "sid" in cookie:
                _sessions.discard(cookie["sid"].value)
            return self._redirect("/login", {"Set-Cookie": "sid=; Path=/; Max-Age=0"})
        if path == "/login":
            return self._redirect("/") if self._logged_in() else self._send(_login_page())
        if not self._logged_in():
            return self._redirect("/login")
        if path == "/":
            return self._send(_home_page())
        if path == "/payments":
            return self._send(_payments_page())
        if path == "/payments/new":
            return self._send(_payment_form())
        if path.startswith("/payments/"):
            with _lock:
                payment = next((p for p in _payments if str(p["id"]) == path.rsplit("/", 1)[1]), None)
            if payment:
                return self._send(_payment_card(payment, created="created" in self.path))
        self._send(_page("Не найдено", "<h1>Страница не найдена</h1>"), 404)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/")
        form = self._form()
        if path == "/login":
            if form.get("login") == LOGIN and form.get("password") == PASSWORD:
                sid = secrets.token_hex(16)
                _sessions.add(sid)
                return self._redirect("/", {"Set-Cookie": f"sid={sid}; Path=/; HttpOnly; SameSite=Lax"})
            return self._send(_login_page("Неверный логин или пароль"), 401)
        if not self._logged_in():
            return self._redirect("/login")
        if path == "/payments/new":
            account = form.get("account", "").replace(" ", "")
            amount = form.get("amount", "").replace(" ", "").replace(",", ".")
            if not (account.isdigit() and len(account) == 20):
                return self._send(_payment_form(form, "Счёт получателя должен состоять из 20 цифр"), 422)
            try:
                positive = float(amount) > 0
            except ValueError:
                positive = False
            if not positive:
                return self._send(_payment_form(form, "Сумма должна быть больше нуля"), 422)
            if not form.get("purpose"):
                return self._send(_payment_form(form, "Укажи назначение платежа"), 422)
            with _lock:
                payment = {"id": len(_payments) + 1, "account": account, "amount": form["amount"],
                           "purpose": form["purpose"], "kind": form.get("kind") or "Обычный",
                           "at": datetime.now().strftime("%d.%m.%Y %H:%M")}
                _payments.append(payment)
            return self._redirect(f"/payments/{payment['id']}?created")
        self._send(_page("Не найдено", "<h1>Страница не найдена</h1>"), 404)


def start(port: int = PORT) -> ThreadingHTTPServer | None:
    """Поднимает стенд в фоне. None - если порт занят (стенд уже запущен)."""
    try:
        server = ThreadingHTTPServer((HOST, port), Handler)
    except OSError:
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> None:
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print(f"Порт {PORT} занят. Скорее всего, стенд уже запущен: http://{HOST}:{PORT}")
        return
    print(f"Учебный стенд: http://{HOST}:{PORT}  (логин {LOGIN}, пароль {PASSWORD})\nОстановить: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")


if __name__ == "__main__":
    main()
