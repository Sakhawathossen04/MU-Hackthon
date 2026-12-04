"""Shared fixtures: every test gets its own state store and GitOps repository under tmp_path,
so tests never touch var/ and never depend on each other."""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.container import Container  # noqa: E402
from backend.app.worker import Worker  # noqa: E402

ACCEPTANCE = ROOT / "tests" / "acceptance"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in (
        "CHABAGAN_TELEMETRY_DOWN",
        "CHABAGAN_TELEMETRY_PRIMARY",
        "CHABAGAN_TELEMETRY_SECONDARY",
        "CHABAGAN_GIT_FAIL_AT",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "GEMINI_ENDPOINT",
        "DATABASE_URL",
        "POSTGRES_URL",
        "POSTGRES_URL_NON_POOLING",
        "POSTGRES_PRISMA_URL",
    ):
        monkeypatch.delenv(k, raising=False)


TEST_DB = os.environ.get("CHABAGAN_TEST_DATABASE_URL")     # e.g. postgresql://chabagan@127.0.0.1:55432/chabagan


def make_container(var_dir, fresh=True):
    """SQLite per test by default; set CHABAGAN_TEST_DATABASE_URL to run on PostgreSQL (wiped per test)."""
    c = Container(database_url=TEST_DB, var_dir=var_dir) if TEST_DB else Container(var_dir=var_dir)
    if TEST_DB and fresh:
        c.store.reset_all()
    return c


@pytest.fixture
def container(tmp_path):
    return make_container(tmp_path / "var")


@pytest.fixture
def svc(container):
    return container.service


@pytest.fixture
def worker(container):
    return Worker(container)


def drain(worker, limit=50):
    n = 0
    while worker.tick() and n < limit:
        n += 1
    return n


@pytest.fixture(scope="session")
def cases_part1():
    return json.loads((ACCEPTANCE / "cases-part1.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def cases_part2():
    return json.loads((ACCEPTANCE / "cases-part2.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def shared(tmp_path_factory):
    """One container for the read-only acceptance replays (faster)."""
    return Container(var_dir=tmp_path_factory.mktemp("shared") / "var")
