"""Serienanlage (#224, Punkt 3): gleiche Teile eines Modells in einem Schritt anlegen.

Dass Viewer und Verleiher abgewiesen werden, prüft `tests/test_url_rights.py` für jede URL; hier
steht der Dienst selbst.
"""

from datetime import date
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from accounts.models import Role, User
from inventory import catalog
from inventory.models import (
    Component,
    ComponentRecord,
    EquipmentModel,
    EventKind,
    Part,
    PartEvent,
    PartStatus,
)
from inventory.series import MAX_SERIES, create_series
from inventory.services import (
    InventoryError,
    component_problems,
    link_document,
    part_problems,
)
from lending.services import unavailability_reasons
from tests import html_forms
from tests.helpers import make_inspector
from tests.inventory.conftest import MakeProduct

pytestmark = pytest.mark.django_db
URL = reverse("inventory:series_create")
SHARED = {
    "designation": "Klettergurt",
    "standard": "EN 12277:2015",
    "year_of_manufacture": 2026,
    "purchase_date": date(2026, 12, 1),
    "first_use_date": None,
    "size": "M",
}


@pytest.fixture
def trainer(client: Client) -> User:
    user = make_inspector(role=Role.TRAINER, qualified=False)
    client.force_login(user)
    return user


@pytest.fixture
def model(db: None) -> EquipmentModel:
    values = {
        "manufacturer": "Beispiel Bergsport",
        "model_name": "Kestrel",
        "standard": "EN 12277",
    }
    return catalog.create_model(values, actor=make_inspector(role=Role.TRAINER, qualified=False))


def rows(*eis: str) -> list[dict[str, str]]:
    return [{"ei": ei, "serial_number": f"SN-{ei}", "size": ""} for ei in eis]


def eis() -> list[str]:
    return list(Component.objects.order_by("pk").values_list("ei", flat=True))


# --- Dienst ---


def test_series_creates_new_parts_of_the_model(model: EquipmentModel, trainer: User) -> None:
    gal = link_document("https://example.org/kestrel.pdf", title="GAL", actor=trainer)
    catalog.add_document(model, gal, actor=trainer)
    wanted = rows("TST-G1", "TST-G2")
    wanted[1]["size"] = "K1"

    parts = create_series(model, SHARED, wanted, actor=trainer)

    assert [part.name for part in parts] == ["Klettergurt Kestrel"] * 2
    components = [part.components.get() for part in parts]
    assert [(c.ei, c.serial_number, c.size) for c in components] == [
        ("TST-G1", "SN-TST-G1", "M"),
        ("TST-G2", "SN-TST-G2", "K1"),
    ]
    for part, component in zip(parts, components, strict=True):
        assert component.equipment_model == model
        assert (component.manufacturer, component.model_name) == ("Beispiel Bergsport", "Kestrel")
        assert (component.standard, component.year_of_manufacture) == ("EN 12277:2015", 2026)
        assert component.purchase_date == date(2026, 12, 1)
        assert list(part.documents.all()) == [gal]
        assert part.created_by == trainer
    model.refresh_from_db()
    assert model.standard == "EN 12277"  # Die Norm am Modell bleibt, wie sie ist.


def test_series_parts_are_new_and_not_available(model: EquipmentModel, trainer: User) -> None:
    for part in create_series(model, SHARED, rows("TST-G1", "TST-G2"), actor=trainer):
        assert part.status() == PartStatus.NEW
        assert unavailability_reasons(part, date(2026, 12, 29), date(2026, 12, 30))


def test_series_is_recorded_like_single_parts(model: EquipmentModel, trainer: User) -> None:
    create_series(model, SHARED, rows("TST-G1", "TST-G2"), actor=trainer)

    assert ComponentRecord.objects.count() == 2
    assert component_problems() == [] and part_problems() == []


@pytest.mark.parametrize("second", ["TST-ALT", "tst- alt", "TST-G1"])
def test_a_taken_ei_stops_the_whole_series(
    second: str, model: EquipmentModel, trainer: User, make_product: MakeProduct
) -> None:
    """Alle Teile oder keines, auch wenn die EI erst zwischen Prüfen und Speichern vergeben wird."""
    make_product("TST-ALT")

    with pytest.raises(InventoryError, match="schon vergeben"):
        create_series(model, SHARED, rows("TST-G1", second), actor=trainer)

    assert eis() == ["TST-ALT"]
    assert ComponentRecord.objects.count() == 1


