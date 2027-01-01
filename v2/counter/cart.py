"""Der laufende Ausgabe-Vorgang an der Theke, in der Sitzung (#127).

Gespeichert sind nur Verweise (Teil- und Entleiher-Nummern) und das Rückgabedatum, keine
Personendaten. Neue Personen und neue Kontaktdaten gehen sofort über die Services in die
Datenbank. Die Sitzung endet am Vereinsgerät nach dem Vorgang und nach 3 Minuten Pause; damit
verschwindet auch der Vorgang.

Zwei schnell nacheinander angetippte Kacheln sind zwei Anfragen zur selben Zeit. Wer den Vorgang
ändert, nimmt deshalb `change`; sonst gälte nur die letzte Anfrage. `save` und `clear` ersetzen oder
verwerfen ihn ganz und brauchen den alten Stand nicht.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from django.http import HttpRequest

from accounts.sessions import SessionStore

SESSION_KEY = "psagent_theke_ausgabe"


@dataclass
class Line:
    part: int
    kind: str = ""  # Art-Kürzel, wenn über den Schnellzugriff gewählt; sonst „von Hand“
    wanted: str | None = None  # gewünschte Gurtgröße; "" = ohne Größenangabe


@dataclass
class Cart:
    end: date | None = None
    lines: list[Line] = field(default_factory=list)
    borrower: int | None = None
    confirmed: bool = False  # Kontaktdaten nachgefragt („seit … unverändert“) oder neu
    reservation: int | None = None  # Vorgang mit Reservierungen, die abgeholt werden
    # Geführte Kurzkontrolle (#230): Antworten, während ein beschädigtes Teil gesperrt wird, und die
    # Teile, für die sie gegeben wurden. Kommt ein Teil dazu, zählen sie nicht mehr.
    checks: dict[str, str] = field(default_factory=dict)
    checked: list[int] = field(default_factory=list)

    def part_ids(self) -> list[int]:
        return [line.part for line in self.lines]

    def to_session(self) -> dict[str, Any]:
        data = asdict(self)
        data["end"] = self.end.isoformat() if self.end else None
        return data

    @classmethod
    def from_session(cls, data: dict[str, Any] | None) -> "Cart":
        if not data:
            return cls()
        try:
            return cls(
                end=date.fromisoformat(data["end"]) if data.get("end") else None,
                lines=[Line(**line) for line in data.get("lines", [])],
                borrower=data.get("borrower"),
                confirmed=bool(data.get("confirmed")),
                reservation=data.get("reservation"),
                checks=dict(data.get("checks") or {}),
                checked=list(data.get("checked") or []),
            )
        except (KeyError, TypeError, ValueError):
            return cls()


def load(request: HttpRequest) -> Cart:
    """Der Vorgang zum Anzeigen, Stand vom Beginn der Anfrage. Zum Ändern: `change`."""
    return Cart.from_session(request.session.get(SESSION_KEY))


@contextmanager
def change(request: HttpRequest) -> Iterator[Cart]:
    """Der Vorgang zum Ändern: gesperrt, frisch gelesen, am Ende des Blocks gespeichert.

    Er kann anders aussehen als auf der Seite, von der die Anfrage kommt. Ob die Änderung noch
    passt (Dauer gewählt, keine Reservierung), deshalb im Block prüfen.
    """
    assert isinstance(request.session, SessionStore)  # noqa: S101 – SESSION_ENGINE
    with request.session.exclusive():
        cart = load(request)
        yield cart
        save(request, cart)


def save(request: HttpRequest, cart: Cart) -> None:
    """Ersetzt den Vorgang als Ganzes, egal was vorher galt."""
    request.session[SESSION_KEY] = cart.to_session()


def clear(request: HttpRequest) -> None:
    request.session.pop(SESSION_KEY, None)
