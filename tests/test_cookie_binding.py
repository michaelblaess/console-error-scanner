"""Auth-Cookies gehen nur an den Host, den der Anwender eingegeben hat."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from helpers import FakeBrowser, make_app, settle, two_servers, use_fake_browser

from console_error_scanner.app import ConsoleErrorScannerApp
from console_error_scanner.models.history import HistoryEntry

_COOKIES = [{"name": "auth", "value": "geheim"}]


def _run(app: ConsoleErrorScannerApp, scan: bool = False) -> None:
    async def drive() -> None:
        async with app.run_test(size=(200, 45)) as pilot:
            await settle(app, pilot)
            if scan:
                app.action_start_scan()
                await settle(app, pilot)

    asyncio.run(drive())


def test_redirect_to_foreign_host_gets_no_cookie(monkeypatch: Any) -> None:
    with two_servers() as (target, foreign, target_url, foreign_url):
        target.add("/sitemap.xml", status=302, Location=f"{foreign_url}/s.xml")
        foreign.add_sitemap("/s.xml", f"{target_url}/a")
        _run(make_app(monkeypatch, sitemap_url=f"{target_url}/sitemap.xml", cookies=_COOKIES))

        assert ("/sitemap.xml", "auth=geheim") in target.requests, "das Ziel muss die Cookies weiter bekommen"
        assert "/s.xml" in {path for path, _ in foreign.requests}
        assert foreign.cookies() == {""}


def test_foreign_sitemap_from_robots_gets_no_cookie(monkeypatch: Any) -> None:
    with two_servers() as (target, foreign, target_url, foreign_url):
        target.add("/robots.txt", f"Sitemap: {foreign_url}/s.xml")
        foreign.add_sitemap("/s.xml", f"{foreign_url}/a")
        _run(make_app(monkeypatch, sitemap_url=target_url, cookies=_COOKIES))

        assert target.cookies() == {"auth=geheim"}
        assert {"/s.xml", "/robots.txt"} <= {path for path, _ in foreign.requests}
        assert foreign.cookies() == {""}


def test_browser_sets_cookies_only_for_target_host(monkeypatch: Any) -> None:
    browser = FakeBrowser()
    use_fake_browser(monkeypatch, browser)
    with two_servers() as (target, _, target_url, foreign_url):
        target.add_sitemap("/sitemap.xml", f"{target_url}/a", f"{foreign_url}/b")
        _run(make_app(monkeypatch, sitemap_url=f"{target_url}/sitemap.xml", cookies=_COOKIES), scan=True)

    visits = {url: [c["value"] for c in cookies] for url, cookies in browser.visits}
    assert visits == {f"{target_url}/a": ["geheim"], f"{foreign_url}/b": []}


def test_history_entry_keeps_the_entered_host(monkeypatch: Any) -> None:
    """Die History merkt sich die fremde Sitemap, die Cookies folgen ihr nicht."""
    from console_error_scanner.models.history import History

    browser = FakeBrowser()
    use_fake_browser(monkeypatch, browser)
    with two_servers() as (target, foreign, target_url, foreign_url):
        target.add("/robots.txt", f"Sitemap: {foreign_url}/s.xml")
        foreign.add_sitemap("/s.xml", f"{foreign_url}/a")
        _run(make_app(monkeypatch, sitemap_url=target_url, cookies=_COOKIES), scan=True)
        entry = History.load()[0]
        assert entry.sitemap_url == f"{foreign_url}/s.xml"

        app = make_app(monkeypatch, cookies=_COOKIES)

        async def drive() -> None:
            async with app.run_test() as pilot:
                app._on_history_selected(entry)
                await settle(app, pilot)

        asyncio.run(drive())
        assert foreign.cookies() == {""}


def test_history_stores_no_cookie_values() -> None:
    from console_error_scanner.models.history import History

    History.add(HistoryEntry(sitemap_url="https://example.com/s.xml", cookies=_COOKIES))
    raw = History.HISTORY_FILE.read_text(encoding="utf-8")
    assert "geheim" not in raw
    assert "auth" in raw
    assert "--cookie auth" in History.load()[0].display_label()


def test_settings_change_does_not_log_cookie_values(monkeypatch: Any) -> None:
    from textual_widgets import LogPanel

    app = make_app(monkeypatch)
    lines: list[str] = []

    async def drive() -> None:
        async with app.run_test() as pilot:
            app._on_settings_closed({"cookies": "auth=geheim"})
            await pilot.pause()
            lines.extend(app.query_one("#scan-log", LogPanel)._lines)

    asyncio.run(drive())
    assert any("Cookies" in line for line in lines)
    assert not any("geheim" in line for line in lines)


def test_subdomain_and_downgrade_get_no_cookie() -> None:
    from console_error_scanner.models.cookies import browser_cookies, client_cookie_options

    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[str(request.url)] = request.headers.get("cookie")
        return httpx.Response(200)

    async def drive() -> None:
        options = client_cookie_options(_COOKIES, "https://example.com/")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), **options) as client:
            for url in ("https://example.com/", "https://sub.example.com/", "http://example.com/"):
                await client.get(url)

    asyncio.run(drive())
    assert seen == {
        "https://example.com/": "auth=geheim",
        "https://sub.example.com/": None,
        "http://example.com/": None,
    }
    assert browser_cookies(_COOKIES, "https://example.com", "https://sub.example.com/") == []
    assert browser_cookies(_COOKIES, "https://example.com", "https://example.com/x")[0]["secure"] is True
    assert browser_cookies(_COOKIES, "sitemap.xml", "https://example.com/x") == []
