"""Connecteur SAP : lecture des IDoc INVOIC02 au format XML.

Deux temps, comme pour Odoo : ``parse`` lit le XML et ne garde que les champs utiles, sans
rien interpréter (c'est la charge utile mise en file) ; ``to_invoice`` traduit vers le modèle
EN 16931 et lève ``PermanentError`` dès qu'une donnée manque ou n'est pas prévue.

Aucun vrai SAP n'a été utilisé : les IDoc de test sont fictifs, construits d'après la structure
documentée d'INVOIC02. Le paramétrage (rôles partenaires, types de document, unités) varie d'un
système SAP à l'autre : les tables ci-dessous sont des choix explicites, voir
``docs/mapping-idoc.md``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from xml.etree import ElementTree as ET

from einvoice_core import Invoice, InvoiceLine, Party, VatCategory, compute_totals

from ..errors import PermanentError
from .edifact_errors import StructureError

SOURCE = "sap"
CENT = Decimal("0.01")

# E1EDK01-BSART → BT-3. Toute autre valeur est refusée : le type de document est paramétrable.
DOCUMENT_TYPES = {"INVO": "380", "CRME": "381"}
# E1EDKA1-PARVW. Le rôle de l'émetteur de la facture et celui du destinataire.
SELLER_ROLE, BUYER_ROLE = "RS", "RE"
# E1EDK03-IDDAT = 012 : date du document.
DOCUMENT_DATE = "012"
# E1EDP01-MENEE → UN/ECE Rec. 20. Une unité absente de la table est refusée.
UNITS = {
    "PCE": "H87",
    "ST": "H87",
    "KGM": "KGM",
    "KG": "KGM",
    "LTR": "LTR",
    "L": "LTR",
    "MTR": "MTR",
    "M": "MTR",
    "HUR": "HUR",
    "DAY": "DAY",
}


# --- Lecture du XML ----------------------------------------------------------------------


def parse(raw: str | bytes) -> list[tuple[str, dict[str, Any]]]:
    """Lit un fichier d'IDoc INVOIC02 : une liste de (clé métier, charge utile) par IDoc.

    La clé est « partenaire émetteur/numéro de facture » ; le numéro d'IDoc (DOCNUM) est
    technique et change si SAP renvoie le même document : il n'entre donc pas dans la charge,
    et un renvoi identique reste un doublon.
    """
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    # Pas de DTD : ni entités externes ni expansion d'entités, un IDoc n'en a pas besoin.
    if re.search(r"<!(DOCTYPE|ENTITY)", text, re.IGNORECASE):
        raise StructureError("DTD ou entité refusée dans un IDoc")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise StructureError(f"XML mal formé : {exc}") from exc
    if root.tag != "INVOIC02":
        raise StructureError(f"Type d'IDoc {root.tag!r} : seul INVOIC02 est lu")
    idocs = root.findall("IDOC")
    if not idocs:
        raise StructureError("Aucun segment IDOC dans le fichier")
    return [_read(idoc, n) for n, idoc in enumerate(idocs, 1)]


def _read(idoc: ET.Element, n: int) -> tuple[str, dict[str, Any]]:
    where = f"IDoc n°{n}"
    control = idoc.find("EDI_DC40")
    if control is None:
        raise StructureError(f"{where} : enregistrement de contrôle EDI_DC40 absent")
    if (_f(control, "IDOCTYP"), _f(control, "MESTYP")) != ("INVOIC02", "INVOIC"):
        raise StructureError(f"{where} : IDOCTYP/MESTYP attendus INVOIC02/INVOIC")
    headers = list(_outside_items(idoc))
    general = [e for e in headers if e.tag == "E1EDK01"]
    if len(general) != 1:
        raise StructureError(f"{where} : {len(general)} segments E1EDK01, un seul attendu")
    sender, number = _f(control, "SNDPRN"), _f(general[0], "BELNR")
    if not sender or not number:
        raise StructureError(f"{where} : SNDPRN (contrôle) et BELNR (E1EDK01) sont obligatoires")
    dates = {_f(e, "IDDAT"): _f(e, "DATUM") for e in headers if e.tag == "E1EDK03"}
    payload: dict[str, Any] = {
        "sender": sender,
        "number": number,
        "doc_type": _f(general[0], "BSART"),
        "currency": _f(general[0], "CURCY"),
        "date": dates.get(DOCUMENT_DATE, ""),
        "partners": [
            {
                "role": _f(e, "PARVW"),
                "name": _f(e, "NAME1"),
                "vat": _f(e, "STCEG"),
                "country": _f(e, "LAND1"),
            }
            for e in headers
            if e.tag == "E1EDKA1"
        ],
        "taxes": [_tax(e) for e in headers if e.tag == "E1EDK04"],
        "lines": [_item(e) for e in idoc.iter("E1EDP01")],
    }
    return f"{sender}/{number}", payload


def _outside_items(el: ET.Element) -> Iterator[ET.Element]:
    """Segments d'en-tête : tolère les deux imbrications (sous E1EDK01 ou à côté)."""
    for child in el:
        if child.tag != "E1EDP01":
            yield child
            yield from _outside_items(child)


def _f(seg: ET.Element, name: str) -> str:
    return (seg.findtext(name) or "").strip()


def _tax(seg: ET.Element) -> dict[str, str]:
    return {"code": _f(seg, "MWSKZ"), "rate": _f(seg, "MSATZ"), "amount": _f(seg, "MWSBT")}


