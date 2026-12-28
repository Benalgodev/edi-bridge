"""Connecteur EDIFACT : factures INVOIC D96A (sous-ensemble EANCOM) vers le modèle EN 16931.

Deux temps, comme pour SAP : ``parse`` s'appuie sur l'analyseur d'enveloppe (``edifact.py``) et ne
garde que les valeurs utiles, sans les interpréter (c'est la charge utile mise en file) ;
``to_invoice`` traduit vers einvoice-core et lève ``PermanentError`` dès qu'une donnée manque,
est ambiguë ou n'est pas prévue. Les fichiers de test sont fictifs ; voir
``docs/mapping-edifact.md`` pour les segments lus, ignorés ou refusés.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from einvoice_core import Invoice, InvoiceLine, Party, VatCategory, compute_totals

from ..errors import PermanentError
from .edifact import Message, Segment, parse_interchange
from .edifact_errors import StructureError

SOURCE = "edifact"
CENT = Decimal("0.01")

# BGM 1001 → BT-3. Toute autre valeur (384 facture rectificative, 389 autofacturation…) est refusée.
DOCUMENT_TYPES = {"380": "380", "381": "381"}
# BGM 1225 : 9 = original. Une copie renvoyée (31) ou un doublon (7) ne doit pas partir deux fois.
ORIGINAL = "9"
# NAD 3035. L'acheteur est l'« invoicee » (IV) s'il existe, sinon l'« buyer » (BY).
SELLER_ROLE, INVOICEE_ROLE, BUYER_ROLE = "SU", "IV", "BY"
# DTM 2005 = 137 : date du document ; seul le format 102 (AAAAMMJJ) est lu.
DOCUMENT_DATE, DATE_FORMAT = "137", "102"
# QTY 6063 = 47 : quantité facturée. L'unité (C186 6411) est de l'UN/ECE Rec. 20 ; table explicite.
INVOICED_QTY = "47"
UNITS = {"PCE": "H87", "KGM": "KGM", "LTR": "LTR", "MTR": "MTR", "HUR": "HUR", "DAY": "DAY"}
# PRI 5125 = AAA : prix net unitaire. Le prix brut (AAB) seul ne suffit pas.
NET_PRICE = "AAA"
# MOA 5025 : 203 = montant de la ligne, 176 = total de TVA du document.
LINE_AMOUNT, TAX_TOTAL = "203", "176"


# --- Lecture -----------------------------------------------------------------------------

# UNB 0001, identifiant de syntaxe : le jeu de caractères est déclaré dans le fichier lui-même.
CHARSETS = {"UNOA": "ascii", "UNOB": "ascii", "UNOC": "iso-8859-1", "UNOY": "utf-8"}


def decode(raw: bytes) -> str:
    """Décode selon l'identifiant de syntaxe d'UNB (UNOC = ISO 8859-1, UNOY = UTF-8).

    Un identifiant inconnu est refusé. Un texte UTF-8 faussement déclaré UNOC se décode sans
    erreur en caractères erronés : le jeu déclaré fait foi, il n'est pas deviné.
    """
    head = raw[:512].decode("ascii", errors="replace")
    found = re.search(r"UNB\+(UNO[A-Z])[:+]", head)
    if found is None:
        raise StructureError("Identifiant de syntaxe UNB (UNOA, UNOB, UNOC, UNOY) introuvable")
    charset = CHARSETS.get(found.group(1))
    if charset is None:
        raise StructureError(f"Jeu de caractères {found.group(1)} non géré")
    try:
        return raw.decode(charset)
    except UnicodeDecodeError as exc:
        raise StructureError(f"Octets invalides pour {found.group(1)} ({charset}) : {exc}") from exc


def parse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    """Lit un échange INVOIC : une liste de (clé métier, charge utile) par message.

    La clé est « expéditeur de l'échange/numéro de facture ». Les références techniques
    (UNB, UNH, date de préparation) n'entrent pas dans la charge : un renvoi identique reste un
    doublon.
    """
    ich = parse_interchange(raw)
    out = []
    for n, msg in enumerate(ich.messages, 1):
        where = f"message n°{n}"
        unh = msg.segments[0]
        if (unh.get(1, 0), unh.get(1, 1), unh.get(1, 2)) != ("INVOIC", "D", "96A"):
            raise StructureError(f"{where} : seul INVOIC D96A est lu (reçu {msg.type!r})")
        payload = _read(msg, ich.sender, where)
        out.append((f"{ich.sender}/{payload['number']}", payload))
    return out


def _read(msg: Message, sender: str, where: str) -> dict[str, Any]:
    bgm = msg.find("BGM")
    if len(bgm) != 1 or not bgm[0].get(1):
        raise StructureError(f"{where} : un BGM avec un numéro de facture est obligatoire")
    if not sender:
        raise StructureError(f"{where} : expéditeur de l'échange (UNB) absent")
    detail = [i for i, s in enumerate(msg.segments) if s.tag == "LIN"]
    summary = [i for i, s in enumerate(msg.segments) if s.tag == "UNS" and s.get(0) == "S"]
    if len(summary) != 1:
        raise StructureError(f"{where} : {len(summary)} segments UNS+S, un seul attendu")
    split = summary[0]
    first = detail[0] if detail else split
    if detail and detail[-1] > split:
        raise StructureError(f"{where} : une ligne LIN après le séparateur UNS+S")
    header, summary_part = msg.segments[:first], msg.segments[split + 1 :]
    parties: list[dict[str, Any]] = []
    for s in header:
        if s.tag == "NAD":
            parties.append(
                {
                    "role": s.get(0),
                    "names": [c for c in (s.get(3, k) for k in range(5)) if c],
                    "country": s.get(8),
                    "vat": [],
                }
            )
        elif s.tag == "RFF" and s.get(0, 0) == "VA" and parties:
            parties[-1]["vat"].append(s.get(0, 1))
    lines = [
        _item(msg.segments[start : (detail[i + 1] if i + 1 < len(detail) else split)])
        for i, start in enumerate(detail)
    ]
    return {
        "number": bgm[0].get(1),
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
        "parties": parties,
        "lines": lines,
        "totals": [_moa(s) for s in summary_part if s.tag == "MOA"],
        # Remises et charges (ALC) : pas gérées, comptées pour pouvoir refuser la facture.
        "allowances": sum(1 for s in msg.segments if s.tag == "ALC"),
    }


def _moa(s: Segment) -> dict[str, str]:
    return {"q": s.get(0, 0), "v": s.get(0, 1)}


def _item(segs: list[Segment]) -> dict[str, Any]:
    return {
        "pos": segs[0].get(0),
        "names": [
            c
            for s in segs
            if s.tag == "IMD" and s.get(0) == "F"
            for c in (s.get(2, 3), s.get(2, 4))
            if c
        ],
        "qty": [
            {"q": s.get(0, 0), "v": s.get(0, 1), "unit": s.get(0, 2)}
            for s in segs
            if s.tag == "QTY"
        ],
        "prices": [
            {"q": s.get(0, 0), "v": s.get(0, 1), "basis": s.get(0, 4), "unit": s.get(0, 5)}
            for s in segs
            if s.tag == "PRI"
        ],
        "amounts": [_moa(s) for s in segs if s.tag == "MOA"],
        "taxes": [
            {"fn": s.get(0), "type": s.get(1), "rate": s.get(4, 3), "cat": s.get(5)}
            for s in segs
            if s.tag == "TAX"
        ],
    }


# --- Correspondance EDIFACT → EN 16931 -------------------------------------------------------


def to_invoice(p: dict[str, Any]) -> Invoice:
    """Traduit sans deviner : donnée absente, ambiguë ou non prévue = ``PermanentError``."""
    number = p["number"]
    type_code = DOCUMENT_TYPES.get(p["doc_code"])
    if type_code is None:
        raise PermanentError(
            f"facture {number} : type de document BGM « {p['doc_code']} » non géré "
            f"(attendu : {', '.join(DOCUMENT_TYPES)})"
        )
    if p["function"] != ORIGINAL:
        raise PermanentError(
            f"facture {number} : BGM fonction « {p['function']} » (attendu {ORIGINAL}, original) : "
            "une copie ou un doublon ne doit pas être transmis"
        )
    if p["allowances"]:
        raise PermanentError(
            f"facture {number} : {p['allowances']} segment(s) ALC (remises ou charges) non gérés"
        )
    if not p["lines"]:
        raise PermanentError(f"facture {number} : aucune ligne LIN")
    seen: set[str] = set()
    lines = []
    for item in p["lines"]:
        if item["pos"] in seen:
            raise PermanentError(f"ligne {item['pos']} en double")
        seen.add(item["pos"])
        lines.append(_line(item))
    invoice = Invoice(
        number=number,
        issue_date=_issue_date(p["dates"]),
        type_code=type_code,
        currency=_currency(p["currencies"]),
        seller=_party(p["parties"], SELLER_ROLE, "fournisseur"),
        buyer=_buyer(p["parties"]),
        lines=lines,
    )
    _check_tax(invoice, p["totals"])
    return invoice


def _issue_date(dates: list[dict[str, str]]) -> date:
    found = [d for d in dates if d["q"] == DOCUMENT_DATE]
    if len(found) != 1:
        raise PermanentError(f"{len(found)} date(s) DTM+{DOCUMENT_DATE} (document), une attendue")
    (one,) = found
    if one["f"] != DATE_FORMAT:
        raise PermanentError(
            f"DTM+{DOCUMENT_DATE} au format « {one['f']} » : seul {DATE_FORMAT} (AAAAMMJJ) est lu"
        )
    try:
        return datetime.strptime(one["v"], "%Y%m%d").date()
    except ValueError:
        raise PermanentError(
            f"date du document « {one['v']} » n'est pas une date AAAAMMJJ"
        ) from None


def _currency(currencies: list[dict[str, str]]) -> str:
    # CUX+2:EUR:4 : devise de référence (2) exprimée comme devise de facturation (4).
    found = [c for c in currencies if (c["usage"], c["qual"]) == ("2", "4")]
    if len(found) != 1 or not found[0]["code"]:
        raise PermanentError(
            f"{len(found)} segment(s) CUX+2:…:4 (devise de facturation), un attendu"
        )
    return found[0]["code"]


def _dec(value: str, where: str, field: str) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise PermanentError(f"{where} : {field} « {value} » n'est pas un nombre") from None
    if not number.is_finite():
        raise PermanentError(f"{where} : {field} « {value} » n'est pas un nombre")
    return number


def _buyer(parties: list[dict[str, Any]]) -> Party:
    invoicee = [x for x in parties if x["role"] == INVOICEE_ROLE]
    return _party(parties, INVOICEE_ROLE if invoicee else BUYER_ROLE, "acheteur")


def _party(parties: list[dict[str, Any]], role: str, label: str) -> Party:
    found = [x for x in parties if x["role"] == role]
    if len(found) != 1:
        raise PermanentError(f"{len(found)} segment(s) NAD+{role} ({label}), un seul attendu")
    (one,) = found
    if len(one["names"]) != 1:
        # Un nom coupé en plusieurs composants de 35 caractères : les recoller serait deviner où.
        raise PermanentError(
            f"NAD+{role} ({label}) : {len(one['names'])} composants de nom, un seul est lu "
            "(nom absent ou réparti sur plusieurs composants)"
        )
    name = one["names"][0]
    if not one["country"]:
        raise PermanentError(f"pays manquant sur NAD+{role} « {name} »")
    if len(one["vat"]) > 1:
        raise PermanentError(f"NAD+{role} « {name} » : plusieurs numéros de TVA (RFF+VA)")
    return Party(name, one["vat"][0] if one["vat"] else None, None, one["country"])


def _one(items: list[dict[str, str]], value: str, where: str, label: str) -> dict[str, str]:
    """L'unique élément de qualificateur `value` ; zéro ou plusieurs est une erreur."""
    found = [i for i in items if i["q"] == value]
    if len(found) != 1:
        raise PermanentError(f"{where} : {len(found)} segment(s) {label}, un seul attendu")
    return found[0]


