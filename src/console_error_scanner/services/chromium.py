"""Gemeinsamer Browserstart fuer Scanner und Vorschau."""

from __future__ import annotations

import os
import sys

from playwright.async_api import Browser, Playwright

from ..i18n import t

LAUNCH_ARGS = ["--disable-gpu", "--disable-dev-shm-usage"]

# Installiertes Chrome zuerst, sonst das Chromium von Playwright (None).
BROWSER_CHANNELS: tuple[str | None, ...] = ("chrome", None)


class SandboxBlockedError(RuntimeError):
    """Das Betriebssystem verweigert Chromium die Sandbox."""


def sandbox_enabled() -> bool:
    """True, ausser unter Linux als root - dort startet Chromium nur ohne Sandbox."""
    if sys.platform == "linux":
        return os.geteuid() != 0
    return True


async def launch_browser(playwright: Playwright, headless: bool = True, proxy: str = "") -> Browser:
    """Startet den ersten verfuegbaren Browser.

    Args:
        playwright: Die laufende Playwright-Instanz.
        headless: False startet mit sichtbarem Fenster.
        proxy: Proxy-URL. Chromium liest sie nicht aus der Umgebung.

    Returns:
        Der gestartete Browser.

    Raises:
        SandboxBlockedError: Wenn die Sandbox gesperrt ist. Bewusst kein
            Rueckfall auf einen Start ohne Sandbox.
    """
    errors: list[Exception] = []
    for channel in BROWSER_CHANNELS:
        try:
            return await playwright.chromium.launch(
                channel=channel,
                headless=headless,
                args=LAUNCH_ARGS,
                chromium_sandbox=sandbox_enabled(),
                proxy={"server": proxy} if proxy else None,
            )
        except Exception as e:
            errors.append(e)

    for error in errors:
        if _is_sandbox_error(error):
            raise SandboxBlockedError(t("browser.sandbox_blocked")) from error
    raise errors[-1]


def _is_sandbox_error(error: Exception) -> bool:
    """Erkennt die Meldung von Chromium bzw. die Umschreibung durch Playwright."""
    text = str(error)
    return "No usable sandbox" in text or "Chromium sandboxing failed" in text
