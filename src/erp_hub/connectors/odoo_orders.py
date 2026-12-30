"""Création d'un devis ``sale.order`` dans Odoo 18 à partir d'une commande EDIFACT.

Rejouable : la commande est retrouvée par (client, référence client) avant toute création. Le
devis n'est jamais confirmé (c'est une décision commerciale). Rien n'est deviné : client, article,
unité, devise et prix doivent correspondre à ce qui est dans Odoo, sinon ``PermanentError``.
Ces appels sont des appels réseau : à ne jamais faire dans une transaction PostgreSQL.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ..errors import PermanentError
from .edifact_orders import Order
from .odoo import OdooClient

# Le client est retrouvé par sa référence interne (res.partner.ref) = son GLN : hypothèse à
# confirmer avec chaque ERP réel (voir docs/mapping-orders.md).
PARTNER_FIELD = "ref"
PRODUCT_FIELD = "barcode"


def marker(order: Order) -> str:
    """Écrit dans ``origin`` : distingue un devis créé par le hub d'une saisie manuelle."""
    return f"EDIFACT {order.sender}/{order.number}"


def create_order(client: OdooClient, order: Order) -> tuple[int, bool]:
    """Retourne (id du devis, créé maintenant ?). Deuxième appel identique : (même id, False)."""
    partner = _partner(client, order)
    found = client.call(
        "sale.order",
        "search_read",
        [["partner_id", "=", partner], ["client_order_ref", "=", order.number]],
        fields=["origin"],
        context={"active_test": False},
    )
    if found:
        if len(found) == 1 and found[0]["origin"] == marker(order):
            return int(found[0]["id"]), False
        raise PermanentError(
            f"commande {order.number} : un devis de même référence client existe déjà dans Odoo "
            "sans venir du hub (saisie manuelle ?) : vérifier avant de relancer"
        )
    _check_currency(client, partner, order)
    lines = [(0, 0, _line(client, ln, order)) for ln in order.lines]
    new = client.call(
        "sale.order",
        "create",
        {
            "partner_id": partner,
            "client_order_ref": order.number,
            "origin": marker(order),
            "date_order": f"{order.date} 00:00:00",
            "order_line": lines,
        },
    )
    return int(new), True


def _partner(client: OdooClient, order: Order) -> int:
    found = client.call(
        "res.partner", "search", [[PARTNER_FIELD, "=", order.buyer_gln], ["is_company", "=", True]]
    )
    if len(found) != 1:
        raise PermanentError(
            f"commande {order.number} : {len(found)} client(s) Odoo avec {PARTNER_FIELD} = "
            f"{order.buyer_gln} (GLN de l'acheteur), un seul est attendu"
        )
    return int(found[0])


def _check_currency(client: OdooClient, partner: int, order: Order) -> None:
    rows = client.call("res.partner", "read", [partner], fields=["property_product_pricelist"])
    pricelist = rows[0]["property_product_pricelist"]
    if not pricelist:
        raise PermanentError(f"commande {order.number} : le client n'a pas de liste de prix")
    info = client.call("product.pricelist", "read", [pricelist[0]], fields=["currency_id"])[0]
    if info["currency_id"][1] != order.currency:
        raise PermanentError(
            f"commande {order.number} : devise {order.currency}, mais la liste de prix du client "
            f"« {pricelist[1]} » est en {info['currency_id'][1]}"
        )
    if client.call("product.pricelist.item", "search_count", [["pricelist_id", "=", pricelist[0]]]):
        raise PermanentError(
            f"commande {order.number} : la liste de prix « {pricelist[1]} » a des règles, "
            "le prix attendu ne peut pas être évalué : comparaison impossible"
        )


def _line(client: OdooClient, ln: Any, order: Order) -> dict[str, Any]:
    where = f"commande {order.number}, ligne {ln.position}"
    ids = client.call("product.product", "search", [[PRODUCT_FIELD, "=", ln.ean]])
    if len(ids) != 1:
        raise PermanentError(
            f"{where} : {len(ids)} article(s) Odoo avec le code-barres {ln.ean}, un seul attendu"
        )
    product = client.call("product.product", "read", ids, fields=["lst_price", "uom_id"])[0]
    xid = client.call("uom.uom", "get_external_id", [product["uom_id"][0]])
    if xid.get(str(product["uom_id"][0])) != ln.uom_xmlid:
        raise PermanentError(
            f"{where} : unité de la commande {ln.uom_xmlid}, unité de l'article "
            f"« {product['uom_id'][1]} » : conversion non faite"
        )
    catalogue = Decimal(str(product["lst_price"]))
    if catalogue != ln.price:
        raise PermanentError(
            f"{where} : prix commandé {ln.price}, prix catalogue {catalogue} : écart non arbitré"
        )
    return {
        "product_id": ids[0],
        "product_uom_qty": str(ln.quantity),
        "price_unit": str(ln.price),
    }
