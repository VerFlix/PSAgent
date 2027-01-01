"""Falsches `docker` für die Tests der Betriebsskripte (#23, #25).

Schreibt jeden Aufruf als JSON-Zeile nach `$FAKE_LOG` und antwortet wie `docker compose exec`
mit festen Ausgaben aus Umgebungsvariablen. Wie das echte `docker compose exec` und `run` liest
es dabei die Standardeingabe ganz mit; so fallen Schleifen auf, die ihre Liste verlieren.

- `FAKE_HEADS`, `FAKE_STORED_HEADS`, `FAKE_ARCHIVES`: Namen, durch Leerzeichen getrennt
- `FAKE_FAIL`: Aufrufe, die diesen Text enthalten, enden mit 1
- `FAKE_RUNNING`: Ausgabe von `docker compose ps -q`
- `FAKE_KETTE`: Rückgabewert von `kette_pruefen`
- `FAKE_HEALTH`: Zustand für `docker inspect`, z. B. `psagent-app-1=unhealthy psagent-db-1=`
  (leer: Container fehlt); nicht genannte Container sind gesund
- `FAKE_ARCHIV`: Ausgabe der Abfrage auf `pg_stat_archiver`
- `FAKE_IMAGES`: Tags für `docker image ls`, durch Leerzeichen getrennt
- `FAKE_KEIN_DNS`: Dienste, in denen `getent` nichts auflöst, z. B. `db app` (#194)
- `FAKE_IMPORT`: Bericht, den `legacy_import` in den eingehängten Ordner schreibt (#223); leer:
  keiner. `FAKE_IMPORT_CODE`: Rückgabewert danach. `FAKE_IMPORT_LINK`: statt des Berichts eine
  Verknüpfung auf diese Datei, wie aus einem übernommenen Container
- `legacy_testdb` legt eine leere `psa.db` in den eingehängten Ordner (#226)
- `FAKE_APP_ENV`: Ausgabe von `env` im Dienst app (#169)
"""

import json
import os
import sys
from itertools import pairwise


def table(names: str) -> str:
    rows = [f"obj  5    2026-10-24 01:00:00 +0000 UTC {name}" for name in names.split()]
    return "\n".join(["type size last modified name", *rows]) + "\n"


def main() -> int:
    args = sys.argv[1:]
    joined = " ".join(args)
    received = b""
    if ("exec" in args or "run" in args) and not sys.stdin.isatty():
        received = sys.stdin.buffer.read()
    with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
        entry = {"args": args, "stdin": received.decode("utf-8", "replace")}
        log.write(json.dumps(entry) + "\n")
    fail = os.environ.get("FAKE_FAIL", "")
    if fail and fail in joined:
        return 1
    if "getent" in args:
        service = args[args.index("getent") - 1]
        return 2 if service in os.environ.get("FAKE_KEIN_DNS", "").split() else 0
    if args[-2:] == ["app", "env"]:
        sys.stdout.write(os.environ.get("FAKE_APP_ENV", ""))
    elif args[-2:] == ["ps", "-q"]:
        sys.stdout.write(os.environ.get("FAKE_RUNNING", ""))
    elif "pg_is_in_recovery()" in joined:
        sys.stdout.write("f\n")
    elif "pg_control_checkpoint()" in joined:
        sys.stdout.write("2\n")
    elif "pg_stat_archiver" in joined:
        sys.stdout.write(os.environ.get("FAKE_ARCHIV", "f|0") + "\n")
    elif args[:2] == ["image", "ls"]:
        sys.stdout.write("".join(f"{tag}\n" for tag in os.environ.get("FAKE_IMAGES", "").split()))
    elif args[:1] == ["inspect"]:
        states = dict(item.split("=", 1) for item in os.environ.get("FAKE_HEALTH", "").split())
        state = states.get(args[-1], "healthy")
        if not state:
            return 1
        sys.stdout.write(state + "\n")
    elif "kette_pruefen" in args:
        return int(os.environ.get("FAKE_KETTE", "0"))
    elif "legacy_testdb" in args:
        [folder] = [v.split(":")[0] for flag, v in pairwise(args) if flag == "-v"]
        open(f"{folder}/psa.db", "x").close()
    elif "legacy_import" in args:
        mounts = dict(value.split(":")[1::-1] for flag, value in pairwise(args) if flag == "-v")
        if target := os.environ.get("FAKE_IMPORT_LINK", ""):
            os.symlink(target, f"{mounts['/bericht']}/bericht.md")
        elif report := os.environ.get("FAKE_IMPORT", ""):
            with open(f"{mounts['/bericht']}/bericht.md", "x", encoding="utf-8") as file:
                file.write(report)
        return int(os.environ.get("FAKE_IMPORT_CODE", "0"))
    elif "st get" in joined:
        sys.stdout.write("ARCHIV")
    elif args[-2:] == ["-1", "/var/lib/psagent/kettenkopf"]:
        sys.stdout.write("\n".join(os.environ.get("FAKE_HEADS", "").split()) + "\n")
    elif args[-3:] == ["st", "ls", "kettenkopf/"]:
        sys.stdout.write(table(os.environ.get("FAKE_STORED_HEADS", "")))
    elif args[-3:] == ["st", "ls", "dateien/"]:
        sys.stdout.write(table(os.environ.get("FAKE_ARCHIVES", "")))
    elif "tar" in args:
        sys.stdout.write("TAR-INHALT")
    elif "cat" in args:
        sys.stdout.write(f"INHALT {args[-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
