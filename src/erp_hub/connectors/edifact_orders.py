"""Connecteur EDIFACT : commandes ORDERS D96A (sous-ensemble EANCOM) vers une commande neutre.

Même découpe que pour INVOIC : ``parse`` contrôle l'enveloppe et ne garde que des chaînes ;
``to_order`` interprète et lève ``PermanentError`` dès qu'une donnée manque ou est ambiguë.
La création dans Odoo est dans ``odoo_orders.py``. Fichiers de test fictifs ; voir
``docs/mapping-orders.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from ..errors import PermanentError
from .edifact import Message, parse_interchange
from .edifact_errors import StructureError
from .edifact_invoic import decode as decode

SOURCE = "edifact-orders"

# BGM 1001 : 220 = commande. BGM 1225 : 9 = original (une copie ou un doublon n'est pas rejoué).
ORDER_CODE, ORIGINAL = "220", "9"
# NAD 3035 ; l'identifiant (3039) doit être un GLN : agence de codification 9 (GS1).
BUYER_ROLE, SUPPLIER_ROLE, DELIVERY_ROLE = "BY", "SU", "DP"
GS1 = "9"
# DTM 2005 = 137 : date du document, format 102 (AAAAMMJJ) seul.
DOCUMENT_DATE, DATE_FORMAT = "137", "102"
# QTY 6063 = 21 : quantité commandée. PRI 5125 = AAA : prix net unitaire.
ORDERED_QTY, NET_PRICE = "21", "AAA"
# UN/ECE Rec. 20 → identifiant externe Odoo de l'unité de mesure (table explicite).
UNITS = {
    "PCE": "uom.product_uom_unit",
    "KGM": "uom.product_uom_kgm",
    "LTR": "uom.product_uom_litre",
    "MTR": "uom.product_uom_meter",
    "HUR": "uom.product_uom_hour",
    "DAY": "uom.product_uom_day",
}


@dataclass(frozen=True)
class OrderLine:
    position: str
    ean: str
    quantity: Decimal
    uom_xmlid: str
    price: Decimal


@dataclass(frozen=True)
class Order:
    number: str
    sender: str
    date: date
    currency: str
    buyer_gln: str
    lines: list[OrderLine]


# --- Lecture -----------------------------------------------------------------------------


def parse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    """Lit un échange ORDERS : une liste de (clé métier, charge utile) par message.

    La clé est « expéditeur de l'échange/numéro de commande », comme pour INVOIC.
    """
    ich = parse_interchange(raw)
    out = []
    for n, msg in enumerate(ich.messages, 1):
        where = f"message n°{n}"
        unh = msg.segments[0]
        if (unh.get(1, 0), unh.get(1, 1), unh.get(1, 2)) != ("ORDERS", "D", "96A"):
            raise StructureError(f"{where} : seul ORDERS D96A est lu (reçu {msg.type!r})")
        payload = _read(msg, ich.sender, where)
        out.append((f"{ich.sender}/{payload['number']}", payload))
    return out


def _read(msg: Message, sender: str, where: str) -> dict[str, Any]:
    bgm = msg.find("BGM")
    if len(bgm) != 1 or not bgm[0].get(1):
        raise StructureError(f"{where} : un BGM avec un numéro de commande est obligatoire")
    if not sender:
        raise StructureError(f"{where} : expéditeur de l'échange (UNB) absent")
    summary = [i for i, s in enumerate(msg.segments) if s.tag == "UNS" and s.get(0) == "S"]
    if len(summary) != 1:
        raise StructureError(f"{where} : {len(summary)} segments UNS+S, un seul attendu")
    detail = [i for i, s in enumerate(msg.segments) if s.tag == "LIN"]
    if detail and detail[-1] > summary[0]:
        raise StructureError(f"{where} : une ligne LIN après le séparateur UNS+S")
    first = detail[0] if detail else summary[0]
    header = msg.segments[:first]
    lines = [
        _item(msg.segments[start : (detail[i + 1] if i + 1 < len(detail) else summary[0])])
        for i, start in enumerate(detail)
    ]
    return {
        "number": bgm[0].get(1),
        "sender": sender,
        "doc_code": bgm[0].get(0, 0),
        "function": bgm[0].get(2),
        "dates": [
            {"q": s.get(0, 0), "v": s.get(0, 1), "f": s.get(0, 2)} for s in header if s.tag == "DTM"
        ],
        "currencies": [
            {"usage": s.get(0, 0), "code": s.get(0, 1), "qual": s.get(0, 2)}
            for s in header
            if s.tag == "CUX"
        ],
        "parties": [
            {"role": s.get(0), "id": s.get(1, 0), "agency": s.get(1, 2)}
            for s in header
            if s.tag == "NAD"
        ],
        "lines": lines,
        "allowances": sum(1 for s in msg.segments if s.tag == "ALC"),
    }


def _item(segs: list[Any]) -> dict[str, Any]:
    return {
        "pos": segs[0].get(0),
        "items": [{"id": segs[0].get(2, 0), "type": segs[0].get(2, 1)}],
        "qty": [
            {"q": s.get(0, 0), "v": s.get(0, 1), "unit": s.get(0, 2)}
            for s in segs
            if s.tag == "QTY"
        ],
        "prices": [
            {"q": s.get(0, 0), "v": s.get(0, 1), "basis": s.get(0, 4)}
            for s in segs
            if s.tag == "PRI"
        ],
    }


# --- Correspondance EDIFACT → commande -------------------------------------------------------


def ean_is_valid(code: str) -> bool:
    """EAN-8, UPC-12, EAN-13 ou GTIN-14 : chiffres seuls et clé de contrôle GS1 exacte."""
    if not code.isascii() or not code.isdigit() or len(code) not in (8, 12, 13, 14):
        return False
    body, key = code[:-1], int(code[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == key


def to_order(p: dict[str, Any]) -> Order:
    """Traduit sans deviner : donnée absente, ambiguë ou non prévue = ``PermanentError``."""
    number = p["number"]
    if p["doc_code"] != ORDER_CODE:
        raise PermanentError(
            f"commande {number} : type BGM « {p['doc_code']} » non géré (attendu {ORDER_CODE})"
        )
    if p["function"] != ORIGINAL:
        raise PermanentError(
            f"commande {number} : BGM fonction « {p['function']} » (attendu {ORIGINAL}) : "
            "une modification, une annulation ou une copie n'est pas rejouée comme une commande"
        )
    if p["allowances"]:
        raise PermanentError(f"commande {number} : segments ALC (remises ou charges) non gérés")
    if not p["lines"]:
        raise PermanentError(f"commande {number} : aucune ligne LIN")
    buyer = _gln(p["parties"], BUYER_ROLE, "acheteur", number)
    if any(x["role"] == SUPPLIER_ROLE for x in p["parties"]):
        _gln(p["parties"], SUPPLIER_ROLE, "fournisseur", number)
    has_delivery = any(x["role"] == DELIVERY_ROLE for x in p["parties"])
    if has_delivery and _gln(p["parties"], DELIVERY_ROLE, "lieu de livraison", number) != buyer:
        raise PermanentError(
            f"commande {number} : livraison à une autre adresse que l'acheteur (NAD+DP) : "
            "non gérée, l'adresse ne serait pas devinée"
        )
    seen: set[str] = set()
    lines = []
    for item in p["lines"]:
        if item["pos"] in seen:
            raise PermanentError(f"commande {number} : ligne {item['pos']} en double")
        seen.add(item["pos"])
        lines.append(_line(item, number))
    return Order(
        number, p["sender"], _issue_date(p["dates"], number), _currency(p, number), buyer, lines
    )


def _gln(parties: list[dict[str, str]], role: str, label: str, number: str) -> str:
    found = [x for x in parties if x["role"] == role]
    if len(found) != 1:
        raise PermanentError(
            f"commande {number} : {len(found)} NAD+{role} ({label}), un seul attendu"
        )
    one = found[0]
    if one["agency"] != GS1 or not ean_is_valid(one["id"]) or len(one["id"]) != 13:
        raise PermanentError(
            f"commande {number} : NAD+{role} ({label}) « {one['id']} » n'est pas un GLN "
            "(13 chiffres, clé GS1 exacte, agence 9)"
        )
    return one["id"]


def _issue_date(dates: list[dict[str, str]], number: str) -> date:
    found = [d for d in dates if d["q"] == DOCUMENT_DATE]
    if len(found) != 1 or found[0]["f"] != DATE_FORMAT:
        raise PermanentError(f"commande {number} : un DTM+137 au format 102 est obligatoire")
    try:
        return datetime.strptime(found[0]["v"], "%Y%m%d").date()
    except ValueError as exc:
        raise PermanentError(f"commande {number} : date « {found[0]['v']} » invalide") from exc


def _currency(p: dict[str, Any], number: str) -> str:
    found = [c for c in p["currencies"] if c["usage"] == "2" and c["qual"] == "9"]
    if len(found) != 1 or len(p["currencies"]) != 1 or not found[0]["code"]:
        raise PermanentError(
            f"commande {number} : un seul CUX+2:<devise>:9 (devise de la commande) est attendu"
        )
    return str(found[0]["code"])


def _dec(value: str, where: str, field: str) -> Decimal:
    try:
        out = Decimal(value)
    except InvalidOperation:
        raise PermanentError(f"{where} : {field} « {value} » n'est pas un nombre") from None
    if not out.is_finite():
        raise PermanentError(f"{where} : {field} « {value} » n'est pas un nombre")
    return out


def _line(item: dict[str, Any], number: str) -> OrderLine:
    where = f"commande {number}, ligne {item['pos']}"
    ids = [i for i in item["items"] if i["id"]]
    if len(ids) != 1 or ids[0]["type"] != "EN":
        raise PermanentError(f"{where} : un code article EAN (LIN, type EN) est obligatoire")
    ean = ids[0]["id"]
    if not ean_is_valid(ean):
        raise PermanentError(f"{where} : « {ean} » n'est pas un EAN valide (clé de contrôle)")
    qty = [q for q in item["qty"] if q["q"] == ORDERED_QTY]
    if len(qty) != 1 or len(item["qty"]) != 1:
        raise PermanentError(f"{where} : un seul QTY+21 (quantité commandée) est attendu")
    quantity = _dec(qty[0]["v"], where, "quantité")
    if quantity <= 0:
        raise PermanentError(f"{where} : quantité {quantity} non positive")
    unit = UNITS.get(qty[0]["unit"])
    if unit is None:
        raise PermanentError(
            f"{where} : unité « {qty[0]['unit']} » absente ou inconnue "
            f"(connues : {', '.join(UNITS)})"
        )
    prices = [x for x in item["prices"] if x["q"] == NET_PRICE]
    if len(prices) != 1 or len(item["prices"]) != 1:
        raise PermanentError(f"{where} : un seul PRI+AAA (prix net) est attendu")
    if prices[0]["basis"] not in ("", "1"):
        raise PermanentError(f"{where} : base de prix « {prices[0]['basis']} » non gérée")
    price = _dec(prices[0]["v"], where, "prix")
    if price < 0:
        raise PermanentError(f"{where} : prix {price} négatif")
    return OrderLine(item["pos"], ean, quantity, unit, price)
