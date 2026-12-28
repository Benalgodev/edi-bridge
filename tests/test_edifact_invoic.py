"""INVOIC D96A fictifs : lecture, correspondance EN 16931, puis traversée du pipeline réel."""

import re
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest
from einvoice_core import compute_totals, read_ubl, write_ubl

from erp_hub import store
from erp_hub.connectors import edifact_invoic
from erp_hub.connectors.edifact_errors import StructureError
from erp_hub.connectors.platform import PlatformClient
from erp_hub.errors import PermanentError
from erp_hub.pipeline import Pipeline, work_once

SAMPLE = Path(__file__).parent.parent / "samples" / "invoic_d96a_fictif.edi"


@pytest.fixture
def edi():
    return edifact_invoic.decode(SAMPLE.read_bytes())


def edit(text, old, new):
    assert text.count(old) == 1, old
    return text.replace(old, new, 1)


def add_after(text, anchor, *segments):
    """Ajoute des segments après `anchor` et corrige le compteur UNT."""
    text = edit(text, anchor + "'\n", anchor + "'\n" + "".join(s + "'\n" for s in segments))
    return re.sub(
        r"UNT\+(\d+)\+", lambda m: f"UNT+{int(m.group(1)) + len(segments)}+", text, count=1
    )


def payload_of(text, **changes):
    ((_, p),) = edifact_invoic.parse(text)
    return {**p, **changes}


def invoice_of(text):
    return edifact_invoic.to_invoice(payload_of(text))


# --- Lecture -----------------------------------------------------------------------------


def test_parse_keeps_business_fields_only(edi):
    ((key, p),) = edifact_invoic.parse(edi)
    assert key == "3000000000017/FA-2026-0042"
    assert (p["doc_code"], p["function"], p["number"]) == ("380", "9", "FA-2026-0042")
    assert [x["role"] for x in p["parties"]] == ["SU", "BY"]
    assert [ln["pos"] for ln in p["lines"]] == ["1", "2", "3"]
    assert "REF0042" not in repr(p) and "EAN008" not in repr(p)  # références techniques


@pytest.mark.parametrize(
    "old,new,fragment",
    [
        ("INVOIC:D:96A", "INVOIC:D:01B", "seul INVOIC D96A"),
        ("INVOIC:D:96A", "ORDERS:D:96A", "seul INVOIC D96A"),
        ("UNS+S'\n", "", "0 segments UNS"),
        ("BGM+380+FA-2026-0042+9'", "BGM+380++9'", "numéro de facture"),
    ],
)
def test_structure_errors_refuse_the_whole_file(edi, old, new, fragment):
    text = edit(edi, old, new)
    if "UNS+S" in old:  # le compteur UNT doit rester juste pour que l'erreur soit la bonne
        text = re.sub(r"UNT\+31\+", "UNT+30+", text)
    with pytest.raises(StructureError, match=fragment):
        edifact_invoic.parse(text)


def test_two_invoices_in_one_interchange_are_two_keys(edi):
    body = edi.split("UNH+1+")[1].split("UNT+")[0]
    second = "UNH+2+" + body.replace("FA-2026-0042", "FA-2026-0043")
    unt = re.search(r"UNT\+(\d+)\+1'", edi).group(0)
    both = edi.replace(unt, unt + "\n" + second + unt.replace("+1'", "+2'"))
    both = both.replace("UNZ+1+", "UNZ+2+")
    keys = [k for k, _ in edifact_invoic.parse(both)]
    assert keys == ["3000000000017/FA-2026-0042", "3000000000017/FA-2026-0043"]


def test_scoping_header_lines_and_summary_do_not_mix(edi):
    """Une TAX ou une RFF hors de sa zone ne doit pas être prise pour celle d'une autre."""
    # RFF+VA avant tout NAD : rattachée à personne. TAX après UNS : ni ligne ni en-tête.
    text = add_after(edi, "DTM+137:20261215:102", "RFF+VA:FR00000000000", "RFF+ON:CMD-77")
    text = add_after(text, "UNS+S", "TAX+7+VAT+++:::20+S")
    invoice = invoice_of(text)
    assert invoice.seller.vat_id == "FR12345678901"
    assert invoice.buyer.vat_id == "FR98765432109"
    assert [len(x) for x in payload_of(text)["lines"][0]["taxes"]] == [4]


@pytest.mark.parametrize(
    "unb,encoding,ok",
    [
        ("UNOC", "iso-8859-1", True),
        ("UNOY", "utf-8", True),
        ("UNOC", "utf-8", False),  # déclaré latin-1 mais écrit en UTF-8 : caractères erronés
        ("UNOA", "iso-8859-1", None),  # octets hors ASCII : refusé
        ("UNOX", "iso-8859-1", None),
    ],
)
def test_charset_comes_from_the_declared_syntax_identifier(edi, unb, encoding, ok):
    raw = edit(edi, "UNB+UNOC:", f"UNB+{unb}:").encode(encoding)
    if ok is None:
        with pytest.raises(StructureError):
            edifact_invoic.decode(raw)
        return
    seller = edifact_invoic.to_invoice(edifact_invoic.parse(edifact_invoic.decode(raw))[0][1])
    assert (seller.seller.name == "Atelier Lumière+Fils SARL") is ok


