"""R8: SLO evaluation over 72 h of 1-minute cumulative counters.

Handles counter resets (a drop means the process restarted: the new value is the increase),
scrape gaps (None: no data, raised as a no-data condition, never read as zero), all four
ladder tiers on real windows, a latency SLI from histogram buckets, a per-merchant SLI, a
low-traffic guard, Occurrences vs Timeslices budgeting, onset detection, and export to
OpenSLO and Prometheus rules.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Optional

from .model import CounterSeries, iso
from .query import parse_selector
from .slo import Tier, WindowBurn, evaluate_ladder


def increases(series: CounterSeries) -> tuple[list, list]:
    """Per-step increase of a cumulative counter. Returns (values, resets)."""
    out, resets, last = [], [], None
    for i, v in enumerate(series.values):
        if v is None:                      # scrape gap: unknown, never zero
            out.append(None)
            continue
        if last is None:                   # first sample: no previous point to difference
            out.append(0.0 if i == 0 else None)
        elif v < last:                     # counter reset: the process restarted at zero
            resets.append({"series": series.id, "labels": series.labels, "index": i, "at": iso(series.time_at(i)),
                           "before": last, "after": v})
            out.append(float(v))
        else:                              # after a gap the increase spans the gap; ratios stay valid
            out.append(float(v - last))
        last = v
    return out, resets


def gaps(series: CounterSeries) -> list:
    out, start = [], None
    for i, v in enumerate(series.values + [0]):
        if v is None and start is None:
            start = i
        elif v is not None and start is not None:
            out.append({"from_index": start, "to_index": i - 1, "minutes": i - start,
                        "from": iso(series.time_at(start)), "to": iso(series.time_at(i - 1))})
            start = None
    return out


def select(counters: list, selector: str, exclude_labels: tuple = ()) -> list:
    sel = parse_selector(selector)
    return [c for c in counters if sel.matches(c.name, c.labels) and not any(l in c.labels for l in exclude_labels)]


def sum_increases(series_list: list) -> tuple[list, list]:
    if not series_list:
        return [], []
    n = len(series_list[0].values)
    total = [0.0] * n
    unknown = [False] * n
    resets = []
    for s in series_list:
        inc, r = increases(s)
        resets += r
        for i, v in enumerate(inc):
            if v is None:
                unknown[i] = True
            else:
                total[i] += v
    return [None if unknown[i] else total[i] for i in range(n)], resets


@dataclass
class MinuteSLI:
    good: list
    bad: list
    start: object
    step: int

    @property
    def n(self) -> int:
        return len(self.good)

    def window(self, end: int, minutes: int) -> tuple[float, float, float]:
        a = max(0, end - minutes)
        g = b = 0.0
        covered = 0
        for i in range(a, end):
            if self.good[i] is None or self.bad[i] is None:
                continue
            g += self.good[i]
            b += self.bad[i]
            covered += 1
        return g, b, covered / max(1, end - a)

    def burn(self, end: int, minutes: int, objective: float) -> WindowBurn:
        g, b, cov = self.window(end, minutes)
        tot = g + b
        if tot == 0:
            return WindowBurn(minutes * 60, None, cov, "no_data")
        return WindowBurn(minutes * 60, (b / tot) / (1 - objective), cov, "measured" if cov == 1 else "measured_with_gap")

    def rate_at(self, i: int) -> Optional[float]:
        if self.good[i] is None or self.bad[i] is None:
            return None
        t = self.good[i] + self.bad[i]
        return None if t == 0 else self.bad[i] / t


def availability_sli(counters: list, cfg: dict) -> tuple[MinuteSLI, list, list]:
    sub = tuple(cfg.get("subset_labels") or ())
    good_s = select(counters, cfg["good"], sub)
    bad_s = []
    for sel in cfg["bad"]:
        bad_s += select(counters, sel, sub)
    good, r1 = sum_increases(good_s)
    bad, r2 = sum_increases(bad_s)
    if not good:
        raise ValueError("no counter series match the configured good selector")
    if not bad:
        bad = [0.0] * len(good)
    ref = good_s[0]
    return MinuteSLI(good, bad, ref.start, ref.step_seconds), r1 + r2, [s.id for s in good_s + bad_s]


def latency_sli(counters: list, cfg: dict) -> Optional[MinuteSLI]:
    route, thr = cfg.get("route"), str(cfg.get("threshold_ms"))
    buckets = [c for c in counters if c.name.endswith("_bucket") and c.labels.get("route") == route]
    fast = [c for c in buckets if c.labels.get("le") == thr]
    total = [c for c in buckets if c.labels.get("le") == "+Inf"]
    if not fast or not total:
        return None
    f, _ = sum_increases(fast)
    t, _ = sum_increases(total)
    bad = [None if (a is None or b is None) else max(0.0, b - a) for a, b in zip(f, t)]
    return MinuteSLI(f, bad, fast[0].start, fast[0].step_seconds)


def onset(sli: MinuteSLI, end: int, lookback: int = 240, factor: float = 5.0, floor: float = 0.002,
          sustain: int = 3) -> Optional[int]:
    """First minute (index) of a sustained rise of the error rate above its baseline."""
    a = max(0, end - lookback)
    base = [r for r in (sli.rate_at(i) for i in range(max(0, a - 360), a)) if r is not None]
    baseline = median(base) if base else 0.0
    thr = max(baseline * factor, floor)
    run = 0
    for i in range(a, end):
        r = sli.rate_at(i)
        if r is not None and r > thr:
            run += 1
            if run >= sustain:
                return i - sustain + 1
        else:
            run = 0
    return None


def ladder_at(sli: MinuteSLI, end: int, tiers: list[Tier], objective: float) -> list[dict]:
    return evaluate_ladder(tiers, lambda s: sli.burn(end, s // 60, objective))


def first_fire(sli: MinuteSLI, tiers: list[Tier], objective: float, start: int, end: int) -> Optional[dict]:
    for i in range(start, end + 1):
        for row in ladder_at(sli, i, tiers, objective):
            if row["fires"]:
                return {"index": i, "at": iso(sli_time(sli, i)), "tier": row["tier"], "windows": row["windows"]}
    return None


def sli_time(sli: MinuteSLI, i: int):
    from datetime import timedelta
    return sli.start + timedelta(seconds=sli.step * i)


def occurrences_vs_timeslices(sli: MinuteSLI, objective: float, end: int, minutes: int) -> dict:
    g, b, cov = sli.window(end, minutes)
    tot = g + b
    occ = None if tot == 0 else 1 - b / tot
    good_slices = bad_slices = 0
    for i in range(max(0, end - minutes), end):
        r = sli.rate_at(i)
        if r is None:
            continue
        if 1 - r >= objective:
            good_slices += 1
        else:
            bad_slices += 1
    ts = None if good_slices + bad_slices == 0 else good_slices / (good_slices + bad_slices)
    return {"window_minutes": minutes, "occurrences": {"sli": occ, "good": g, "bad": b,
                                                       "budget_consumed": None if occ is None else (1 - occ) / (1 - objective)},
            "timeslices": {"sli": ts, "good_minutes": good_slices, "bad_minutes": bad_slices,
                           "budget_consumed": None if ts is None else (1 - ts) / (1 - objective)},
            "coverage": cov,
            "note": "Occurrences weights every request; Timeslices counts bad minutes, so a short sharp burn "
                    "costs less and a long trickle costs more"}


def merchant_slis(counters: list, cfg: dict, end: int, minutes: int, aggregate_rate: Optional[float]) -> list:
    metric = cfg.get("metric")
    by: dict = {}
    for c in counters:
        if c.name == metric and "merchant" in c.labels:
            by.setdefault(c.labels["merchant"], {})[c.labels.get("outcome")] = c
    out = []
    for merchant, parts in by.items():
        ok, _ = sum_increases([parts["success"]]) if "success" in parts else ([], [])
        er, _ = sum_increases([parts["error"]]) if "error" in parts else ([], [])
        a = max(0, end - minutes)
        g = sum(v for v in ok[a:end] if v) if ok else 0
        b = sum(v for v in er[a:end] if v) if er else 0
        tot = g + b
        rate = None if tot == 0 else b / tot
        guard = tot < cfg.get("min_events", 50)
        breach = rate is not None and (1 - rate) < cfg.get("objective", 0.99) and not guard
        out.append({"merchant": merchant, "window_minutes": minutes, "requests": tot, "errors": b, "error_rate": rate,
                    "low_traffic_guard": guard, "breach": breach,
                    "hidden_by_aggregate": breach and aggregate_rate is not None and aggregate_rate < (1 - cfg.get("objective", 0.99)),
                    "statement": (f"merchant {merchant}: {b:.0f}/{tot:.0f} failed ({(rate or 0):.0%}) "
                                  + ("inside a healthy aggregate" if breach and aggregate_rate is not None
                                     and aggregate_rate < (1 - cfg.get('objective', 0.99)) else ""))})
    return out


def low_traffic_routes(counters: list, end: int, minutes: int, min_events: int) -> list:
    routes: dict = {}
    for c in counters:
        r = c.labels.get("route")
        if c.name == "istio_requests_total" and r:
            routes.setdefault(r, []).append(c)
    out = []
    for route, series in routes.items():
        good = [s for s in series if str(s.labels.get("response_code", "")).startswith("2")]
        bad = [s for s in series if str(s.labels.get("response_code", "")).startswith("5")]
        g, _ = sum_increases(good)
        b, _ = sum_increases(bad)
        a = max(0, end - minutes)
        gs = sum(v for v in (g[a:end] if g else []) if v)
        bs = sum(v for v in (b[a:end] if b else []) if v)
        tot = gs + bs
        out.append({"route": route, "window_minutes": minutes, "requests": tot, "errors": bs,
                    "guarded": tot < min_events,
                    "statement": f"{route}: {bs:.0f} of {tot:.0f} requests failed; "
                                 + ("below the low-traffic guard, no page" if tot < min_events else "enough traffic to evaluate")})
    return out


def export_openslo(service: str, objective: float, window_days: int, good: str, bad: list, method: str) -> str:
    lines = ["apiVersion: openslo/v1", "kind: SLO", "metadata:", f"  name: {service}-availability",
             f"  displayName: {service} user-visible availability (edge)", "spec:", f"  service: {service}",
             "  indicator:", "    metadata:", f"      name: {service}-edge-success-ratio", "    spec:", "      ratioMetric:",
             "        counter: true", "        good:", "          metricSource:", "            type: Prometheus",
             "            spec:", f"              query: sum(rate({good}[1m]))", "        total:", "          metricSource:",
             "            type: Prometheus", "            spec:",
             f"              query: sum(rate({good}[1m])) + " + " + ".join(f"sum(rate({b}[1m]))" for b in bad),
             "  timeWindow:", f"    - duration: {window_days}d", "      isRolling: true",
             f"  budgetingMethod: {'Timeslices' if method == 'timeslices' else 'Occurrences'}",
             "  objectives:", f"    - displayName: {objective:.3%} of user requests succeed", f"      target: {objective}"]
    return "\n".join(lines) + "\n"


def export_prometheus_rules(service: str, objective: float, tiers: list[Tier], good: str, bad: list) -> str:
    allowed = round(1 - objective, 6)
    bad_expr = " + ".join(f"sum(rate({b}[@W@]))" for b in bad)
    lines = ["groups:", f"  - name: {service}-slo-burn", "    rules:"]
    windows = sorted({t.long_s for t in tiers} | {t.short_s for t in tiers})
    for w in windows:
        win = _w(w)
        b = bad_expr.replace("@W@", win)
        lines += [f"      - record: slo:error_ratio:rate{win}",
                  f"        labels: {{service: {service}}}",
                  f"        expr: ({b}) / (sum(rate({good}[{win}])) + {b})"]
    for t in tiers:
        lines += [f"      - alert: SLOBurnTier{t.tier}",
                  f"        expr: slo:error_ratio:rate{_w(t.long_s)}{{service=\"{service}\"}} > {t.factor} * {allowed}"
                  f" and slo:error_ratio:rate{_w(t.short_s)}{{service=\"{service}\"}} > {t.factor} * {allowed}",
                  "        labels: {severity: page}",
                  f"        annotations: {{summary: \"{service} burning {t.factor}x over {_w(t.long_s)} and {_w(t.short_s)}\"}}"]
    lines += ["      - alert: SLONoData", f"        expr: absent_over_time({good}[2m])", "        for: 1m",
              "        labels: {severity: ticket}"]
    return "\n".join(lines) + "\n"


def _w(seconds: int) -> str:
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds % n == 0:
            return f"{seconds // n}{unit}"
    return f"{seconds}s"
