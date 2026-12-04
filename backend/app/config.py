"""Configuration loading. Every objective, threshold, exclusion, budget and autonomy level lives
in config/*.yaml; secrets come only from the environment (never from files in the repository)."""
from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml

_FILE_ROOT = Path(__file__).resolve().parents[2]
ROOT = _FILE_ROOT if (_FILE_ROOT / "config").exists() else Path.cwd()
CONFIG_DIR = Path(os.environ.get("CHABAGAN_CONFIG_DIR", ROOT / "config"))
FIXTURES_DIR = Path(os.environ.get("CHABAGAN_FIXTURES_DIR", ROOT / "fixtures"))
FILES = {"slo": "slo.yaml", "agent": "agent.yaml", "safety": "safety.yaml", "mechanisms": "mechanisms.yaml"}


def load_config(config_dir: Path = None) -> dict:
    d = Path(config_dir or CONFIG_DIR)
    cfg = {}
    for key, name in FILES.items():
        with open(d / name, encoding="utf-8") as f:
            cfg[key] = yaml.safe_load(f) or {}
    return cfg


def merged(cfg: dict, overrides: dict) -> dict:
    """Runtime overrides (objective, exclusion toggles, autonomy) stored in the DB, applied on top."""
    out = copy.deepcopy(cfg)
    slo = overrides.get("slo") or {}
    if "objective" in slo:
        for svc in out["slo"]["services"].values():
            svc["objective"] = float(slo["objective"])
    if "missing_history" in slo:
        out["slo"]["missing_history"] = slo["missing_history"]
    for rid, enabled in (slo.get("exclusions") or {}).items():
        for rule in out["slo"].get("exclusions", []):
            if rule["id"] == rid:
                rule["enabled"] = bool(enabled)
    return out
