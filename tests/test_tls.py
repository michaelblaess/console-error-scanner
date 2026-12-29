"""HTTPS-Zertifikate werden geprueft, ausser der Anwender schaltet das ab."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable
from typing import Any

import pytest
from helpers import LocalServer, https_server, make_app, settle, skip_without_browser
from playwright.async_api import Error as PlaywrightError
from textual.widgets import Checkbox

from console_error_scanner import app as app_module
from console_error_scanner.app import _SitemapErrorScreen
from console_error_scanner.i18n import load_locale
from console_error_scanner.models import settings as settings_module
from console_error_scanner.models.robots import RobotsChecker
from console_error_scanner.models.scan_result import PageStatus, ScanResult
from console_error_scanner.models.settings import Settings
from console_error_scanner.models.sitemap import SitemapError, SitemapParser, discover_sitemap
from console_error_scanner.services.chromium import SandboxBlockedError
from console_error_scanner.services.preview_service import PreviewService
from console_error_scanner.services.scanner import Scanner

_OFF: dict[str, Any] = {"verify_tls": False}


@pytest.fixture(autouse=True)
def _german() -> None:
    load_locale("de")


def _assert_explained(text: str) -> None:
    assert "Zertifikat von localhost abgelehnt" in text
    assert "Einstellungen > Netzwerk" in text
    assert "--insecure" in text
    assert "((" not in text, "roher Ausnahmetext"


def _parse(server: LocalServer, **options: Any) -> list[str]:
    return asyncio.run(SitemapParser(f"{server.url}/sitemap.xml", **options).parse())


def _discover(server: LocalServer, **options: Any) -> list[str]:
    return [asyncio.run(discover_sitemap(server.url, **options))]


@pytest.mark.parametrize("load", [_parse, _discover])
def test_sitemap_needs_a_valid_certificate(load: Callable[..., list[str]]) -> None:
    with https_server() as server:
        server.add_sitemap("/sitemap.xml", f"{server.url}/a")
        with pytest.raises(SitemapError) as caught:
            load(server)
        _assert_explained(str(caught.value))
        assert server.requests == []

        assert load(server, **_OFF)
        assert server.requests


def test_robots_reports_the_certificate() -> None:
    with https_server() as server:
        server.add("/robots.txt", "User-agent: *\nDisallow: /a")
        strict, relaxed = RobotsChecker(), RobotsChecker()
        asyncio.run(strict.load(server.url))
        asyncio.run(relaxed.load(server.url, **_OFF))
        _assert_explained(strict.tls_error)
        assert relaxed.tls_error == ""
        assert relaxed.is_allowed(f"{server.url}/a") is False


def _scan(server: LocalServer, **options: Any) -> tuple[ScanResult, list[str]]:
    """Laedt eine Seite im echten Browser."""

    async def drive() -> tuple[ScanResult, list[str]]:
        from playwright.async_api import async_playwright

        scanner = Scanner(timeout=10, accept_consent=False, trigger_lazy_load=False, rate_per_minute=0, **options)
        result = ScanResult(url=f"{server.url}/a")
        lines: list[str] = []
        async with async_playwright() as playwright:
            try:
                await _start_once(playwright)
            except SandboxBlockedError:
                pytest.skip("Sandbox gesperrt, siehe test_browser_start")
            except PlaywrightError as e:
                skip_without_browser(e)
        await scanner.scan_urls([result], on_log=lines.append)
        return result, lines

    return asyncio.run(drive())


async def _start_once(playwright: Any) -> None:
    from console_error_scanner.services.chromium import launch_browser

    await (await launch_browser(playwright)).close()


def test_chromium_needs_a_valid_certificate() -> None:
    with https_server() as server:
        server.add("/a", "<title>x</title>", Content_Type="text/html")
        result, lines = _scan(server)
        assert result.status is PageStatus.ERROR
        assert result.http_status_code == 0
        assert result.has_errors, "die Seite darf nicht als sauber zaehlen"
        assert result.retry_count == 1, "ein abgelehntes Zertifikat wird nicht wiederholt"
        explained = [line for line in lines if "abgelehnt" in line]
        assert len(explained) == 1
        _assert_explained(explained[0])
        assert "ERR_CERT" in explained[0]
        assert not any("ausgeschaltet" in line for line in lines)
        assert server.requests == []

        result, lines = _scan(server, **_OFF)
        assert result.http_status_code == 200
        assert any("Zertifikatsprüfung ist ausgeschaltet" in line for line in lines)


def test_preview_needs_a_valid_certificate() -> None:
    with https_server() as server:
        server.add("/a", "<title>x</title>", Content_Type="text/html")

        async def drive() -> None:
            service = PreviewService()
            try:
                try:
                    await service._ensure_browser()
                except SandboxBlockedError:
                    pytest.skip("Sandbox gesperrt, siehe test_browser_start")
                except PlaywrightError as e:
                    skip_without_browser(e)
                assert await service.capture(f"{server.url}/a") is None
                _assert_explained(service.last_error)
                service.verify_tls = False
                assert await service.capture(f"{server.url}/a")
                assert service.last_error == ""
            finally:
                await service.close()

        asyncio.run(drive())


@pytest.mark.parametrize(
    ("stored", "expected"), [({}, True), ({"verify_tls": None}, True), ({"verify_tls": True}, True), (_OFF, False)]
)
def test_settings_file_defaults_to_verification(stored: dict[str, Any], expected: bool) -> None:
    settings_module.SETTINGS_FILE.write_text(json.dumps({"theme": "textual-dark", **stored}), encoding="utf-8")
    assert Settings.load().verify_tls is expected


def _open(monkeypatch: Any, server: LocalServer, **options: Any) -> tuple[list[str], str, list[str]]:
    """Startet die App mit der Sitemap des Servers: geladene URLs, Fehlerdialog, Log."""
    from textual_widgets import LogPanel

    app = make_app(monkeypatch, sitemap_url=f"{server.url}/sitemap.xml", **options)

    async def drive() -> tuple[list[str], str, list[str]]:
        async with app.run_test() as pilot:
            await settle(app, pilot)
            dialog = app.screen._message if isinstance(app.screen, _SitemapErrorScreen) else ""
            return app._urls, dialog, list(app.screen_stack[0].query_one("#scan-log", LogPanel)._lines)

    return asyncio.run(drive())


def test_app_verifies_by_default_and_both_switches_turn_it_off(monkeypatch: Any) -> None:
    with https_server() as server:
        server.add("/robots.txt", "")
        server.add_sitemap("/sitemap.xml", f"{server.url}/a")

        urls, dialog, log = _open(monkeypatch, server)
        assert urls == []
        _assert_explained(dialog)
        assert not any("ausgeschaltet" in line for line in log)

        urls, dialog, log = _open(monkeypatch, server, insecure=True)
        assert (urls, dialog) == ([f"{server.url}/a"], "")
        assert any("Zertifikatsprüfung ist ausgeschaltet" in line for line in log)

        Settings(verify_tls=False).save()
        urls, dialog, _ = _open(monkeypatch, server)
        assert (urls, dialog) == ([f"{server.url}/a"], "")


def test_insecure_is_never_saved(monkeypatch: Any) -> None:
    """Auch nicht, wenn der Einstellungsdialog waehrend des Laufs gespeichert wird."""
    app = make_app(monkeypatch, insecure=True)

    async def drive() -> None:
        async with app.run_test() as pilot:
            app.action_show_settings()
            await pilot.pause()
            assert app.screen.query_one("#set-verify-tls", Checkbox).value is True
            await pilot.press("ctrl+s")
            await pilot.pause()

    asyncio.run(drive())
    assert app.verify_tls is False, "der Schalter gilt bis zum Ende des Laufs"
    assert json.loads(settings_module.SETTINGS_FILE.read_text(encoding="utf-8"))["verify_tls"] is True


def test_checkbox_is_saved_and_applies_at_once(monkeypatch: Any) -> None:
    app = make_app(monkeypatch)

    async def drive() -> None:
        async with app.run_test() as pilot:
            app.action_show_settings()
            await pilot.pause()
            app.screen.query_one("#set-verify-tls", Checkbox).value = False
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert app.verify_tls is False
            app.action_show_settings()
            await pilot.pause()
            assert app.screen.query_one("#set-verify-tls", Checkbox).value is False

    asyncio.run(drive())
    assert Settings.load().verify_tls is False


@pytest.mark.parametrize(("arguments", "expected"), [([], False), (["--insecure"], True)])
def test_command_line_switch_reaches_the_app(monkeypatch: Any, arguments: list[str], expected: bool) -> None:
    from console_error_scanner import __main__ as main_module

    seen: dict[str, Any] = {}

    class FakeApp:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

        def run(self) -> None:
            return None

    monkeypatch.setattr(app_module, "ConsoleErrorScannerApp", FakeApp)
    monkeypatch.setattr(main_module, "_enable_faulthandler", lambda: None)
    monkeypatch.setattr(main_module, "_silence_proactor_teardown_noise", lambda: None)
    monkeypatch.setattr(main_module, "_preinit_graphics_backend", lambda: None)
    monkeypatch.setattr(sys, "argv", ["console-error-scanner", *arguments])
    main_module.main()
    assert seen["insecure"] is expected
