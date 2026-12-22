"""A hosted instance with one logged-in visitor, for tests that span a restart."""

from unittest.mock import AsyncMock

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.user_context as uc
from app.routes import chats, transfer, user
from app.routes import setup as setup_routes
from app.transfer_engine import TransferEngine
from app.transfer_queue import TransferQueue

from .engine_harness import SOURCE_CHAT_ID, FakeAccounts


def hosted_application() -> FastAPI:
    application = FastAPI()
    application.include_router(transfer.router)
    application.include_router(chats.router)
    application.include_router(setup_routes.router)
    application.include_router(user.router)
    return application


def _http(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="https://test")


class Server:
    """One run of the server process: startup, a logged-in visitor, shutdown."""

    def __init__(self, application: FastAPI, accounts: FakeAccounts, cookie: str | None = None):
        self.application = application
        self.accounts = accounts
        self.cookie = cookie
        self.http: AsyncClient | None = None
        self.ctx = None

    async def __aenter__(self) -> "Server":
        from app.main import lifespan

        self._lifespan = lifespan(self.application)
        await self._lifespan.__aenter__()
        self.http = _http(self.application)
        if self.cookie is None:
            await self.http.post("/api/setup/credentials", json={"api_id": 1, "api_hash": "h"})
            self.cookie = self.http.cookies.get("session_id")
        else:
            self.http.cookies.set("session_id", self.cookie)
            await self.http.get("/api/transfer/status")  # the session is rebuilt from its database row
        self.ctx = uc.get_context(self.cookie)
        # Stand in for the two logged-in Telegram accounts.
        self.accounts.session_manager.is_authorized = AsyncMock(return_value=True)
        self.ctx.session_manager = self.accounts.session_manager
        self.ctx.engine = TransferEngine(session_manager=self.accounts.session_manager)
        self.ctx.queue = TransferQueue(self.ctx.engine, self.accounts.session_manager)
        return self

    async def __aexit__(self, *exc) -> None:
        # What a stopping process does to running work: its tasks are cancelled from outside.
        await self.ctx.queue.interrupt()
        await self.ctx.engine.interrupt()
        await self.http.aclose()
        await self._lifespan.__aexit__(None, None, None)
        uc._contexts.clear()  # a new process starts with an empty registry

    async def start_job(self) -> str:
        resp = await self.http.post("/api/transfer/jobs", json={"source_chat_id": SOURCE_CHAT_ID, "mode": "forward"})
        assert resp.status_code == 200, resp.text
        return resp.json()["job_id"]

    async def interrupted(self) -> dict | None:
        return (await self.http.get("/api/transfer/status")).json()["interrupted"]
