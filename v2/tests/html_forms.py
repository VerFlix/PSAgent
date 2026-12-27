"""Formulare aus einer Antwort so lesen, wie der Browser sie abschickt; doppelte ids finden."""

from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser

CONTROLS = {"input", "select", "textarea"}
NOT_SENT = {"submit", "button", "image", "reset", "file"}


@dataclass
class _Form:
    data: dict[str, list[str]] = field(default_factory=dict)

    def add(self, name: str | None, value: str) -> None:
        if name:
            self.data.setdefault(name, []).append(value)


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[_Form] = []
        self.ids: Counter[str] = Counter()
        self._form: _Form | None = None
        self._text: tuple[str | None, list[str]] | None = None
        self._select: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values.get("id"):
            self.ids[str(values["id"])] += 1
        if tag == "form":
            self._form = _Form()
            self.forms.append(self._form)
        if self._form is None or "disabled" in values:
            return
        if tag == "input":
            kind = values.get("type") or "text"
            if kind in ("checkbox", "radio"):
                if "checked" in values:
                    self._form.add(values.get("name"), values.get("value") or "on")
            elif kind not in NOT_SENT:
                self._form.add(values.get("name"), values.get("value") or "")
        elif tag == "textarea":
            self._text = (values.get("name"), [])
        elif tag == "select":
            self._select = values.get("name")
        elif tag == "option" and self._select and "selected" in values:
            self._form.add(self._select, values.get("value") or "")

    def handle_data(self, data: str) -> None:
        if self._text is not None:
            self._text[1].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea" and self._text is not None:
            name, parts = self._text
            if self._form is not None:
                self._form.add(name, "".join(parts).removeprefix("\n"))
            self._text = None
        elif tag == "select":
            self._select = None
        elif tag == "form":
            self._form = None


def form_data(html: str, containing: str) -> dict[str, list[str]]:
    """Was der Browser für das Formular mit dem Feld `containing` schickt (ohne Knopf, Dateien)."""
    reader = _Reader()
    reader.feed(html)
    return next(form.data for form in reader.forms if containing in form.data)


def duplicate_ids(html: str) -> list[str]:
    """ids, die mehrfach vorkommen: Beschriftungen und Skripte treffen dann das falsche Element."""
    reader = _Reader()
    reader.feed(html)
    return sorted(name for name, count in reader.ids.items() if count > 1)
