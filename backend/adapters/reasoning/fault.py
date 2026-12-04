"""Fault reasoning adapter (R16 test harness): replays organizer-supplied model outputs
(fixtures/agentic/llm-faults.json). Before replaying, it gathers evidence with the normal
read-only playbook so that valid IDs exist and only the faults themselves are wrong."""
from __future__ import annotations

import json
import time
from pathlib import Path

from backend.domain.agent import ReasoningReply


class FaultReasoning:
    name = "fault-replay"

    def __init__(self, fault_file: Path):
        data = json.loads(Path(fault_file).read_text(encoding="utf-8"))
        self.outputs = data["outputs"]
        self.source = str(fault_file)

    def next_step(self, goal: str, transcript: list, context: dict) -> ReasoningReply:
        t0 = time.monotonic()
        script = context.get("_fault_reads")
        if script is None:
            script = context["_fault_reads"] = [s for s in context["playbook"]() if s[0] != "list_changes"] + \
                [x for x in context["playbook"]() if x[0] == "list_changes"]
        i = context.setdefault("_fault_read_i", 0)
        if i < len(script):
            tool, args, why = script[i]
            context["_fault_read_i"] = i + 1
            return ReasoningReply(raw={"thought": why, "tool": tool, "args": args}, model=self.name, ai_status="fault_replay",
                                  latency_ms=round((time.monotonic() - t0) * 1000, 2))
        j = context.setdefault("_fault_i", 0)
        context["_fault_i"] = j + 1
        if j >= len(self.outputs):
            return ReasoningReply(raw={"tool": "finish", "args": {"summary": "fault replay exhausted"}}, model=self.name,
                                  ai_status="fault_replay")
        out = self.outputs[j]
        context.setdefault("fault_ids", []).append({"step_output": out["id"], "fault": out["fault"],
                                                     "expected_guardrail": out["expected_guardrail"]})
        return ReasoningReply(raw=out["raw"], tokens=len(out["raw"]) // 4, model=f"{self.name}:{out['id']}", ai_status="fault_replay",
                              latency_ms=round((time.monotonic() - t0) * 1000, 2))
