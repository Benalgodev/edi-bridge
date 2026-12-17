import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from hypothesis import given
from hypothesis import strategies as st

from erp_hub import store
from erp_hub.errors import LeaseLost
from erp_hub.store import Advance

from .conftest import payload


def test_concurrent_ingestion_creates_one_message(dsn, conn):
    barrier = threading.Barrier(12)

    def push(_):
        with store.connect(dsn) as c:
            barrier.wait()
            return store.ingest(c, "odoo", "1:INV/1", payload())

    with ThreadPoolExecutor(12) as pool:
        results = Counter(pool.map(push, range(12)))
    assert results == {"created": 1, "duplicate": 11}
    assert conn.execute("SELECT count(*) AS n FROM job").fetchone()["n"] == 1


def test_same_number_with_other_content_is_a_conflict(conn):
    store.ingest(conn, "odoo", "1:INV/1", payload())
    altered = payload(total="999.00")
    assert [store.ingest(conn, "odoo", "1:INV/1", altered) for _ in range(2)] == ["conflict"] * 2
    kept = conn.execute("SELECT payload->>'total' AS total FROM message").fetchone()
    events = conn.execute("SELECT kind FROM event ORDER BY id").fetchall()
    assert kept["total"] == "120.00"
    assert [e["kind"] for e in events] == ["received", "conflict"]  # tracé une seule fois


def test_corrected_invoice_restarts_only_if_never_sent(conn):
    store.ingest(conn, "odoo", "1:INV/1", payload())
    store.reject(conn, store.claim(conn), "pays manquant", notify=True)
    assert store.failed_payload_ids(conn, "odoo") == [1]
    assert store.ingest(conn, "odoo", "1:INV/1", payload(due=None)) == "revised"
    job = store.claim(conn)
    assert job.step == "map" and store.claim(conn) is None  # l'ancien retour est annulé
    store.complete(conn, job, Advance("delivered", {}, "failed", external_id="flux-1"))
    assert store.ingest(conn, "odoo", "1:INV/1", payload(due="2027-02-01")) == "conflict"


def test_parallel_workers_never_share_a_job(dsn, conn):
    for i in range(120):
        store.ingest(conn, "odoo", f"1:{i}", payload(str(i)))

    def worker(_):
        taken = []
        with store.connect(dsn) as c:
            while job := store.claim(c):
                taken.append(job.id)
                store.complete(c, job, Advance("closed", {}))
        return taken

    with ThreadPoolExecutor(8) as pool:
        taken = [job for jobs in pool.map(worker, range(8)) for job in jobs]
    assert len(taken) == len(set(taken)) == 120


def test_zombie_worker_cannot_overwrite_its_successor(conn):
    """Un worker figé (pause, swap) se réveille après l'expiration de son bail."""
    store.ingest(conn, "odoo", "1:INV/1", payload())
    zombie = store.claim(conn, lease=0.05)
    assert store.claim(conn) is None  # bail encore valide
    time.sleep(0.1)
    successor = store.claim(conn)
    assert successor.id == zombie.id and successor.lease_token > zombie.lease_token
    for action in (
        lambda: store.complete(conn, zombie, Advance("mapped", {}, "mapped")),
        lambda: store.retry(conn, zombie, "trop tard"),
        lambda: store.reject(conn, zombie, "trop tard", notify=True),
    ):
        with pytest.raises(LeaseLost):
            action()
    assert store.load(conn, zombie.message_id)["state"] == "received"  # rien n'a fui
    store.complete(conn, successor, Advance("mapped", {}, "mapped"))


def test_dead_letter_then_replay(conn):
    store.ingest(conn, "odoo", "1:INV/1", payload())
    for attempt in range(1, store.MAX_ATTEMPTS + 1):
        job = store.claim(conn)
        assert store.retry(conn, job, "panne", delay=0) is (attempt < store.MAX_ATTEMPTS)
    assert store.claim(conn) is None
    assert store.replay(conn, job.message_id) == 1
    assert store.claim(conn).attempts == 0


@pytest.mark.parametrize(
    "sql", ["UPDATE event SET kind = 'x'", "DELETE FROM event", "TRUNCATE event"]
)
def test_journal_cannot_be_rewritten(conn, sql):
    store.ingest(conn, "odoo", "1:INV/1", payload())
    with pytest.raises(psycopg.errors.RaiseException, match="ajout seul"):
        conn.execute(sql)


def test_cursor_never_goes_back(conn):
    for position in ("2026-12-14 10:00:00", "2026-12-14 09:00:00"):
        store.set_cursor(conn, "odoo", position)
    assert store.get_cursor(conn, "odoo") == "2026-12-14 10:00:00"


@given(st.integers(0, 10_000))
def test_backoff_is_bounded(attempts):
    assert 0 <= store.backoff(attempts) <= store.BACKOFF_CAP
