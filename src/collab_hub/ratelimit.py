"""Per-IP sliding one-minute limits: all requests, and failed key or invite attempts."""
import time
from collections import deque
from typing import Callable


class IpLimiter:
    def __init__(self, per_min: int, failures_per_min: int, clock: Callable[[], float] = time.monotonic):
        self.per_min = per_min
        self.failures_per_min = failures_per_min
        self.clock = clock
        self._requests: dict[str, deque] = {}
        self._failures: dict[str, deque] = {}

    def _recent(self, table: dict[str, deque], ip: str) -> int:
        window = table.get(ip)
        if window is None:
            return 0
        cutoff = self.clock() - 60
        while window and window[0] <= cutoff:
            window.popleft()
        if not window:
            del table[ip]
        return len(window)

    def allow(self, ip: str) -> bool:
        """Count a request; False when this IP is over either limit."""
        if self._recent(self._failures, ip) >= self.failures_per_min:
            return False
        if self._recent(self._requests, ip) >= self.per_min:
            return False
        self._requests.setdefault(ip, deque()).append(self.clock())
        return True

    def fail(self, ip: str) -> None:
        self._failures.setdefault(ip, deque()).append(self.clock())

    def prune(self) -> None:
        """Forget IPs with nothing in the last minute."""
        for table in (self._requests, self._failures):
            for ip in list(table):
                self._recent(table, ip)
