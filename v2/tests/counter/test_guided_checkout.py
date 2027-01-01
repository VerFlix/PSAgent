"""Geführte Kurzkontrolle bei der Ausgabe (#230): Theke, PC und Dienst. Nur künstliche Punkte."""

import json
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from counter.cart import SESSION_KEY
from inventory.lock_reasons import locked_ids
from inventory.models import EventKind, Part, PartEvent
from inventory.services import create_system
from lending import guided_check
from lending.models import Booking, Borrower, Loan, LoanEvent, LoanQuickCheck, LoanStatus
from lending.services import LendingError, check_out, lend, reserve
from tests.counter.conftest import DAY, STROKES, TODAY, MakePart
from tests.helpers import check_answers, release_check

pytestmark = pytest.mark.django_db

SIGN = reverse("counter:checkout_sign")
CHECKOUT_PC = reverse("lending:checkout_new")
SIGNED: dict[str, Any] = {
    "gal_provided": "on",
    "signer_name": "Kim Beispiel",
    "signature": json.dumps(STROKES),
}


def at_signature(client: Client, borrower: Borrower, *parts: Part) -> None:
    """Die Ausgabe steht vor der Unterschrift."""
    session = client.session
    session[SESSION_KEY] = {
        "end": (TODAY + 7 * DAY).isoformat(),
        "lines": [{"part": part.pk, "kind": "", "wanted": None} for part in parts],
        "borrower": borrower.pk,
        "confirmed": True,
        "reservation": None,
    }
    session.save()


def pc_data(borrower: Borrower, *parts: Part, **extra: Any) -> dict[str, Any]:
    return {
        "start": TODAY.isoformat(),
        "end": (TODAY + DAY).isoformat(),
        "teil": [part.pk for part in parts],
        "borrower": borrower.pk,
        "contact_confirmed": "on",
        **SIGNED,
        **extra,
    }


def issue(actor: User | None, borrower: Borrower, *parts: Part, **extra: Any) -> Booking:
    values: dict[str, Any] = {
        "actor": actor,
        "quick_check": False,
        "gal_provided": True,
        "signature": STROKES,
        "signer_name": "Kim Beispiel",
        **extra,
    }
    return lend(borrower, parts, TODAY, TODAY + DAY, **values)


# --- Regel im Dienst ---


