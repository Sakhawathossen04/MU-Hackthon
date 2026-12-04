"""The worker (14A): executes queued actions and verifications from the transactional outbox,
expires approvals (never auto-approves), and writes a heartbeat for the dead-man's switch.

    python -m backend.app.worker            # separate process; the API stays up without it

Interrupted work is resumed: a claimed item whose lease expired is claimed again, and the
idempotency table guarantees its side effect is applied once.
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import time
from datetime import datetime, timedelta, timezone

from backend.domain.lifecycle import DomainError, Status

log = logging.getLogger("chabagan.worker")


class Worker:
    def __init__(self, container, name: str = None, poll_seconds: float = 0.5, max_attempts: int = 3):
        self.c = container
        self.name = name or f"worker-{socket.gethostname()}-{os.getpid()}"
        self.poll, self.max_attempts = poll_seconds, max_attempts
        self.stop = False
        self.processed = 0

    def heartbeat(self) -> None:
        self.c.store.kv_set("worker_heartbeat", {"worker": self.name, "at": datetime.now(timezone.utc).isoformat(),
                                                 "processed": self.processed})

    def tick(self) -> bool:
        """Process at most one item. Returns True if something was done."""
        self.heartbeat()
        self.expire_approvals()
        item = self.c.store.claim(self.name, lease_seconds=60)
        if not item:
            return False
        svc = self.c.service
        t0 = time.monotonic()
        try:
            if item["kind"] == "execute_action":
                res = svc.run_action(item, self.name)
            elif item["kind"] == "verify":
                res = svc.run_verify(item, self.name)
                res = {"status": res.get("status")}
            else:
                raise ValueError(f"unknown outbox kind {item['kind']}")
            self.c.store.complete(item["id"], res if isinstance(res, dict) else {"ok": True})
            self.c.metrics.inc("chabagan_worker_items_total", {"kind": item["kind"], "outcome": "done"}, help="Outbox items processed")
        except DomainError as e:
            log.warning("outbox %s rejected: %s", item["id"], e)
            self.c.store.fail(item["id"], f"{e.code}: {e}", None, dead=True)
            self.c.metrics.inc("chabagan_worker_items_total", {"kind": item["kind"], "outcome": "rejected"})
        except Exception as e:
            dead = item["attempts"] >= self.max_attempts
            log.exception("outbox %s failed (attempt %s)", item["id"], item["attempts"])
            self.c.store.fail(item["id"], f"{type(e).__name__}: {e}", None if dead else 2 ** item["attempts"], dead=dead)
            self.c.metrics.inc("chabagan_worker_items_total", {"kind": item["kind"], "outcome": "dead" if dead else "retry"})
            if dead and item.get("stream"):
                try:
                    inc = svc.load(item["stream"])
                    if inc.status != Status.ESCALATED:
                        svc._escalate(inc, self.name, "worker", f"action failed {item['attempts']} times: {e}", {"outbox": item["id"]})
                except Exception:
                    log.exception("escalation after dead letter failed")
        finally:
            self.processed += 1
            self.c.metrics.observe("chabagan_worker_item_seconds", time.monotonic() - t0, {"kind": item["kind"]})
        return True

    def expire_approvals(self) -> None:
        cfg = self.c.service.cfg()["agent"].get("approvals", {})
        timeout = timedelta(minutes=float(cfg.get("timeout_minutes", 10)))
        now = datetime.now(timezone.utc)
        for row in self.c.store.list_incidents(status=Status.AWAITING_APPROVAL):
            pend = [a for a in (row.get("actions") or {}).values() if a.get("last") == "approval_requested"]
            if not pend:
                continue
            at = pend[-1].get("requested_at")
            if at and now - datetime.fromisoformat(at) > timeout:
                inc = self.c.service.load(row["id"])
                if inc.status == Status.AWAITING_APPROVAL:
                    self.c.service._escalate(inc, self.name, "worker", f"approval not given within {cfg.get('timeout_minutes')} min: "
                                             "escalated (never auto-approved)", {"action_id": pend[-1].get("action_id")})

    def run_forever(self) -> None:
        log.info("worker %s started", self.name)
        while not self.stop:
            try:
                if not self.tick():
                    time.sleep(self.poll)
            except Exception:
                log.exception("worker loop error (store unreachable?)")
                time.sleep(2)


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from backend.app.container import Container
    c = Container(instance=os.environ.get("CHABAGAN_INSTANCE", "worker"))
    w = Worker(c)
    signal.signal(signal.SIGTERM, lambda *a: setattr(w, "stop", True))
    w.run_forever()


if __name__ == "__main__":
    main()
