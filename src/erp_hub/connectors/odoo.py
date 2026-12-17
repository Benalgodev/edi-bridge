"""Connecteur Odoo 18 : collecte des factures comptabilisées et retour de statut.

JSON-RPC plutôt que XML-RPC : les montants sont relus en ``Decimal`` sans passer par un
flottant, et ``get_external_id`` (clés entières) n'est pas sérialisable en XML-RPC.
"""

from __future__ import annotations

import itertools
import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from html import unescape
from typing import Any

from einvoice_core import Invoice, InvoiceLine, Party, VatCategory, compute_totals

from ..errors import PermanentError, TransientError

SOURCE = "odoo"
# Odoo date une écriture au début de sa transaction, mais elle n'est visible qu'à son commit :
# une facture peut apparaître « dans le passé ». On relit donc une fenêtre déjà vue ;
# l'ingestion idempotente absorbe les doublons.
OVERLAP = timedelta(minutes=10)
PAGE = 100
CENT = Decimal("0.01")

# Identifiants externes Odoo (stables, indépendants de la langue) → UN/ECE Rec. 20.
UNITS = {
    "uom.product_uom_unit": "C62",
    "uom.product_uom_dozen": "DZN",
    "uom.product_uom_day": "DAY",
    "uom.product_uom_hour": "HUR",
    "uom.product_uom_kgm": "KGM",
    "uom.product_uom_gram": "GRM",
    "uom.product_uom_ton": "TNE",
    "uom.product_uom_meter": "MTR",
    "uom.product_uom_km": "KMT",
    "uom.uom_square_meter": "MTK",
    "uom.product_uom_cubic_meter": "MTQ",
    "uom.product_uom_litre": "LTR",
    "uom.product_uom_kwh": "KWH",
}


