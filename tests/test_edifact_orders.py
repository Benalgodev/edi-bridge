"""ORDERS D96A fictifs : lecture et refus (sans Odoo). La création dans Odoo : tests/e2e."""

import re
from decimal import Decimal
from pathlib import Path

import pytest

from erp_hub.connectors import edifact_invoic, edifact_orders
from erp_hub.connectors.edifact_errors import StructureError
from erp_hub.errors import PermanentError

SAMPLE = Path(__file__).parent.parent / "samples" / "orders_d96a_fictif.edi"


@pytest.fixture
def edi():
    return edifact_invoic.decode(SAMPLE.read_bytes())


def order_of(text):
    ((_, payload),) = edifact_orders.parse(text)
    return edifact_orders.to_order(payload)


def edit(text, old, new):
    assert text.count(old) == 1, old
    text = text.replace(old, new, 1)
    delta = new.count("'") - old.count("'")
    return re.sub(r"UNT\+(\d+)\+", lambda m: f"UNT+{int(m.group(1)) + delta}+", text, count=1)


def test_sample_is_read(edi):
    ((key, payload),) = edifact_orders.parse(edi)
    assert key == "3000000000021/CMD-2026-0117"
    order = edifact_orders.to_order(payload)
    assert (order.number, str(order.date), order.currency) == ("CMD-2026-0117", "2026-12-15", "EUR")
    assert order.buyer_gln == "3000000000021"
    assert [(x.ean, x.quantity, x.uom_xmlid, x.price) for x in order.lines] == [
        ("3000000000106", Decimal("12"), "uom.product_uom_unit", Decimal("18.50")),
        ("3000000000113", Decimal("3.5"), "uom.product_uom_kgm", Decimal("4.20")),
    ]


def test_an_invoice_is_not_an_order():
    text = Path(__file__).parent.parent / "samples" / "invoic_d96a_fictif.edi"
    with pytest.raises(StructureError, match="seul ORDERS D96A"):
        edifact_orders.parse(edifact_invoic.decode(text.read_bytes()))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("BGM+220+", "BGM+221+", "type BGM"),
        ("CMD-2026-0117+9", "CMD-2026-0117+5", "fonction"),
        ("CMD-2026-0117+9'", "CMD-2026-0117+9'\nALC+A'", "ALC"),
        ("NAD+BY+3000000000021::9", "NAD+BY+3000000000022::9", "pas un GLN"),
        ("NAD+BY+3000000000021::9", "NAD+BY+3000000000021::91", "pas un GLN"),
        (
            "NAD+SU+3000000000014::9'",
            "NAD+SU+3000000000014::9'\nNAD+BY+3000000000021::9",
            "2 NAD+BY",
        ),
        (
            "NAD+SU+3000000000014::9'",
            "NAD+SU+3000000000014::9'\nNAD+DP+3000000000038::9",
            "livraison",
        ),
        ("DTM+137:20261215:102'\n", "", "DTM+137"),
        ("DTM+137:20261215:102", "DTM+137:20261215:203", "DTM+137"),
        ("DTM+137:20261215", "DTM+137:20261345", "invalide"),
        ("CUX+2:EUR:9", "CUX+2:EUR:4", "CUX+2"),
        ("3000000000106:EN", "3000000000107:EN", "EAN valide"),
        ("3000000000106:EN", "3000000000106:SA", "code article EAN"),
        ("QTY+21:12:PCE", "QTY+21:0:PCE", "non positive"),
        ("QTY+21:12:PCE", "QTY+21:douze:PCE", "pas un nombre"),
        ("QTY+21:12:PCE", "QTY+21:12", "unité"),
        ("QTY+21:12:PCE", "QTY+21:12:BX", "unité"),
        ("QTY+21:12:PCE", "QTY+21:12:PCE'\nQTY+21:1:PCE", "un seul QTY+21"),
        ("PRI+AAA:18.50'\n", "", "PRI+AAA"),
        ("PRI+AAA:18.50", "PRI+AAB:18.50", "PRI+AAA"),
        ("PRI+AAA:18.50", "PRI+AAA:18.50:CT::10", "base de prix"),
        ("PRI+AAA:18.50", "PRI+AAA:-1", "négatif"),
    ],
)
def test_refuses_instead_of_guessing(edi, old, new, message):
    text = edit(edi, old, new)
    with pytest.raises(PermanentError, match=re.escape(message)):
        order_of(text)


def test_duplicate_position_is_refused(edi):
    text = edit(edi, "LIN+2++", "LIN+1++")
    with pytest.raises(PermanentError, match="en double"):
        order_of(text)


@pytest.mark.parametrize(
    ("code", "ok"),
    [
        ("3000000000106", True),
        ("3000000000107", False),
        ("40170725", True),
        ("4017072", False),
        ("30000000001O6", False),
        ("", False),
    ],
)
def test_ean_check_digit(code, ok):
    assert edifact_orders.ean_is_valid(code) is ok
