"""Démo en ligne de la console : un passage réel enregistré, rejoué en pages statiques.

``enregistrer`` fait tourner le vrai pipeline contre un vrai PostgreSQL et la plateforme fictive
(pannes injectées) puis écrit un JSON. ``construire`` n'utilise que ce JSON : aucune base, aucun
serveur. Les pages sont produites par les fonctions de rendu de ``web`` (celles de la console).

    python -m erp_hub.demo_site enregistrer DSN demo/enregistrement.json
    python -m erp_hub.demo_site construire demo/enregistrement.json site/
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from . import query, store, web
from .connectors.platform import PlatformClient
from .pipeline import Pipeline, work_once
from .sim.platform import Simulator

# (numéro, pannes injectées au dépôt, modifications de la facture, ce qui doit se passer)
SCENARIOS: list[tuple[str, list[str], dict[str, Any], str]] = [
    ("INV/2026-001", [], {}, "Cas nominal : aucune panne."),
    (
        "INV/2026-002",
        ["503", "429"],
        {},
        "La plateforme répond 503 (maintenance) puis 429 (trop de requêtes) : le hub réessaie.",
    ),
    (
        "INV/2026-003",
        ["accuse-perdu"],
        {},
        "La plateforme accepte le dépôt mais la réponse est perdue : le hub redépose avec la "
        "même clé d'idempotence, la plateforme ne crée qu'un flux.",
    ),
    (
        "INV/2026-004",
        [],
        {"total": "1.00"},
        "Total incohérent avec les lignes : erreur définitive, rien n'est déposé, la facture "
        "retourne au comptable.",
    ),
    (
        "INV/2026-005",
        [],
        {"lines_name": "Commande REFUSEE (refus simulé par la plateforme)"},
        "Déposée, puis refusée par la plateforme (statut 210) : état final refused.",
    ),
]


def _payload(number: str, **changes: Any) -> dict[str, Any]:
    name = changes.pop("lines_name", "Porte")
    tax = {
        "xid": "account.1_tva_normale",
        "name": "20% G",
        "rate": "20.0",
        "kind": "percent",
        "included": False,
        "note": "",
    }
    base: dict[str, Any] = {
        "id": 1,
        "number": number,
        "type": "out_invoice",
        "date": "2026-12-14",
        "due": "2027-01-13",
        "currency": "EUR",
        "seller": {
            "name": "Menuiserie Fictive",
            "vat": "FR66000000018",
            "registry": "00000001800011",
            "country": "FR",
        },
        "buyer": {
            "name": "Hôtel Imaginaire",
            "vat": "FR90000000026",
            "registry": "000000026",
            "country": "FR",
        },
        "untaxed": "100.00",
        "tax": "20.00",
        "total": "120.00",
        "lines": [
            {
                "id": 1,
                "name": name,
                "qty": "2.0",
                "price": "50.0",
                "subtotal": "100.0",
                "unit": "uom.product_uom_unit",
                "taxes": [tax],
            }
        ],
    }
    return {**base, **changes}


def _plain(value: Any) -> Any:
    """Valeurs JSON : dates en ISO, identifiants en texte."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _drain(conn: store.Connection, flow: Pipeline) -> None:
    end = time.monotonic() + 30
    while conn.execute("SELECT 1 FROM job WHERE NOT dead").fetchone():
        if not work_once(conn, flow):
            time.sleep(0.005)
        if time.monotonic() > end:
            raise TimeoutError("la file ne se vide pas")


