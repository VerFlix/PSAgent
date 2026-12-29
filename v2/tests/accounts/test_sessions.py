"""Sitzungsspeicher (`accounts.sessions`): ohne neuen Inhalt ändert sich nur die Frist."""

from datetime import timedelta

import pytest
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.db import SessionStore as DatabaseStore
from django.contrib.sessions.exceptions import SessionInterrupted
from django.contrib.sessions.models import Session
from django.utils import timezone

from accounts.sessions import SessionStore

pytestmark = pytest.mark.django_db


def new_session(**content: object) -> str:
    session = SessionStore()
    session.update(content)
    session.save()
    assert session.session_key is not None
    return session.session_key


def content_of(key: str) -> dict[str, object]:
    return dict(SessionStore(key).items())


def test_unchanged_session_moves_only_the_deadline() -> None:
    key = new_session(vorgang=1)
    late = SessionStore(key)
    assert late["vorgang"] == 1
    other = SessionStore(key)
    other["vorgang"] = 2
    other.save()
    Session.objects.update(expire_date=timezone.now() + timedelta(seconds=5))

    late.save()

    assert content_of(key) == {"vorgang": 2}
    assert Session.objects.get().expire_date > timezone.now() + timedelta(hours=7)


def test_same_expiry_again_is_not_a_change() -> None:
    """So verlängert die Middleware am Vereinsgerät bei jeder Anfrage."""
    key = new_session(_session_expiry=180, vorgang=1)
    late = SessionStore(key)
    late.set_expiry(180)
    other = SessionStore(key)
    del other["vorgang"]
    other.save()

    late.save()

    assert content_of(key) == {"_session_expiry": 180}


def test_changed_session_is_saved_whole() -> None:
    key = new_session(vorgang=1)
    session = SessionStore(key)
    session.set_expiry(180)
    session["neu"] = True
    session.save()

    assert content_of(key) == {"vorgang": 1, "_session_expiry": 180, "neu": True}
    assert Session.objects.get().expire_date <= timezone.now() + timedelta(seconds=180)


def test_change_inside_a_value_is_saved() -> None:
    """Django verlangt dafür nur `modified = True`; auch das gilt als neuer Inhalt."""
    key = new_session(teile=[1])
    session = SessionStore(key)
    session["teile"].append(2)
    session.save()

    assert content_of(key) == {"teile": [1, 2]}


def test_second_save_compares_with_the_first() -> None:
    key = new_session(vorgang=1)
    session = SessionStore(key)
    session["vorgang"] = 2
    session.save()
    session["vorgang"] = 1
    session.save()

    assert content_of(key) == {"vorgang": 1}


def test_new_key_keeps_the_content() -> None:
    """Bei der Anmeldung bekommt die Sitzung einen neuen Schlüssel."""
    old = new_session(vorgang=1)
    session = SessionStore(old)
    session.cycle_key()
    session.save()

    assert session.session_key is not None and session.session_key != old
    assert content_of(session.session_key) == {"vorgang": 1}
    assert content_of(old) == {}


def test_deleted_session_stays_deleted() -> None:
    key = new_session(vorgang=1)
    late = SessionStore(key)
    assert late["vorgang"] == 1
    SessionStore(key).delete()

    with pytest.raises(UpdateError):
        late.save()
    assert not Session.objects.exists()


# --- Ändern unter der Sperre ---


def test_exclusive_change_starts_from_the_current_content() -> None:
    key = new_session(teile=[1])
    late = SessionStore(key)
    assert late["teile"] == [1]
    other = SessionStore(key)
    other["teile"] = [1, 2]
    other.save()

    with late.exclusive():
        late["teile"].append(3)

    assert content_of(key) == {"teile": [1, 2, 3]}


def test_later_save_does_not_repeat_the_exclusive_change() -> None:
    """Am Ende jeder Anfrage speichert Django noch einmal; da ist die Sperre schon frei."""
    key = new_session(teile=[1])
    first = SessionStore(key)
    with first.exclusive():
        first["teile"].append(2)
    second = SessionStore(key)
    with second.exclusive():
        second["teile"].append(3)

    first.save()

    assert content_of(key) == {"teile": [1, 2, 3]}


def test_failed_exclusive_change_saves_nothing() -> None:
    key = new_session(vorgang=1)
    session = SessionStore(key)

    with pytest.raises(ValueError, match="Abbruch"), session.exclusive():
        session["vorgang"] = 2
        raise ValueError("Abbruch")

    assert content_of(key) == {"vorgang": 1}


def test_exclusive_change_keeps_earlier_changes_of_the_same_request() -> None:
    key = new_session(vorgang=1)
    session = SessionStore(key)
    session["neu"] = True

    with session.exclusive():
        session["vorgang"] = 2

    assert content_of(key) == {"vorgang": 2, "neu": True}


@pytest.mark.parametrize("ended", ["abgemeldet", "abgelaufen"])
def test_exclusive_change_does_not_revive_an_ended_session(ended: str) -> None:
    key = new_session(vorgang=1)
    late = SessionStore(key)
    assert late["vorgang"] == 1
    if ended == "abgemeldet":
        SessionStore(key).delete()
    else:
        Session.objects.update(expire_date=timezone.now() - timedelta(seconds=1))

    with pytest.raises(SessionInterrupted), late.exclusive():
        pytest.fail("Der Block darf nicht laufen.")

    assert content_of(key) == {}


def test_sessions_of_the_former_store_stay_valid() -> None:
    """Beim Ausrollen bleiben alle angemeldet: gleiche Tabelle, gleiche Signatur."""
    former = DatabaseStore()
    former["vorgang"] = 1
    former.save()
    assert former.session_key is not None

    assert content_of(former.session_key) == {"vorgang": 1}
