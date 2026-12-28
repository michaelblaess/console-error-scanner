"""Fremdtext darf in Oberflaeche, Links und Reports nichts ausloesen."""

from __future__ import annotations

import asyncio
import random
from pathlib import Path
from typing import Any

import pytest
from helpers import FakeBrowser, make_app, screen_state, settle, sitemap_xml, use_fake_browser
from rich.text import Text

from console_error_scanner.models.scan_result import (
    ErrorType,
    PageError,
    PageStatus,
    ResourceSize,
    ScanResult,
    ScanSummary,
)
from console_error_scanner.services.reporter import Reporter

_CLICK = "[@click=app.quit]KLICK[/]"
_SPACED = "[ @click=app.quit]KLICK"
_ESC = "\x1b]52;c;QUJD\x1b\\"
_FILE_TARGETS = [r"\\host\share\x.exe", "file://host/share/x.exe", "C:/Windows/notepad.exe", "javascript:alert(1)"]


def _page(url: str = "https://example.com/a", message: str = "x", source: str = "") -> ScanResult:
    return ScanResult(
        url=url,
        status=PageStatus.ERROR,
        errors=[PageError(error_type=ErrorType.CONSOLE_ERROR, message=message, source=source)],
        resource_sizes=[ResourceSize(url=url, size_bytes=5, resource_type="image")],
        page_size_bytes=5,
        response_headers={"x-test": message},
    )


def _assert_harmless(app: Any) -> str:
    text, actions = screen_state(app)
    assert not {a for a in actions if "open_link" not in a and "toggle_stats_headers" not in a}, actions
    assert "\x1b" not in text
    assert "\x9b" not in text
    return text


@pytest.mark.parametrize("target", _FILE_TARGETS)
def test_only_web_targets_become_links(monkeypatch: Any, target: str) -> None:
    app = make_app(monkeypatch)
    assert app.link_markup("Text", target) == "Text"
    assert target not in app._link_registry.values()


def test_web_and_own_files_stay_clickable(monkeypatch: Any) -> None:
    app = make_app(monkeypatch)
    assert "open_link" in app.link_markup("Text", "https://example.com/")
    assert "open_link" in app.file_link_markup("C:/tmp/report.html")


def test_sitemap_keeps_only_web_entries(monkeypatch: Any, tmp_path: Path) -> None:
    sitemap = tmp_path / "s.xml"
    urls = ["https://example.com/a", "https:///ohne-host", *_FILE_TARGETS]
    sitemap.write_text(sitemap_xml(*urls), encoding="utf-8")
    app = make_app(monkeypatch, sitemap_url=str(sitemap), respect_robots=False)

    async def drive() -> None:
        async with app.run_test() as pilot:
            await settle(app, pilot)

    asyncio.run(drive())
    assert app._urls == ["https://example.com/a"]


@pytest.mark.parametrize("message", [_CLICK, _SPACED, f"https://x.de/{_CLICK}", "[/[x]", f"%1B]52;c;QUJD{_ESC}\x9b2J"])
@pytest.mark.parametrize("dialog", ["", "detail", "top", "diet", "summary"])
def test_console_text_triggers_nothing(monkeypatch: Any, message: str, dialog: str) -> None:
    from console_error_scanner.screens.diet_advisor import DietAdvisorScreen
    from console_error_scanner.screens.error_detail import ErrorDetailScreen
    from console_error_scanner.screens.top_errors import TopErrorsScreen

    app = make_app(monkeypatch)
    page = _page(url=f"https://example.com/{message}", message=message, source=f"https://x.de/{message}")

    async def drive() -> str:
        async with app.run_test(size=(200, 60)) as pilot:
            app._results = [page]
            app.query_one("#results-table").load_results([page])  # type: ignore[attr-defined]
            app.query_one("#stats-panel").show_result(page)  # type: ignore[attr-defined]
            if dialog == "summary":
                app._open_summary()
            elif dialog:
                screens = {
                    "detail": ErrorDetailScreen(page),
                    "top": TopErrorsScreen([page]),
                    "diet": DietAdvisorScreen(page),
                }
                app.push_screen(screens[dialog])
            for _ in range(4):
                await pilot.pause()
            assert type(app.screen).__name__ != "ErrorScreen", "der Fremdtext hat eine Ausnahme ausgeloest"
            return _assert_harmless(app)

    assert "example.com" in asyncio.run(drive()) or dialog in ("summary", "diet")


