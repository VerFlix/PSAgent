"""Einstellungen von gunicorn im Betrieb (Startkommando im Dockerfile).

Das Container-Log enthält weder Query-String noch Referer: Dort stehen die Entleihersuche (Name
oder Nummer vom Mitgliedsausweis) und das Feld „Entleiher (Name)“ im Kalender. Das gilt für alle
Seiten, auch für künftige. Alte Protokolle leeren: docs/runbooks/loeschfristen.md.
"""

import logging
from datetime import timedelta
from typing import Any

from gunicorn.glogging import Logger


def cut_query(record: logging.LogRecord) -> bool:
    """Schneidet eine Meldung am ersten „?“ ab; ein Traceback dahinter bleibt vollständig."""
    head, mark, _ = record.getMessage().partition("?")
    if mark:
        record.msg, record.args = f"{head}?…", None
    return True


class QueryFreeLogger(Logger):  # type: ignore[misc]  # gunicorn liefert keine Typinformationen
    """Hält Query-Strings auch dort heraus, wo `access_log_format` nicht hinreicht."""

    def setup(self, cfg: Any) -> None:
        """Bei Zeitüberschreitung und ungültiger Anfrage schreibt gunicorn die ganze Adresse ins
        Fehlerprotokoll."""
        super().setup(cfg)
        self.error_log.addFilter(cut_query)

    def atoms(
        self, resp: Any, req: Any, environ: dict[str, Any], request_time: timedelta
    ) -> dict[str, Any]:
        """`%(U)s` ist bei gunicorn der dekodierte Pfad; ein `%0A` darin wäre ein Zeilenumbruch und
        könnte Zeilen fälschen. Darum der Pfad, wie er kam."""
        atoms: dict[str, Any] = super().atoms(resp, req, environ, request_time)
        atoms["U"] = environ["RAW_URI"].partition("?")[0]
        return atoms


logger_class = QueryFreeLogger
accesslog = "-"
# Wie der Standard von gunicorn, aber ohne %(r)s (mit Query-String) und ohne %(f)s (Referer).
access_log_format = '%(h)s %(l)s %(u)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s"'
