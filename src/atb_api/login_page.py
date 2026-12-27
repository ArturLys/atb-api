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

PAGE_LIFETIME = 600.0
_MAX_BODY = 4096

_STYLE = (
    ":root{color-scheme:light dark}body{font:17px/1.5 system-ui,sans-serif;max-width:22rem;margin:14vh auto;padding:0 1rem}"
    "h1{font-size:1.4rem;margin:0 0 .5rem}input,button{font:inherit;width:100%;box-sizing:border-box;padding:.7rem;margin:.4rem 0;"
    "border-radius:.5rem;border:1px solid #8888}button{background:#1b5fc1;color:#fff;border:0;cursor:pointer}"
    ".err{color:#d33}small{opacity:.7}"
)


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


class LoginPage:
    """Serves the form on 127.0.0.1 under a one-off secret path until sign-in succeeds or PAGE_LIFETIME passes."""

    def __init__(self, client: AtbClient, on_done: Callable[[], None] | None = None) -> None:
        self.client = client
        self.on_done = on_done
        self.done = False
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
            "<form method='post'><input name='phone' type='tel' autocomplete='tel' placeholder='+380' required autofocus>"
            "<button>Надіслати код</button></form>"
            "<small>Сторінка працює на твоєму комп'ютері. Номер і код ідуть лише на сервери АТБ.</small>",
            error,
        )

    def _code_form(self, error: str = "") -> str:
        return self._page(
            "Код з SMS",
            "<form method='post'><input name='code' inputmode='numeric' autocomplete='one-time-code' required autofocus>"
            f"<button>Увійти</button></form><p><a href='{self._path}'>Інший номер</a></p>",
            error,
        )

    @staticmethod
    def _page(title: str, body: str, error: str = "") -> str:
        err = f"<p class='err'>{html.escape(error)}</p>" if error else ""
        return (
            "<!DOCTYPE html><html lang='uk'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'><meta name='referrer' content='no-referrer'>"
            f"<title>{title}</title><style>{_STYLE}</style></head><body><h1>{title}</h1>{err}{body}</body></html>"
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
                self.client.request_otp(phone)
            except (AtbError, ValueError) as exc:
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
                if self.path != page._path:
                    return self._send("", 404)
                self._send(page._success() if page.done else page._phone_form())

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                if self.path != page._path or not 0 < length <= _MAX_BODY:
                    return self._send("", 404)
                self._send(page._submit(parse_qs(self.rfile.read(length).decode("utf-8", "replace"))))

        return Handler