# --- Correspondance ----------------------------------------------------------------------


def test_mapping_round_trips_through_ubl(edi):
    invoice = invoice_of(edi)
    assert (invoice.number, invoice.type_code, invoice.currency) == ("FA-2026-0042", "380", "EUR")
    assert invoice.seller.name == "Atelier Lumière+Fils SARL"  # caractère d'échappement
    assert (invoice.seller.country, invoice.buyer.name) == ("FR", "Grand Marché Test SA")
    back = read_ubl(write_ubl(invoice))
    assert compute_totals(back) == compute_totals(invoice)
    totals = compute_totals(invoice)
    assert (totals.tax_exclusive, totals.tax_total, totals.payable) == (
        Decimal("832.10"),
        Decimal("125.17"),
        Decimal("957.27"),
    )


def test_price_basis_and_unit_are_kept_not_recomputed(edi):
    _, screws, labour = invoice_of(edi).lines
    assert (screws.unit_price, screws.base_quantity, screws.unit_code) == (
        Decimal("12.00"),
        Decimal(100),
        "H87",
    )
    assert labour.unit_code == "HUR" and labour.vat_rate == Decimal(10)


def test_missing_price_basis_means_price_per_unit(edi):
    ((_, p),) = edifact_invoic.parse(edi)
    assert p["lines"][0]["prices"][0]["basis"] == ""
    assert invoice_of(edi).lines[0].base_quantity == 1


def test_invoicee_is_the_buyer_when_present(edi):
    text = add_after(
        edi,
        "RFF+VA:FR98765432109",
        "NAD+IV+3000000000031::9++Centrale Fictive SAS+1 rue X+Lille++59000+FR",
    )
    assert invoice_of(text).buyer.name == "Centrale Fictive SAS"


@pytest.mark.parametrize(
    "old,new,fragment",
    [
        ("BGM+380+", "BGM+384+", "type de document BGM « 384 »"),
        ("FA-2026-0042+9'", "FA-2026-0042+31'", "copie ou un doublon"),
        ("FA-2026-0042+9'", "FA-2026-0042'", "BGM fonction «  »"),
        ("DTM+137:20261215:102", "DTM+137:20261215:203", "seul 102"),
        ("DTM+137:20261215:102", "DTM+137:20261340:102", "AAAAMMJJ"),
        ("DTM+137:20261215:102", "DTM+35:20261215:102", "0 date(s)"),
        ("CUX+2:EUR:4", "CUX+3:EUR:4", "CUX+2"),
        ("QTY+47:4:PCE", "QTY+47:4:XYZ", "ligne 1 : unité « XYZ »"),
        ("QTY+47:4:PCE", "QTY+47:4", "ligne 1 : unité «  »"),
        ("QTY+47:4:PCE", "QTY+46:4:PCE", "ligne 1 : 0 segment(s) QTY+47"),
        ("QTY+47:4:PCE", "QTY+47:quatre:PCE", "« quatre » n'est pas un nombre"),
        ("PRI+AAA:89.90", "PRI+AAB:89.90", "ligne 1 : 0 segment(s) PRI+AAA"),
        ("PRI+AAA:12.00:::100:PCE", "PRI+AAA:12.00:::0:PCE", "ligne 2 : quantité, prix ou base"),
        ("TAX+7+VAT+++:::20+S'\nLIN+2", "TAX+7+VAT+++:::20+Z'\nLIN+2", "catégorie « Z »"),
        ("TAX+7+VAT+++:::20+S'\nLIN+2", "TAX+7+VAT+++:::0+S'\nLIN+2", "à 0 %"),
        ("69001+FR", "69001+", "pays manquant sur NAD+SU"),
        ("++Grand Marché Test SA+", "++Grand Marché:Test SA+", "2 composants de nom"),
        ("IMD+F++:::Perceuse sans fil 18 V", "IMD+F++:::Perceuse sans:fil 18 V", "ligne 1 : 2"),
        ("MOA+203:60.00", "MOA+203:60.01", "ligne 2 : MOA+203 60.01 ≠"),
        ("MOA+203:60.00", "MOA+204:60.00", "ligne 2 : 0 segment(s) MOA+203"),
        ("LIN+2++", "LIN+1++", "ligne 1 en double"),
    ],
)
def test_nothing_is_guessed(edi, old, new, fragment):
    with pytest.raises(PermanentError) as err:
        invoice_of(edit(edi, old, new))
    assert fragment in str(err.value)


