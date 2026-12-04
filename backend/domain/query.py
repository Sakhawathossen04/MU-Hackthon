"""Query language subsets used for evidence retrieval (R9).

The same query strings are sent unchanged to Prometheus / Loki / Tempo by the live adapters,
and evaluated in-process by the fixture adapters. Only the subset the platform itself emits
is supported; anything else is rejected rather than guessed.

PromQL:  sum(increase(name{l="v",l2=~"a|b",l3!="x"}[30m]))
         sum by (label) (increase(name{...}[30m]))
         max(max_over_time(name{...}[30m]))     name{...}
LogQL:   {service="payments-api"} |= "overflow" |~ "reset|timeout"
TraceQL: { status = error && resource.service.name = "payments-api" && span.response_flags = "UO" }
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

_SEL = re.compile(r'^\s*([a-zA-Z_:][a-zA-Z0-9_:]*)?\s*(\{(.*)\})?\s*$', re.S)
_MATCHER = re.compile(r'\s*([a-zA-Z_][a-zA-Z0-9_.]*)\s*(=~|!~|!=|=)\s*"((?:[^"\\]|\\.)*)"\s*,?')


class QueryError(ValueError):
    pass


@dataclass(frozen=True)
class Matcher:
    label: str
    op: str
    value: str

    def matches(self, labels: dict) -> bool:
        actual = labels.get(self.label)
        actual_s = "" if actual is None else str(actual)
        if self.op == "=":
            return actual_s == self.value
        if self.op == "!=":
            return actual_s != self.value
        if self.op == "=~":
            return re.fullmatch(self.value, actual_s) is not None
        if self.op == "!~":
            return re.fullmatch(self.value, actual_s) is None
        raise QueryError(f"unknown operator {self.op}")

    def render(self) -> str:
        return f'{self.label}{self.op}"{self.value}"'


@dataclass(frozen=True)
class Selector:
    name: Optional[str]
    matchers: tuple = ()

    def matches(self, name: Optional[str], labels: dict) -> bool:
        if self.name and name != self.name:
            return False
        return all(m.matches(labels) for m in self.matchers)

    def render(self) -> str:
        inner = ",".join(m.render() for m in self.matchers)
        return f"{self.name or ''}{{{inner}}}" if inner or not self.name else self.name


def parse_matchers(body: str) -> tuple:
    out, pos = [], 0
    body = body.strip()
    while pos < len(body):
        m = _MATCHER.match(body, pos)
        if not m:
            raise QueryError(f"cannot parse label matcher near: {body[pos:pos + 30]!r}")
        out.append(Matcher(m.group(1), m.group(2), m.group(3).replace('\\"', '"')))
        pos = m.end()
    return tuple(out)


def parse_selector(text: str) -> Selector:
    m = _SEL.match(text or "")
    if not m or not (m.group(1) or m.group(2)):
        raise QueryError(f"not a selector: {text!r}")
    return Selector(m.group(1), parse_matchers(m.group(3) or ""))


_RANGE = re.compile(r"^(\d+)([smhd])$")
UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def range_seconds(text: str) -> int:
    m = _RANGE.match(text.strip())
    if not m:
        raise QueryError(f"bad range {text!r}")
    return int(m.group(1)) * UNIT[m.group(2)]


@dataclass(frozen=True)
class PromQuery:
    agg: Optional[str]            # sum | max | min | None
    by: tuple
    func: Optional[str]           # increase | rate | max_over_time | avg_over_time | None
    selector: Selector
    range_s: Optional[int]
    text: str


_PROM = re.compile(
    r'^\s*(?:(sum|max|min)\s*(?:by\s*\(([^)]*)\)\s*)?\(\s*)?'
    r'(?:(increase|rate|max_over_time|avg_over_time)\s*\(\s*)?'
    r'([a-zA-Z_:][a-zA-Z0-9_:]*(?:\{[^}]*\})?)'
    r'\s*(?:\[\s*(\d+[smhd])\s*\])?'
    r'\s*\)?\s*\)?\s*$')


def parse_promql(text: str) -> PromQuery:
    m = _PROM.match(text or "")
    if not m:
        raise QueryError(f"unsupported PromQL (platform subset only): {text!r}")
    agg, by, func, sel, rng = m.groups()
    if func and not rng:
        raise QueryError(f"{func}() needs a range: {text!r}")
    return PromQuery(agg, tuple(x.strip() for x in by.split(",")) if by else (), func,
                     parse_selector(sel), range_seconds(rng) if rng else None, text.strip())


@dataclass(frozen=True)
class LogQuery:
    selector: Selector
    contains: tuple = ()
    regexes: tuple = ()
    text: str = ""


_LOGQL = re.compile(r'^\s*\{([^}]*)\}((?:\s*\|[=~]\s*"(?:[^"\\]|\\.)*")*)\s*$')
_LOGFILTER = re.compile(r'\|([=~])\s*"((?:[^"\\]|\\.)*)"')


def parse_logql(text: str) -> LogQuery:
    m = _LOGQL.match(text or "")
    if not m:
        raise QueryError(f"unsupported LogQL (platform subset only): {text!r}")
    sel = Selector(None, parse_matchers(m.group(1)))
    contains, regexes = [], []
    for op, val in _LOGFILTER.findall(m.group(2) or ""):
        (contains if op == "=" else regexes).append(val.replace('\\"', '"'))
    return LogQuery(sel, tuple(contains), tuple(regexes), text.strip())


@dataclass(frozen=True)
class TraceQuery:
    conditions: tuple = field(default_factory=tuple)   # (key, op, value)
    text: str = ""


_TQ_COND = re.compile(r'\s*([a-zA-Z_.]+)\s*(=|!=)\s*("([^"]*)"|[a-zA-Z0-9_]+)\s*')


def parse_traceql(text: str) -> TraceQuery:
    t = (text or "").strip()
    if not (t.startswith("{") and t.endswith("}")):
        raise QueryError(f"unsupported TraceQL (platform subset only): {text!r}")
    body = t[1:-1].strip()
    conds = []
    if body:
        for part in body.split("&&"):
            m = _TQ_COND.fullmatch(part)
            if not m:
                raise QueryError(f"cannot parse TraceQL condition {part!r}")
            val = m.group(4) if m.group(4) is not None else m.group(3)
            conds.append((m.group(1), m.group(2), val))
    return TraceQuery(tuple(conds), t)
