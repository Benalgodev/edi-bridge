"""Commande ``erp-hub``. Configuration par variables d'environnement (voir compose.yaml)."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from . import pipeline, query, store, web
from .connectors import edifact_invoic, edifact_orders, sap_idoc
from .connectors.edifact_errors import StructureError
from .connectors.odoo import OdooClient
from .connectors.platform import PlatformClient
from .errors import TransientError


def main() -> None:
    parser = argparse.ArgumentParser(prog="erp-hub", description="Hub d'intégration ERP")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="crée ou met à jour le schéma")
    run = commands.add_parser("run", help="collecte les factures et traite la file")
    run.add_argument("--drain", action="store_true", help="une collecte, puis s'arrête file vide")
    status = commands.add_parser("status", help="état de chaque facture et dernière erreur")
    status.add_argument("--state", action="append", default=[], choices=query.STATES)
    status.add_argument("--text", help="cherche dans le numéro de facture ou l'identifiant externe")
    status.add_argument("--blocked", action="store_true", help="seulement les étapes arrêtées")
    commands.add_parser("history", help="journal d'une facture").add_argument("id", type=UUID)
    idoc = commands.add_parser("idoc", help="met en file des IDoc INVOIC02 (fichiers XML)")
    idoc.add_argument("files", nargs="+", type=Path)
    edi = commands.add_parser("edifact", help="met en file des échanges EDIFACT INVOIC D96A")
    edi.add_argument("files", nargs="+", type=Path)
    orders = commands.add_parser("orders", help="met en file des commandes EDIFACT ORDERS D96A")
    orders.add_argument("files", nargs="+", type=Path)
    commands.add_parser("replay", help="relance une facture en échec").add_argument("id", type=UUID)
    serve = commands.add_parser("serve", help="console web de suivi (lecture et relance)")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument(
        "--expose",
        action="store_true",
        help="écoute sur toutes les interfaces (sans authentification)",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.command == "serve":
        dsn = os.environ["HUB_DSN"]
        with store.connect(dsn) as conn:
            store.migrate(conn)
        host = "0.0.0.0" if args.expose else "127.0.0.1"  # --expose : choix explicite
        server = web.serve(dsn, host, args.port)
        print(f"console : http://{host}:{args.port}/")
        server.serve_forever()
        return
    with store.connect(os.environ["HUB_DSN"]) as conn:
        store.migrate(conn)
        if args.command == "run":
            _run(conn, args.drain)
        elif args.command == "status":
            _status(conn, args.state, args.text, args.blocked or None)
        elif args.command == "idoc":
            sys.exit(_ingest_files(conn, args.files, sap_idoc.SOURCE, _read_idoc))
        elif args.command == "edifact":
            sys.exit(_ingest_files(conn, args.files, edifact_invoic.SOURCE, _read_edifact))
        elif args.command == "orders":
            sys.exit(_ingest_files(conn, args.files, edifact_orders.SOURCE, _read_orders))
        elif args.command == "history":
            _history(conn, args.id)
        elif args.command == "replay":
            print(f"{store.replay(conn, args.id)} étape(s) relancée(s)")


def _run(conn: store.Connection, drain: bool) -> None:
    env = os.environ
    client = OdooClient(env["ODOO_URL"], env["ODOO_DB"], env["ODOO_LOGIN"], env["ODOO_PASSWORD"])
    flow = pipeline.Pipeline(
        PlatformClient(env["PLATFORM_URL"]), client, float(env.get("POLL_DELAY", "30"))
    )
    stop = threading.Event()  # arrêt propre : on finit l'étape en cours
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        try:
            logging.info("collecte %s", pipeline.collect(conn, client))
        except TransientError as exc:
            logging.warning("collecte remise à plus tard : %s", exc)
        while not stop.is_set():
            if pipeline.work_once(conn, flow):
                continue
            if not drain or not conn.execute("SELECT 1 FROM job WHERE NOT dead").fetchone():
                break
            stop.wait(0.2)
        if drain:
            return
        stop.wait(float(env.get("COLLECT_DELAY", "15")))


def _read_idoc(path: Path) -> list[tuple[str, dict[str, Any]]]:
    return sap_idoc.parse(path.read_bytes())


def _read_edifact(path: Path) -> list[tuple[str, dict[str, Any]]]:
    return edifact_invoic.parse(edifact_invoic.decode(path.read_bytes()))


def _read_orders(path: Path) -> list[tuple[str, dict[str, Any]]]:
    return edifact_orders.parse(edifact_orders.decode(path.read_bytes()))


def _ingest_files(
    conn: store.Connection,
    files: list[Path],
    source: str,
    read: Callable[[Path], list[tuple[str, dict[str, Any]]]],
) -> int:
    """Un fichier illisible n'empêche pas les autres ; le code de sortie dit s'il y en a eu."""
    failures = 0
    for path in files:
        try:
            found = read(path)
        except (StructureError, UnicodeDecodeError, OSError) as exc:
            print(f"{path} : refusé, {exc}", file=sys.stderr)
            failures += 1
            continue
        for key, payload in found:
            print(f"{path} : {key} {store.ingest(conn, source, key, payload)}")
    return 1 if failures else 0


def _status(
    conn: store.Connection, states: list[str], text: str | None, blocked: bool | None
) -> None:
    cursor = None
    while True:
        page = query.search(conn, text=text, states=states, blocked=blocked, cursor=cursor)
        for row in page.rows:
            print(
                f"{row['id']}  {row['business_key']:<20} {row['state']:<10} "
                f"{row['external_id'] or '-':<13} {row['error'] or ''}"
            )
        if not (cursor := page.next_cursor):
            return


def _history(conn: store.Connection, message_id: UUID) -> None:
    info = query.history(conn, message_id)
    print(f"{info['business_key']}  {info['state']}  {info['external_id'] or '-'}")
    for event in info["events"]:
        print(f"{event['at']:%Y-%m-%d %H:%M:%S}  {event['kind']:<10} {event['detail']}")
    for job in info["jobs"]:
        print(f"en file : {job['step']} (échecs {job['attempts']}, arrêtée {job['dead']})")


if __name__ == "__main__":
    main()
