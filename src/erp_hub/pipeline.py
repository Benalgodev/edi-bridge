"""Étapes d'une facture : map → validate → deliver → track → writeback.

Chaque étape est rejouable : elle peut s'exécuter deux fois (worker tué juste avant la
validation) sans produire deux effets. C'est « au moins une fois » + idempotence.
"""

from __future__ import annotations

import hashlib
import logging
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from einvoice_core import write_ubl
from einvoice_core.schematron import validate as schematron

from . import store
from .connectors import edifact_invoic, edifact_orders, odoo, odoo_orders, sap_idoc
from .connectors.platform import PlatformClient
from .errors import LeaseLost, PermanentError, TransientError
from .store import Advance, Connection, Job

log = logging.getLogger("erp_hub")
MAPPERS: dict[str, Callable[[dict[str, Any]], Any]] = {
    odoo.SOURCE: odoo.to_invoice,
    sap_idoc.SOURCE: sap_idoc.to_invoice,
    edifact_invoic.SOURCE: edifact_invoic.to_invoice,
}
FINAL = {205: "accepted", 210: "refused", 213: "refused"}
LABELS = {
    "accepted": "Facture approuvée",
    "refused": "Facture refusée",
    "failed": "Facture non transmise",
}


@dataclass
class Pipeline:
    platform: PlatformClient
    odoo: odoo.OdooClient | None = None
    poll_delay: float = 30.0

    def run(self, step: str, msg: dict[str, Any]) -> Advance:
        handler: Callable[[dict[str, Any]], Advance] = getattr(self, f"_{step}")
        return handler(msg)

    def _quote(self, msg: dict[str, Any]) -> Advance:
        """Commande entrante : crée (ou retrouve) le devis Odoo. Étape finale, sans suite."""
        order = edifact_orders.to_order(msg["payload"])
        if self.odoo is None:
            raise TransientError("client Odoo non configuré : la commande reste en attente")
        quote_id, created = odoo_orders.create_order(self.odoo, order)
        return Advance(
            "quoted",
            {"sale_order": quote_id, "created": created},
            "quoted",
            external_id=str(quote_id),
        )

    def _map(self, msg: dict[str, Any]) -> Advance:
        try:
            ubl = write_ubl(MAPPERS[msg["source"]](msg["payload"]))
        except ValueError as exc:
            raise PermanentError(str(exc)) from exc
        return Advance("mapped", {"bytes": len(ubl)}, "mapped", ubl=ubl, next_step="validate")

    def _validate(self, msg: dict[str, Any]) -> Advance:
        fatal = [v for v in schematron(bytes(msg["ubl"])) if v.severity == "fatal"]
        if fatal:
            raise PermanentError(" ; ".join(f"{v.rule} {v.message}" for v in fatal[:5]))
        return Advance("validated", {}, "validated", next_step="deliver")

    def _deliver(self, msg: dict[str, Any]) -> Advance:
        # Clé dérivée du message, pas de la tentative : tous les essais visent le même flux.
        key = hashlib.sha256(msg["id"].bytes + bytes(msg["ubl"])).hexdigest()
        flux_id = self.platform.deposit(bytes(msg["ubl"]), key)
        return Advance(
            "delivered",
            {"flux": flux_id},
            "delivered",
            external_id=flux_id,
            next_step="track",
            delay=self.poll_delay,
        )

    def _track(self, msg: dict[str, Any]) -> Advance:
        code, reason = self.platform.status(msg["external_id"])
        if code not in FINAL:
            # Pas une erreur : on repasse plus tard sans consommer de tentative.
            return Advance("status", {"code": code}, next_step="track", delay=self.poll_delay)
        return Advance(
            "status", {"code": code, "reason": reason}, FINAL[code], next_step="writeback"
        )

    def _writeback(self, msg: dict[str, Any]) -> Advance:
        if msg["source"] != odoo.SOURCE or self.odoo is None:
            return Advance("closed", {"writeback": False})
        text = LABELS[msg["state"]]
        if msg.get("reason"):
            text += f" : {msg['reason']}"
        # Le marqueur dépend du texte : un nouvel échec, pour un autre motif, est bien signalé.
        marker = f"hub-{str(msg['id'])[:8]}-{zlib.crc32(text.encode()):08x}"
        posted = odoo.write_back(self.odoo, msg["payload"]["id"], marker, text)
        return Advance("closed", {"writeback": posted})


def work_once(conn: Connection, pipeline: Pipeline, lease: float = store.LEASE_SECONDS) -> bool:
    """Traite un job. Retourne False s'il n'y avait rien à faire."""
    job = store.claim(conn, lease)
    if job is None:
        return False
    try:
        try:
            store.complete(conn, job, pipeline.run(job.step, _context(conn, job)))
        except TransientError as exc:
            store.retry(conn, job, str(exc), exc.retry_after)
        except PermanentError as exc:
            store.reject(conn, job, str(exc), notify=job.step != "writeback")
        except LeaseLost:
            raise
        except Exception as exc:  # bug inattendu : jamais perdu, finit en file morte
            log.exception("étape %s du message %s", job.step, job.message_id)
            store.retry(conn, job, f"{type(exc).__name__} : {exc}")
    except LeaseLost as exc:
        log.warning("%s, résultat ignoré", exc)
    return True


def _context(conn: Connection, job: Job) -> dict[str, Any]:
    msg = store.load(conn, job.message_id)
    if job.step == "writeback":
        row = conn.execute(
            """SELECT coalesce(detail->>'error', detail->>'reason') AS reason FROM event
               WHERE message_id = %s AND kind IN ('failed', 'status') ORDER BY id DESC LIMIT 1""",
            (job.message_id,),
        ).fetchone()
        msg["reason"] = row["reason"] if row else None
    return msg


def collect(conn: Connection, client: odoo.OdooClient) -> dict[str, int]:
    """Collecte les factures Odoo.

    Le curseur n'avance qu'à la fin d'un passage complet : interrompu, il sera refait en entier.
    """
    counts = {"created": 0, "duplicate": 0, "revised": 0, "conflict": 0}
    failed = store.failed_payload_ids(conn, odoo.SOURCE)
    newest = ""
    for key, written_at, payload in odoo.fetch(client, store.get_cursor(conn, odoo.SOURCE), failed):
        counts[store.ingest(conn, odoo.SOURCE, key, payload)] += 1
        newest = max(newest, written_at)
    if newest:
        store.set_cursor(conn, odoo.SOURCE, newest)
    return counts
