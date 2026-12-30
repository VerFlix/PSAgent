"""Vollständige Sicherung als ZIP (Parität 11): nur Admin, ohne Zugangsdaten, prüfbar."""

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.conf import settings
from django.http import HttpResponse
from django.test import Client, override_settings
from django.urls import reverse

from accounts.counter import issue_qr, set_pin
from accounts.devices import register_device
from accounts.enrollment import create_token
from accounts.models import ClubDevice, CounterCredential, EnrollmentToken, Passkey, Role
from counter.config import DEFAULT_KINDS, configure
from inspections import services
from inspections.models import Outcome, ResultPhoto, RoundPhoto
from inventory import damage_photos
from inventory.models import DamagePhoto, DamagePhotoDraft, EventKind
from inventory.photos import save_photo
from inventory.services import create_product, record_event, store_document_file
from lending.services import create_borrower
from privacy.services import erase_borrower, set_hold
from psagent import backup
from tests.helpers import make_inspector, make_photo
from tests.yubikey_client import login_with_yubikey

pytestmark = pytest.mark.django_db
PASSWORD = "ein-langes-Test-Passwort-42"  # gitleaks:allow – künstliches Testpasswort


@pytest.fixture(autouse=True)
def media(tmp_path: Path) -> object:
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


def download(client: Client) -> zipfile.ZipFile:
    response = client.post(reverse("backup"))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/zip"
    assert "no-store" in response["Cache-Control"]
    return zipfile.ZipFile(io.BytesIO(response.content))


def test_parity_11_backup_contains_data_and_files(client: Client) -> None:
    admin = make_inspector(role=Role.ADMIN)
    login_with_yubikey(client, admin)
    part = create_product({"designation": "Helm", "ei": "TST-B1"})
    document = store_document_file(b"%PDF-1.4 GAL", "gal.pdf", title="GAL Helm")
    part.documents.add(document)
    create_borrower("Kim Beispiel", email="kim@example.org")

    archive = download(client)

    names = set(archive.namelist())
    assert {"daten.json", "pruefsummen.sha256", f"dateien/{document.sha256}.pdf"} <= names
    records = json.loads(archive.read("daten.json"))
    models = {record["model"] for record in records}
    assert {"inventory.part", "inventory.component", "lending.borrowercontact"} <= models
    assert any(r["fields"].get("name") == "Kim Beispiel" for r in records)


def test_parity_11_checksums_match(client: Client) -> None:
    login_with_yubikey(client, make_inspector(role=Role.ADMIN))
    store_document_file(b"%PDF-1.4 GAL", "gal.pdf", title="GAL")

    archive = download(client)

    lines = archive.read("pruefsummen.sha256").decode().splitlines()
    assert len(lines) == len(archive.namelist()) - 1
    for line in lines:
        digest, name = line.split("  ", 1)
        assert hashlib.sha256(archive.read(name)).hexdigest() == digest


def test_backup_contains_photos_with_checksums(client: Client) -> None:
    """Fotos der Ausrüstung (#216): unter dem Namen, der in `daten.json` steht."""
    login_with_yubikey(client, make_inspector(role=Role.ADMIN))
    photo = save_photo(
        create_product({"designation": "Helm", "ei": "TST-B2"}), make_photo(), "f.jpg", actor=None
    )

    archive = download(client)

    (record,) = [
        r for r in json.loads(archive.read("daten.json")) if r["model"] == "inventory.photo"
    ]
    checksums = archive.read("pruefsummen.sha256").decode()
    for field, file in (("image", photo.image), ("thumbnail", photo.thumbnail)):
        name = f"dateien/{record['fields'][field]}"
        content = Path(file.path).read_bytes()
        assert archive.read(name) == content
        assert f"{hashlib.sha256(content).hexdigest()}  {name}" in checksums


