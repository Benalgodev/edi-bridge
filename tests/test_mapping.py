from decimal import ROUND_HALF_UP, Decimal

import pytest
from einvoice_core import VatCategory, compute_totals, read_ubl, write_ubl
from hypothesis import given
from hypothesis import strategies as st

from erp_hub.connectors.odoo import to_invoice, vat_of
from erp_hub.errors import PermanentError

from .conftest import payload

CENT = Decimal("0.01")
BASE = payload()
TAX = BASE["lines"][0]["taxes"][0]


def line(**changes):
    return {**BASE["lines"][0], **changes}


def test_parties_lines_and_unit():
    inv = to_invoice(payload(lines=[line(unit="uom.product_uom_hour")]))
    assert (inv.seller.siren, inv.buyer.siren) == ("000000018", "000000026")
    assert inv.lines[0].unit_code == "HUR"
    assert to_invoice(payload(type="out_refund")).type_code == "381"


cents = st.decimals("0.01", "9999.99", places=2)


@given(
    st.lists(
        st.tuples(cents, cents, st.integers(0, 60), st.sampled_from(["20", "10", "5.5"])),
        min_size=1,
        max_size=8,
    )
)
def test_any_globally_rounded_invoice_survives_the_trip(rows):
    """Propriété : HT, TVA et TTC d'Odoo se retrouvent au centime dans l'UBL relu."""
    lines, bases = [], {}
    for qty, price, discount, rate in rows:
        subtotal = (qty * price * (100 - discount) / 100).quantize(CENT, ROUND_HALF_UP)
        bases[rate] = bases.get(rate, Decimal(0)) + subtotal
        lines.append(
            line(
                qty=str(qty),
                price=str(price),
                subtotal=str(subtotal),
                taxes=[{**TAX, "rate": rate}],
            )
        )
    untaxed = sum(bases.values())
    tax = sum((b * Decimal(r) / 100).quantize(CENT, ROUND_HALF_UP) for r, b in bases.items())
    inv = to_invoice(
        payload(lines=lines, untaxed=str(untaxed), tax=str(tax), total=str(untaxed + tax))
    )
    totals = compute_totals(read_ubl(write_ubl(inv)))
    assert (totals.tax_exclusive, totals.tax_total) == (untaxed, tax)


def test_tax_included_price_uses_the_net_subtotal():
    included = line(qty="1.0", price="49.99", subtotal="41.66", taxes=[{**TAX, "included": True}])
    inv = to_invoice(payload(lines=[included], untaxed="41.66", tax="8.33", total="49.99"))
    assert inv.lines[0].unit_price == Decimal("41.66")


def test_export_and_exemption_need_a_reason():
    export = {**TAX, "rate": "0.0", "xid": "account.1_tva_sale_good_export_0"}
    exempt = {**TAX, "rate": "0.0", "xid": "account.1_tva_sale_good_0"}
    assert vat_of(export, "l")[0] is VatCategory.EXPORT
    assert vat_of({**exempt, "note": "Article 261 du CGI"}, "l")[2] == "Article 261 du CGI"
    with pytest.raises(PermanentError, match="mention légale"):
        vat_of(exempt, "l")


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"tax": "20.01", "total": "120.01"}, "total TVA : 20.01 dans Odoo, 20.00"),
        ({"buyer": {**BASE["buyer"], "country": None}}, "pays manquant sur la fiche acheteur"),
        ({"lines": []}, "sans ligne"),
        ({"lines": [line(taxes=[])]}, "0 taxes"),
        ({"lines": [line(unit="uom.product_uom_gal")]}, "sans équivalent Rec. 20"),
        ({"lines": [line(taxes=[{**TAX, "rate": "0.0", "xid": ""}])]}, "taxe maison"),
    ],
)
def test_unexpected_data_is_refused_not_guessed(changes, message):
    with pytest.raises(PermanentError, match=message):
        to_invoice(payload(**changes))
