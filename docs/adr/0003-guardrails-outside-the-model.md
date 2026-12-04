# ADR-0003: Guardrails are enforced in code, outside the model; rules-first agent with an optional LLM

- **Status:** Accepted
- **Date:** 2026-12-03
- **Owner:** Member 4 (AI/ML)

## Context

R15 and R16 require a bounded agent that:

- acts only through typed tools;
- never writes incident state directly;
- is stopped by named guardrails when it emits malformed output, invents evidence, proposes out-of-policy actions or loops (scenario R).

Logs and commit messages can contain prompt injections (scenario Q). A guardrail that lives in the prompt is a request, not an enforcement.

## Decision

- **Location.** All guardrails live in `backend/domain/guardrails.py` and run on every model reply before anything else sees it. There are four layers, and each rejection names its layer:

  | Layer | Enforcement |
  |---|---|
  | Output | Strict JSON and a schema per tool. Evidence IDs must exist in the retrieved evidence set. Probability or confidence claims are stripped (`strip_probability_claims`) |
  | Tool | Allowlist plus argument schema (`validate_tool_call`). Unknown tools or arguments are rejected |
  | Policy | Kill switch: writes are fatal at L0. The model cannot raise autonomy. Git remediation stays at L1 |
  | Budget | Max steps, tokens and wall time, and repeated identical plans (`Budget.check_step`). Exceeding any is fatal and escalates |

- **Untrusted text.** Log lines, commit messages and span attributes are scanned (`scan_untrusted`). Instruction-like text is flagged (`injection_flagged` event) and passed to the model only as quoted data.
- **No direct state writes.** The model never writes state. Tool results go back to the application service, and only the state machine and named humans change status.
- **Adapters.** Reasoning has three adapters:
  - `rules`: deterministic, always available.
  - `gemini`: HTTPS, key in the `x-goog-api-key` header, timeout, circuit breaker.
  - `fault`: replays `fixtures/agentic/llm-faults.json`.
- **Cross-check.** The rules attribution always runs as a cross-check. When Gemini fails or its breaker is open, the incident goes to NEEDS_REVIEW with the rules suggestion and the original observations kept. It is never auto-approved.
- **Safety chain.** Actions pass a separate safety chain (ADR-0004) whatever the model proposed.

## Consequences

- Scenario R: output, tool, policy and budget rejections each appear in the trajectory, and the incident escalates (tested).
- Scenario Q: the injection is flagged and recorded, the real attribution is made, and nothing executes because of it (tested).
- The platform works with no API key, and the UI states that the AI is unavailable.
- Real Gemini behaviour is verified only against a local fake server; no key was available in the build environment.
