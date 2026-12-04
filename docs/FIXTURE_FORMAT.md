# Observation document format

`POST /incidents/replay` (a file under `fixtures/`) and `POST /incidents/upload` (an inline JSON document) accept the two shapes below. Translation happens once, in `backend/adapters/fixture/loader.py`, which acts as the Anti-Corruption Layer. Nothing else in the platform knows these formats.

The loader interprets no scenario IDs. Any file with this shape works, including a set regenerated with another seed and renamed identifiers (`python tools/make_fixtures.py --seed N`).

## 1. Window documents (Part I and corrected A–H)

Detected by the presence of `request_observations`.

| Key | Shape | Notes |
|---|---|---|
| `window` | `{"start": ISO-8601, "end": ISO-8601}` | Observation window |
| `title`, `reading`, `corrections` / `errata` | text | `reading` containing `corrected` selects the Section 17 reading |
| `context` | object | Services and dependency edges (`services[].edge_path`), `remediation_attempt`, `decision_time`, GitOps owners, sync windows |
| `request_observations` | `{"columns": [...], "rows": [[...]]}` | Required columns: `timestamp` (seconds from `window.start`, or ISO), `route`, `service`, `outcome`, `attempt_number`, `is_canary`, `mesh_rejected`. Optional: `latency_ms` |
| `metric_series[]` | `{id, name, labels, window_start, window_end, value}` | Turned into a PromQL selector so the evidence links to a query |
| `log_lines[]` | `{id, timestamp, service, level, message, trace_id, response_flags, upstream_cluster, request_id, reporter}` | Attribute names are normalised (old to new semconv) |
| `trace_spans[]` | `{id, trace_id, span_id, parent_span_id, service, span_kind, status_code, attributes}` | |
| `config_revisions[]` | `{id, commit_sha, committed_at, merged_at, synced_at, object_kind, object_name, field, previous_value, current_value, repository, path, author, merged_by, signed, message, is_emergency, change_record}` | Git change events. Commit, merge and sync times are kept separate |

`context.remediation_attempt` (`{action, target, at, applied_value, note}`) is itself recorded as a platform change event, so a failed earlier remediation is visible (scenario H).

## 2. Counter documents (Part II, I–Q and variants)

Detected by the presence of `counters`.

| Key | Shape | Notes |
|---|---|---|
| `window` | `{"start", "end", "step_seconds": 60}` | 72 h of 1-minute points = 4,320 values |
| `counters[]` | `{name, labels, type: "counter", values: [number\|null]}` | Cumulative. `null` is a scrape gap: never read as zero, and it raises a no-data alert. A drop is a counter reset, handled as an increase |
| `otlp.traces` | OTLP/JSON `resourceSpans` | As sent by `tools/replay_otlp.py` |
| `otlp.logs` | OTLP/JSON `resourceLogs` | |
| `change_events[]` | `{source: git \| gitops \| k8s_audit \| feature_flag, at, ...}` | The four change sources (R10). Authorship is kept apart: author, merger, bot and service account, plus user agent |
| `context`, `notes` | object, list | As above |

## Validation

- An unknown shape, or a missing required column → `422 INVALID_INPUT`, naming the problem.
- A fixture name outside `fixtures/` → rejected (no path traversal).
- An unknown fixture → `404 NOT_FOUND`.
