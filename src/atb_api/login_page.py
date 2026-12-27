"""Local sign-in page: phone, then SMS code, typed into the user's own browser instead of a terminal or a chat."""

from __future__ import annotations

import html
import os
import secrets
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from .client import AtbClient
from .exceptions import AtbError
from .session import normalize_phone

PAGE_LIFETIME = 600.0
_MAX_BODY = 4096

_STYLE = """
:root{color-scheme:light dark;--page:light-dark(#faf9f5,#262624);--card:light-dark(#fff,#30302e);--text:light-dark(#141413,#faf9f5);
--dim:light-dark(#73726c,#9c9a92);--edge:light-dark(#1f1e1d4d,#dedcd14d);--bad:light-dark(#7f2c28,#ee8884)}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:var(--page);color:var(--text);font:16px/1.4 system-ui,sans-serif}
main{width:100%;max-width:360px;padding:24px;background:var(--card);border:1px solid light-dark(#1f1e1d26,#dedcd126);border-radius:12px}
h1{font-size:20px;line-height:1.25;font-weight:600;margin:0 0 6px}p{margin:0 0 16px}form{margin:0}
.box{display:flex;align-items:center;border:1px solid var(--edge);border-radius:8px;font-size:20px;font-variant-numeric:tabular-nums}
.box:focus-within{border-color:var(--text);box-shadow:0 0 0 1px var(--text)}
.box span{padding-left:14px;color:var(--dim)}
input{flex:1;min-width:0;height:48px;padding:0 14px 0 8px;font:inherit;color:inherit;background:none;border:0;outline:0}
.code input{padding:0 14px;text-align:center;letter-spacing:.35em}
button{width:100%;min-height:44px;margin-top:12px;font:inherit;font-weight:600;color:light-dark(#fff,#141413);background:var(--text);border:0;border-radius:8px;cursor:pointer}
button:hover{opacity:.9}button:focus-visible,a:focus-visible{outline:2px solid var(--text);outline-offset:2px}
.err{min-height:20px;margin:6px 0 0;font-size:14px;color:var(--bad)}
small{display:block;margin-top:16px;font-size:13px;color:var(--dim)}
.more{display:flex;justify-content:space-between;margin-top:16px;font-size:14px}
.more a,.more button{width:auto;min-height:0;margin:0;padding:0;font:inherit;font-weight:400;color:var(--dim);background:none;text-decoration:underline;text-underline-offset:3px}
"""

# Types the number as 73 737 37 97 after a fixed +380; 073…, 380… and +380… can be pasted too.
_PHONE_JS = """
const box = document.querySelector('[name=phone]'), err = document.querySelector('.err');
const clean = v => v.replace(/\\D/g, '').replace(/^(?:3?80)?0*/, '').slice(0, 9);
const pretty = d => [d.slice(0, 2), d.slice(2, 5), d.slice(5, 7), d.slice(7)].filter(Boolean).join(' ');
box.addEventListener('input', () => {
  const foreign = /^\\s*\\+(?!$|3$|38$|380)/.test(box.value.replace(/[\\s()-]/g, ''));
  const after = foreign ? 0 : box.value.slice(box.selectionStart).replace(/\\D/g, '').length;
  box.value = foreign ? '' : pretty(clean(box.value));
  let at = box.value.length;
  for (let left = after; left > 0 && at > 0; at--) if (/\\d/.test(box.value[at - 1])) left--;
  box.setSelectionRange(at, at);
  err.textContent = foreign ? 'АТБ приймає лише українські номери, +380.' : '';
});
box.form.addEventListener('submit', e => {
  const left = 9 - clean(box.value).length;
  if (left > 0) { e.preventDefault(); err.textContent = 'Бракує цифр: ' + left + '.'; box.focus(); }
});
"""

# Sends the code by itself once all six digits are in.
_CODE_JS = """
const box = document.querySelector('[name=code]');
box.addEventListener('input', () => {
  box.value = box.value.replace(/\\D/g, '');
  if (box.value.length === 6) box.form.requestSubmit();
});
box.form.addEventListener('submit', () => { box.readOnly = true; });
"""


def open_in_browser(url: str) -> bool:
    """Open the default browser without letting it write to our stdout (an MCP server talks over it)."""
    try:
        if sys.platform == "win32":
            os.startfile(url)  # noqa: S606
            return True
        opener = shutil.which("open" if sys.platform == "darwin" else "xdg-open")
        if not opener:
            return False
        subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
        return True
    except OSError:
        return False


