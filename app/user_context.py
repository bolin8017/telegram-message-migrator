"""UserContext registry — holds per-user state and maps session tokens to contexts."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


class RegistryFullError(Exception):
    """Raised when the global context limit is reached."""


@dataclass
class UserContext:
    """Per-user state container.

    Holds references to Telethon clients, transfer engine, and other
    per-session objects.  Uses ``Any`` type hints to avoid circular imports;
    actual types are enforced at runtime by the components that set them.
    """

    user_id: int  # Telegram user ID of account A once it logs in; a placeholder before
    session_token: str  # browser cookie value
    session_manager: Any = None  # will be SessionManager (avoid circular import)
    engine: Any = None  # will be TransferEngine | None
    queue: Any = None  # will be TransferQueue | None
    live_forwarder: Any = None  # will be LiveForwarder | None
    rate_limiter: Any = None  # will be RateLimiter
    last_active: datetime = field(default_factory=lambda: datetime.now(UTC))
    api_id: int = 0  # decrypted, in-memory only
    api_hash: str = ""  # decrypted, in-memory only
    user_agent_hash: str | None = None  # SHA-256 of User-Agent at session creation
    ip_prefix: str | None = None  # network prefix of IP at session creation
    last_active_persisted: datetime | None = None  # last value written to the DB row
    key_id: int = 0  # what the session row's encryption key is derived from; never changes

    @property
    def is_busy(self) -> bool:
        """True while a transfer job runs or live forwarding is on.

        Busy contexts are never unloaded to make room for another session.
        """
        return (
            getattr(self.engine, "is_running", False) is True
            or getattr(self.queue, "is_running", False) is True
            or getattr(self.live_forwarder, "active", False) is True
        )


# ---------------------------------------------------------------------------
# Global registry
# ---------------------------------------------------------------------------

_contexts: dict[str, UserContext] = {}  # session_token → UserContext


# ---------------------------------------------------------------------------
# Registry operations
# ---------------------------------------------------------------------------


def register_context(ctx: UserContext, *, max_contexts: int = 50) -> None:
    """Add a context to the registry.

    Raises:
        RegistryFullError: If the global limit (*max_contexts*) is reached.
    """
    if len(_contexts) >= max_contexts:
        raise RegistryFullError(f"Global context limit reached ({max_contexts})")
    _contexts[ctx.session_token] = ctx


def get_context(token: str) -> UserContext | None:
    """Look up a context by session token.  Returns ``None`` if not found."""
    return _contexts.get(token)


def remove_context(token: str) -> None:
    """Remove a context from the registry.  No-op if *token* is not found."""
    _contexts.pop(token, None)


def pick_eviction_candidate() -> UserContext | None:
    """The least recently active context that is not doing work, if any."""
    idle = [ctx for ctx in _contexts.values() if not ctx.is_busy]
    return min(idle, key=lambda ctx: ctx.last_active, default=None)


def get_all_contexts() -> dict[str, UserContext]:
    """Return a shallow copy of the registry for cleanup iteration."""
    return dict(_contexts)
