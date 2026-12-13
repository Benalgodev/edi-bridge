from datetime import date
from decimal import Decimal as D

import pytest

from edi_bridge import Address, AllowanceCharge, Invoice, Line, Party


def make_invoice(**kwargs):
    party = Party("Société Fictive", Address("FR"))
    return Invoice("F-001", date(2026, 12, 1), party, party, **kwargs)


def line(quantity, price, rate="20", category="S", **kwargs):
    return Line("1", "Article", D(quantity), D(price), category, D(rate), **kwargs)


def test_line_net_amount_uses_base_quantity_and_rounds_half_up():
    assert line("1", "0.125").net_amount == D("0.13")
    assert line("250", "12.00", base_quantity=D(100)).net_amount == D("30.00")


def test_line_net_amount_keeps_declared_value():
    assert line("2", "10", declared_net_amount=D("19.99")).net_amount == D("19.99")


def test_line_rejects_null_base_quantity():
    with pytest.raises(ValueError, match="BT-149"):
        line("1", "1", base_quantity=D(0))


def test_vat_breakdown_and_totals():
    invoice = make_invoice(
        lines=[line("10", "10"), line("4", "25", rate="5.5"), line("1", "50", rate="20.00")],
        allowances_charges=[
            AllowanceCharge(D(10), "S", D(20)),
            AllowanceCharge(D(5), "S", D("5.5"), is_charge=True),
        ],
        paid_amount=D(100),
    )
    assert [(v.rate, v.taxable_amount, v.tax_amount) for v in invoice.vat_breakdown] == [
        (D(20), D("140.00"), D("28.00")),
        (D("5.5"), D("105.00"), D("5.78")),
    ]
    assert invoice.line_total == D("250.00")
    assert invoice.allowance_total == D("10.00")
    assert invoice.charge_total == D("5.00")
    assert invoice.tax_exclusive_amount == D("245.00")
    assert invoice.tax_amount == D("33.78")
    assert invoice.tax_inclusive_amount == D("278.78")
    assert invoice.amount_due == D("178.78")


def test_vat_is_rounded_per_category_not_per_line():
    invoice = make_invoice(lines=[line("1", "0.03"), line("1", "0.03")])
    assert invoice.tax_amount == D("0.01")


def test_category_without_rate_and_exemption_reason():
    invoice = make_invoice(
        lines=[Line("1", "Hors champ", D(1), D(80), "O")],
        exemption_reasons={"O": "Hors champ de la TVA"},
    )
    (vat,) = invoice.vat_breakdown
    assert (vat.rate, vat.tax_amount) == (None, D("0.00"))
    assert vat.exemption_reason == "Hors champ de la TVA"
