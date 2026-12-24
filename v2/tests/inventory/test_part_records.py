"""Bezeichnung und GAL eines Teils in der Hash-Kette (#223).

Umbenennen und GAL anhängen überschrieben bisher die Zeile, ohne Spur. Jetzt hält `PartRecord`
den Stand nach dem Anlegen und nach jeder Änderung fest, wie `ComponentRecord` für Bauteile (#20).
Das Prüfwerkzeug vergleicht jedes Teil mit seinem letzten Stand (`part_problems`).
"""

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection

from accounts.models import Role, User
from core import chain
from core.append_only import AppendOnlyError
from inventory.models import Document, Part, PartRecord, RecordKind
from inventory.services import (
    InventoryError,
    attach_document,
    link_document,
    part_problems,
    part_values,
    rename_part,
    store_document_file,
)
from tests.helpers import make_inspector, tamper
from tests.inventory.conftest import MakeProduct, MakeSystem

pytestmark = pytest.mark.django_db

SUFFIX = "weicht vom festgehaltenen Stand ab (an der App vorbei geändert)."


def gal(number: int = 1) -> Document:
    return link_document(f"https://example.org/gal/{number}.pdf", title=f"GAL {number}")


def execute(sql: str, *params: int | str) -> None:
    """Wie ein Angreifer mit Datenbankzugang; diese Tabellen haben keinen Trigger."""
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


def test_creating_records_the_state(make_product: MakeProduct, make_system: MakeSystem) -> None:
    for part in (make_product("TST-PR1"), make_system("TST-PR2", "TST-PR3")):
        [record] = part.records.all()

        assert record.kind == RecordKind.CREATED
        assert record.values == part_values(part)
        assert record.values["name"] == part.name
        assert record.values["documents"] == ""
    assert part_problems() == []


def test_rename_is_recorded_with_actor(make_product: MakeProduct, actor: User) -> None:
    part = make_product("TST-PR4")

    rename_part(part, "Seil 60 m", actor=actor)

    record = part.records.order_by("-id")[0]
    assert (record.kind, record.actor, record.changed) == (RecordKind.CHANGED, actor, ["name"])
    assert record.values["name"] == "Seil 60 m"
    assert part_problems() == []
    assert chain.verify() == []


def test_same_name_records_nothing(make_product: MakeProduct, actor: User) -> None:
    part = make_product("TST-PR5")

    rename_part(part, f" {part.name} ", actor=actor)

    assert part.records.count() == 1


def test_attached_document_is_recorded_once(make_product: MakeProduct, actor: User) -> None:
    first, second = make_product("TST-PR6"), make_product("TST-PR7")
    document = gal()

    assert attach_document([first], document, actor=actor) == 1
    assert attach_document([first, second], document, actor=actor) == 1

    assert [part.records.count() for part in (first, second)] == [2, 2]
    record = first.records.order_by("-id")[0]
    assert (record.actor, record.changed) == (actor, ["documents"])
    assert record.values["documents"] == document.url
    assert part_problems() == []


def test_records_are_append_only(make_product: MakeProduct) -> None:
    record = make_product("TST-PR8").records.get()

    with pytest.raises(AppendOnlyError):
        PartRecord.objects.filter(pk=record.pk).update(values={})
    with pytest.raises(AppendOnlyError):
        record.delete()


def test_refused_changes_record_nothing(make_product: MakeProduct) -> None:
    """Verboten: Verleiher dürfen weder umbenennen noch GAL anhängen."""
    part = make_product("TST-PR9")
    lender = make_inspector(role=Role.LENDER, qualified=False)

    with pytest.raises(PermissionDenied):
        rename_part(part, "Anders", actor=lender)
    with pytest.raises(PermissionDenied):
        attach_document([part], gal(), actor=lender)

    assert part.records.count() == 1


# --- an der App vorbei ---


def test_name_changed_in_database_is_found(make_product: MakeProduct) -> None:
    part = make_product("TST-PR10")

    execute("UPDATE inventory_part SET name = 'Anders' WHERE id = %s", part.pk)

    assert part_problems() == [f"Teil #{part.pk}: Bezeichnung {SUFFIX}"]


def test_document_attached_in_database_is_found(make_product: MakeProduct) -> None:
    part = make_product("TST-PR11")

    part.documents.add(gal())

    assert part_problems() == [f"Teil #{part.pk}: GAL {SUFFIX}"]


def test_document_redirected_in_database_is_found(make_product: MakeProduct, actor: User) -> None:
    """Der Stand nennt die GAL mit Prüfsumme oder Adresse, nicht nur mit ihrer Nummer."""
    part, document = make_product("TST-PR12"), gal()
    attach_document([part], document, actor=actor)

    execute(
        "UPDATE inventory_document SET url = 'https://example.org/falsch' WHERE id = %s",
        document.pk,
    )

    assert part_problems() == [f"Teil #{part.pk}: GAL {SUFFIX}"]


def test_file_redirected_in_database_is_found(make_product: MakeProduct, actor: User) -> None:
    """Ausgeliefert wird nach dem Dateinamen; die Prüfsumme allein deckt ihn nicht ab."""
    part, other = make_product("TST-PR14"), store_document_file(b"%PDF-1.4 B", "b.pdf", title="B")
    document = store_document_file(b"%PDF-1.4 A", "a.pdf", title="A")
    attach_document([part], document, actor=actor)
    assert part_problems() == []

    execute("UPDATE inventory_document SET file = %s WHERE id = %s", str(other.file), document.pk)

    assert part_problems() == [f"Teil #{part.pk}: GAL {SUFFIX}"]


def test_part_inserted_in_database_is_found() -> None:
    part = Part.objects.create(kind="product", name="Eingeschmuggelt")

    assert part_problems() == [
        f"Teil #{part.pk}: kein festgehaltener Stand (an der App vorbei angelegt)."
    ]


def test_tampering_is_not_laundered_by_a_later_change(
    make_product: MakeProduct, actor: User
) -> None:
    """Wie M23: Eine erlaubte Änderung darf eine Manipulation nicht als neuen Stand festhalten."""
    part = make_product("TST-PR13")
    execute("UPDATE inventory_part SET name = 'Anders' WHERE id = %s", part.pk)

    with pytest.raises(InventoryError, match="passt nicht zum festgehaltenen Stand"):
        rename_part(part, "Neu", actor=actor)
    with pytest.raises(InventoryError, match="passt nicht zum festgehaltenen Stand"):
        attach_document([part], gal(), actor=actor)

    assert len(part_problems()) == 1


def test_change_between_records_needs_a_note(make_product: MakeProduct) -> None:
    part = make_product("TST-PR14")
    execute("UPDATE inventory_part SET name = 'Anders' WHERE id = %s", part.pk)
    part.refresh_from_db()

    later = PartRecord.objects.create(
        part=part, kind=RecordKind.CHANGED, changed=[], values=part_values(part)
    )

    assert part_problems() == [
        f"Teil #{part.pk}: Bezeichnung hat sich bis Stand #{later.pk} ohne Vermerk geändert."
    ]


def test_rewritten_record_is_found_by_the_chain(make_product: MakeProduct) -> None:
    record = make_product("TST-PR15").records.get()

    tamper(
        "inventory_partrecord",
        "UPDATE inventory_partrecord SET values = '{}' WHERE id = %s",
        [record.pk],
    )

    assert any("inventory.PartRecord" in problem for problem in chain.verify())
