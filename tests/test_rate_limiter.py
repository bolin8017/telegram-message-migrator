import pytest

from app.config import init_settings

from .conftest import TEST_API_HASH, TEST_API_ID


@pytest.fixture(autouse=True)
def _setup_settings(monkeypatch):
    """Set required env vars and initialize settings for rate limiter tests."""
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)
    init_settings()


def test_rate_limiter_daily_cap():
    from app.rate_limiter import RateLimiter

    rl = RateLimiter()
    assert rl.check_daily_cap() is False
    assert rl.daily_remaining() == 1500


def test_rate_limiter_flood_record():
    from app.rate_limiter import RateLimiter

    rl = RateLimiter()
    rl.record_flood_wait()
    assert rl.should_auto_pause() is False
    rl.record_flood_wait()
    assert rl.should_auto_pause() is True


def test_rate_limiter_reset():
    from app.rate_limiter import RateLimiter

    rl = RateLimiter()
    rl.record_flood_wait()
    rl.reset()
    assert rl.should_auto_pause() is False


def test_rate_limiter_default_forward_rate():
    from app.rate_limiter import RateLimiter

    rl = RateLimiter()

    # forward: one message per 3.0 s base delay
    assert abs(rl._rate("forward") - 1.0 / 3.0) < 0.01


def test_rate_limiter_relay_forward_config():
    from app.rate_limiter import RateLimiter

    rl = RateLimiter()
    cfg = rl._cfg("relay_forward")
    assert cfg.base_delay == 4.0
    assert cfg.jitter == 0.4
    assert cfg.burst == 1


def test_rate_limiter_relay_forward_rate():
    from app.rate_limiter import RateLimiter

    rl = RateLimiter()
    rate = rl._rate("relay_forward")
    assert abs(rate - 1.0 / 4.0) < 0.01
