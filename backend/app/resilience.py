"""Section 19 Resilience & Observer Patterns: Bulkhead, RetryBudget, and DomainEventBus.

* Bulkhead: isolates outbound adapter pools (telemetry, reasoning, remediation) using bounded
  concurrency and dedicated ThreadPoolExecutors so one slow or failing dependency cannot starve
  other adapters or API request handlers.
* RetryBudget: sliding-window cap on outbound adapter retries to prevent self-inflicted
  amplification against degraded backends.
* DomainEventBus (Observer): dedicated subscriber registry for committed domain events so audit,
  notifications, metrics and self-OTel logs decouple cleanly from application stages.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Any, Callable

log = logging.getLogger("chabagan.resilience")


class BulkheadRejected(RuntimeError):
    """Raised when an adapter bulkhead pool has reached its concurrency limit."""


class Bulkhead:
    """Dedicated ThreadPoolExecutor + bounded Semaphore isolating one outbound adapter group."""

    def __init__(self, name: str, max_workers: int = 4, max_pending: int = 8, timeout_s: float = 15.0):
        self.name = name
        self.max_workers = max(1, int(max_workers))
        self.max_pending = max(0, int(max_pending))
        self.timeout_s = float(timeout_s)
        self._sem = threading.Semaphore(self.max_workers + self.max_pending)
        self._pool = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix=f"bh-{name}")
        self._lock = threading.Lock()
        self.active = 0
        self.executed = 0
        self.rejected = 0
        self.errors = 0

    def run(self, fn: Callable[..., Any], *args: Any, timeout: float | None = None, **kwargs: Any) -> Any:
        if not self._sem.acquire(blocking=False):
            with self._lock:
                self.rejected += 1
            raise BulkheadRejected(f"bulkhead '{self.name}' saturated (max_workers={self.max_workers}, max_pending={self.max_pending})")
        with self._lock:
            self.active += 1
        try:
            fut = self._pool.submit(fn, *args, **kwargs)
            res = fut.result(timeout=self.timeout_s if timeout is None else timeout)
            with self._lock:
                self.executed += 1
            return res
        except FuturesTimeout as exc:
            with self._lock:
                self.errors += 1
            raise TimeoutError(f"bulkhead '{self.name}' timed out after {timeout or self.timeout_s}s") from exc
        except Exception:
            with self._lock:
                self.errors += 1
            raise
        finally:
            with self._lock:
                self.active = max(0, self.active - 1)
            self._sem.release()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "name": self.name,
                "max_workers": self.max_workers,
                "max_pending": self.max_pending,
                "active": self.active,
                "executed": self.executed,
                "rejected": self.rejected,
                "errors": self.errors,
            }


class BulkheadRegistry:
    """Owns separate Bulkhead pools per outbound adapter boundary."""

    def __init__(self, specs: dict[str, tuple[int, int, float]] | None = None):
        defaults = specs or {
            "telemetry": (4, 8, 8.0),
            "reasoning": (3, 6, 12.0),
            "remediation": (2, 6, 20.0),
        }
        self._pools: dict[str, Bulkhead] = {
            name: Bulkhead(name, max_workers=w, max_pending=p, timeout_s=t)
            for name, (w, p, t) in defaults.items()
        }

    def get(self, name: str) -> Bulkhead:
        if name not in self._pools:
            self._pools[name] = Bulkhead(name)
        return self._pools[name]

    def run(self, pool: str, fn: Callable[..., Any], *args: Any, timeout: float | None = None, **kwargs: Any) -> Any:
        return self.get(pool).run(fn, *args, timeout=timeout, **kwargs)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {name: bh.stats() for name, bh in self._pools.items()}


class RetryBudget:
    """Sliding-window retry budget capping retries per outbound adapter."""

    def __init__(self, name: str, max_retries: int = 10, window_seconds: float = 60.0):
        self.name = name
        self.max_retries = max(1, int(max_retries))
        self.window_seconds = float(window_seconds)
        self._lock = threading.Lock()
        self._events: deque[float] = deque()
        self.consumed = 0
        self.denied = 0

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._events and self._events[0] < cutoff:
            self._events.popleft()

    def try_consume(self, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        with self._lock:
            self._prune(t)
            if len(self._events) >= self.max_retries:
                self.denied += 1
                return False
            self._events.append(t)
            self.consumed += 1
            return True

    def stats(self, now: float | None = None) -> dict[str, Any]:
        t = time.monotonic() if now is None else now
        with self._lock:
            self._prune(t)
            used = len(self._events)
            return {
                "name": self.name,
                "window_seconds": self.window_seconds,
                "max_retries": self.max_retries,
                "used_in_window": used,
                "remaining": max(0, self.max_retries - used),
                "total_consumed": self.consumed,
                "total_denied": self.denied,
            }


class RetryBudgetRegistry:
    def __init__(self, specs: dict[str, tuple[int, float]] | None = None):
        defaults = specs or {
            "telemetry": (60, 60.0),
            "reasoning": (15, 60.0),
            "remediation": (10, 60.0),
        }
        self._budgets: dict[str, RetryBudget] = {
            name: RetryBudget(name, max_retries=cap, window_seconds=win)
            for name, (cap, win) in defaults.items()
        }

    def get(self, name: str) -> RetryBudget:
        if name not in self._budgets:
            self._budgets[name] = RetryBudget(name)
        return self._budgets[name]

    def try_consume(self, name: str) -> bool:
        return self.get(name).try_consume()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {name: b.stats() for name, b in self._budgets.items()}


class DomainEventBus:
    """Observer / Domain Events registry: decouples incident state transitions from downstream subscribers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, list[tuple[str, Callable[[str, dict[str, Any]], None]]]] = defaultdict(list)
        self.published = 0
        self.delivered = 0
        self.errors = 0

    def subscribe(self, event_type: str, handler: Callable[[str, dict[str, Any]], None], name: str | None = None) -> None:
        label = name or getattr(handler, "__name__", "subscriber")
        with self._lock:
            self._subs[event_type].append((label, handler))

    def publish(self, entity_id: str, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        with self._lock:
            wildcard = list(self._subs.get("*", []))
        for ev in events:
            et = ev.get("type", "")
            with self._lock:
                handlers = wildcard + list(self._subs.get(et, []))
            self.published += 1
            for label, fn in handlers:
                try:
                    fn(entity_id, ev)
                    self.delivered += 1
                except Exception:
                    self.errors += 1
                    log.exception("domain event subscriber %s failed for %s (%s)", label, entity_id, et)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            names = sorted({lbl for lst in self._subs.values() for lbl, _ in lst})
            return {
                "subscribers": names,
                "subscriber_count": len(names),
                "events_published": self.published,
                "deliveries": self.delivered,
                "errors": self.errors,
            }
