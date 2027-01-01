"""Lecture seule pour la console de suivi : recherche paginée et historique d'une facture.

Rien ici n'écrit : la relance d'une facture reste ``store.replay``.
Pagination par curseur (``received_at``, ``id``) et non par décalage : une facture reçue
pendant qu'on feuillette ne fait ni sauter ni répéter de ligne.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from .store import Connection

MAX_LIMIT = 200
_DEAD = "EXISTS (SELECT 1 FROM job j WHERE j.message_id = m.id AND j.dead)"
STATES = ("received", "mapped", "validated", "delivered", "accepted", "refused", "failed", "quoted")


@dataclass(frozen=True)
class Page:
    rows: list[dict[str, Any]]
    next_cursor: str | None


def _like(text: str) -> str:
    """Échappe % et _ : la recherche porte sur le texte tapé, pas sur un motif."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _encode(received_at: datetime, message_id: UUID) -> str:
    return f"{received_at.isoformat()}|{message_id}"


def _decode(cursor: str) -> tuple[datetime, UUID]:
    try:
        stamp, ident = cursor.split("|")
        return datetime.fromisoformat(stamp), UUID(ident)
    except ValueError as exc:
        raise ValueError(f"curseur invalide : {cursor!r}") from exc


def search(
    conn: Connection,
    *,
    text: str | None = None,
    states: Sequence[str] = (),
    source: str | None = None,
    blocked: bool | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> Page:
    """Factures, de la plus récente à la plus ancienne.

    ``text`` cherche dans le numéro de facture et l'identifiant de la plateforme.
    ``blocked`` : True = au moins une étape arrêtée (file morte) ; False = aucune.
    """
    unknown = set(states) - set(STATES)
    if unknown:
        raise ValueError(f"état inconnu : {sorted(unknown)}")
    limit = max(1, min(limit, MAX_LIMIT))
    where: list[str] = ["true"]
    params: list[Any] = []
    if text:
        where.append("(m.business_key ILIKE %s OR m.external_id ILIKE %s)")
        params += [_like(text)] * 2
    if states:
        where.append("m.state = ANY(%s)")
        params.append(list(states))
    if source:
        where.append("m.source = %s")
        params.append(source)
    if blocked is not None:
        where.append(_DEAD if blocked else "NOT " + _DEAD)
    if cursor:
        where.append("(m.received_at, m.id) < (%s, %s)")
        params += list(_decode(cursor))
    rows = conn.execute(
        f"""SELECT m.id, m.source, m.business_key, m.state, m.external_id, m.received_at,
                   (SELECT j.last_error FROM job j WHERE j.message_id = m.id AND j.dead
                    ORDER BY j.id LIMIT 1) AS error
            FROM message m WHERE {" AND ".join(where)}
            ORDER BY m.received_at DESC, m.id DESC LIMIT %s""",  # noqa: S608 (fragments fixes)
        (*params, limit + 1),
    ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return Page(rows, _encode(rows[-1]["received_at"], rows[-1]["id"]) if more else None)


def history(conn: Connection, message_id: UUID) -> dict[str, Any]:
    """La facture, son journal complet dans l'ordre, et les étapes encore en file."""
    message = conn.execute(
        """SELECT id, source, business_key, state, external_id, received_at
           FROM message WHERE id = %s""",
        (message_id,),
    ).fetchone()
    if message is None:
        raise LookupError(f"message {message_id} inconnu")
    events = conn.execute(
        "SELECT id, at, kind, detail FROM event WHERE message_id = %s ORDER BY id", (message_id,)
    ).fetchall()
    jobs = conn.execute(
        """SELECT step, attempts, run_at, dead, last_error FROM job
           WHERE message_id = %s ORDER BY id""",
        (message_id,),
    ).fetchall()
    return {**message, "events": events, "jobs": jobs}