def test_allowances_and_charges_are_refused_not_ignored(edi):
    text = add_after(edi, "CUX+2:EUR:4", "ALC+A+++1+DI")
    with pytest.raises(PermanentError, match="ALC"):
        invoice_of(text)


def test_two_partners_with_the_same_role_are_ambiguous(edi):
    text = add_after(
        edi, "RFF+VA:FR98765432109", "NAD+SU+3000000000099::9++Autre SARL+1 rue Y+Nice++06000+FR"
    )
    with pytest.raises(PermanentError, match="2 segment"):
        invoice_of(text)


def test_without_buyer_nor_invoicee_there_is_no_invoice(edi):
    text = edit(edi, "NAD+BY+", "NAD+DP+")
    with pytest.raises(PermanentError, match="0 segment.*NAD\\+BY"):
        invoice_of(text)


def test_one_cent_of_vat_difference_blocks_the_invoice(edi):
    with pytest.raises(PermanentError, match=r"125\.18 dans le message, 125\.17"):
        invoice_of(edit(edi, "MOA+176:125.17", "MOA+176:125.18"))


def test_missing_vat_total_means_vat_cannot_be_verified(edi):
    with pytest.raises(PermanentError, match="invérifiable"):
        invoice_of(edit(edi, "MOA+176:125.17", "MOA+79:125.17"))


# --- Pipeline réel (PostgreSQL, plateforme fictive, Schematron officiel) ------------------


def drain(conn, flow):
    end = time.monotonic() + 20
    while conn.execute("SELECT 1 FROM job WHERE NOT dead").fetchone():
        if not work_once(conn, flow):
            time.sleep(0.005)
        assert time.monotonic() < end, "la file ne se vide pas"


def ingest(conn, text):
    return [store.ingest(conn, edifact_invoic.SOURCE, k, p) for k, p in edifact_invoic.parse(text)]


def test_invoic_goes_all_the_way_and_resend_is_a_duplicate(conn, platform, edi):
    assert ingest(conn, edi) == ["created"]
    # Même facture, autre échange (référence et date de préparation différentes) : doublon.
    resent = edit(edit(edi, "REF0042'\nUNH", "REF0099'\nUNH"), "UNZ+1+REF0042", "UNZ+1+REF0099")
    resent = edit(resent, "261215:0930", "261216:1005")
    assert ingest(conn, resent) == ["duplicate"]
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    row = conn.execute("SELECT state, source FROM message").fetchone()
    assert (row["state"], row["source"]) == ("accepted", "edifact")
    assert len(platform.state.flux) == 1


def test_changed_content_after_delivery_is_a_conflict_not_a_second_flux(conn, platform, edi):
    ingest(conn, edi)
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    changed = edit(edi, "QTY+47:4:PCE", "QTY+47:5:PCE")
    assert ingest(conn, changed) == ["conflict"]
    assert len(platform.state.flux) == 1


def test_bad_invoic_stops_with_a_message_an_accountant_can_use(conn, platform, edi):
    ingest(conn, edit(edi, "QTY+47:500:PCE", "QTY+47:500:XYZ"))
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    assert conn.execute("SELECT state FROM message").fetchone()["state"] == "failed"
    error = conn.execute(
        "SELECT detail->>'error' AS e FROM event WHERE kind = 'failed'"
    ).fetchone()["e"]
    assert "ligne 2" in error and "XYZ" in error
    assert not platform.state.flux


def test_corrected_invoic_restarts_a_failed_one(conn, platform, edi):
    ingest(conn, edit(edi, "QTY+47:500:PCE", "QTY+47:500:XYZ"))
    flow = Pipeline(PlatformClient(platform.url), poll_delay=0)
    drain(conn, flow)
    assert ingest(conn, edi) == ["revised"]
    drain(conn, flow)
    assert conn.execute("SELECT state FROM message").fetchone()["state"] == "accepted"


# --- Ligne de commande -------------------------------------------------------------------


def test_cli_queues_files_and_reports_unreadable_ones(dsn, edi, tmp_path):
    good, bad = tmp_path / "bon.edi", tmp_path / "mauvais.edi"
    good.write_bytes(edi.encode("iso-8859-1"))
    bad.write_bytes(edit(edi, "UNZ+1+", "UNZ+2+").encode("iso-8859-1"))
    env = {"HUB_DSN": dsn, "PATH": "/usr/bin:/bin"}
    run = subprocess.run(
        [sys.executable, "-m", "erp_hub.cli", "edifact", str(bad), str(good), str(good)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 1
    assert "mauvais.edi : refusé, Compteur UNZ" in run.stderr
    lines = run.stdout.splitlines()
    assert lines[0].endswith("3000000000017/FA-2026-0042 created")
    assert lines[1].endswith("3000000000017/FA-2026-0042 duplicate")
