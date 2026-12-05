"""The app must see each visitor's own address behind the reverse proxy.

Rate limits are keyed by client address. In the production stack every
request reaches the app from the Caddy container, so the address has to
come from a forwarded header, and that header has to be one the proxy
wrote, not one the visitor sent.
"""

from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.routes import setup as setup_routes
from app.routes.auth import limiter

from .conftest import TEST_SERVER_SECRET

REPO_ROOT = Path(__file__).resolve().parent.parent
PROXY_ADDRESS = ("172.18.0.3", 40000)  # the reverse proxy, as the app sees it


class _ComposeLoader(yaml.SafeLoader):
    """SafeLoader that understands compose's ``!reset`` merge tag."""


_ComposeLoader.add_constructor("!reset", lambda loader, node: loader.construct_sequence(node))


def _compose(name: str) -> dict:
    return yaml.load((REPO_ROOT / name).read_text(), Loader=_ComposeLoader)  # nosec B506 - SafeLoader subclass


@pytest.fixture(autouse=True)
def fresh_limiter():
    limiter._storage.reset()
    yield
    limiter._storage.reset()


@pytest.fixture
async def proxied_app(tmp_path, monkeypatch):
    """The setup route behind uvicorn's proxy-header handling, as in production."""
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))

    application = FastAPI()
    application.state.limiter = limiter
    application.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    application.include_router(setup_routes.router)

    from app.database import init_db

    await init_db()
    trusted = _compose("docker-compose.prod.yml")["services"]["app"]["environment"]["FORWARDED_ALLOW_IPS"]
    return ProxyHeadersMiddleware(application, trusted_hosts=trusted)


async def _setup_from(application, visitor_ip: str) -> int:
    transport = ASGITransport(app=application, client=PROXY_ADDRESS)
    async with AsyncClient(transport=transport, base_url="https://test") as http:
        resp = await http.post(
            "/api/setup/credentials",
            json={"api_id": 1, "api_hash": "h"},
            headers={"x-forwarded-for": visitor_ip},
        )
        return resp.status_code


async def test_rate_limit_is_counted_per_visitor_not_per_proxy(proxied_app):
    first_visitor = [await _setup_from(proxied_app, "203.0.113.7") for _ in range(6)]

    second_visitor = await _setup_from(proxied_app, "198.51.100.9")

    assert first_visitor == [200] * 5 + [429]
    assert second_visitor == 200


def test_proxy_overwrites_the_forwarded_address_with_the_one_it_resolved():
    caddyfile = (REPO_ROOT / "caddy" / "Caddyfile").read_text()

    assert "header_up X-Forwarded-For {client_ip}" in caddyfile


def test_forwarded_headers_are_trusted_only_where_the_app_is_not_published():
    base_app = _compose("docker-compose.yml")["services"]["app"]
    prod_app = _compose("docker-compose.prod.yml")["services"]["app"]

    assert "FORWARDED_ALLOW_IPS" not in base_app.get("environment", {})
    assert prod_app["ports"] == []
    assert prod_app["environment"]["FORWARDED_ALLOW_IPS"] == "*"
