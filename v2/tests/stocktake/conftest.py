"""Hilfen für die Tests der Inventur. Nur künstliche Testdaten."""

import itertools
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from accounts.models import Role, User
from inventory.models import Part
from inventory.services import create_product, link_document
from lending.models import Loan
from lending.services import create_borrower, lend
from tests.helpers import adopt_inspection, make_inspector

_numbers = itertools.count(1)
STROKES = [[[10, 10], [20, 15], [30, 12]]]

MakePart = Callable[..., Part]
LendOut = Callable[[Part], Loan]


@pytest.fixture
def trainer(db: None) -> User:
    return make_inspector(role=Role.TRAINER, qualified=False)


@pytest.fixture
def lender(db: None) -> User:
    return make_inspector(role=Role.LENDER, qualified=False)


@pytest.fixture
def other_lender(db: None) -> User:
    return make_inspector(role=Role.LENDER, qualified=False)


@pytest.fixture
def make_part(db: None) -> MakePart:
    """Freigegebenes, geprüftes Teil, dessen EI zur Art „Klettergurt“ gehört."""

    def make(ei: str = "", *, name: str = "Klettergurt", **fields: Any) -> Part:
        number = next(_numbers)
        ei = ei or f"DAV-HL-G-{9000 + number}"
        part = create_product({"designation": name, "ei": ei, **fields})
        part.documents.add(link_document("https://example.org/gal.pdf", title="GAL Testmodell"))
        adopt_inspection([part], next_due=timezone.localdate() + timedelta(days=365))
        return part

    return make


@pytest.fixture
def lend_out(db: None) -> LendOut:
    def out(part: Part) -> Loan:
        today = timezone.localdate()
        borrower = create_borrower("Kim Beispiel", address="Teststraße 1", email="k@example.org")
        booking = lend(
            borrower,
            [part],
            today,
            today + timedelta(days=3),
            actor=None,
            quick_check=True,
            gal_provided=True,
            signature=STROKES,
            signer_name="Kim Beispiel",
        )
        return booking.loans.get()

    return out
