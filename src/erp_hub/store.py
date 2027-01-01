"""Persistance et file d'attente dans PostgreSQL.

Garanties :
- ingestion idempotente : la clé (source, facture) est unique ;
- un job n'est pris que par un worker à la fois (``FOR UPDATE SKIP LOCKED`` + bail) ;
- un worker tué libère son job à l'expiration du bail ;
- un worker resté bloqué puis réveillé ne peut plus rien écrire (jeton de bail périmé) ;
- l'avancement d'un message, son journal et son job suivant sont validés ensemble.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .errors import LeaseLost

LEASE_SECONDS = 60.0
MAX_ATTEMPTS = 8
BACKOFF_BASE, BACKOFF_CAP = 2.0, 3600.0

# Première étape d'un message selon sa source ; les factures commencent par « map ».
FIRST_STEP = {"edifact-orders": "quote"}

Connection = psycopg.Connection[dict[str, Any]]


@dataclass(frozen=True)
class Job:
    id: int
    message_id: UUID
    step: str
    attempts: int
    lease_token: int


@dataclass(frozen=True)
class Advance:
    """Résultat d'une étape : nouvel état, colonnes à écrire, étape suivante."""

    event: str
    detail: Mapping[str, Any]
    state: str | None = None
    ubl: bytes | None = None
    external_id: str | None = None
    next_step: str | None = None
    delay: float = 0.0


def connect(dsn: str) -> Connection:
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


def migrate(conn: Connection) -> None:
    sql = resources.files("erp_hub").joinpath("schema.sql").read_text(encoding="utf-8")
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(7041776)")  # un seul migrateur à la fois
        conn.execute(sql.encode())


def canonical_hash(payload: Mapping[str, Any]) -> bytes:
    """Empreinte indépendante de l'ordre des clés."""
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).digest()


def backoff(attempts: int, rng: random.Random | None = None) -> float:
    """Attente exponentielle avec gigue complète : évite que tout reparte au même instant."""
    ceiling = min(BACKOFF_CAP, BACKOFF_BASE * 2.0 ** min(attempts, 30))
    return (rng or random).uniform(0, ceiling)


def ingest(conn: Connection, source: str, business_key: str, payload: Mapping[str, Any]) -> str:
    """Enregistre une facture. Retourne ``created``, ``duplicate``, ``revised`` ou ``conflict``.

    Même numéro, contenu différent :
    - ``revised`` si elle était en échec sans avoir été déposée : la correction repart de zéro ;
    - ``conflict`` sinon. Une facture transmise est immuable : on trace, on ne renvoie pas.
    """
    digest = canonical_hash(payload)
    with conn.transaction():
        row = conn.execute(
            """INSERT INTO message (source, business_key, payload, payload_hash)
               VALUES (%s, %s, %s, %s) ON CONFLICT (source, business_key) DO NOTHING
               RETURNING id""",
            (source, business_key, Jsonb(payload), digest),
        ).fetchone()
        if row:
            _log(conn, row["id"], "received", {"source": source, "key": business_key})
            conn.execute(
                "INSERT INTO job (message_id, step) VALUES (%s, %s)",
                (row["id"], FIRST_STEP.get(source, "map")),
            )
            return "created"
        known = conn.execute(
            """SELECT id, payload_hash, state, external_id FROM message
               WHERE source = %s AND business_key = %s FOR UPDATE""",
            (source, business_key),
        ).fetchone()
        assert known is not None
        if bytes(known["payload_hash"]) == digest:
            return "duplicate"
        if known["state"] == "failed" and known["external_id"] is None:
            conn.execute(
                """UPDATE message SET payload = %s, payload_hash = %s,
                          state = 'received', ubl = NULL
                   WHERE id = %s""",
                (Jsonb(payload), digest, known["id"]),
            )
            conn.execute("DELETE FROM job WHERE message_id = %s", (known["id"],))
            _log(conn, known["id"], "revised", {"hash": digest.hex()})
            _enqueue(conn, known["id"], FIRST_STEP.get(source, "map"), 0)
            return "revised"
        seen = conn.execute(
            """SELECT 1 FROM event
               WHERE message_id = %s AND kind = 'conflict' AND detail->>'hash' = %s""",
            (known["id"], digest.hex()),
        ).fetchone()
        if not seen:
            _log(conn, known["id"], "conflict", {"hash": digest.hex()})
        return "conflict"


def claim(conn: Connection, lease: float = LEASE_SECONDS) -> Job | None:
    """Prend le job le plus ancien qui est dû, ou dont le bail a expiré."""
    row = conn.execute(
        """UPDATE job SET lease_token = lease_token + 1,
                  leased_until = clock_timestamp() + make_interval(secs => %s)
           WHERE id = (SELECT id FROM job
                       WHERE NOT dead AND run_at <= clock_timestamp()
                         AND (leased_until IS NULL OR leased_until < clock_timestamp())
                       ORDER BY run_at, id
                       FOR UPDATE SKIP LOCKED LIMIT 1)
           RETURNING id, message_id, step, attempts, lease_token""",
        (lease,),
    ).fetchone()
    return Job(**row) if row else None


