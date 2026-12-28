"""Begrenztes Laden von Sitemap und robots.txt."""

from __future__ import annotations

import asyncio

import httpx

from ..i18n import t

# Obergrenze des Sitemap-Protokolls fuer eine entpackte Datei
MAX_SITEMAP_BYTES = 50 * 1024 * 1024
# So viel muss ein Crawler laut RFC 9309 mindestens auswerten
MAX_ROBOTS_BYTES = 500 * 1024
MAX_FETCH_SECONDS = 120
_MAX_REDIRECTS = 20


class FetchLimitError(Exception):
    """Antwort ist zu gross, zu langsam oder unzulaessig gepackt."""


async def fetch_limited(
    client: httpx.AsyncClient,
    url: str,
    max_bytes: int,
    *,
    truncate: bool = False,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Laedt eine Adresse per GET und bricht an der Groessengrenze ab.

    Weiterleitungen folgt die Funktion selbst: httpx liest deren Inhalt sonst
    ungebremst ein.

    Args:
        client: Der zu verwendende Client.
        url: Die Adresse.
        max_bytes: Grenze fuer den entpackten Inhalt.
        truncate: True kuerzt an der Grenze, statt einen Fehler zu werfen.
        headers: Zusaetzliche Request-Header.

    Returns:
        Fertig gelesene Antwort mit Status, Content-Type und Inhalt.

    Raises:
        FetchLimitError: Wenn eine Grenze verletzt wird.
    """
    try:
        async with asyncio.timeout(MAX_FETCH_SECONDS):
            request = client.build_request("GET", url, headers={"Accept-Encoding": "gzip, deflate", **(headers or {})})
            for _ in range(_MAX_REDIRECTS + 1):
                response = await client.send(request, stream=True, follow_redirects=False)
                try:
                    if response.next_request is None:
                        body = await _read_body(response, max_bytes, truncate)
                        content_type = response.headers.get("content-type")
                        return httpx.Response(
                            response.status_code,
                            headers={"content-type": content_type} if content_type else None,
                            content=body,
                            request=response.request,
                        )
                    request = response.next_request
                finally:
                    await response.aclose()
    except TimeoutError as e:
        raise FetchLimitError(t("sitemap.too_slow", seconds=MAX_FETCH_SECONDS)) from e
    raise httpx.TooManyRedirects("Too many redirects", request=request)


async def _read_body(response: httpx.Response, max_bytes: int, truncate: bool) -> bytes:
    """Liest den entpackten Inhalt stueckweise bis zur Grenze."""
    # Mehrfach gepackte Antworten koennten schon in einem Block explodieren.
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding not in ("", "identity", "gzip", "deflate"):
        raise FetchLimitError(t("sitemap.bad_encoding"))
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > max_bytes:
            if truncate:
                return bytes(body[:max_bytes])
            raise FetchLimitError(t("sitemap.too_large", limit=max_bytes // (1024 * 1024)))
    return bytes(body)
