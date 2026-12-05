"""The base compose file decides which host interface the app is published on.

Single-user mode has no authentication, so the default must be loopback;
other interfaces are an explicit opt-in through ``BIND_ADDR``.
"""

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

_VAR_WITH_DEFAULT = re.compile(r"\$\{(\w+):-([^}]*)\}")


def _published_app_ports(env: dict[str, str]) -> list[tuple[str, str, str]]:
    """Return (host_ip, host_port, container_port) for the app service.

    Resolves compose's ``${VAR:-default}`` interpolation against *env*.
    """
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    result = []
    for mapping in compose["services"]["app"]["ports"]:
        resolved = _VAR_WITH_DEFAULT.sub(lambda m: env.get(m[1], m[2]), mapping)
        parts = resolved.split(":")
        assert len(parts) == 3, f"port mapping must name a host address: {mapping!r}"
        result.append((parts[0], parts[1], parts[2]))
    return result


def test_app_port_is_published_on_loopback_by_default():
    ports = _published_app_ports(env={})

    assert ports == [("127.0.0.1", "8000", "8000")]


def test_bind_addr_opts_in_to_another_interface():
    ports = _published_app_ports(env={"BIND_ADDR": "0.0.0.0", "PORT": "9000"})

    assert ports == [("0.0.0.0", "9000", "8000")]
