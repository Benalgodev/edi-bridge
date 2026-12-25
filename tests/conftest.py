"""Les tests utilisent un vrai PostgreSQL : verrous et transactions ne se simulent pas."""

import os
import threading
import uuid
from pathlib import Path

import psycopg
import pytest

from erp_hub import store
from erp_hub.sim.platform import Simulator

ADMIN = os.environ.get("TEST_DSN", "postgresql://hub:hub@localhost:5433/hub")


@pytest.fixture
def dsn():
    """Un schéma neuf par test."""
    name = f"t_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN, autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA {name}")
        yield psycopg.conninfo.make_conninfo(ADMIN, options=f"-csearch_path={name}")
        admin.execute(f"DROP SCHEMA {name} CASCADE")


@pytest.fixture
def conn(dsn):
    with store.connect(dsn) as c:
        store.migrate(c)
        yield c


@pytest.fixture
def platform():
    sim = Simulator()
    threading.Thread(target=sim.serve_forever, args=(0.01,), daemon=True).start()
    yield sim
    sim.shutdown()
    sim.server_close()


def payload(number="INV/1", **changes):
    tax = {
        "xid": "account.1_tva_normale",
        "name": "20% G",
        "rate": "20.0",
        "kind": "percent",
        "included": False,
        "note": "",
    }
    base = {
        "id": 1,
        "number": number,
        "type": "out_invoice",
        "date": "2026-12-14",
        "due": "2027-01-13",
        "currency": "EUR",
        "seller": {
            "name": "Menuiserie Fictive",
            "vat": "FR66000000018",
            "registry": "00000001800011",
            "country": "FR",
        },
        "buyer": {
            "name": "Hôtel Imaginaire",
            "vat": "FR90000000026",
            "registry": "000000026",
            "country": "FR",
        },
        "untaxed": "100.00",
        "tax": "20.00",
        "total": "120.00",
        "lines": [
            {
                "id": 1,
                "name": "Porte",
                "qty": "2.0",
                "price": "50.0",
                "subtotal": "100.0",
                "unit": "uom.product_uom_unit",
                "taxes": [tax],
            }
        ],
    }
    return {**base, **changes}


@pytest.fixture
def idoc_xml():
    """L'IDoc INVOIC02 fictif de samples/, en texte."""
    return (Path(__file__).parent.parent / "samples" / "idoc_invoic02_fictif.xml").read_text(
        encoding="utf-8"
    )