def enregistrer(admin_dsn: str) -> dict[str, Any]:
    """Rejoue les scénarios dans un schéma jetable et renvoie l'enregistrement."""
    schema = f"demo_{uuid.uuid4().hex[:10]}"
    store.BACKOFF_BASE = 0.001  # reprises accélérées : l'enregistrement n'attend pas des minutes
    sim = Simulator()
    threading.Thread(target=sim.serve_forever, args=(0.01,), daemon=True).start()
    try:
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(f"CREATE SCHEMA {schema}")
            try:
                dsn = psycopg.conninfo.make_conninfo(admin_dsn, options=f"-csearch_path={schema}")
                with store.connect(dsn) as conn:
                    store.migrate(conn)
                    flow = Pipeline(PlatformClient(sim.url), poll_delay=0)
                    scenarios: dict[str, Any] = {}
                    for number, faults, changes, expected in SCENARIOS:
                        sim.state.faults.extend(faults)
                        store.ingest(conn, "odoo", f"1:{number}", _payload(number, **changes))
                        _drain(conn, flow)
                        sim.state.faults.clear()
                        scenarios[f"1:{number}"] = {"pannes": faults, "attendu": expected}
                    rows = query.search(conn, limit=query.MAX_LIMIT).rows
                    invoices = [_plain(query.history(conn, r["id"])) for r in rows]
                    listing = _plain(rows)
            finally:
                admin.execute(f"DROP SCHEMA {schema} CASCADE")
        return {
            "enregistre_le": datetime.now().astimezone().isoformat(timespec="seconds"),
            "scenarios": scenarios,
            "depots_plateforme": len(sim.state.flux),
            "liste": listing,
            "factures": invoices,
        }
    finally:
        sim.shutdown()
        sim.server_close()


def _revive(info: dict[str, Any]) -> dict[str, Any]:
    out = {**info, "received_at": datetime.fromisoformat(info["received_at"])}
    out["events"] = [{**e, "at": datetime.fromisoformat(e["at"])} for e in info["events"]]
    out["jobs"] = [{**j, "run_at": datetime.fromisoformat(j["run_at"])} for j in info["jobs"]]
    return out


def _static(body: str) -> str:
    """Adapte le HTML de la console à des pages sans serveur."""
    body = re.sub(r'<form class="filters".*?</form>', "", body, flags=re.S)
    body = re.sub(
        r'<form method="post".*?</form><p class="mute">.*?</p>',
        '<p class="mute">Relance indisponible dans la démo (pas de serveur).</p>',
        body,
        flags=re.S,
    )
    body = re.sub(r'href="/invoice/([0-9a-f-]+)"', r'href="facture-\1.html"', body)
    return body.replace('href="/"', 'href="index.html"')


def construire(recording: dict[str, Any], out: Path) -> list[Path]:
    """Écrit ``index.html`` et une page par facture ; renvoie les fichiers écrits."""
    out.mkdir(parents=True, exist_ok=True)
    invoices = [_revive(i) for i in recording["factures"]]
    when = web._e(recording["enregistre_le"][:16].replace("T", " "))
    banner = (
        '<div class="note"><strong>Enregistrement</strong> d\'un passage réel du hub '
        f"({when}) contre PostgreSQL et une plateforme fictive. "
        "Rien ici n'est en direct : aucune donnée réelle, aucune relance possible. "
        f"{recording['depots_plateforme']} flux déposés pour {len(invoices)} factures.</div>"
    )
    rows = [
        {**r, "received_at": datetime.fromisoformat(r["received_at"])} for r in recording["liste"]
    ]
    scenario_rows = "".join(
        f"<tr><td>{web._e(key)}</td><td>{web._e(', '.join(s['pannes']) or '-')}</td>"
        f"<td>{web._e(s['attendu'])}</td></tr>"
        for key, s in recording["scenarios"].items()
    )
    listing = (
        banner
        + _static(web.render_list(query.Page(rows, None), {}))
        + '<h2>Scénarios joués</h2><div class="table"><table><thead><tr><th>Facture</th>'
        f"<th>Pannes injectées</th><th>Attendu</th></tr></thead><tbody>{scenario_rows}"
        "</tbody></table></div>"
    )
    written = []
    path = out / "index.html"
    path.write_text(web._page("Démo : suivi des factures", listing)[1], encoding="utf-8")
    written.append(path)
    for info in invoices:
        page = banner + _static(web.render_history(info))
        path = out / f"facture-{info['id']}.html"
        path.write_text(web._page(info["business_key"], page)[1], encoding="utf-8")
        written.append(path)
    return written


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "enregistrer":
        recording = enregistrer(argv[1])
        Path(argv[2]).write_text(
            json.dumps(recording, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        return 0
    if len(argv) == 3 and argv[0] == "construire":
        recording = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        print(f"{len(construire(recording, Path(argv[2])))} pages")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
