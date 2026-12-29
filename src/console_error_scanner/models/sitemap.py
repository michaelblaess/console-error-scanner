"""Sitemap-Parser - Laedt und parst XML-Sitemaps mit Auto-Discovery."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import httpx

from ..i18n import t
from ..text_safety import is_web_url, markup_safe
from .cookies import client_cookie_options
from .fetch import MAX_ROBOTS_BYTES, MAX_SITEMAP_BYTES, FetchLimitError, fetch_limited
from .tls import certificate_message, httpx_verify, is_certificate_error

# Standard-Namespace fuer Sitemaps
SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"

# Typische Sitemap-Pfade fuer Auto-Discovery (in Prioritaetsreihenfolge)
_COMMON_SITEMAP_PATHS = [
    "/sitemap.xml",
    "/sitemap_index.xml",
    "/sitemap/sitemap.xml",
    "/sitemapindex.xml",
    "/sitemap/index.xml",
]


def is_sitemap_url(url: str) -> bool:
    """Prueft ob eine URL direkt auf eine Sitemap zeigt.

    Args:
        url: Die zu pruefende URL.

    Returns:
        True wenn die URL auf .xml endet (= direkte Sitemap-URL).
    """
    path = urlparse(url).path.lower()
    return path.endswith(".xml")


def is_local_file(path: str) -> bool:
    """Prueft ob der Pfad auf eine lokale Datei zeigt.

    Args:
        path: Der zu pruefende Pfad oder URL.

    Returns:
        True wenn es ein existierender lokaler Dateipfad ist.
    """
    if path.lower().startswith(("http://", "https://")):
        return False
    return Path(path).is_file()


class SitemapParser:
    """Laedt eine Sitemap per HTTP und extrahiert URLs."""

    def __init__(
        self,
        sitemap_url: str,
        url_filter: str = "",
        cookies: list[dict[str, str]] | None = None,
        proxy: str = "",
        cookie_target: str = "",
        verify_tls: bool = True,
    ) -> None:
        self.sitemap_url = sitemap_url
        self.url_filter = url_filter
        self.cookies = cookies or []
        self.proxy = proxy.strip()
        # Vom Anwender eingegebene URL - nur deren Host bekommt die Cookies.
        self.cookie_target = cookie_target
        self.verify_tls = verify_tls
        # Anzahl der beim Parsen verworfenen Eintraege (kein http(s)).
        self.rejected_count = 0

    async def parse(self) -> list[str]:
        """Laedt die Sitemap und gibt die enthaltenen URLs zurueck.

        Returns:
            Liste der URLs aus der Sitemap.

        Raises:
            SitemapError: Wenn die Sitemap nicht geladen oder geparst werden kann.
        """
        xml_content = await self._fetch_sitemap()
        entries = self._parse_xml(xml_content)
        urls = [u for u in entries if is_web_url(u)]
        self.rejected_count = len(entries) - len(urls)

        if self.url_filter:
            filter_lower = self.url_filter.lower()
            urls = [u for u in urls if filter_lower in u.lower()]

        return urls

    async def _fetch_sitemap(self) -> str:
        """Laedt die Sitemap per HTTP oder aus lokaler Datei.

        Returns:
            XML-Inhalt der Sitemap als String.

        Raises:
            SitemapError: Wenn die Sitemap nicht geladen werden kann.
        """
        # Lokale Datei direkt lesen
        if is_local_file(self.sitemap_url):
            return self._read_local_file(self.sitemap_url)

        max_retries = 3
        last_error = None

        for attempt in range(max_retries):
            try:
                async with httpx.AsyncClient(
                    timeout=30.0,
                    follow_redirects=True,
                    verify=httpx_verify(self.verify_tls),
                    proxy=self.proxy or None,
                    **client_cookie_options(self.cookies, self.cookie_target),
                ) as client:
                    response = await fetch_limited(client, self.sitemap_url, MAX_SITEMAP_BYTES)
                    response.raise_for_status()
                    return response.text
            except FetchLimitError as e:
                raise SitemapError(str(e)) from e
            except Exception as e:
                if is_certificate_error(e):
                    raise SitemapError(certificate_message(self.sitemap_url, e)) from e
                last_error = e
                if attempt < max_retries - 1:
                    import asyncio

                    wait_time = 5 * (2**attempt)
                    await asyncio.sleep(wait_time)

        raise SitemapError(t("sitemap.fetch_failed", retries=max_retries, error=last_error))

    @staticmethod
    def _read_local_file(file_path: str) -> str:
        """Liest eine lokale Sitemap-XML-Datei.

        Args:
            file_path: Pfad zur lokalen XML-Datei.

        Returns:
            Datei-Inhalt als String.

        Raises:
            SitemapError: Wenn die Datei nicht gelesen werden kann.
        """
        try:
            return Path(file_path).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            try:
                return Path(file_path).read_text(encoding="latin-1")
            except Exception as e:
                raise SitemapError(t("sitemap.file_read_error", path=file_path, error=e)) from e
        except Exception as e:
            raise SitemapError(t("sitemap.file_read_error", path=file_path, error=e)) from e

    def _parse_xml(self, xml_content: str) -> list[str]:
        """Parst den XML-Inhalt und extrahiert URLs.

        Args:
            xml_content: XML-String der Sitemap.

        Returns:
            Liste der gefundenen URLs.

        Raises:
            SitemapError: Wenn das XML nicht geparst werden kann.
        """
        try:
            root = ET.fromstring(xml_content)
        except ET.ParseError as e:
            raise SitemapError(t("sitemap.xml_parse_error", error=e)) from e

        urls: list[str] = []

        # Sitemapindex: enthaelt <sitemap><loc>...</loc></sitemap>
        sitemap_entries = root.findall(f"{{{SITEMAP_NS}}}sitemap/{{{SITEMAP_NS}}}loc")
        if sitemap_entries:
            # Sitemapindex gefunden - wir geben die Sub-Sitemap-URLs zurueck
            # In einer spaeteren Version koennten wir diese rekursiv laden
            for entry in sitemap_entries:
                if entry.text:
                    urls.append(entry.text.strip())
            return urls

        # Normale Sitemap: enthaelt <url><loc>...</loc></url>
        url_entries = root.findall(f"{{{SITEMAP_NS}}}url/{{{SITEMAP_NS}}}loc")
        for entry in url_entries:
            if entry.text:
                urls.append(_sanitize_url(entry.text.strip()))

        # Fallback ohne Namespace (manche Sitemaps haben keinen)
        if not urls:
            url_entries = root.findall("url/loc")
            for entry in url_entries:
                if entry.text:
                    urls.append(_sanitize_url(entry.text.strip()))

            sitemap_entries = root.findall("sitemap/loc")
            for entry in sitemap_entries:
                if entry.text:
                    urls.append(_sanitize_url(entry.text.strip()))

        return urls


async def discover_sitemap(
    base_url: str,
    cookies: list[dict[str, str]] | None = None,
    log: callable = None,
    proxy: str = "",
    cookie_target: str = "",
    verify_tls: bool = True,
) -> str:
    """Findet die Sitemap-URL fuer eine Domain automatisch.

    Strategie:
    1. robots.txt laden und nach "Sitemap:"-Eintraegen suchen
    2. Typische Pfade durchprobieren (/sitemap.xml, /sitemap/sitemap.xml, ...)
    3. Erste funktionierende URL zurueckgeben

    Args:
        base_url: Basis-URL der Website (z.B. https://www.example.com).
        cookies: Optionale Cookies fuer authentifizierte Zugriffe.
        log: Optionale Log-Funktion fuer Statusmeldungen.
        proxy: Optionale Proxy-URL.
        cookie_target: Vom Anwender eingegebene URL - nur deren Host bekommt die Cookies.
        verify_tls: False nimmt jedes Zertifikat an.

    Returns:
        Die gefundene Sitemap-URL.

    Raises:
        SitemapError: Wenn keine Sitemap gefunden wird.
    """
    if log is None:

        def log(msg):
            return None

    # Basis-URL normalisieren (Trailing Slash entfernen)
    parsed = urlparse(base_url)
    origin = urlunparse((parsed.scheme, parsed.netloc, "", "", "", ""))

    async with httpx.AsyncClient(
        timeout=15.0,
        follow_redirects=True,
        verify=httpx_verify(verify_tls),
        proxy=(proxy or "").strip() or None,
        **client_cookie_options(cookies, cookie_target),
    ) as client:
        # Phase 1: robots.txt nach Sitemap-Eintraegen durchsuchen
        robots_url = f"{origin}/robots.txt"
        log(f"    {t('sitemap.discovery_robots_search', url=markup_safe(robots_url))}")
        try:
            response = await fetch_limited(client, robots_url, MAX_ROBOTS_BYTES, truncate=True)
            if response.status_code == 200:
                entries = _parse_robots_sitemaps(response.text)
                sitemap_urls = [u for u in entries if is_web_url(u)]
                if len(sitemap_urls) < len(entries):
                    log(f"    {t('log.urls_rejected', count=len(entries) - len(sitemap_urls))}")
                for sitemap_url in sitemap_urls:
                    log(f"    {t('sitemap.discovery_robots_entry', url=markup_safe(sitemap_url))}")
                    try:
                        found = await _is_valid_sitemap(client, sitemap_url)
                    except SitemapError as e:
                        # Fremder Host moeglich, daher mit den Standardpfaden weiter
                        log(f"    [yellow]{markup_safe(e)}[/yellow]")
                        continue
                    if found:
                        log(f"    [green]{t('sitemap.discovery_found', url=markup_safe(sitemap_url))}[/green]")
                        return sitemap_url
                    log(f"    {t('sitemap.discovery_unreachable', url=markup_safe(sitemap_url))}")
        except Exception as e:
            if is_certificate_error(e):
                raise SitemapError(certificate_message(robots_url, e)) from e
            log(f"    {t('sitemap.discovery_robots_unreachable')}")

        # Phase 2: Typische Pfade durchprobieren
        log(f"    {t('sitemap.discovery_trying_paths')}")
        for path in _COMMON_SITEMAP_PATHS:
            candidate = f"{origin}{path}"
            log(f"    {t('sitemap.discovery_testing', url=markup_safe(candidate))}")
            if await _is_valid_sitemap(client, candidate):
                log(f"    [green]{t('sitemap.discovery_found', url=markup_safe(candidate))}[/green]")
                return candidate

    raise SitemapError(
        t(
            "sitemap.discovery_not_found",
            url=base_url,
            count=len(_COMMON_SITEMAP_PATHS),
            example=f"{origin}/path/to/sitemap.xml",
        )
    )


def _parse_robots_sitemaps(robots_text: str) -> list[str]:
    """Extrahiert Sitemap-URLs aus robots.txt.

    Args:
        robots_text: Inhalt der robots.txt.

    Returns:
        Liste der gefundenen Sitemap-URLs.
    """
    urls: list[str] = []
    for line in robots_text.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("sitemap:"):
            url = stripped[len("sitemap:") :].strip()
            if url:
                urls.append(url)
    return urls


async def _is_valid_sitemap(client: httpx.AsyncClient, url: str) -> bool:
    """Prueft ob eine URL eine gueltige Sitemap zurueckliefert.

    Args:
        client: httpx Client-Instanz.
        url: Die zu pruefende URL.

    Returns:
        True wenn die URL HTTP 200 liefert und XML-Inhalt enthaelt.

    Raises:
        SitemapError: Wenn das Zertifikat abgelehnt wird.
    """
    try:
        response = await client.head(url)
        if response.status_code == 200:
            # HEAD war erfolgreich - kurz pruefen ob XML-Content
            content_type = response.headers.get("content-type", "")
            if "xml" in content_type or "text" in content_type:
                return True
            # Manche Server liefern keinen korrekten Content-Type bei HEAD,
            # deshalb GET als Fallback mit wenig Daten
            response = await fetch_limited(client, url, 513, truncate=True, headers={"Range": "bytes=0-512"})
            if response.status_code in (200, 206):
                text = response.text[:512]
                return "<?xml" in text or "<urlset" in text or "<sitemapindex" in text
    except Exception as e:
        if is_certificate_error(e):
            raise SitemapError(certificate_message(url, e)) from e
    return False


def _sanitize_url(url: str) -> str:
    """Bereinigt eine URL fuer bessere Terminal-Kompatibilitaet.

    Kodiert Klammern als %28/%29, da Terminals diese beim Ctrl+Click
    nicht als Teil der URL erkennen.

    Args:
        url: Die zu bereinigende URL.

    Returns:
        Bereinigte URL.
    """
    return url.replace("(", "%28").replace(")", "%29")


class SitemapError(Exception):
    """Fehler beim Laden oder Parsen einer Sitemap."""

    pass
