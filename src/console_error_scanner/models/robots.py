"""robots.txt-Auswertung: prueft, ob eine Seite abgerufen werden darf.

Geprueft werden nur die SEITEN aus der Sitemap. Ressourcen, die eine Seite
nachlaedt (Bilder, Skripte), werden bewusst nicht geprueft: sie liegen oft auf
einer CDN-Domain mit eigener robots.txt, und wer die Seite ausliefern darf,
liefert ihre Ressourcen ohnehin mit aus.

Ausgewertet wird nur der `User-agent: *`-Block; der Scanner tritt nicht unter
einem eigenen Bot-Namen auf.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse

import httpx

from .cookies import client_cookie_options
from .fetch import MAX_ROBOTS_BYTES, fetch_limited
from .tls import certificate_message, httpx_verify, is_certificate_error


@dataclass(frozen=True)
class _PathPattern:
    """Pfadmuster, an den Sternen zerlegt.

    Bewusst keine Regex: viele Sterne fuehren dort zu Backtracking, und eine
    kleine robots.txt koennte die Anwendung einfrieren.
    """

    parts: tuple[str, ...]
    anchored_end: bool

    def matches(self, path: str) -> bool:
        """Prueft den Pfad ab seinem Anfang."""
        first, *rest = self.parts
        if not path.startswith(first):
            return False
        position = len(first)
        if not self.anchored_end:
            last = ""
        elif rest:
            last = rest.pop()
        else:
            return path == first
        for part in rest:
            found = path.find(part, position)
            if found < 0:
                return False
            position = found + len(part)
        return len(path) - len(last) >= position and path.endswith(last)


def _compile_pattern(pattern: str) -> _PathPattern:
    """Zerlegt ein robots-Pfadmuster.

    Der Standard (RFC 9309) kennt zwei Sonderzeichen: `*` fuer eine beliebige
    Zeichenfolge und `$` am Ende fuer "Pfad endet hier". Ohne diese Behandlung
    greifen reale Regeln wie `Disallow: /*CR-Dokumentation.pdf$` nie, weil kein
    Pfad buchstaeblich mit `/*CR-` beginnt.

    Args:
        pattern:
        Pfadmuster aus einer Disallow-/Allow-Zeile.

    Returns:
        Zerlegtes Muster, das am Pfadanfang ankert.
    """
    anchored_end = pattern.endswith("$")
    raw = pattern[:-1] if anchored_end else pattern
    return _PathPattern(tuple(raw.split("*")), anchored_end)


class RobotsChecker:
    """Laedt und parst die robots.txt einer Domain (Disallow/Allow)."""

    def __init__(self) -> None:
        # (Musterlaenge, kompiliertes Muster, erlaubt) - die Laenge entscheidet,
        # welche Regel bei mehreren Treffern gewinnt (spezifischste zuerst).
        self._rules: list[tuple[int, _PathPattern, bool]] = []
        self._loaded = False
        # Erklaerung, wenn robots.txt am Zertifikat scheiterte.
        self.tls_error = ""

    async def load(
        self,
        base_url: str,
        cookies: list[dict[str, str]] | None = None,
        proxy: str = "",
        client: httpx.AsyncClient | None = None,
        cookie_target: str = "",
        verify_tls: bool = True,
    ) -> None:
        """Laedt die robots.txt zur angegebenen URL.

        Nicht erreichbar oder kein 200 = keine Regeln = alles erlaubt. Das ist
        bewusst die freundliche Auslegung: ein fehlendes robots.txt ist keine
        Sperre.

        Args:
            base_url:
            Beliebige URL der Zieldomain; daraus wird /robots.txt abgeleitet.
            cookies:
            Optionale Cookies (z.B. fuer geschuetzte Testsysteme).
            proxy:
            Optionale Proxy-URL (Corporate-Proxy/Zscaler).
            client:
            Optionaler, bereits konfigurierter Client - sonst wird einer
            geoeffnet. Dient vor allem der Testbarkeit ohne Netzwerk.
            cookie_target:
            Vom Anwender eingegebene URL - nur deren Host bekommt die Cookies.
            verify_tls:
            False nimmt jedes Zertifikat an.
        """
        parsed = urlparse(base_url)
        robots_url = urlunparse((parsed.scheme, parsed.netloc, "/robots.txt", "", "", ""))

        try:
            if client is not None:
                await self._fetch(client, robots_url)
            else:
                async with httpx.AsyncClient(
                    timeout=10.0,
                    follow_redirects=True,
                    verify=httpx_verify(verify_tls),
                    proxy=proxy.strip() or None,
                    **client_cookie_options(cookies, cookie_target),
                ) as own_client:
                    await self._fetch(own_client, robots_url)
        except Exception as e:  # noqa: BLE001 - robots.txt ist optional
            if is_certificate_error(e):
                self.tls_error = certificate_message(robots_url, e)
        self._loaded = True

    async def _fetch(self, client: httpx.AsyncClient, robots_url: str) -> None:
        """Holt die robots.txt und wertet sie bei Status 200 aus."""
        response = await fetch_limited(client, robots_url, MAX_ROBOTS_BYTES, truncate=True)
        if response.status_code != 200:
            return
        text = response.text
        if len(response.content) >= MAX_ROBOTS_BYTES:
            # Die letzte Zeile ist abgeschnitten und wuerde zu viel sperren.
            text = text.rpartition("\n")[0]
        self._parse(text)

    def _parse(self, text: str) -> None:
        """Parst Disallow/Allow aus dem `User-agent: *`-Block."""
        in_wildcard_block = False

        for raw_line in text.splitlines():
            line = raw_line.strip()
            if "#" in line:
                line = line[: line.index("#")].strip()
            if not line:
                continue

            lower = line.lower()
            if lower.startswith("user-agent:"):
                in_wildcard_block = line[len("user-agent:") :].strip() == "*"
                continue
            if not in_wildcard_block:
                continue

            if lower.startswith("disallow:"):
                path = line[len("disallow:") :].strip()
                if path:  # "Disallow:" ohne Pfad heisst: alles erlaubt
                    self._rules.append((len(path), _compile_pattern(path), False))
            elif lower.startswith("allow:"):
                path = line[len("allow:") :].strip()
                if path:
                    self._rules.append((len(path), _compile_pattern(path), True))

    def is_allowed(self, url: str) -> bool:
        """Prueft, ob die URL abgerufen werden darf.

        Bei mehreren passenden Regeln gewinnt die laengste (spezifischste); bei
        gleicher Laenge gewinnt Allow - so schreibt es RFC 9309 vor.
        """
        if not self._rules:
            return True

        parsed = urlparse(url)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        best_length = -1
        allowed = True
        for length, pattern, rule_allows in self._rules:
            if not pattern.matches(path):
                continue
            if length > best_length or (length == best_length and rule_allows):
                best_length = length
                allowed = rule_allows
        return allowed

    @property
    def is_loaded(self) -> bool:
        """Gibt zurueck, ob ein Ladeversuch stattgefunden hat."""
        return self._loaded
