"""Persistierte Einstellungen fuer Console Error Scanner.

Speichert und laedt Benutzereinstellungen aus
~/.console-error-scanner/settings.json.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from ..i18n import detect_language

logger = logging.getLogger(__name__)


# textual-themes 0.5 hat 25 Themes umbenannt (trademark-safety pass).
# Settings-Files aelterer Versionen koennen alte Slugs gespeichert haben -
# die werden beim Laden transparent gemappt.
_LEGACY_THEME_MAP: dict[str, str] = {
    "c64": "brotkasten",
    "amiga": "boing",
    "atari-st": "gemstone",
    "ibm-terminal": "classic-terminal",
    "nextstep": "next",
    "beos": "bebox",
    "ubuntu": "bunty",
    "macos": "cupertino",
    "windows-xp": "luna",
    "msdos": "commandr",
    "solaris-cde": "motif",
    "os2-warp": "warp",
    "opensuse": "geeko",
    "linux-mint": "minty",
    "red-hat": "crimson",
    "raspberry-pi": "razzy",
    "freebsd": "beastie",
    "tudor": "fifty-eight",
    "goldfinger": "goldfinder",
    "hulk": "hulkula",
    "batman": "flughund",
    "gameboy": "brick",
    "pan-am": "clipper",
    "miami-vice": "miami",
    "martini-racing": "racing",
    "superman": "metropolis",
    "spiderman": "spiderized",
    "gulf-racing": "textual-dark",
}


SETTINGS_DIR = Path.home() / ".console-error-scanner"
SETTINGS_FILE = SETTINGS_DIR / "settings.json"

# Absturzberichte landen neben den Einstellungen. Angehaengt, nicht ersetzt -
# so bleibt auch ein frueherer Absturz nachvollziehbar.
CRASH_LOG_NAME = "last-crash.txt"


def write_private_text(path: Path, text: str) -> None:
    """Schreibt eine Datei, die unter POSIX nur der Eigentuemer lesen darf.

    Args:
        path: Zieldatei, das Verzeichnis muss existieren.
        text: Inhalt (UTF-8).
    """
    if os.name == "posix":
        # Rechte VOR dem Schreiben setzen, auch bei einer Datei aus dem Bestand
        path.touch(mode=0o600)
        path.chmod(0o600)
    path.write_text(text, encoding="utf-8")


@dataclass
class Settings:
    """Persistierte Benutzereinstellungen.

    Attributes:
        theme:
            Name des Textual-Themes.
        language:
            UI-Sprache (de/en).
        accept_consent:
            Consent-Akzeptierung aktiv.
        trigger_lazy_load:
            Seite scrollen fuer Lazy-Loading.
        concurrency:
            Parallele Browser-Tabs.
        timeout:
            Timeout pro Seite in Sekunden.
        console_level:
            Console-Level (error/warn/all).
        user_agent:
            Custom User-Agent.
        cookies:
            Roh-Cookies-String "name=value; name2=value2".
        whitelist_path:
            Pfad zur whitelist.json (leer = keine Whitelist).
        size_warn_mb:
            Schwellwert in MB: ueberschreitet die Seitengroesse diesen Wert,
            wird die URL in der Liste rot hervorgehoben. 0 = aus.
        verify_tls:
            HTTPS-Zertifikate pruefen (httpx und Browser).
        score_error_weight:
            Gewicht der Fehlerquote im Site-Score (in Prozent, 0-100). Das
            Gewicht der Seitengroesse ist der Rest (100 - score_error_weight).
    """

    theme: str = "textual-dark"
    # Erststart: Sprache aus der Systemumgebung, danach aus der Datei.
    language: str = field(default_factory=lambda: detect_language())
    accept_consent: bool = True
    trigger_lazy_load: bool = True
    respect_robots: bool = True
    concurrency: int = 8
    # Aufrufe pro Minute; 0 = ungebremst. Voreingestellt gedrosselt, weil
    # jede Seite durch einen echten Browser laeuft und entsprechend wiegt.
    rate_limit_enabled: bool = True
    rate_per_minute: int = 60
    timeout: int = 60
    console_level: str = "warn"
    user_agent: str = ""
    cookies: str = ""
    whitelist_path: str = ""
    no_headless: bool = False
    show_preview: bool = False
    size_warn_mb: int = 10
    score_error_weight: int = 60
    proxy_url: str = ""
    verify_tls: bool = True
    # JIRA-Exportformat: "markdown" (Jira Cloud) oder "wiki" (Server/DC).
    jira_format: str = "markdown"

    SETTINGS_DIR = SETTINGS_DIR
    SETTINGS_FILE = SETTINGS_FILE

    def to_dict(self) -> dict:
        """Konvertiert die Einstellungen in ein Dictionary fuer JSON."""
        return {
            "theme": self.theme,
            "language": self.language,
            "accept_consent": self.accept_consent,
            "trigger_lazy_load": self.trigger_lazy_load,
            "respect_robots": self.respect_robots,
            "concurrency": self.concurrency,
            "rate_limit_enabled": self.rate_limit_enabled,
            "rate_per_minute": self.rate_per_minute,
            "timeout": self.timeout,
            "console_level": self.console_level,
            "user_agent": self.user_agent,
            "cookies": self.cookies,
            "whitelist_path": self.whitelist_path,
            "no_headless": self.no_headless,
            "show_preview": self.show_preview,
            "size_warn_mb": self.size_warn_mb,
            "score_error_weight": self.score_error_weight,
            "proxy_url": self.proxy_url,
            "verify_tls": self.verify_tls,
            "jira_format": self.jira_format,
        }

    @staticmethod
    def load() -> Settings:
        """Laedt die Einstellungen aus der JSON-Datei.

        Gibt Default-Einstellungen zurueck bei Fehler oder fehlender Datei.
        Migriert dabei alte Theme-Slugs aus textual-themes < 0.5 auf
        ihre aktuellen Namen und persistiert die Migration.
        """
        if not SETTINGS_FILE.is_file():
            return Settings()

        try:
            raw = SETTINGS_FILE.read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                return Settings()
            settings = Settings(
                theme=data.get("theme", "textual-dark"),
                language=data.get("language", detect_language()),
                accept_consent=data.get("accept_consent", True),
                trigger_lazy_load=data.get("trigger_lazy_load", True),
                respect_robots=data.get("respect_robots", True),
                concurrency=int(data.get("concurrency", 8)),
                rate_limit_enabled=bool(data.get("rate_limit_enabled", True)),
                rate_per_minute=int(data.get("rate_per_minute", 60)),
                timeout=int(data.get("timeout", 60)),
                console_level=str(data.get("console_level", "warn")),
                user_agent=str(data.get("user_agent", "")),
                cookies=str(data.get("cookies", "")),
                whitelist_path=str(data.get("whitelist_path", "")),
                no_headless=bool(data.get("no_headless", False)),
                show_preview=bool(data.get("show_preview", False)),
                size_warn_mb=int(data.get("size_warn_mb", 10)),
                score_error_weight=int(data.get("score_error_weight", 60)),
                proxy_url=str(data.get("proxy_url", "")),
                # Nur ein ausdrueckliches false schaltet ab, kein null oder ""
                verify_tls=data.get("verify_tls", True) is not False,
                jira_format=("wiki" if str(data.get("jira_format", "markdown")).lower() == "wiki" else "markdown"),
            )
        except Exception as exc:
            logger.warning("Settings konnten nicht geladen werden: %s", exc)
            return Settings()

        # Legacy-Theme-Slug migrieren
        if settings.theme in _LEGACY_THEME_MAP:
            settings.theme = _LEGACY_THEME_MAP[settings.theme]
            settings.save()

        return settings

    def save(self) -> None:
        """Speichert die Einstellungen in die JSON-Datei."""
        try:
            SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
            write_private_text(SETTINGS_FILE, json.dumps(self.to_dict(), indent=2, ensure_ascii=False))
        except Exception as exc:
            logger.warning("Settings konnten nicht gespeichert werden: %s", exc)


def parse_cookies(raw: str) -> list[dict[str, str]]:
    """Parst einen Cookie-String 'name=value; name2=value2' zu einer Liste.

    Args:
        raw: Cookie-String (Trenner: ';' oder ','; Whitespace tolerant).

    Returns:
        Liste von {"name": ..., "value": ...}-Dicts. Eintraege ohne '='
        werden uebersprungen.
    """
    if not raw or not raw.strip():
        return []
    parts: list[str] = []
    for chunk in raw.split(";"):
        parts.extend(p.strip() for p in chunk.split(",") if p.strip())
    cookies: list[dict[str, str]] = []
    for entry in parts:
        if "=" not in entry:
            continue
        name, value = entry.split("=", 1)
        name = name.strip()
        value = value.strip()
        if name:
            cookies.append({"name": name, "value": value})
    return cookies


def cookies_to_string(cookies: list[dict[str, str]]) -> str:
    """Wandelt eine Cookie-Liste zurueck in den persistierbaren String.

    Args:
        cookies: Liste von {"name": ..., "value": ...}-Dicts.

    Returns:
        String der Form 'name=value; name2=value2'.
    """
    return "; ".join(f"{c.get('name', '').strip()}={c.get('value', '').strip()}" for c in cookies if c.get("name"))
