"""Grenzen gegen uebergrosse Antworten, teure Muster und zu viele Meldungen."""

from __future__ import annotations

import asyncio
import gzip
import os
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers import FakeBrowser

from console_error_scanner.models import fetch as fetch_module
from console_error_scanner.models.fetch import FetchLimitError, fetch_limited
from console_error_scanner.models.robots import RobotsChecker
from console_error_scanner.models.scan_result import ScanResult
from console_error_scanner.services.scanner import Scanner


def test_robots_pattern_with_many_stars_is_fast() -> None:
    checker = RobotsChecker()
    checker._parse(f"User-agent: *\nDisallow: /{'*a' * 5}*b\n")
    start = time.monotonic()
    assert checker.is_allowed(f"https://example.com/{'a' * 150}") is True
    assert time.monotonic() - start < 0.5


@pytest.mark.parametrize(
    ("pattern", "path", "blocked"),
    [
        ("/a$", "/a", True),
        ("/a$", "/ab", False),
        ("/*ab$", "/ab-ab", True),
        ("/ab*ab$", "/ab", False),
        ("*/print", "/x/print/y", True),
        ("/a**b", "/a-b", True),
        ("/*$", "/egal", True),
        ("/a.c", "/abc", False),
    ],
)
def test_robots_pattern_semantics(pattern: str, path: str, blocked: bool) -> None:
    checker = RobotsChecker()
    checker._parse(f"User-agent: *\nDisallow: {pattern}\n")
    assert checker.is_allowed(f"https://example.com{path}") is not blocked


def _fetch(handler: Any, limit: int, truncate: bool = False) -> httpx.Response:
    async def drive() -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            return await fetch_limited(client, "https://example.com/s.xml", limit, truncate=truncate)

    return asyncio.run(drive())


class _Stream(httpx.AsyncByteStream):
    """Liefert Bloecke und zaehlt, wie viele abgeholt wurden."""

    def __init__(self, block: bytes, count: int) -> None:
        self.block, self.count, self.read = block, count, 0

    async def __aiter__(self) -> Any:
        for _ in range(self.count):
            self.read += 1
            yield self.block


def test_large_answer_is_aborted_while_reading() -> None:
    stream = _Stream(b"x" * 1000, 1000)
    with pytest.raises(FetchLimitError):
        _fetch(lambda request: httpx.Response(200, stream=stream), 5000)
    assert stream.read < 10


def test_compressed_answer_counts_unpacked() -> None:
    packed = gzip.compress(b"x" * 1_000_000)
    with pytest.raises(FetchLimitError):
        _fetch(lambda r: httpx.Response(200, headers={"content-encoding": "gzip"}, stream=_Stream(packed, 1)), 5000)
    twice = {"content-encoding": "gzip, gzip"}
    with pytest.raises(FetchLimitError):
        _fetch(lambda r: httpx.Response(200, headers=twice, stream=_Stream(gzip.compress(packed), 1)), 5_000_000)


def test_redirect_body_is_not_read() -> None:
    stream = _Stream(b"x" * 1000, 1000)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/s.xml":
            return httpx.Response(302, headers={"location": "/neu.xml"}, stream=stream)
        return httpx.Response(200, text="ziel")

    assert _fetch(handler, 5000).text == "ziel"
    assert stream.read == 0


def test_slow_answer_is_aborted(monkeypatch: Any) -> None:
    monkeypatch.setattr(fetch_module, "MAX_FETCH_SECONDS", 0.05)

    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    with pytest.raises(FetchLimitError):
        _fetch(handler, 5000)


def test_messages_per_page_are_capped(monkeypatch: Any) -> None:
    monkeypatch.setattr(Scanner, "MAX_MESSAGES_PER_PAGE", 20, raising=False)
    monkeypatch.setattr(Scanner, "MAX_RETRIES", 1)
    scanner = Scanner()
    messages = [(f"Meldung {i} {'x' * 10_000}", "") for i in range(100)]
    scanner._browser = FakeBrowser(console=messages)  # type: ignore[assignment]
    result = ScanResult(url="https://example.com/")
    lines: list[str] = []
    asyncio.run(scanner._scan_single_page(result, lines.append))
    assert len(result.errors) == 20
    assert max(len(e.message) for e in result.errors) <= Scanner.MAX_TEXT_LENGTH
    assert len(lines) < 30


def test_scanner_does_not_open_local_targets(monkeypatch: Any) -> None:
    monkeypatch.setattr(Scanner, "MAX_RETRIES", 1)
    scanner = Scanner()
    browser = FakeBrowser()
    scanner._browser = browser  # type: ignore[assignment]
    asyncio.run(scanner._scan_single_page(ScanResult(url="file://host/share/x"), lambda _: None))
    assert browser.visits == []


def test_browser_starts_with_sandbox(monkeypatch: Any) -> None:
    from types import SimpleNamespace

    from console_error_scanner.services import scanner as scanner_module

    monkeypatch.setattr(scanner_module, "sandbox_enabled", lambda: True, raising=False)
    options: dict[str, Any] = {}

    async def launch(**kwargs: Any) -> object:
        options.update(kwargs)
        return object()

    scanner = Scanner()
    scanner._playwright = SimpleNamespace(chromium=SimpleNamespace(launch=launch))  # type: ignore[assignment]
    asyncio.run(scanner._launch_browser())
    assert options["chromium_sandbox"] is True
    assert "--no-sandbox" not in options["args"]


@pytest.mark.skipif(os.name != "posix", reason="Dateirechte gibt es so nur unter POSIX")
def test_private_file_mode(tmp_path: Path) -> None:
    from console_error_scanner.models.settings import write_private_text

    path = tmp_path / "settings.json"
    path.write_text("alt", encoding="utf-8")
    path.chmod(0o644)
    write_private_text(path, "neu")
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.read_text(encoding="utf-8") == "neu"
