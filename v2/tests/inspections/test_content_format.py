"""Prüfsumme der Runde ohne änderbare Stammdaten (#166).

Teilname, EI und Name des Prüfers stehen unveränderlich im signierten Protokoll (Text des PDFs);
die Prüfsumme der Runde nimmt nur Spalten, die nie geändert werden. Umbenennen, eine korrigierte
EI oder ein geänderter Name lösen deshalb keinen Befund aus. Das Format der Prüfsumme steht als
eigenes Schlüsselwort im PDF (`psagent-format`); Protokolle ohne es stammen von vor #166.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from accounts.models import User
from core.chain import Head
from inspections import protocol, reports, services
from inspections.models import InspectionRound, Outcome, RoundProtocol, SignedProtocol
from inspections.services import InspectionError
from inventory.services import rename_part, update_component
from tests.helpers import tamper
from tests.inspections.conftest import MakePart, in_days
from tests.signing import sign, signing_environment

pytestmark = pytest.mark.django_db


def kette_pruefen() -> tuple[int, str]:
    out, err = StringIO(), StringIO()
    with signing_environment():
        try:
            call_command("kette_pruefen", stdout=out, stderr=err)
        except CommandError as error:
            return error.returncode, out.getvalue() + err.getvalue()
    return 0, out.getvalue() + err.getvalue()


def button(round_: InspectionRound) -> reports.CheckResult:
    """Der Prüfknopf „Unverändert?“ eines Berichts."""
    with signing_environment():
        return reports.check(SignedProtocol.objects.get(round=round_))


def closed_round(inspector: User, make_part: MakePart, ei: str = "TST-F1") -> InspectionRound:
    round_ = services.start_round(actor=inspector)
    services.record_result(
        round_, make_part(ei=ei), Outcome.PASSED, actor=inspector, next_due=in_days(365)
    )
    services.close_round(round_, actor=inspector)
    return round_


def signed_round(inspector: User, make_part: MakePart) -> InspectionRound:
    round_ = closed_round(inspector, make_part)
    sign(round_, actor=inspector)
    return round_


# --- Stammdaten ändern nach dem Signieren: kein Befund ---


def test_renaming_a_part_keeps_the_report_unchanged(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part)
    part = round_.results.get().part

    rename_part(part, "Klettergurt (einheitlich benannt)", actor=inspector)

    assert button(round_).verdict == reports.Verdict.UNCHANGED
    assert kette_pruefen()[0] == 0


def test_corrected_ei_keeps_the_report_unchanged(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part)
    component = round_.results.get().part.components.get()

    update_component(component, actor=inspector, ei="TST-F1-KORR")

    assert button(round_).verdict == reports.Verdict.UNCHANGED
    assert kette_pruefen()[0] == 0


def test_renamed_inspector_keeps_the_report_unchanged(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part)

    inspector.first_name, inspector.last_name = "Anders", "Benannt"
    inspector.save(update_fields=["first_name", "last_name"])

    assert button(round_).verdict == reports.Verdict.UNCHANGED
    assert kette_pruefen()[0] == 0


# --- Zwischen Abschluss und Signatur ---


def test_master_data_change_after_closing_does_not_block_signing(
    inspector: User, make_part: MakePart
) -> None:
    """Signiert wird das Protokoll vom Abschluss; es hält Name und EI von damals fest."""
    round_ = closed_round(inspector, make_part)
    part = round_.results.get().part
    rename_part(part, "Neuer Name", actor=inspector)
    update_component(part.components.get(), actor=inspector, ei="TST-F1-NEU")

    sign(round_, actor=inspector)

    assert round_.state() == "signed"
    assert button(round_).verdict == reports.Verdict.UNCHANGED


# --- Format im PDF ---


def test_protocol_names_the_content_format(inspector: User, make_part: MakePart) -> None:
    entry = RoundProtocol.objects.get(round=closed_round(inspector, make_part))

    anchor = protocol.read_anchor(bytes(entry.pdf))

    assert anchor == protocol.Anchor(
        entry.round_id,
        entry.content_sha256,
        Head(entry.chain_seq, entry.chain_hash),
        content_format=services.CONTENT_FORMAT,
    )
    assert f"psagent-format:{services.CONTENT_FORMAT}" in protocol.keywords(
        1, content_sha256="0" * 64, head=Head(1, "0" * 64)
    )


@contextmanager
def before_166(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Runde wie vor #166: andere Prüfsumme, Protokoll ohne `psagent-format`."""
    with monkeypatch.context() as patch:
        real_content, real_keywords = services.round_content, protocol.keywords
        patch.setattr(services, "round_content", lambda r: b"alt:" + real_content(r))
        patch.setattr(
            protocol,
            "keywords",
            lambda *a, **k: [
                w for w in real_keywords(*a, **k) if not w.startswith("psagent-format")
            ],
        )
        yield


def test_old_format_without_keyword_reads_as_format_1(
    inspector: User, make_part: MakePart, monkeypatch: pytest.MonkeyPatch
) -> None:
    with before_166(monkeypatch):
        round_ = closed_round(inspector, make_part)

    anchor = protocol.read_anchor(bytes(RoundProtocol.objects.get(round=round_).pdf))

    assert anchor is not None
    assert anchor.content_format == 1


def test_signed_report_in_old_format_is_uncheckable_not_changed(
    inspector: User, make_part: MakePart, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Alte Berichte (vor #166) melden „nicht prüfbar“ mit Grund, nicht „verändert“."""
    with before_166(monkeypatch):
        round_ = signed_round(inspector, make_part)

    result = button(round_)
    code, text = kette_pruefen()

    assert result.verdict == reports.Verdict.UNCHECKABLE
    assert result.findings == []
    assert any("Format 1" in reason and "#166" in reason for reason in result.unchecked)
    assert code == 2
    assert "Verändert" not in text
    assert "Format 1" in text


def test_round_closed_in_old_format_cannot_be_signed(
    inspector: User, make_part: MakePart, monkeypatch: pytest.MonkeyPatch
) -> None:
    with before_166(monkeypatch):
        round_ = closed_round(inspector, make_part)

    with pytest.raises(InspectionError, match="vor dem Update abgeschlossen"):
        sign(round_, actor=inspector)


# --- Manipulation bleibt sichtbar ---


def test_changed_result_after_signing_is_still_found(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part)
    result = round_.results.get()

    tamper(
        "inspections_inspectionresult",
        "UPDATE inspections_inspectionresult SET comment = %s WHERE id = %s",
        ["nachträglich geschönt", result.pk],
    )

    assert "Die Ergebnisse der Runde passen nicht mehr zum Abschluss." in button(round_).findings
    assert kette_pruefen()[0] == 1
