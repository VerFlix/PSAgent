"""Hinweise zur Datenqualität im Importbericht (#224 und #225, jeweils Teil 1).

Nichts davon hält den Import auf. Die Hinweise zeigen, was sich vor dem echten Import im
Altsystem leichter bereinigen lässt als danach in PSAgent:

- **Fehlende Angaben:** Herstellungsjahr und Datum des 1. Einsatzes. In PSAgent ändert beides nur,
  wer gültige Sachkunde hat; ohne sie lässt sich später keine Lebensdauer berechnen.
- **Ähnliche Schreibweisen** von Hersteller und Produktname. Verglichen wird vorsichtig: Ziffern
  und kurze Wörter müssen gleich sein, denn „Modell A5“ und „Modell B5“ sind verschiedene
  Produkte. Abkürzungen (z. B. Anfangsbuchstaben) erkennt der Vergleich nicht; dafür gibt es die
  Übersicht. Entscheiden muss immer ein Mensch.
- **EI ohne Art für die Theke:** Die Theke erkennt die Art eines Teils am Kürzel in der EI
  (`counter.kinds`).

Gezählt werden Teile im Bestand, auch solche, die der Import wegen ihrer EI ablehnt. So genügt ein
Durchgang. Der Bericht nennt Teile nur über Nummer und EI.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache

from counter import kinds

UNKNOWN = "ohne Angabe"
MIN_TYPO = 5  # kürzere Wörter unterscheiden sich oft nur in einem Buchstaben und sind doch andere
MIN_PREFIX = 3
UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})
LEGAL_FORMS = frozenset(
    {"ab", "ag", "as", "bv", "co", "corp", "ek", "gmbh", "inc", "kg", "llc", "ltd", "mbh", "ohg"}
    | {"oy", "sa", "sarl", "sas", "se", "sl", "spa", "srl", "ug"}
)

Tokens = tuple[str, ...]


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


@lru_cache(maxsize=4096)
def _tokens(text: str) -> Tokens:
    """Wörter und Zahlen ohne Groß-/Kleinschreibung, Satzzeichen und Akzente."""
    plain = unicodedata.normalize("NFC", text).casefold().translate(UMLAUTS)
    plain = "".join(c for c in unicodedata.normalize("NFKD", plain) if not unicodedata.combining(c))
    plain = re.sub(r"(?<=\b[^\W\d_])\.", "", plain)  # „S.p.A.“ ist ein Wort, „9.8“ sind zwei Zahlen
    return tuple(re.findall(r"[^\W_]+", plain))


def _join(tokens: Tokens) -> str:
    """Wörter ohne Leerzeichen („Testa 2“ = „Testa2“); zwischen Zahlen bleibt eine Trennung."""
    return re.sub(r"(?<=\d) (?=\d)", ".", " ".join(tokens)).replace(" ", "")


def _without_legal_form(tokens: Tokens) -> Tokens:
    end = len(tokens)
    while end and tokens[end - 1] in LEGAL_FORMS:
        end -= 1
    return tokens[:end] or tokens


def _distance(a: str, b: str) -> int:
    """Zahl der Tippfehler: Buchstabe zu viel, zu wenig, falsch oder zwei vertauscht."""
    before: list[int] = []
    previous = list(range(len(b) + 1))
    for i, char in enumerate(a, 1):
        current = [i]
        for j, other in enumerate(b, 1):
            cost = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (char != other))
            if i > 1 and j > 1 and char == b[j - 2] and other == a[i - 2]:
                cost = min(cost, before[j - 2] + 1)
            current.append(cost)
        before, previous = previous, current
    return previous[-1]


def _same_word(a: str, b: str) -> bool:
    if a == b:
        return True
    shorter = min(len(a), len(b))
    if shorter < MIN_TYPO or not (a.isalpha() and b.isalpha()):
        return False
    return _distance(a, b) <= (2 if shorter >= 8 else 1)


def _typo(a: Tokens, b: Tokens) -> bool:
    return len(a) == len(b) and all(_same_word(x, y) for x, y in zip(a, b, strict=True))


def _prefix(a: Tokens, b: Tokens) -> bool:
    short, long = sorted((a, b), key=len)
    return bool(short) and len(short[0]) >= MIN_PREFIX and long[: len(short)] == short


def _relation(a: str, b: str, core: Callable[[Tokens], Tokens], extra: str) -> str:
    """Worin sich zwei Schreibweisen unterscheiden; leer, wenn sie wohl Verschiedenes meinen."""
    if a.split() == b.split():
        return "nur Leerzeichen anders"
    left, right = _tokens(a), _tokens(b)
    if not left or not right:
        return ""
    if _join(left) == _join(right):
        return "andere Schreibweise"
    left, right = core(left), core(right)
    if _join(left) == _join(right):
        return extra
    return "vielleicht Tippfehler" if _typo(left, right) else ""


def _manufacturer_relation(a: str, b: str) -> str:
    found = _relation(a, b, _without_legal_form, "mit oder ohne Rechtsform")
    if not found and _prefix(_without_legal_form(_tokens(a)), _without_legal_form(_tokens(b))):
        return "kürzer oder länger"
    return found


def _model_relation(manufacturers: Iterable[str]) -> Callable[[str, str], str]:
    """Vergleich von Produktnamen; der Hersteller am Anfang des Namens zählt nicht mit."""
    names = {_without_legal_form(_tokens(name)) for name in manufacturers}
    longest_first = sorted(filter(None, names), key=len, reverse=True)

    def core(tokens: Tokens) -> Tokens:
        for name in longest_first:
            if tokens[: len(name)] == name and len(tokens) > len(name):
                return tokens[len(name) :]
        return tokens

    return lambda a, b: _relation(a, b, core, "mit oder ohne Hersteller im Namen")


def _groups(names: Iterable[str], relation: Callable[[str, str], str]) -> list[list[str]]:
    """Fasst ähnliche Namen zusammen, auch über eine dritte Schreibweise hinweg."""
    groups: list[list[str]] = []
    for name in names:
        near = [group for group in groups if any(relation(name, other) for other in group)]
        groups = [group for group in groups if group not in near]
        groups.append([*(other for group in near for other in group), name])
    return groups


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
    maker_groups = _groups(sorted(makers), _manufacturer_relation)
    lines = [
        _describe("Hersteller", group, makers, _manufacturer_relation)
        for group in maker_groups
        if len(group) > 1
    ]
    # Produktnamen nur innerhalb eines Herstellers vergleichen, über alle seine Schreibweisen.
    for group in maker_groups:
        usual = min(group, key=lambda name: (-len(makers[name]), name))
        own = [entry for name in group for entry in makers[name]]
        models = _by_name(own, lambda entry: entry.model_name)
        relation = _model_relation(group)
        lines += [
            _describe("Produktname", names, models, relation, maker=usual)
            for names in _groups(sorted(models), relation)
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
