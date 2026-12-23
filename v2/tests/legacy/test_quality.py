"""Hinweise zur Datenqualität im Importbericht (#224 und #225, jeweils Teil 1)."""

from datetime import date

import pytest
from django.test import override_settings

from legacy.quality import Entry, check_quality

pytestmark = pytest.mark.django_db


def entry(
    number: int, manufacturer: str = "Muster Alpin", model: str = "Testa", **kw: object
) -> Entry:
    values: dict[str, object] = {
        "item": f"Produkt #{number}",
        "position": None,
        "ei": f"DAV-HL-G-{number}",
        "manufacturer": manufacturer,
        "model_name": model,
        "year_of_manufacture": 2020,
        "first_use_date": date(2020, 5, 1),
        "no_ppe": False,
    }
    return Entry(**(values | kw))  # type: ignore[arg-type]


def manufacturers(*names: str) -> list[Entry]:
    """Der erste Name steht zweimal da und gilt damit als häufigste Schreibweise."""
    return [entry(i, name) for i, name in enumerate((names[0], *names), 1)]


def models(*names: str, manufacturer: str = "Muster Alpin") -> list[Entry]:
    return [entry(i, manufacturer, name) for i, name in enumerate((names[0], *names), 1)]


# --- Fehlende Angaben (#225) ---


def test_missing_year_and_first_use_are_listed_per_component() -> None:
    entries = [
        entry(1),
        entry(2, year_of_manufacture=None),
        entry(3, first_use_date=None),
        entry(4, year_of_manufacture=None, first_use_date=None),
        entry(5, item="System #5", position=2, first_use_date=None),
    ]

    assert check_quality(entries).missing == [
        "Produkt #2 (EI DAV-HL-G-2): Herstellungsjahr",
        "Produkt #3 (EI DAV-HL-G-3): Datum 1. Einsatz",
        "Produkt #4 (EI DAV-HL-G-4): Herstellungsjahr, Datum 1. Einsatz",
        "System #5, Bauteil 2 (EI DAV-HL-G-5): Datum 1. Einsatz",
    ]


def test_missing_details_do_not_matter_without_ppe() -> None:
    result = check_quality([entry(1, year_of_manufacture=None, no_ppe=True)])

    assert result.missing == []


def test_component_without_ei_is_named_by_number() -> None:
    result = check_quality([entry(1, ei="", year_of_manufacture=None)])

    assert result.missing == ["Produkt #1: Herstellungsjahr"]


# --- Ähnliche Schreibweisen (#224) ---


@pytest.mark.parametrize(
    ("usual", "other", "reason"),
    [
        ("Muster Alpin", "Muster  Alpin", "nur Leerzeichen anders"),
        ("Muster Alpin", "MUSTER ALPIN", "andere Schreibweise"),
        ("Muster Alpin", "Muster-Alpin", "andere Schreibweise"),
        ("Muster Alpin", "MusterAlpin", "andere Schreibweise"),
        ("Müster", "Muester", "andere Schreibweise"),
        ("Muster Alpin", "Muster Alpin GmbH & Co. KG", "mit oder ohne Rechtsform"),
        ("Muster Alpin", "Muster Alpin S.p.A.", "mit oder ohne Rechtsform"),
        ("Muster Alpin", "Mutser Alpin", "vielleicht Tippfehler"),
        ("Muster Alpin", "Muster Alpine", "vielleicht Tippfehler"),
        ("Muster Alpin", "Muster", "kürzer oder länger"),
        ("Muster Alpin", "Muster Alpin Sport", "kürzer oder länger"),
    ],
)
def test_similar_manufacturers(usual: str, other: str, reason: str) -> None:
    [line] = check_quality(manufacturers(usual, other)).spellings

    shown = " ".join(other.split())
    assert line == (
        f"Hersteller „{usual}“ (2 Bauteile), ähnlich:\n"
        f"  - „{shown}“ (1 Bauteil), {reason}: Produkt #3 (EI DAV-HL-G-3)"
    )


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Muster Alpin", "Testwerk Outdoor"),
        ("Alpa", "Alpo"),  # zu kurz für einen sicheren Tippfehler
        ("Muster Alpin", ""),  # fehlt, ist aber keine andere Schreibweise
        ("Muster Alpin", "GmbH"),
        ("Muster Alpin", "?"),
    ],
)
def test_different_manufacturers_are_not_reported(one: str, other: str) -> None:
    assert check_quality(manufacturers(one, other)).spellings == []


