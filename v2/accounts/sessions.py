"""Sitzungsspeicher: verlängert eine Sitzung, ohne ihren Inhalt zurückzuschreiben.

Am Vereinsgerät verlängert jede Anfrage die Sitzung (`accounts.middleware`), auch Fotos und die
Offline-Kopie der Notfallmappe, die der Browser nebenher holt. Djangos Speicher schreibt dabei
immer den ganzen Inhalt. Eine Nebenanfrage, die vor einem Klick begann und danach endet, setzte so
den laufenden Vorgang der Theke (`counter.cart`) auf ihren alten Stand zurück.

Dieser Speicher vergleicht beim Speichern mit dem gelesenen Stand. Ist der Inhalt gleich, ändert
er nur das Ablaufdatum. Eine gelöschte Sitzung (abgemeldet) legt er wie Django nicht neu an.

Ändern zwei gleichzeitige Anfragen beide den Inhalt, gilt beim einfachen Speichern die letzte. Wer
auf dem gespeicherten Stand aufbaut, ändert ihn deshalb in `exclusive()`: Dort warten die Anfragen
aufeinander, auch über mehrere gunicorn-Prozesse hinweg.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.db import SessionStore as DatabaseStore
from django.contrib.sessions.exceptions import SessionInterrupted
from django.db import transaction
from django.utils import timezone


class SessionStore(DatabaseStore):
    # Der Klassenname muss `SessionStore` bleiben: Er geht in die Signatur der Sitzungen ein.

    _stored: bytes | None = None  # Inhalt, wie diese Anfrage ihn zuletzt las oder schrieb

    def _pack(self, data: dict[str, Any]) -> bytes:
        return bytes(self.serializer().dumps(data))

    def _current(self) -> bytes:
        return self._pack(dict(self.items()))

    def load(self) -> dict[str, Any]:
        data = super().load()
        self._stored = self._pack(data)
        return data

    def save(self, must_create: bool = False) -> None:
        if self.session_key is None or must_create:
            super().save(must_create=must_create)  # neue Sitzung
        elif self._current() != self._stored:
            super().save()
        elif not self._extend():
            raise UpdateError
        self._stored = self._current()

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Sperrt die Sitzung, liest sie frisch und speichert sie am Ende des Blocks.

        Alles in einer Transaktion: Scheitert der Block, bleibt die Sitzung, wie sie war. Den Block
        kurz halten, andere Anfragen derselben Sitzung warten so lange. Ist die Sitzung inzwischen
        beendet (abgemeldet oder abgelaufen), läuft der Block nicht, und die Anfrage endet mit 400
        wie bei Django.
        """
        if self._current() != self._stored:
            self.save()  # Was diese Anfrage vorher änderte, ginge beim frischen Lesen verloren.
        with transaction.atomic():
            row = (
                self.model.objects.select_for_update()
                .filter(session_key=self.session_key, expire_date__gt=timezone.now())
                .first()
            )
            if row is None:
                raise SessionInterrupted("Die Sitzung wurde während der Anfrage beendet.")
            self._session_cache = self.decode(row.session_data)
            self._stored = self._current()
            yield
            self.save()

    def _extend(self) -> bool:
        """Setzt nur das Ablaufdatum; False, wenn es die Sitzung nicht mehr gibt."""
        rows = self.model.objects.filter(session_key=self.session_key)
        return bool(rows.update(expire_date=self.get_expiry_date()))
