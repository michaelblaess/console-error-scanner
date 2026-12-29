"""Der Browser startet mit Sandbox, oder die App erklaert, warum nicht."""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from helpers import LocalServer, skip_without_browser
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from console_error_scanner.i18n import load_locale
from console_error_scanner.services import chromium
from console_error_scanner.services.chromium import SandboxBlockedError, launch_browser
from console_error_scanner.services.scanner import Scanner

_BLOCKED = "Launch failed\n[FATAL:zygote_host_impl_linux.cc] No usable sandbox! If you are running on Ubuntu 23.10+"


async def _load_page(url: str) -> str:
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright)
        try:
            page = await browser.new_page()
            await page.goto(url)
            return await page.title()
        finally:
            await browser.close()


@pytest.mark.parametrize("channels", [("chrome", None), (None,)], ids=["wie-in-der-app", "nur-chromium"])
def test_real_browser_loads_a_page_or_explains_the_sandbox(
    monkeypatch: pytest.MonkeyPatch, channels: tuple[str | None, ...]
) -> None:
    """Zwei zulaessige Ausgaenge: Seite geladen, oder gesperrte Sandbox unter Linux."""
    monkeypatch.setattr(chromium, "BROWSER_CHANNELS", channels)
    load_locale("de")
    server = LocalServer()
    server.add("/", "<title>Testseite</title>", Content_Type="text/html")
    try:
        title = asyncio.run(_load_page(f"{server.url}/"))
    except SandboxBlockedError as e:
        assert sys.platform == "linux"
        assert "Linux die Sandbox sperrt" in str(e)
        assert "Google Chrome installieren" in str(e)
        assert "apparmor-userns-restrictions.md" in str(e)
        assert server.requests == []
    except PlaywrightError as e:
        skip_without_browser(e)
    else:
        assert title == "Testseite"
        assert "/" in {path for path, _ in server.requests}
    finally:
        server.close()


def _fake_playwright(calls: list[dict[str, Any]], *errors: str) -> Any:
    """Playwright-Ersatz, dessen Starts der Reihe nach scheitern."""
    pending = list(errors)

    async def launch(**kwargs: Any) -> object:
        calls.append(kwargs)
        if pending:
            raise PlaywrightError(pending.pop(0))
        return object()

    return SimpleNamespace(chromium=SimpleNamespace(launch=launch))


@pytest.mark.parametrize(
    "errors",
    [("Chromium distribution 'chrome' is not found", _BLOCKED), (_BLOCKED, "Executable doesn't exist")],
    ids=["chromium-gesperrt", "chrome-gesperrt"],
)
def test_blocked_sandbox_is_explained_without_fallback(monkeypatch: pytest.MonkeyPatch, errors: Any) -> None:
    monkeypatch.setattr(chromium, "sandbox_enabled", lambda: True)
    load_locale("de")
    calls: list[dict[str, Any]] = []
    with pytest.raises(SandboxBlockedError, match="apparmor-userns-restrictions") as caught:
        asyncio.run(launch_browser(_fake_playwright(calls, *errors)))
    assert "zygote" not in str(caught.value)
    assert len(calls) == 2
    assert all(call["chromium_sandbox"] is True and "--no-sandbox" not in call["args"] for call in calls)


def test_other_start_errors_stay_visible() -> None:
    with pytest.raises(PlaywrightError, match="kaputt"):
        asyncio.run(launch_browser(_fake_playwright([], "erster", "kaputt")))


def test_scanner_uses_the_shared_start() -> None:
    calls: list[dict[str, Any]] = []
    scanner = Scanner(headless=False, proxy="http://proxy.example.com:8080")
    scanner._playwright = _fake_playwright(calls)
    asyncio.run(scanner._launch_browser())
    assert calls[0]["headless"] is False
    assert calls[0]["proxy"] == {"server": "http://proxy.example.com:8080"}
