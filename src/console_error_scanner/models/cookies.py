"""Bindet Auth-Cookies an den Host, den der Anwender als Ziel eingegeben hat.

Sitemap, robots.txt und Weiterleitungen koennen auf fremde Hosts zeigen. Die
duerfen die Cookies der geschuetzten Umgebung nie sehen.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from ..text_safety import is_web_url


def cookie_host(target: str) -> str:
    """Hostname der Ziel-URL, leer bei lokaler Datei oder ungueltiger URL."""
    return (urlparse(target).hostname or "") if is_web_url(target) else ""


def client_cookie_options(cookies: list[dict[str, str]] | None, target: str) -> dict[str, Any]:
    """Liefert die Cookie-Argumente fuer ``httpx.AsyncClient``.

    Args:
        cookies: Liste von ``{"name": ..., "value": ...}``.
        target: Vom Anwender eingegebene Ziel-URL.

    Returns:
        Argumente fuer den Client, leer ohne Cookies oder ohne Zielhost.
    """
    host = cookie_host(target)
    if not cookies or not host:
        return {}

    # http.cookiejar haengt Hosts ohne Punkt intern ".local" an und schickt
    # ein Cookie fuer "localhost" sonst nirgendwohin.
    domain = host if "." in host or ":" in host else f"{host}.local"
    jar = httpx.Cookies()
    for cookie in cookies:
        jar.set(cookie["name"], cookie["value"], domain=domain, path="/")
    if target.lower().startswith("https:"):
        for entry in jar.jar:
            entry.secure = True
    names = {cookie["name"] for cookie in cookies}

    async def only_target_host(request: httpx.Request) -> None:
        # cookiejar vergleicht per Endung und bedient damit auch Subdomains.
        header = request.headers.get("cookie")
        if header is None or request.url.host == host:
            return
        kept = [part for part in header.split("; ") if part.partition("=")[0] not in names]
        del request.headers["cookie"]
        if kept:
            request.headers["cookie"] = "; ".join(kept)

    return {"cookies": jar, "event_hooks": {"request": [only_target_host]}}


def browser_cookies(cookies: list[dict[str, str]], target: str, url: str) -> list[dict[str, Any]]:
    """Liefert die Cookies fuer ``BrowserContext.add_cookies``.

    Args:
        cookies: Liste von ``{"name": ..., "value": ...}``.
        target: Vom Anwender eingegebene Ziel-URL.
        url: Die zu ladende Seite.

    Returns:
        Playwright-Cookies, leer wenn die Seite auf einem anderen Host liegt.
    """
    host = cookie_host(target)
    if not host or cookie_host(url) != host:
        return []
    return [
        {
            "name": cookie["name"],
            "value": cookie["value"],
            "domain": host,
            "path": "/",
            "secure": target.lower().startswith("https:"),
        }
        for cookie in cookies
    ]
