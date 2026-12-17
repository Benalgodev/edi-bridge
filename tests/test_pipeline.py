import os
import signal
import subprocess
import sys
import time

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from erp_hub import store
from erp_hub.connectors.platform import PlatformClient
from erp_hub.pipeline import Pipeline, work_once

from .conftest import payload


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(store, "BACKOFF_BASE", 0.001)


def drain(conn, flow):
    end = time.monotonic() + 20
    while conn.execute("SELECT 1 FROM job WHERE NOT dead").fetchone():
        if not work_once(conn, flow):
            time.sleep(0.005)
        assert time.monotonic() < end, "la file ne se vide pas"


def states(conn):
    rows = conn.execute("SELECT business_key, state FROM message ORDER BY business_key")
    return {r["business_key"]: r["state"] for r in rows}


def history(conn):
    return [r["kind"] for r in conn.execute("SELECT kind FROM event ORDER BY id")]


def test_nominal_flow(conn, platform):
    store.ingest(conn, "odoo", "1:INV/1", payload())
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    assert states(conn) == {"1:INV/1": "accepted"}
    assert history(conn) == [
        "received",
        "mapped",
        "validated",
        "delivered",
        "status",
        "status",
        "status",
        "closed",
    ]


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(faults=st.lists(st.sampled_from(["503", "429", "accuse-perdu", ""]), max_size=7))
def test_exactly_one_deposit_whatever_the_faults(conn, platform, faults):
    """Invariant : quelle que soit la suite de pannes, un dépôt et un seul par facture."""
    key = f"1:INV/{time.monotonic_ns()}"
    before = len(platform.state.flux)
    platform.state.faults.extend(faults)
    store.ingest(conn, "odoo", key, payload(key))
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    platform.state.faults.clear()
    assert len(platform.state.flux) == before + 1
    assert states(conn)[key] == "accepted"


WORKER = """
import sys
from erp_hub import store
from erp_hub.connectors.platform import PlatformClient
from erp_hub.pipeline import Pipeline, work_once
conn, flow = store.connect(sys.argv[1]), Pipeline(PlatformClient(sys.argv[2]), poll_delay=0)
while work_once(conn, flow, lease=1.0):
    pass
"""


def test_worker_killed_after_the_platform_accepted(dsn, conn, platform):
    """kill -9 entre l'acceptation par la plateforme et l'enregistrement par le hub."""
    store.ingest(conn, "odoo", "1:INV/1", payload())
    platform.state.faults.append("lent")  # accepte, puis tarde à répondre
    victim = subprocess.Popen([sys.executable, "-c", WORKER, dsn, platform.url])
    end = time.monotonic() + 15
    while not platform.state.flux:
        assert time.monotonic() < end
        time.sleep(0.01)
    os.kill(victim.pid, signal.SIGKILL)
    victim.wait()
    assert states(conn) == {"1:INV/1": "validated"}  # le hub ignore que c'est déposé
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    assert states(conn) == {"1:INV/1": "accepted"}
    assert len(platform.state.flux) == 1


def test_business_errors_stop_without_retry(conn, platform):
    store.ingest(conn, "odoo", "1:INV/1", payload(total="1.00"))
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    assert states(conn) == {"1:INV/1": "failed"}
    assert history(conn) == ["received", "failed", "closed"] and not platform.state.flux


def test_unexpected_bug_ends_in_the_dead_letter_queue(conn, platform, monkeypatch):
    flow = Pipeline(PlatformClient(platform.url), poll_delay=0)
    monkeypatch.setattr(flow, "_map", lambda msg: 1 / 0)
    store.ingest(conn, "odoo", "1:INV/1", payload())
    drain(conn, flow)
    dead = conn.execute("SELECT last_error, attempts FROM job WHERE dead").fetchone()
    assert "ZeroDivisionError" in dead["last_error"] and dead["attempts"] == store.MAX_ATTEMPTS
