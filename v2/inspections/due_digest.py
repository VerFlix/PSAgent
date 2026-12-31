"""Wöchentliche Sammelmail zu fälligen PSA-Prüfungen an Vereinsadressen (#244).

Festlegung (Felix, 31.12.2026):

- Montags, nur wenn etwas ansteht. Fällt der Lauf am Montag aus oder scheitert er, holt ihn der
  nächste Tag nach. Wer die Mail unter der Woche einschaltet, bekommt sie ab dem nächsten Montag.
- Inhalt: überfällige Teile, Teile mit Prüfung im Vorlauf (einstellbar, ohne Änderung 30 Tage) und
  Teile ohne Prüftermin, z. B. neue. Gesperrte stehen mit Zusatz drin. Ausgesonderte und „keine
  PSA“ fehlen. Es sind dieselben Teile wie in „Nächste Prüfungen“; dorthin führt der Link.
- Je Teil eine Zeile mit EI, Datum, „gesperrt“ und „verliehen bis“, höchstens `MAX_LINES` Zeilen.
  Weder Personen noch Kommentare.
- Der Admin schaltet die Mail und pflegt Empfänger und Vorlauf (jede Änderung mit YubiKey, in der
  Ansicht geprüft).

Gespeichert wird nur, welche Woche mit wie vielen Teilen und Empfängern erledigt ist
(`DueDigestRun`). Scheitert der Versand, wird nichts gespeichert und der Lauf meldet einen Fehler.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from django.conf import settings
from django.template.loader import render_to_string

from accounts.models import User
from accounts.rights import Right, require
from core.axis import monday
from inspections.models import (
    DEFAULT_LEAD_DAYS,
    MAX_LEAD_DAYS,
    MIN_LEAD_DAYS,
    DueDigestRun,
    DueDigestSetting,
)
from inventory import listing
from inventory.listing import Row
from inventory.models import PartStatus
from lending import services as lending
from mailer.digests import DigestError, absolute_link, clean_recipients, day_start, send_each

SETTINGS_URL = "inspections:due_digest_settings"
MAX_LINES = 50  # nach dem Import kann die erste Mail sonst sehr lang werden


@dataclass(frozen=True)
class Item:
    """Ein Teil, wie es in der Mail steht."""

    name: str
    eis: str
    notes: str  # Datum und Zusätze; leer bei einem neuen Teil ohne Besonderheit


@dataclass(frozen=True)
class Section:
    title: str
    total: int
    items: list[Item]  # höchstens so viele, wie noch Zeilen frei sind

    @property
    def rest(self) -> int:
        return self.total - len(self.items)


@dataclass(frozen=True)
class Result:
    sent: bool
    parts: int = 0
    recipients: int = 0
    reason: str = ""


# --- Einstellungen ---


def current() -> DueDigestSetting | None:
    return DueDigestSetting.objects.first()


def _active(setting: DueDigestSetting | None) -> bool:
    return bool(setting and setting.enabled and setting.recipients)


def enabled() -> bool:
    return _active(current())


def clean_lead(text: str) -> int:
    """Vorlauf aus dem Formular; alles außer einer Zahl von 7 bis 365 wird abgewiesen."""
    try:
        days = int(text)
    except ValueError:
        days = 0
    if not MIN_LEAD_DAYS <= days <= MAX_LEAD_DAYS:
        raise DigestError(f"Vorlauf: {MIN_LEAD_DAYS} bis {MAX_LEAD_DAYS} Tage eintragen.")
    return days


def configure(
    on: bool,
    addresses: Sequence[str],
    lead_days: int = DEFAULT_LEAD_DAYS,
    *,
    actor: User | None,
) -> DueDigestSetting:
    """Neuer Stand der Einstellungen; nur Admin (die Ansicht verlangt den YubiKey)."""
    require(actor, Right.DUE_DIGEST)
    cleaned = clean_recipients(addresses)
    if on and not cleaned:
        raise DigestError("Mindestens eine Adresse eintragen, sonst lässt sich nichts senden.")
    return DueDigestSetting.objects.create(
        enabled=on, recipients=cleaned, lead_days=clean_lead(str(lead_days)), actor=actor
    )


# --- Inhalt ---


def _dated(limit: date) -> tuple[list[tuple[date, Row]], list[Row]]:
    """Teile mit Prüfung bis `limit`, die älteste zuerst, und Teile ohne Prüftermin."""
    rows = [row for row in listing.load() if not row.retired and not row.no_ppe]
    dated = [(row.next_due, row) for row in rows if row.next_due and row.next_due <= limit]
    return sorted(dated, key=lambda pair: pair[0]), [row for row in rows if row.next_due is None]


def _item(row: Row, on: date) -> Item:
    notes = []
    if row.next_due is not None:
        late = (on - row.next_due).days
        since = f", seit {late} {'Tag' if late == 1 else 'Tagen'}" if late > 0 else ""
        notes.append(f"{row.next_due:%d.%m.%Y}{since}")
    if row.status == PartStatus.LOCKED:
        notes.append("gesperrt")
    if row.lent_until is not None and row.lent_until < on:
        notes.append(f"noch verliehen, Rückgabe war am {row.lent_until:%d.%m.%Y} geplant")
    elif row.lent_until is not None:
        notes.append(f"verliehen bis {row.lent_until:%d.%m.%Y}")
    eis = ", ".join(str(component.ei) for component in row.part.components.all())
    return Item(name=row.part.name, eis=eis, notes="; ".join(notes))


def sections(on: date, lead_days: int) -> list[Section]:
    """Abschnitte der Mail nach Dringlichkeit; zusammen höchstens `MAX_LINES` Teile."""
    limit = on + timedelta(days=lead_days)
    dated, undated = _dated(limit)
    found = []
    room = MAX_LINES
    for title, rows in (
        ("Überfällig", [row for due, row in dated if due < on]),
        (f"Fällig bis {limit:%d.%m.%Y}", [row for due, row in dated if due >= on]),
        ("Noch ohne Prüftermin", undated),
    ):
        if rows:
            shown = [_item(row, on) for row in rows[:room]]
            found.append(Section(title, len(rows), shown))
            room -= len(shown)
    return found


# --- Versand ---


def _subject(count: int, on: date) -> str:
    text = "1 PSA-Prüfung steht an" if count == 1 else f"{count} PSA-Prüfungen stehen an"
    return f"PSAgent: {text} ({on:%d.%m.%Y})"


def _due_this_week(day: date) -> bool:
    """Ob in der Woche von `day` eine Mail ansteht: montags, danach nur zum Nachholen.

    Nachgeholt wird nur, wenn die Mail schon am Montag eingeschaltet war. Eine spätere Änderung,
    etwa eine berichtigte Adresse, ändert daran nichts.
    """
    week = monday(day)
    if day == week:
        return True
    before = DueDigestSetting.objects.filter(at__lt=day_start(week + timedelta(days=1)))
    return _active(before.first())


def run(on: date | None = None, *, dry_run: bool = False) -> Result:
    """Täglicher Lauf. Sendet höchstens eine Sammelmail je Woche; im Probelauf nur zählen."""
    day = on or lending.today()
    week = monday(day)
    setting = current()
    if setting is None or not _active(setting):
        return Result(sent=False, reason="aus")
    done = DueDigestRun.objects.filter(week=week).first()
    if done is not None:
        state = "gesendet" if done.recipients else "geprüft, nichts fällig"
        return Result(sent=False, reason=f"diese Woche schon {state}")
    if not _due_this_week(day):
        return Result(sent=False, reason="wieder am Montag")
    found = sections(day, setting.lead_days)
    count = sum(section.total for section in found)
    if not count:
        if not dry_run:
            DueDigestRun.objects.create(week=week, parts=0, recipients=0)
        return Result(sent=False, reason="nichts fällig")
    addresses = list(setting.recipients)
    if dry_run:
        return Result(sent=False, parts=count, recipients=len(addresses))
    limit = day + timedelta(days=setting.lead_days)
    context = {
        "on": day,
        "club": settings.PSAGENT_CLUB_NAME,
        "sections": found,
        "list_link": f"{absolute_link('inspections:next_due')}?bis={limit:%Y-%m-%d}",
        "settings_link": absolute_link(SETTINGS_URL),
    }
    send_each(_subject(count, day), render_to_string("mail/pruefungen.txt", context), addresses)
    DueDigestRun.objects.create(week=week, parts=count, recipients=len(addresses))
    return Result(sent=True, parts=count, recipients=len(addresses))


def send_test(*, actor: User | None) -> int:
    """Testmail ohne Teile an die eingetragenen Empfänger; gibt deren Zahl zurück."""
    require(actor, Right.DUE_DIGEST)
    setting = current()
    if setting is None or not setting.recipients:
        raise DigestError("Es sind keine Empfänger eingetragen.")
    body = render_to_string(
        "mail/pruefungen_test.txt",
        {
            "club": settings.PSAGENT_CLUB_NAME,
            "lead_days": setting.lead_days,
            "settings_link": absolute_link(SETTINGS_URL),
        },
    )
    send_each("PSAgent: Testmail der Sammelmail zu fälligen Prüfungen", body, setting.recipients)
    return len(setting.recipients)


def stuck(on: date) -> bool:
    """Hätte bis gestern eine Mail rausgehen müssen, die fehlt? Im Zweifel nein (#237)."""
    yesterday = on - timedelta(days=1)
    setting = current()
    if setting is None or not _active(setting) or setting.at >= day_start(yesterday):
        return False
    # Auch eine spätere Woche zählt: Montags ist die Mail dieser Woche schon raus.
    if DueDigestRun.objects.filter(week__gte=monday(yesterday)).exists():
        return False
    return _due_this_week(yesterday) and bool(sections(yesterday, setting.lead_days))
