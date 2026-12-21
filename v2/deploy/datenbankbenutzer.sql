-- Datenbankbenutzer der App (#169): Rolle psagent_app und ihre Rechte. Beliebig oft ausführbar.
--
-- Läuft als Besitzer der Tabellen (psagent) über datenbankbenutzer.sh, nach jeder Migration
-- (update.sh, wiederherstellen.sh), in einer Transaktion (`psql --single-transaction`). Das
-- Passwort setzt das Skript danach mit `\password`.
--
-- Die App darf lesen und schreiben, aber nicht:
--   - Superuser sein, Rollen oder Datenbanken anlegen, Tabellen besitzen oder anlegen;
--   - TRUNCATE, Trigger anlegen, abschalten oder löschen (das darf nur der Besitzer);
--   - auf Tabellen, die nur angehängt werden (Trigger psagent_append_only), UPDATE oder DELETE.
--     Ausnahme: UPDATE auf die Spalte id. `select_for_update()` (SELECT … FOR UPDATE) braucht das
--     Recht UPDATE, und die App sperrt so Prüfungsrunden, Sachkunden und Signaturzertifikate. Ein
--     echtes UPDATE hält weiter der Trigger auf, den die App nicht abschalten kann.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'psagent_app') THEN
        CREATE ROLE psagent_app LOGIN;
    END IF;
END
$$;

ALTER ROLE psagent_app
    LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;

-- Falls die Rolle früher in einer anderen Rolle war (z. B. pg_write_all_data).
DO $$
DECLARE
    other name;
BEGIN
    FOR other IN
        SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid
        WHERE m.member = 'psagent_app'::regrole
    LOOP
        EXECUTE format('REVOKE %I FROM psagent_app', other);
    END LOOP;
END
$$;

DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO psagent_app', current_database());
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM psagent_app;
GRANT USAGE ON SCHEMA public TO psagent_app;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO psagent_app;
REVOKE TRUNCATE, REFERENCES, TRIGGER, MAINTAIN ON ALL TABLES IN SCHEMA public FROM psagent_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO psagent_app;

-- Tabellen späterer Migrationen; die Ausnahmen unten setzt der nächste Lauf nach der Migration.
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO psagent_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO psagent_app;

DO $$
DECLARE
    nur_anhaengen regclass;
BEGIN
    FOR nur_anhaengen IN
        SELECT DISTINCT tgrelid::regclass FROM pg_trigger
        WHERE tgfoid = 'psagent_append_only'::regproc AND NOT tgisinternal
    LOOP
        EXECUTE format('REVOKE UPDATE, DELETE ON %s FROM psagent_app', nur_anhaengen);
        EXECUTE format('GRANT UPDATE (id) ON %s TO psagent_app', nur_anhaengen);
    END LOOP;
END
$$;
