"""Sitzungsspeicher: verlängert eine Sitzung, ohne ihren Inhalt zurückzuschreiben.

Am Vereinsgerät verlängert jede Anfrage die Sitzung (`accounts.middleware`), auch Fotos und die
Offline-Kopie der Notfallmappe, die der Browser nebenher holt. Djangos Speicher schreibt dabei
immer den ganzen Inhalt. Eine Nebenanfrage, die vor einem Klick begann und danach endet, setzte so
den laufenden Vorgang der Theke (`counter.cart`) auf ihren alten Stand zurück.

Dieser Speicher vergleicht beim Speichern mit dem gelesenen Stand. Ist der Inhalt gleich, ändert
er nur das Ablaufdatum. Eine gelöschte Sitzung (abgemeldet) legt er wie Django nicht neu an. Zwei
gleichzeitige Anfragen, die beide den Inhalt ändern, führt er nicht zusammen: Die letzte gilt.
"""

from typing import Any

from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.db import SessionStore as DatabaseStore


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

    def _extend(self) -> bool:
        """Setzt nur das Ablaufdatum; False, wenn es die Sitzung nicht mehr gibt."""
        rows = self.model.objects.filter(session_key=self.session_key)
        return bool(rows.update(expire_date=self.get_expiry_date()))
