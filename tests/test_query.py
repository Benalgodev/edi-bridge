"""La console lit la même base que le hub : on la teste sur un vrai PostgreSQL."""

from uuid import uuid4

import pytest

from erp_hub import query, store
from erp_hub.store import Advance

from .conftest import payload


def _fill(conn, count):
    for i in range(count):
        store.ingest(conn, "odoo", f"1:INV/{i}", payload(f"INV/{i}"))


def test_pagination_has_no_gap_and_no_repeat_when_invoices_arrive_meanwhile(conn):
    _fill(conn, 30)
    first = query.search(conn, limit=7)
    store.ingest(conn, "odoo", "1:NEW", payload("NEW"))  # arrive pendant qu'on feuillette
    seen = [r["business_key"] for r in first.rows]
    cursor = first.next_cursor
    while cursor:
        page = query.search(conn, limit=7, cursor=cursor)
        seen += [r["business_key"] for r in page.rows]
        cursor = page.next_cursor
    assert sorted(seen) == sorted(f"1:INV/{i}" for i in range(30))  # ni trou ni doublon


def test_filters_combine(conn):
    _fill(conn, 4)
    job = store.claim(conn)
    store.reject(conn, job, "pays manquant", notify=False)
    job = store.claim(conn)
    store.complete(conn, job, Advance("accepted", {}, "accepted", external_id="flux-42"))
    failed = query.search(conn, states=["failed"]).rows
    assert [(r["state"], r["error"]) for r in failed] == [("failed", "pays manquant")]
    assert len(query.search(conn, blocked=True).rows) == 1
    assert len(query.search(conn, blocked=False).rows) == 3
    assert [r["external_id"] for r in query.search(conn, text="flux-4").rows] == ["flux-42"]
    assert query.search(conn, states=["failed"], text="flux-4").rows == []
    assert query.search(conn, source="sap").rows == []


@pytest.mark.parametrize("typed", ["%", "_", "1:INV/_", "\\"])
def test_search_text_is_literal_not_a_pattern(conn, typed):
    store.ingest(conn, "odoo", "1:INV/1", payload("INV/1"))
    store.ingest(conn, "odoo", "1:100%_remise", payload("100%_remise"))
    found = [r["business_key"] for r in query.search(conn, text=typed).rows]
    assert found == (["1:100%_remise"] if typed in "%_" else [])


def test_limit_is_capped_and_bad_input_rejected(conn):
    _fill(conn, 3)
    assert len(query.search(conn, limit=10**9).rows) == 3
    with pytest.raises(ValueError, match="état inconnu"):
        query.search(conn, states=["pwned'; DROP TABLE message;--"])
    with pytest.raises(ValueError, match="curseur invalide"):
        query.search(conn, cursor="n'importe quoi")


def test_history_lists_events_in_order_and_pending_jobs(conn):
    store.ingest(conn, "odoo", "1:INV/1", payload())
    job = store.claim(conn)
    store.retry(conn, job, "plateforme indisponible", delay=0)
    mid = job.message_id
    info = query.history(conn, mid)
    assert [e["kind"] for e in info["events"]] == ["received", "retry"]
    assert info["events"][1]["detail"]["error"] == "plateforme indisponible"
    assert [(j["step"], j["attempts"], j["dead"]) for j in info["jobs"]] == [("map", 1, False)]
    with pytest.raises(LookupError):
        query.history(conn, uuid4())
