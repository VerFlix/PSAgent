"""Befundfotos zum Kommentar eines Prüfergebnisses (#219), von der Signatur abgedeckt.

Festlegungen (Felix, 23.12. und 27.12.2026):

- Ein Foto ist freiwillig und ersetzt nie den Kommentar.
- Solange die Runde offen ist, lassen sich Fotos hinzufügen und entfernen; danach nicht mehr.
- Im signierten Protokoll stehen nur die Prüfsummen, nicht die Bilder.
- Ist versehentlich eine Person zu sehen, löschen Admin oder PSA-Sachkundige die Bilddatei mit
  Pflichtgrund. Eintrag und Prüfsumme bleiben, der Prüfknopf nennt die Löschung als Hinweis.
"""

import hashlib
import json
from collections.abc import Iterator
from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import CommandError, call_command
from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from pypdf import PdfReader

from accounts.models import QualificationRevocation, Role, User
from core import photo_files
from core.photo_files import MAX_PHOTOS
from inspections import protocol, reports, services
from inspections.models import (
    InspectionRound,
    Outcome,
    ResultPhoto,
    ResultPhotoErasure,
    RoundPhoto,
    RoundProtocol,
    SignedProtocol,
)
from inspections.services import InspectionError
from inventory.models import Part
from tests.helpers import make_inspector, make_photo, tamper
from tests.inspections.conftest import MakePart, in_days
from tests.inspections.test_manipulations import recompute_chain
from tests.signing import sign, signing_environment

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media(tmp_path: Path) -> Iterator[Path]:
    """Dateien landen im Testordner, nie im Repo."""
    folder = tmp_path / "media"
    with override_settings(MEDIA_ROOT=folder):
        yield folder


