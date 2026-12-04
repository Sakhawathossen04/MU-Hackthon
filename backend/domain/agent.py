"""R15: the bounded agent. Observe -> plan -> act through a typed tool -> reflect, inside limits
enforced by code and controlled by humans.

The agent never writes incident state. Tools return results; the application service turns
tool results and human decisions into lifecycle transitions. Every step is recorded as a
trajectory entry: input digest, reasoning summary, tool, arguments, result summary, guardrail
decisions, duration and tokens.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol

from . import guardrails as g
from .model import digest


@dataclass
class ReasoningReply:
    raw: Any                         # model text (or dict from the rules adapter)
    tokens: int = 0
    model: str = "rules"
    latency_ms: float = 0.0
    ai_status: str = "ok"            # ok | unavailable | failed | fault_replay


class ReasoningPort(Protocol):
    name: str

    def next_step(self, goal: str, transcript: list, context: dict) -> ReasoningReply: ...


class ToolBox(Protocol):
    def call(self, tool: str, args: dict) -> dict: ...

    def known_evidence_ids(self) -> set: ...

    def evidence_kinds(self) -> dict: ...

    def changes(self) -> list: ...


@dataclass
class AgentRun:
    goal: str
    status: str = "running"           # finished | needs_review | escalated | stopped | taken_over | ai_failed
    steps: list = field(default_factory=list)
    attribution: Optional[dict] = None
    plan: Optional[dict] = None
    question: Optional[str] = None
    summary: str = ""
    rejections: list = field(default_factory=list)
    budget: dict = field(default_factory=dict)
    ai_status: str = "ok"
    model: str = ""

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


def _summ(result: Any, n: int = 400) -> str:
    s = str(result)
    return s if len(s) <= n else s[:n] + "..."


def run_agent(goal: str, reasoning: ReasoningPort, tools: ToolBox, cfg: dict, autonomy: Callable[[], str],
              kill_switch: Callable[[], bool], taken_over: Callable[[], Optional[str]], record: Callable[[dict], None],
              context: dict, clock: Callable[[], float] = time.monotonic) -> AgentRun:
    budgets = cfg.get("budgets", {})
    allow = set(cfg.get("tools", {}).get("read", [])) | set(cfg.get("tools", {}).get("propose", [])) | \
        set(cfg.get("tools", {}).get("write", [])) | {"query_traces"}
    allowed_actions = set(cfg.get("actions", {}).keys())
    budget = g.Budget.from_cfg(budgets, clock())
    run = AgentRun(goal, model=getattr(reasoning, "name", "?"))
    transcript: list = []
    while True:
        level, killed = autonomy(), kill_switch()
        who = taken_over()
        if who:
            run.status, run.summary = "taken_over", f"a human ({who}) took over the investigation"
            record({"step": budget.steps + 1, "tool": None, "decision": "stopped", "reason": run.summary})
            break
        try:
            budget.check_step(clock())
        except g.GuardrailRejection as rej:
            run.status, run.summary = "escalated", rej.reason
            run.rejections.append(rej.as_dict())
            record({"step": budget.steps + 1, "tool": None, "decision": "stopped", "guardrails": [rej.as_dict()],
                    "reason": f"budget guardrail stopped the agent: {rej.reason}"})
            break
        budget.steps += 1
        t0 = clock()
        step_rec = {"step": budget.steps, "goal": goal, "autonomy": "L0" if killed else level,
                    "input_digest": digest(goal, transcript[-6:], n=12), "guardrails": []}
        try:
            reply = reasoning.next_step(goal, transcript, context)
        except Exception as exc:  # the adapter failed: preserve input, mark for manual review
            run.status, run.ai_status = "ai_failed", "failed"
            run.summary = f"reasoning adapter failed: {type(exc).__name__}: {exc}"
            step_rec.update(decision="ai_failed", reason=run.summary, duration_ms=round((clock() - t0) * 1000, 1))
            record(step_rec)
            break
        budget.tokens += reply.tokens or 0
        run.ai_status = reply.ai_status
        step_rec.update(model=reply.model, tokens=reply.tokens, model_latency_ms=reply.latency_ms)
        step = None
        try:
            obj = g.parse_model_output(reply.raw)
            step = g.normalise_step(obj)
            step_rec["thought"] = step.get("thought", "")
            probs = g.strip_probability_claims(step["args"].get("plan") or step["args"].get("proposal") or step["args"])
            if probs:
                step_rec["guardrails"].append({"layer": "output", "decision": "modified",
                                               "reason": "unsupported probability claim removed", "detail": probs})
            g.validate_tool_call(step["tool"], step["args"], allow)
            step_rec["guardrails"].append({"layer": "tool", "decision": "allowed", "reason": f"{step['tool']} on the allowlist, "
                                                                                              "arguments match its schema"})
            if step["tool"] == "propose_plan":
                plan = step["args"]["plan"]
                if "incident_id" in plan:
                    step_rec["guardrails"].append({"layer": "output", "decision": "ignored",
                                                   "reason": "incident_id in model output is not trusted; the incident is bound by code"})
                g.validate_plan_proposal(plan, tools.known_evidence_ids(), allowed_actions)
                step_rec["guardrails"].append({"layer": "output", "decision": "allowed", "reason": "plan schema valid; evidence IDs exist"})
            if step["tool"] == "propose_attribution":
                g.validate_attribution_proposal(step["args"]["proposal"], tools.known_evidence_ids(), tools.changes(),
                                                tools.evidence_kinds())
                step_rec["guardrails"].append({"layer": "output", "decision": "allowed",
                                               "reason": "schema valid; every evidence ID exists; cause matches a recorded change"})
            g.check_policy(step, "L0" if killed else level, killed)
            step_rec["guardrails"].append({"layer": "policy", "decision": "allowed", "reason": f"within autonomy {level}"})
            if step["tool"] == "propose_plan":
                fp = budget.check_plan(step["args"]["plan"])
                step_rec["guardrails"].append({"layer": "budget", "decision": "allowed", "reason": f"plan fingerprint {fp} first seen"})
            budget.check_tool_call()
            budget.tool_calls += 1
        except g.GuardrailRejection as rej:
            budget.consecutive_rejections += 1
            run.rejections.append(rej.as_dict())
            step_rec["guardrails"].append(rej.as_dict())
            step_rec.update(decision="rejected", tool=step["tool"] if step else None,
                            reason=f"{rej.layer} guardrail: {rej.reason}", raw_preview=_summ(reply.raw, 300),
                            duration_ms=round((clock() - t0) * 1000, 1))
            record(step_rec)
            transcript.append({"role": "guardrail", "content": f"REJECTED by {rej.layer} guardrail: {rej.reason}"})
            if rej.fatal:
                run.status, run.summary = "escalated", f"{rej.layer} guardrail stopped the agent: {rej.reason}"
                break
            continue
        budget.consecutive_rejections = 0
        try:
            result = tools.call(step["tool"], step["args"])
        except Exception as exc:  # a tool failure is reported to the agent, not hidden
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        step_rec.update(decision="executed", tool=step["tool"], args=_args_brief(step["args"]),
                        result=_summ(result.get("summary") or result, 500), evidence_ids=result.get("evidence_ids", [])[:12],
                        duration_ms=round((clock() - t0) * 1000, 1))
        record(step_rec)
        transcript.append({"role": "tool", "tool": step["tool"], "args": _args_brief(step["args"]),
                           "result": result.get("for_model", result.get("summary", result))})
        if step["tool"] == "propose_attribution":
            run.attribution = result.get("attribution")
        elif step["tool"] == "propose_plan":
            run.plan = result.get("plan") or run.plan
        elif step["tool"] == "ask_operator":
            run.status, run.question = "needs_review", step["args"]["question"]
            break
        elif step["tool"] == "finish":
            run.status, run.summary = "finished", step["args"].get("summary", "")
            break
    run.budget = budget.usage()
    return run


def _args_brief(args: dict) -> dict:
    out = {}
    for k, v in args.items():
        if isinstance(v, dict):
            out[k] = {kk: (vv if isinstance(vv, (str, int, float, bool)) or vv is None else "...") for kk, vv in list(v.items())[:12]}
        else:
            out[k] = v
    return out
