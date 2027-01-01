"""Ergebnis der Inventur (#227): Jedes Teil steht in genau der richtigen Gruppe."""

from collections.abc import Callable
from uuid import uuid4

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from inventory.models import EventKind, Part
from inventory.services import create_product, create_system, record_event
from lending.services import return_loans
from stocktake import results, services
from stocktake.models import Stocktake
from stocktake.results import Group
from tests.stocktake.conftest import STROKES, LendOut, MakePart

pytestmark = pytest.mark.django_db


def scan(stocktake: Stocktake, ei: str, actor: User) -> None:
    services.scan(stocktake, ei, uuid4(), actor=actor)


def group_of(stocktake: Stocktake, part: Part) -> Group | None:
    found = [
        group
        for group, rows in results.build(stocktake).rows.items()
        for row in rows
        if row.part == part
    ]
    assert len(found) <= 1
    return found[0] if found else None


def retire(part: Part) -> None:
    record_event(part, EventKind.RETIRED, actor=None, comment="Testgrund")


def test_lent_and_retired_parts_are_not_missing(
    make_part: MakePart, lend_out: LendOut, trainer: User, lender: User
) -> None:
    missing, lent, retired, found = (make_part() for _ in range(4))
    lend_out(lent)
    retire(retired)
    stocktake = services.start(actor=trainer)
    scan(stocktake, found.components.get().ei, lender)

    result = results.build(stocktake)

    assert [row.part for row in result.of(Group.MISSING)] == [missing]
    assert [row.part for row in result.of(Group.LENT)] == [lent]
    assert [row.part for row in result.of(Group.FOUND)] == [found]
    assert group_of(stocktake, retired) is None
    assert result.expected == 2


def test_what_should_not_be_on_the_shelf_is_pointed_out(
    make_part: MakePart, lend_out: LendOut, trainer: User, lender: User
) -> None:
    lent, retired = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    lend_out(lent)
    retire(retired)
    stocktake = services.start(actor=trainer)
    for ei in ("DAV-HL-G-1", "DAV-HL-G-2", "DAV-HL-G-3"):
        scan(stocktake, ei, lender)

    assert group_of(stocktake, lent) == Group.LENT_BUT_HERE
    assert group_of(stocktake, retired) == Group.RETIRED_BUT_HERE
    assert [entry.ei for entry in results.build(stocktake).unknown] == ["DAV-HL-G-3"]


def test_lending_goes_on_during_the_stocktake(
    make_part: MakePart, lend_out: LendOut, trainer: User, lender: User
) -> None:
    """Nach dem Scan ausgegeben: war da. Nach dem Beginn zurückgenommen: fehlt nicht."""
    issued, returned = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    loan = lend_out(returned)
    stocktake = services.start(actor=trainer)
    scan(stocktake, "DAV-HL-G-1", lender)
    lend_out(issued)
    return_loans([loan], actor=None, quick_check=True, signature=STROKES, signer_name="Kim B.")

    assert group_of(stocktake, issued) == Group.FOUND
    assert group_of(stocktake, returned) == Group.FOUND


def test_part_created_later_is_new_or_found(trainer: User, lender: User) -> None:
    stocktake = services.start(actor=trainer)
    scan(stocktake, "TST-1", lender)

    known = create_product({"designation": "Helm", "ei": "tst-1"})
    new = create_product({"designation": "Helm", "ei": "TST-2"})

    assert group_of(stocktake, known) == Group.FOUND
    assert group_of(stocktake, new) == Group.NEW
    assert results.build(stocktake).unknown == []


def test_one_component_finds_the_system_and_names_the_rest(trainer: User, lender: User) -> None:
    components = [{"designation": "Gurt", "ei": "TST-A"}, {"designation": "Seil", "ei": "TST-B"}]
    system = create_system("Gurt-Set", components)
    stocktake = services.start(actor=trainer)
    scan(stocktake, "TST-A", lender)

    [row] = results.build(stocktake).of(Group.FOUND)
    assert row.part == system
    assert row.notes == ("nicht gescannt: TST-B",)

    scan(stocktake, "TST-B", lender)
    [row] = results.build(stocktake).of(Group.FOUND)
    assert row.notes == ()


def test_only_one_kind(make_part: MakePart, trainer: User, lender: User) -> None:
    harness, helmet = make_part("DAV-HL-G-1"), make_part("DAV-HL-H-1")
    other = make_part("DAV-HL-H-2")
    stocktake = services.start(actor=trainer, kind_code="G")
    scan(stocktake, "DAV-HL-H-1", lender)

    assert group_of(stocktake, harness) == Group.MISSING
    assert group_of(stocktake, other) is None
    [row] = results.build(stocktake).of(Group.FOUND)
    assert row.part == helmet
    assert row.notes == ("gehört nicht zur gewählten Art",)


def test_missing_part_shows_the_last_event_without_people(
    client: Client, make_part: MakePart, lend_out: LendOut, trainer: User
) -> None:
    part, locked = make_part(), make_part()
    return_loans(
        [lend_out(part)], actor=None, quick_check=True, signature=STROKES, signer_name="Kim B."
    )
    record_event(locked, EventKind.LOCKED, actor=None, comment="Testgrund")
    stocktake = services.start(actor=trainer)

    rows = {row.part: row for row in results.build(stocktake).of(Group.MISSING)}
    last = rows[part].last
    assert last is not None and last.title == "Verleih: zurückgenommen"
    assert rows[locked].locked

    client.force_login(trainer)
    page = client.get(reverse("stocktake:result", args=[stocktake.pk])).content.decode()
    assert "Verleih: zurückgenommen" in page
    assert "Kim" not in page


def test_inspected_part_shows_the_inspection(make_part: MakePart, trainer: User) -> None:
    part = make_part()
    stocktake = services.start(actor=trainer)

    last = results.last_events([part])[part.pk]

    assert last.title in {"PSA-Prüfung: in Ordnung", "freigegeben"}
    assert group_of(stocktake, part) == Group.MISSING


def test_number_of_queries_does_not_grow(make_part: MakePart, trainer: User) -> None:
    def queries(action: Callable[[], object]) -> int:
        with CaptureQueriesContext(connection) as captured:
            action()
        return len(captured)

    for _ in range(3):
        make_part()
    stocktake = services.start(actor=trainer)
    few = queries(lambda: results.build(stocktake))
    for _ in range(12):
        make_part()

    assert queries(lambda: results.build(stocktake)) == few