@pytest.fixture(autouse=True)
def commit_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dateien werden erst nach dem Commit gelöscht; im Test gibt es keinen, also sofort."""
    monkeypatch.setattr(transaction, "on_commit", lambda func, **kwargs: func())


def files(media: Path) -> set[str]:
    return {str(path.relative_to(media)) for path in media.rglob("*") if path.is_file()}


def open_round(inspector: User, *parts: Part) -> InspectionRound:
    round_ = services.start_round(actor=inspector)
    for part in parts:
        services.collect(round_, part, actor=inspector)
    return round_


def add(round_: InspectionRound, part: Part, color: str = "red") -> RoundPhoto:
    return services.add_photo(
        round_, part, make_photo(color), "schaden.jpg", actor=round_.inspector
    )


def closed_round(inspector: User, part: Part, *colors: str) -> InspectionRound:
    round_ = open_round(inspector, part)
    for color in colors:
        add(round_, part, color)
    services.record_result(
        round_, part, Outcome.DEFECT, actor=inspector, comment="Naht aufgescheuert"
    )
    services.close_round(round_, actor=inspector)
    return round_


def signed_round(inspector: User, part: Part, *colors: str) -> InspectionRound:
    round_ = closed_round(inspector, part, *(colors or ("red",)))
    sign(round_, actor=inspector)
    return round_


def button(round_: InspectionRound) -> reports.CheckResult:
    """Der Prüfknopf „Unverändert?“ eines Berichts."""
    with signing_environment():
        return reports.check(SignedProtocol.objects.get(round=round_))


def kette_pruefen() -> tuple[int, str]:
    out, err = StringIO(), StringIO()
    with signing_environment():
        try:
            call_command("kette_pruefen", stdout=out, stderr=err)
        except CommandError as error:
            return error.returncode, out.getvalue() + err.getvalue()
    return 0, out.getvalue() + err.getvalue()


# --- Erfassen in der offenen Runde ---


def test_photo_belongs_to_the_signed_result(
    inspector: User, make_part: MakePart, media: Path
) -> None:
    part = make_part()

    round_ = signed_round(inspector, part, "red", "blue")

    result = round_.results.get()
    first, second = result.photos.all()
    assert first.result == second.result == result and result.part == part
    for photo in (first, second):
        assert hashlib.sha256(Path(photo.image.path).read_bytes()).hexdigest() == photo.sha256
        small = Path(photo.thumbnail.path).read_bytes()
        assert hashlib.sha256(small).hexdigest() == photo.thumbnail_sha256
    assert first.sha256 != second.sha256
    assert not RoundPhoto.objects.exists()
    assert len(files(media)) == 4
    assert part.is_locked()
    assert button(round_).verdict == reports.Verdict.UNCHANGED
    assert "2 Befundfotos wie beim Abschluss" in button(round_).confirmed
    assert kette_pruefen()[0] == 0


def test_photo_is_stored_without_camera_data(inspector: User, make_part: MakePart) -> None:
    """Gleiche Aufbereitung wie bei den Fotos der Ausrüstung (#216)."""
    part = make_part()
    round_ = open_round(inspector, part)
    content = make_photo(size=(3000, 2000), comment=b"Kamera Beispiel")

    photo = services.add_photo(round_, part, content, "gross.jpg", actor=inspector)

    stored = Path(photo.image.path).read_bytes()
    assert b"Kamera Beispiel" not in stored and stored != content
    assert "gross" not in str(photo.image.name)


@pytest.mark.parametrize("outcome", [Outcome.DEFECT, Outcome.RETIRE])
def test_photo_does_not_replace_the_comment(
    inspector: User, make_part: MakePart, outcome: Outcome
) -> None:
    part = make_part()
    round_ = open_round(inspector, part)
    add(round_, part)

    with pytest.raises(InspectionError, match="braucht einen Kommentar"):
        services.record_result(round_, part, outcome, actor=inspector)

    assert RoundPhoto.objects.count() == 1  # bleibt für den nächsten Versuch


def test_photo_stays_when_the_result_is_corrected(inspector: User, make_part: MakePart) -> None:
    part = make_part()
    round_ = open_round(inspector, part)
    add(round_, part)
    services.set_result(round_, part, Outcome.DEFECT, actor=inspector, comment="Naht offen")
    add(round_, part, "blue")
    services.set_result(round_, part, Outcome.RETIRE, actor=inspector, comment="Naht gerissen")

    services.close_round(round_, actor=inspector)

    assert round_.current_results().get().photos.count() == 2
    assert ResultPhoto.objects.count() == 2


def test_wrong_photo_is_removed_while_the_round_is_open(
    inspector: User, make_part: MakePart, media: Path
) -> None:
    part = make_part()
    round_ = open_round(inspector, part)
    wrong, right = add(round_, part), add(round_, part, "blue")

    services.remove_photo(round_, wrong, actor=inspector)

    assert RoundPhoto.objects.get() == right
    assert files(media) == {right.image.name, right.thumbnail.name}


def test_same_photo_twice_counts_once(inspector: User, make_part: MakePart, media: Path) -> None:
    """Speichern während des Hochladens schickt dasselbe Foto ein zweites Mal."""
    part = make_part()
    round_ = open_round(inspector, part)

    assert add(round_, part) == add(round_, part)

    assert RoundPhoto.objects.count() == 1 and len(files(media)) == 2


def test_number_of_photos_is_limited(inspector: User, make_part: MakePart, media: Path) -> None:
    part = make_part()
    round_ = open_round(inspector, part)
    colors = ["red", "blue", "green", "yellow", "white", "black"]
    for color in colors[:MAX_PHOTOS]:
        add(round_, part, color)

    with pytest.raises(InspectionError, match=f"höchstens {MAX_PHOTOS} Fotos"):
        add(round_, part, colors[MAX_PHOTOS])

    assert RoundPhoto.objects.count() == MAX_PHOTOS == 5
    assert len(files(media)) == 10


def test_other_files_are_refused(inspector: User, make_part: MakePart, media: Path) -> None:
    part = make_part()
    round_ = open_round(inspector, part)

    with pytest.raises(InspectionError, match=r"protokoll\.pdf ist kein Foto"):
        services.add_photo(round_, part, b"%PDF-1.7", "protokoll.pdf", actor=inspector)

    assert files(media) == set() and not RoundPhoto.objects.exists()


def test_photo_needs_a_part_of_the_round(inspector: User, make_part: MakePart) -> None:
    round_ = open_round(inspector, make_part())

    with pytest.raises(InspectionError, match="steht nicht auf der Liste"):
        add(round_, make_part())


def test_foreign_photo_is_not_removed(inspector: User, make_part: MakePart) -> None:
    part = make_part()
    theirs = add(open_round(make_inspector(), part), part)
    mine = open_round(inspector, part)

    with pytest.raises(InspectionError, match="gehört nicht zu"):
        services.remove_photo(mine, theirs, actor=inspector)

    assert RoundPhoto.objects.get() == theirs


def test_dropped_part_takes_its_photos_along(
    inspector: User, make_part: MakePart, media: Path
) -> None:
    part, other = make_part(), make_part()
    round_ = open_round(inspector, part, other)
    add(round_, part)
    kept = add(round_, other)

    services.drop(round_, part, actor=inspector)

    assert RoundPhoto.objects.get() == kept
    assert files(media) == {kept.image.name, kept.thumbnail.name}


# --- Rechte ---


@pytest.mark.parametrize("qualification", ["abgelaufen", "widerrufen"])
def test_photos_need_a_valid_qualification(
    inspector: User, make_part: MakePart, qualification: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = make_part()
    round_ = open_round(inspector, part)
    photo = add(round_, part)
    if qualification == "abgelaufen":
        later = timezone.now() + timedelta(days=366)
        monkeypatch.setattr(timezone, "now", lambda: later)
    else:
        QualificationRevocation.objects.create(
            qualification=inspector.qualifications.get(), reason="Widerruf (Testdaten)"
        )
    actor = User.objects.get(pk=inspector.pk)

    with pytest.raises(PermissionDenied):
        services.add_photo(round_, part, make_photo("blue"), "f.jpg", actor=actor)
    with pytest.raises(PermissionDenied):
        services.remove_photo(round_, photo, actor=actor)

    assert RoundPhoto.objects.get() == photo


def test_only_the_inspector_of_the_round_adds_photos(inspector: User, make_part: MakePart) -> None:
    part = make_part()
    round_ = open_round(inspector, part)

    with pytest.raises(InspectionError, match="handelt nur"):
        services.add_photo(round_, part, make_photo(), "f.jpg", actor=make_inspector())

    assert not RoundPhoto.objects.exists()


# --- Nach dem Abschluss ---


def test_no_photo_after_closing(inspector: User, make_part: MakePart, media: Path) -> None:
    part = make_part()
    round_ = closed_round(inspector, part, "red")
    before = files(media)

    with pytest.raises(InspectionError, match="ist abgeschlossen"):
        add(round_, part, "blue")

    sign(round_, actor=inspector)
    with pytest.raises(InspectionError, match="ist signiert"):
        add(round_, part, "blue")
    assert ResultPhoto.objects.count() == 1 and files(media) == before


def test_wrong_photo_is_replaced_by_a_correction(inspector: User, make_part: MakePart) -> None:
    """Nach der Signatur ersetzt eine Korrektur in einer neuen Runde Ergebnis und Foto."""
    old = signed_round(inspector, make_part(), "red").results.get()
    round_ = services.start_round(actor=inspector)
    new = services.correct_result(
        old, Outcome.DEFECT, actor=inspector, comment="Naht aufgescheuert", round_=round_
    )
    add(round_, old.part, "blue")
    services.close_round(round_, actor=inspector)
    sign(round_, actor=inspector)

    assert old.photos.count() == new.photos.count() == 1
    assert old.photos.get().sha256 != new.photos.get().sha256
    assert button(old.round).verdict == button(round_).verdict == reports.Verdict.UNCHANGED


def test_cancelled_open_round_leaves_no_photos(
    inspector: User, make_part: MakePart, media: Path
) -> None:
    part = make_part()
    round_ = open_round(inspector, part)
    add(round_, part)

    services.cancel_round(round_, actor=inspector, comment="falsch begonnen")

    assert files(media) == set() and not RoundPhoto.objects.exists()


def test_cancelled_closed_round_keeps_only_the_entries(
    inspector: User, make_part: MakePart, media: Path
) -> None:
    """Die Fotos einer abgebrochenen Runde sieht niemand mehr; also bleiben sie nicht liegen."""
    round_ = closed_round(inspector, make_part(), "red")

    services.cancel_round(round_, actor=inspector, comment="Person im Bild")

    erasure = ResultPhotoErasure.objects.get()
    assert erasure.photo == ResultPhoto.objects.get() and erasure.actor == inspector
    assert "abgebrochen" in erasure.reason
    assert files(media) == set()
    assert kette_pruefen()[0] == 0


# --- Format der Prüfsumme und Protokoll ---


def test_round_without_photos_keeps_format_2(inspector: User, make_part: MakePart) -> None:
    """Berichte und abgeschlossene Runden von vor #219 rechnet PSAgent unverändert nach."""
    round_ = closed_round(inspector, make_part())

    content = json.loads(services.round_content(round_))
    entry = RoundProtocol.objects.get(round=round_)
    anchor = protocol.read_anchor(bytes(entry.pdf))

    assert content["format"] == 2
    assert set(content["results"][0]) == {
        "id",
        "part",
        "outcome",
        "comment",
        "next_due",
        "corrects",
        "recorded_at",
        "recorded_by",
    }
    assert anchor is not None and anchor.content_format == 2
    assert "Fotos" not in PdfReader(BytesIO(bytes(entry.pdf))).pages[0].extract_text()
    sign(round_, actor=inspector)
    assert button(round_).verdict == reports.Verdict.UNCHANGED


def test_round_with_photos_has_format_3(inspector: User, make_part: MakePart) -> None:
    part, other = make_part(), make_part()
    round_ = open_round(inspector, part, other)
    add(round_, part)
    for each in (part, other):
        services.record_result(round_, each, Outcome.DEFECT, actor=inspector, comment="Naht offen")
    services.close_round(round_, actor=inspector)

    photo = ResultPhoto.objects.get()
    results = {r["part"]: r for r in json.loads(services.round_content(round_))["results"]}
    anchor = protocol.read_anchor(bytes(RoundProtocol.objects.get(round=round_).pdf))

    assert [entry["sha256"] for entry in results[part.pk]["photos"]] == [photo.sha256]
    assert results[part.pk]["photos"][0]["thumbnail_sha256"] == photo.thumbnail_sha256
    assert results[other.pk]["photos"] == []
    assert anchor is not None and anchor.content_format == 3


def test_protocol_names_the_checksums_but_shows_no_photo(
    inspector: User, make_part: MakePart
) -> None:
    round_ = closed_round(inspector, make_part(), "red", "blue")

    pdf = PdfReader(BytesIO(bytes(RoundProtocol.objects.get(round=round_).pdf)))

    text = "".join("".join(page.extract_text() for page in pdf.pages).split())
    assert all(photo.sha256 in text for photo in ResultPhoto.objects.all())
    assert "Fotos" in text
    assert not any(list(page.images) for page in pdf.pages)


# --- Manipulation ---


def replace_file(file: object, color: str = "green") -> None:
    Path(file.path).write_bytes(make_photo(color))  # type: ignore[attr-defined]


@pytest.mark.parametrize("field", ["image", "thumbnail"])
@pytest.mark.parametrize(("action", "word"), [("tauschen", "verändert"), ("löschen", "fehlt")])
def test_replaced_or_missing_file_is_found(
    inspector: User, make_part: MakePart, field: str, action: str, word: str
) -> None:
    round_ = signed_round(inspector, make_part())
    photo = ResultPhoto.objects.get()
    if action == "tauschen":
        replace_file(getattr(photo, field))
    else:
        Path(getattr(photo, field).path).unlink()

    result = button(round_)
    code, text = kette_pruefen()

    assert result.verdict == reports.Verdict.CHANGED
    assert [f for f in result.findings if f"Befundfoto #{photo.pk}" in f and word in f]
    assert code == 1 and f"Befundfoto #{photo.pk}" in text


def test_file_replaced_before_signing_stops_the_signature(
    inspector: User, make_part: MakePart
) -> None:
    round_ = closed_round(inspector, make_part(), "red")
    replace_file(ResultPhoto.objects.get().image)

    with pytest.raises(InspectionError, match="Befundfoto"):
        sign(round_, actor=inspector)

    assert round_.state() == "closed"


def test_photo_and_checksums_replaced_together_are_found(
    inspector: User, make_part: MakePart
) -> None:
    """Datei, Prüfsumme und ganze Kette neu berechnet: Es zählt, was signiert ist."""
    round_ = signed_round(inspector, make_part())
    photo = ResultPhoto.objects.get()
    replace_file(photo.image)
    tamper(
        "inspections_resultphoto",
        "UPDATE inspections_resultphoto SET sha256 = %s WHERE id = %s",
        [hashlib.sha256(Path(photo.image.path).read_bytes()).hexdigest(), photo.pk],
    )
    recompute_chain()

    assert "Die Ergebnisse der Runde passen nicht mehr zum Abschluss." in button(round_).findings


def test_deleted_photo_entry_is_found(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part())
    tamper("inspections_resultphoto", "DELETE FROM inspections_resultphoto")

    assert "Die Ergebnisse der Runde passen nicht mehr zum Abschluss." in button(round_).findings
    assert kette_pruefen()[0] == 1


def test_photo_slipped_into_a_report_without_photos_is_found(
    inspector: User, make_part: MakePart
) -> None:
    round_ = signed_round(inspector, make_part())
    other = closed_round(inspector, make_part())
    sign(other, actor=inspector)
    tamper(
        "inspections_resultphoto",
        "UPDATE inspections_resultphoto SET result_id = %s",
        [other.results.get().pk],
    )

    for report in (round_, other):
        assert (
            "Die Ergebnisse der Runde passen nicht mehr zum Abschluss." in button(report).findings
        )


# --- Person im Bild: Datei löschen, Eintrag behalten ---


def test_erased_photo_is_a_note_not_a_finding(
    inspector: User, make_part: MakePart, media: Path
) -> None:
    round_ = signed_round(inspector, make_part(), "red", "blue")
    photo, kept = ResultPhoto.objects.order_by("pk")

    services.erase_photo(photo, "Person im Hintergrund zu erkennen", actor=inspector)

    result = button(round_)
    code, text = kette_pruefen()
    assert files(media) == {kept.image.name, kept.thumbnail.name}
    assert ResultPhoto.objects.count() == 2
    assert result.verdict == reports.Verdict.UNCHANGED
    [note] = result.notes
    assert f"Befundfoto #{photo.pk}" in note and "Person im Hintergrund zu erkennen" in note
    assert "1 Befundfoto wie beim Abschluss" in result.confirmed
    assert code == 0 and "1 Befundfoto" in text
    assert "Person im Hintergrund" not in text  # der tägliche Lauf nennt keine Inhalte


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("qualified", [True, False])
def test_who_may_erase_a_photo(
    inspector: User, make_part: MakePart, media: Path, role: Role, qualified: bool
) -> None:
    """Admin und PSA-Sachkundige, auch ohne gültige Sachkunde (Felix, 27.12.2026)."""
    signed_round(inspector, make_part())
    actor = make_inspector(role=role, qualified=qualified)
    photo = ResultPhoto.objects.get()

    if role in (Role.ADMIN, Role.PPE_EXPERT):
        services.erase_photo(photo, "Person im Bild", actor=actor)
        assert files(media) == set() and ResultPhotoErasure.objects.get().actor == actor
    else:
        with pytest.raises(PermissionDenied):
            services.erase_photo(photo, "Person im Bild", actor=actor)
        assert len(files(media)) == 2 and not ResultPhotoErasure.objects.exists()


def test_erasing_needs_a_reason_and_happens_once(
    inspector: User, make_part: MakePart, media: Path
) -> None:
    signed_round(inspector, make_part())
    photo = ResultPhoto.objects.get()

    with pytest.raises(InspectionError, match="braucht einen Grund"):
        services.erase_photo(photo, "  ", actor=inspector)
    assert len(files(media)) == 2

    services.erase_photo(photo, "Person im Bild", actor=inspector)
    with pytest.raises(InspectionError, match="schon gelöscht"):
        services.erase_photo(photo, "noch einmal", actor=inspector)
    assert ResultPhotoErasure.objects.count() == 1


def test_closed_round_with_erased_photo_can_be_signed(inspector: User, make_part: MakePart) -> None:
    round_ = closed_round(inspector, make_part(), "red")
    services.erase_photo(ResultPhoto.objects.get(), "Person im Bild", actor=inspector)

    sign(round_, actor=inspector)

    assert button(round_).verdict == reports.Verdict.UNCHANGED


def test_erasing_does_not_hide_a_replaced_file(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part())
    photo = ResultPhoto.objects.get()
    replace_file(photo.image)

    services.erase_photo(photo, "Person im Bild", actor=inspector)

    result = button(round_)
    assert result.verdict == reports.Verdict.CHANGED
    assert any("vor der Löschung" in finding for finding in result.findings)


def test_lost_file_can_be_settled_with_a_reason(inspector: User, make_part: MakePart) -> None:
    """Nach einer Wiederherstellung fehlen Dateien seit der letzten Nacht (`sicherung.md`)."""
    round_ = signed_round(inspector, make_part())
    photo = ResultPhoto.objects.get()
    for file in (photo.image, photo.thumbnail):
        Path(file.path).unlink()
    assert button(round_).verdict == reports.Verdict.CHANGED

    services.erase_photo(photo, "Nach Wiederherstellung verloren", actor=inspector)

    result = button(round_)
    assert result.verdict == reports.Verdict.UNCHANGED
    assert "fehlte schon" in result.notes[0]


def test_files_back_from_an_old_backup_are_erased_again(
    inspector: User, make_part: MakePart, media: Path
) -> None:
    """Eine eingespielte Dateisicherung bringt gelöschte Fotos zurück; der tägliche Lauf räumt."""
    round_ = signed_round(inspector, make_part())
    photo = ResultPhoto.objects.get()
    content = {name: (media / name).read_bytes() for name in files(media)}
    services.erase_photo(photo, "Person im Bild", actor=inspector)
    for name, data in content.items():
        (media / name).write_bytes(data)

    assert "ist noch da" in button(round_).notes[0]
    out = StringIO()
    call_command("loeschfristen", "--probelauf", stdout=out)
    assert len(files(media)) == 2 and "1 gelöschtes Befundfoto" in out.getvalue()
    call_command("loeschfristen", stdout=out)

    assert files(media) == set()
    assert photo_files.remove_again(ResultPhoto.objects.all()) == 0


def test_result_photo_without_photo_round(inspector: User, make_part: MakePart) -> None:
    """Prüfungen ohne Foto bleiben, wie sie sind: keine Zeile, kein Hinweis."""
    round_ = open_round(inspector, part := make_part())
    services.record_result(round_, part, Outcome.PASSED, actor=inspector, next_due=in_days(365))
    services.close_round(round_, actor=inspector)
    sign(round_, actor=inspector)

    result = button(round_)

    assert result.notes == [] and not any("foto" in line.lower() for line in result.confirmed)
