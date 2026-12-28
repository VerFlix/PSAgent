"""Modellkatalog im Browser (#224, Punkt 2): Liste, Seite, ändern, zusammenführen, GAL."""

from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from accounts.models import Role, User
from inventory import catalog, photos
from inventory.models import Component, Document, EquipmentModel, Part, Photo
from inventory.services import attach_document, link_document
from tests import html_forms
from tests.helpers import make_inspector, make_photo
from tests.inventory.conftest import MakeProduct

pytestmark = pytest.mark.django_db
MAKER = "Beispiel Bergsport"
PDF = b"%PDF-1.4 kuenstliche GAL\n%%EOF\n"


@pytest.fixture
def trainer(client: Client) -> User:
    user = make_inspector(role=Role.TRAINER, qualified=False)
    client.force_login(user)
    return user


def model_of(part: Part) -> EquipmentModel:
    model = part.components.get().equipment_model
    assert model is not None
    return model


def names(*parts: Part) -> list[str]:
    return [part.components.get().model_name for part in parts]


def url(view: str, model: EquipmentModel) -> str:
    return reverse(f"inventory:{view}", args=[model.pk])


def get(client: Client, address: str, **data: Any) -> str:
    response = client.get(address, data)
    assert response.status_code == 200
    return response.content.decode()


def post(client: Client, address: str, data: dict[str, Any]) -> str:
    response = client.post(address, data, follow=True)
    assert response.status_code == 200
    return response.content.decode()


def form_data(html: str, containing: str = "model_name") -> dict[str, Any]:
    """Was der Browser schickt; Felder mit einem Wert als Text."""
    data = html_forms.form_data(html, containing)
    return {name: value[0] if len(value) == 1 else value for name, value in data.items()}


# --- Liste und Seite ---


