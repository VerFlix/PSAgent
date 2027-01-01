"""Prüfpunkte bei der Prüfung: Antworten, Prüfsumme (Format 4), Protokoll (#235).

Nur künstliche Punkte. Festlegungen (Felix, 01.01.2027): jeder Punkt braucht eine Antwort, auslassen
geht mit Begründung; der Kommentar steht am Punkt; im System stehen die Punkte je Art einmal.
"""

import json
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse
from psagent_signieren import check as offline
from pypdf import PdfReader

from accounts.models import QualificationRevocation, User
from inspections import checkpoints, protocol, reports, services
from inspections.checkpoints import Answer
from inspections.models import (
    CheckPointList,
    InspectionResult,
    InspectionRound,
    Outcome,
    ResultCheck,
    RoundProtocol,
    RoundState,
    SignedProtocol,
)
from inspections.services import InspectionError
from inventory.models import Part
from inventory.services import create_system
from tests.helpers import make_photo, tamper
from tests.inspections.conftest import MakePart, in_days
from tests.inspections.test_content_format import kette_pruefen
from tests.signing import _environment, sign, signing_environment

pytestmark = pytest.mark.django_db
POINTS = ["Testpunkt Nähte", "Testpunkt Schnallen", "Testpunkt Schild", "Testpunkt Band"]


