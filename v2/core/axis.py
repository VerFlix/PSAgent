"""Zeitachse (#288): Tage als Spalten, Balken von bis, Heute-Linie, Wochenenden abgesetzt.

Baustein für Listen mit Zeiträumen, zum Beispiel die Ausleihen. Gezeichnet wird mit SVG und
Angaben in Prozent: Die Content-Security-Policy verbietet Inline-Stile, und so passt sich die Achse
jeder Breite an.

Verwendung: In der Ansicht ein `Axis` und je Zeile eine `Lane` bauen. In der Vorlage einmal
`axis/_head.html` (Wochen und das gemeinsame Raster) und je Zeile `axis/_lane.html` einbinden. Die
Achse ist nur ein Bild und für Vorleseprogramme ausgeblendet; Zeitraum und Status stehen immer auch
als Text in der Zeile.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property

DAY = timedelta(days=1)
WEEK = timedelta(days=7)
# So weit lässt sich blättern. Alles andere ist ein Tippfehler in der Adresse.
EARLIEST, LATEST = date(2000, 1, 1), date(2099, 12, 31)


def parse_day(value: str) -> date | None:
    """Datum aus der Adresse; None bei allem, was kein sinnvolles Datum ist."""
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if EARLIEST <= day <= LATEST else None


def monday(day: date) -> date:
    return day - day.weekday() * DAY


@dataclass(frozen=True)
class Week:
    number: int  # Kalenderwoche
    first: date
    last: date


@dataclass(frozen=True)
class Strip:
    """Ein Streifen auf der Achse, linke Kante und Breite in Prozent."""

    x: str
    width: str
    kind: str = ""


@dataclass(frozen=True)
class Lane:
    """Balken einer Zeile. Liegt der Zeitraum ganz außerhalb, steht dort ein Link zu ihm."""

    strips: tuple[Strip, ...] = ()
    earlier: date | None = None
    later: date | None = None


@dataclass(frozen=True)
class Axis:
    """Ausschnitt aus ganzen Wochen ab dem Montag `first`."""

    first: date
    weeks_shown: int
    today: date
    chosen: tuple[date, date] | None = None  # Zeitraum, den das Raster hervorhebt

    @classmethod
    def around(cls, today: date, weeks: int, day: date | None = None) -> "Axis":
        """Ausschnitt ab der Woche von `day`; ohne `day` ab zwei Wochen vor heute."""
        if day is None or not EARLIEST <= day <= LATEST:
            day = today - 2 * WEEK
        return cls(monday(day), weeks, today)

    @property
    def last(self) -> date:
        return self.first + self.weeks_shown * WEEK - DAY

    def contains(self, day: date) -> bool:
        return self.first <= day <= self.last

    @cached_property
    def weeks(self) -> list[Week]:
        starts = [self.first + number * WEEK for number in range(self.weeks_shown)]
        return [Week(start.isocalendar().week, start, start + 6 * DAY) for start in starts]

    @property
    def days(self) -> list[date]:
        return [self.first + number * DAY for number in range(7 * self.weeks_shown)]

    def _x(self, day: date) -> float:
        return 100 * (day - self.first).days / (7 * self.weeks_shown)

    def _strip(self, start: date, end: date, kind: str = "") -> Strip:
        # Als Text: Django schriebe Zahlen in der Vorlage sonst mit Komma.
        x = self._x(start)
        return Strip(f"{x:.3f}%", f"{self._x(end + DAY) - x:.3f}%", kind)

    @property
    def day_lines(self) -> list[str]:
        return [f"{self._x(day):.3f}%" for day in self.days if day.weekday()]

    @property
    def week_lines(self) -> list[str]:
        return [f"{self._x(week.first):.3f}%" for week in self.weeks[1:]]

    @property
    def weekends(self) -> list[Strip]:
        return [self._strip(week.last - DAY, week.last) for week in self.weeks]

    @property
    def wanted(self) -> tuple[Strip, ...]:
        return self.strips(("wanted", *self.chosen)) if self.chosen else ()

    @property
    def now(self) -> str:
        """Mitte des heutigen Tages; leer, wenn er nicht im Ausschnitt liegt."""
        if not self.contains(self.today):
            return ""
        return f"{(self._x(self.today) + self._x(self.today + DAY)) / 2:.3f}%"

    def lane(self, *spans: tuple[str, date, date]) -> Lane:
        """Zeile mit Balken aus (Art, von, bis), beide Tage eingeschlossen; spätere liegen oben."""
        start, end = min(span[1] for span in spans), max(span[2] for span in spans)
        if end < self.first:
            return Lane(earlier=start)
        if start > self.last:
            return Lane(later=start)
        return Lane(self.strips(*spans))

    def strips(self, *spans: tuple[str, date, date]) -> tuple[Strip, ...]:
        """Nur die Balken im Ausschnitt, ohne Hinweis auf die übrigen."""
        return tuple(self._clipped(*span) for span in spans if self.shows(*span[1:]))

    def shows(self, start: date, end: date) -> bool:
        return start <= self.last and end >= self.first

    def _clipped(self, kind: str, start: date, end: date) -> Strip:
        """Abgeschnittene Balken ragen einen Tag hinaus: Ihre runde Ecke liegt außerhalb."""
        return self._strip(max(start, self.first - DAY), min(end, self.last + DAY), kind)
