"""Une commande traverse la file du hub et crée un vrai devis Odoo 18 (une fois, même rejouée)."""

import copy
import os
import runpy
from pathlib import Path

import psycopg
import pytest

from erp_hub import store
from erp_hub.connectors import edifact_orders
from erp_hub.connectors.platform import PlatformClient
from erp_hub.pipeline import Pipeline, work_once

from ..test_pipeline import drain, history, states
from .test_odoo_orders import client  # noqa: F401  (fixture : Odoo préparé, client et articles)

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif("ODOO_URL" not in os.environ, reason="ODOO_URL absent"),
]
SAMPLE = Path("samples/orders_d96a_fictif.edi")
SOURCE = edifact_orders.SOURCE


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(store, "BACKOFF_BASE", 0.001)


def order_payload(number):
    ((_, payload),) = edifact_orders.parse(edifact_orders.decode(SAMPLE.read_bytes()))
    payload = copy.deepcopy(payload)
    payload["number"] = number
    return f"3000000000021/{number}", payload


def quotes(client, number):  # noqa: F811
    return client.call(
        "sale.order", "search_read", [["client_order_ref", "=", number]], fields=["state", "origin"]
    )


def hub(client):  # noqa: F811
    return Pipeline(PlatformClient("http://127.0.0.1:9"), client, poll_delay=0)


def test_order_file_becomes_one_draft_quote_in_odoo(conn, client):  # noqa: F811
    key, payload = order_payload(f"PIPE-{os.urandom(3).hex()}")
    store.ingest(conn, SOURCE, key, payload)
    drain(conn, hub(client))
    assert states(conn) == {key: "quoted"}
    (quote,) = quotes(client, payload["number"])
    assert quote["state"] == "draft" and quote["origin"].startswith("EDIFACT ")
    assert conn.execute("SELECT external_id FROM message").fetchone()["external_id"] == str(
        client.call("sale.order", "search", [["client_order_ref", "=", payload["number"]]])[0]
    )
    assert store.ingest(conn, SOURCE, key, payload) == "duplicate"
    assert len(quotes(client, payload["number"])) == 1


def test_worker_dying_after_the_odoo_write_does_not_create_a_second_quote(
    conn,
    client,  # noqa: F811
    monkeypatch,
):
    key, payload = order_payload(f"KILL-{os.urandom(3).hex()}")
    store.ingest(conn, SOURCE, key, payload)
    real_complete = store.complete

    def die(*_args):
        raise psycopg.OperationalError("connexion perdue avant l'enregistrement")

    monkeypatch.setattr(store, "complete", die)
    assert work_once(conn, hub(client))  # le devis est créé, le résultat est perdu
    assert len(quotes(client, payload["number"])) == 1
    assert states(conn) == {key: "received"}

    monkeypatch.setattr(store, "complete", real_complete)
    drain(conn, hub(client))
    assert states(conn) == {key: "quoted"}
    assert len(quotes(client, payload["number"])) == 1, "le rejeu a retrouvé le devis"
    detail = conn.execute("SELECT detail FROM event WHERE kind = 'quoted'").fetchone()["detail"]
    assert detail["created"] is False


def test_unknown_customer_is_refused_then_quoted_after_the_fix(conn, client):  # noqa: F811
    seed = runpy.run_path("demo/seed_odoo.py")
    gln = "3000000000076"
    old = client.call("res.partner", "search", [["ref", "=", gln]])
    client.call("res.partner", "write", old, {"active": False})  # rejouable : repartir sans client
    key, payload = order_payload(f"FIX-{os.urandom(3).hex()}")
    for party in payload["parties"]:
        if party["role"] == "BY":
            party["id"] = gln
    store.ingest(conn, SOURCE, key, payload)
    drain(conn, hub(client))
    assert states(conn) == {key: "failed"}
    assert quotes(client, payload["number"]) == []
    error = conn.execute("SELECT last_error FROM job").fetchone()["last_error"]
    assert "0 client" in error and gln in error
    assert history(conn).count("retry") == 0

    seed["partner"](client, "Client Corrigé SA", ref=gln)  # le comptable corrige dans Odoo
    message_id = conn.execute("SELECT id FROM message").fetchone()["id"]
    assert store.replay(conn, message_id) == 1
    drain(conn, hub(client))
    assert states(conn) == {key: "quoted"}
    assert len(quotes(client, payload["number"])) == 1
