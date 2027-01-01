"""Arten von Teilen an der Theke, erkannt am Kürzel in der EI (#127).

Festlegung (Felix, 31.10. und 03.11.2026): Eine EI hat die Form `<Präfix><Art>-<Nummer>`, ggf.
mit `-<Zusatz>`, z. B. `DAV-HL-G-143` oder `DAV-HL-H-31-B`. Das Präfix ist eine Einstellung
(`PSAGENT_EI_PREFIX`, Standard `DAV-HL-`). Bestätigte Kürzel: G (Klettergurt), KS
(Klettersteigset), H (Helm), S (Seil), EX (Expressset) und LVS (LVS-Gerät). Der Admin pflegt die
Liste, den Schnellzugriff und „nach Größe“ unter „Theke-Einstellungen“ (`counter.config`).
Ohne Einstellung stehen Klettergurt, Klettersteigset und Helm im Schnellzugriff; Gurte wählt
man nach Größe (#124).

Die Art ist kein Feld am Teil, sondern folgt aus der EI. Teile mit anderer Schreibweise gibt die
Theke über „Anderes Teil“ aus.
"""

import re
from itertools import count, islice

from django.conf import settings
from django.db.models import Q, QuerySet

from counter import config
from inventory.models import Component, Part, normalize_ei

Kind = config.Kind


def ei_prefix() -> str:
    return str(settings.PSAGENT_EI_PREFIX)


def all_kinds() -> tuple[Kind, ...]:
    """Art-Kürzel nach dem jüngsten Stand der Theke-Einstellungen."""
    return config.kinds()


def by_code(code: str) -> Kind | None:
    return next((kind for kind in all_kinds() if kind.code == code.upper()), None)


def quick_kinds() -> list[Kind]:
    return [kind for kind in all_kinds() if kind.quick]


def _pattern() -> re.Pattern[str]:
    prefix = re.escape(normalize_ei(ei_prefix()))
    return re.compile(rf"{prefix}([a-z]{{1,3}})-(\d+)(?:-[a-z0-9]+)?")


def code_of(ei: str) -> str:
    """Art-Kürzel einer EI in der Schreibweise des Vereins, sonst leer."""
    match = _pattern().fullmatch(normalize_ei(ei))
    return match.group(1).upper() if match else ""


def well_formed(ei: str) -> bool:
    return bool(code_of(ei))


def sort_key(ei: str) -> tuple[str, int, str]:
    """Nach Art und Nummer sortieren (G-9 vor G-10), sonst nach Text."""
    match = _pattern().fullmatch(normalize_ei(ei))
    if match is None:
        return ("~", 0, normalize_ei(ei))
    return (match.group(1), int(match.group(2)), normalize_ei(ei))


def _key_start(kind: Kind) -> str:
    return normalize_ei(f"{ei_prefix()}{kind.code}-")


def parts_of(*wanted: Kind) -> QuerySet[Part]:
    """Alle Teile mit einem Bauteil dieser Arten (auch gesperrte; frei ist eine eigene Frage)."""
    match = Q(pk__in=[])
    for kind in wanted:
        match |= Q(components__ei_key__startswith=_key_start(kind))
    return Part.objects.filter(match).distinct()


def is_of(part: Part, kind: Kind) -> bool:
    """Wie `parts_of`, für ein Teil mit geladenen Bauteilen."""
    start = _key_start(kind)
    return any(component.ei_key.startswith(start) for component in part.components.all())


def next_eis(kind: Kind, amount: int, *, start: int | None = None) -> list[str]:
    """Freie EIs dieser Art für neue Teile (#224): ab `start`, sonst nach der höchsten Nummer.

    Vergebene Nummern werden übersprungen, auch die ausgesonderter Teile und solche mit Zusatz
    (`DAV-HL-H-31-B`).
    """
    keys = Component.objects.filter(ei_key__startswith=_key_start(kind))
    # `sort_key` liefert für EIs in anderer Schreibweise die Nummer 0.
    used = {sort_key(ei)[1] for ei in keys.values_list("ei_key", flat=True)}
    first = max(used, default=0) + 1 if start is None else start
    free = (number for number in count(first) if number not in used)
    return [f"{ei_prefix()}{kind.code}-{number}" for number in islice(free, amount)]
