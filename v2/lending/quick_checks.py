"""Geführte Kurzkontrolle je Materialart: Punkte und Bilder pflegen, mit Fassungen (#230).

Festlegung (Felix, 01.01.2027): Trainer/Materialwarte entwerfen, eine Person mit gültiger Sachkunde
gibt frei. Erst die Freigabe macht aus dem Entwurf eine Fassung (`QuickCheckList`, nur angehängt);
bis dahin gilt die alte. Die Art folgt aus dem Kürzel in der EI (`counter.kinds`), an Theke und PC.
PSAgent bringt keine Inhalte mit. Ohne Punkte bleibt das Häkchen „Kurzkontrolle durchgeführt“.

Gleichzeitiges Bearbeiten: Wer speichert oder freigibt, nennt den Stand, den er vor sich hatte
(`State.token`). Hat inzwischen jemand anderes etwas geändert, wird abgewiesen, statt die Änderung
zu überschreiben oder etwas Ungesehenes freizugeben. Die Sperre der Hash-Kette reiht beides ein.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from accounts.rights import Right, require
from core import chain, images, photo_files
from core.photo_files import FileState
from counter import kinds
from inventory.models import clean_text
from lending.models import ImageOrigin, QuickCheckDraft, QuickCheckImage, QuickCheckList

MAX_POINTS = 5  # Issue #230: drei bis fünf je Art; mehr liest an der Theke niemand
MAX_LENGTH = 200
SIDES = ("good", "bad")

Points = list[dict[str, Any]]


class QuickCheckError(ValueError):
    """Eingabe abgewiesen; der Text ist für die Oberfläche."""


@dataclass(frozen=True)
class Upload:
    content: bytes
    name: str


@dataclass(frozen=True)
class Row:
    """Eine Zeile der Eingabe. Sie beginnt mit den Bildern des Punkts, der dort bisher stand."""

    text: str
    place: int = 0
    good: Upload | None = None
    bad: Upload | None = None
    drop_good: bool = False
    drop_bad: bool = False


@dataclass(frozen=True)
class State:
    """Was für eine Art gerade gilt und was entworfen ist."""

    kind: str
    label: str
    versions: list[QuickCheckList]  # neueste zuerst
    draft: QuickCheckDraft | None

    @property
    def current(self) -> QuickCheckList | None:
        return self.versions[0] if self.versions else None

    @property
    def released_points(self) -> Points:
        return list(self.current.points) if self.current else []

    @property
    def points(self) -> Points:
        """Womit das Bearbeiten beginnt: der Entwurf, sonst die geltende Fassung."""
        return list(self.draft.points) if self.draft else self.released_points

    @property
    def token(self) -> str:
        number = self.current.number if self.current else 0
        # Mit der Nummer des Entwurfs: Verworfen und neu angelegt beginnt `revision` wieder bei 1.
        draft = f"{self.draft.pk}.{self.draft.revision}" if self.draft else "0"
        return f"{number}-{draft}"


def state(code: str) -> State | None:
    """Stand zu einem Kürzel; auch zu einem, das nicht mehr in den Theke-Einstellungen steht."""
    code = code.upper()
    kind = kinds.by_code(code)
    versions = list(QuickCheckList.objects.filter(kind=code).select_related("actor", "drafted_by"))
    draft = QuickCheckDraft.objects.filter(kind=code).select_related("actor").first()
    if kind is None and not versions:
        return None
    return State(code, kind.label if kind else versions[0].label, versions, draft)


def states() -> list[State]:
    """Alle Arten der Theke-Einstellungen, danach frühere Arten, die noch Punkte haben."""
    versions: dict[str, list[QuickCheckList]] = {}
    for version in QuickCheckList.objects.select_related("actor"):
        versions.setdefault(version.kind, []).append(version)
    drafts = {draft.kind: draft for draft in QuickCheckDraft.objects.select_related("actor")}
    rows = [
        State(kind.code, kind.label, versions.pop(kind.code, []), drafts.get(kind.code))
        for kind in kinds.all_kinds()
    ]
    left = [
        State(code, found[0].label, found, drafts.get(code))
        for code, found in sorted(versions.items())
        if found[0].points or code in drafts
    ]
    return rows + left


# --- Entwerfen ---


def _fresh(code: str, token: str) -> State:
    """Stand unter der Sperre der Kette; abgewiesen, wenn er nicht mehr zur offenen Seite passt."""
    chain.lock()
    found = state(code)
    if found is None:
        raise QuickCheckError("Diese Art gibt es nicht.")
    if found.token != token:
        raise QuickCheckError(
            "Inzwischen hat jemand anderes den Entwurf oder die Fassung geändert. Es ist nichts "
            "gespeichert; bitte den neuen Stand ansehen und noch einmal beginnen."
        )
    return found


def _prepare(upload: Upload | None) -> images.PreparedPhoto | None:
    if upload is None:
        return None
    try:
        return images.prepare(upload.content, upload.name)
    except images.ImageError as error:
        raise QuickCheckError(str(error)) from error


def _clean(rows: Sequence[Row]) -> list[tuple[int, Row]]:
    """Zeilen mit Text in der gewünschten Reihenfolge, je mit ihrer bisherigen Nummer."""
    found = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        text = clean_text(row.text)
        if not text:
            # Text geleert heißt: Punkt löschen, samt Bildern. Neue Bilder ohne Text sind ein
            # Versehen; still verwerfen wäre falsch.
            if row.good or row.bad:
                raise QuickCheckError(f"Punkt {index + 1}: Zum Bild fehlt der Text.")
            continue
        if len(text) > MAX_LENGTH:
            raise QuickCheckError(f"Punkt {index + 1}: höchstens {MAX_LENGTH} Zeichen.")
        if text.casefold() in seen:
            raise QuickCheckError(f"„{text}“ steht doppelt in der Liste.")
        seen.add(text.casefold())
        found.append((index, row))
    if len(found) > MAX_POINTS:
        raise QuickCheckError(f"Höchstens {MAX_POINTS} Kontrollpunkte je Art.")
    return sorted(found, key=lambda entry: entry[1].place)


@transaction.atomic
def save_draft(
    code: str,
    rows: Sequence[Row],
    *,
    token: str,
    origin: str = "",
    permission: str = "",
    actor: User | None,
) -> QuickCheckDraft | None:
    """Speichert den Entwurf; `None`, wenn sich nichts geändert hat.

    `origin` und `permission` gelten für alle Bilder, die gerade hochgeladen werden.
    """
    require(actor, Right.DRAFT_QUICK_CHECKS)
    found = _fresh(code, token)
    old = found.points
    entries = _clean(rows)
    permission = clean_text(permission)
    prepared = {
        (index, side): _prepare(getattr(row, side)) for index, row in entries for side in SIDES
    }
    if any(prepared.values()):
        if origin not in ImageOrigin.values:
            raise QuickCheckError("Bitte angeben, woher die neuen Bilder stammen.")
        if origin == ImageOrigin.PERMITTED and not permission:
            raise QuickCheckError("Bitte angeben, wer die Bilder erlaubt hat und wann.")
    points: Points = []
    for index, row in entries:
        point: dict[str, Any] = {"text": clean_text(row.text)}
        for side in SIDES:
            new = prepared[index, side]
            if new is not None:
                image = photo_files.save_new(
                    QuickCheckImage(
                        origin=origin,
                        permission=permission if origin == ImageOrigin.PERMITTED else "",
                        uploaded_by=actor,
                    ),
                    new,
                )
                point[side] = {"id": image.pk, "sha256": image.sha256}
            elif index < len(old) and not getattr(row, f"drop_{side}"):
                point[side] = old[index][side]
            else:
                point[side] = None
        points.append(point)
    if points == old:
        return None
    draft = found.draft
    if draft is None:
        draft = QuickCheckDraft.objects.create(kind=found.kind, points=points, actor=actor)
    else:
        draft.points, draft.actor, draft.at = points, actor, timezone.now()
        draft.revision += 1
        draft.save()
    _sweep(found.kind, old, points)
    return draft


@transaction.atomic
def discard_draft(code: str, *, token: str, actor: User | None) -> None:
    """Verwirft den Entwurf; die geltende Fassung bleibt."""
    require(actor, Right.DRAFT_QUICK_CHECKS)
    found = _fresh(code, token)
    if found.draft is None:
        raise QuickCheckError("Es gibt keinen Entwurf.")
    found.draft.delete()
    _sweep(found.kind, found.draft.points, [])


# --- Freigeben ---


@transaction.atomic
def release(code: str, *, token: str, actor: User | None) -> QuickCheckList:
    """Macht aus dem Entwurf die geltende Fassung; nur mit gültiger Sachkunde."""
    require(actor, Right.RELEASE_QUICK_CHECKS)
    found = _fresh(code, token)
    draft = found.draft
    if draft is None:
        raise QuickCheckError("Es gibt keinen Entwurf zum Freigeben.")
    if draft.points == found.released_points:
        raise QuickCheckError("Der Entwurf ist gleich der geltenden Fassung.")
    if problems := _image_problems(draft.points):
        raise QuickCheckError(
            f"{' '.join(problems)} Bitte das Bild im Entwurf entfernen oder neu hochladen."
        )
    version = QuickCheckList.objects.create(
        kind=found.kind,
        label=found.label,
        number=(found.current.number if found.current else 0) + 1,
        points=draft.points,
        actor=actor,
        drafted_by=draft.actor,
    )
    draft.delete()
    return version


# --- Bilder ---


def image_ids(points: Iterable[dict[str, Any]]) -> set[int]:
    return {point[side]["id"] for point in points for side in SIDES if point[side]}


def _released_ids(kind: str) -> set[int]:
    lists = QuickCheckList.objects.filter(kind=kind).values_list("points", flat=True)
    return {pk for points in lists for pk in image_ids(points)}


def _sweep(kind: str, before: Points, after: Points) -> None:
    """Löscht Bilder, die nur im alten Entwurf standen. Was je freigegeben wurde, bleibt."""
    gone = image_ids(before) - image_ids(after) - _released_ids(kind)
    photo_files.discard(QuickCheckImage.objects.filter(pk__in=gone))


def is_released(image: QuickCheckImage) -> bool:
    """Steht das Bild in einer freigegebenen Fassung?"""
    return any(
        QuickCheckList.objects.filter(points__contains=[{side: {"id": image.pk}}]).exists()
        for side in SIDES
    )


def _image_problems(points: Points) -> list[str]:
    """Bilder, deren Datei fehlt oder nicht zur Prüfsumme im Punkt passt."""
    found = QuickCheckImage.objects.in_bulk(image_ids(points))
    problems = []
    for number, point in enumerate(points, start=1):
        for side in SIDES:
            if not (entry := point[side]):
                continue
            image = found.get(entry["id"])
            if image is None:
                result = FileState.MISSING
            elif image.sha256 != entry["sha256"]:
                result = FileState.CHANGED
            else:
                result = photo_files.file_state(image)
            if result != FileState.INTACT:
                problems.append(f"Punkt {number}: Bild {entry['id']} {result.label}.")
    return problems


def check_files() -> tuple[int, list[str]]:
    """Für `kette_pruefen`: unveränderte Bilder freigegebener Fassungen und Befunde."""
    findings: list[str] = []
    checked: set[int] = set()
    for version in QuickCheckList.objects.order_by("pk"):
        problems = _image_problems(version.points)
        findings += [f"{version}, {problem}" for problem in problems]
        if not problems:
            checked |= image_ids(version.points)
    return len(checked), findings
