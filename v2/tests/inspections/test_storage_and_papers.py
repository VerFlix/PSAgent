"""Sperrlager und Papierformulare im Prüfmodus (#206).

Festlegung Felix, 20.12.2026: Für Fachregel 1 (#165) zählt das Datum des Geschehens, auch bei
nacherfassten Sperren. Ausgleich: Wer prüft, sieht auch noch nicht nacherfasste
Papierformulare an; gesperrte Teile kommen ins Sperrlager, bis eine Person mit gültiger
Sachkunde sie entsperrt oder aussondert.
"""

import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from accounts.models import User
from inspections.models import Outcome
from inspections.services import close_round, record_result, start_round
from inventory.models import Part
from tests.inspections.conftest import MakePart, in_days
from tests.signing import signed_protocol, signing_environment


def signed_in_browser(client: Client, inspector: User, part: Part, outcome: Outcome) -> str:
    """Runde mit einem Ergebnis erfassen, abschließen, signiert hochladen; die Meldung."""
    round_ = start_round(actor=inspector)
    comment = "" if outcome == Outcome.PASSED else "Naht offen"
    record_result(round_, part, outcome, actor=inspector, comment=comment, next_due=in_days(30))
    close_round(round_, actor=inspector)
    pdf = signed_protocol(round_)
    client.force_login(inspector)
    with signing_environment():
        response = client.post(
            reverse("inspections:round_sign", args=[round_.pk]),
            {"signed_pdf": SimpleUploadedFile("signiert.pdf", pdf)},
            follow=True,
        )
    [success] = re.findall(
        r'<li class="message success">(.*?)</li>', response.content.decode(), re.DOTALL
    )
    return str(success)


@pytest.mark.parametrize(("outcome", "hint"), [(Outcome.DEFECT, True), (Outcome.PASSED, False)])
def test_signing_points_to_storage_when_a_defect_locks(
    outcome: Outcome, hint: bool, client: Client, make_part: MakePart, inspector: User
) -> None:
    message = signed_in_browser(client, inspector, make_part(), outcome)

    assert "signiert" in message
    assert ("Gesperrte Teile kommen ins Sperrlager" in message) is hint


def test_round_mode_asks_to_look_at_paper_forms(client: Client, inspector: User) -> None:
    start_round(actor=inspector)
    client.force_login(inspector)

    page = client.get(reverse("inspections:round_mode")).content.decode()

    assert "Papierformulare aus dem Notbetrieb" in page
    assert "zählt wie eine Sperre in PSAgent" in page
