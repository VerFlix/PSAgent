"""Woran PSAgent eine Übungsinstanz erkennt (#226): zwei Merkmale, beide nötig.

1. **Einstellung** `PSAGENT_TRAINING=1` in der Umgebung. Sie schaltet Band, Farben und die
   Mailansicht ein und Zeugen-Mail, Sicherung und Meldungen aus.
2. **Marke an der Datenbank:** ein fester Kommentar (`COMMENT ON DATABASE`). Setzen darf ihn nur der
   Besitzer der Datenbank, nicht die App (`psagent_app`, #169), und nur, solange sie leer ist. Eine
   Datenbank mit echten Daten bekommt ihn deshalb nie, auch nicht durch eine Wiederherstellung.

Die Marke liegt nicht in einer Tabelle: So übersteht sie das Zurücksetzen, das alle Tabellen
löscht, und ein abgebrochener Lauf lässt sich wiederholen.
"""

from django.conf import settings
from django.db import connection

MARK = "PSAgent-Übungsinstanz: alle Daten sind erfunden"
BAND = "Übung, alle Personen und Teile sind erfunden"

# Tabellen, die auch ohne eine einzige Eingabe Zeilen haben können: Djangos eigene Verwaltung, dazu
# Sitzungen und Fehlversuche, falls schon jemand die Anmeldeseite geöffnet hat.
IGNORED_WHEN_EMPTY = {
    "django_migrations",
    "django_content_type",
    "auth_permission",
    "django_session",
    "axes_accessattempt",
    "axes_accesslog",
    "axes_accessfailurelog",
    "axes_accessattemptexpiration",
}


class TrainingError(RuntimeError):
    """Das ist keine (vollständig gekennzeichnete) Übungsinstanz; der Text sagt, was fehlt."""


def enabled() -> bool:
    return bool(settings.PSAGENT_TRAINING)


def marked() -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
            "WHERE datname = current_database()"
        )
        row = cursor.fetchone()
    return row is not None and row[0] == MARK


def is_empty() -> bool:
    """True, wenn keine Tabelle Daten enthält (oder es noch keine Tabellen gibt)."""
    with connection.cursor() as cursor:
        for table in connection.introspection.table_names(cursor):
            if table in IGNORED_WHEN_EMPTY:
                continue
            cursor.execute(f"SELECT EXISTS (SELECT FROM {connection.ops.quote_name(table)})")  # noqa: S608 – Name aus dem Katalog
            if cursor.fetchone()[0]:
                return False
    return True


def require() -> None:
    """Bricht ab, wenn nur eines der beiden Merkmale fehlt."""
    missing = []
    if not enabled():
        missing.append("die Einstellung PSAGENT_TRAINING=1 fehlt")
    if not marked():
        missing.append("die Datenbank ist nicht als Übung markiert")
    if missing:
        raise TrainingError(f"Das ist keine Übungsinstanz: {' und '.join(missing)}.")


def mark() -> None:
    """Markiert eine leere Datenbank als Übung; nur mit Übungseinstellung und als Besitzer."""
    if not enabled():
        raise TrainingError("Nicht markiert: Die Einstellung PSAGENT_TRAINING=1 fehlt.")
    if not is_empty():
        raise TrainingError("Nicht markiert: Die Datenbank enthält schon Daten.")
    with connection.cursor() as cursor:
        name = connection.ops.quote_name(connection.settings_dict["NAME"])
        # COMMENT kennt keine Parameter; MARK ist fest und enthält kein Anführungszeichen.
        cursor.execute(f"COMMENT ON DATABASE {name} IS '{MARK}'")


def consistent() -> bool:
    """Passen Einstellung und Marke zusammen? Für `/healthz`.

    Eine leere Datenbank ohne Marke zählt als „noch nicht eingerichtet“, sonst ließe sich eine
    Übungsinstanz nie zum ersten Mal starten.
    """
    if enabled():
        return marked() or is_empty()
    return not marked()