@pytest.mark.parametrize(
    ("usual", "other", "reason"),
    [
        ("Testa Pro", "TESTA pro", "andere Schreibweise"),
        ("Testa 2", "Testa2", "andere Schreibweise"),
        ("Seil 9,8", "Seil 9.8", "andere Schreibweise"),
        ("Testa Pro", "Muster Alpin Testa Pro", "mit oder ohne Hersteller im Namen"),
        ("Testament", "Testamemt", "vielleicht Tippfehler"),
    ],
)
def test_similar_models_of_one_manufacturer(usual: str, other: str, reason: str) -> None:
    [line] = check_quality(models(usual, other)).spellings

    assert line == (
        f"Produktname „{usual}“ von „Muster Alpin“ (2 Bauteile), ähnlich:\n"
        f"  - „{other}“ (1 Bauteil), {reason}: Produkt #3 (EI DAV-HL-G-3)"
    )


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Testmodell A5", "Testmodell B5"),
        ("Testmodell A5", "Testmodell A6"),
        ("Testa", "Testa Pro"),  # bei Modellen ist der Zusatz meist ein anderes Produkt
        ("Seil 9.8", "Seil 98"),
        ("Testa S", "Testa M"),
    ],
)
def test_different_models_are_not_reported(one: str, other: str) -> None:
    assert check_quality(models(one, other)).spellings == []


def test_same_model_name_of_two_manufacturers_is_not_similar() -> None:
    entries = [entry(1, "Muster Alpin", "Testa"), entry(2, "Testwerk Outdoor", "TESTA")]

    assert check_quality(entries).spellings == []


def test_models_are_compared_across_spellings_of_the_manufacturer() -> None:
    """Sonst fiele „TESTA“ von „MUSTER ALPIN“ erst nach dem nächsten Probelauf auf."""
    entries = [entry(1), entry(2), entry(3, "MUSTER ALPIN", "TESTA")]

    lines = check_quality(entries).spellings

    assert [line.split(" ", 1)[0] for line in lines] == ["Hersteller", "Produktname"]


def test_spellings_of_one_name_are_one_entry() -> None:
    entries = manufacturers("Muster Alpin", "MUSTER ALPIN", "Muster Alpin GmbH", "Muster Alpine")

    [line] = check_quality(entries).spellings

    assert line.count("\n  - ") == 3


# --- Art für die Theke (#224) ---


def test_unknown_kinds_are_listed_per_part() -> None:
    entries = [
        entry(1),
        entry(2, ei="TST-0002"),
        entry(3, ei="DAV-HL-XY-3"),
        entry(4, ei=""),  # lehnt der Import ohnehin ab
        entry(5, item="System #5", position=1, ei="TST-5-1"),
        entry(5, item="System #5", position=2, ei="TST-5-2"),
        # Die Theke findet ein System über jedes seiner Bauteile.
        entry(6, item="System #6", position=1, ei="TST-6-1"),
        entry(6, item="System #6", position=2, ei="DAV-HL-H-6"),
    ]

    assert check_quality(entries).unknown_kinds == [
        "Produkt #2 (EI TST-0002)",
        "Produkt #3 (EI DAV-HL-XY-3): Kürzel XY steht nicht in den Theke-Einstellungen",
        "System #5 (EI TST-5-1, TST-5-2)",
    ]


@override_settings(PSAGENT_EI_PREFIX="SEK-")
def test_kinds_follow_the_configured_prefix() -> None:
    result = check_quality([entry(1), entry(2, ei="SEK-G-2")])

    assert result.unknown_kinds == ["Produkt #1 (EI DAV-HL-G-1)"]
    assert "`SEK-<Kürzel>-<Nummer>`" in "\n".join(result.lines())


# --- Übersicht und Darstellung ---


def test_overview_counts_models_per_manufacturer() -> None:
    entries = [
        entry(1, "Testwerk Outdoor", "Zeta"),
        entry(2, "Muster Alpin", "Testa"),
        entry(3, "Muster Alpin", "Testa"),
        entry(4, "Muster Alpin", ""),
        entry(5, "", "Testa"),
    ]

    assert check_quality(entries).overview == [
        ("Muster Alpin", 3, "Testa (2), ohne Angabe (1)"),
        ("Testwerk Outdoor", 1, "Zeta (1)"),
        ("ohne Angabe", 1, "Testa (1)"),
    ]


def test_free_text_does_not_break_the_report() -> None:
    """Freitext aus dem Altsystem darf keine Zeilen und Tabellenspalten erzeugen."""
    lines = check_quality([entry(1, "Muster | Alpin", "Testa\n## Falle")]).lines()

    assert "| Muster \\| Alpin | 1 | Testa ## Falle (1) |" in lines
    assert not any(line.startswith("## Falle") for line in lines)


@pytest.mark.parametrize("name", ["Muster {} Alpin", "Muster {0.item} Alpin", "Muster { Alpin"])
def test_braces_in_names_are_plain_text(name: str) -> None:
    """Namen aus dem Altsystem sind nie Formatvorlagen; der Import darf daran nicht scheitern."""
    [maker] = check_quality(manufacturers(name, name.upper())).spellings
    [model] = check_quality(models("Testa {} Pro", "TESTA {} Pro", manufacturer=name)).spellings

    assert maker.startswith(f"Hersteller „{name}“ (2 Bauteile), ähnlich:")
    assert model.startswith(f"Produktname „Testa {{}} Pro“ von „{name}“ (2 Bauteile), ähnlich:")


def test_empty_stock_says_none() -> None:
    text = "\n".join(check_quality([]).lines())

    assert "### Fehlende Angaben (0)" in text
    assert "### Ähnliche Schreibweisen (0)" in text
    assert "### EI ohne Art für die Theke (0)" in text
    assert text.count("keine") >= 3
