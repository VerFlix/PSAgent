"""Sofort-Mail an die Sachkundigen, wenn jemand „Unsicher“ antwortet (#234).

Festlegung (Felix, 01.01.2027):

- Nur bei „Unsicher“, nicht bei Schäden oder anderen Sperren; die stehen wie bisher in der
  täglichen Sammelmail (#141). Die Sofort-Mail kommt zusätzlich.
- Empfänger sind die der Sammelmail zu neuen Sperren. Der Schalter ist ein eigener und anfangs
  aus; er gilt auch, wenn die Sammelmail aus ist. Stellen darf ihn nur der Admin, mit YubiKey.
- Inhalt: Teil, EI, Zeitpunkt, Kommentar und Link zur Liste „Zu entscheiden“. Kein Foto und nichts
  über den Entleiher, auch nicht im Betreff.

Gesendet wird erst, wenn die Sperre gespeichert ist. Scheitert die Mail, bleibt das Teil gesperrt
und steht in der Liste; an der Theke erscheint nur ein Hinweis.
"""

import logging
from collections.abc import Iterable

from django.conf import settings
from django.template.loader import render_to_string

from accounts.models import User
from accounts.rights import Right, require
from inventory import lock_digest
from inventory.lock_reasons import FixedReason, has_reason
from inventory.models import PartEvent, UnsureMailSetting
from mailer.digests import DigestError, absolute_link, send_each

logger = logging.getLogger(__name__)

FAILED = (
    "Die Sofort-Mail an die Sachkundigen ging nicht an alle raus. Gesperrt ist trotzdem; es steht "
    "unter „Zu entscheiden“."
)
# Danach beginnt kein weiterer Versuch: An der Theke wartet jemand auf die Antwort.
SECONDS = 10


def current() -> UnsureMailSetting | None:
    return UnsureMailSetting.objects.first()


def enabled() -> bool:
    setting = current()
    return bool(setting and setting.enabled and lock_digest.recipients())


def configure(on: bool, *, actor: User | None) -> UnsureMailSetting:
    """Neuer Stand des Schalters; nur Admin (die Ansicht verlangt den YubiKey)."""
    require(actor, Right.LOCK_DIGEST)
    if on and not lock_digest.recipients():
        raise DigestError("Bitte zuerst oben mindestens einen Empfänger speichern.")
    return UnsureMailSetting.objects.create(enabled=on, actor=actor)


def _send(events: list[PartEvent]) -> None:
    items = [
        {
            "name": event.part.name,
            "eis": ", ".join(str(c.ei) for c in event.part.components.all()),
            "at": event.at,
            "comment": event.comment.strip().replace("\n", "\n    "),
        }
        for event in events
    ]
    context = {
        "club": settings.PSAGENT_CLUB_NAME,
        "items": items,
        "link": absolute_link("inventory:decisions"),
        "settings_link": absolute_link(lock_digest.SETTINGS_URL),
    }
    count = "1 Teil" if len(items) == 1 else f"{len(items)} Teile"
    body = render_to_string("mail/unsicher.txt", context)
    send_each(f"PSAgent: {count} zu entscheiden", body, lock_digest.recipients(), seconds=SECONDS)


def notify(events: Iterable[PartEvent]) -> str:
    """Eine Mail zu den eben gespeicherten Sperren; gibt den Hinweis zurück, falls sie scheitert.

    Fängt jeden Fehler ab: Die Sperre steht schon, daran darf die Mail nichts ändern.
    """
    try:
        unsure = [event for event in events if has_reason(event, FixedReason.UNSURE)]
        if unsure and enabled():
            _send(unsure)
    except Exception as error:
        logger.warning("Sofort-Mail nicht gesendet: %s", type(error).__name__)
        return FAILED
    return ""
