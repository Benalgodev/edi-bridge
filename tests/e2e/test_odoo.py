"""Bout en bout contre un vrai Odoo 18, préparé par demo/seed_odoo.py."""

import os
import runpy

import pytest

from erp_hub import store
from erp_hub.connectors import odoo
from erp_hub.connectors.platform import PlatformClient
from erp_hub.pipeline import Pipeline, collect

from ..test_pipeline import drain

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif("ODOO_URL" not in os.environ, reason="ODOO_URL absent"),
]
EXPECTED = {
    "DEMO-1": "accepted",
    "DEMO-2": "failed",
    "DEMO-3": "accepted",
    "DEMO-4": "accepted",
    "DEMO-5": "refused",
    "DEMO-6": "failed",
}


@pytest.fixture(scope="module")
def client():
    seed = runpy.run_path("demo/seed_odoo.py")
    seed["main"]()
    return seed["client"]()


def test_invoices_reach_the_platform_and_come_back(conn, platform, client, monkeypatch):
    monkeypatch.setattr(store, "BACKOFF_BASE", 0.001)
    assert collect(conn, client)["created"] == 6
    assert collect(conn, client) == {"created": 0, "duplicate": 6, "revised": 0, "conflict": 0}
    platform.state.faults.extend(["accuse-perdu", "503", "429"])
    drain(conn, Pipeline(PlatformClient(platform.url), client, poll_delay=0))

    moves = client.call(
        "account.move", "search_read", [["ref", "like", "DEMO-"]], fields=["ref", "name"]
    )
    rows = conn.execute("SELECT business_key, state, id FROM message").fetchall()
    by_number = {r["business_key"].partition(":")[2]: r for r in rows}
    assert {m["ref"]: by_number[m["name"]]["state"] for m in moves} == EXPECTED
    assert len(platform.state.flux) == 4

    for move in moves:  # chaque facture porte son statut
        row = by_number[move["name"]]
        notes = client.call(
            "mail.message",
            "search_count",
            [
                ["model", "=", "account.move"],
                ["res_id", "=", move["id"]],
                ["body", "ilike", f"hub-{str(row['id'])[:8]}"],
            ],
        )
        assert notes == 1, move["ref"]

    # Le client corrige sa fiche : la facture bloquée repart sans intervention sur le hub.
    partner = client.call("res.partner", "search", [["name", "=", "Client sans pays"]])
    france = client.call("res.country", "search", [["code", "=", "FR"]])[0]
    try:
        client.call("res.partner", "write", partner, {"country_id": france})
        assert collect(conn, client)["revised"] == 1
        drain(conn, Pipeline(PlatformClient(platform.url), client, poll_delay=0))
        number = next(m["name"] for m in moves if m["ref"] == "DEMO-6")
        row = conn.execute("SELECT state FROM message WHERE business_key LIKE %s", (f"%:{number}",))
        assert row.fetchone()["state"] == "accepted"
    finally:
        client.call("res.partner", "write", partner, {"country_id": False})


def test_write_back_is_not_repeated(client):
    move = client.call("account.move", "search", [["ref", "=", "DEMO-1"]])[0]
    marker = f"hub-test-{os.urandom(4).hex()}"
    assert [odoo.write_back(client, move, marker, "Essai") for _ in range(2)] == [True, False]


def test_small_pages_lose_nothing(client, monkeypatch):
    monkeypatch.setattr(odoo, "PAGE", 2)
    keys = [key for key, _, _ in odoo.fetch(client, None)]
    assert len(keys) == len(set(keys)) == 6
