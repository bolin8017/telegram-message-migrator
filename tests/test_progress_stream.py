"""What the progress stream delivers to the browser.

The engine broadcasts typed events; ``GET /api/transfer/progress/{job_id}``
forwards them as server-sent events. An event type the route does not
forward never reaches the progress view, whatever the view subscribes to.
"""

import asyncio
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.user_context as uc
from app.routes import setup as setup_routes
from app.routes import transfer
from app.routes.auth import limiter

from .conftest import TEST_SERVER_SECRET

# Every event type TransferEngine broadcasts (see its _broadcast / _broadcast_sync calls).
ENGINE_EVENTS = [
    "progress",
    "file_progress",
    "message_transferred",
    "message_skipped",
    "message_failed",
    "rate_limited",
    "auto_paused",
    "daily_cap",
    "auth_expired",
    "job_paused",
    "job_resumed",
    "job_completed",  # last: a terminal event closes the stream
]


@pytest.fixture(autouse=True)
def hosted(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    limiter.enabled = False
    yield
    limiter.enabled = True


async def _stream(events: list[str]) -> str:
    """Put *events* on a job's queue and return what the progress stream sends for them."""
    from app.database import init_db

    await init_db()
    application = FastAPI()
    application.include_router(transfer.router)
    application.include_router(setup_routes.router)
    queue: asyncio.Queue = asyncio.Queue()
    for name in events:
        queue.put_nowait({"type": name, "data": {"n": 1}})
    async with AsyncClient(transport=ASGITransport(app=application), base_url="https://test") as http:
        await http.post("/api/setup/credentials", json={"api_id": 1, "api_hash": "h"})
        ctx = uc.get_context(http.cookies.get("session_id"))
        ctx.engine = MagicMock(job_id="job-1", subscribe=MagicMock(return_value=queue))
        resp = await asyncio.wait_for(http.get("/api/transfer/progress/job-1"), timeout=5)
    return resp.text


async def test_every_event_the_engine_broadcasts_reaches_the_browser():
    body = await _stream(ENGINE_EVENTS)

    delivered = [line.removeprefix("event: ") for line in body.splitlines() if line.startswith("event: ")]
    assert delivered == ENGINE_EVENTS


def test_the_list_above_is_what_the_engine_broadcasts():
    import re
    from pathlib import Path

    source = (Path(transfer.__file__).parent.parent / "transfer_engine.py").read_text()
    # _broadcast("name", ...), _broadcast_sync(\n "name", ...) and the job_<status> events of _finish().
    named = set(re.findall(r'_broadcast(?:_sync)?\(\s*"([a-z_]+)"', source))
    finals = {"job_completed", "job_failed", "job_cancelled"}

    assert named | finals == set(ENGINE_EVENTS) | finals


async def test_an_event_of_an_unknown_type_is_not_forwarded():
    body = await _stream(["progress", "made_up_event", "job_completed"])

    assert "made_up_event" not in body
