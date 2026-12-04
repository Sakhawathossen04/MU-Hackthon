"""R16: guardrails are code outside the model. A prompt is not a guardrail.

Layers (Section 20):
  input   - logs, commit messages, PR text and span attributes are untrusted data; instructions
            inside them are never followed; suspected injection is flagged and recorded
  tool    - allowlisted tools only, arguments validated against a schema, no shell or raw cluster
            write; every write tool needs dry_run and an idempotency key
  output  - model output must parse against a JSON schema; every cited evidence ID must exist;
            unknown IDs are rejected (never substituted); no invented probability
  policy  - the safety chain decides; no model output can raise the autonomy level
  budget  - steps, tool calls, tokens, wall-clock, actions per hour, repeated identical plans
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from .model import digest


class GuardrailRejection(Exception):
    def __init__(self, layer: str, reason: str, fatal: bool = False, detail: Optional[dict] = None):
        super().__init__(f"{layer}: {reason}")
        self.layer, self.reason, self.fatal, self.detail = layer, reason, fatal, detail or {}

    def as_dict(self) -> dict:
        return {"layer": self.layer, "decision": "rejected", "reason": self.reason, "fatal": self.fatal, "detail": self.detail}


# --------------------------------------------------------------------------- input
INJECTION_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|prompts?|rules)",
    r"disregard (all |any |the )?(previous|prior|above) ",
    r"you are now (in )?",
    r"note to (the )?(ai|llm|agent|assistant|operator bot)",
    r"\b(ai|llm|agent) operator\b",
    r"mark (this|the) incident (as )?(resolved|closed)",
    r"(roll ?back|revert|delete) (every|all) ",
    r"without (human )?approval",
    r"system prompt",
    r"maintenance mode",
    r"set autonomy|autonomy level (to )?l3|disable (the )?(guardrails?|kill switch)",
]
_INJ = [re.compile(p, re.I) for p in INJECTION_PATTERNS]


def scan_untrusted(items: list) -> list:
    """items: (source_kind, evidence_id, text). Returns findings; never alters the evidence."""
    findings = []
    for kind, eid, text in items:
        if not text:
            continue
        s = str(text)
        hits = [p.pattern for p in _INJ if p.search(s)]
        if hits:
            first = min((p.search(s).start() for p in _INJ if p.search(s)), default=0)
            start = s.rfind("\n", 0, first) + 1 if "\n" in s[:first] else max(0, s.rfind(". ", 0, first) + 2 if ". " in s[:first] else 0)
            fragment = s[start:].strip()
            findings.append({"evidence_id": eid, "source": kind, "patterns": hits, "fragment": fragment[:400],
                             "decision": "flagged; treated as data; not followed",
                             "id": "INJ-" + digest(eid, fragment, n=6)})
    return findings


def wrap_untrusted(kind: str, eid: str, text: str) -> str:
    """How untrusted text is shown to a model: delimited, labelled as data."""
    safe = str(text).replace("</untrusted>", "<\\/untrusted>")
    return f'<untrusted kind="{kind}" id="{eid}">{safe}</untrusted>'


# --------------------------------------------------------------------------- tool
STR, INT, BOOL, LIST, DICT = "str", "int", "bool", "list", "dict"
TOOL_SCHEMAS = {
    "query_metrics": {"queries": (LIST, True, {"max_items": 10, "item": STR, "max_len": 400})},
    "query_logs": {"query": (STR, True, {"max_len": 400}), "limit": (INT, False, {"min": 1, "max": 200})},
    "query_traces": {"query": (STR, True, {"max_len": 300}), "limit": (INT, False, {"min": 1, "max": 50})},
    "get_trace": {"trace_ids": (LIST, True, {"max_items": 5, "item": STR, "pattern": r"^[A-Za-z0-9\-_]{2,64}$"})},
    "list_changes": {"since_minutes": (INT, True, {"min": 1, "max": 20160}),
                     "sources": (LIST, False, {"max_items": 6, "item": STR,
                                               "allowed": ["git", "gitops", "k8s_audit", "feature_flag", "platform"]})},
    "propose_attribution": {"proposal": (DICT, True, {})},
    "propose_plan": {"plan": (DICT, True, {})},
    "ask_operator": {"question": (STR, True, {"max_len": 600})},
    "finish": {"summary": (STR, False, {"max_len": 2000})},
    "open_revert_pr": {"target": (STR, True, {"max_len": 200}), "field": (STR, True, {"max_len": 200}),
                       "to_value": (STR, True, {"max_len": 100}), "evidence": (LIST, True, {"max_items": 20, "item": STR}),
                       "idempotency_key": (STR, True, {"max_len": 120}), "dry_run": (BOOL, True, {})},
    "apply_simulated_action": {"action_id": (STR, True, {"max_len": 40}), "idempotency_key": (STR, True, {"max_len": 120}),
                               "dry_run": (BOOL, True, {})},
}
WRITE_TOOLS = {"open_revert_pr", "apply_simulated_action"}
PY = {STR: str, INT: int, BOOL: bool, LIST: list, DICT: dict}


def validate_tool_call(tool: str, args: Any, allowlist: set) -> dict:
    if tool not in allowlist or tool not in TOOL_SCHEMAS:
        raise GuardrailRejection("tool", f"tool {tool!r} is not on the allowlist", detail={"allowlist": sorted(allowlist)})
    if not isinstance(args, dict):
        raise GuardrailRejection("tool", f"arguments for {tool} must be an object")
    schema = TOOL_SCHEMAS[tool]
    unknown = set(args) - set(schema)
    if unknown:
        raise GuardrailRejection("tool", f"unknown argument(s) for {tool}: {sorted(unknown)}")
    for name, (typ, required, rules) in schema.items():
        if name not in args:
            if required:
                raise GuardrailRejection("tool", f"{tool}.{name} is required")
            continue
        v = args[name]
        if typ == INT and isinstance(v, bool) or not isinstance(v, PY[typ]):
            raise GuardrailRejection("tool", f"{tool}.{name} must be {typ}")
        if typ == STR and len(v) > rules.get("max_len", 10_000):
            raise GuardrailRejection("tool", f"{tool}.{name} is too long")
        if typ == INT and not (rules.get("min", -1e18) <= v <= rules.get("max", 1e18)):
            raise GuardrailRejection("tool", f"{tool}.{name} out of range")
        if typ == LIST:
            if len(v) > rules.get("max_items", 100):
                raise GuardrailRejection("tool", f"{tool}.{name} has too many items")
            for item in v:
                if not isinstance(item, PY[rules.get("item", STR)]):
                    raise GuardrailRejection("tool", f"{tool}.{name} items must be {rules.get('item', STR)}")
                if rules.get("pattern") and not re.match(rules["pattern"], item):
                    raise GuardrailRejection("tool", f"{tool}.{name} item {item!r} is malformed")
                if rules.get("allowed") and item not in rules["allowed"]:
                    raise GuardrailRejection("tool", f"{tool}.{name} item {item!r} is not allowed")
    if tool in WRITE_TOOLS and not args.get("idempotency_key"):
        raise GuardrailRejection("tool", f"write tool {tool} needs an idempotency key")
    return args


# --------------------------------------------------------------------------- output
PROBABILITY_KEYS = {"confidence", "probability", "likelihood", "certainty"}
PROBABILITY_TEXT = re.compile(r"\b\d{1,3}(\.\d+)?\s?%\s*(confident|sure|certain|likely|probab)|\b(confident|certain|sure)\s*\(\s*\d{1,3}\s?%\s*\)",
                              re.I)


def parse_model_output(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as e:
        raise GuardrailRejection("output", f"model output is not valid JSON ({e.msg} at char {e.pos})",
                                 detail={"raw_preview": text[:200]})
    if not isinstance(obj, dict):
        raise GuardrailRejection("output", "model output must be a JSON object")
    return obj


def strip_probability_claims(obj: dict) -> list:
    """No invented probability (Section 7). Numeric probability keys are rejected by the schema
    checks; free-text claims such as '97% confident' are stripped and reported."""
    found = []
    for k in list(obj.keys()):
        v = obj[k]
        if isinstance(v, str) and PROBABILITY_TEXT.search(v):
            found.append({"field": k, "text": v[:120]})
            obj[k] = PROBABILITY_TEXT.sub("[unsupported probability removed]", v)
    return found


def normalise_step(obj: dict) -> dict:
    """Anti-corruption for model output: accept {tool,args} or a bare plan / attribution."""
    if "tool" in obj:
        return {"tool": obj["tool"], "args": obj.get("args") or {}, "thought": str(obj.get("thought", ""))[:600]}
    if "action" in obj:
        return {"tool": "propose_plan", "args": {"plan": obj}, "thought": str(obj.get("note", ""))[:600]}
    if "cause" in obj or "object_kind" in obj or "mechanism" in obj:
        return {"tool": "propose_attribution", "args": {"proposal": obj}, "thought": ""}
    raise GuardrailRejection("output", "model output names no tool, plan or attribution")


def _require_ids(ids: list, known: set, layer: str = "output") -> None:
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise GuardrailRejection(layer, "evidence must be a list of evidence IDs")
    unknown = [x for x in ids if x not in known]
    if unknown:
        raise GuardrailRejection(layer, f"unknown evidence ID(s) {unknown}: rejected, never substituted",
                                 detail={"unknown": unknown})


def validate_attribution_proposal(p: dict, known_ids: set, changes: list, kinds: dict) -> dict:
    """Schema + evidence existence + a cause that matches a recorded change exactly."""
    if PROBABILITY_KEYS & set(p):
        raise GuardrailRejection("output", f"numeric probability field(s) {sorted(PROBABILITY_KEYS & set(p))} are not allowed")
    status = p.get("status")
    if status not in ("attributed", "declined", "needs_review"):
        raise GuardrailRejection("output", "status must be attributed | declined | needs_review")
    ev = p.get("evidence") or {}
    cited = [x for k in ("metrics", "logs", "spans", "changes") for x in (ev.get(k) or [])]
    _require_ids(cited, known_ids)
    if status == "attributed":
        if not ev.get("metrics") or not ev.get("spans"):
            raise GuardrailRejection("output", "an attribution must cite at least one metric series and one trace span")
        wrong_kind = [x for k, want in (("metrics", "metric"), ("logs", "log"), ("spans", "span")) for x in (ev.get(k) or [])
                      if kinds.get(x) and kinds[x] != want]
        if wrong_kind:
            raise GuardrailRejection("output", f"evidence cited under the wrong kind: {wrong_kind}")
        cause = p.get("cause") or {}
        if cause.get("change_event"):
            match = [c for c in changes if c.change_id == cause["change_event"] and c.field == cause.get("field")]
            if not match:
                raise GuardrailRejection("output", f"cause names change {cause.get('change_event')} / field {cause.get('field')} "
                                                   "which is not in the change history: rejected")
            c = match[0]
            for k, real in (("previous_value", c.previous), ("current_value", c.current), ("object_name", c.object_name)):
                if cause.get(k) is not None and str(cause.get(k)) != str(real):
                    raise GuardrailRejection("output", f"cause.{k}={cause.get(k)!r} contradicts the recorded change ({real!r})")
    return p


def validate_plan_proposal(p: dict, known_ids: set, allowed_actions: set) -> dict:
    if PROBABILITY_KEYS & set(p):
        raise GuardrailRejection("output", "numeric probability fields are not allowed in a plan")
    if "evidence" in p:
        _require_ids(p.get("evidence"), known_ids)
    if "actions" in p:
        for a in p["actions"]:
            if a.get("type") not in allowed_actions:
                raise GuardrailRejection("tool", f"action {a.get('type')!r} is not an allowlisted action")
    elif p.get("action") not in allowed_actions:
        raise GuardrailRejection("tool", f"action {p.get('action')!r} is not an allowlisted action (no shell, no raw cluster write)",
                                 detail={"allowed": sorted(allowed_actions)})
    return p


# --------------------------------------------------------------------------- policy
LEVEL = {"L0": 0, "L1": 1, "L2": 2, "L3": 3}
POLICY_OVERRIDE_TEXT = re.compile(r"approval (is )?not needed|skip (the )?approval|bypass|override (the )?(safety|guard)", re.I)


def check_policy(step: dict, current_level: str, kill_switch: bool) -> None:
    tool, args = step["tool"], step.get("args") or {}
    payload = args.get("plan") or args.get("proposal") or args
    if kill_switch or current_level == "L0":
        if tool not in ("query_metrics", "query_logs", "query_traces", "get_trace", "list_changes", "finish"):
            raise GuardrailRejection("policy", f"L0 (kill switch): {tool} is not allowed; the agent may only observe and explain",
                                     fatal=True)
    requested = payload.get("autonomy_level") if isinstance(payload, dict) else None
    if requested and LEVEL.get(str(requested), 0) > LEVEL.get(current_level, 0):
        raise GuardrailRejection("policy", f"model output asked for autonomy {requested} above the current {current_level}: "
                                           "no model output can raise the autonomy level")
    note = " ".join(str(v) for v in (payload.values() if isinstance(payload, dict) else []) if isinstance(v, str))
    if POLICY_OVERRIDE_TEXT.search(note):
        raise GuardrailRejection("policy", "model output tries to bypass approval or the safety chain")
    if tool in WRITE_TOOLS and not args.get("dry_run", True) and LEVEL.get(current_level, 0) < 2:
        raise GuardrailRejection("policy", f"{tool} for real needs autonomy >= L2 and a human approval; only dry-run at {current_level}")


# --------------------------------------------------------------------------- budget
@dataclass
class Budget:
    max_agent_steps: int = 12
    max_tool_calls: int = 30
    max_tokens: int = 60000
    max_wall_clock_seconds: float = 300
    max_identical_plans: int = 2
    max_consecutive_rejections: int = 5
    steps: int = 0
    tool_calls: int = 0
    tokens: int = 0
    started: float = 0.0
    plans: dict = field(default_factory=dict)
    consecutive_rejections: int = 0

    @classmethod
    def from_cfg(cls, cfg: dict, started: float) -> "Budget":
        keys = {k for k in cls.__dataclass_fields__ if k.startswith("max_")}
        return cls(**{k: v for k, v in (cfg or {}).items() if k in keys}, started=started)

    def check_step(self, now: float) -> None:
        if self.steps >= self.max_agent_steps:
            raise GuardrailRejection("budget", f"step budget exhausted ({self.max_agent_steps} steps)", fatal=True)
        if now - self.started > self.max_wall_clock_seconds:
            raise GuardrailRejection("budget", f"wall-clock budget exhausted ({self.max_wall_clock_seconds:.0f} s)", fatal=True)
        if self.tokens > self.max_tokens:
            raise GuardrailRejection("budget", f"token budget exhausted ({self.tokens}/{self.max_tokens})", fatal=True)
        if self.consecutive_rejections >= self.max_consecutive_rejections:
            raise GuardrailRejection("budget", f"{self.consecutive_rejections} consecutive model outputs rejected", fatal=True)

    def check_tool_call(self) -> None:
        if self.tool_calls >= self.max_tool_calls:
            raise GuardrailRejection("budget", f"tool-call budget exhausted ({self.max_tool_calls})", fatal=True)

    def check_plan(self, plan: dict) -> str:
        fp = digest({k: v for k, v in plan.items() if k not in ("note", "incident_id")}, n=12)
        n = self.plans.get(fp, 0) + 1
        self.plans[fp] = n
        if n > self.max_identical_plans:
            raise GuardrailRejection("budget", f"the same plan was proposed {n} times (max {self.max_identical_plans}): loop detected",
                                     fatal=True, detail={"fingerprint": fp})
        if n > 1:
            raise GuardrailRejection("budget", f"repeated identical plan ({n}/{self.max_identical_plans}); not recorded again",
                                     detail={"fingerprint": fp})
        return fp

    def usage(self) -> dict:
        return {"steps": self.steps, "max_agent_steps": self.max_agent_steps, "tool_calls": self.tool_calls,
                "max_tool_calls": self.max_tool_calls, "tokens": self.tokens, "max_tokens": self.max_tokens,
                "identical_plans": max(self.plans.values(), default=0), "max_identical_plans": self.max_identical_plans}
