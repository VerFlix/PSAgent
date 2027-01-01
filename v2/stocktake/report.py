"""Protokoll einer Inventur (#227): wer, wann, was; Seite und PDF aus derselben Quelle.

`snapshot` macht aus dem Ergebnis einfache Werte. Solange die Inventur läuft, zeigt die Seite sie
frisch gerechnet; beim Abschluss wandern sie in `StocktakeReport` und ändern sich nicht mehr.
`view` setzt für Seite und PDF die Namen der Personen und lesbare Zeiten ein.
"""

import json
from collections import Counter
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Any

import typst
from django.conf import settings
from django.utils import timezone

from accounts.models import User
from inventory.models import ComponentRecord, RecordKind
from inventory.timeline import actor_name
from stocktake.models import Stocktake, StocktakeScan
from stocktake.results import Group, Result, Row

TEMPLATE = Path(settings.BASE_DIR) / "templates" / "typst" / "inventur.typ"

# Gruppen in der Reihenfolge, in der jemand etwas tun muss: Überschrift und Erklärung.
GROUPS = (
    (Group.MISSING, "Nicht gefunden", "Im System, aber weder gescannt noch ausgeliehen."),
    (
        Group.LENT_BUT_HERE,
        "Im Regal, laut System ausgeliehen",
        "Vermutlich fehlt die Rückgabe. Bitte prüfen und das Teil zurücknehmen.",
    ),
    (
        Group.RETIRED_BUT_HERE,
        "Im Regal, aber ausgesondert",
        "Diese Teile dürfen nicht mehr in den Verleih. Bitte aus dem Regal nehmen.",
    ),
    (Group.LENT, "Laut System ausgeliehen", "Nicht gescannt, und das passt: Sie sind unterwegs."),
    (Group.NEW, "Seit Beginn angelegt", "Noch nicht gescannt; sie gelten nicht als fehlend."),
    (Group.FOUND, "Gefunden", ""),
)


def _scan(scan: StocktakeScan) -> dict[str, Any]:
    return {"ei": scan.ei, "at": scan.scanned_at.isoformat(), "actor": scan.actor_id}


def _row(row: Row, newly_locked: Collection[int]) -> dict[str, Any]:
    return {
        "part": row.part.pk,
        "name": row.part.name,
        "eis": [component.ei for component in row.part.components.all()],
        "locked": row.locked,
        "newly_locked": row.part.pk in newly_locked,
        "last": {"title": row.last.title, "at": row.last.at.isoformat()} if row.last else None,
        "scan": _scan(row.scan) if row.scan else None,
        "notes": list(row.notes),
    }


def _sizes(stocktake: Stocktake) -> list[dict[str, Any]]:
    """Größen, die jemand seit Beginn nachgetragen oder geändert hat."""
    records = ComponentRecord.objects.filter(
        kind=RecordKind.CHANGED, at__gte=stocktake.started_at, changed__contains=["size"]
    )
    return [
        {
            "ei": record.values["ei"],
            "size": record.values["size"],
            "at": record.at.isoformat(),
            "actor": record.actor_id,
        }
        for record in records
    ]


def snapshot(
    stocktake: Stocktake, result: Result, *, newly_locked: Collection[int] = ()
) -> dict[str, Any]:
    """Das Ergebnis als einfache Werte; `newly_locked` sind die jetzt als vermisst gesperrten."""
    people = Counter(stocktake.scans.values_list("actor_id", flat=True))
    return {
        "expected": result.expected,
        "found": len(result.of(Group.FOUND)),
        "groups": {
            group.value: [_row(row, newly_locked) for row in result.of(group)]
            for group, _, _ in GROUPS
        },
        "unknown": [_scan(scan) for scan in result.unknown],
        "people": [{"actor": actor, "scans": count} for actor, count in people.most_common()],
        "sizes": _sizes(stocktake),
    }


def view(content: dict[str, Any]) -> dict[str, Any]:
    """Inhalt zum Anzeigen: Namen statt Nummern, Ortszeit statt ISO-Text."""
    groups = content["groups"]
    entries = [*content["unknown"], *content["people"], *content["sizes"]]
    entries += [row["scan"] for rows in groups.values() for row in rows if row["scan"]]
    users = User.objects.in_bulk({entry["actor"] for entry in entries} - {None})

    def readable(entry: dict[str, Any]) -> dict[str, Any]:
        shown = {**entry, "who": actor_name(users.get(entry["actor"]), "unbekannt")}
        return shown | ({"when": _when(entry["at"])} if "at" in entry else {})

    def row(entry: dict[str, Any]) -> dict[str, Any]:
        last, scan = entry["last"], entry["scan"]
        return {
            **entry,
            "eis": ", ".join(entry["eis"]),
            "last": {**last, "when": _when(last["at"])[:10]} if last else None,
            "scan": readable(scan) if scan else None,
        }

    return {
        "expected": content["expected"],
        "found": content["found"],
        "groups": [
            {"key": key.value, "title": title, "hint": hint, "rows": [*map(row, groups[key.value])]}
            for key, title, hint in GROUPS
        ],
        **{name: [*map(readable, content[name])] for name in ("unknown", "people", "sizes")},
    }


def _when(value: str) -> str:
    return _local(datetime.fromisoformat(value))


def _local(moment: datetime) -> str:
    return f"{timezone.localtime(moment):%d.%m.%Y %H:%M}"


def render(stocktake: Stocktake) -> bytes:
    """Das Protokoll einer abgeschlossenen Inventur als PDF."""
    end = stocktake.end
    data = {
        "title": str(stocktake),
        "club": settings.PSAGENT_CLUB_NAME,
        "scope": stocktake.scope,
        "begun": {
            "when": _when(stocktake.started_at.isoformat()),
            "who": actor_name(stocktake.actor),
        },
        "closed": {"when": _when(end.at.isoformat()), "who": actor_name(end.actor)},
        "comment": end.comment,
        **view(stocktake.report.content),
    }
    pdf = typst.compile(TEMPLATE, format="pdf", sys_inputs={"data": json.dumps(data)})
    assert isinstance(pdf, bytes)  # noqa: S101 – ein Dokument, eine Datei
    return pdf
