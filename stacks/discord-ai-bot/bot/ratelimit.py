import time
from collections import deque


class SlidingWindowLimiter:
    """In-memory sliding window rate limiter."""

    def __init__(self) -> None:
        self._windows: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float, per_seconds: float) -> deque[float]:
        q = self._windows.setdefault(key, deque())
        cutoff = now - per_seconds
        while q and q[0] <= cutoff:
            q.popleft()
        return q

    def try_acquire(self, key: str, enabled: bool, max_requests: int, per_seconds: float) -> tuple[bool, float]:
        if not enabled:
            return True, 0.0

        now = time.monotonic()
        q = self._prune(key, now, per_seconds)
        if len(q) >= max_requests:
            retry_after = max(0.1, (q[0] + per_seconds) - now)
            return False, retry_after

        q.append(now)
        return True, 0.0

    def check_wait_time(self, key: str, enabled: bool, max_requests: int, per_seconds: float) -> float:
        if not enabled:
            return 0.0
        now = time.monotonic()
        q = self._prune(key, now, per_seconds)
        if len(q) >= max_requests:
            return max(0.1, (q[0] + per_seconds) - now)
        return 0.0


class CooldownTracker:
    """
    Tracks temporary model cooldowns (from 429 Retry-After headers) and
    consecutive failure circuit-breakers with half-open single-request probing.
    """

    def __init__(self) -> None:
        self._cooldown_until: dict[str, float] = {}
        self._consecutive_failures: dict[str, int] = {}
        self._half_open_probe_needed: set[str] = set()

    def is_available(self, model_key: str) -> bool:
        now = time.monotonic()
        until = self._cooldown_until.get(model_key, 0.0)
        if now < until:
            return False
        return True

    def get_remaining_cooldown(self, model_key: str) -> float:
        now = time.monotonic()
        until = self._cooldown_until.get(model_key, 0.0)
        return max(0.0, until - now)

    def set_retry_after(self, model_key: str, seconds: float) -> None:
        if seconds > 0:
            self._cooldown_until[model_key] = max(
                self._cooldown_until.get(model_key, 0.0),
                time.monotonic() + seconds,
            )

    def record_success(self, model_key: str) -> None:
        self._consecutive_failures[model_key] = 0
        self._half_open_probe_needed.discard(model_key)

    def record_failure(
        self,
        model_key: str,
        threshold: int = 3,
        cooldown_s: float = 120.0,
    ) -> bool:
        count = self._consecutive_failures.get(model_key, 0) + 1
        self._consecutive_failures[model_key] = count

        if model_key in self._half_open_probe_needed or count >= threshold:
            self._cooldown_until[model_key] = time.monotonic() + cooldown_s
            self._half_open_probe_needed.add(model_key)
            return True
        return False