def load(conn: Connection, message_id: UUID) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM message WHERE id = %s", (message_id,)).fetchone()
    if row is None:
        raise LookupError(f"message {message_id} inconnu")
    return row


def complete(conn: Connection, job: Job, result: Advance) -> None:
    """Valide l'étape. Tout ou rien : journal, état, et job suivant."""
    with conn.transaction():
        _release(conn, job, "DELETE FROM job")
        conn.execute(
            """UPDATE message SET state = coalesce(%s, state), ubl = coalesce(%s, ubl),
                      external_id = coalesce(%s, external_id) WHERE id = %s""",
            (result.state, result.ubl, result.external_id, job.message_id),
        )
        _log(conn, job.message_id, result.event, result.detail)
        if result.next_step:
            _enqueue(conn, job.message_id, result.next_step, result.delay)


def retry(conn: Connection, job: Job, error: str, delay: float | None = None) -> bool:
    """Reprogramme l'étape. Retourne False si le job part en file morte."""
    attempts = job.attempts + 1
    dead = attempts >= MAX_ATTEMPTS
    wait = backoff(attempts) if delay is None else delay
    with conn.transaction():
        _release(
            conn,
            job,
            """UPDATE job SET attempts = attempts + 1, leased_until = NULL, dead = %s,
                      last_error = %s, run_at = clock_timestamp() + make_interval(secs => %s)""",
            (dead, error, wait),
        )
        _log(
            conn,
            job.message_id,
            "dead" if dead else "retry",
            {"step": job.step, "attempt": attempts, "error": error},
        )
    return not dead


def reject(conn: Connection, job: Job, error: str, *, notify: bool) -> None:
    """Échec définitif : le message s'arrête, et l'ERP est prévenu si ``notify``."""
    with conn.transaction():
        _release(
            conn, job, "UPDATE job SET dead = true, leased_until = NULL, last_error = %s", (error,)
        )
        conn.execute("UPDATE message SET state = 'failed' WHERE id = %s", (job.message_id,))
        _log(conn, job.message_id, "failed", {"step": job.step, "error": error})
        if notify:
            _enqueue(conn, job.message_id, "writeback", 0)


def replay(conn: Connection, message_id: UUID) -> int:
    """Remet en file les étapes mortes d'un message, après correction."""
    with conn.transaction():
        rows = conn.execute(
            """UPDATE job SET dead = false, attempts = 0, run_at = clock_timestamp()
               WHERE message_id = %s AND dead RETURNING step""",
            (message_id,),
        ).fetchall()
        for row in rows:
            _log(conn, message_id, "replayed", {"step": row["step"]})
    return len(rows)


def failed_payload_ids(conn: Connection, source: str) -> list[int]:
    """Identifiants ERP des factures en échec, à relire au cas où elles auraient été corrigées."""
    rows = conn.execute(
        """SELECT (payload->>'id')::int AS id FROM message
           WHERE source = %s AND state = 'failed' AND external_id IS NULL""",
        (source,),
    )
    return [row["id"] for row in rows]


def get_cursor(conn: Connection, source: str) -> str | None:
    row = conn.execute(
        "SELECT position FROM cursor_position WHERE source = %s", (source,)
    ).fetchone()
    return row["position"] if row else None


def set_cursor(conn: Connection, source: str, position: str) -> None:
    """N'avance que vers l'avant, même si deux collecteurs tournent."""
    conn.execute(
        """INSERT INTO cursor_position VALUES (%s, %s) ON CONFLICT (source)
           DO UPDATE SET position = greatest(cursor_position.position, excluded.position)""",
        (source, position),
    )


def _release(conn: Connection, job: Job, sql: str, params: tuple[Any, ...] = ()) -> None:
    done = conn.execute(
        (sql + " WHERE id = %s AND lease_token = %s").encode(), (*params, job.id, job.lease_token)
    )
    if done.rowcount != 1:
        raise LeaseLost(f"job {job.id} repris par un autre worker")


def _enqueue(conn: Connection, message_id: UUID, step: str, delay: float) -> None:
    conn.execute(
        """INSERT INTO job (message_id, step, run_at)
           VALUES (%s, %s, clock_timestamp() + make_interval(secs => %s))
           ON CONFLICT (message_id, step) DO UPDATE
           SET dead = false, attempts = 0, leased_until = NULL, run_at = excluded.run_at""",
        (message_id, step, delay),
    )


def _log(conn: Connection, message_id: UUID, kind: str, detail: Mapping[str, Any]) -> None:
    conn.execute(
        "INSERT INTO event (message_id, kind, detail) VALUES (%s, %s, %s)",
        (message_id, kind, Jsonb(detail)),
    )
