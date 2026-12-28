"""Schutz vor Fremdtext: Konsolenmeldungen, URLs und Serverantworten.

Alles, was von einer gescannten Website stammt, wird hier entschaerft, bevor es
in die Oberflaeche, in einen Report oder an einen Link geht.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from rich.text import Text

# C0, DEL und C1 entfallen, nur der Zeilenumbruch bleibt. Ein rohes ESC wuerde
# das Terminal sonst als Steuerbefehl ausfuehren.
_CONTROL_CHARS: dict[int, str | None] = dict.fromkeys([*range(0x20), *range(0x7F, 0xA0)])
del _CONTROL_CHARS[0x0A]
_CONTROL_CHARS[0x09] = " "

# Wie rich.markup.escape, erfasst aber auch ein am Textende noch offenes Tag:
# es wuerde sonst durch eine Klammer im nachfolgenden Text geschlossen.
_TAG_START = re.compile(r"(\\*)(\[[a-z#/@][^\[]*?(?:\]|\Z))")


def clean_text(value: object) -> str:
    """Entfernt Steuerzeichen aus Fremdtext (Zeilenumbrueche bleiben)."""
    return str(value).translate(_CONTROL_CHARS)


def markup_safe(value: object) -> str:
    """Macht Fremdtext einzeilig und fuer eine Rich-Markup-Zeile unwirksam.

    Nur fuer Rich-Markup (Log, ``Text.from_markup``). Textuals eigener Parser
    kennt andere Tags, dort gehoert Fremdtext in ein ``Text``-Objekt.

    Args:
        value: Fremdwert, noch nicht maskiert.

    Returns:
        Maskierter Text zum Einsetzen in einen Markup-String.
    """
    text = clean_text(value).replace("\n", " ")
    text = _TAG_START.sub(lambda m: f"{m[1]}{m[1]}\\{m[2]}", text)
    # Ein einzelner Backslash am Ende wuerde das folgende Tag maskieren.
    trailing = len(text) - len(text.rstrip("\\"))
    return f"{text}\\" if trailing % 2 else text


def is_web_url(url: str) -> bool:
    """True nur fuer eine absolute http(s)-URL mit Hostnamen."""
    if clean_text(url) != url:
        return False
    try:
        parsed = urlparse(url)
        # .port wirft bei einem ungueltigen Port, daher hier mit abfragen
        return parsed.scheme in ("http", "https") and bool(parsed.hostname) and parsed.port != 0
    except ValueError:
        return False


def link_text(app: Any, label: str, target: str, style: str = "") -> Text:
    """Baut einen Hover-klickbaren Link aus unmaskiertem Fremdtext.

    Args:
        app: Die laufende App, liefert ``link_markup``.
        label: Sichtbarer Text, noch nicht maskiert.
        target: Klickziel. Alles ausser http(s) bleibt unverlinkt.
        style: Stil fuer den Fall, dass kein Link entsteht.

    Returns:
        ``Text`` mit ``@click``-Meta oder reiner Text.
    """
    link_fn = getattr(app, "link_markup", None)
    if callable(link_fn) and is_web_url(target):
        return Text.from_markup(link_fn(markup_safe(label), target), emoji=False)
    return Text(clean_text(label), style=style)
