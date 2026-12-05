"""One version number, stated in several places, must agree."""

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _released_versions() -> list[str]:
    changelog = (ROOT / "CHANGELOG.md").read_text()
    return re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, flags=re.MULTILINE)


def test_backend_frontend_and_changelog_state_the_same_version():
    backend = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    frontend = json.loads((ROOT / "frontend" / "package.json").read_text())["version"]
    lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text())["version"]

    uv_lock = tomllib.loads((ROOT / "uv.lock").read_text())
    locked_self = next(pkg for pkg in uv_lock["package"] if pkg["name"] == "telegram-message-migrator")

    assert frontend == backend
    assert lock == backend
    assert locked_self["version"] == backend  # run `make lock` after bumping the version
    assert _released_versions()[0] == backend


def test_changelog_lists_releases_newest_first():
    versions = [tuple(int(part) for part in version.split(".")) for version in _released_versions()]

    assert versions == sorted(versions, reverse=True)