@pytest.fixture(autouse=True)
def media(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path


def publish(points: list[str], kind: str = "G") -> CheckPointList:
    target = checkpoints.for_kind(kind)
    assert target is not None
    versions = target.versions()
    saved = checkpoints.save(
        target, points, based_on=versions[0].number if versions else 0, actor=None
    )
    assert saved is not None
    return saved


@pytest.fixture
def harness(make_part: MakePart) -> Part:
    publish(POINTS)
    return make_part(ei="DAV-HL-G-1", manufacturer="Beispiel Alpin", model_name="Testgurt")


def answers(part: Part, *given: Answer) -> dict[str, Answer]:
    """Antworten in der Reihenfolge der Punkte; ohne Angabe „in Ordnung“."""
    points = checkpoints.points_for(part)
    filled = [*given, *[Answer("ok")] * (len(points) - len(given))]
    return {point.key: answer for point, answer in zip(points, filled, strict=True)}


ALL_STATES = (
    Answer("ok", "ohne Belang"),
    Answer("conspicuous", " Faden steht ab "),
    Answer("na"),
    Answer("skipped", "Lupe fehlt"),
)


def record(round_: InspectionRound, part: Part, *given: Answer) -> InspectionResult:
    assert round_.inspector is not None
    return services.set_result(
        round_,
        part,
        Outcome.PASSED,
        actor=round_.inspector,
        next_due=in_days(365),
        answers=answers(part, *given),
    )


def signed(inspector: User, part: Part, *given: Answer) -> SignedProtocol:
    round_ = services.start_round(actor=inspector)
    record(round_, part, *given)
    services.close_round(round_, actor=inspector)
    sign(round_, actor=inspector)
    return SignedProtocol.objects.get(round=round_)


def check(entry: SignedProtocol) -> reports.CheckResult:
    with signing_environment():
        return reports.check(entry)


def text_of(round_: InspectionRound) -> str:
    pages = PdfReader(BytesIO(bytes(RoundProtocol.objects.get(round=round_).pdf))).pages
    return " ".join(" ".join(page.extract_text().split()) for page in pages)


# --- Welche Punkte gelten ---


def texts(part: Part) -> list[str]:
    return [point.text for point in checkpoints.points_for(part)]


def test_model_adds_its_own_points(harness: Part, make_part: MakePart) -> None:
    model = harness.components.get().equipment_model
    assert model is not None
    checkpoints.save(checkpoints.for_model(model), ["Testpunkt Modell"], based_on=0, actor=None)

    assert texts(harness) == [*POINTS, "Testpunkt Modell"]
    assert texts(make_part(ei="DAV-HL-G-2")) == POINTS
    assert texts(make_part(ei="ANDERS-1")) == []


def test_system_shows_the_points_of_a_kind_once(db: None) -> None:
    publish(["Testpunkt Gurt"])
    publish(["Testpunkt Seil"], "S")
    part = create_system(
        "Testsystem",
        [
            {"designation": "Seil", "ei": "DAV-HL-S-1"},
            {"designation": "Gurt", "ei": "DAV-HL-G-1"},
            {"designation": "Seil", "ei": "DAV-HL-S-2"},
        ],
    )

    assert texts(part) == ["Testpunkt Seil", "Testpunkt Gurt"]


# --- Antworten ---


def test_answers_are_kept_with_the_wording(harness: Part, inspector: User) -> None:
    result = record(services.start_round(actor=inspector), harness, *ALL_STATES)

    assert [(c.position, c.text, c.state, c.comment) for c in result.checks.all()] == [
        (1, POINTS[0], "ok", ""),
        (2, POINTS[1], "conspicuous", "Faden steht ab"),
        (3, POINTS[2], "na", ""),
        (4, POINTS[3], "skipped", "Lupe fehlt"),
    ]
    # Das Gesamtergebnis setzt der Mensch: „auffällig“ und „in Ordnung“ passen zusammen.
    assert result.outcome == Outcome.PASSED


@pytest.mark.parametrize(
    ("given", "reason"),
    [
        ({}, "„Testpunkt Nähte“ fehlt die Antwort"),
        ({0: Answer("unbekannt")}, "„Testpunkt Nähte“ fehlt die Antwort"),
        ({0: Answer("conspicuous", "  ")}, "braucht einen Kommentar"),
        ({0: Answer("skipped")}, "braucht eine Begründung"),
        ({0: Answer("conspicuous", "x" * 501)}, "höchstens 500 Zeichen"),
        ({0: Answer("conspicuous", "a\x00b")}, "unzulässige Zeichen"),
    ],
)
def test_incomplete_answers_are_refused(
    given: dict[int, Answer], reason: str, harness: Part, inspector: User
) -> None:
    round_ = services.start_round(actor=inspector)
    points = checkpoints.points_for(harness)

    with pytest.raises(InspectionError, match=reason):
        services.record_result(
            round_,
            harness,
            Outcome.PASSED,
            actor=inspector,
            next_due=in_days(365),
            answers={points[index].key: answer for index, answer in given.items()},
        )

    assert not InspectionResult.objects.exists()


def test_answers_to_an_old_version_are_refused(harness: Part, inspector: User) -> None:
    round_ = services.start_round(actor=inspector)
    old = answers(harness)
    publish(["Testpunkt neu"])

    with pytest.raises(InspectionError, match="inzwischen geändert"):
        services.record_result(
            round_, harness, Outcome.PASSED, actor=inspector, next_due=in_days(9), answers=old
        )


def test_correction_answers_the_points_again(harness: Part, inspector: User) -> None:
    round_ = services.start_round(actor=inspector)
    first = record(round_, harness)
    second = record(round_, harness, Answer("conspicuous", "doch etwas"))

    assert [result.pk for result in round_.current_results()] == [second.pk]
    assert first.checks.count() == second.checks.count() == len(POINTS)


def test_legacy_and_paper_rounds_need_no_answers(harness: Part) -> None:
    round_ = services.start_round(actor=None, inspector_name="Testperson Alt")

    services.record_result(round_, harness, Outcome.PASSED, actor=None, next_due=in_days(9))

    assert not ResultCheck.objects.exists()


def test_lost_qualification_is_refused(harness: Part, inspector: User) -> None:
    round_ = services.start_round(actor=inspector)
    QualificationRevocation.objects.create(
        qualification=inspector.qualifications.get(), reason="Widerruf (Testdaten)"
    )

    with pytest.raises(PermissionDenied):
        record(round_, harness)

    assert not ResultCheck.objects.exists()


# --- Prüfsumme, Protokoll, Signatur ---


@pytest.mark.parametrize("photo", [False, True])
def test_round_with_checks_has_format_4_and_can_be_signed(
    photo: bool, harness: Part, inspector: User
) -> None:
    round_ = services.start_round(actor=inspector)
    services.collect(round_, harness, actor=inspector)
    if photo:
        services.add_photo(round_, harness, make_photo(), "f.jpg", actor=inspector)
    record(round_, harness, *ALL_STATES)
    services.close_round(round_, actor=inspector)
    content = json.loads(services.round_content(round_))
    anchor = protocol.read_anchor(bytes(RoundProtocol.objects.get(round=round_).pdf))

    sign(round_, actor=inspector)

    assert content["format"] == 4
    assert anchor is not None and anchor.content_format == 4
    [result] = content["results"]
    assert len(result["photos"]) == photo
    assert [(c["text"], c["state"], c["comment"]) for c in result["checks"]][1] == (
        POINTS[1],
        "conspicuous",
        "Faden steht ab",
    )
    assert round_.state() == RoundState.SIGNED
    checked = check(SignedProtocol.objects.get(round=round_))
    assert (checked.verdict, checked.findings) == (reports.Verdict.UNCHANGED, [])


def test_both_tools_accept_a_report_with_checks(harness: Part, inspector: User) -> None:
    """Prüfwerkzeug auf dem Server und `signieren pruefen` ohne Datenbank."""
    entry = signed(inspector, harness, *ALL_STATES)

    code, text = kette_pruefen()
    offline_result = offline.check(
        bytes(entry.pdf),
        tsa_roots=offline.read_tsa_roots(_environment()[3]),
        fingerprints={entry.certificate.sha256},
    )

    assert code == 0, text
    assert offline_result.verdict == offline.UNCHANGED


def test_protocol_names_every_point(harness: Part, inspector: User) -> None:
    entry = signed(inspector, harness, *ALL_STATES)

    text = text_of(entry.round)

    assert "Prüfpunkte Klettergurt, Fassung 1" in text
    assert "Testpunkt Nähte in Ordnung" in text
    assert "Testpunkt Schnallen auffällig Faden steht ab" in text
    assert "Testpunkt Schild nicht anwendbar" in text
    assert "Testpunkt Band nicht geprüft Lupe fehlt" in text


def test_long_list_loses_nothing_in_the_protocol(make_part: MakePart, inspector: User) -> None:
    """Ein Teil mit vielen Punkten ist länger als eine Seite; nichts darf abgeschnitten sein."""
    publish([f"Testpunkt {n:02d} {'lang ' * 30}" for n in range(checkpoints.MAX_POINTS)])
    part = make_part(ei="DAV-HL-G-1")
    given = [Answer("conspicuous", f"Befund{n:02d} " + "Wort " * 90) for n in range(20)]
    round_ = services.start_round(actor=inspector)
    record(round_, part, *given)
    services.close_round(round_, actor=inspector)

    text = text_of(round_)

    assert all(f"Testpunkt {n:02d}" in text and f"Befund{n:02d}" in text for n in range(20))
    assert "Ergebnis: in Ordnung" in text
    sign(round_, actor=inspector)


def test_later_changes_to_the_list_leave_old_reports_alone(harness: Part, inspector: User) -> None:
    entry = signed(inspector, harness)
    before = services.round_content(entry.round)

    publish(["Testpunkt ganz anders"])

    assert services.round_content(entry.round) == before
    assert [c.text for c in entry.round.results.get().checks.all()] == POINTS
    assert check(entry).verdict == reports.Verdict.UNCHANGED


def test_round_recorded_before_the_first_list_stays_in_format_2(
    make_part: MakePart, inspector: User
) -> None:
    """In der offenen Runde erfasst, dann kam die Liste: Es gilt der Stand bei der Prüfung."""
    part = make_part(ei="DAV-HL-G-1")
    round_ = services.start_round(actor=inspector)
    record(round_, part)
    publish(POINTS)

    services.close_round(round_, actor=inspector)

    assert json.loads(services.round_content(round_))["format"] == 2
    sign(round_, actor=inspector)


@pytest.mark.parametrize(
    ("table", "sql"),
    [
        ("inspections_resultcheck", "UPDATE {} SET state = 'ok', comment = ''"),
        ("inspections_resultcheck", "UPDATE {} SET text = 'harmlos' WHERE position = 2"),
        ("inspections_resultcheck", "DELETE FROM {} WHERE position = 2"),
        ("inspections_resultcheck", "DELETE FROM {}"),
    ],
)
def test_manipulated_answers_are_found(
    table: str, sql: str, harness: Part, inspector: User
) -> None:
    entry = signed(inspector, harness, *ALL_STATES)

    tamper(table, sql.format(table))

    assert "Die Ergebnisse der Runde passen nicht mehr zum Abschluss." in check(entry).findings


def test_manipulated_version_is_found(harness: Part, inspector: User) -> None:
    entry = signed(inspector, harness)

    tamper("inspections_checkpointlist", "UPDATE inspections_checkpointlist SET label = 'Helm'")

    assert any("CheckPointList" in finding for finding in check(entry).findings)


@pytest.mark.parametrize("statement", ["UPDATE {} SET comment = 'x'", "DELETE FROM {}"])
def test_answers_are_append_only_in_the_database(
    statement: str, harness: Part, inspector: User
) -> None:
    record(services.start_round(actor=inspector), harness)

    with (
        pytest.raises(IntegrityError, match="nur zum Anhängen"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(statement.format("inspections_resultcheck"))


def test_database_demands_the_comment(harness: Part, inspector: User) -> None:
    result = record(services.start_round(actor=inspector), harness)
    source = CheckPointList.objects.get()

    with pytest.raises(IntegrityError, match="comment_required"), transaction.atomic():
        ResultCheck.objects.create(
            result=result, source=source, position=9, text="Testpunkt", state="conspicuous"
        )


# --- Im Browser ---

Post = Callable[..., Any]


def posted(part: Part, *given: Answer, **fields: str) -> dict[str, str]:
    data = {"outcome": "passed", "comment": "", "next_due": in_days(365).isoformat(), **fields}
    for key, answer in answers(part, *given).items():
        data[f"punkt-{key}"] = answer.state
        data[f"kommentar-{key}"] = answer.comment
    return data


def test_form_offers_every_point_without_preselection(
    harness: Part, inspector: User, client: Client
) -> None:
    round_ = services.start_round(actor=inspector)
    services.collect(round_, harness, actor=inspector)
    client.force_login(inspector)

    page = client.get(reverse("inspections:round_mode")).content.decode()

    assert all(f"<legend>{point}</legend>" in page for point in POINTS)
    assert " checked" not in page.split('class="checks"', 1)[1].split("</form>", 1)[0]


def test_part_without_points_looks_as_before(
    make_part: MakePart, inspector: User, client: Client
) -> None:
    services.collect(services.start_round(actor=inspector), make_part(), actor=inspector)
    client.force_login(inspector)

    assert 'class="checks"' not in client.get(reverse("inspections:round_mode")).content.decode()


def test_saving_and_changing_in_the_browser(harness: Part, inspector: User, client: Client) -> None:
    round_ = services.start_round(actor=inspector)
    services.collect(round_, harness, actor=inspector)
    client.force_login(inspector)
    url = reverse("inspections:round_result", args=[round_.pk, harness.pk])

    client.post(url, {"outcome": "passed", "next_due": in_days(365).isoformat()})
    assert not InspectionResult.objects.exists()  # von Hand gebaut, ohne Antworten
    client.post(url, posted(harness, *ALL_STATES))

    listed = client.get(reverse("inspections:round_mode"), {"ansicht": "liste"}).content.decode()
    again = client.get(reverse("inspections:round_mode"), {"teil": harness.pk}).content.decode()
    assert InspectionResult.objects.get().checks.count() == len(POINTS)
    assert "1 Prüfpunkt auffällig" in listed
    assert again.split('class="checks"', 1)[1].split("choices", 1)[0].count(" checked") == 4
    assert 'value="Faden steht ab"' in again


def test_report_shows_the_answers(harness: Part, inspector: User, client: Client) -> None:
    entry = signed(inspector, harness, *ALL_STATES)
    client.force_login(inspector)

    page = client.get(reverse("inspections:report_detail", args=[entry.round_id])).content.decode()

    assert "Prüfpunkte (4)" in page
    assert "Testpunkt Schnallen: <strong>auffällig</strong> – Faden steht ab" in page
