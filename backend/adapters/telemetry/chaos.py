"""Chaos wrapper used by the failover demo/tests: a telemetry path that is 'down' raises on
every call and reports unhealthy. Controlled by CHABAGAN_TELEMETRY_DOWN (comma list of path
names, e.g. "primary" or "primary,secondary") or the kv key 'telemetry_down' set via the API."""
from __future__ import annotations


class SwitchablePath:
    def __init__(self, inner, name: str, is_down):
        self.inner, self.name, self.is_down = inner, name, is_down

    @property
    def bundle(self):
        return getattr(self.inner, "bundle", None)

    def health(self) -> dict:
        return {"adapter": self.name, "ok": not self.is_down(self.name)}

    def __getattr__(self, item):
        attr = getattr(self.inner, item)
        if not callable(attr):
            return attr

        def call(*a, **kw):
            if self.is_down(self.name):
                raise ConnectionError(f"telemetry path {self.name} is down")
            return attr(*a, **kw)
        return call
