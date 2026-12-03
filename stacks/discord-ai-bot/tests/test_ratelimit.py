from bot.ratelimit import CooldownTracker, SlidingWindowLimiter


def test_sliding_window_limiter_enabled_and_disabled() -> None:
    limiter = SlidingWindowLimiter()

    for _ in range(10):
        ok, wait = limiter.try_acquire("model_a", enabled=False, max_requests=2, per_seconds=60.0)
        assert ok is True
        assert wait == 0.0

    ok1, _ = limiter.try_acquire("model_b", enabled=True, max_requests=2, per_seconds=60.0)
    ok2, _ = limiter.try_acquire("model_b", enabled=True, max_requests=2, per_seconds=60.0)
    ok3, wait3 = limiter.try_acquire("model_b", enabled=True, max_requests=2, per_seconds=60.0)

    assert ok1 is True
    assert ok2 is True
    assert ok3 is False
    assert wait3 > 0.0


def test_cooldown_and_circuit_breaker() -> None:
    cd = CooldownTracker()
    assert cd.is_available("m1") is True

    assert cd.record_failure("m1", threshold=3, cooldown_s=30.0) is False
    assert cd.record_failure("m1", threshold=3, cooldown_s=30.0) is False
    assert cd.is_available("m1") is True

    assert cd.record_failure("m1", threshold=3, cooldown_s=30.0) is True
    assert cd.is_available("m1") is False
