from pathlib import Path

import pytest

from erp_hub.connectors.edifact import parse_interchange
from erp_hub.connectors.edifact_errors import StructureError

SAMPLE = Path(__file__).parent.parent / "samples" / "invoic_d96a_minimal.edi"


def test_parse_sample():
    ich = parse_interchange(SAMPLE.read_text(encoding="utf-8"))
    assert ich.sender == "3000000000017" and ich.reference == "REF0001"
    (msg,) = ich.messages
    assert msg.type == "INVOIC"
    assert msg.find("BGM")[0].get(1) == "FA-2026-0042"
    assert msg.find("DTM")[0].get(0, 1) == "20261201"


def test_release_character():
    ich = parse_interchange(SAMPLE.read_text(encoding="utf-8"))
    assert ich.messages[0].find("NAD")[0].get(3) == "Atelier Lumière+Fils SARL"


def test_without_una_uses_default_separators():
    raw = SAMPLE.read_text(encoding="utf-8").replace("UNA:+.? '\n", "")
    assert parse_interchange(raw).messages[0].reference == "1"


@pytest.mark.parametrize(
    "old,new,fragment",
    [
        ("UNT+6+1", "UNT+7+1", "Compteur UNT"),
        ("UNT+6+1", "UNT+6+2", "Référence UNT"),
        ("UNZ+1+REF0001", "UNZ+2+REF0001", "Compteur UNZ"),
        ("UNZ+1+REF0001", "UNZ+1+AUTRE", "Référence UNZ"),
        ("UNH+1+INVOIC:D:96A:UN:EAN008'\n", "", "hors message"),
    ],
)
def test_structure_errors(old, new, fragment):
    raw = SAMPLE.read_text(encoding="utf-8").replace(old, new)
    with pytest.raises(StructureError, match=fragment):
        parse_interchange(raw)


def test_missing_terminator():
    with pytest.raises(StructureError, match="Terminateur"):
        parse_interchange("UNB+UNOC:3+A+B+261201:0930+R1'\nUNZ+0+R1")


def test_must_start_with_unb():
    with pytest.raises(StructureError, match="UNB"):
        parse_interchange("UNH+1+INVOIC:D:96A'UNZ+0+R1'")
