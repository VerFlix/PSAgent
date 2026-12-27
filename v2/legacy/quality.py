"""Hinweise zur Datenqualität im Importbericht (#224 und #225, jeweils Teil 1).

Nichts davon hält den Import auf. Die Hinweise zeigen, was sich vor dem echten Import im
Altsystem leichter bereinigen lässt als danach in PSAgent:

- **Fehlende Angaben:** Herstellungsjahr und Datum des 1. Einsatzes. In PSAgent ändert beides nur,
  wer gültige Sachkunde hat; ohne sie lässt sich später keine Lebensdauer berechnen.
- **Ähnliche Schreibweisen** von Hersteller und Produktname, vorsichtig verglichen
  (`inventory.spelling`). Was der Vergleich nicht erkennt, zeigt die Übersicht. Entscheiden muss
  immer ein Mensch.
- **EI ohne Art für die Theke:** Die Theke erkennt die Art eines Teils am Kürzel in der EI
  (`counter.kinds`).

Gezählt werden Teile im Bestand, auch solche, die der Import wegen ihrer EI ablehnt. So genügt ein
Durchgang. Der Bericht nennt Teile nur über Nummer und EI.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date

from counter import kinds
from inventory.spelling import groups, manufacturer_relation, model_relation

UNKNOWN = "ohne Angabe"


@dataclass(frozen=True)
class Entry:
    """Ein Bauteil im Bestand, mit den Werten, die der Import übernehmen würde."""

    item: str  # „Produkt #12“ oder „System #3“
    position: int | None  # Nummer des Bauteils im System, bei Produkten None
    ei: str
    manufacturer: str
    model_name: str
    year_of_manufacture: int | None
    first_use_date: date | None
    no_ppe: bool

    @property
    def ref(self) -> str:
        where = self.item if self.position is None else f"{self.item}, Bauteil {self.position}"
        return f"{where} (EI {_plain(self.ei)})" if self.ei else where


@dataclass
class Quality:
    """Hinweise eines Laufs. Enthält keine Personendaten."""

    missing: list[str] = field(default_factory=list)
    spellings: list[str] = field(default_factory=list)
    unknown_kinds: list[str] = field(default_factory=list)
    known_codes: list[str] = field(default_factory=list)
    overview: list[tuple[str, int, str]] = field(default_factory=list)

    def lines(self) -> list[str]:
        lines = [
            "## Hinweise zur Datenqualität",
            "",
            "Diese Punkte halten den Import nicht auf. Im Altsystem lassen sie sich leichter "
            "bereinigen als später in PSAgent. Aufgeführt sind Teile im Bestand, auch abgelehnte, "
            "aber keine ausgesonderten.",
        ]
        for heading, hint, entries in (
            (
                "Fehlende Angaben",
                "Leer oder ungültig. In PSAgent darf sie nur ergänzen, wer gültige Sachkunde hat. "
                "Teile mit „keine PSA“ stehen hier nicht.",
                self.missing,
            ),
            (
                "Ähnliche Schreibweisen",
                "Vielleicht ist dasselbe gemeint; bitte selbst entscheiden. Abkürzungen erkennt "
                "der Vergleich nicht, sie fallen nur in der Übersicht unten auf.",
                self.spellings,
            ),
            (
                "EI ohne Art für die Theke",
                f"Die Theke erwartet `{kinds.ei_prefix()}<Kürzel>-<Nummer>` mit einem Kürzel aus "
                f"{', '.join(self.known_codes) or 'den Theke-Einstellungen'}. Andere Teile gibt "
                "sie nur über „Anderes Teil“ aus. Die EI nur ändern, wenn sie auch am Teil selbst "
                "anders steht; fehlt ein Kürzel, gehört es in die Theke-Einstellungen.",
                self.unknown_kinds,
            ),
        ):
            lines += ["", f"### {heading} ({len(entries)})", "", hint, ""]
            lines += [f"- {entry}" for entry in entries] or ["keine"]
        lines += ["", "### Hersteller und Produktnamen", ""]
        if not self.overview:
            return [*lines, "keine"]
        lines += ["| Hersteller | Bauteile | Produktnamen (Anzahl) |", "| --- | ---: | --- |"]
        lines += [f"| {_cell(name)} | {n} | {_cell(models)} |" for name, n, models in self.overview]
        return lines


def check_quality(entries: Sequence[Entry]) -> Quality:
    """Prüft alle Bauteile im Bestand; die Reihenfolge der Einträge bleibt im Bericht erhalten."""
    known = [kind.code for kind in kinds.all_kinds()]
    return Quality(
        missing=_missing(entries),
        spellings=_spellings(entries),
        unknown_kinds=_unknown_kinds(entries, known),
        known_codes=known,
        overview=_overview(entries),
    )


# --- Fehlende Angaben ---


def _missing(entries: Iterable[Entry]) -> list[str]:
    lines = []
    for entry in entries:
        gaps = []
        if entry.year_of_manufacture is None:
            gaps.append("Herstellungsjahr")
        if entry.first_use_date is None:
            gaps.append("Datum 1. Einsatz")
        if gaps and not entry.no_ppe:
            lines.append(f"{entry.ref}: {', '.join(gaps)}")
    return lines


# --- Art für die Theke ---


def _unknown_kinds(entries: Iterable[Entry], known: Sequence[str]) -> list[str]:
    """Teile, bei denen kein Bauteil eine bekannte Art hat; so sucht auch die Theke."""
    eis: dict[str, list[str]] = {}
    for entry in entries:
        if entry.ei:
            eis.setdefault(entry.item, []).append(_plain(entry.ei))
    lines = []
    for item, own in eis.items():
        codes = [code for code in map(kinds.code_of, own) if code]
        if any(code in known for code in codes):
            continue
        line = f"{item} (EI {', '.join(own)})"
        if codes:
            line += f": Kürzel {', '.join(sorted(set(codes)))} steht nicht in den "
            line += "Theke-Einstellungen"
        lines.append(line)
    return lines


# --- Schreibweisen ---


def _describe(
    what: str,
    group: list[str],
    uses: dict[str, list[Entry]],
    relation: Callable[[str, str], str],
    maker: str = "",
) -> str:
    """Häufigste Schreibweise zuerst, darunter jede andere mit ihren Teilen."""
    usual, *others = sorted(group, key=lambda name: (-len(uses[name]), name))
    origin = f" von {_quote(maker)}" if maker else ""
    lines = [f"{what} {_quote(usual)}{origin} ({_amount(len(uses[usual]))}), ähnlich:"]
    for name in others:
        reason = relation(usual, name) or "ähnlich einer anderen Schreibweise hier"
        refs = ", ".join(entry.ref for entry in uses[name])
        lines.append(f"  - {_quote(name)} ({_amount(len(uses[name]))}), {reason}: {refs}")
    return "\n".join(lines)


def _by_name(entries: Iterable[Entry], name: Callable[[Entry], str]) -> dict[str, list[Entry]]:
    uses: dict[str, list[Entry]] = {}
    for entry in entries:
        if name(entry):
            uses.setdefault(name(entry), []).append(entry)
    return uses


def _spellings(entries: Sequence[Entry]) -> list[str]:
    makers = _by_name(entries, lambda entry: entry.manufacturer)
    maker_groups = groups(sorted(makers), manufacturer_relation)
    lines = [
        _describe("Hersteller", group, makers, manufacturer_relation)
        for group in maker_groups
        if len(group) > 1
    ]
    # Produktnamen nur innerhalb eines Herstellers vergleichen, über alle seine Schreibweisen.
    for group in maker_groups:
        usual = min(group, key=lambda name: (-len(makers[name]), name))
        own = [entry for name in group for entry in makers[name]]
        models = _by_name(own, lambda entry: entry.model_name)
        relation = model_relation(group)
        lines += [
            _describe("Produktname", names, models, relation, maker=usual)
            for names in groups(sorted(models), relation)
            if len(names) > 1
        ]
    return lines


# --- Übersicht und Darstellung ---


def _overview(entries: Iterable[Entry]) -> list[tuple[str, int, str]]:
    """Je Hersteller die Zahl der Bauteile und seine Produktnamen; ohne Angabe steht am Ende."""
    makers: dict[str, Counter[str]] = {}
    for entry in entries:
        makers.setdefault(entry.manufacturer, Counter())[entry.model_name] += 1

    def order(name: str) -> tuple[bool, str, str]:
        return (not name, name.casefold(), name)

    return [
        (
            _plain(maker) or UNKNOWN,
            models.total(),
            ", ".join(f"{_plain(m) or UNKNOWN} ({models[m]})" for m in sorted(models, key=order)),
        )
        for maker, models in sorted(makers.items(), key=lambda pair: order(pair[0]))
    ]


def _plain(text: str) -> str:
    return " ".join(text.split())


def _quote(text: str) -> str:
    return f"„{_plain(text)}“"


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _amount(count: int) -> str:
    return "1 Bauteil" if count == 1 else f"{count} Bauteile"
