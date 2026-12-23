"""Falsches SFTP-Ziel für die Tests der Server-Skripte (#177).

Legt `etc/psagent.env` mit den Werten der Sicherung an, `etc/db.env` mit dem Passwort des
Datenbank-Besitzers (#169) und ein `bin/ssh-keyscan`, das den Host-Schlüssel von Unraid ausgibt;
`FAKE_KEY` ersetzt ihn, leer heißt „nicht erreichbar“. Den Fingerabdruck rechnet das echte
`ssh-keygen` aus.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

HOST = "tower.example.ts.net"
APP_PASSWORD = "geheim"  # psagent.env: Datenbankbenutzer der App (#169)
OWNER_PASSWORD = "besitzer-geheim"  # db.env: Besitzer der Tabellen


@dataclass(frozen=True)
class Key:
    public: str  # Base64-Teil des öffentlichen Schlüssels
    fingerprint: str  # SHA256:…


def make_key(directory: Path, name: str) -> Key:
    path = directory / name
    subprocess.run(  # noqa: S603
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(path)],  # noqa: S607
        check=True,
    )
    fingerprint = subprocess.run(  # noqa: S603
        ["ssh-keygen", "-l", "-f", f"{path}.pub"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()[1]
    return Key((directory / f"{name}.pub").read_text().split()[1], fingerprint)


def install(base: Path) -> Key:
    """Unraid-Schlüssel, psagent.env, db.env und ssh-keyscan unter `base/etc` und `base/bin`."""
    (base / "etc").mkdir(exist_ok=True)
    (base / "bin").mkdir(exist_ok=True)
    keys = base / "schluessel"
    keys.mkdir()
    unraid = make_key(keys, "unraid")
    (base / "etc" / "psagent.env").write_text(
        f"POSTGRES_PASSWORD={APP_PASSWORD}\n"
        f"WALG_SSH_PREFIX=ssh://{HOST}/psagent\n"
        "SSH_USERNAME=psagent\n"
        "SSH_PORT=822\n"
        f"PSAGENT_SFTP_FINGERABDRUCK={unraid.fingerprint}\n"
    )
    (base / "etc" / "db.env").write_text(f"POSTGRES_PASSWORD={OWNER_PASSWORD}\n")
    keyscan = base / "bin" / "ssh-keyscan"
    keyscan.write_text(
        "#!/bin/sh\n"
        '[ -z "$FAKE_KEYSCAN_ARGS" ] || echo "$*" >"$FAKE_KEYSCAN_ARGS"\n'
        f'key="${{FAKE_KEY-{unraid.public}}}"\n'
        '[ -n "$key" ] || exit 1\n'
        f'echo "[{HOST}]:822 ssh-ed25519 $key"\n'
    )
    keyscan.chmod(0o755)
    return unraid
