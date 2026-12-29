"""Hilfen fuer die Sicherheitstests: lokale Server, Fake-Browser, Bildschirm auslesen."""

from __future__ import annotations

import os
import ssl
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest
import trustme
from playwright.async_api import Error as PlaywrightError

from console_error_scanner.app import ConsoleErrorScannerApp
from console_error_scanner.i18n import load_locale
from console_error_scanner.services import scanner as scanner_module
from console_error_scanner.services.scanner import Scanner

# Wegwerf-Zertifikat fuer localhost, je Testlauf neu erzeugt. Den Aussteller kennt niemand.
_TEST_CERT = trustme.CA().issue_cert("localhost")


class LocalServer:
    """HTTP-Server auf 127.0.0.1, der die empfangenen Cookies je Pfad festhaelt."""

    def __init__(self, https: bool = False) -> None:
        self.pages: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.requests: list[tuple[str, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self, with_body: bool) -> None:
                outer.requests.append((self.path, self.headers.get("Cookie") or ""))
                status, headers, body = outer.pages.get(self.path, (404, {}, b""))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if with_body:
                    self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                self._answer(True)

            def do_HEAD(self) -> None:  # noqa: N802
                self._answer(False)

            def log_message(self, *args: object) -> None:
                return None

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        self.url = f"http://localhost:{self.port}"
        if https:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            _TEST_CERT.configure_cert(context)
            # Handshake erst im Thread der Anfrage, sonst blockiert er accept()
            self._server.socket = context.wrap_socket(
                self._server.socket, server_side=True, do_handshake_on_connect=False
            )
            self._server.handle_error = lambda *args: None  # type: ignore[method-assign]
            self.url = f"https://localhost:{self.port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def add(self, path: str, body: str = "", status: int = 200, **headers: str) -> None:
        """Hinterlegt eine Antwort. Header-Namen mit Unterstrich statt Bindestrich."""
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        self.pages[path] = (status, named, body.encode())

    def add_sitemap(self, path: str, *urls: str) -> None:
        """Hinterlegt eine Sitemap mit den angegebenen Eintraegen."""
        self.add(path, sitemap_xml(*urls), Content_Type="application/xml")

    def cookies(self) -> set[str]:
        """Alle empfangenen Cookie-Header (leer = Anfrage ohne Cookie)."""
        return {cookie for _, cookie in self.requests}

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@contextmanager
def two_servers() -> Iterator[tuple[LocalServer, LocalServer, str, str]]:
    """Zwei Server mit verschiedenen Hostnamen: Ziel (localhost) und fremd (127.0.0.1)."""
    target, foreign = LocalServer(), LocalServer()
    try:
        yield target, foreign, f"http://localhost:{target.port}", f"http://127.0.0.1:{foreign.port}"
    finally:
        target.close()
        foreign.close()


@contextmanager
def https_server() -> Iterator[LocalServer]:
    """HTTPS-Server mit selbstsigniertem Zertifikat."""
    server = LocalServer(https=True)
    try:
        yield server
    finally:
        server.close()


def skip_without_browser(error: PlaywrightError) -> None:
    """Ueberspringt lokal ohne Browser. In der CI ist er Pflicht, dort bleibt es rot."""
    if "Executable doesn't exist" in str(error) and not os.environ.get("CI"):
        pytest.skip("Chromium fehlt: python -m playwright install chromium")
    raise error


def sitemap_xml(*urls: str) -> str:
    """Baut eine Sitemap."""
    entries = "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'


class FakeBrowser:
    """Browser-Ersatz: merkt sich Cookies und Ziele, feuert Konsolenmeldungen."""

    def __init__(self, console: list[tuple[str, str]] | None = None) -> None:
        self.console = console or []
        self.visits: list[tuple[str, list[dict[str, Any]]]] = []

    def is_connected(self) -> bool:
        return True

    async def close(self) -> None:
        return None

    async def new_context(self, **kwargs: object) -> _FakeContext:
        return _FakeContext(self)


class _FakeContext:
    def __init__(self, browser: FakeBrowser) -> None:
        self.browser = browser
        self.cookies: list[dict[str, Any]] = []

    async def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
        self.cookies.extend(cookies)

    async def new_cdp_session(self, page: object) -> _FakePage:
        return _FakePage(self)

    async def new_page(self) -> _FakePage:
        return _FakePage(self)

    async def close(self) -> None:
        return None


class _FakePage:
    def __init__(self, context: _FakeContext) -> None:
        self.context = context
        self.handlers: dict[str, Callable[[Any], None]] = {}

    def on(self, event: str, handler: Callable[[Any], None]) -> None:
        self.handlers[event] = handler

    def set_default_timeout(self, timeout: float) -> None:
        return None

    async def send(self, command: str) -> None:
        return None

    async def detach(self) -> None:
        return None

    async def goto(self, url: str, **kwargs: object) -> None:
        self.context.browser.visits.append((url, self.context.cookies))
        for text, source in self.context.browser.console:
            location = {"url": source, "lineNumber": 0}
            self.handlers["console"](SimpleNamespace(type="error", text=text, location=location))
        raise RuntimeError("Fake-Browser laedt keine Seiten")


def use_fake_browser(monkeypatch: Any, browser: FakeBrowser) -> None:
    """Haengt den Fake-Browser in den Scanner ein (ein Versuch, keine Wartezeit)."""

    class _Playwright:
        async def start(self) -> _Playwright:
            return self

        async def stop(self) -> None:
            return None

    async def launch(self: Scanner) -> FakeBrowser:
        return browser

    monkeypatch.setattr(scanner_module, "async_playwright", _Playwright)
    monkeypatch.setattr(Scanner, "_launch_browser", launch)
    monkeypatch.setattr(Scanner, "MAX_RETRIES", 1)


def make_app(monkeypatch: Any, **kwargs: Any) -> ConsoleErrorScannerApp:
    """Deutsche App ohne Haftungshinweis und ohne Rate-Limit."""
    load_locale("de")
    monkeypatch.setattr(ConsoleErrorScannerApp, "_ask_disclaimer", lambda self: None)
    app = ConsoleErrorScannerApp(**kwargs)
    app.rate_per_minute = 0
    return app


async def settle(app: ConsoleErrorScannerApp, pilot: Any) -> None:
    """Wartet auf laufende Worker und das Neuzeichnen."""
    await app.workers.wait_for_complete()
    for _ in range(5):
        await pilot.pause()


def screen_state(app: ConsoleErrorScannerApp) -> tuple[str, set[str]]:
    """Liest Text und Klick-Aktionen aus dem fertig gezeichneten Bildschirm."""
    text: list[str] = []
    actions: set[str] = set()
    for strip in app.screen._compositor.render_strips():
        for segment in strip:
            text.append(segment.text)
            if segment.style is not None and "@click" in segment.style.meta:
                actions.add(str(segment.style.meta["@click"]))
        text.append("\n")
    return "".join(text), actions