@pytest.mark.parametrize("role", [Role.LENDER, Role.VIEWER])
def test_series_needs_the_right_to_manage_parts(role: Role, model: EquipmentModel) -> None:
    person = make_inspector(role=role, qualified=False)

    with pytest.raises(PermissionDenied):
        create_series(model, SHARED, rows("TST-G1"), actor=person)

    assert not Part.objects.exists()


def test_series_without_rows_or_model_is_refused(model: EquipmentModel, trainer: User) -> None:
    with pytest.raises(InventoryError, match="mindestens"):
        create_series(model, SHARED, [], actor=trainer)
    with pytest.raises(InventoryError, match="Höchstens"):
        too_many = rows(*[f"TST-{n}" for n in range(MAX_SERIES + 1)])
        create_series(model, SHARED, too_many, actor=trainer)
    catalog.delete_model(model, actor=trainer)
    with pytest.raises(InventoryError, match="nicht mehr"):
        create_series(model, SHARED, rows("TST-G1"), actor=trainer)

    assert not Part.objects.exists()


# --- Im Browser ---


def get(client: Client, address: str = URL, **data: Any) -> str:
    response = client.get(address, data)
    assert response.status_code == 200
    return response.content.decode()


def entry_form(client: Client, model: EquipmentModel, **choice: Any) -> dict[str, Any]:
    """Das ausgefüllte Formular aus Schritt 2, wie es der Browser schickt."""
    html = get(client, modell=model.pk, **{"art": "G", "anzahl": 3, "ab": "", **choice})
    assert "Es ist noch nichts angelegt" not in html
    assert html_forms.duplicate_ids(html) == []
    return dict(html_forms.form_data(html, "teile-TOTAL_FORMS"))


def test_start_page_leads_from_the_model(
    client: Client, trainer: User, model: EquipmentModel, make_product: MakeProduct
) -> None:
    make_product("DAV-HL-KS-7", manufacturer="Beispiel Bergsport", model_name="Kestrel")
    link = f"{URL}?modell={model.pk}"

    assert link in get(client, reverse("inventory:model_detail", args=[model.pk]))
    assert URL in get(client, reverse("inventory:part_list"))
    form = html_forms.form_data(get(client, link), "anzahl")

    assert form["modell"] == [str(model.pk)]
    assert form["art"] == ["KS"]  # wie die vorhandenen Teile des Modells


def test_start_page_without_models_points_to_the_catalog(client: Client, trainer: User) -> None:
    assert reverse("inventory:model_create") in get(client)


@pytest.mark.parametrize(
    ("choice", "message"),
    [
        ({"modell": 999999}, "Das Modell gibt es nicht mehr"),
        ({"modell": ""}, "Bitte ein Modell wählen"),
        ({"art": ""}, "Dieses Feld ist zwingend erforderlich"),
        ({"anzahl": MAX_SERIES + 1}, f"kleiner oder gleich {MAX_SERIES}"),
        ({"anzahl": 0}, "größer oder gleich 1"),
        ({"ab": 0}, "größer oder gleich 1"),
    ],
)
def test_start_page_explains_what_is_missing(
    choice: dict[str, Any], message: str, client: Client, trainer: User, model: EquipmentModel
) -> None:
    html = get(client, **{"modell": model.pk, "art": "G", "anzahl": 3, "ab": "", **choice})

    assert message in html
    assert "teile-TOTAL_FORMS" not in html


def test_form_is_prefilled(
    client: Client, trainer: User, model: EquipmentModel, make_product: MakeProduct
) -> None:
    make_product("DAV-HL-G-143")

    data = entry_form(client, model)

    assert [data[f"teile-{n}-ei"] for n in range(3)] == [
        ["DAV-HL-G-144"],
        ["DAV-HL-G-145"],
        ["DAV-HL-G-146"],
    ]
    assert data["standard"] == ["EN 12277"]
    assert data["designation"] == ["Klettergurt"]
    assert data["first_use_date"] == [""]


