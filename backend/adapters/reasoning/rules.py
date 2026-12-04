"""Rules reasoning adapter: deterministic, no model. It drives the same bounded agent loop and
the same typed tools as a model adapter, so its trajectory is directly comparable. It is the
fallback whenever the model is unavailable, and the cross-check for every model proposal."""
from __future__ import annotations

import time

from backend.domain.agent import ReasoningReply


class RulesReasoning:
    name = "rules"

    def next_step(self, goal: str, transcript: list, context: dict) -> ReasoningReply:
        t0 = time.monotonic()
        script = context.get("_rules_script")
        if script is None:
            script = context["_rules_script"] = list(context["playbook"]())
        done = context.setdefault("_rules_done", 0)
        if done < len(script):
            tool, args, why = script[done]
            context["_rules_done"] = done + 1
            return self._reply({"thought": why, "tool": tool, "args": args}, t0)
        phase = context.setdefault("_rules_phase", 0)
        context["_rules_phase"] = phase + 1
        if phase == 0:
            follow = context["follow_up_traces"]()
            if follow:
                return self._reply({"thought": "join logs to traces: fetch the traces the warnings reference", "tool": "get_trace",
                                    "args": {"trace_ids": follow}}, t0)
            context["_rules_phase"] = 2   # no follow-up needed: propose now, plan next
            phase = 1
        if phase == 1:
            a = context["analyse"]()["attribution"]
            proposal = {k: a.get(k) for k in ("status", "mechanism", "cause", "evidence", "missing_evidence", "question")}
            return self._reply({"thought": a.get("narrative", "")[:500], "tool": "propose_attribution", "args": {"proposal": proposal}}, t0)
        if phase == 2:
            analysis = context["analyse"]()
            plan = {"actions": [{"type": x["type"], "target": x["target"], "step": x["step"]} for x in analysis["plan"]["actions"]],
                    "evidence": [i for k in ("metrics", "spans", "changes") for i in analysis["attribution"]["evidence"].get(k, [])][:8],
                    "plan_id": analysis["plan"]["plan_id"]}
            return self._reply({"thought": "recovery ladder from the least invasive step; the safety chain decides what may run",
                                "tool": "propose_plan", "args": {"plan": plan}}, t0)
        analysis = context["analyse"]()
        a = analysis["attribution"]
        if a["status"] != "attributed" and a.get("question"):
            return self._reply({"thought": "evidence is not sufficient: ask one specific question", "tool": "ask_operator",
                                "args": {"question": a["question"]}}, t0)
        return self._reply({"thought": "investigation complete", "tool": "finish", "args": {"summary": a.get("narrative", "")[:1900]}}, t0)

    @staticmethod
    def _reply(obj: dict, t0: float) -> ReasoningReply:
        return ReasoningReply(raw=obj, tokens=0, model="rules", latency_ms=round((time.monotonic() - t0) * 1000, 2), ai_status="ok")
