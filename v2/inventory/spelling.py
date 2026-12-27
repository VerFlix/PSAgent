"""Ähnliche Schreibweisen von Hersteller und Produktname erkennen (#224).

Für den Importbericht (`legacy.quality`) und den Modellkatalog (`inventory.catalog`). Verglichen
wird vorsichtig: Ziffern und kurze Wörter müssen gleich sein, denn „Modell A5“ und „Modell B5“ sind
verschiedene Produkte. Abkürzungen (z. B. Anfangsbuchstaben) erkennt der Vergleich nicht. Ob
wirklich dasselbe gemeint ist, entscheidet immer ein Mensch.
"""

import re
import unicodedata
from collections.abc import Callable, Iterable
from functools import lru_cache

MIN_TYPO = 5  # kürzere Wörter unterscheiden sich oft nur in einem Buchstaben und sind doch andere
MIN_PREFIX = 3
UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})
LEGAL_FORMS = frozenset(
    {"ab", "ag", "as", "bv", "co", "corp", "ek", "gmbh", "inc", "kg", "llc", "ltd", "mbh", "ohg"}
    | {"oy", "sa", "sarl", "sas", "se", "sl", "spa", "srl", "ug"}
)

Tokens = tuple[str, ...]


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


def manufacturer_relation(a: str, b: str) -> str:
    found = _relation(a, b, _without_legal_form, "mit oder ohne Rechtsform")
    if not found and _prefix(_without_legal_form(_tokens(a)), _without_legal_form(_tokens(b))):
        return "kürzer oder länger"
    return found


def model_relation(manufacturers: Iterable[str]) -> Callable[[str, str], str]:
    """Vergleich von Produktnamen; der Hersteller am Anfang des Namens zählt nicht mit."""
    names = {_without_legal_form(_tokens(name)) for name in manufacturers}
    longest_first = sorted(filter(None, names), key=len, reverse=True)

    def core(tokens: Tokens) -> Tokens:
        for name in longest_first:
            if tokens[: len(name)] == name and len(tokens) > len(name):
                return tokens[len(name) :]
        return tokens

    return lambda a, b: _relation(a, b, core, "mit oder ohne Hersteller im Namen")


def groups[T](names: Iterable[T], relation: Callable[[T, T], str]) -> list[list[T]]:
    """Fasst Ähnliches zusammen, auch über eine dritte Schreibweise hinweg."""
    found: list[list[T]] = []
    for name in names:
        near = [group for group in found if any(relation(name, other) for other in group)]
        found = [group for group in found if group not in near]
        found.append([*(other for group in near for other in group), name])
    return found
