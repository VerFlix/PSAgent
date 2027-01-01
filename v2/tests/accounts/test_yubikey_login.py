"""Admin und PSA-Sachkundige melden sich nur mit freigegebenem YubiKey an (#96).

Es zählt die Rolle, nicht die gültige Sachkunde. Der YubiKey muss bescheinigt (Kette bis Yubico)
und freigegeben sein (`webauthn.yubikeys`). Alle anderen Rollen nutzen weiter jeden Passkey.
"""

import json
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts import services, webauthn
from accounts.enrollment import create_token, find_token
from accounts.models import Passkey, Role, User
from accounts.services import AccountError
from tests.accounts.conftest import Grant, MakeUser
from tests.accounts.softkey import FakeFidoRoot, SoftKey
from tests.yubikey_client import give_yubikey, login_with_yubikey

pytestmark = pytest.mark.django_db

STRICT = [Role.ADMIN, Role.PPE_EXPERT]
OTHERS = [Role.TRAINER, Role.LENDER, Role.VIEWER]


def post_json(client: Client, url: str, body: dict[str, Any] | None = None) -> Any:
    return Client.post(client, url, data=json.dumps(body or {}), content_type="application/json")


def sign_in(client: Client, key: SoftKey) -> Any:
    options = post_json(client, reverse("accounts:passkey_login_options")).json()
    return post_json(
        client, reverse("accounts:passkey_login"), {"credential": key.sign_in(options)}
    )


def give_passkey(user: User, *, attested: bool = False, name: str = "Handy") -> SoftKey:
    """Passkey ohne Freigabe, etwa vom Handy oder ein noch nicht freigegebener YubiKey."""
    key = SoftKey()
    Passkey.objects.create(
        user=user,
        name=name,
        credential_id=key.credential_id,
        public_key=key.cose_key(),
        yubikey_attested=attested,
    )
    return key


def enroll(client: Client, token: str, key: SoftKey) -> Any:
    options = post_json(client, reverse("accounts:enroll_options", args=[token]))
    if options.status_code != 200:
        return options
    return post_json(
        client,
        reverse("accounts:enroll_finish", args=[token]),
        {"credential": key.register(options.json()), "name": "YubiKey 1"},
    )


def signed_in(client: Client) -> bool:
    return "_auth_user_id" in client.session


# --- Anmeldung ---


@pytest.mark.parametrize("role", STRICT)
def test_phone_passkey_is_refused(role: Role, client: Client, make_user: MakeUser) -> None:
    """Verbotener Fall: Handy-Passkey, auch wenn das Konto daneben einen YubiKey hat."""
    user = make_user(role)
    phone = give_passkey(user)
    give_yubikey(user)

    response = sign_in(client, phone)

    assert response.status_code == 400
    assert "YubiKey" in response.json()["error"]
    assert not signed_in(client)


@pytest.mark.parametrize("role", STRICT)
def test_unapproved_yubikey_is_refused(role: Role, client: Client, make_user: MakeUser) -> None:
    """Verbotener Fall: bescheinigt, aber nicht freigegeben (Festlegung Felix, 31.12.2026)."""
    key = give_passkey(make_user(role), attested=True)

    response = sign_in(client, key)

    assert response.status_code == 400
    assert "freigegeben" in response.json()["error"]
    assert not signed_in(client)


@pytest.mark.parametrize("role", STRICT)
def test_approved_yubikey_signs_in(role: Role, client: Client, make_user: MakeUser) -> None:
    """Auch ohne PSAGENT_YUBICO_FIDO_CA_PATH: Die Bescheinigung ist beim Einrichten geprüft."""
    user = make_user(role)

    assert sign_in(client, give_yubikey(user)).status_code == 200
    assert client.session["_auth_user_id"] == str(user.pk)


@pytest.mark.parametrize("role", OTHERS)
def test_other_roles_use_any_passkey(
    role: Role, client: Client, make_user: MakeUser, grant: Grant
) -> None:
    """Auch ein Trainer mit gültiger Sachkunde: Maßgeblich ist die Rolle."""
    user = make_user(role)
    today = timezone.localdate()
    grant(user, today - timedelta(days=1), today + timedelta(days=30))

    assert sign_in(client, give_passkey(user)).status_code == 200
    assert client.session["_auth_user_id"] == str(user.pk)


def test_refusal_needs_a_valid_signature(client: Client, make_user: MakeUser) -> None:
    """Der Hinweis auf den YubiKey erscheint nur, wer den Passkey wirklich besitzt."""
    phone = give_passkey(make_user(Role.ADMIN))
    forged = SoftKey(credential_id=phone.credential_id)

    response = sign_in(client, forged)

    assert response.json()["error"] == "Die Anmeldung mit Passkey ist fehlgeschlagen."


