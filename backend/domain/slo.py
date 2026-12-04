"""R1: the service level indicator, exclusions, error budget and multi-window burn rate.

Design:
* Exclusions are Specifications built from configuration (Strategy + Specification, Section 19).
  Each rule explains itself and is counted separately; the indicator is also recomputed without
  each rule so a reviewer can disagree with a rule and see the consequence.
* The indicator is computed from two independent paths: the raw request observations and the
  metric series (Appendix A.3). Both are shown; they must agree.
* Burn rates come from the four-tier ladder; a tier fires only when its long AND short windows
  both burn. When the data does not cover a window, the configured missing-history assumption
  is applied and stated (Section 17 erratum 5).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable, Iterable, Optional

from .query import parse_selector, range_seconds


# --------------------------------------------------------------------------- exclusions
@dataclass(frozen=True)
class ExclusionRule:
    id: str
    explain: str
    predicate: Callable[[object], bool]
    enabled: bool = True

    def matches(self, req) -> bool:
        return self.enabled and self.predicate(req)


def _field_predicate(key: str, cond) -> Callable[[object], bool]:
    if isinstance(cond, dict):
        (op, ref), = cond.items()
        ops = {"gt": lambda v: v is not None and v > ref, "lt": lambda v: v is not None and v < ref,
               "gte": lambda v: v is not None and v >= ref, "lte": lambda v: v is not None and v <= ref,
               "in": lambda v: v in ref, "eq": lambda v: v == ref, "ne": lambda v: v != ref}
        if op not in ops:
            raise ValueError(f"unknown operator {op!r} in exclusion for {key}")
        test = ops[op]
    else:
        test = lambda v: v == cond  # noqa: E731
    # legacy template form attempt_number_gt: 1
    if key.endswith("_gt") and not isinstance(cond, dict):
        base, ref = key[:-3], cond
        return lambda r: getattr(r, base, None) is not None and getattr(r, base) > ref
    return lambda r: test(getattr(r, key, None))


def build_rules(config: list) -> list[ExclusionRule]:
    rules = []
    for item in config or []:
        preds = [_field_predicate(k, v) for k, v in (item.get("match") or {}).items()]
        if not preds:
            raise ValueError(f"exclusion {item.get('id')} has no match clause")
        rules.append(ExclusionRule(
            id=item["id"], explain=item.get("explain") or ", ".join(f"{k}={v}" for k, v in item["match"].items()),
            predicate=lambda r, ps=tuple(preds): all(p(r) for p in ps), enabled=item.get("enabled", True)))
    return rules


def is_error(req) -> bool:
    return req.outcome != "success"


@dataclass
class RuleEffect:
    id: str
    explain: str
    enabled: bool
    removed: int                 # requests matching this rule
    removed_errors: int          # of which failed
    removed_exclusive: int       # removed only by this rule (no double counting across rules)
    indicator_without_rule: Optional[float]
    error_rate_without_rule: Optional[float]
    burn_without_rule: Optional[float]

    def as_dict(self) -> dict:
        return dict(self.__dict__, statement=f"removed {self.removed:,} requests: {self.explain}")


@dataclass
class Indicator:
    total_raw: int
    errors_raw: int
    total: int
    errors: int
    objective: float
    effects: list
    path: str = "requests"

    @property
    def sli(self) -> Optional[float]:
        return None if self.total == 0 else 1 - self.errors / self.total

    @property
    def error_rate(self) -> Optional[float]:
        return None if self.total == 0 else self.errors / self.total

    @property
    def raw_error_rate(self) -> Optional[float]:
        return None if self.total_raw == 0 else self.errors_raw / self.total_raw

    @property
    def allowed_error_rate(self) -> float:
        return 1 - self.objective

    def burn(self) -> Optional[float]:
        return None if self.error_rate is None else self.error_rate / self.allowed_error_rate

    def as_dict(self) -> dict:
        return {"path": self.path, "objective": self.objective, "total_raw": self.total_raw,
                "errors_raw": self.errors_raw, "raw_error_rate": self.raw_error_rate,
                "raw_burn": None if self.raw_error_rate is None else self.raw_error_rate / self.allowed_error_rate,
                "total": self.total, "errors": self.errors, "sli": self.sli, "error_rate": self.error_rate,
                "burn": self.burn(), "exclusions": [e.as_dict() for e in self.effects]}


def compute_indicator(requests: Iterable, rules: list[ExclusionRule], objective: float) -> Indicator:
    reqs = list(requests)
    allowed = 1 - objective
    active = [r for r in rules if r.enabled]

    def kept(excluding: list[ExclusionRule]):
        t = e = 0
        for q in reqs:
            if any(r.predicate(q) for r in excluding):
                continue
            t += 1
            e += is_error(q)
        return t, e

    total, errors = kept(active)
    effects = []
    for rule in rules:
        matching = [q for q in reqs if rule.predicate(q)]
        exclusive = [q for q in matching if not any(o.predicate(q) for o in active if o.id != rule.id)]
        others = [o for o in active if o.id != rule.id]
        t2, e2 = kept(others)
        rate2 = (e2 / t2) if t2 else None
        effects.append(RuleEffect(
            id=rule.id, explain=rule.explain, enabled=rule.enabled, removed=len(matching) if rule.enabled else 0,
            removed_errors=sum(is_error(q) for q in matching) if rule.enabled else 0,
            removed_exclusive=len(exclusive) if rule.enabled else 0,
            indicator_without_rule=None if rate2 is None else 1 - rate2, error_rate_without_rule=rate2,
            burn_without_rule=None if rate2 is None else rate2 / allowed))
    return Indicator(len(reqs), sum(is_error(q) for q in reqs), total, errors, objective, effects)


# --------------------------------------------------------------------------- metric path
def _leaf_series(samples: list, selector_text: str) -> list:
    """Series that match the selector, dropping aggregates whose labels are a strict subset of
    another matching series' labels (B ships both the aggregate and the per-rollout split)."""
    sel = parse_selector(selector_text)
    match = [m for m in samples if sel.matches(m.name, m.labels) and m.value is not None]
    leaves = []
    for m in match:
        items = set(m.labels.items())
        if any(items < set(o.labels.items()) for o in match if o is not m):
            continue
        leaves.append(m)
    return leaves


