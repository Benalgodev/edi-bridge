"""IDoc INVOIC02 fictifs : lecture, correspondance EN 16931, puis traversée du pipeline réel."""

import re
import subprocess
import sys
import time
from decimal import Decimal

import pytest
from einvoice_core import compute_totals, read_ubl, write_ubl

from erp_hub import store
from erp_hub.connectors import sap_idoc
from erp_hub.connectors.edifact_errors import StructureError
from erp_hub.connectors.platform import PlatformClient
from erp_hub.errors import PermanentError
from erp_hub.pipeline import Pipeline, work_once


def payload_of(xml, **changes):
    ((_, p),) = sap_idoc.parse(xml)
    return {**p, **changes}


def edit(xml, old, new):
    assert old in xml
    return xml.replace(old, new, 1)


# --- Lecture -----------------------------------------------------------------------------


def test_parse_keeps_business_fields_only(idoc_xml):
    ((key, p),) = sap_idoc.parse(idoc_xml)
    assert key == "BRAUERPRD/9000004711"
    assert (p["doc_type"], p["currency"], p["date"]) == ("INVO", "EUR", "20261201")
    assert [x["role"] for x in p["partners"]] == ["RS", "RE"]
    assert [ln["pos"] for ln in p["lines"]] == ["000010", "000020", "000030"]
    assert "0000000000100001" not in repr(p)  # DOCNUM : technique, hors de la charge


def test_both_nestings_of_header_segments_are_read(idoc_xml):
    """Les segments d'en-tête peuvent être sous E1EDK01 ou à côté de lui."""
    flat = re.sub(r"(<E1EDK03.*?</E1EDK03>)", "", idoc_xml, flags=re.S)
    flat = edit(
        flat, "</E1EDK01>", "<E1EDK03><IDDAT>012</IDDAT><DATUM>20261201</DATUM></E1EDK03></E1EDK01>"
    )
    assert payload_of(flat)["date"] == "20261201"


@pytest.mark.parametrize(
    "xml,fragment",
    [
        ("<INVOIC02><IDOC>", "mal formé"),
        ("<ORDERS05><IDOC/></ORDERS05>", "seul INVOIC02"),
        ("<INVOIC02/>", "Aucun segment IDOC"),
        ('<!DOCTYPE x [<!ENTITY a "b">]><INVOIC02><IDOC/></INVOIC02>', "DTD"),
        ("<INVOIC02><IDOC><E1EDK01/></IDOC></INVOIC02>", "EDI_DC40"),
    ],
)
def test_structure_errors(xml, fragment):
    with pytest.raises(StructureError, match=fragment):
        sap_idoc.parse(xml)


@pytest.mark.parametrize(
    "old,new,fragment",
    [
        ("<IDOCTYP>INVOIC02</IDOCTYP>", "<IDOCTYP>INVOIC01</IDOCTYP>", "IDOCTYP"),
        ("<BELNR>9000004711</BELNR>", "<BELNR/>", "obligatoires"),
        ("<SNDPRN>BRAUERPRD</SNDPRN>", "", "obligatoires"),
    ],
)
def test_idoc_without_key_or_type_is_refused(idoc_xml, old, new, fragment):
    with pytest.raises(StructureError, match=fragment):
        sap_idoc.parse(edit(idoc_xml, old, new))


# --- Correspondance ----------------------------------------------------------------------


def test_mapping_round_trips_through_ubl(idoc_xml):
    inv = sap_idoc.to_invoice(payload_of(idoc_xml))
    back = read_ubl(write_ubl(inv))
    totals = compute_totals(back)
    assert (totals.tax_exclusive, totals.tax_total, totals.tax_inclusive) == (
        Decimal("203.00"),
        Decimal("38.57"),
        Decimal("241.57"),
    )
    assert inv.type_code == "380" and inv.seller.vat_id == "DE123456789"
    assert [ln.unit_code for ln in inv.lines] == ["H87", "KGM", "H87"]


def test_price_unit_and_discount_are_kept_not_recomputed(idoc_xml):
    """150 × 40,00 pour 100 = 60,00, NETWR 57,00 : remise de 3,00 sur la position."""
    third = sap_idoc.to_invoice(payload_of(idoc_xml)).lines[2]
    assert (third.base_quantity, third.line_allowances) == (Decimal(100), Decimal("3.00"))
    assert third.net_amount == Decimal("57.00")


@pytest.mark.parametrize(
    "old,new,fragment",
    [
        ("<BSART>INVO</BSART>", "<BSART>ZZZZ</BSART>", "BSART"),
        ("<CURCY>EUR</CURCY>", "<CURCY/>", "devise"),
        ("<DATUM>20261201</DATUM>", "<DATUM>01/12/2026</DATUM>", "AAAAMMJJ"),
        ("<PARVW>RS</PARVW>", "<PARVW>LF</PARVW>", "rôle RS"),
        ("<NAME1>Hartmann Werkzeughandel GmbH</NAME1>", "<NAME1/>", "NAME1"),
        ("<LAND1>DE</LAND1>", "<LAND1/>", "LAND1"),
        ("<MENEE>KGM</MENEE>", "<MENEE>XYZ</MENEE>", "sans équivalent Rec. 20"),
        ("<MENGE>10.000</MENGE>", "<MENGE>dix</MENGE>", "n'est pas un nombre"),
        ("<PEINH>100</PEINH>", "<PEINH>0</PEINH>", "négatifs ou nuls"),
        ("<NETWR>125.00</NETWR>", "<NETWR>130.00</NETWR>", "supérieur à quantité × prix"),
        ("<KTEXT>Graisse de montage</KTEXT>", "<KTEXT/>", "désignation"),
        ("<POSEX>000020</POSEX>", "<POSEX>000010</POSEX>", "en double"),
        ("<MSATZ>19.000</MSATZ><MWSBT>3.99", "<MSATZ>0.000</MSATZ><MWSBT>0", "à 0 %"),
    ],
)
def test_nothing_is_guessed(idoc_xml, old, new, fragment):
    with pytest.raises(PermanentError, match=fragment):
        sap_idoc.to_invoice(payload_of(edit(idoc_xml, old, new)))


