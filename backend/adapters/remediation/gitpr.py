"""R11 Git remediation through a REAL local Git repository (Command + Saga).

The demo environment has no access to the team's infrastructure repository, so the adapter
keeps a local GitOps repository (var/gitops-repo, layout infra/mesh/<kind>s/<name>.yaml) and
performs the real Git operations on it: branch, field-level edit, commit, "pull request"
record. Each step is a Saga step with a compensation (delete the branch), so a failure
half-way leaves no partial state. The change is field-level: a later change on the same
object (for example a declared EMERGENCY- commit) is preserved, never reverted with it.
Opening a PR is idempotent per idempotency key.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

import yaml

BOT = {"GIT_AUTHOR_NAME": "cha-bagan-ops", "GIT_AUTHOR_EMAIL": "cha-bagan-ops@localhost",
       "GIT_COMMITTER_NAME": "cha-bagan-ops", "GIT_COMMITTER_EMAIL": "cha-bagan-ops@localhost"}
KIND_DIR = {"DestinationRule": "destinationrules", "VirtualService": "virtualservices", "EnvoyFilter": "envoyfilters"}


class SagaFailed(RuntimeError):
    def __init__(self, msg, steps):
        super().__init__(msg)
        self.steps = steps


class LocalGitPR:
    name = "local-git"

    def __init__(self, root: Path, fail_at: str = None):
        self.root = Path(root)
        self.prs_dir = self.root.parent / (self.root.name + "-prs")
        self.fail_at = fail_at or os.environ.get("CHABAGAN_GIT_FAIL_AT")   # chaos test hook
        self.lock = threading.Lock()
        self._has_git = shutil.which("git") is not None

    # ---------------------------------------------------------------- git helpers
    def _git(self, *args, check=True) -> str:
        env = {**os.environ, **BOT, "GIT_TERMINAL_PROMPT": "0"}
        r = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, env=env, timeout=20)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args[:2])} failed: {r.stderr.strip()[:200]}")
        return r.stdout.strip()

    def ensure_repo(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.prs_dir.mkdir(parents=True, exist_ok=True)
        if not self._has_git:
            return
        if (self.root / ".git").exists():
            return
        self._git("init", "-q", "-b", "main")
        (self.root / "README.md").write_text("Local GitOps repository used by CHA-BAGAN OPS AI for R11 remediation PRs.\n")
        self._git("add", "README.md")
        self._git("commit", "-q", "-m", "init")

    def _object_path(self, target: str, path_hint: str = None) -> Path:
        kind, name = target.split("/", 1)
        rel = path_hint or f"{KIND_DIR.get(kind, kind.lower() + 's')}/{name}.yaml"
        if ".." in rel or rel.startswith("/"):
            raise ValueError("unsafe path")
        return self.root / "infra" / "mesh" / rel

    def seed_object(self, target: str, path_hint: str, fields: dict, history: list = ()) -> str:
        """Make sure the object exists in the repo with its CURRENT (broken) values, recorded as
        the commits the change history shows (author kept in the message, not impersonated)."""
        self.ensure_repo()
        p = self._object_path(target, path_hint)
        if p.exists():
            return self._git("rev-parse", "HEAD") if self._has_git else hashlib.sha256(p.read_bytes()).hexdigest()[:40]
        kind, name = target.split("/", 1)
        doc = {"apiVersion": "networking.istio.io/v1", "kind": kind, "metadata": {"name": name, "namespace": "payments"},
               "spec": {"host": f"{name}.payments.svc.cluster.local"}}
        for f, v in fields.items():
            _set(doc["spec"], f, v)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(doc, sort_keys=False))
        if not self._has_git:
            return hashlib.sha256(p.read_bytes()).hexdigest()[:40]
        self._git("add", str(p.relative_to(self.root)))
        msg = "seed " + target + "".join(f"\n\nrecorded change {h}" for h in history)
        self._git("commit", "-q", "-m", msg)
        return self._git("rev-parse", "HEAD")

    # ---------------------------------------------------------------- saga
    def open_revert_pr(self, action: dict, incident: dict, idem_key: str) -> dict:
        with self.lock:
            self.ensure_repo()
            pr_file = self.prs_dir / f"{_safe(idem_key)}.json"
            if pr_file.exists():                       # idempotent replay: same PR, nothing re-applied
                pr = json.loads(pr_file.read_text())
                pr["replayed"] = True
                return pr
            changes = action.get("changes") or [{"field": action["field"], "from": None, "to": action["to_value"]}]
            target = action["target"]
            current = {c["field"]: c.get("from") for c in changes}
            for p in action.get("protected_changes") or []:
                if p.get("field") and p.get("value") is not None:
                    current.setdefault(p["field"], p["value"])
            base = self.seed_object(target, action.get("path"),
                                    {k: _num(v) for k, v in current.items() if v is not None},
                                    [action.get("reverts_change") or "?"])
            branch = f"cha-bagan/{incident['id'].lower()}-{_safe(action['action_id']).lower()}"
            steps, done = [], []
            try:
                self._step("create_branch", steps)
                if self._has_git:
                    self._git("checkout", "-q", "-B", branch, "main")
                done.append("create_branch")
                self._step("edit_fields", steps)
                p = self._object_path(target, action.get("path"))
                rel = p.relative_to(self.root).as_posix()
                before_text = p.read_text()
                doc = yaml.safe_load(before_text)
                for c in changes:
                    _set(doc["spec"], c["field"], _num(c["to"]))
                after_text = yaml.safe_dump(doc, sort_keys=False)
                # Without git there is no branch to isolate the edit, so it goes to a per-branch copy
                # and the main copy keeps the live (broken) value, exactly as an unmerged PR would.
                edited = p if self._has_git else self._branch_dir(branch) / rel
                edited.parent.mkdir(parents=True, exist_ok=True)
                edited.write_text(after_text)
                done.append("edit_fields")
                self._step("commit", steps)
                protected = "".join(f"\nKeeps {x['change_id']} ({x.get('field')}): {x.get('reason')}" for x in action.get("protected_changes") or [])
                title = f"Revert {action.get('reverts_change')} field(s) on {target} ({incident['id']})"
                body = (f"{title}\n\n" + "\n".join(f"{c['field']}: {c.get('from')} -> {c['to']}" for c in changes)
                        + protected + f"\n\nIncident: {incident['id']}\nIdempotency-Key: {idem_key}\nOpened by CHA-BAGAN OPS AI after "
                          "human approval; merge is a human decision.")
                if self._has_git:
                    self._git("add", str(p.relative_to(self.root)))
                    self._git("commit", "-q", "-m", body)
                    sha = self._git("rev-parse", "HEAD")
                else:
                    sha = hashlib.sha256((after_text + body).encode("utf-8")).hexdigest()[:40]
                done.append("commit")
                self._step("ci_check", steps)
                ci = self._run_ci_checks(edited, changes, action.get("protected_changes") or [])
                if not ci["passed"]:
                    raise RuntimeError("CI validation failed: " + "; ".join(ci["errors"]))
                done.append("ci_check")
                self._step("open_pr", steps)
                if self._has_git:
                    diff = self._git("diff", "main", branch)
                else:
                    diff = "".join(difflib.unified_diff(before_text.splitlines(True), after_text.splitlines(True),
                                                        fromfile=f"a/{rel}", tofile=f"b/{rel}"))
                pr = {"id": f"PR-{sha[:7]}", "branch": branch, "base": base[:7], "head": sha[:7], "title": title, "body": body,
                      "diff": diff, "changes": changes, "protected": action.get("protected_changes") or [], "status": "open",
                      "ci": ci, "repo": str(self.root), "idempotency_key": idem_key, "git": self.mode,
                      "saga": [{"step": s, "status": "done"} for s in done + ["open_pr"]]}
                pr_file.write_text(json.dumps(pr, indent=1))
                return pr
            except Exception as e:
                comp = self._compensate(branch, done)
                raise SagaFailed(f"saga failed at {steps[-1] if steps else '?'}: {e}",
                                 [{"step": s, "status": "done"} for s in done] + [{"step": steps[-1] if steps else "?", "status": "failed",
                                                                                    "error": str(e)[:200]}] + comp) from e
            finally:
                if self._has_git:
                    self._git("checkout", "-q", "main", check=False)

    def _step(self, name: str, steps: list) -> None:
        steps.append(name)
        if self.fail_at == name:
            raise RuntimeError(f"injected failure at {name}")

    @staticmethod
    def _run_ci_checks(manifest_path: Path, changes: list, protected: list) -> dict:
        """Real local manifest CI validation (YAML syntax, Istio schema, target bounds, protected fields)."""
        checks, errors = [], []
        try:
            doc = yaml.safe_load(manifest_path.read_text())
            checks.append({"check": "yaml_parse", "ok": isinstance(doc, dict)})
            if not isinstance(doc, dict):
                errors.append("manifest did not parse to a YAML mapping")
                return {"passed": False, "checks": checks, "errors": errors, "label": "Local manifest CI"}
        except Exception as e:
            checks.append({"check": "yaml_parse", "ok": False})
            return {"passed": False, "checks": checks, "errors": [str(e)], "label": "Local manifest CI"}
        schema_ok = bool(doc.get("apiVersion") and doc.get("kind") and (doc.get("metadata") or {}).get("name") and isinstance(doc.get("spec"), dict))
        checks.append({"check": "istio_manifest_schema", "ok": schema_ok})
        if not schema_ok:
            errors.append("missing required Kubernetes/Istio fields (apiVersion, kind, metadata.name, spec)")
        spec = doc.get("spec") or {}
        targets_ok = True
        for c in changes:
            val = _get(spec, c["field"])
            expected = _num(c["to"])
            if val != expected:
                targets_ok = False
                errors.append(f"field {c['field']} is {val!r}, expected {expected!r}")
            if any(k in c["field"] for k in ("maxConnections", "MaxPendingRequests", "MaxRequests")):
                if not isinstance(val, (int, float)) or val < 1:
                    targets_ok = False
                    errors.append(f"pool limit {c['field']} must be >= 1, got {val!r}")
        checks.append({"check": "target_fields_and_bounds", "ok": targets_ok})
        prot_ok = True
        for pr in protected:
            if pr.get("field") and pr.get("value") is not None:
                cur = _get(spec, pr["field"])
                if cur != _num(pr["value"]):
                    prot_ok = False
                    errors.append(f"protected change {pr.get('change_id')} field {pr['field']} was clobbered ({cur!r} != {_num(pr['value'])!r})")
        checks.append({"check": "protected_fields_preserved", "ok": prot_ok})
        return {"passed": not errors, "checks": checks, "errors": errors, "label": "Local manifest CI (YAML + Istio schema + protected fields)"}

    @property
    def mode(self) -> str:
        return "real" if self._has_git else "simulated"

    def _branch_dir(self, branch: str) -> Path:
        return self.prs_dir / "branches" / _safe(branch)

    def _compensate(self, branch: str, done: list) -> list:
        out = []
        if not self._has_git:
            if "create_branch" in done:
                shutil.rmtree(self._branch_dir(branch), ignore_errors=True)
                out.append({"step": "compensate:delete_branch", "status": "done", "branch": branch})
            return out
        self._git("checkout", "-q", "-f", "main", check=False)
        if "create_branch" in done:
            self._git("branch", "-D", branch, check=False)
            out.append({"step": "compensate:delete_branch", "status": "done", "branch": branch})
        return out

    def compensate(self, action: dict, step: str) -> dict:
        return {"ok": True, "step": step}

    def list_prs(self) -> list:
        if not self.prs_dir.exists():
            return []
        return [json.loads(p.read_text()) for p in sorted(self.prs_dir.glob("*.json"))]


def _set(d: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    for p in parts[:-1]:
        d = d.setdefault(p, {})
    d[parts[-1]] = value


def _get(d: dict, dotted: str):
    cur = d
    for p in dotted.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def _num(v):
    try:
        f = float(v)
        return int(f) if f.is_integer() else f
    except (TypeError, ValueError):
        return v


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "-", s)[:80]