def _item(seg: ET.Element) -> dict[str, Any]:
    below = list(seg.iter())[1:]
    return {
        "pos": _f(seg, "POSEX"),
        "qty": _f(seg, "MENGE"),
        "unit": _f(seg, "MENEE"),
        "price": _f(seg, "VPREI"),
        "per": _f(seg, "PEINH"),
        "net": _f(seg, "NETWR"),
        "names": [_f(e, "KTEXT") for e in below if e.tag == "E1EDP19"],
        "taxes": [_tax(e) for e in below if e.tag == "E1EDP04"],
    }


# --- Correspondance SAP → EN 16931 -------------------------------------------------------


def to_invoice(p: dict[str, Any]) -> Invoice:
    """Traduit sans deviner : toute donnée absente ou non prévue lève ``PermanentError``."""
    number = p["number"]
    type_code = DOCUMENT_TYPES.get(p["doc_type"])
    if type_code is None:
        raise PermanentError(
            f"facture {number} : type de document BSART « {p['doc_type']} » non géré "
            f"(attendu : {', '.join(DOCUMENT_TYPES)})"
        )
    if not p["currency"]:
        raise PermanentError(f"facture {number} : devise (CURCY) absente")
    if not p["lines"]:
        raise PermanentError(f"facture {number} : aucune position E1EDP01")
    seen: set[str] = set()
    lines = []
    for item in p["lines"]:
        lines.append(_line(item))
        if item["pos"] in seen:
            raise PermanentError(f"position {item['pos']} en double")
        seen.add(item["pos"])
    invoice = Invoice(
        number=number,
        issue_date=_date(p["date"], f"date du document (E1EDK03 IDDAT {DOCUMENT_DATE})"),
        type_code=type_code,
        currency=p["currency"],
        seller=_party(p["partners"], SELLER_ROLE, "émetteur"),
        buyer=_party(p["partners"], BUYER_ROLE, "destinataire"),
        lines=lines,
    )
    _check_totals(invoice, p)
    return invoice


def _date(value: str, label: str) -> date:
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError:
        raise PermanentError(f"{label} : « {value} » n'est pas une date AAAAMMJJ") from None


def _dec(value: str, where: str, field: str) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise PermanentError(f"{where} : {field} « {value} » n'est pas un nombre") from None
    if not number.is_finite():
        raise PermanentError(f"{where} : {field} « {value} » n'est pas un nombre")
    return number


def _party(partners: list[dict[str, str]], role: str, label: str) -> Party:
    found = [x for x in partners if x["role"] == role]
    if len(found) != 1:
        raise PermanentError(
            f"{len(found)} partenaire(s) E1EDKA1 de rôle {role} ({label}), un seul attendu"
        )
    (one,) = found
    if not one["name"]:
        raise PermanentError(f"partenaire {role} ({label}) : NAME1 absent")
    if not one["country"]:
        raise PermanentError(f"pays (LAND1) manquant sur le partenaire {role} « {one['name']} »")
    return Party(one["name"], one["vat"] or None, None, one["country"])


def _line(item: dict[str, Any]) -> InvoiceLine:
    where = f"position {item['pos'] or '?'}"
    if not item["pos"]:
        raise PermanentError("position sans numéro (POSEX)")
    names = [n for n in item["names"] if n]
    if not names:
        raise PermanentError(f"{where} : désignation (E1EDP19 KTEXT) absente")
    if len(item["taxes"]) != 1:
        raise PermanentError(f"{where} : {len(item['taxes'])} taxes E1EDP04, une seule attendue")
    tax = item["taxes"][0]
    rate = _dec(tax["rate"], where, "taux MSATZ")
    if rate <= 0:
        # À 0 %, le taux ne dit pas pourquoi (exonération, autoliquidation…) : on ne devine pas.
        raise PermanentError(
            f"{where} : taxe {tax['code'] or '?'} à 0 %, catégorie de TVA non gérée"
        )
    unit = UNITS.get(item["unit"])
    if unit is None:
        raise PermanentError(f"{where} : unité SAP « {item['unit']} » sans équivalent Rec. 20")
    qty = _dec(item["qty"], where, "quantité MENGE")
    price = _dec(item["price"], where, "prix VPREI")
    per = _dec(item["per"], where, "unité de prix PEINH")
    net = _dec(item["net"], where, "valeur nette NETWR")
    if qty <= 0 or price < 0 or per <= 0 or net < 0:
        raise PermanentError(f"{where} : quantité, prix ou valeur négatifs ou nuls")
    gross = (qty * price / per).quantize(CENT, ROUND_HALF_UP)
    if net > gross:
        raise PermanentError(f"{where} : NETWR {net} supérieur à quantité × prix = {gross}")
    # Écart entre quantité × prix et NETWR : la remise accordée sur la position.
    return InvoiceLine(
        item["pos"],
        qty,
        price,
        VatCategory.STANDARD,
        rate,
        names[0],
        base_quantity=per,
        line_allowances=gross - net,
        unit_code=unit,
    )


def _check_totals(invoice: Invoice, p: dict[str, Any]) -> None:
    """TVA de l'EN 16931 = somme des E1EDK04 : au moindre centime d'écart, on n'envoie pas.

    Le HT n'est pas contrôlé : l'écart quantité × prix / NETWR est repris comme remise de
    position, donc le HT de la facture est par construction la somme des NETWR.
    """
    if not p["taxes"]:
        raise PermanentError("aucun segment E1EDK04 : TVA du document invérifiable")
    ours = compute_totals(invoice).tax_total
    theirs = sum((_dec(t["amount"], "E1EDK04", "montant MWSBT") for t in p["taxes"]), Decimal(0))
    if ours != theirs:
        raise PermanentError(
            f"total TVA : {theirs} dans l'IDoc, {ours} selon l'EN 16931 "
            "(vérifier l'arrondi de TVA : par position ou global)"
        )
