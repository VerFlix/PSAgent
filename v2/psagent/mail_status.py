"""Statuszeile zum Mailversand auf der Startseite des Admins (#237).

Festlegung (Felix, 30.12.2026): immer sichtbar, mit Schalterstand, letztem Versand und einer
Warnung, wenn eine fällige Mail hängt. Gespeichert werden nur gesendete Mails, keine Fehler. Ob
etwas hängt, folgt daraus, dass die Mail von gestern fehlt; das prüft je Mail deren Modul
(`stuck`). Dass der tägliche Lauf selbst ausbleibt, meldet zusätzlich das Monitoring (#24).
"""

from dataclasses import dataclass
from datetime import date, datetime

from inventory import lock_digest
from inventory.models import LockDigestRun
from lending import digest, reminders
from lending.models import DigestRun, Reminder


@dataclass(frozen=True)
class Line:
    label: str
    view: str  # hier stehen Schalter und Empfänger
    on: bool
    last: datetime | None  # zuletzt gesendet
    stuck: bool


def lines(on: date) -> list[Line]:
    reminder = Reminder.objects.order_by("-sent_at").first()
    overdue = DigestRun.objects.order_by("-sent_at").first()
    locks = LockDigestRun.objects.order_by("-sent_at").first()
    return [
        Line(
            "Erinnerungen an Entleiher",
            "administration",
            reminders.enabled(),
            reminder.sent_at if reminder else None,
            reminders.stuck(on),
        ),
        Line(
            "Sammelmail zu überfälligen Ausleihen",
            "lending:digest_settings",
            digest.enabled(),
            overdue.sent_at if overdue else None,
            digest.stuck(on),
        ),
        Line(
            "Sammelmail zu neuen Sperren",
            "inventory:lock_digest_settings",
            lock_digest.enabled(),
            locks.sent_at if locks else None,
            lock_digest.stuck(on),
        ),
    ]
