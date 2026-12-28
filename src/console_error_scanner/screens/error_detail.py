"""Modal-Screen fuer Fehlerdetails."""

from __future__ import annotations

from urllib.parse import unquote

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ..i18n import t
from ..models.scan_result import ErrorType, ScanResult
from ..text_safety import clean_text, link_text

_TYPE_LABELS: dict[ErrorType, str] = {
    ErrorType.CONSOLE_ERROR: "CONSOLE",
    ErrorType.CONSOLE_WARNING: "WARNING",
    ErrorType.HTTP_404: "HTTP 404",
    ErrorType.HTTP_4XX: "HTTP 4xx",
    ErrorType.HTTP_5XX: "HTTP 5xx",
}

_TYPE_STYLES: dict[ErrorType, str] = {
    ErrorType.CONSOLE_ERROR: "bold red",
    ErrorType.CONSOLE_WARNING: "bold yellow",
    ErrorType.HTTP_404: "bold yellow",
    ErrorType.HTTP_4XX: "bold yellow",
    ErrorType.HTTP_5XX: "bold red",
}


class ErrorDetailScreen(ModalScreen[None]):
    """Modal-Dialog mit ausfuehrlichen Fehlerdetails einer URL."""

    DEFAULT_CSS = """
    ErrorDetailScreen {
        align: center middle;
    }

    ErrorDetailScreen > Vertical {
        width: 80%;
        max-width: 110;
        height: auto;
        max-height: 90%;
        background: $surface;
        border: thick $accent;
        padding: 1 2;
    }

    ErrorDetailScreen #detail-title {
        height: auto;
        max-height: 5;
        content-align: center middle;
        text-style: bold;
        background: $accent;
        color: auto;
        margin-bottom: 1;
        padding: 1 2;
    }

    ErrorDetailScreen #detail-scroll {
        height: 1fr;
    }

    ErrorDetailScreen #detail-content {
        height: auto;
        padding: 1;
    }

    ErrorDetailScreen #detail-buttons {
        height: 3;
        align: center middle;
        margin-top: 1;
    }

    ErrorDetailScreen #detail-buttons Button {
        margin: 0 1;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("q,Q", "close", "Close"),
    ]

    def __init__(self, result: ScanResult, **kwargs) -> None:
        super().__init__(**kwargs)
        self._result = result

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(
                clean_text(t("error_detail_screen.title", url=self._result.url)), id="detail-title", markup=False
            )
            with VerticalScroll(id="detail-scroll"):
                yield Static(self._build_content(), id="detail-content")
            with Horizontal(id="detail-buttons"):
                yield Button(t("binding.close"), variant="primary", id="detail-close")

    def _build_content(self) -> Text:
        """Erstellt den Detail-Inhalt mit Hover-Links.

        Bewusst als ``Text`` und nicht als Markup-String: Meldungen und URLs
        stammen von der gescannten Seite.
        """
        result = self._result
        text = Text()

        text.append("URL:", style="bold")
        text.append(" ")
        text.append_text(link_text(self.app, result.url, result.url))
        ignored_info = f", {result.ignored_count} ignored" if result.ignored_count > 0 else ""
        for line in (
            t("error_detail_screen.http_status", code=result.http_status_code),
            t("error_detail_screen.load_time", time=result.load_time_ms),
            t("error_detail_screen.retries", count=result.retry_count),
            t("error_detail_screen.total_errors", total=result.total_error_count, ignored=ignored_info),
        ):
            text.append(f"\n{line}")
        text.append("\n\n")

        active_errors = [e for e in result.errors if not e.whitelisted]
        ignored_errors = [e for e in result.errors if e.whitelisted]

        if not active_errors and not ignored_errors:
            text.append(t("error_detail_screen.no_errors"), style="green")
            return text

        for error in active_errors:
            label = _TYPE_LABELS.get(error.error_type, "?")
            text.append(f"[{label}]", style=_TYPE_STYLES.get(error.error_type, ""))
            # URLs in der Meldung sind oft percent-encoded - fuer die Anzeige
            # dekodieren (%2F -> /, %3A -> :), spart Platz und ist lesbarer.
            # Danach saeubern: aus %1B wird dabei ein echtes ESC.
            text.append(f" {clean_text(unquote(error.message))}\n")
            if error.source:
                source = error.source
                if error.line_number:
                    source += f":{error.line_number}"
                text.append(t("error_detail_screen.source", source=""), style="dim")
                text.append_text(link_text(self.app, unquote(source), error.source))
                text.append("\n")
            text.append("\n")

        if ignored_errors:
            text.append(t("error_detail_screen.whitelist_hits", count=len(ignored_errors)), style="dim underline")
            text.append("\n\n")
            for error in ignored_errors:
                label = _TYPE_LABELS.get(error.error_type, "?")
                text.append(f"[{label}] {clean_text(unquote(error.message))}\n\n", style="dim")

        text.rstrip()
        return text

    @on(Button.Pressed, "#detail-close")
    def _on_close_button(self) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)