def metric_path_indicator(samples: list, cfg: dict, objective: float, rules: list[ExclusionRule]) -> Optional[dict]:
    """The SLI from metric series alone. Returns None when the series are absent."""
    if not cfg:
        return None
    totals = _leaf_series(samples, cfg["total"])
    errs = _leaf_series(samples, cfg["errors"])
    if not totals:
        return None
    allowed = 1 - objective
    ex_cfg = cfg.get("exclusions") or {}
    enabled = {r.id for r in rules if r.enabled}

    def excluded_by(m, rid):
        spec = ex_cfg.get(rid)
        return bool(spec) and rid in enabled and str(m.labels.get(spec["label"])) == str(spec["equals"])

    def compute(active: set):
        t = sum(m.value for m in totals if not any(excluded_by(m, r) for r in active))
        e = sum(m.value for m in errs if not any(excluded_by(m, r) for r in active))
        # a rule whose label exists only on error series (429 shed at the edge): those
        # requests leave the denominator too, since they are not user-visible requests
        for r in active:
            if not any(excluded_by(x, r) for x in totals):
                t -= sum(m.value for m in errs if excluded_by(m, r))
        return t, e

    t_raw = sum(m.value for m in totals)
    e_raw = sum(m.value for m in errs)
    t, e = compute(enabled)
    per_rule = []
    for rid in ex_cfg:
        removed_err = sum(m.value for m in errs if excluded_by(m, rid))
        removed_tot = sum(m.value for m in totals if excluded_by(m, rid)) or (removed_err if removed_err else 0)
        t2, e2 = compute(enabled - {rid})
        per_rule.append({"id": rid, "removed": removed_tot, "removed_errors": removed_err,
                         "error_rate_without_rule": (e2 / t2) if t2 else None,
                         "series": [m.id for m in totals + errs if excluded_by(m, rid)]})
    rate = (e / t) if t else None
    return {"path": "metrics", "total_raw": t_raw, "errors_raw": e_raw, "total": t, "errors": e,
            "error_rate": rate, "sli": None if rate is None else 1 - rate,
            "burn": None if rate is None else rate / allowed, "exclusions": per_rule,
            "series": [m.id for m in totals + errs],
            "note": "edge counters count logical requests, so retried attempts never reach this path"}


