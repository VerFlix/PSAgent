"""Hilfen für die Tests der Übungsinstanz (#226)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.test import override_settings

from training import state

BACKEND = {"default": {"BACKEND": "training.mail.TrainingMailBackend"}}


@pytest.fixture
def training(tmp_path: Path) -> Iterator[None]:
    """Nur die Einstellung, wie mit `PSAGENT_TRAINING=1`; die Datenbank ist nicht markiert."""
    with override_settings(
        PSAGENT_TRAINING=True,
        MAILERS=BACKEND,
        MEDIA_ROOT=tmp_path / "media",
        PSAGENT_EI_PREFIX="UEB-",
    ):
        yield


@pytest.fixture
def marked(db: None) -> None:
    """Nur die Marke; sie verschwindet am Ende mit der Transaktion des Tests."""
    with override_settings(PSAGENT_TRAINING=True):
        state.mark()
