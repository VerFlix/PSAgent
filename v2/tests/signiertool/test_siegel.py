"""Signier-Tool und Import-Siegel (#223): anzeigen, signieren, ohne Datenbank prüfen."""

from pathlib import Path

import pytest
from django.utils import timezone
from psagent_signieren import cli, core

from accounts.models import User
from legacy import seal
from legacy.models import ImportSeal
from tests.signiertool.test_signieren import software_signer
from tests.signing import _environment, signing_environment, yubikey_of

pytestmark = pytest.mark.django_db


@pytest.fixture
def entry(inspector: User) -> ImportSeal:
    created = seal.create_seal(sources=[("psa.db", "a" * 64)], counts={})
    assert created is not None
    return created


def test_summary_shows_the_import_instead_of_a_round(entry: ImportSeal) -> None:
    summary = core.summarize(bytes(entry.pdf))

    assert summary.title == "Import-Siegel des Altbestands"
    assert summary.imported == f"{timezone.localtime(entry.created_at):%d.%m.%Y %H:%M}"
    assert summary.chain_head == str(entry.chain_seq)
    assert not any(line.startswith(("Runde", "Geprüfte Teile")) for line in summary.lines())


def test_tool_signature_is_accepted_and_checked_offline(
    entry: ImportSeal, inspector: User, tmp_path: Path
) -> None:
    with signing_environment():
        pdf = core.sign(bytes(entry.pdf), software_signer(yubikey_of(inspector)))
        signed = seal.sign_seal(entry, actor=inspector, signed_pdf=pdf)
    path, listed = tmp_path / "siegel.pdf", tmp_path / "liste.txt"
    path.write_bytes(bytes(signed.pdf))
    listed.write_text(signed.certificate.sha256)
    lines: list[str] = []

    options = [f"--tsa-ca={_environment()[3]}", f"--fingerabdruecke={listed}"]
    code = cli.main(["pruefen", str(path), *options], write=lines.append)

    text = "\n".join(lines)
    assert code == 0, text
    assert "Import-Siegel des Altbestands" in text and "Runde" not in text
    assert f"kette_pruefen --kopf {entry.chain_seq}:{entry.chain_hash}" in text