def test_without_points_the_tick_stays(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    at_signature(client_lender, borrower, make_part("DAV-HL-G-1"))

    page = client_lender.get(SIGN).content.decode()
    assert 'name="quick_check"' in page and "data-check-all" not in page
    client_lender.post(SIGN, {**SIGNED, "quick_check": "on"})

    assert LoanEvent.objects.get().quick_check
    assert not LoanQuickCheck.objects.exists()


def test_service_refuses_a_checkout_without_answers(
    lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("G", "Testpunkt Nähte", "Testpunkt Schnallen")
    belt = make_part("DAV-HL-G-1")

    with pytest.raises(LendingError, match="offen: Testpunkt Nähte; Testpunkt Schnallen"):
        issue(lender, borrower, belt, quick_check=True)
    with pytest.raises(LendingError, match=r"offen: Testpunkt Schnallen\)"):
        issue(lender, borrower, belt, answers={version.pk: {0: "ok"}})
    for nonsense in ({0: "ok", 1: "vielleicht"}, {0: "ok", 7: "ok"}):
        with pytest.raises(LendingError, match="offen: Testpunkt Schnallen"):
            issue(lender, borrower, belt, answers={version.pk: nonsense})
    with pytest.raises(LendingError, match="als beschädigt beantwortet"):
        issue(lender, borrower, belt, answers={version.pk: {0: "ok", 1: "damaged"}})

    assert not Booking.objects.exists()


def test_reservation_is_held_to_the_same_rule(
    lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("G", "Testpunkt")
    booking = reserve(borrower, [make_part("DAV-HL-G-1")], TODAY, TODAY + DAY, actor=lender)
    loans = list(booking.loans.all())
    values: dict[str, Any] = {
        "actor": lender,
        "quick_check": True,
        "gal_provided": True,
        "signature": STROKES,
        "signer_name": "Kim Beispiel",
    }

    with pytest.raises(LendingError, match="offen: Testpunkt"):
        check_out(loans, **values)
    check_out(loans, answers={version.pk: {0: "ok"}}, **values)

    assert LoanQuickCheck.objects.get().version == version


def test_answers_to_an_older_version_do_not_count(
    lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    old = release_check("G", "Testpunkt alt")
    release_check("G", "Testpunkt neu")

    with pytest.raises(LendingError, match="offen: Testpunkt neu"):
        issue(lender, borrower, make_part("DAV-HL-G-1"), answers={old.pk: {0: "ok"}})


def test_parts_without_points_still_need_the_tick(
    lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("G", "Testpunkt")
    parts = [make_part("DAV-HL-G-1"), make_part("ALT-17", designation="Karabiner")]
    answers = {version.pk: {0: "ok"}}

    with pytest.raises(LendingError, match="Kurzkontrolle bestätigen"):
        issue(lender, borrower, *parts, answers=answers)
    issue(lender, borrower, *parts, answers=answers, quick_check=True)

    assert LoanEvent.objects.filter(quick_check=True).count() == 2
    assert LoanQuickCheck.objects.get().event.loan.part == parts[0]


def test_system_is_checked_for_every_kind_it_contains() -> None:
    belt, set_ = release_check("G", "Testpunkt Gurt"), release_check("KS", "Testpunkt Set")
    release_check("H", "Testpunkt Helm")
    system = create_system(
        "Testset",
        [
            {"designation": "Klettergurt", "ei": "DAV-HL-G-1"},
            {"designation": "Klettersteigset", "ei": "DAV-HL-KS-1"},
        ],
    )

    check = guided_check.for_parts([system])

    assert [block.version for block in check.blocks] == [belt, set_]
    assert not check.unguided


def test_event_names_the_version_and_keeps_it(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    first = release_check("G", "Testpunkt alt")
    booking = issue(lender, borrower, make_part("DAV-HL-G-1"), answers={first.pk: {0: "ok"}})
    release_check("G", "Testpunkt neu")

    done = LoanQuickCheck.objects.get()
    assert done.version == first and done.version.points[0]["text"] == "Testpunkt alt"
    page = client_lender.get(reverse("lending:booking_detail", args=[booking.pk]))
    assert "Kurzkontrolle: ja (Klettergurt, Fassung 1)" in page.content.decode()


def test_queries_do_not_grow_with_the_number_of_parts(make_part: MakePart) -> None:
    release_check("G", "Testpunkt")
    parts = [make_part(f"DAV-HL-G-{n}") for n in range(1, 9)]

    def queries(amount: int) -> int:
        fresh = list(Part.objects.filter(pk__in=[part.pk for part in parts[:amount]]))
        with CaptureQueriesContext(connection) as captured:
            guided_check.for_parts(fresh)
            locked_ids(fresh)
        return len(captured)

    assert queries(2) == queries(8)


# --- Theke ---


def test_each_kind_appears_once(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    release_check("G", "Testpunkt Gurt")
    release_check("KS", "Testpunkt Set")
    parts = [make_part(f"DAV-HL-G-{n}") for n in range(1, 4)]
    parts.append(make_part("DAV-HL-KS-1", designation="Klettersteigset"))
    at_signature(client_lender, borrower, *parts)

    page = client_lender.get(SIGN).content.decode()

    assert page.count("data-check-all") == 2
    assert page.count("<strong>Testpunkt Gurt</strong>") == 1
    assert "Kurzkontrolle Klettergurt: 3 Teile" in page
    assert 'name="quick_check"' not in page


def test_handmade_request_without_answers_is_refused(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("G", "Testpunkt eins", "Testpunkt zwei")
    belt = make_part("DAV-HL-G-1")
    at_signature(client_lender, borrower, belt)

    response = client_lender.post(
        SIGN, {**SIGNED, "quick_check": "on", f"kontrolle-{version.pk}-0": "ok"}
    )

    assert response.status_code == 400
    page = response.content.decode()
    assert "offen: Testpunkt zwei" in page
    assert f'name="kontrolle-{version.pk}-0" value="ok" checked' in page
    assert not Loan.objects.exists()

    client_lender.post(SIGN, {**SIGNED, **check_answers(version)})
    assert Loan.objects.get().status == LoanStatus.LENT


def test_damaged_part_is_locked_and_leaves_the_checkout(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    belts, sets = release_check("G", "Testpunkt Nähte"), release_check("KS", "Testpunkt Dämpfer")
    good, bad = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    set_ = make_part("DAV-HL-KS-1", designation="Klettersteigset")
    at_signature(client_lender, borrower, good, bad, set_)
    answers = {**check_answers(belts, answer="damaged"), **check_answers(sets)}

    response = client_lender.post(SIGN, {**answers, "beschaedigt": f"{belts.pk}:{bad.pk}"})
    page = client_lender.get(response["Location"])
    assert "Kurzkontrolle: Testpunkt Nähte" in page.content.decode()
    response = client_lender.post(
        response["Location"], {"reason": "Sichtbarer Schaden", "comment": "Naht offen (Test)"}
    )

    assert response.status_code == 302 and response["Location"] == SIGN
    assert bad.is_locked() and not good.is_locked() and not set_.is_locked()
    assert PartEvent.objects.get(kind=EventKind.LOCKED).comment == (
        "Sichtbarer Schaden: Naht offen (Test)"
    )
    html = client_lender.get(SIGN).content.decode()
    # Die Antwort zum Klettersteigset bleibt, der Gurt-Punkt ist für den zweiten Gurt wieder offen.
    assert f'name="kontrolle-{sets.pk}-0" value="ok" checked' in html
    assert f'name="kontrolle-{belts.pk}-0" value="damaged" checked' not in html
    assert "DAV-HL-G-2" not in html

    client_lender.post(SIGN, {**SIGNED, **check_answers(belts, sets)})
    assert set(Loan.objects.values_list("part", flat=True)) == {good.pk, set_.pk}


def test_lock_page_needs_reason_and_a_part_of_this_checkout(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    belt, other = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    at_signature(client_lender, borrower, belt)
    own = reverse("counter:checkout_damaged", args=[belt.pk])

    assert client_lender.post(own, {"comment": "ohne Grund"}).status_code == 400
    assert client_lender.post(own, {"reason": "Sturz belastet"}).status_code == 400
    foreign = reverse("counter:checkout_damaged", args=[other.pk])
    client_lender.post(foreign, {"reason": "Sturz belastet", "comment": "x"})

    assert not belt.is_locked() and not other.is_locked()


def test_last_part_damaged_leads_back_to_the_parts(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    belt = make_part("DAV-HL-G-1")
    at_signature(client_lender, borrower, belt)

    response = client_lender.post(
        reverse("counter:checkout_damaged", args=[belt.pk]),
        {"reason": "Sturz belastet", "comment": "Test"},
    )

    assert response["Location"] == reverse("counter:checkout_parts")


def test_enter_key_does_not_report_damage(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    """Enter schickt den ersten Knopf mit; ohne „beschädigt“ zählt er nicht."""
    version = release_check("G", "Testpunkt")
    belt = make_part("DAV-HL-G-1")
    at_signature(client_lender, borrower, belt)

    client_lender.post(
        SIGN, {**SIGNED, **check_answers(version), "beschaedigt": f"{version.pk}:{belt.pk}"}
    )

    assert Loan.objects.get().status == LoanStatus.LENT and not belt.is_locked()


def test_kept_answers_expire_when_a_part_is_added(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("KS", "Testpunkt")
    first = make_part("DAV-HL-KS-1")
    at_signature(client_lender, borrower, first)
    session = client_lender.session
    session[SESSION_KEY] |= {"checks": check_answers(version), "checked": [first.pk]}
    session.save()
    assert 'value="ok" checked' in client_lender.get(SIGN).content.decode()

    session[SESSION_KEY]["lines"].append({"part": make_part("DAV-HL-KS-2").pk})
    session.save()

    assert 'value="ok" checked' not in client_lender.get(SIGN).content.decode()


def test_picking_up_a_reservation_without_the_damaged_part(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("G", "Testpunkt")
    good, bad = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    booking = reserve(borrower, [good, bad], TODAY, TODAY + DAY, actor=lender)
    at_signature(client_lender, borrower)
    session = client_lender.session
    session[SESSION_KEY] |= {"reservation": booking.pk}
    session.save()

    url = reverse("counter:checkout_damaged", args=[bad.pk])
    client_lender.post(url, {"reason": "Sturz belastet", "comment": "Test"})
    page = client_lender.get(SIGN).content.decode()
    assert "gesperrt, bleibt hier" in page and "Klettergurt: 1 Teil<" in page
    loan = booking.loans.get(part=good)
    client_lender.post(SIGN, {**SIGNED, **check_answers(version), "ausleihe": [loan.pk]})

    states = dict(booking.loans.values_list("part", "status"))
    assert states == {good.pk: LoanStatus.LENT, bad.pk: LoanStatus.RESERVED}


# --- PC ---


def test_pc_checkout_needs_the_answers_too(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("G", "Testpunkt")
    belt = make_part("DAV-HL-G-1")

    response = client_lender.post(CHECKOUT_PC, pc_data(borrower, belt, quick_check="on"))
    assert response.status_code == 400 and "offen: Testpunkt" in response.content.decode()
    client_lender.post(CHECKOUT_PC, pc_data(borrower, belt, **check_answers(version)))

    assert LoanQuickCheck.objects.get().version == version


def test_pc_locks_the_damaged_part_and_goes_on(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("G", "Testpunkt")
    good, bad = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    data = pc_data(borrower, good, bad, **check_answers(version, answer="damaged"))
    data["beschaedigt"] = f"{version.pk}:{bad.pk}"

    response = client_lender.post(CHECKOUT_PC, data)
    assert response.status_code == 400 and not bad.is_locked()
    assert "was beschädigt ist" in response.content.decode()
    response = client_lender.post(CHECKOUT_PC, {**data, f"schaden_grund-{version.pk}": "Riss"})

    assert response.status_code == 200 and not Loan.objects.exists()
    assert bad.is_locked() and not good.is_locked()
    lock = PartEvent.objects.get(kind=EventKind.LOCKED)
    assert lock.comment == "Kurzkontrolle: Testpunkt: Riss"
    page = response.content.decode()
    assert f'name="teil" value="{good.pk}"' in page
    assert f'name="teil" value="{bad.pk}"' not in page
    assert 'value="damaged" checked' not in page


def test_pc_reservation_keeps_the_damaged_part_back(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("G", "Testpunkt")
    good, bad = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    booking = reserve(borrower, [good, bad], TODAY, TODAY + DAY, actor=lender)
    url = reverse("lending:booking_checkout", args=[booking.pk])
    data = {
        "borrower": borrower.pk,
        "contact_confirmed": "on",
        "ausleihe": [loan.pk for loan in booking.loans.all()],
        **SIGNED,
    }

    page = client_lender.post(
        url,
        {
            **data,
            **check_answers(version, answer="damaged"),
            "beschaedigt": f"{version.pk}:{bad.pk}",
            f"schaden_grund-{version.pk}": "Riss",
        },
    ).content.decode()
    assert "gesperrt, bleibt hier" in page and bad.is_locked()
    loan = booking.loans.get(part=good)
    client_lender.post(url, {**data, "ausleihe": [loan.pk], **check_answers(version)})

    states = dict(booking.loans.values_list("part", "status"))
    assert states == {good.pk: LoanStatus.LENT, bad.pk: LoanStatus.RESERVED}


# --- Unsicher (#234) ---


def unsure_lock(part: Part) -> str:
    return PartEvent.objects.get(part=part, kind=EventKind.LOCKED).comment


def test_service_refuses_unsure_answers(
    lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    version = release_check("G", "Testpunkt eins", "Testpunkt zwei")
    answers = {version.pk: {0: "unsure", 1: "damaged"}}

    with pytest.raises(LendingError, match="als beschädigt und unsicher beantwortet"):
        issue(lender, borrower, make_part("DAV-HL-G-1"), answers=answers)


def test_unsure_part_is_locked_and_leaves_the_checkout(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    belts, sets = release_check("G", "Testpunkt Nähte"), release_check("KS", "Testpunkt Dämpfer")
    good, doubtful = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    set_ = make_part("DAV-HL-KS-1", designation="Klettersteigset")
    at_signature(client_lender, borrower, good, doubtful, set_)
    answers = {**check_answers(belts, answer="unsure"), **check_answers(sets)}

    response = client_lender.post(SIGN, {**answers, "unsicher": f"{belts.pk}:{doubtful.pk}"})
    page = response["Location"]
    assert page.startswith(reverse("counter:checkout_unsure", args=[doubtful.pk]))
    assert "Kurzkontrolle: Testpunkt Nähte" in client_lender.get(page).content.decode()
    client_lender.post(page, {"comment": "Naht sieht anders aus"})

    assert unsure_lock(doubtful) == "unsicher, bitte ansehen: Naht sieht anders aus"
    assert not good.is_locked() and not set_.is_locked()
    html = client_lender.get(SIGN).content.decode()
    assert f'name="kontrolle-{sets.pk}-0" value="ok" checked' in html
    assert 'value="unsure" checked' not in html


def test_pc_locks_the_unsure_part_with_the_fixed_reason_and_mails(
    client_lender: Client,
    borrower: Borrower,
    make_part: MakePart,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told: list[PartEvent] = []
    monkeypatch.setattr("inventory.unsure_mail._send", told.extend)
    monkeypatch.setattr("inventory.unsure_mail.enabled", lambda: True)
    version = release_check("G", "Testpunkt")
    good, doubtful = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    data = pc_data(borrower, good, doubtful, **check_answers(version, answer="unsure"))
    data["unsicher"] = f"{version.pk}:{doubtful.pk}"

    response = client_lender.post(CHECKOUT_PC, data)
    assert response.status_code == 400 and not doubtful.is_locked()
    assert "was unsicher ist" in response.content.decode()
    client_lender.post(CHECKOUT_PC, {**data, f"unsicher_grund-{version.pk}": "Naht anders"})

    assert unsure_lock(doubtful) == (
        "unsicher, bitte ansehen: Kurzkontrolle: Testpunkt: Naht anders"
    )
    assert [event.part for event in told] == [doubtful] and not good.is_locked()


def test_first_button_of_the_form_never_locks(
    client_lender: Client, borrower: Borrower, make_part: MakePart
) -> None:
    """Enter löst den ersten Knopf aus; der steht deshalb vor „… sperren“ und hat keinen Namen."""
    release_check("G", "Testpunkt")
    at_signature(client_lender, borrower, make_part("DAV-HL-G-1"))

    page = client_lender.get(SIGN).content.decode()

    assert page.index('class="default-submit"') < page.index('name="beschaedigt"')
