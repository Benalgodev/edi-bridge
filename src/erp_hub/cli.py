"""Commande ``erp-hub``. Configuration par variables d'environnement (voir compose.yaml)."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
from uuid import UUID

from . import pipeline, store
from .connectors.odoo import OdooClient
from .connectors.platform import PlatformClient
from .errors import TransientError


def main() -> None:
    parser = argparse.ArgumentParser(prog="erp-hub", description="Hub d'intégration ERP")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="crée ou met à jour le schéma")
    run = commands.add_parser("run", help="collecte les factures et traite la file")
    run.add_argument("--drain", action="store_true", help="une collecte, puis s'arrête file vide")
    commands.add_parser("status", help="état de chaque facture et dernière erreur")
    commands.add_parser("replay", help="relance une facture en échec").add_argument("id", type=UUID)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    with store.connect(os.environ["HUB_DSN"]) as conn:
        store.migrate(conn)
        if args.command == "run":
            _run(conn, args.drain)
        elif args.command == "status":
            _status(conn)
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


def _status(conn: store.Connection) -> None:
    for row in conn.execute(
        """SELECT m.id, m.business_key, m.state, m.external_id,
                  (SELECT last_error FROM job WHERE message_id = m.id AND dead LIMIT 1) AS error
           FROM message m ORDER BY m.received_at"""
    ):
        print(
            f"{row['id']}  {row['business_key']:<20} {row['state']:<10} "
            f"{row['external_id'] or '-':<13} {row['error'] or ''}"
        )


if __name__ == "__main__":
    main()
