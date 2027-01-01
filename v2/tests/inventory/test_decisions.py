"""Liste „Zu entscheiden“ (#234): wer, worüber und mit welcher Wirkung entscheidet."""

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from core import chain
from inspections.services import open_round
from inventory import damage_photos, decisions
from inventory.decisions import Choice, decide
from inventory.lock_reasons import FixedReason, lock_text
from inventory.models import EventKind, Part, PartEvent, PartStatus
from inventory.services import InventoryError, create_product, record_event
from tests.helpers import adopt_inspection, make_inspector, make_photo

pytestmark = pytest.mark.django_db

LIST = reverse("inventory:decisions")
SENTENCE = "Naht sieht anders aus"


def doubtful(ei: str = "TST-U-1") -> Part:
    part = create_product({"designation": f"Gurt {ei}", "ei": ei})
    adopt_inspection([part], next_due=timezone.localdate() + timedelta(days=90))
    lender = make_inspector(role=Role.LENDER, qualified=False)
    text = lock_text(FixedReason.UNSURE, SENTENCE)
    record_event(part, EventKind.LOCKED, actor=lender, comment=text)
    return part


def lock_pk(part: Part) -> int:
    lock = part.current_lock()
    assert lock is not None
    return lock.pk


def post(client: Client, part: Part, choice: str, **data: object) -> Any:
    url = reverse("inventory:decision_save", args=[part.pk])
    data = {"sperre": lock_pk(part), "entscheidung": choice, "comment": "angesehen", **data}
    return client.post(url, data, follow=True)


@pytest.mark.parametrize("choice", list(Choice))
@pytest.mark.parametrize(
    ("role", "qualified"),
    [(Role.ADMIN, False), (Role.PPE_EXPERT, False), (Role.TRAINER, True), (Role.LENDER, False)],
)
def test_deciding_needs_a_valid_qualification(
    client: Client, role: Role, qualified: bool, choice: Choice
) -> None:
    """Auch ein Admin ohne gültige Sachkunde wird vom Server abgewiesen (Regel 5)."""
    part = doubtful()
    user = make_inspector(role=role, qualified=qualified)
    client.force_login(user)

    assert client.get(LIST).status_code == 403
    assert post(client, part, choice, endgueltig="1").status_code == 403
    with pytest.raises(PermissionDenied):
        decide(part, lock_pk(part), choice, "angesehen", actor=user)
    assert part.status() == PartStatus.LOCKED and open_round(user) is None


def test_list_shows_only_open_doubts(client: Client, settings: object, tmp_path: object) -> None:
    settings.MEDIA_ROOT = tmp_path  # type: ignore[attr-defined]
    part = doubtful()
    lock = part.current_lock()
    assert lock is not None and lock.actor is not None
    damage_photos.add_draft(part, make_photo(), "f.jpg", actor=lock.actor)
    assert damage_photos.attach(part, actor=lock.actor) == ""
    damaged = create_product({"designation": "Helm", "ei": "TST-U-2"})
    record_event(damaged, EventKind.LOCKED, actor=None, comment="Sturz belastet")
    relocked = doubtful("TST-U-3")
    record_event(relocked, EventKind.UNLOCKED, actor=None, comment="ok")
    record_event(relocked, EventKind.LOCKED, actor=None, comment="Riss")
    client.force_login(make_inspector(role=Role.ADMIN))

    page = client.get(LIST)

    assert [doubt.part for doubt in page.context["doubts"]] == [part]
    text = page.content.decode()
    photo = lock.photos.get()
    assert SENTENCE in text and photo.small_url in text and "Vorgeschichte" in text


def test_unlock_and_retire_are_appended_to_the_chain(client: Client) -> None:
    fine, broken = doubtful("TST-U-1"), doubtful("TST-U-2")
    expert = make_inspector()
    client.force_login(expert)

    post(client, fine, Choice.UNLOCK, comment="Naht ist original")
    post(client, broken, Choice.RETIRE, comment="Naht offen", endgueltig="1")

    assert (fine.status(), broken.status()) == (PartStatus.RELEASED, PartStatus.RETIRED)
    last = [PartEvent.objects.filter(part=part).latest("pk") for part in (fine, broken)]
    assert [(event.actor, event.comment) for event in last] == [
        (expert, "Naht ist original"),
        (expert, "Naht offen"),
    ]
    assert PartEvent.objects.filter(part=fine, kind=EventKind.LOCKED).exists()  # nichts ersetzt
    assert chain.verify() == [] and decisions.doubts() == []


@pytest.mark.parametrize(
    ("choice", "data", "message"),
    [
        (Choice.UNLOCK, {"comment": " "}, "braucht einen Kommentar"),
        (Choice.RETIRE, {"comment": "", "endgueltig": "1"}, "braucht einen Kommentar"),
        (Choice.RETIRE, {}, "Aussondern ist endgültig"),
        ("loeschen", {}, "Bitte eine Entscheidung wählen"),
    ],
)
def test_incomplete_decision_changes_nothing(
    client: Client, choice: str, data: dict[str, str], message: str
) -> None:
    part = doubtful()
    client.force_login(make_inspector())

    assert message in post(client, part, choice, **data).content.decode()
    assert part.status() == PartStatus.LOCKED


def test_noted_part_stays_locked_and_listed(client: Client) -> None:
    part = doubtful()
    expert = make_inspector()
    client.force_login(expert)
    assert decisions.count() == 1

    page = post(client, part, Choice.INSPECT, comment="")

    round_ = open_round(expert)
    assert round_ is not None and round_.collected.get().part == part
    assert part.status() == PartStatus.LOCKED and decisions.count() == 1
    text = page.content.decode()
    assert "liegt in der Prüfungsrunde von Testperson" in text
    assert 'value="pruefung"' not in text and 'value="entsperren"' in text


def test_decision_counts_only_for_the_shown_lock() -> None:
    """Nach dem Öffnen der Seite kam ein Schaden dazu: Der wird nicht mit entsperrt."""
    part, expert = doubtful(), make_inspector()
    shown = lock_pk(part)
    record_event(part, EventKind.UNLOCKED, actor=expert, comment="ok")
    record_event(part, EventKind.LOCKED, actor=expert, comment="Riss")

    with pytest.raises(InventoryError, match="Stand hat sich geändert"):
        decide(part, shown, Choice.UNLOCK, "ok", actor=expert)
    with pytest.raises(InventoryError, match="nicht auf der Liste"):
        decide(part, lock_pk(part), Choice.UNLOCK, "ok", actor=expert)
    assert part.is_locked()


def test_count_costs_the_same_for_many_parts() -> None:
    def queries() -> int:
        with CaptureQueriesContext(connection) as captured:
            decisions.count()
        return len(captured)

    doubtful("TST-U-1")
    one = queries()
    for number in range(2, 5):
        doubtful(f"TST-U-{number}")

    assert queries() == one and decisions.count() == 4


@pytest.mark.parametrize("qualified", [True, False])
def test_start_page_leads_to_the_list_only_with_qualification(
    client: Client, qualified: bool
) -> None:
    doubtful()
    client.force_login(make_inspector(role=Role.ADMIN, qualified=qualified))

    text = client.get(reverse("home")).content.decode()

    assert ("1 Teil zu entscheiden" in text and LIST in text) is qualified