@pytest.mark.parametrize("message", [_CLICK, f"https://x.de/{_CLICK}", f"a{_ESC}b"])
def test_console_text_in_the_log_triggers_nothing(monkeypatch: Any, tmp_path: Path, message: str) -> None:
    """Voller Weg: Konsolenmeldung einer Seite bis in das Log."""
    use_fake_browser(monkeypatch, FakeBrowser(console=[(message, "https://x.de/app.js")]))
    sitemap = tmp_path / "s.xml"
    sitemap.write_text(sitemap_xml("https://example.com/a"), encoding="utf-8")
    app = make_app(monkeypatch, sitemap_url=str(sitemap), respect_robots=False)

    async def drive() -> None:
        async with app.run_test(size=(200, 60)) as pilot:
            await settle(app, pilot)
            app.action_start_scan()
            await settle(app, pilot)
            app.pop_screen()  # Zusammenfassung
            await pilot.pause()
            log = app.query_one("#scan-log")
            segments = [segment for strip in log.lines for segment in strip]  # type: ignore[attr-defined]
            assert any("[Console error]" in line for line in log._lines)  # type: ignore[attr-defined]
            assert not any("\x1b" in segment.text for segment in segments)
            clicks = {str(s.style.meta["@click"]) for s in segments if s.style and "@click" in s.style.meta}
            assert not {c for c in clicks if "open_link" not in c}, clicks
            _assert_harmless(app)

    asyncio.run(drive())


@pytest.mark.parametrize("message", [_CLICK, _SPACED, f"https://x.de/{_CLICK}\n[/[x]", _ESC])
def test_sitemap_error_dialog_triggers_nothing(monkeypatch: Any, message: str) -> None:
    from console_error_scanner.app import _SitemapErrorScreen

    app = make_app(monkeypatch)

    async def drive() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(_SitemapErrorScreen(message))
            await pilot.pause()
            await pilot.pause()
            assert isinstance(app.screen, _SitemapErrorScreen)
            _assert_harmless(app)

    asyncio.run(drive())


def test_masking_survives_random_text(monkeypatch: Any) -> None:
    """Maskieren und Verlinken aendern den Text nicht und erzeugen nur eigene Links."""
    from console_error_scanner.text_safety import markup_safe

    app = make_app(monkeypatch)
    rng = random.Random(4711)
    tokens = ["[", "]", "[/", "\\", "@click=app.quit", "https://x.de/", "red", " ", "/", "#", "(1)", '"', "bold", "="]
    for _ in range(5000):
        raw = "".join(rng.choices(tokens, k=rng.randint(1, 9)))
        text = Text.from_markup(f"[green]{app.linkify_urls(markup_safe(raw))}[/green]", emoji=False)
        for span in text.spans:
            meta = getattr(span.style, "meta", {})
            assert not meta or "open_link" in str(meta), raw
        # Nur vor nicht geschlossenen Tags darf ein Backslash stehen bleiben
        assert text.plain.replace("\\", "") == raw.replace("\\", ""), raw


def test_html_report_escapes_foreign_text(tmp_path: Path) -> None:
    pages = [
        _page(message="<img src=x>", source="<svg/onload=alert(1)>"),
        _page(url="javascript:alert(1)"),
    ]
    path = tmp_path / "r.html"
    Reporter.save_html(pages, ScanSummary.from_results("https://example.com/<b>", pages), str(path))
    html = path.read_text(encoding="utf-8")
    assert "<svg" not in html
    assert "<img" not in html
    assert "<b>" not in html
    assert "href='javascript:" not in html
    assert "href='https://example.com/a'" in html


def test_jira_tables_neutralise_foreign_markup() -> None:
    page = _page(url="https://example.com/a|b]", message="[Klick|https://x.de] !https://x.de/i.png!\n|neu|{html}\\")
    wiki = Reporter.generate_jira_table([page], fmt="wiki").splitlines()
    assert len(wiki) == 2, "ein Zeilenumbruch in der Meldung darf keine Zeile erzeugen"
    assert "[https://example.com/a%7Cb%5D]" in wiki[1]
    assert r"\[Klick\|https://x.de\] \!https://x.de/i.png\!" in wiki[1]
    assert r"\{html\}&#92;" in wiki[1]

    markdown = Reporter.generate_jira_table([_page(message="[Klick](https://x.de) <img src=x>")]).splitlines()
    assert r"\[Klick\](https://x.de) \<img src=x\>" in markdown[2]
