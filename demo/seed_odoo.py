"""Prépare un Odoo vierge : société française fictive, clients et factures de démonstration.

La base doit avoir été créée avec ``-i base`` seulement.

Usage : ODOO_URL=… python demo/seed_odoo.py   (rejouable : ne crée rien deux fois)
"""

from __future__ import annotations

import os
from typing import Any

from erp_hub.connectors.odoo import OdooClient

SELLER = {
    "name": "Menuiserie Fictive Valombre",
    "vat": "FR66000000018",
    "company_registry": "00000001800011",
    "street": "12 rue des Copeaux",
    "zip": "44000",
    "city": "Nantes",
}


def client() -> OdooClient:
    env = os.environ
    return OdooClient(
        env.get("ODOO_URL", "http://localhost:8069"),
        env.get("ODOO_DB", "demo"),
        env.get("ODOO_LOGIN", "admin"),
        env.get("ODOO_PASSWORD", "admin"),
    )


def prepare(c: OdooClient) -> None:
    """Le pays d'abord, la comptabilité ensuite : le plan comptable dépend du pays."""
    domain = [["name", "=", "l10n_fr_account"], ["state", "!=", "installed"]]
    module = c.call("ir.module.module", "search", domain)
    if module:
        france = c.call("res.country", "search", [["code", "=", "FR"]])[0]
        c.call("res.company", "write", [1], {**SELLER, "country_id": france})
        c.call("ir.module.module", "button_immediate_install", module)


def partner(c: OdooClient, name: str, country: str = "FR", **values: Any) -> int:
    found = c.call("res.partner", "search", [["name", "=", name]])
    if found:
        return int(found[0])
    code = c.call("res.country", "search", [["code", "=", country]])[0]
    return int(
        c.call(
            "res.partner",
            "create",
            {"name": name, "country_id": code, "is_company": True, **values},
        )
    )


def tax(c: OdooClient, name: str) -> int:
    domain = [["name", "=", name], ["type_tax_use", "=", "sale"], ["active", "in", [True, False]]]
    tax_id = int(c.call("account.tax", "search", domain)[0])
    c.call("account.tax", "write", [tax_id], {"active": True})
    return tax_id


def invoice(
    c: OdooClient, ref: str, buyer: int, lines: list[dict[str, Any]], kind: str = "out_invoice"
) -> int:
    """Crée et comptabilise une facture, repérée par sa référence."""
    found = c.call("account.move", "search", [["ref", "=", ref], ["state", "=", "posted"]])
    if found:
        return int(found[0])
    move = int(
        c.call(
            "account.move",
            "create",
            {
                "move_type": kind,
                "partner_id": buyer,
                "ref": ref,
                "invoice_date": "2026-12-14",
                "invoice_line_ids": [[0, 0, line] for line in lines],
            },
        )
    )
    c.call("account.move", "action_post", [move])
    return move


def unit(c: OdooClient, xid: str) -> int:
    module, name = xid.split(".")
    return int(
        c.call(
            "ir.model.data",
            "search_read",
            [["module", "=", module], ["name", "=", name]],
            fields=["res_id"],
        )[0]["res_id"]
    )


def line(name: str, qty: float, price: float, tax_id: int, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "quantity": qty,
        "price_unit": price,
        "tax_ids": [[6, 0, [tax_id]]],
        **extra,
    }


def main() -> None:
    c = client()
    prepare(c)
    # Arrondi global : avec l'arrondi par ligne (défaut d'Odoo), DEMO-1 s'écarte d'un centime.
    c.call("res.company", "write", [1], {"tax_calculation_rounding_method": "round_globally"})
    t20, t10, ttc, export = (tax(c, n) for n in ("20% G", "10% G", "20% G INC", "0% EX G"))
    hour = unit(c, "uom.product_uom_hour")
    hotel = partner(
        c, "Hôtel Imaginaire des Quais", vat="FR90000000026", company_registry="00000002600011"
    )
    shop = partner(c, "Boutique Inventée", vat="FR17000000034", company_registry="000000034")
    swiss = partner(c, "Chalet Imaginé SA", "CH")
    nowhere = int(
        (
            c.call("res.partner", "search", [["name", "=", "Client sans pays"]])
            or [c.call("res.partner", "create", {"name": "Client sans pays"})]
        )[0]
    )
    invoice(
        c,
        "DEMO-1",
        hotel,
        [
            line("Porte en chêne massif", 4, 689.90, t20, discount=5),
            line("Poignée laiton", 37, 3.33, t20),
            line("Pose en rénovation", 12, 48.35, t10, product_uom_id=hour),
        ],
    )
    # Prix TTC : 3 x 49,99 € ne se décompose pas au centime, le hub doit bloquer.
    invoice(c, "DEMO-2", shop, [line("Étagère", 3, 49.99, ttc)])
    invoice(c, "DEMO-3", swiss, [line("Table en noyer", 1, 1890, export)])
    invoice(c, "DEMO-4", shop, [line("Retour d'une étagère", 1, 49.99, ttc)], "out_refund")
    invoice(c, "DEMO-5", shop, [line("Commande inconnue REFUS", 1, 100, t20)])
    invoice(c, "DEMO-6", nowhere, [line("Tabouret", 2, 35, t20)])
    print("Odoo prêt : 6 factures de démonstration")


if __name__ == "__main__":
    main()
