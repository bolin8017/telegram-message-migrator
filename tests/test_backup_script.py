"""Regression tests for scripts/backup.sh.

The weekly cron job ran backup.sh as root under cron, whose environment
has no USER. With ``set -u`` the script aborted on ``$USER`` right after
copying data.db, so sessions.tar.gz, MANIFEST.sha256 and retention
pruning never ran. These tests run the script with stub ``sudo`` and
``docker`` binaries (the docker stub maps the container's /data onto a
temp directory) under a cron-like environment.
"""

import hashlib
import os
import sqlite3
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKUP_SCRIPT = REPO_ROOT / "scripts" / "backup.sh"

SUDO_STUB = '#!/bin/sh\nexec "$@"\n'

# Emulates the subset of the docker CLI backup.sh uses, against $FAKE_DATA.
DOCKER_STUB = r"""#!/usr/bin/env bash
set -euo pipefail
NAME=telegram-message-migrator-app-1
map() {
    local a=${1#"$NAME":}
    a=${a//\/data\//$FAKE_DATA/}
    [[ $a == /data ]] && a=$FAKE_DATA
    printf '%s' "$a"
}
cmd=$1; shift
case $cmd in
    ps) echo "$NAME" ;;
    exec)
        shift  # container name
        args=()
        for a in "$@"; do args+=("$(map "$a")"); done
        [[ ${args[0]} == python ]] && args[0]=$FAKE_PYTHON
        exec "${args[@]}" ;;
    cp) exec cp "$(map "$1")" "$2" ;;
    *) echo "docker stub: unsupported command $cmd" >&2; exit 2 ;;
esac
"""


@pytest.fixture
def env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("sudo", SUDO_STUB), ("docker", DOCKER_STUB)):
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(0o755)

    data = tmp_path / "data"
    (data / "sessions").mkdir(parents=True)
    (data / "sessions" / "a.session").write_bytes(b"session-bytes")
    conn = sqlite3.connect(data / "data.db")
    conn.execute("CREATE TABLE t (x)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()

    # Cron's environment: no USER (cron sets only HOME, LOGNAME, PATH, SHELL).
    cron_env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "LOGNAME": "root",
        "SHELL": "/bin/sh",
        "FAKE_DATA": str(data),
        "FAKE_PYTHON": sys.executable,
        "BACKUP_DIR": str(backup_dir),
    }
    return {"env": cron_env, "backup_dir": backup_dir, "data": data}


def run_backup(env, **extra):
    return subprocess.run(
        ["bash", str(BACKUP_SCRIPT)],
        env={**env, **extra},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_backup_completes_without_user_env(env):
    result = run_backup(env["env"])

    assert result.returncode == 0, result.stderr
    assert "[backup] done" in result.stdout

    (dest,) = env["backup_dir"].glob("tgmigrate-*")
    assert {p.name for p in dest.iterdir()} == {
        "data.db",
        "sessions.tar.gz",
        "MANIFEST.sha256",
    }

    conn = sqlite3.connect(dest / "data.db")
    assert conn.execute("SELECT x FROM t").fetchall() == [(1,)]
    conn.close()

    with tarfile.open(dest / "sessions.tar.gz") as tar:
        assert "sessions/a.session" in tar.getnames()

    for line in (dest / "MANIFEST.sha256").read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        assert hashlib.sha256((dest / name).read_bytes()).hexdigest() == digest

    # Temp snapshots inside the container's /data are cleaned up.
    assert not list(env["data"].glob(".backup-*"))
    assert not list(env["data"].glob(".sessions-*"))


def test_retention_prunes_only_expired_backups(env):
    backup_dir = env["backup_dir"]
    old = backup_dir / "tgmigrate-20200101-030000"
    recent = backup_dir / "tgmigrate-20200201-030000"
    for d, age_days in ((old, 40), (recent, 10)):
        d.mkdir()
        (d / "data.db").write_bytes(b"x")
        ts = time.time() - age_days * 86400
        os.utime(d, (ts, ts))

    result = run_backup(env["env"], RETENTION_DAYS="28")

    assert result.returncode == 0, result.stderr
    assert not old.exists()
    assert recent.exists()
    assert len(list(backup_dir.glob("tgmigrate-*"))) == 2  # recent + new