# --- Laufende Sitzungen und Rollenwechsel ---


def old_session_hash(user: User) -> str:
    """Sitzungskennung, wie sie vor #96 für jede Rolle berechnet wurde."""
    from django.utils.crypto import salted_hmac

    return salted_hmac(
        "psagent.accounts.User.get_session_auth_hash",
        f"{user.password}|{user.session_epoch}",
        algorithm="sha256",
    ).hexdigest()


@pytest.mark.parametrize("role", list(Role))
def test_sessions_from_before_end_only_for_strict_roles(
    role: Role, client: Client, make_user: MakeUser
) -> None:
    """Eine vor dem Einspielen mit Handy-Passkey geöffnete Sitzung läuft nicht weiter."""
    user = make_user(role)
    client.force_login(user)
    session = client.session
    session["_auth_user_hash"] = old_session_hash(user)
    session.save()

    status = client.get(reverse("accounts:account")).status_code

    assert status == (302 if role in STRICT else 200)


@pytest.mark.parametrize("role", STRICT)
def test_promotion_ends_phone_access(role: Role, client: Client, make_user: MakeUser) -> None:
    user = make_user(Role.TRAINER)
    phone = give_passkey(user)
    assert sign_in(client, phone).status_code == 200

    services.change_role(user, role, actor=None, reason="Testdaten")

    assert client.get(reverse("accounts:account")).status_code == 302
    assert sign_in(client, phone).status_code == 400


def test_promoted_account_reuses_the_same_yubikey(
    client: Client, make_user: MakeUser, fido_root: FakeFidoRoot
) -> None:
    """Der alte Passkey ohne Bescheinigung sperrt denselben YubiKey nicht für das Neueinrichten."""
    user = make_user(Role.PPE_EXPERT)
    give_passkey(user, name="alt")
    attested = give_passkey(user, attested=True)

    options = post_json(
        client, reverse("accounts:enroll_options", args=[create_token(user)])
    ).json()

    from tests.accounts.softkey import from_b64url

    assert [from_b64url(entry["id"]) for entry in options["excludeCredentials"]] == [
        attested.credential_id
    ]


# --- Einrichten ---


@pytest.mark.parametrize("role", STRICT)
def test_enrollment_then_approval_then_sign_in(
    role: Role, client: Client, make_user: MakeUser, fido_root: FakeFidoRoot
) -> None:
    user = make_user(role)
    key = fido_root.yubikey()
    token = create_token(user)

    response = enroll(client, token, key)

    assert response.status_code == 200
    assert response.json()["redirect"] == reverse("accounts:login")
    assert not signed_in(client)  # erst nach der Freigabe
    assert find_token(token) is None
    page = client.get(reverse("accounts:login")).content.decode()
    assert f"yubikey_freigeben {user.username}" in page
    assert sign_in(client, key).status_code == 400

    number = str(Passkey.objects.get(user=user).pk)
    call_command("yubikey_freigeben", user.username, "--passkey", number, stdout=StringIO())

    assert sign_in(client, key).status_code == 200


@pytest.mark.parametrize("role", STRICT)
def test_enrollment_with_phone_keeps_the_link(
    role: Role, client: Client, make_user: MakeUser, fido_root: FakeFidoRoot
) -> None:
    """Verbotener Fall: Der Handy-Passkey wird nicht eingetragen, der Link bleibt benutzbar."""
    user = make_user(role)
    token = create_token(user)

    response = enroll(client, token, SoftKey())

    assert response.status_code == 400
    assert "YubiKey" in response.json()["error"]
    assert not Passkey.objects.exists()
    assert not signed_in(client)
    assert enroll(client, token, fido_root.yubikey()).status_code == 200


def test_enrollment_without_root_stops_before_the_key(
    client: Client, make_user: MakeUser, settings: Any
) -> None:
    """Ohne Wurzelzertifikat meldet der Server das, bevor der Schlüssel etwas speichert."""
    settings.PSAGENT_YUBICO_FIDO_CA_PATH = ""
    token = create_token(make_user(Role.ADMIN))

    response = post_json(client, reverse("accounts:enroll_options", args=[token]))

    assert response.status_code == 400
    assert "PSAGENT_YUBICO_FIDO_CA_PATH" in response.json()["error"]
    assert find_token(token) is not None


