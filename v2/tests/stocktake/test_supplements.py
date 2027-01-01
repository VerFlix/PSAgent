"""Bei der Inventur ergänzen (#227): Größe, Etiketten, Fotos; Rechte und verbotene Fälle."""

import re
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from accounts.models import Role, User
from core import chain
from inventory.models import Component, ComponentRecord, EventKind, Part
from inventory.services import record_event
from stocktake import services, supplements
from stocktake.models import LabelNote
from stocktake.services import StocktakeError
from tests.helpers import make_inspector
from tests.stocktake.conftest import MakePart

pytestmark = pytest.mark.django_db
JSON = {"Accept": "application/json"}


def component(part: Part) -> Component:
    return part.components.get()


def test_size_goes_through_the_history_and_the_chain(make_part: MakePart, trainer: User) -> None:
    harness = component(make_part("DAV-HL-G-1"))

    supplements.add_size(harness, "M-XL", actor=trainer)

    record = ComponentRecord.objects.filter(component=harness).latest("id")
    assert (record.changed, record.actor, record.values["size"]) == (["size"], trainer, "M-XL")
    assert chain.verify() == []


def test_existing_size_is_never_overwritten(make_part: MakePart, trainer: User) -> None:
    """Zwei Personen am selben Regal: Wer zu spät kommt, erfährt die Größe, statt sie zu ändern."""
    harness = component(make_part("DAV-HL-G-1"))
    supplements.add_size(harness, "M", actor=trainer)

    with pytest.raises(StocktakeError, match="schon die Größe M"):
        supplements.add_size(harness, "L", actor=trainer)
    supplements.add_size(harness, "M", actor=trainer)  # dieselbe noch einmal ist kein Fehler

    harness.refresh_from_db()
    assert harness.size == "M"
    assert ComponentRecord.objects.filter(component=harness, kind="changed").count() == 1


@pytest.mark.parametrize("size", ["", "XXL", "m"])
def test_only_known_sizes(size: str, make_part: MakePart, trainer: User) -> None:
    with pytest.raises(StocktakeError, match="Größe wählen"):
        supplements.add_size(component(make_part()), size, actor=trainer)


def test_lender_cannot_change_anything_on_the_part(
    client: Client, make_part: MakePart, lender: User
) -> None:
    """Felix, 01.01.2027: Verleiher scannen nur, die Größe trägt Trainer/Materialwart nach."""
    harness = component(make_part("DAV-HL-G-1"))
    with pytest.raises(PermissionDenied):
        supplements.add_size(harness, "M", actor=lender)
    with pytest.raises(PermissionDenied):
        supplements.add_sizes({harness.pk: "M"}, actor=lender)
    client.force_login(lender)

    url = reverse("stocktake:size", args=[harness.pk])
    answers = [
        client.post(url, {"groesse": "M"}),
        client.get(reverse("stocktake:sizes")),
        client.post(reverse("stocktake:sizes"), {f"groesse-{harness.pk}": "M"}),
        client.post(reverse("stocktake:labels_printed")),
    ]

    assert [answer.status_code for answer in answers] == [403] * 4
    harness.refresh_from_db()
    assert harness.size == ""


def test_scan_offers_only_what_the_person_may_do(
    client: Client, make_part: MakePart, trainer: User, lender: User
) -> None:
    make_part("DAV-HL-G-1")
    make_part("DAV-HL-G-2", size="M")
    make_part("DAV-HL-H-1")
    url = reverse("stocktake:scan", args=[services.start(actor=trainer).pk])

    def offered(user: User, ei: str) -> set[str]:
        client.force_login(user)
        answer = client.post(url, {"ei": ei, "client_id": uuid4()}, headers=JSON).json()
        return {name for name in answer if name.endswith("_url")}

    assert offered(lender, "DAV-HL-G-1") == {"label_url"}
    assert offered(trainer, "DAV-HL-G-1") == {"label_url", "size_url", "photo_url"}
    assert offered(trainer, "DAV-HL-G-2") == {"label_url", "photo_url"}
    assert offered(trainer, "DAV-HL-H-1") == {"label_url", "photo_url"}
    assert offered(trainer, "DAV-HL-G-404") == set()


def test_list_of_parts_without_size(client: Client, make_part: MakePart, trainer: User) -> None:
    first, second, third = (component(make_part(f"DAV-HL-G-{n}")) for n in (1, 2, 3))
    make_part("DAV-HL-G-4", size="S")
    retired = make_part("DAV-HL-G-5")
    record_event(retired, EventKind.RETIRED, actor=None, comment="Testgrund")
    helmet = component(make_part("DAV-HL-H-1"))
    client.force_login(trainer)
    url = reverse("stocktake:sizes")

    assert list(supplements.without_size(None)) == [first, second, third]
    page = client.get(url).content.decode()
    assert "3 Bauteile ohne Größe" in page
    assert "DAV-HL-H-1" in client.get(url, {"art": "H"}).content.decode()

    supplements.add_size(third, "L", actor=trainer)  # inzwischen von jemand anderem
    values = {f"groesse-{first.pk}": "M", f"groesse-{second.pk}": "", f"groesse-{third.pk}": "S"}
    page = client.post(url, values, follow=True).content.decode()

    assert "1 Größe gespeichert" in page
    assert "schon die Größe L" in page
    assert list(supplements.without_size(None)) == [second]
    assert component(helmet.part).size == ""


def test_labels_are_noted_printed_and_ticked_off(
    client: Client, make_part: MakePart, trainer: User, lender: User
) -> None:
    first, second = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    client.force_login(lender)
    for _ in range(2):  # doppelt getippt
        assert client.post(reverse("stocktake:label", args=[first.pk])).status_code == 200
    assert "Etiketten zum Drucken" not in client.get(reverse("stocktake:index")).content.decode()

    client.force_login(trainer)
    page = client.get(reverse("stocktake:index")).content.decode()
    [link] = re.findall(r'href="([^"]*etiketten/\?teil=[^"]*)"', page)
    assert client.get(link.replace("&amp;", "&"))["Content-Type"] == "application/pdf"
    [note] = re.findall(r'name="etikett" value="(\d+)"', page)
    supplements.note_label(second, actor=lender)  # kam nach dem Drucken dazu
    client.post(reverse("stocktake:labels_printed"), {"etikett": note})

    assert [entry.part for entry in LabelNote.objects.all()] == [second]


def test_retired_part_gets_no_label(make_part: MakePart, lender: User) -> None:
    noted, retired = make_part(), make_part()
    supplements.note_label(noted, actor=lender)
    for part in (noted, retired):
        record_event(part, EventKind.RETIRED, actor=None, comment="Testgrund")

    with pytest.raises(StocktakeError, match="ausgesondert"):
        supplements.note_label(retired, actor=lender)
    assert supplements.noted_labels() == []


def test_viewer_cannot_note_labels(client: Client, make_part: MakePart) -> None:
    viewer = make_inspector(role=Role.VIEWER, qualified=False)
    part = make_part()
    with pytest.raises(PermissionDenied):
        supplements.note_label(part, actor=viewer)
    client.force_login(viewer)

    assert client.post(reverse("stocktake:label", args=[part.pk])).status_code == 403
    assert not LabelNote.objects.exists()