def test_designation_follows_the_parts_of_the_model(
    client: Client, trainer: User, model: EquipmentModel, make_product: MakeProduct
) -> None:
    make_product(
        "TST-1",
        manufacturer="Beispiel Bergsport",
        model_name="Kestrel",
        designation="Kombigurt",
    )

    assert entry_form(client, model)["designation"] == ["Kombigurt"]


def test_numbers_can_start_elsewhere(
    client: Client, trainer: User, model: EquipmentModel, make_product: MakeProduct
) -> None:
    make_product("DAV-HL-G-21")

    data = entry_form(client, model, ab=20)

    assert [data[f"teile-{n}-ei"] for n in range(3)] == [
        ["DAV-HL-G-20"],
        ["DAV-HL-G-22"],
        ["DAV-HL-G-23"],
    ]


def test_other_kinds_leave_the_ei_empty(
    client: Client, trainer: User, model: EquipmentModel
) -> None:
    data = entry_form(client, model, art="andere")

    assert [data[f"teile-{n}-ei"] for n in range(3)] == [[""]] * 3
    assert data["designation"] == [""]


def test_series_is_created_and_offers_all_labels(
    client: Client, trainer: User, model: EquipmentModel
) -> None:
    data = entry_form(client, model)
    data |= {"year_of_manufacture": "2026", "size": "M", "teile-1-size": "XL"}
    data |= {f"teile-{n}-serial_number": f"SN-{n}" for n in range(3)}

    response = client.post(URL, data, follow=True)
    html = response.content.decode()

    assert eis() == ["DAV-HL-G-1", "DAV-HL-G-2", "DAV-HL-G-3"]
    sizes = Component.objects.order_by("pk").values_list("size", "year_of_manufacture")
    assert list(sizes) == [("M", 2026), ("XL", 2026), ("M", 2026)]
    assert "3 Teile angelegt" in html and "ersten PSA-Prüfung" in html
    labels = html_forms.form_data(html, "start")
    assert labels["teil"] == [str(part.pk) for part in Part.objects.order_by("pk")]
    pdf = client.get(reverse("inventory:part_labels"), labels)
    assert pdf["Content-Type"] == "application/pdf"


def test_rows_without_ei_are_left_out(client: Client, trainer: User, model: EquipmentModel) -> None:
    """Kamen nur zwei von drei Teilen an, leert man die EI der dritten Zeile."""
    data = entry_form(client, model) | {"teile-1-ei": "  "}

    client.post(URL, data)

    assert eis() == ["DAV-HL-G-1", "DAV-HL-G-3"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"teile-1-ei": "dav-hl-g-99"}, "ist schon vergeben"),
        ({"teile-1-ei": "DAV-HL- G-100"}, "steht mehrfach in der Serie"),
        ({"teile-1-ei": "", "teile-1-serial_number": "SN-1"}, "Bitte eine EI angeben"),
        (
            {f"teile-{n}-ei": "" for n in range(3)} | {"teile-0-serial_number": ""},
            "mindestens eine",
        ),
        ({"year_of_manufacture": "1800"}, "Herstellungsjahr"),
    ],
)
def test_an_error_creates_nothing_and_keeps_the_entries(
    change: dict[str, str],
    message: str,
    client: Client,
    trainer: User,
    model: EquipmentModel,
    make_product: MakeProduct,
) -> None:
    make_product("DAV-HL-G-99")
    data = entry_form(client, model) | {"teile-0-serial_number": "SN-0"} | change

    response = client.post(URL, data)
    html = response.content.decode()

    assert response.status_code == 200 and message in html
    assert ("Es ist noch nichts angelegt" in html) != ("vergeben" in message)
    assert eis() == ["DAV-HL-G-99"]
    again = html_forms.form_data(html, "teile-TOTAL_FORMS")
    assert again["teile-0-serial_number"] == [data["teile-0-serial_number"]]
    assert again["modell"] == [str(model.pk)]


