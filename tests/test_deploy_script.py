"""Deploying must make Caddy serve the Caddyfile that was just pulled.

``git pull`` replaces the Caddyfile with a new inode. A container that
bind-mounts the single file keeps the old one, and ``docker compose up -d``
does not restart Caddy when only that file changed, so a config change
would silently not take effect. The overlay therefore mounts the directory
and the deploy script reloads Caddy after bringing the stack up.
"""

import os
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = REPO_ROOT / "scripts" / "deploy.sh"

# Records every docker invocation; answers `compose ... ps` like a healthy stack.
DOCKER_STUB = """#!/usr/bin/env bash
echo "$*" >> "$DOCKER_CALLS"
case "$*" in
  *" ps"*) echo "app-1 Up 10 seconds (healthy)" ;;
esac
"""


class _ComposeLoader(yaml.SafeLoader):
    """SafeLoader that understands compose's ``!reset`` merge tag."""


_ComposeLoader.add_constructor("!reset", lambda loader, node: loader.construct_sequence(node))


def _run_deploy(tmp_path: Path) -> list[str]:
    """Run a copy of deploy.sh against a stub docker; return the docker calls."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "deploy.sh").write_text(DEPLOY_SCRIPT.read_text())
    (repo / ".env").write_text("DOMAIN=example.test\n")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", DOCKER_STUB), ("sleep", "#!/bin/sh\nexit 0\n")):
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(0o755)

    calls = tmp_path / "docker-calls.log"
    calls.touch()
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "DOCKER_CALLS": str(calls)}
    subprocess.run(["bash", str(repo / "scripts" / "deploy.sh")], check=True, env=env, capture_output=True)  # nosec B603 B607
    return calls.read_text().splitlines()


def test_deploy_reloads_caddy_after_the_stack_is_up(tmp_path):
    calls = _run_deploy(tmp_path)

    up = next(i for i, call in enumerate(calls) if call.endswith("up -d"))
    reload = next(i for i, call in enumerate(calls) if "caddy reload --config /etc/caddy/Caddyfile" in call)
    assert up < reload
    assert " exec -T caddy " in calls[reload]


def test_caddy_mounts_the_config_directory_not_the_single_file():
    overlay = yaml.load((REPO_ROOT / "docker-compose.prod.yml").read_text(), Loader=_ComposeLoader)  # nosec B506
    volumes = overlay["services"]["caddy"]["volumes"]

    assert "./caddy:/etc/caddy:ro" in volumes
    assert not any(volume.startswith("./caddy/Caddyfile:") for volume in volumes)
