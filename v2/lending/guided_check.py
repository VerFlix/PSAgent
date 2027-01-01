"""Geführte Kurzkontrolle bei Ausgabe und Rückgabe (#230); gepflegt wird sie in `quick_checks`.

Festlegung (Felix, 01.01.2027): Pflicht für alle. Je Art erscheinen die Punkte einmal, auch bei
zwölf Gurten; ein Sammelknopf setzt die offenen Punkte einer Art auf „in Ordnung“. Teile ohne
hinterlegte Punkte brauchen weiter das Häkchen. Die Regel prüfen die Dienste (`lending.services`),
nicht nur die Seiten.

Antworten kommen als `{Fassung: {Punkt: Antwort}}`. Sie gelten nur für die Fassung, die jemand vor
sich hatte: Wird inzwischen eine neue freigegeben, sind deren Punkte unbeantwortet. „Beschädigt“ und
„unsicher“ (#234) führen in die Sperre eines Teils, „unsicher“ mit dem festen Grund dafür.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from django.db.models import prefetch_related_objects

from counter import kinds
from counter.config import Kind
from inventory.lock_reasons import FixedReason
from inventory.models import Part
from lending.models import LoanEvent, LoanQuickCheck, QuickCheckAnswer, QuickCheckList

Answers = Mapping[int, Mapping[int, str]]
FIELD = "kontrolle"
# Knöpfe „… sperren“ bei der Ausgabe, je Befund einer
REPORTS = {
    "beschaedigt": QuickCheckAnswer.DAMAGED,
    "unsicher": QuickCheckAnswer.UNSURE,
}


@dataclass(frozen=True)
class Point:
    """Ein Punkt, wie ihn die Seite braucht."""

    name: str  # Feldname
    text: str
    good: dict[str, Any] | None
    bad: dict[str, Any] | None
    answer: str


@dataclass(frozen=True)
class Block:
    """Die Kontrolle einer Art: eine Fassung und die Teile, für die sie gilt."""

    version: QuickCheckList
    parts: list[Part]
    answers: Mapping[int, str] = field(default_factory=dict)

    @property
    def points(self) -> list[Point]:
        return [
            Point(
                f"{FIELD}-{self.version.pk}-{index}",
                point["text"],
                point["good"],
                point["bad"],
                self.answers.get(index, ""),
            )
            for index, point in enumerate(self.version.points)
        ]

    def texts(self, answer: str) -> list[str]:
        """Die Texte der Punkte mit dieser Antwort; „“ steht für unbeantwortet."""
        return [point.text for point in self.points if point.answer == answer]

    @property
    def damaged(self) -> list[str]:
        return self.texts(QuickCheckAnswer.DAMAGED)

    @property
    def unsure(self) -> list[str]:
        return self.texts(QuickCheckAnswer.UNSURE)

    @property
    def findings(self) -> str:
        """„beschädigt“, „unsicher“ oder beides; leer, wenn nichts auffiel."""
        found = [answer.label for answer in REPORTS.values() if self.texts(answer)]
        return " und ".join(found)

    def result(self, lock: str) -> QuickCheckAnswer:
        """Was an einem gesperrten Teil festzuhalten ist; bei zwei Befunden zählt der Grund."""
        if self.unsure and (not self.damaged or lock.startswith(FixedReason.UNSURE)):
            return QuickCheckAnswer.UNSURE
        return QuickCheckAnswer.DAMAGED if self.damaged else QuickCheckAnswer.OK

    @property
    def open(self) -> list[str]:
        return self.texts("")


@dataclass(frozen=True)
class Check:
    """Was für eine Auswahl von Teilen zu kontrollieren ist."""

    blocks: list[Block]
    unguided: list[Part]  # ohne Punkte: dafür gilt das Häkchen

    @property
    def needs_tick(self) -> bool:
        """Ob es (auch) das Häkchen braucht: ohne Auswahl und für Teile ohne Punkte."""
        return bool(self.unguided) or not self.blocks

    def problem(self) -> str:
        """Welche Punkte noch offen sind; leer, wenn jeder beantwortet ist."""
        return " ".join(
            f"Kurzkontrolle {block.version.label}: Bitte jeden Punkt beantworten (offen: "
            f"{'; '.join(block.open)})."
            for block in self.blocks
            if block.open
        )

    def reported(self, post: Mapping[str, Any]) -> "Report | None":
        """Das gewählte Teil aus einem Knopf „… sperren“ (`<Fassung>:<Teil>`).

        Nur mit der passenden Antwort in diesem Block, nicht nach einer handgebauten Anfrage.
        """
        for name, answer in REPORTS.items():
            for block in self.blocks:
                for part in block.parts:
                    if block.texts(answer) and post.get(name) == f"{block.version.pk}:{part.pk}":
                        return Report(block, part, answer)
        return None

    def only_unsure(self, part: Part) -> bool:
        """Ob zu diesem Teil nur „unsicher“ geantwortet wurde, nirgends „beschädigt“."""
        own = [block for block in self.blocks if part in block.parts]
        return any(block.unsure for block in own) and not any(block.damaged for block in own)


@dataclass(frozen=True)
class Report:
    """Ein Teil, das nach der Kurzkontrolle gesperrt werden soll."""

    block: Block
    part: Part
    answer: QuickCheckAnswer

    @property
    def finding(self) -> str:
        return finding(self.block, self.answer)


def finding(block: Block, answer: QuickCheckAnswer) -> str:
    """Anfang des Sperrkommentars: die Punkte mit dieser Antwort."""
    return f"Kurzkontrolle: {'; '.join(block.texts(answer))}"


def _current() -> list[QuickCheckList]:
    """Die geltende Fassung je Art, ohne Arten mit leerer Liste; Reihenfolge wie an der Theke."""
    newest = QuickCheckList.objects.order_by("kind", "-number").distinct("kind")
    order = {kind.code: place for place, kind in enumerate(kinds.all_kinds())}
    return sorted(
        (version for version in newest if version.points),
        key=lambda version: (order.get(version.kind, len(order)), version.kind),
    )


def for_parts(parts: Sequence[Part], answers: Answers | None = None) -> Check:
    """Je Art ein Block. Ein System mit Gurt und Klettersteigset steht in beiden."""
    versions = _current()
    if not versions:
        return Check([], list(parts))
    prefetch_related_objects(list(parts), "components")
    blocks = []
    guided: set[int] = set()
    for version in versions:
        kind = Kind(version.kind, version.label)
        found = [part for part in parts if kinds.is_of(part, kind)]
        if found:
            blocks.append(Block(version, found, _valid(version, answers)))
            guided |= {part.pk for part in found}
    return Check(blocks, [part for part in parts if part.pk not in guided])


def _valid(version: QuickCheckList, answers: Answers | None) -> dict[int, str]:
    given = (answers or {}).get(version.pk, {})
    return {
        index: answer
        for index, answer in given.items()
        if 0 <= index < len(version.points) and answer in QuickCheckAnswer.values
    }


def _numbers(name: str) -> tuple[int, int] | None:
    """Fassung und Punkt aus dem Feldnamen `kontrolle-<Fassung>-<Punkt>`."""
    head, *numbers = name.split("-")
    if head != FIELD or len(numbers) != 2:
        return None
    if not all(number.isdecimal() and len(number) < 10 for number in numbers):
        return None
    return int(numbers[0]), int(numbers[1])


def is_field(name: str) -> bool:
    return _numbers(name) is not None


def read(entries: Iterable[tuple[str, Any]]) -> dict[int, dict[int, str]]:
    """Antworten aus den Feldern einer Seite; Unbekanntes fällt weg."""
    found: dict[int, dict[int, str]] = {}
    for name, value in entries:
        if (numbers := _numbers(name)) is not None:
            version, point = numbers
            found.setdefault(version, {})[point] = str(value)
    return found


def without(answers: Answers, settled: QuickCheckAnswer) -> dict[int, dict[int, str]]:
    """Nach dem Sperren: Der Befund galt dem gesperrten Teil, für die übrigen ist er offen."""
    return {
        version: {n: answer for n, answer in points.items() if answer != settled}
        for version, points in answers.items()
    }


def context(check: Check) -> dict[str, Any]:
    """Für `lending/_quick_check.html`."""
    return {
        "check_blocks": check.blocks,
        "check_total": len({part.pk for b in check.blocks for part in b.parts})
        + len(check.unguided),
        "show_tick": check.needs_tick,
        "tick_parts": check.unguided if check.blocks else [],
    }


def record(event: LoanEvent, check: Check, *, held: Mapping[int, str] | None = None) -> None:
    """Hält am Vorgang fest, welche Fassung galt; `held`: gesperrte Teile mit ihrem Kommentar."""
    part = event.loan.part
    for block in check.blocks:
        if part in block.parts:
            locked = held is not None and part.pk in held
            LoanQuickCheck.objects.create(
                event=event,
                version=block.version,
                answer=block.result(held[part.pk]) if held and locked else QuickCheckAnswer.OK,
            )