def _pretty_phone(phone: str) -> str:
    """+380737373797 as +380 73 737 37 97."""
    return " ".join((phone[:4], phone[4:6], phone[6:9], phone[9:11], phone[11:]))


class LoginPage:
    """Serves the form on 127.0.0.1 under a one-off secret path until sign-in succeeds or PAGE_LIFETIME passes."""

    def __init__(self, client: AtbClient, on_done: Callable[[], None] | None = None) -> None:
        self.client = client
        self.on_done = on_done
        self.done = False
        self._phone: str | None = None  # set once a code was sent, so a reload stays on the code step
        self._path = f"/{secrets.token_urlsafe(18)}"
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}{self._path}"
        self._timer = threading.Timer(PAGE_LIFETIME, self.close)
        self._timer.daemon = True

    def start(self) -> str:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self._timer.start()
        return self.url

    @property
    def is_open(self) -> bool:
        return self._server.socket.fileno() != -1

    def close(self) -> None:
        self._timer.cancel()
        if self.is_open:
            self._server.shutdown()
            self._server.server_close()
            self.client.close()

    def _phone_form(self, error: str = "") -> str:
        return self._page(
            "Вхід в АТБ",
            "<p>Введи номер, на який зареєстрований застосунок АТБ. Прийде SMS з кодом.</p>"
            "<form method='post' novalidate><label class='box'><span>+380</span><input name='phone' type='tel' inputmode='numeric'"
            " autocomplete='tel-national' placeholder='67 123 45 67' aria-label='Номер телефону після +380' aria-describedby='err' autofocus></label>"
            f"{self._error(error)}<button>Надіслати код</button></form>"
            "<small>Сторінка працює на твоєму комп'ютері. Номер і код ідуть лише на сервери АТБ.</small>"
            f"<script>{_PHONE_JS}</script>",
        )

    def _code_form(self, error: str = "") -> str:
        phone = html.escape(self._phone or "")
        return self._page(
            "Код з SMS",
            f"<p>Надіслали на {_pretty_phone(phone)}.</p>"
            "<form method='post' novalidate><label class='box code'><input name='code' inputmode='numeric' autocomplete='one-time-code'"
            " aria-label='Код з SMS' aria-describedby='err' autofocus></label>"
            f"{self._error(error)}<button>Увійти</button></form>"
            f"<div class='more'><a href='{self._path}?new'>Інший номер</a>"
            f"<form method='post'><input type='hidden' name='phone' value='{phone}'><button>Надіслати ще раз</button></form></div>"
            f"<script>{_CODE_JS}</script>",
        )

    @staticmethod
    def _error(text: str) -> str:
        return f"<p class='err' id='err' role='alert'>{html.escape(text)}</p>"

    @staticmethod
    def _page(title: str, body: str) -> str:
        return (
            "<!DOCTYPE html><html lang='uk'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'><meta name='referrer' content='no-referrer'>"
            f"<title>{title}</title><style>{_STYLE}</style></head><body><main><h1>{title}</h1>{body}</main></body></html>"
        )

    def _submit(self, form: dict[str, list[str]]) -> str:
        phone, code = (form.get("phone") or [""])[0].strip(), (form.get("code") or [""])[0].strip()
        with self._lock:
            if self.done:
                return self._success()
            if code:
                try:
                    self.client.verify_otp(code)
                except (AtbError, ValueError) as exc:
                    return self._code_form(f"АТБ не прийняв код: {exc}")
                self.done = True
                if self.on_done:
                    self.on_done()
                threading.Timer(1.0, self.close).start()
                return self._success()
            try:
                self._phone = normalize_phone(phone)
            except ValueError:
                return self._phone_form("Потрібен український номер: +380 і ще 9 цифр.")
            try:
                self.client.request_otp(self._phone)
            except (AtbError, ValueError) as exc:
                self._phone = None
                return self._phone_form(f"Код не надіслано: {exc}")
            return self._code_form()

    def _success(self) -> str:
        return self._page("Готово", "<p>Вхід виконано. Можна закрити вкладку й повернутися до розмови.</p>")

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        page = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def _send(self, body: str, status: int = 200) -> None:
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                path, _, query = self.path.partition("?")
                if path != page._path:
                    return self._send("", 404)
                if query == "new":
                    page._phone = None
                self._send(page._success() if page.done else page._code_form() if page._phone else page._phone_form())

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                if self.path != page._path or not 0 < length <= _MAX_BODY:
                    return self._send("", 404)
                self._send(page._submit(parse_qs(self.rfile.read(length).decode("utf-8", "replace"))))

        return Handler
