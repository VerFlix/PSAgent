"""Hauptmenü (#286) und die Punkte der Seite „Verwaltung“.

Jeder Punkt nennt nur seine Ansicht. Das nötige Recht steht an der Ansicht selbst
(`accounts.rights.requires`) und wird hier abgelesen: So zeigt das Menü genau das, was der Server
erlaubt, und beides kann nicht auseinanderlaufen.

Ohne Menü bleiben die Anmeldung, die Theke und alle Seiten am Theke-Gerät (#127).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache, partial

from django.http import HttpRequest
from django.urls import resolve, reverse
from django.utils.functional import SimpleLazyObject

from accounts.models import User
from accounts.rights import Right, may_use
from inspections.services import overdue_inspections
from lending import services as lending


@dataclass(frozen=True)
class Entry:
    """Ein Menüpunkt. `short` steht im schmalen Menü und ist immer ein Teil von `label`."""

    group: str
    label: str
    view: str
    icon: str
    short: str = ""
    # Anfänge der Ansichtsnamen, bei denen der Punkt markiert ist; der längste Treffer gewinnt.
    section: tuple[str, ...] = ()
    overdue: Callable[[], int] | None = None


ENTRIES = (
    Entry("", "Start", "home", "home"),
    Entry(
        "Verleih",
        "Neuer Vorgang",
        "lending:new_booking",
        "plus",
        short="Neu",
        section=("lending:checkout_new",),
    ),
    Entry(
        "Verleih",
        "Ausleihen",
        "lending:overview",
        "swap",
        section=("lending:",),
        overdue=lambda: lending.overdue_bookings(lending.today()),
    ),
    Entry("Verleih", "Kalender", "lending:calendar", "calendar"),
    Entry("Bestand", "Teile", "inventory:part_list", "box", section=("inventory:", "stocktake:")),
    Entry("Bestand", "Archiv", "inventory:part_archive", "archive"),
    Entry(
        "Bestand",
        "Modelle",
        "inventory:model_list",
        "tag",
        # Die Kurzkontrolle (#230) pflegt man selten; ein eigener Punkt passt nicht in die Höhe.
        section=("inventory:model_", "lending:quick_check_"),
    ),
    Entry("Prüfung", "Prüfmodus", "inspections:round_mode", "shield", section=("inspections:",)),
    Entry(
        "Prüfung",
        "Nächste Prüfungen",
        "inspections:next_due",
        "clock",
        short="Prüfungen",
        overdue=lambda: overdue_inspections(lending.today()),
    ),
    Entry(
        "Prüfung",
        "Prüfberichte",
        "inspections:reports",
        "document",
        short="Berichte",
        section=("inspections:report", "inspections:legacy_report", "legacy:"),
    ),
    Entry("Verein", "Notbetrieb", "emergency:index", "lifebuoy", section=("emergency:",)),
    Entry(
        "Verein",
        "Verwaltung",
        "administration",
        "gear",
        section=(
            "accounts:user",
            "backup",
            "privacy:",
            "counter:settings",
            "lending:digest_settings",
            "lending:extension_limits",
            "inventory:lock_digest_settings",
            "inspections:due_digest_settings",
            "inspections:checkpoint_",
        ),
    ),
)


@dataclass(frozen=True)
class Item:
    """Ein Punkt, wie ihn die Vorlage braucht. `current`: „page“ (diese Seite), „true“ (Bereich)."""

    url: str
    label: str
    short: str
    icon: str
    current: str = ""
    count: int = 0


@dataclass(frozen=True)
class Group:
    name: str
    items: list[Item] = field(default_factory=list)


@dataclass(frozen=True)
class Menu:
    groups: list[Group]
    initials: str


@cache
def right_of(view: str) -> Right:
    """Das Recht, das die Ansicht mit `requires` verlangt."""
    right: Right = resolve(reverse(view)).func.psagent_right  # type: ignore[attr-defined]
    return right


def _view_name(request: HttpRequest) -> str:
    match = request.resolver_match
    return match.view_name if match else ""


def _current(view: str) -> Entry | None:
    """Der Punkt, zu dem die offene Seite gehört."""
    found = [
        (len(start), entry)
        for entry in ENTRIES
        for start in (entry.view, *entry.section)
        if view == start or (start in entry.section and view.startswith(start))
    ]
    return max(found, key=lambda hit: hit[0])[1] if found else None


def _initials(user: User) -> str:
    letters = user.first_name[:1] + user.last_name[:1]
    return (letters or user.username[:2]).upper()


def build(request: HttpRequest) -> Menu | None:
    """Das Menü für diese Person und Seite; None ohne Anmeldung und an der Theke."""
    user = getattr(request, "user", None)
    if not isinstance(user, User):
        return None
    device = getattr(request, "club_device", None)
    view = _view_name(request)
    if (device is not None and device.counter) or (
        view.startswith("counter:") and view != "counter:settings"
    ):
        return None
    current = _current(view)
    groups: list[Group] = []
    for entry in ENTRIES:
        if not may_use(user, right_of(entry.view)):
            continue
        if not groups or groups[-1].name != entry.group:
            groups.append(Group(entry.group))
        groups[-1].items.append(
            Item(
                url=reverse(entry.view),
                label=entry.label,
                short=entry.short or entry.label,
                icon=entry.icon,
                current="" if entry is not current else "page" if view == entry.view else "true",
                count=entry.overdue() if entry.overdue else 0,
            )
        )
    return Menu(groups, _initials(user))


def context(request: HttpRequest) -> dict[str, object]:
    """Kontextprozessor. Erst die Vorlage `base.html` baut das Menü; htmx-Schnipsel nie."""
    return {"menu": SimpleLazyObject(partial(build, request))}


# --- Seite „Verwaltung“ ---


@dataclass(frozen=True)
class Link:
    label: str
    view: str
    hint: str


AREAS: tuple[tuple[str, tuple[Link, ...]], ...] = (
    (
        "Personen",
        (
            Link("Nutzer verwalten", "accounts:users", "Konten, Rollen, Sachkunde, Zertifikate"),
            Link(
                "Datenschutz und Löschfristen",
                "privacy:index",
                "Löschsperren; was der nächste Lauf löscht",
            ),
        ),
    ),
    (
        "PSA-Prüfung",
        (
            Link(
                "Prüfpunkte",
                "inspections:checkpoint_lists",
                "Was bei der Prüfung je Materialart und Modell anzusehen ist",
            ),
        ),
    ),
    (
        "Verleih und Theke",
        (
            Link(
                "Grenzen für Verlängerungen",
                "lending:extension_limits",
                "Wie oft und wie lange eine Ausleihe verlängert werden darf",
            ),
            Link(
                "Theke-Einstellungen",
                "counter:settings",
                "Kürzel, Schnellzugriff, Größen, übliche Leihdauer",
            ),
        ),
    ),
    (
        "E-Mails",
        (
            Link(
                "Sammelmail zu überfälligen Ausleihen",
                "lending:digest_settings",
                "Einmal täglich an Vereinsadressen, wenn etwas überfällig ist",
            ),
            Link(
                "Sammelmail zu neuen Sperren",
                "inventory:lock_digest_settings",
                "Einmal täglich an Vereinsadressen, wenn etwas gesperrt wurde",
            ),
            Link(
                "Sammelmail zu fälligen Prüfungen",
                "inspections:due_digest_settings",
                "Montags an Vereinsadressen, wenn PSA-Prüfungen anstehen",
            ),
        ),
    ),
    (
        "Daten",
        (Link("Vollständige Sicherung", "backup", "Alle Daten als ZIP, nur mit YubiKey"),),
    ),
)


def administration_areas(user: object) -> list[tuple[str, list[Link]]]:
    """Bereiche der Seite „Verwaltung“ mit den Punkten, die `user` öffnen darf."""
    areas = [
        (name, [link for link in links if may_use(user, right_of(link.view))])
        for name, links in AREAS
    ]
    return [(name, links) for name, links in areas if links]
