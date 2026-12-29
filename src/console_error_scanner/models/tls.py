"""Zertifikatspruefung fuer httpx und Verstaendliches zu Zertifikatsfehlern."""

from __future__ import annotations

import contextlib
import re
import ssl
from functools import lru_cache

import truststore

from ..i18n import t
from .cookies import cookie_host


@lru_cache(maxsize=1)
def _system_context() -> ssl.SSLContext:
    """Prueft gegen den Zertifikatsspeicher des Betriebssystems.

    Dort liegen auch die Stammzertifikate von Firmenproxys (z.B. Zscaler), die
    das mitgelieferte certifi-Buendel nicht kennt.
    """
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def httpx_verify(verify_tls: bool) -> ssl.SSLContext | bool:
    """Liefert das ``verify``-Argument fuer ``httpx.AsyncClient``."""
    return _system_context() if verify_tls else False


def _verification_error(error: BaseException) -> ssl.SSLCertVerificationError | None:
    """Sucht die Ablehnung in der Ursachenkette, httpx verpackt sie mehrfach."""
    current: BaseException | None = error
    while current is not None:
        if isinstance(current, ssl.SSLCertVerificationError):
            return current
        current = current.__cause__ or current.__context__
    return None


def is_certificate_error(error: BaseException) -> bool:
    """True, wenn httpx oder Chromium das Zertifikat abgelehnt hat."""
    return "net::ERR_CERT_" in str(error) or _verification_error(error) is not None


def certificate_message(url: str, error: BaseException) -> str:
    """Erklaert einen Zertifikatsfehler und nennt die Auswege.

    Args:
        url: Die angefragte Adresse.
        error: Die Ausnahme von httpx oder Playwright.

    Returns:
        Uebersetzter, unmaskierter Text.
    """
    # Nach einer Weiterleitung stammt der Fehler von einem anderen Host.
    with contextlib.suppress(AttributeError, RuntimeError):
        url = str(error.request.url)  # type: ignore[attr-defined]
    chromium_code = re.search(r"net::ERR_CERT_\w+", str(error))
    # truststore legt den Text unter Windows nur als Argument ab, str() zeigt ein Tupel
    cause = _verification_error(error) or error
    reason = chromium_code[0] if chromium_code else str(cause.args[-1] if cause.args else cause)
    return t("tls.cert_error", host=cookie_host(url) or url, error=reason)