# --------------------------------------------------------------------------- budget
def error_budget(objective: float, window_days: int, observed_requests: float, observed_seconds: float,
                 errors: float, consumed_before: float = 0.0) -> dict:
    """30-day budget expressed in requests at the observed request rate (Appendix C)."""
    rps = observed_requests / observed_seconds if observed_seconds else 0
    window_requests = rps * window_days * 86400
    budget_requests = window_requests * (1 - objective)
    consumed = errors / budget_requests if budget_requests else 0.0
    total_consumed = consumed_before + consumed
    return {"objective": objective, "window_days": window_days, "requests_per_second": rps,
            "window_requests": window_requests, "budget_requests": budget_requests,
            "consumed_by_this_window": consumed, "consumed_before": consumed_before,
            "remaining": max(0.0, 1 - total_consumed), "errors_charged": errors,
            "method": "occurrences"}


# --------------------------------------------------------------------------- burn ladder
@dataclass
class Tier:
    tier: int
    long_s: int
    short_s: int
    factor: float
    action: str = "page"

    @property
    def label(self) -> str:
        return f"{_fmt(self.long_s)}/{_fmt(self.short_s)}"


def _fmt(seconds: int) -> str:
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds % n == 0:
            return f"{seconds // n}{unit}"
    return f"{seconds}s"


def build_ladder(cfg: list) -> list[Tier]:
    return [Tier(int(t["tier"]), range_seconds(t["long"]), range_seconds(t["short"]), float(t["factor"]),
                 t.get("action", "page")) for t in cfg]


@dataclass
class WindowBurn:
    seconds: int
    burn: Optional[float]
    coverage: float                 # fraction of the window covered by real data
    basis: str                      # measured | assume_clean | assume_sustained | no_data

    def as_dict(self) -> dict:
        return {"window": _fmt(self.seconds), "seconds": self.seconds, "burn": self.burn,
                "coverage": self.coverage, "basis": self.basis}


def window_burn_from_short(observed_burn: Optional[float], observed_s: int, window_s: int, policy: str) -> WindowBurn:
    """Burn over a window when only `observed_s` seconds of data exist (Part I fixtures)."""
    if observed_burn is None:
        return WindowBurn(window_s, None, 0.0, "no_data")
    if window_s <= observed_s:
        return WindowBurn(window_s, observed_burn, 1.0, "measured")
    cov = observed_s / window_s
    if policy == "assume_sustained":
        return WindowBurn(window_s, observed_burn, cov, "assume_sustained")
    return WindowBurn(window_s, observed_burn * cov, cov, "assume_clean")


def evaluate_ladder(tiers: list[Tier], burn_for: Callable[[int], WindowBurn]) -> list[dict]:
    out = []
    for t in tiers:
        lb, sb = burn_for(t.long_s), burn_for(t.short_s)
        long_ok = lb.burn is not None and lb.burn >= t.factor
        short_ok = sb.burn is not None and sb.burn >= t.factor
        out.append({"tier": t.tier, "windows": t.label, "threshold": t.factor, "action": t.action,
                    "long": lb.as_dict(), "short": sb.as_dict(), "long_burning": long_ok,
                    "short_burning": short_ok, "fires": long_ok and short_ok})
    return out


def project_page(tiers: list[Tier], observed_burn: Optional[float], observed_s: int, policy: str) -> Optional[dict]:
    """If the observed short-window burn is sustained from now on, when does the first tier fire?
    Only meaningful under assume_clean (under assume_sustained it already fires)."""
    if observed_burn is None or observed_burn <= 0:
        return None
    best = None
    for t in tiers:
        if observed_burn < t.factor:
            continue
        # long-window burn after m more seconds of sustained burn: b * (observed+m)/long
        need = t.factor * t.long_s / observed_burn - observed_s
        need = max(0.0, need)
        if best is None or need < best["seconds_from_now"]:
            best = {"tier": t.tier, "windows": t.label, "threshold": t.factor,
                    "seconds_from_now": math.ceil(need), "assumption": policy}
    return best


def single_window_burn(observed_burn: Optional[float], observed_s: int) -> dict:
    return {"window": _fmt(observed_s), "burn": observed_burn,
            "note": "single-window rate shown for comparison only; paging uses the two-window ladder"}


def recompute_budget_remaining(consumptions: list[float]) -> float:
    return max(0.0, 1 - sum(consumptions))


def td(seconds: int) -> timedelta:
    return timedelta(seconds=seconds)