class OdooClient:
    def __init__(self, url: str, db: str, login: str, password: str, timeout: float = 120):
        self.url, self.db, self.password, self.timeout = url.rstrip("/"), db, password, timeout
        self._ids = itertools.count(1)
        self.uid = self._rpc("common", "authenticate", db, login, password, {})
        if not self.uid:
            raise PermanentError(f"Odoo refuse l'utilisateur {login} sur la base {db}")

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        return self._rpc(
            "object", "execute_kw", self.db, self.uid, self.password, model, method, args, kwargs
        )

    def _rpc(self, service: str, method: str, *args: Any) -> Any:
        body = {
            "jsonrpc": "2.0",
            "method": "call",
            "id": next(self._ids),
            "params": {"service": service, "method": method, "args": args},
        }
        request = urllib.request.Request(
            f"{self.url}/jsonrpc",
            json.dumps(body, default=str).encode(),
            {"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                answer = json.load(response, parse_float=Decimal)
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as exc:
            raise TransientError(f"Odoo injoignable : {exc}") from exc
        if error := answer.get("error"):
            # Odoo répond HTTP 200 même en erreur : c'est le type d'exception qui renseigne.
            data = error.get("data", {})
            text = f"{data.get('name')} : {data.get('message')}"
            if "psycopg2" in str(data.get("name")):  # conflit de sérialisation, base occupée
                raise TransientError(text)
            raise PermanentError(text)
        return answer.get("result")


def fetch(
    client: OdooClient, since: str | None, also: Sequence[int] = ()
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Produit (clé métier, write_date, contenu) pour chaque facture client comptabilisée.

    ``also`` : factures à relire quoi qu'il arrive. Corriger un client ne modifie pas la
    ``write_date`` de ses factures, donc le curseur seul ne verrait pas la correction.
    """
    start = "1970-01-01 00:00:00"
    if since:
        start = str(datetime.fromisoformat(since) - OVERLAP)
    last_id = 0
    while True:
        # Pagination par id, pas par write_date : Odoo stocke des microsecondes mais renvoie des
        # secondes, donc « write_date > dernière vue » resservirait sans fin la même page.
        domain = [
            ["state", "=", "posted"],
            ["move_type", "in", ["out_invoice", "out_refund"]],
            ["id", ">", last_id],
            "|",
            ["write_date", ">=", start],
            ["id", "in", list(also)],
        ]
        moves = client.call(
            "account.move",
            "search_read",
            domain,
            order="id",
            limit=PAGE,
            fields=[
                "name",
                "move_type",
                "invoice_date",
                "invoice_date_due",
                "currency_id",
                "company_id",
                "commercial_partner_id",
                "invoice_line_ids",
                "amount_untaxed",
                "amount_tax",
                "amount_total",
                "write_date",
            ],
        )
        if not moves:
            return
        yield from _expand(client, moves)
        last_id = moves[-1]["id"]


def _expand(
    client: OdooClient, moves: list[dict[str, Any]]
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Complète une page en lectures groupées (et non une requête par facture)."""

    def read(model: str, ids: set[int], fields: list[str]) -> dict[int, dict[str, Any]]:
        return {r["id"]: r for r in client.call(model, "read", sorted(ids), fields=fields)}

    lines = read(
        "account.move.line",
        {i for m in moves for i in m["invoice_line_ids"]},
        [
            "display_type",
            "name",
            "quantity",
            "price_unit",
            "discount",
            "price_subtotal",
            "product_uom_id",
            "tax_ids",
        ],
    )
    companies = read("res.company", {m["company_id"][0] for m in moves}, ["partner_id"])
    partners = read(
        "res.partner",
        {m["commercial_partner_id"][0] for m in moves}
        | {c["partner_id"][0] for c in companies.values()},
        ["name", "vat", "company_registry", "country_code"],
    )
    taxes = read(
        "account.tax",
        {t for ln in lines.values() for t in ln["tax_ids"]},
        ["name", "amount", "amount_type", "price_include", "invoice_legal_notes"],
    )
    tax_xid = client.call("account.tax", "get_external_id", sorted(taxes)) if taxes else {}
    units = {ln["product_uom_id"][0] for ln in lines.values() if ln["product_uom_id"]}
    unit_xid = client.call("uom.uom", "get_external_id", sorted(units)) if units else {}

    for move in moves:
        payload = {
            "id": move["id"],
            "number": move["name"],
            "type": move["move_type"],
            "date": move["invoice_date"],
            "due": move["invoice_date_due"] or None,
            "currency": move["currency_id"][1],
            "seller": _party(partners[companies[move["company_id"][0]]["partner_id"][0]]),
            "buyer": _party(partners[move["commercial_partner_id"][0]]),
            "untaxed": str(move["amount_untaxed"]),
            "tax": str(move["amount_tax"]),
            "total": str(move["amount_total"]),
            "lines": [
                {
                    "id": ln["id"],
                    "name": ln["name"] or "",
                    "qty": str(ln["quantity"]),
                    "price": str(ln["price_unit"]),
                    "subtotal": str(ln["price_subtotal"]),
                    "unit": unit_xid.get(str(ln["product_uom_id"][0]))
                    if ln["product_uom_id"]
                    else None,
                    "taxes": [
                        {
                            "xid": tax_xid.get(str(t), ""),
                            "name": taxes[t]["name"],
                            "rate": str(taxes[t]["amount"]),
                            "kind": taxes[t]["amount_type"],
                            "included": taxes[t]["price_include"],
                            "note": _plain(taxes[t]["invoice_legal_notes"]),
                        }
                        for t in ln["tax_ids"]
                    ],
                }
                for ln in (lines[i] for i in move["invoice_line_ids"])
                if ln["display_type"] == "product"
            ],
        }
        yield f"{move['company_id'][0]}:{move['name']}", move["write_date"], payload


def _plain(html: Any) -> str:
    """Mention légale d'une taxe : Odoo la stocke en HTML."""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html or "")).split())


def _party(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": p["name"],
        "vat": p["vat"] or None,
        "registry": p["company_registry"] or None,
        "country": p["country_code"] or None,
    }


# --- Correspondance Odoo → EN 16931 ------------------------------------------------------


def to_invoice(p: dict[str, Any]) -> Invoice:
    """Traduit sans deviner : toute donnée non prévue lève ``PermanentError``."""
    reasons: dict[VatCategory, str] = {}
    lines = [_line(i, ln, reasons) for i, ln in enumerate(p["lines"], 1)]
    if not lines:
        raise PermanentError("facture sans ligne de produit")
    invoice = Invoice(
        number=p["number"],
        issue_date=date.fromisoformat(p["date"]),
        type_code="381" if p["type"] == "out_refund" else "380",
        currency=p["currency"],
        seller=_to_party(p["seller"], "vendeur"),
        buyer=_to_party(p["buyer"], "acheteur"),
        lines=lines,
        exemption_reasons=reasons,
        due_date=date.fromisoformat(p["due"]) if p["due"] else None,
    )
    _check_totals(invoice, p)
    return invoice


def _to_party(p: dict[str, Any], role: str) -> Party:
    if not p["country"]:
        raise PermanentError(f"pays manquant sur la fiche {role} « {p['name']} »")
    registry = "".join(str(p["registry"] or "").split())
    siren = registry[:9] if p["country"] == "FR" and len(registry) in (9, 14) else None
    return Party(p["name"], p["vat"], siren, p["country"])


