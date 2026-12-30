"""SessionStart-Hook (.claude/hooks/session_start.sh): Cloud-Sitzungen ohne Handarbeit testfähig.

Die Werkzeuge sind Attrappen, der PATH enthält nur sie. Nur git ist echt und arbeitet auf einem
flachen Klon, wie ihn eine frische Cloud-Sitzung bekommt.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "session_start.sh"
BASH = shutil.which("bash") or "/bin/bash"  # fester Pfad: Der Hook läuft mit knappem PATH

FAKE = """#!/bin/sh
echo "$(basename "$0") $*" >>"$FAKE_LOG"
"""
# Legt für jedes installierte Paket dessen Befehl an. Mit FAKE_LISTEN_ALT schlägt die Installation
# fehl, bis die Paketlisten aktualisiert sind.
FAKE_APT = """#!/bin/sh
echo "apt-get $*" >>"$FAKE_LOG"
[ "$1" = install ] || exit 0
if [ -n "${FAKE_LISTEN_ALT:-}" ] && ! grep -q '^apt-get update' "$FAKE_LOG"; then exit 100; fi
for package; do
    case "$package" in
        softhsm2) tool=softhsm2-util ;;
        opensc) tool=pkcs11-tool ;;
        openssh-client) tool=ssh-keygen ;;
        php-cli) tool=php ;;
        rsync) tool=rsync ;;
        *) continue ;;
    esac
    cp "$FAKE_BIN/uv" "$FAKE_BIN/$tool"
done
"""


def git(folder: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(folder), "-c", "user.name=Test", "-c", "user.email=t@example.org", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def cloud(tmp_path: Path) -> Path:
    """Frische Cloud-Sitzung: flacher Klon, keines der Zusatzpakete installiert."""
    origin = tmp_path / "origin"
    (origin / "v2").mkdir(parents=True)
    git(origin, "init", "-q")
    for number in range(3):
        (origin / "v2" / "datei").write_text(str(number))
        git(origin, "add", ".")
        git(origin, "commit", "-q", "-m", str(number))
    git(tmp_path, "clone", "-q", "--depth", "1", origin.as_uri(), "projekt")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("uv", "docker", "pg_isready"):
        (bin_dir / name).write_text(FAKE)
    (bin_dir / "apt-get").write_text(FAKE_APT)
    for path in bin_dir.iterdir():
        path.chmod(0o755)
    for name in ("sh", "git", "basename", "cp", "dirname", "grep", "mkdir", "seq", "sleep", "tail"):
        found = shutil.which(name)
        assert found, name
        (bin_dir / name).symlink_to(found)
    (tmp_path / "aufrufe.log").touch()
    return tmp_path


def start(base: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [BASH, str(SCRIPT)],
        env={
            "PATH": str(base / "bin"),
            "HOME": str(base),
            "TMPDIR": str(base),
            "CLAUDE_PROJECT_DIR": str(base / "projekt"),
            "FAKE_BIN": str(base / "bin"),
            "FAKE_LOG": str(base / "aufrufe.log"),
            **env,
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def calls(base: Path, name: str = "") -> list[str]:
    lines = (base / "aufrufe.log").read_text().splitlines()
    return [line for line in lines if line.startswith(name)]


def commits(base: Path) -> int:
    return int(git(base / "projekt", "rev-list", "--count", "HEAD"))


@pytest.mark.parametrize("env", [{}, {"CLAUDE_CODE_REMOTE": "false"}])
def test_does_nothing_on_a_local_machine(cloud: Path, env: dict[str, str]) -> None:
    result = start(cloud, **env)

    assert result.returncode == 0
    assert result.stdout == result.stderr == ""
    assert calls(cloud) == []
    assert commits(cloud) == 1


def test_fresh_session_gets_packages_and_history_only_once(cloud: Path) -> None:
    first = start(cloud, CLAUDE_CODE_REMOTE="true")

    assert first.returncode == 0, first.stderr
    install = "apt-get install -y -q softhsm2 opensc openssh-client rsync php-cli"
    assert calls(cloud, "apt-get") == [install]
    assert commits(cloud) == 3

    # Fortsetzen der Sitzung: nichts erneut installieren; ein zweites --unshallow wäre ein Fehler.
    second = start(cloud, CLAUDE_CODE_REMOTE="true")

    assert second.returncode == 0, second.stderr
    assert calls(cloud, "apt-get") == [install]


def test_installs_only_what_is_missing_and_refreshes_old_package_lists(cloud: Path) -> None:
    for name in ("softhsm2-util", "pkcs11-tool", "php"):
        shutil.copy(cloud / "bin" / "uv", cloud / "bin" / name)

    result = start(cloud, CLAUDE_CODE_REMOTE="true", FAKE_LISTEN_ALT="1")

    assert result.returncode == 0, result.stderr
    install = "apt-get install -y -q openssh-client rsync"
    assert calls(cloud, "apt-get") == [install, "apt-get update -q", install]


def test_unreachable_history_is_reported_but_the_database_runs(cloud: Path) -> None:
    (cloud / "origin").rename(cloud / "weg")

    result = start(cloud, CLAUDE_CODE_REMOTE="true")

    assert result.returncode == 1
    assert "Git-Historie" in result.stderr
    assert any(" up -d --wait " in line for line in calls(cloud, "docker compose"))
