"""Prüfpunkte der PSA-Prüfung je Materialart und Modell, mit Fassungen (#235).

Die Liste einer Art gilt für alle Teile mit diesem Kürzel in der EI (`counter.kinds`); ein Modell
kann eigene Punkte ergänzen. Die Inhalte legt eine sachkundige Person fest; PSAgent bringt keine
mit. Ohne Liste läuft die Prüfung wie bisher.

Jede Änderung ist eine neue Fassung (`CheckPointList`, nur angehängt). Wer speichert, nennt die
Fassung, die er vor sich hatte; hat inzwischen jemand anderes gespeichert, wird abgewiesen, statt
dessen Änderung zu überschreiben.

Bei der Prüfung (Felix, 01.01.2027): Jeder Punkt braucht eine Antwort; „nicht geprüft“ lässt einen
mit Begründung aus. In einem System stehen die Punkte einer Art oder eines Modells einmal, auch bei
mehreren solchen Bauteilen. `points_for` liefert die Punkte eines Teils, `resolve` prüft Antworten.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q

from accounts.models import User
from accounts.rights import Right, require
from core import chain
from counter import kinds
from inspections.models import STATES_WITH_COMMENT, CheckPointList, CheckState, ResultCheck
from inventory.models import EquipmentModel, Part, clean_text

MAX_POINTS = 20
MAX_LENGTH = 200
MAX_COMMENT = 500


class CheckPointError(ValueError):
    """Eingabe abgewiesen; der Text ist für die Oberfläche."""


@dataclass(frozen=True)
class Target:
    """Wofür eine Liste gilt: eine Art (`kind`) oder ein Modell, nie beides."""

    label: str
    kind: str = ""
    model_id: int | None = None

    def versions(self) -> list[CheckPointList]:
        """Alle Fassungen, neueste zuerst."""
        return list(
            CheckPointList.objects.filter(kind=self.kind, model_id=self.model_id).select_related(
                "actor"
            )
        )


@dataclass(frozen=True)
class Row:
    """Eine Zeile der Übersicht."""

    target: Target
    current: CheckPointList | None = None


def for_kind(code: str) -> Target | None:
    """Die Art zum Kürzel, auch eine, die nicht mehr in den Theke-Einstellungen steht."""
    code = code.upper()
    if (kind := kinds.by_code(code)) is not None:
        return Target(kind.label, kind=kind.code)
    last = CheckPointList.objects.filter(kind=code).first() if code else None
    return Target(last.label, kind=code) if last else None


def for_model(model: EquipmentModel) -> Target:
    return Target(str(model), model_id=model.pk)


def points_of(target: Target) -> list[str]:
    """Die geltenden Punkte; leer, wenn es keine gibt."""
    versions = target.versions()
    return list(versions[0].points) if versions else []


def _latest() -> dict[tuple[str, int | None], CheckPointList]:
    """Die geltende Fassung je Art und Modell."""
    found: dict[tuple[str, int | None], CheckPointList] = {}
    for entry in CheckPointList.objects.select_related("actor").order_by("number"):
        found[entry.kind, entry.model_id] = entry
    return found


def kind_rows() -> list[Row]:
    """Alle Arten der Theke-Einstellungen, danach frühere Arten, die noch Punkte haben."""
    latest = {kind: entry for (kind, model_id), entry in _latest().items() if model_id is None}
    rows = [
        Row(Target(kind.label, kind=kind.code), latest.pop(kind.code, None))
        for kind in kinds.all_kinds()
    ]
    left = [entry for _, entry in sorted(latest.items()) if entry.points]
    return rows + [Row(Target(entry.label, kind=entry.kind), entry) for entry in left]


def model_rows() -> list[Row]:
    """Modelle mit eigenen Punkten; gelöschte und zusammengeführte Modelle fehlen."""
    latest = {model_id: entry for (_, model_id), entry in _latest().items() if entry.points}
    models = EquipmentModel.objects.filter(pk__in=[pk for pk in latest if pk is not None])
    return [Row(for_model(model), latest[model.pk]) for model in models]


def clean(lines: Iterable[str]) -> list[str]:
    """Ein Punkt je Zeile: ohne leere Zeilen, eindeutig, nicht zu lang, nicht zu viele."""
    points = [text for line in lines if (text := clean_text(line))]
    if any("\x00" in point for point in points):
        raise CheckPointError("Die Liste enthält unzulässige Zeichen.")
    seen: set[str] = set()
    for point in points:
        if len(point) > MAX_LENGTH:
            raise CheckPointError(f"„{point[:40]} …“: höchstens {MAX_LENGTH} Zeichen je Punkt.")
        if point.casefold() in seen:
            raise CheckPointError(f"„{point}“ steht doppelt in der Liste.")
        seen.add(point.casefold())
    if len(points) > MAX_POINTS:
        raise CheckPointError(f"Höchstens {MAX_POINTS} Prüfpunkte je Liste.")
    return points


@transaction.atomic
def save(
    target: Target, lines: Sequence[str], *, based_on: int, actor: User | None
) -> CheckPointList | None:
    """Speichert eine neue Fassung; `None`, wenn sich nichts geändert hat.

    `based_on` ist die Nummer der Fassung, die beim Öffnen galt (0: noch keine).
    """
    require(actor, Right.CHECK_POINTS)
    points = clean(lines)
    # Die Sperre der Kette reiht gleichzeitige Fassungen ein; erst danach lesen.
    chain.lock()
    versions = target.versions()
    current = versions[0] if versions else None
    number = current.number if current else 0
    if number != based_on:
        raise CheckPointError(
            f"Inzwischen gibt es Fassung {number}. Es ist nichts gespeichert; bitte die neue "
            "Fassung ansehen und die Änderung dort eintragen."
        )
    if points == (current.points if current else []):
        return None
    return CheckPointList.objects.create(
        kind=target.kind,
        model_id=target.model_id,
        label=target.label,
        number=number + 1,
        points=points,
        actor=actor,
    )


# --- Antworten bei der Prüfung ---


@dataclass(frozen=True)
class Point:
    """Ein Punkt, wie er für ein Teil gilt; `key` benennt ihn im Formular samt Fassung."""

    source: CheckPointList
    index: int

    @property
    def key(self) -> str:
        return f"{self.source.pk}-{self.index}"

    @property
    def text(self) -> str:
        return str(self.source.points[self.index])


@dataclass(frozen=True)
class Answer:
    state: str
    comment: str = ""


def points_for(part: Part) -> list[Point]:
    """Die geltenden Punkte: je Bauteil erst Art, dann Modell, jede Liste nur einmal."""
    wanted: dict[tuple[str, int | None], None] = {}
    for component in sorted(part.components.all(), key=lambda entry: entry.position):
        wanted[kinds.code_of(component.ei), None] = None
        wanted["", component.equipment_model_id] = None
    latest: dict[tuple[str, int | None], CheckPointList] = {}
    found = CheckPointList.objects.filter(
        Q(model_id__isnull=True, kind__in=[kind for kind, _ in wanted if kind])
        | Q(model_id__in=[pk for _, pk in wanted if pk is not None])
    )
    for entry in found.order_by("number"):
        latest[entry.kind, entry.model_id] = entry
    lists = [latest[key] for key in wanted if key in latest]
    return [Point(entry, index) for entry in lists for index in range(len(entry.points))]


def resolve(part: Part, answers: Mapping[str, Answer]) -> list[ResultCheck]:
    """Prüft die Antworten gegen die geltenden Punkte; die Einträge sind noch nicht gespeichert."""
    points = points_for(part)
    if set(answers) - {point.key for point in points}:
        raise CheckPointError(
            f"{part}: Die Prüfpunkte haben sich inzwischen geändert. Bitte die neue Fassung "
            "beantworten."
        )
    checks = []
    for position, point in enumerate(points, 1):
        answer = answers.get(point.key)
        if answer is None or answer.state not in CheckState.values:
            raise CheckPointError(f"{part}: Zum Prüfpunkt „{point.text}“ fehlt die Antwort.")
        state, comment = CheckState(answer.state), answer.comment.strip()
        if state not in STATES_WITH_COMMENT:
            comment = ""
        elif not comment:
            reason = "eine Begründung" if state == CheckState.SKIPPED else "einen Kommentar"
            raise CheckPointError(
                f"{part}: „{state.label}“ beim Prüfpunkt „{point.text}“ braucht {reason}."
            )
        if len(comment) > MAX_COMMENT:
            raise CheckPointError(f"{part}: höchstens {MAX_COMMENT} Zeichen je Prüfpunkt.")
        if "\x00" in comment:
            raise CheckPointError(f"{part}: Der Kommentar enthält unzulässige Zeichen.")
        checks.append(
            ResultCheck(
                source=point.source,
                position=position,
                text=point.text,
                state=state,
                comment=comment,
            )
        )
    return checks