def _line(index: int, ln: dict[str, Any], reasons: dict[VatCategory, str]) -> InvoiceLine:
    where = f"ligne {index} « {ln['name']} »"
    if len(ln["taxes"]) != 1:
        raise PermanentError(f"{where} : {len(ln['taxes'])} taxes, une seule attendue")
    category, rate, reason = vat_of(ln["taxes"][0], where)
    if reason:
        reasons[category] = reason
    unit = UNITS.get(ln["unit"] or "uom.product_uom_unit")
    if unit is None:
        raise PermanentError(f"{where} : unité Odoo {ln['unit']} sans équivalent Rec. 20")
    qty, price, subtotal = Decimal(ln["qty"]), Decimal(ln["price"]), Decimal(ln["subtotal"])
    gross = (qty * price).quantize(CENT, ROUND_HALF_UP)
    if not ln["taxes"][0]["included"] and gross >= subtotal >= 0:
        return InvoiceLine(
            str(index),
            qty,
            price,
            category,
            rate,
            ln["name"],
            unit_code=unit,
            line_allowances=gross - subtotal,
        )
    # Prix saisi TTC : le prix net se déduit du sous-total, seule valeur HT garantie par Odoo.
    if not qty:
        raise PermanentError(f"{where} : quantité nulle")
    net = (subtotal / qty).quantize(Decimal("0.000001"), ROUND_HALF_UP)
    if (net * qty).quantize(CENT, ROUND_HALF_UP) != subtotal:
        raise PermanentError(f"{where} : prix net non représentable pour {subtotal}")
    return InvoiceLine(str(index), qty, net, category, rate, ln["name"], unit_code=unit)


def vat_of(tax: dict[str, Any], where: str) -> tuple[VatCategory, Decimal, str | None]:
    """Catégorie EN 16931 d'une taxe. À 0 %, le taux ne suffit pas : la nature est requise."""
    rate = Decimal(tax["rate"])
    if tax["kind"] != "percent":
        raise PermanentError(f"{where} : taxe « {tax['name']} » de type {tax['kind']} non gérée")
    if rate > 0:
        return VatCategory.STANDARD, rate, None
    label = f"{where} : taxe « {tax['name']} » à 0 %"
    # account.<société>_<identifiant du plan comptable>
    known = ZERO_RATED.get(tax["xid"].partition("_")[2])
    if known is None:
        raise PermanentError(f"{label}, catégorie de TVA non gérée ({tax['xid'] or 'taxe maison'})")
    category, default = known
    reason = tax["note"] or default
    if not reason:
        raise PermanentError(f"{label}, mention légale à renseigner sur la taxe dans Odoo")
    return category, Decimal(0), reason


# Taxes du plan comptable français à 0 %. Les livraisons intracommunautaires (catégorie K) et les
# services à l'export manquent volontairement : il leur faut des données que le hub n'a pas encore.
ZERO_RATED: dict[str, tuple[VatCategory, str]] = {
    "tva_sale_good_0": (VatCategory.EXEMPT, ""),  # le motif dépend de l'activité
    "tva_sale_service_0": (VatCategory.EXEMPT, ""),
    "tva_sale_good_export_0": (VatCategory.EXPORT, "Exonération de TVA, article 262 I du CGI"),
}


def _check_totals(invoice: Invoice, p: dict[str, Any]) -> None:
    """La facture légale est celle d'Odoo : au moindre centime d'écart, on n'envoie pas."""
    totals = compute_totals(invoice)
    for label, ours, theirs in (
        ("HT", totals.tax_exclusive, p["untaxed"]),
        ("TVA", totals.tax_total, p["tax"]),
        ("TTC", totals.tax_inclusive, p["total"]),
    ):
        if ours != Decimal(theirs):
            raise PermanentError(
                f"total {label} : {theirs} dans Odoo, {ours} selon l'EN 16931 "
                "(vérifier l'arrondi de TVA : par ligne ou global)"
            )


# --- Retour vers Odoo --------------------------------------------------------------------


def write_back(client: OdooClient, move_id: int, marker: str, text: str) -> bool:
    """Note le statut dans le fil de la facture. Rejouable : le marqueur évite la répétition."""
    if client.call(
        "mail.message",
        "search_count",
        [["model", "=", "account.move"], ["res_id", "=", move_id], ["body", "ilike", marker]],
    ):
        return False
    client.call("account.move", "message_post", [move_id], body=f"{text} [{marker}]")
    return True
