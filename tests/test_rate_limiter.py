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


def _configure(monkeypatch, **env: str) -> None:
    """Change settings after the autouse fixture has already loaded them."""
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("app.config._settings", None)


def test_daily_cap_opens_exactly_when_the_countdown_reaches_zero(monkeypatch):
    from app.rate_limiter import RateLimiter

    now = [1_800_000_000.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    _configure(monkeypatch, DAILY_MESSAGE_CAP="1")
    rl = RateLimiter()
    rl.increment_daily()
    now[0] += 3600

    assert rl.check_daily_cap() is True
    assert rl.seconds_until_daily_room() == 82800

    now[0] += rl.seconds_until_daily_room()

    assert rl.check_daily_cap() is False


def test_no_stretch_of_24_hours_exceeds_the_cap(monkeypatch):
    """Two days of sending as fast as the cap allows, with the records read again now and then (as every chat does)."""
    from app.rate_limiter import RateLimiter

    now = [1_800_000_000.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    rl = RateLimiter()
    sent: list[float] = []
    waits = 0
    while now[0] < 1_800_000_000.0 + 3 * 86400:
        if len(sent) % 700 == 0:
            rl.restore_daily([moment for moment in sent if moment >= now[0] - 86400])
        if rl.check_daily_cap():
            waits += 1
            now[0] += rl.seconds_until_daily_room()
            continue
        rl.increment_daily()
        sent.append(now[0])
        now[0] += 4.5

    busiest = max(sum(1 for later in sent[i : i + 1501] if later < moment + 86400) for i, moment in enumerate(sent))
    assert busiest == 1500
    assert len(sent) >= 4400  # three days: the cap is used, not just kept
    assert waits < 50  # a job at the cap goes on in stretches, not message by message


async def _measured_pace(monkeypatch, op: str, messages: int = 3000) -> float:
    """Seconds per message of the real limiter, run on a simulated clock."""
    import random

    from app.rate_limiter import RateLimiter

    now = [1_800_000_000.0]

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr("time.time", lambda: now[0])
    monkeypatch.setattr("asyncio.sleep", sleep)
    random.seed(7)
    rl = RateLimiter()
    start = now[0]
    for _ in range(messages):
        await rl.acquire(op)
        now[0] += 0.3  # the send itself
        await rl.batch_cooldown()
    return (now[0] - start) / messages


@pytest.mark.parametrize("op", ["forward", "relay_forward", "copy_text", "copy_file"])
async def test_estimated_pace_matches_the_limiter(monkeypatch, op):
    from app.rate_limiter import average_seconds_per_message

    estimate = average_seconds_per_message(op)

    assert estimate == pytest.approx(await _measured_pace(monkeypatch, op), rel=0.04)


async def test_estimated_pace_follows_the_configured_limits(monkeypatch):
    from app.rate_limiter import average_seconds_per_message

    default = average_seconds_per_message("forward")
    _configure(
        monkeypatch,
        FORWARD_BASE_DELAY="2",
        FORWARD_BURST="1",
        BATCH_SIZE="10",
        BATCH_COOLDOWN="30",
        LONG_PAUSE_INTERVAL="50",
    )

    estimate = average_seconds_per_message("forward")

    assert estimate != pytest.approx(default, rel=0.04)
    assert estimate == pytest.approx(await _measured_pace(monkeypatch, "forward"), rel=0.04)


def test_restoring_the_daily_count_never_lowers_it(monkeypatch):
    from app.rate_limiter import RateLimiter

    now = [1_800_000_000.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    rl = RateLimiter()
    for _ in range(5):
        rl.increment_daily()

    rl.restore_daily([now[0] - 7200] * 3)

    assert rl.daily_remaining() == 1495


def test_a_new_limiter_counts_the_messages_on_record(monkeypatch):
    from app.rate_limiter import RateLimiter

    now = [1_800_000_000.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    rl = RateLimiter()  # new after a restart

    rl.restore_daily([now[0] - 7200] * 1200)

    assert rl.daily_remaining() == 300
    now[0] += 86400 - 7200
    assert rl.daily_remaining() == 1500
