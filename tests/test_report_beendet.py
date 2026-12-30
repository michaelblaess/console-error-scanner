"""``--output-json`` speichert den Report und beendet das Programm."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from helpers import LocalServer
from test_report_duration import _isolate

from console_error_scanner.app import ConsoleErrorScannerApp
from console_error_scanner.services.scanner import Scanner


@pytest.mark.parametrize("with_report", [True, False])
def test_ends_only_after_requested_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_report: bool) -> None:
    _isolate(tmp_path, monkeypatch)
    report = tmp_path / "report.json"

    async def no_scan(self: Scanner, results: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(Scanner, "scan_urls", no_scan)
    server = LocalServer()
    server.add_sitemap("/sitemap.xml", f"{server.url}/a")

    async def drive() -> bool:
        app = ConsoleErrorScannerApp(
            sitemap_url=f"{server.url}/sitemap.xml", output_json=str(report) if with_report else ""
        )
        async with app.run_test(size=(200, 45)) as pilot:
            for _ in range(50):
                if app._results:
                    break
                await pilot.pause(0.1)
            assert app._results, "Sitemap wurde nicht geladen"
            if not with_report:
                app.action_start_scan()
            for _ in range(20):
                if app._exit:
                    break
                await pilot.pause(0.1)
            return app._exit

    try:
        ended = asyncio.run(drive())
    finally:
        server.close()
    assert ended is with_report
    assert report.exists() is with_report