def test_sending_a_series_twice_points_to_the_existing_parts(
    client: Client, trainer: User, model: EquipmentModel
) -> None:
    """Ohne Skript kommt ein Doppelklick zweimal an; der zweite sagt nicht „nichts angelegt“."""
    data = entry_form(client, model)
    client.post(URL, data)

    html = client.post(URL, data).content.decode()

    assert len(eis()) == 3
    assert "Es ist noch nichts angelegt" not in html
    assert "Vielleicht ist die Serie schon angelegt" in html
    first = Component.objects.get(ei="DAV-HL-G-1")
    assert f'href="{reverse("inventory:part_detail", args=[first.part_id])}"' in html


def test_a_taken_ei_of_a_retired_part_leads_to_that_part(
    client: Client, trainer: User, model: EquipmentModel
) -> None:
    """Die Teileliste zeigt ausgesonderte Teile nicht; ihre EI bleibt trotzdem vergeben."""
    data = entry_form(client, model)
    client.post(URL, data)
    part = Part.objects.get(components__ei="DAV-HL-G-1")
    PartEvent.objects.create(part=part, kind=EventKind.RETIRED, comment="Gurtband verschlissen")

    html = client.post(URL, data).content.decode()

    url = reverse("inventory:part_detail", args=[part.pk])
    assert f'href="{url}"' in html
    assert "Gurtband verschlissen" in client.get(url).content.decode()


def test_vanished_model_keeps_the_entries(
    client: Client, trainer: User, model: EquipmentModel, make_product: MakeProduct
) -> None:
    """Inzwischen zusammengeführt: anderes Modell wählen, ohne alles neu zu tippen."""
    data = entry_form(client, model) | {"teile-0-serial_number": "SN-0"}
    catalog.delete_model(model, actor=trainer)
    make_product("TST-1", model_name="Falco")

    html = client.post(URL, data).content.decode()

    assert "Das Modell gibt es nicht mehr" in html and "Falco" in html
    assert eis() == ["TST-1"]
    again = html_forms.form_data(html, "teile-TOTAL_FORMS")
    assert again["teile-0-serial_number"] == ["SN-0"]
    client.post(URL, again | {"modell": str(EquipmentModel.objects.get().pk)})
    assert Component.objects.filter(model_name="Falco").count() == 4


def test_same_serial_number_is_pointed_out(
    client: Client, trainer: User, model: EquipmentModel
) -> None:
    """Zweimal gescannt? Angelegt wird trotzdem: Chargennummern sind für alle gleich."""
    data = entry_form(client, model)
    data |= {"teile-0-serial_number": "SN 7", "teile-2-serial_number": "sn7"}

    html = client.post(URL, data, follow=True).content.decode()

    assert len(eis()) == 3
    assert "Gleiche Seriennummer SN 7 bei DAV-HL-G-1, DAV-HL-G-3" in html


def test_no_ppe_is_not_offered_and_not_accepted(client: Client, model: EquipmentModel) -> None:
    """Festlegung (Felix, 29.12.2026): „keine PSA“ gibt es nur am einzelnen Teil."""
    client.force_login(make_inspector(role=Role.PPE_EXPERT))
    data = entry_form(client, model)
    assert "no_ppe" not in data

    client.post(URL, data | {"no_ppe": "on"})

    assert {part.status() for part in Part.objects.all()} == {PartStatus.NEW}


def test_model_without_gal_is_pointed_out(
    client: Client, trainer: User, model: EquipmentModel
) -> None:
    choice: dict[str, Any] = {"modell": model.pk, "art": "G", "anzahl": 1}
    assert "Das Modell hat noch keine GAL" in get(client, **choice)

    gal = link_document("https://example.org/kestrel.pdf", title="GAL Kestrel", actor=trainer)
    catalog.add_document(model, gal, actor=trainer)

    html = get(client, **choice)
    assert "Das Modell hat noch keine GAL" not in html and "GAL Kestrel" in html


def test_label_page_without_parts_leads_back(client: Client, trainer: User) -> None:
    for query in ("", "?teil=999999", "?teil=x", f"?teil={10**30}"):
        response = client.get(reverse("inventory:series_done") + query)
        assert response.status_code == 302 and response["Location"] == URL