def test_list_shows_models_and_search(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    make_product(model_name="Kestrel")
    make_product(model_name="kestrel", standard="EN 1")
    make_product(manufacturer="Muster Alpin", model_name="Seil 9,8")

    html = get(client, reverse("inventory:model_list"))

    assert "Muster Alpin Seil 9,8" in html and "1 Teil mit anderen Angaben" in html
    assert "Ähnliche Schreibweisen" not in html
    found = get(client, reverse("inventory:model_list"), q="ALPIN  seil")
    assert "Seil 9,8" in found and "Kestrel" not in found
    assert "Kein Modell gefunden" in get(client, reverse("inventory:model_list"), q="Zzz")


def test_empty_list(client: Client, trainer: User) -> None:
    assert "Noch keine Modelle" in get(client, reverse("inventory:model_list"))


def test_list_suggests_similar_spellings(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    models = [model_of(make_product(model_name=name)) for name in ("Kestral", "Kestrel", "A5")]

    html = get(client, reverse("inventory:model_list"))

    link = f"?modell={models[0].pk}&amp;modell={models[1].pk}"
    assert "Ähnliche Schreibweisen" in html and html.count(link) == 1


def test_page_shows_parts_deviations_and_gal(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    part, other = make_product("TST-A1"), make_product("TST-A2", standard="EN 1")
    attach_document(
        [part], link_document("https://example.org/a.pdf", title="GAL Einzeln"), actor=trainer
    )

    html = get(client, url("model_detail", model_of(part)))

    assert "2 Teile im Bestand" in html and "TST-A1" in html and "TST-A2" in html
    assert "Teile mit anderen Angaben" in html and "EN 1<" in html
    assert "GAL Einzeln" in html and "an 1 von 2 Teilen" in html
    assert "Modell löschen" not in html
    page = get(client, reverse("inventory:part_detail", args=[other.pk]))
    assert url("model_detail", model_of(part)) in page


def test_part_page_hides_the_catalogue_from_viewers(
    client: Client, make_product: MakeProduct
) -> None:
    part = make_product()
    client.force_login(make_inspector(role=Role.LENDER, qualified=False))

    page = get(client, reverse("inventory:part_detail", args=[part.pk]))
    listing = get(client, reverse("inventory:part_list"))

    assert "/teile/modelle/" not in page and "/teile/modelle/" not in listing


def test_lender_is_rejected(client: Client, make_product: MakeProduct) -> None:
    """Verbotener Fall mit echten Daten: weder Seite noch Änderung noch Zusammenführen."""
    parts = make_product(model_name="A"), make_product(model_name="B")
    model, other = map(model_of, parts)
    client.force_login(make_inspector(role=Role.LENDER, qualified=False))

    edit = {"manufacturer": MAKER, "model_name": "C", "confirm": "1"}
    merge = {"modell": [model.pk, other.pk], "ziel": model.pk, "confirm": "1"}
    answers = [
        client.get(url("model_detail", model)),
        client.post(url("model_edit", model), edit),
        client.post(reverse("inventory:model_merge"), merge),
        client.post(url("model_gal_add", model), {"gal_url": "https://example.org/a.pdf"}),
    ]

    assert [answer.status_code for answer in answers] == [403] * 4
    assert names(*parts) == ["A", "B"] and not Document.objects.exists()


# --- Ändern ---


def test_edit_shows_the_parts_before_saving(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    parts = [make_product(f"TST-E{number}", model_name="Kestrl") for number in range(3)]
    address = url("model_edit", model_of(parts[0]))
    data = form_data(get(client, address)) | {"model_name": "Kestrel"}

    confirm = post(client, address, data)

    assert "3 Teile im Bestand werden geändert" in confirm
    assert "TST-E0, TST-E1, TST-E2" in confirm and names(*parts) == ["Kestrl"] * 3

    done = post(client, address, form_data(confirm) | {"confirm": "1"})

    assert "Geänderte Teile: 3." in done and names(*parts) == ["Kestrel"] * 3


def test_back_keeps_the_input(client: Client, trainer: User, make_product: MakeProduct) -> None:
    address = url("model_edit", model_of(make_product()))
    data = form_data(get(client, address)) | {"model_name": "Kestrel"}

    form = post(client, address, form_data(post(client, address, data)) | {"back": "1"})

    assert form_data(form)["model_name"] == "Kestrel" and "Weiter zur Bestätigung" in form


def test_new_part_after_the_preview_asks_again(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    part = make_product(model_name="Kestrl")
    address = url("model_edit", model_of(part))
    confirm = post(client, address, form_data(get(client, address)) | {"model_name": "Kestrel"})
    late = make_product(model_name="Kestrl")

    again = post(client, address, form_data(confirm) | {"confirm": "1"})

    assert "Inzwischen hat sich etwas geändert" in again and "2 Teile im Bestand" in again
    assert names(part, late) == ["Kestrl"] * 2
    post(client, address, form_data(again) | {"confirm": "1"})
    assert names(part, late) == ["Kestrel"] * 2


def test_foreign_change_is_kept(client: Client, trainer: User, make_product: MakeProduct) -> None:
    """Wer nur den Namen ändert, setzt eine inzwischen geänderte Norm nicht zurück (#271)."""
    part = make_product(model_name="Kestrl")
    model = model_of(part)
    address = url("model_edit", model)
    opened = form_data(get(client, address))
    values = catalog.values_of(model) | {"standard": "EN 2"}
    catalog.apply(catalog.plan(model, values), actor=trainer)

    confirm = post(client, address, opened | {"model_name": "Kestrel"})
    post(client, address, form_data(confirm) | {"confirm": "1"})

    stored = part.components.get()
    assert (stored.model_name, stored.standard) == ("Kestrel", "EN 2")


def test_same_field_changed_by_someone_else(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    model = model_of(make_product(model_name="Kestrl"))
    address = url("model_edit", model)
    opened = form_data(get(client, address))
    values = catalog.values_of(model) | {"standard": "EN 2"}
    catalog.apply(catalog.plan(model, values), actor=trainer)

    confirm = post(client, address, opened | {"standard": "EN 3"})

    assert "Jemand anderes hat dasselbe Feld" in confirm and "<td>EN 2</td>" in confirm


def test_deviating_parts_are_aligned(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    part, other = make_product(), make_product(standard="EN 1")
    model = model_of(part)
    data = form_data(get(client, url("model_detail", model)))

    confirm = post(client, url("model_edit", model), data)
    assert "1 Teil im Bestand wird geändert" in confirm and "Zurück zum Formular" not in confirm
    assert "Eigene Norm bleibt" not in confirm
    post(client, url("model_edit", model), form_data(confirm) | {"confirm": "1"})

    assert other.components.get().standard == "EN 12277"


def test_other_standard_stays_and_is_named(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    """Wer nur den Namen ändert, sieht, welche Teile eine andere Norm haben, und lässt sie so."""
    part = make_product(model_name="Kestrl", standard="EN 12277:2015")
    old = make_product("TST-ALT", model_name="Kestrl", standard="EN 12277:2007")
    address = url("model_edit", model_of(part))

    confirm = post(client, address, form_data(get(client, address)) | {"model_name": "Kestrel"})
    done = post(client, address, form_data(confirm) | {"confirm": "1"})

    kept = confirm[confirm.index("Eigene Norm bleibt") :]
    assert "<td>EN 12277:2007</td>" in kept and "<td>TST-ALT</td>" in kept
    assert old.components.get().standard == "EN 12277:2007" and names(part, old) == ["Kestrel"] * 2
    assert "Teile an das Modell angleichen" in done


def test_unchanged_form(client: Client, trainer: User, make_product: MakeProduct) -> None:
    address = url("model_edit", model_of(make_product()))

    assert "Keine Änderungen." in post(client, address, form_data(get(client, address)))


def test_taken_name_offers_the_merge(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    model, other = model_of(make_product(model_name="A")), model_of(make_product(model_name="B"))
    address = url("model_edit", model)

    html = post(client, address, form_data(get(client, address)) | {"model_name": "b"})

    assert "gibt es schon" in html and f"?modell={model.pk}&amp;modell={other.pk}" in html
    assert form_data(html)["model_name"] == "b"


@pytest.mark.parametrize("missing", ["manufacturer", "model_name"])
def test_required_fields(
    client: Client, trainer: User, make_product: MakeProduct, missing: str
) -> None:
    address = url("model_edit", model_of(make_product()))

    html = post(client, address, form_data(get(client, address)) | {missing: " "})

    assert 'class="error"' in html and "bestätigen" not in html


# --- Zusammenführen ---


def test_merge_needs_two_models(client: Client, trainer: User, make_product: MakeProduct) -> None:
    model = model_of(make_product())

    html = client.get(
        reverse("inventory:model_merge"), {"modell": [str(model.pk), "x"]}, follow=True
    )

    assert "mindestens zwei Modelle" in html.content.decode()


def test_merge_after_choice_and_confirmation(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    right, wrong, second = (
        make_product(f"TST-Z{number}", model_name=name)
        for number, name in enumerate(["Kestrel", "Kestrl", "Kestrl"])
    )
    target, source = model_of(right), model_of(wrong)
    for part in (right, wrong):
        photos.save_photo(
            part, make_photo(), "a.jpg", component=part.components.get(), actor=trainer
        )
    catalog.add_document(
        source, link_document("https://example.org/a.pdf", title="GAL Kestrel"), actor=trainer
    )
    address = reverse("inventory:model_merge")
    choice = get(client, address, modell=[target.pk, source.pk])
    data = {"modell": [target.pk, source.pk]}

    assert " checked" not in choice and choice.count("mit Foto") == 2
    assert "Bitte ein Modell auswählen" in post(client, address, data)

    confirm = post(client, address, data | {"ziel": target.pk})
    assert "3 Teile im Bestand werden geändert" in confirm and "gelöscht wird" in confirm
    assert "neu an 1 Teil<" in confirm and names(wrong, second) == ["Kestrl"] * 2
    stand = form_data(confirm, "stand")["stand"]
    back = post(client, address, data | {"ziel": target.pk, "stand": stand, "back": "1"})
    assert back.count(" checked") == 1

    done = post(client, address, data | {"ziel": target.pk, "stand": stand, "confirm": "1"})

    assert "Zusammengeführt. Geänderte Teile: 3." in done
    assert names(right, wrong, second) == ["Kestrel"] * 3
    assert EquipmentModel.objects.get() == target and Photo.objects.count() == 1


# --- Anlegen, GAL, löschen ---


def test_create_and_delete(client: Client, trainer: User) -> None:
    address = reverse("inventory:model_create")
    data = {"manufacturer": MAKER, "model_name": "Kestrel", "standard": "EN 12277"}

    created = post(client, address, data)
    model = EquipmentModel.objects.get()

    assert "Keine Teile im Bestand" in created and model.created_by == trainer
    again = post(client, address, data | {"model_name": "KESTREL"})
    assert "gibt es schon" in again and form_data(again)["model_name"] == "KESTREL"
    assert "gelöscht" in post(client, url("model_delete", model), {})
    assert not EquipmentModel.objects.exists()


def test_model_with_parts_is_not_deleted(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    model = model_of(make_product())

    assert "lässt sich nicht löschen" in post(client, url("model_delete", model), {})
    assert Component.objects.get().equipment_model == model


def test_merge_page_says_that_the_standard_stays_empty(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    target = make_product(model_name="Kestrel", standard="")
    others = [make_product(model_name=n, standard=s) for n, s in (("A", "EN 1"), ("B", "EN 2"))]
    chosen = [model_of(part).pk for part in (target, *others)]

    html = post(client, reverse("inventory:model_merge"), {"modell": chosen, "ziel": chosen[0]})

    assert "„gem. EN“ bleibt am Modell leer" in html


def test_gal_upload_adopt_and_release(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    part, other = make_product(), make_product()
    model = model_of(part)
    single = link_document("https://example.org/a.pdf", title="GAL Einzeln")
    attach_document([part], single, actor=trainer)
    address = url("model_gal_add", model)

    upload = SimpleUploadedFile("gal.pdf", PDF, content_type="application/pdf")
    first = post(client, address, {"gal_file": upload})
    asked = post(client, address, {"dokument": single.pk})

    # Erst fragen: Von den Teilen lässt sich die GAL nicht mehr entfernen.
    assert "neu an 1 Teil im Bestand" in asked and "nicht wieder entfernen" in asked
    assert model.documents.count() == other.documents.count() == 1
    second = post(client, address, form_data(asked, "dokument") | {"confirm": "1"})
    assert "Teile, die sie neu haben: 2." in first and "Teile, die sie neu haben: 1." in second
    again = post(client, address, {"dokument": single.pk, "confirm": "1"})
    assert "gilt schon für das Modell" in again
    assert other.documents.count() == model.documents.count() == 2
    released = post(client, url("model_gal_remove", model), {"dokument": single.pk})
    assert "gilt nicht mehr für neue Teile" in released
    assert model.documents.count() == 1 and part.documents.count() == 2


def test_gal_errors_stay_on_the_page(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    model = model_of(make_product())
    foreign = link_document("https://example.org/fremd.pdf", title="Fremd")
    address = url("model_gal_add", model)

    assert "Bitte eine GAL-Datei oder einen Link" in post(client, address, {})
    # Nur eine GAL, die schon an einem Teil dieses Modells hängt, lässt sich übernehmen.
    assert "Bitte eine GAL-Datei" in post(client, address, {"dokument": foreign.pk})
    bad = SimpleUploadedFile("gal.pdf", b"kein PDF", content_type="application/pdf")
    assert 'role="alert"' in post(client, address, {"gal_file": bad})
    assert not model.documents.exists()


def test_new_part_gets_the_gal(client: Client, trainer: User, make_product: MakeProduct) -> None:
    model = model_of(make_product(model_name="Kestrel"))
    catalog.add_document(
        model, link_document("https://example.org/a.pdf", title="GAL Kestrel"), actor=trainer
    )
    address = reverse("inventory:product_create")
    data = {"bauteil-manufacturer": MAKER, "bauteil-model_name": "Kestrel", "bauteil-ei": "TST-N1"}

    html = post(client, address, form_data(get(client, address), "bauteil-ei") | data)

    assert "GAL Kestrel" in html and "Keine GAL hinterlegt" not in html