def test_account_page_without_root_reports_it(
    client: Client, make_user: MakeUser, settings: Any
) -> None:
    settings.PSAGENT_YUBICO_FIDO_CA_PATH = ""
    login_with_yubikey(client, make_user(Role.ADMIN))

    response = post_json(client, reverse("accounts:passkey_register_options"))

    assert response.status_code == 400
    assert "PSAGENT_YUBICO_FIDO_CA_PATH" in response.json()["error"]


@pytest.mark.parametrize("role", OTHERS)
def test_other_roles_enroll_any_passkey(role: Role, client: Client, make_user: MakeUser) -> None:
    user = make_user(role)

    response = enroll(client, create_token(user), SoftKey())

    assert response.status_code == 200
    assert client.session["_auth_user_id"] == str(user.pk)


# --- Letzter YubiKey ---


@pytest.mark.parametrize("role", STRICT)
def test_last_yubikey_cannot_be_revoked(role: Role, client: Client, make_user: MakeUser) -> None:
    """Verbotener Fall: Handy-Passkey und nicht freigegebener YubiKey zählen nicht als Ersatz."""
    user = make_user(role)
    login_with_yubikey(client, user)
    give_passkey(user)
    give_passkey(user, attested=True, name="nicht freigegeben")
    last = webauthn.yubikeys(user).get()

    page = client.post(reverse("accounts:passkey_revoke", args=[last.pk]), follow=True)

    last.refresh_from_db()
    assert last.revoked_at is None
    assert "letzte freigegebene YubiKey" in page.content.decode()


@pytest.mark.parametrize("role", STRICT)
def test_reserve_allows_revoking_one_yubikey(
    role: Role, client: Client, make_user: MakeUser
) -> None:
    user = make_user(role)
    login_with_yubikey(client, user)
    give_yubikey(user)
    first, second = webauthn.yubikeys(user).order_by("pk")

    client.post(reverse("accounts:passkey_revoke", args=[first.pk]))
    client.post(reverse("accounts:passkey_revoke", args=[second.pk]))

    assert list(webauthn.yubikeys(user)) == [second]


def test_old_passkey_can_be_revoked_beside_the_yubikey(client: Client, make_user: MakeUser) -> None:
    user = make_user(Role.ADMIN)
    login_with_yubikey(client, user)
    give_passkey(user, name="alt")

    client.post(reverse("accounts:passkey_revoke", args=[Passkey.objects.get(name="alt").pk]))

    assert Passkey.objects.get(name="alt").revoked_at is not None


def test_admin_cannot_revoke_own_last_yubikey_in_user_admin(make_user: MakeUser) -> None:
    admin = make_user(Role.ADMIN)
    give_yubikey(admin)
    give_passkey(admin)
    last = webauthn.yubikeys(admin).get()

    with pytest.raises(AccountError, match="letzte freigegebene YubiKey"):
        services.revoke_passkey(last, actor=admin, reason="Testdaten")

    last.refresh_from_db()
    assert last.revoked_at is None


def test_lost_last_yubikey_of_someone_else_can_be_revoked(make_user: MakeUser) -> None:
    """Ausnahme für den Verlust: Ein anderer Admin macht den Schlüssel sofort ungültig."""
    admin, expert = make_user(Role.ADMIN), make_user(Role.PPE_EXPERT)
    give_yubikey(expert)

    services.revoke_passkey(webauthn.yubikeys(expert).get(), actor=admin, reason="verloren")

    assert not webauthn.yubikeys(expert).exists()


# --- Hinweise in der Oberfläche ---


def test_user_admin_shows_who_cannot_sign_in(client: Client, make_user: MakeUser) -> None:
    login_with_yubikey(client, make_user(Role.ADMIN))
    hint = "kein freigegebener YubiKey"
    lender, expert = make_user(Role.LENDER), make_user(Role.PPE_EXPERT)
    give_passkey(expert)

    assert client.get(reverse("accounts:users")).content.decode().count(hint) == 1
    detail = client.get(reverse("accounts:user_detail", args=[expert.pk])).content.decode()
    assert hint in detail
    assert f"yubikey_freigeben {expert.username}" in detail
    assert (
        hint not in client.get(reverse("accounts:user_detail", args=[lender.pk])).content.decode()
    )


def test_account_page_marks_useless_passkeys(client: Client, make_user: MakeUser) -> None:
    user = make_user(Role.ADMIN)
    login_with_yubikey(client, user)
    give_passkey(user)

    html = client.get(reverse("accounts:account")).content.decode()

    assert html.count("nicht für die Anmeldung") == 1
    assert "zweiten YubiKey als Reserve" in html
