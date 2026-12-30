"""Devis ``sale.order`` créés dans un vrai Odoo 18 à partir d'une commande EDIFACT fictive."""

import os
import runpy
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from erp_hub.connectors import edifact_invoic, edifact_orders, odoo_orders
from erp_hub.connectors.edifact_orders import Order, OrderLine
from erp_hub.errors import PermanentError

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif("ODOO_URL" not in os.environ, reason="ODOO_URL absent"),
]
GLN = "3000000000021"
PLANK, SCREWS = "3000000000106", "3000000000113"
UNIT, KGM = "uom.product_uom_unit", "uom.product_uom_kgm"


@pytest.fixture(scope="module")
def client():
    seed = runpy.run_path("demo/seed_odoo.py")
    c = seed["client"]()
    seed["prepare"](c)  # le pays avant la comptabilité, la comptabilité avant la vente
    todo = c.call(
        "ir.module.module", "search", [["name", "=", "sale"], ["state", "!=", "installed"]]
    )
    if todo:
        c.call("ir.module.module", "button_immediate_install", todo)
    seed["partner"](c, "Grand Marché Test SA", ref=GLN)
    kgm = c.call(
        "ir.model.data",
        "search_read",
        [["module", "=", "uom"], ["name", "=", "product_uom_kgm"]],
        fields=["res_id"],
    )[0]["res_id"]
    for name, ean, price, extra in [
        ("Planche de chêne", PLANK, 18.5, {}),
        ("Vis inox au kilo", SCREWS, 4.2, {"uom_id": kgm, "uom_po_id": kgm}),
    ]:
        if not c.call("product.product", "search", [["barcode", "=", ean]]):
            c.call(
                "product.product",
                "create",
                {"name": name, "barcode": ean, "list_price": price, **extra},
            )
    return c


def make(number=None, **changes):
    order = Order(
        number=number or f"CMD-{os.urandom(4).hex()}",
        sender="3000000000021",
        date=date(2026, 12, 15),
        currency="EUR",
        buyer_gln=GLN,
        lines=[
            OrderLine("1", PLANK, Decimal("12"), UNIT, Decimal("18.50")),
            OrderLine("2", SCREWS, Decimal("3.5"), KGM, Decimal("4.20")),
        ],
    )
    return replace(order, **changes)


def count(client, number):
    return client.call("sale.order", "search_count", [["client_order_ref", "=", number]])


def test_sample_file_creates_one_quotation_and_replays_without_duplicate(client):
    raw = Path("samples/orders_d96a_fictif.edi").read_bytes()
    ((_, payload),) = edifact_orders.parse(edifact_invoic.decode(raw))
    order = edifact_orders.to_order(payload)
    stale = client.call("sale.order", "search", [["client_order_ref", "=", order.number]])
    client.call("sale.order", "unlink", stale)  # rejouable : on repart sans ce devis
    first = odoo_orders.create_order(client, order)
    again = odoo_orders.create_order(client, order)
    assert first[1] is True
    assert again == (first[0], False)
    assert count(client, order.number) == 1

    row = client.call("sale.order", "read", [first[0]], fields=["state", "origin", "order_line"])[0]
    assert (row["state"], row["origin"]) == ("draft", "EDIFACT 3000000000021/CMD-2026-0117")
    lines = client.call(
        "sale.order.line", "read", row["order_line"], fields=["product_uom_qty", "price_unit"]
    )
    assert [(Decimal(str(x["product_uom_qty"])), Decimal(str(x["price_unit"]))) for x in lines] == [
        (Decimal("12"), Decimal("18.5")),
        (Decimal("3.5"), Decimal("4.2")),
    ]


def refused(client, order, message):
    with pytest.raises(PermanentError, match=message):
        odoo_orders.create_order(client, order)
    assert count(client, order.number) == 0, "une commande refusée ne laisse rien dans Odoo"


def test_unknown_article_refuses_the_whole_order(client):
    bad = OrderLine("2", "3000000000120", Decimal("1"), UNIT, Decimal("1"))
    order = make()
    refused(client, replace(order, lines=[order.lines[0], bad]), "0 article")


def test_price_gap_is_not_arbitrated(client):
    order = make()
    cheap = replace(order.lines[0], price=Decimal("17.00"))
    refused(client, replace(order, lines=[cheap]), "prix catalogue")


def test_unit_is_not_converted(client):
    order = make()
    in_kg = replace(order.lines[0], uom_xmlid=KGM)
    refused(client, replace(order, lines=[in_kg]), "conversion non faite")


def test_unknown_customer_is_refused(client):
    refused(client, make(buyer_gln="3000000000038"), "0 client")


def test_currency_must_match_the_customer_pricelist(client):
    refused(client, make(currency="USD"), "devise USD")


def test_pricelist_with_rules_cannot_be_compared(client):
    partner = client.call("res.partner", "search", [["ref", "=", GLN]])[0]
    pricelist = client.call("res.partner", "read", [partner], fields=["property_product_pricelist"])
    pid = pricelist[0]["property_product_pricelist"][0]
    item = client.call(
        "product.pricelist.item",
        "create",
        {
            "pricelist_id": pid,
            "applied_on": "3_global",
            "compute_price": "percentage",
            "percent_price": 10,
        },
    )
    try:
        refused(client, make(), "a des règles")
    finally:
        client.call("product.pricelist.item", "unlink", [item])


def test_a_quotation_typed_by_hand_is_not_mistaken_for_a_replay(client):
    order = make()
    partner = client.call("res.partner", "search", [["ref", "=", GLN]])[0]
    client.call("sale.order", "create", {"partner_id": partner, "client_order_ref": order.number})
    with pytest.raises(PermanentError, match="sans venir du hub"):
        odoo_orders.create_order(client, order)
    assert count(client, order.number) == 1


def test_two_customers_with_the_same_gln_are_refused(client):
    twins = [
        client.call(
            "res.partner",
            "create",
            {"name": f"Jumeau {i}", "is_company": True, "ref": "3000000000045"},
        )
        for i in (1, 2)
    ]
    try:
        refused(client, make(buyer_gln="3000000000045"), "2 client")
    finally:
        client.call("res.partner", "unlink", twins)
