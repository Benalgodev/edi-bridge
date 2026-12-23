"""Démo Pages : l'enregistrement vient du vrai pipeline, les pages n'ont ni serveur ni script."""

import json
import re
from pathlib import Path

from erp_hub import demo_site

from .conftest import ADMIN

RECORDING = Path(__file__).parent.parent / "demo" / "enregistrement.json"


def test_recording_comes_from_the_real_pipeline():
    rec = demo_site.enregistrer(ADMIN)
    states = {i["business_key"]: i["state"] for i in rec["factures"]}
    assert states == {
        "1:INV/2026-001": "accepted",
        "1:INV/2026-002": "accepted",
        "1:INV/2026-003": "accepted",
        "1:INV/2026-004": "failed",
        "1:INV/2026-005": "refused",
    }
    assert rec["depots_plateforme"] == 4  # 003 : accusé perdu, redépôt, un seul flux ; 004 : rien
    retries = {
        i["business_key"]: sum(e["kind"] == "retry" for e in i["events"]) for i in rec["factures"]
    }
    assert retries["1:INV/2026-002"] == 2 and retries["1:INV/2026-003"] == 1


def test_committed_recording_matches_the_scenarios():
    rec = json.loads(RECORDING.read_text(encoding="utf-8"))
    assert set(rec["scenarios"]) == {f"1:{n}" for n, *_ in demo_site.SCENARIOS}
    assert rec["depots_plateforme"] == 4 and len(rec["factures"]) == 5


def test_static_site_is_self_contained_and_says_it_is_a_recording(tmp_path):
    rec = json.loads(RECORDING.read_text(encoding="utf-8"))
    files = demo_site.construire(rec, tmp_path)
    assert len(files) == 1 + len(rec["factures"])
    for path in files:
        page = path.read_text(encoding="utf-8")
        assert "<strong>Enregistrement</strong>" in page
        assert "<form" not in page and "<script" not in page
        assert 'href="/' not in page
        for target in re.findall(r'href="([^"#]+\.html)"', page):
            assert (tmp_path / target).exists(), target