def test_a_second_tax_on_a_line_is_refused(idoc_xml):
    extra = "<E1EDP04><MWSKZ>A1</MWSKZ><MSATZ>19.000</MSATZ><MWSBT>0.00</MWSBT></E1EDP04>"
    xml = edit(idoc_xml, "</E1EDP01>", extra + "</E1EDP01>")
    with pytest.raises(PermanentError, match="2 taxes"):
        sap_idoc.to_invoice(payload_of(xml))


def test_two_partners_with_the_same_role_are_ambiguous(idoc_xml):
    twin = "<E1EDKA1><PARVW>RE</PARVW><NAME1>Autre</NAME1><LAND1>DE</LAND1></E1EDKA1>"
    with pytest.raises(PermanentError, match="2 partenaire"):
        sap_idoc.to_invoice(payload_of(edit(idoc_xml, "</E1EDK01>", twin + "</E1EDK01>")))


def test_one_cent_of_vat_difference_blocks_the_invoice(idoc_xml):
    xml = edit(idoc_xml, "<MWSBT>38.57</MWSBT>", "<MWSBT>38.58</MWSBT>")
    with pytest.raises(PermanentError, match="total TVA : 38.58 dans l'IDoc, 38.57"):
        sap_idoc.to_invoice(payload_of(xml))


def test_missing_header_tax_means_vat_cannot_be_verified(idoc_xml):
    xml = re.sub(r"<E1EDK04.*?</E1EDK04>", "", idoc_xml, flags=re.S)
    with pytest.raises(PermanentError, match="invérifiable"):
        sap_idoc.to_invoice(payload_of(xml))


# --- Pipeline réel (PostgreSQL, plateforme fictive, Schematron officiel) ------------------


def drain(conn, flow):
    end = time.monotonic() + 20
    while conn.execute("SELECT 1 FROM job WHERE NOT dead").fetchone():
        if not work_once(conn, flow):
            time.sleep(0.005)
        assert time.monotonic() < end, "la file ne se vide pas"


def ingest(conn, xml):
    return [store.ingest(conn, sap_idoc.SOURCE, k, p) for k, p in sap_idoc.parse(xml)]


def test_idoc_goes_all_the_way_and_resend_is_a_duplicate(conn, platform, idoc_xml):
    assert ingest(conn, idoc_xml) == ["created"]
    # SAP renvoie le même document sous un autre numéro d'IDoc : pas de second flux.
    resent = edit(idoc_xml, "0000000000100001", "0000000000100002")
    assert ingest(conn, resent) == ["duplicate"]
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    row = conn.execute("SELECT state, source FROM message").fetchone()
    assert (row["state"], row["source"]) == ("accepted", "sap")
    assert len(platform.state.flux) == 1


def test_changed_content_after_delivery_is_a_conflict_not_a_second_flux(conn, platform, idoc_xml):
    ingest(conn, idoc_xml)
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    changed = edit(idoc_xml, "<MENGE>10.000</MENGE>", "<MENGE>11.000</MENGE>")
    assert ingest(conn, changed) == ["conflict"]
    assert len(platform.state.flux) == 1


def test_bad_idoc_stops_with_a_message_an_accountant_can_use(conn, platform, idoc_xml):
    ingest(conn, edit(idoc_xml, "<MENEE>KGM</MENEE>", "<MENEE>XYZ</MENEE>"))
    drain(conn, Pipeline(PlatformClient(platform.url), poll_delay=0))
    row = conn.execute("SELECT state FROM message").fetchone()
    assert row["state"] == "failed"
    error = conn.execute(
        "SELECT detail->>'error' AS e FROM event WHERE kind = 'failed'"
    ).fetchone()["e"]
    assert "position 000020" in error and "XYZ" in error
    assert not platform.state.flux  # rien n'est parti


def test_corrected_idoc_restarts_a_failed_one(conn, platform, idoc_xml):
    ingest(conn, edit(idoc_xml, "<MENEE>KGM</MENEE>", "<MENEE>XYZ</MENEE>"))
    flow = Pipeline(PlatformClient(platform.url), poll_delay=0)
    drain(conn, flow)
    assert ingest(conn, idoc_xml) == ["revised"]
    drain(conn, flow)
    assert conn.execute("SELECT state FROM message").fetchone()["state"] == "accepted"


# --- Ligne de commande -------------------------------------------------------------------


def test_cli_queues_files_and_reports_unreadable_ones(dsn, idoc_xml, tmp_path):
    good, bad = tmp_path / "bon.xml", tmp_path / "mauvais.xml"
    good.write_text(idoc_xml, encoding="utf-8")
    bad.write_text("<INVOIC02>", encoding="utf-8")
    env = {"HUB_DSN": dsn, "PATH": "/usr/bin:/bin"}
    run = subprocess.run(
        [sys.executable, "-m", "erp_hub.cli", "idoc", str(bad), str(good), str(good)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 1
    assert "mauvais.xml : refusé, XML mal formé" in run.stderr
    assert run.stdout.count("BRAUERPRD/9000004711 created") == 1
    assert run.stdout.count("BRAUERPRD/9000004711 duplicate") == 1
