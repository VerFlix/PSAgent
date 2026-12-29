"""Hält das Token von Einrichtungslinks aus dem Container-Log.

Wer den Link hat, richtet sich damit den Zugang zum Konto ein; die Datenbank kennt darum nur die
Prüfsumme des Tokens. Im Log steht es sonst über den Pfad: im Zugriffsprotokoll von gunicorn
(gunicorn_conf.py) und in den Zeilen von Django zu abgelehnten Anfragen (LOGGING in
settings/base.py).
"""

import logging
import re

# Pfad aus accounts/urls.py; auch falsch geschrieben, denn das Token gilt trotzdem.
_SETUP_LINK = re.compile(r"(?<=/einrichten/)[^/?\s'\"]+", re.IGNORECASE)


def mask_setup_link(text: str) -> str:
    return _SETUP_LINK.sub("…", text)


class SetupLinkFormatter(logging.Formatter):
    """Maskiert die fertige Ausgabe, also auch Tracebacks. Kein Filter: Ein falscher Logaufruf in
    einer Bibliothek löste dort einen Fehler aus und bräche die Anfrage ab."""

    def format(self, record: logging.LogRecord) -> str:
        return mask_setup_link(super().format(record))