def test_missing_photo_file_does_not_stop_the_backup(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    login_with_yubikey(client, make_inspector(role=Role.ADMIN))
    part = create_product({"designation": "Helm", "ei": "TST-B3"})
    photo = save_photo(part, make_photo(), "f.jpg", actor=None)
    Path(photo.image.path).unlink()

    names = download(client).namelist()

    assert f"dateien/{photo.image.name}" not in names
    assert f"dateien/{photo.thumbnail.name}" in names
    assert f"ohne Fotodatei {photo.image.name}" in caplog.text


def test_backup_contains_finding_photos(
    client: Client, caplog: pytest.LogCaptureFixture, django_capture_on_commit_callbacks: Any
) -> None:
    """Befundfotos (#219), auch aus offenen Runden; mit Grund gelöschte fehlen mit Absicht."""
    admin = make_inspector(role=Role.ADMIN)
    login_with_yubikey(client, admin)
    colors = ("red", "blue", "green")
    parts = [create_product({"designation": "Gurt", "ei": f"TST-B{i}"}) for i in (4, 5, 6)]
    for part, color in zip(parts, colors, strict=True):
        round_ = services.start_round(actor=admin)
        services.collect(round_, part, actor=admin)
        services.add_photo(round_, part, make_photo(color), "f.jpg", actor=admin)
        if part != parts[-1]:
            services.record_result(round_, part, Outcome.DEFECT, actor=admin, comment="Naht offen")
            services.close_round(round_, actor=admin)
    kept, erased = ResultPhoto.objects.order_by("pk")
    pending = RoundPhoto.objects.get()
    with django_capture_on_commit_callbacks(execute=True):
        services.erase_photo(erased, "Person im Bild", actor=admin)

    archive = download(client)

    checksums = archive.read("pruefsummen.sha256").decode()
    for photo in (kept, pending):
        assert f"{photo.sha256}  dateien/{photo.image.name}" in checksums
        assert f"{photo.thumbnail_sha256}  dateien/{photo.thumbnail.name}" in checksums
    assert not [name for name in archive.namelist() if str(erased.image.name) in name]
    assert "fehlt" not in caplog.text
    models = {record["model"] for record in json.loads(archive.read("daten.json"))}
    assert {"inspections.resultphoto", "inspections.resultphotoerasure"} <= models


def test_backup_contains_damage_photos(
    client: Client, caplog: pytest.LogCaptureFixture, django_capture_on_commit_callbacks: Any
) -> None:
    """Schadensfotos (#220), auch noch nicht abgeschickte; mit Grund gelöschte fehlen."""
    admin = make_inspector(role=Role.ADMIN)
    login_with_yubikey(client, admin)
    parts = [create_product({"designation": "Gurt", "ei": f"TST-B{i}"}) for i in (7, 8, 9)]
    for part, color in zip(parts, ("red", "blue", "green"), strict=True):
        damage_photos.add_draft(part, make_photo(color), "f.jpg", actor=admin)
        if part != parts[-1]:
            record_event(part, EventKind.LOCKED, actor=admin, comment="Naht offen")
            damage_photos.attach(part, actor=admin)
    kept, erased = DamagePhoto.objects.order_by("pk")
    with django_capture_on_commit_callbacks(execute=True):
        damage_photos.erase(erased, "Person im Bild", actor=admin)

    archive = download(client)

    checksums = archive.read("pruefsummen.sha256").decode()
    for photo in (kept, DamagePhotoDraft.objects.get()):
        assert f"{photo.sha256}  dateien/{photo.image.name}" in checksums
        assert f"{photo.thumbnail_sha256}  dateien/{photo.thumbnail.name}" in checksums
    assert not [name for name in archive.namelist() if str(erased.image.name) in name]
    assert "fehlt" not in caplog.text
    models = {record["model"] for record in json.loads(archive.read("daten.json"))}
    assert {"inventory.damagephoto", "inventory.damagephotoerasure"} <= models


def test_backup_leaves_out_credentials(client: Client) -> None:
    """Geprüft wird gegen die wirklich gespeicherten Werte, nicht gegen den Namen eines Hashers."""
    admin = make_inspector(role=Role.ADMIN)
    admin.set_password(PASSWORD)
    admin.save()
    login_with_yubikey(client, admin)
    Passkey.objects.create(user=admin, name="YubiKey", credential_id=b"k1", public_key=b"\x01")
    create_token(admin)
    register_device("Tablet", actor=admin, response=HttpResponse(), counter=True)
    lender = make_inspector(role=Role.LENDER)
    set_pin(lender, "482915", actor=lender)
    issue_qr(lender, actor=lender)
    counter = CounterCredential.objects.get(user=lender)
    stored = [
        admin.password,
        counter.pin_hash,
        counter.qr_hash,
        EnrollmentToken.objects.get().token_hash,
        ClubDevice.objects.get().token_hash,
    ]

    archive = download(client)

    content = archive.read("daten.json").decode()
    assert all(stored)
    assert [value for value in stored if value in content] == []
    records = json.loads(content)
    assert not {record["model"] for record in records} & backup.LEFT_OUT
    users = [r for r in records if r["model"] == "accounts.user"]
    assert users and all("password" not in r["fields"] for r in users)


def test_left_out_models_exist() -> None:
    """Ein Tippfehler oder ein umbenanntes Modell ließe Zugangsdaten sonst wieder hinein."""
    known = {model._meta.label_lower for model in apps.get_models()}

    assert known >= backup.LEFT_OUT


def test_no_exported_field_is_named_like_a_credential() -> None:
    """Neue Zugangsdaten müssen bewusst ausgeschlossen werden (#167: Die Theken-PIN fehlte)."""
    suspicious = re.compile(r"password|passwd|token|secret|(^|_)(pin|qr|otp)(_|$)")
    found = {
        f"{model._meta.label_lower}.{field.name}"
        for model in backup._models()
        for field in model._meta.concrete_fields
        if suspicious.search(field.name)
    }

    assert found == {"accounts.user.password"}  # nimmt `USER_FIELDS_LEFT_OUT` heraus


def test_every_project_app_is_exported_or_left_out_on_purpose() -> None:
    project = {
        config.label
        for config in apps.get_app_configs()
        if Path(config.path).parent == settings.BASE_DIR and any(config.get_models())
    }

    assert project == set(backup.APPS) | backup.APPS_LEFT_OUT
    assert not set(backup.APPS) & backup.APPS_LEFT_OUT


def test_backup_contains_erasures_and_counter_settings(client: Client) -> None:
    """Löschprotokoll, Löschsperren (#63) und Einstellungen der Theke (#127) gehören dazu."""
    admin = make_inspector(role=Role.ADMIN)
    login_with_yubikey(client, admin)
    held, erased = create_borrower("Kim Beispiel"), create_borrower("Alex Muster")
    set_hold(held, "Schadensfall 7", actor=admin)
    erase_borrower(erased, actor=admin)
    configure(DEFAULT_KINDS, 3, actor=admin)

    content = download(client).read("daten.json").decode()

    fields = {r["model"]: r["fields"] for r in json.loads(content)}
    assert fields["privacy.erasurehold"]["borrower"] == held.pk
    assert fields["privacy.erasure"]["borrower"] == erased.pk
    assert fields["counter.countersetting"]["default_days"] == 3
    assert "Alex Muster" not in content


@pytest.mark.parametrize("role", [Role.PPE_EXPERT, Role.TRAINER, Role.LENDER, Role.VIEWER])
def test_only_admin_downloads_backup(role: Role, client: Client) -> None:
    client.force_login(make_inspector(role=role))

    assert client.post(reverse("backup")).status_code == 403


def test_backup_download_is_logged(client: Client, caplog: pytest.LogCaptureFixture) -> None:
    admin = make_inspector(role=Role.ADMIN)
    login_with_yubikey(client, admin)

    with caplog.at_level("WARNING", logger="psagent.audit"):
        download(client)

    assert f"Vollständige Sicherung heruntergeladen von {admin.username}" in caplog.text


def test_backup_page_explains_content(client: Client) -> None:
    login_with_yubikey(client, make_inspector(role=Role.ADMIN))

    html = client.get(reverse("backup")).content.decode()

    assert "Enthält Personendaten" in html and "Ohne Zugangsdaten" in html
    assert "PIN und QR-Code der Theke" in html and "Hash-Kette" in html


def test_backup_contains_form_numbers(client: Client) -> None:
    """Die vergebenen Formularnummern des Notbetriebs (#52) gehören zur Sicherung."""
    from emergency.binder import create_binder

    login_with_yubikey(client, make_inspector(role=Role.ADMIN))
    create_binder(actor=None)

    models = {record["model"] for record in json.loads(download(client).read("daten.json"))}

    assert {"emergency.binder", "emergency.formsheet"} <= models


def test_backup_needs_yubikey(client: Client) -> None:
    """Felix, 21.10.2026: Die vollständige Sicherung nur mit Bestätigung per YubiKey (#95)."""
    client.force_login(make_inspector(role=Role.ADMIN))

    response = client.post(reverse("backup"))

    assert response.status_code == 403
    assert "application/zip" not in response.get("Content-Type", "")