def _line(item: dict[str, Any]) -> InvoiceLine:
    where = f"ligne {item['pos'] or '?'}"
    if not item["pos"]:
        raise PermanentError("ligne LIN sans numéro")
    if len(item["names"]) != 1:
        raise PermanentError(
            f"{where} : {len(item['names'])} composants de désignation (IMD+F), un seul est lu"
        )
    if len(item["taxes"]) != 1:
        raise PermanentError(f"{where} : {len(item['taxes'])} segments TAX, un seul attendu")
    tax = item["taxes"][0]
    if (tax["fn"], tax["type"]) != ("7", "VAT") or tax["cat"] != "S":
        # S = taux normal. Exonération, autoliquidation, taux zéro : la catégorie ne se devine pas.
        raise PermanentError(
            f"{where} : TAX {tax['fn']}+{tax['type']} catégorie « {tax['cat']} » non gérée "
            "(seule la TVA de catégorie S est lue)"
        )
    rate = _dec(tax["rate"], where, "taux de TVA")
    if rate <= 0:
        raise PermanentError(f"{where} : TVA catégorie S à {rate} %, taux incohérent")
    qty_seg = _one(item["qty"], INVOICED_QTY, where, f"QTY+{INVOICED_QTY}")
    unit = UNITS.get(qty_seg["unit"])
    if unit is None:
        raise PermanentError(f"{where} : unité « {qty_seg['unit']} » sans équivalent Rec. 20")
    price_seg = _one(item["prices"], NET_PRICE, where, f"PRI+{NET_PRICE}")
    qty = _dec(qty_seg["v"], where, "quantité")
    price = _dec(price_seg["v"], where, "prix net")
    # Base du prix absente = prix pour une unité (définition EANCOM de PRI C509 5284).
    basis = _dec(price_seg["basis"], where, "base du prix") if price_seg["basis"] else Decimal(1)
    if qty <= 0 or price < 0 or basis <= 0:
        raise PermanentError(f"{where} : quantité, prix ou base négatifs ou nuls")
    amount = _one(item["amounts"], LINE_AMOUNT, where, f"MOA+{LINE_AMOUNT}")
    stated = _dec(amount["v"], where, "montant")
    computed = (qty * price / basis).quantize(CENT, ROUND_HALF_UP)
    if stated != computed:
        raise PermanentError(
            f"{where} : MOA+{LINE_AMOUNT} {stated} ≠ quantité × prix net / base = {computed}"
        )
    return InvoiceLine(
        item["pos"], qty, price, VatCategory.STANDARD, rate, item["names"][0],
        base_quantity=basis, unit_code=unit,
    )  # fmt: skip


def _check_tax(invoice: Invoice, totals: list[dict[str, str]]) -> None:
    """TVA de l'EN 16931 = MOA+176 : au moindre centime d'écart, on n'envoie pas (ADR 003)."""
    found = _one(totals, TAX_TOTAL, "résumé", f"MOA+{TAX_TOTAL} (TVA du document invérifiable)")
    theirs = _dec(found["v"], f"MOA+{TAX_TOTAL}", "montant")
    ours = compute_totals(invoice).tax_total
    if ours != theirs:
        raise PermanentError(
            f"total TVA : {theirs} dans le message, {ours} selon l'EN 16931 "
            "(vérifier l'arrondi de TVA : par ligne ou global)"
        )
