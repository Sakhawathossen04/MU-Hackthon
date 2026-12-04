"""Notification adapter: records notifications in the shared store (visible in the UI) and the
process log. A paging integration would implement the same Notification port."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

log = logging.getLogger("chabagan.notify")


class StoreNotifier:
    def __init__(self, store, limit: int = 200):
        self.store, self.limit = store, limit

    def notify(self, kind: str, payload: dict) -> None:
        item = {"kind": kind, "at": datetime.now(timezone.utc).isoformat(), **payload}
        log.info("notify %s %s", kind, {k: v for k, v in payload.items() if k in ("incident", "severity", "target")})
        try:
            items = self.store.kv_get("notifications", [])
            items = ([item] + items)[: self.limit]
            self.store.kv_set("notifications", items)
        except Exception:  # notification must never break the pipeline
            log.exception("notification failed")
