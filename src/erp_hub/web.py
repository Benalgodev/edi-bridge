"""Console de suivi : pages HTML servies par la bibliothèque standard (voir ADR 005).

Lecture par ``query``, une seule écriture : le bouton « Relancer », qui appelle ``store.replay``.
Pas d'authentification : le serveur n'écoute que sur la boucle locale, sauf demande explicite.
"""

from __future__ import annotations

import html
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import UUID

from . import query, store

_CSS = """
:root{--bg:#f7f8fa;--card:#fff;--ink:#1c2430;--mute:#5d6877;--line:#d9dee5;--accent:#1f5fbf;
--ok:#1d7a46;--ko:#b3261e;--wait:#8a5a00}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:64rem;margin:0 auto;padding:1rem}
h1{font-size:1.4rem;margin:.5rem 0 1rem}
a{color:var(--accent)}
form.filters{display:flex;flex-wrap:wrap;gap:.5rem;margin-bottom:1rem}
input,select,button{font:inherit;padding:.4rem .6rem;border:1px solid var(--line);
border-radius:6px;background:var(--card);color:var(--ink)}
button{cursor:pointer;background:var(--accent);border-color:var(--accent);color:#fff}
.table{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:8px}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:.5rem .75rem;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mute);font-weight:600;font-size:.85rem}
tr:last-child td{border-bottom:0}
.badge{display:inline-block;padding:0 .5rem;border-radius:99px;border:1px solid currentColor;
font-size:.85rem}
.accepted,.delivered,.quoted{color:var(--ok)}.failed,.refused{color:var(--ko)}
.received,.mapped,.validated{color:var(--wait)}
.err{color:var(--ko);font-size:.9rem}
.mute{color:var(--mute)}
pre{margin:0;white-space:pre-wrap;word-break:break-word;font-size:.85rem}
.note{background:#fff7e0;border:1px solid #e6cf8a;border-radius:6px;padding:.5rem .75rem;
margin:1rem 0}
nav{margin:1rem 0}
@media(max-width:600px){main{padding:.75rem}th,td{padding:.4rem .5rem}}
"""


def _e(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _page(title: str, body: str, status: HTTPStatus = HTTPStatus.OK) -> tuple[HTTPStatus, str]:
    doc = (
        '<!doctype html><html lang="fr"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{_e(title)}</title><style>{_CSS}</style></head>"
        f"<body><main>{body}</main></body></html>"
    )
    return status, doc


def _badge(state: str) -> str:
    return f'<span class="badge {_e(state)}">{_e(state)}</span>'


def render_list(page: query.Page, params: dict[str, str]) -> str:
    """Liste des factures et formulaire de filtres. ``params`` : filtres actifs, déjà validés."""
    options = "".join(
        f'<option value="{s}"{" selected" if params.get("state") == s else ""}>{s}</option>'
        for s in query.STATES
    )
    blocked = params.get("blocked", "")
    choices = (("", "Toutes"), ("1", "Arrêtées"), ("0", "Non arrêtées"))
    blocked_options = "".join(
        f'<option value="{v}"{" selected" if blocked == v else ""}>{label}</option>'
        for v, label in choices
    )
    rows = "".join(
        f'<tr><td><a href="/invoice/{r["id"]}">{_e(r["business_key"])}</a></td>'
        f"<td>{_badge(r['state'])}</td><td>{_e(r['source'])}</td>"
        f"<td>{_e(r['external_id']) or '<span class=mute>-</span>'}</td>"
        f"<td>{r['received_at']:%Y-%m-%d %H:%M:%S}</td>"
        f'<td class="err">{_e(r["error"])}</td></tr>'
        for r in page.rows
    )
    if not rows:
        rows = '<tr><td colspan="6" class="mute">Aucune facture ne correspond.</td></tr>'
    more = ""
    if page.next_cursor:
        kept = {k: v for k, v in params.items() if v}
        link = _e(urlencode({**kept, "cursor": page.next_cursor}))
        more = f'<nav><a href="/?{link}">Suivantes</a></nav>'
    return (
        "<h1>Suivi des factures</h1>"
        '<form class="filters" method="get" action="/">'
        f'<input name="text" placeholder="Numéro ou identifiant" value="{_e(params.get("text"))}">'
        '<select name="state" aria-label="État"><option value="">Tous les états</option>'
        f"{options}</select>"
        f'<select name="blocked" aria-label="Arrêt">{blocked_options}</select>'
        "<button>Filtrer</button></form>"
        '<div class="table"><table><thead><tr><th>Facture</th><th>État</th><th>Source</th>'
        f"<th>Identifiant plateforme</th><th>Reçue</th><th>Dernière erreur</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>{more}"
    )


def render_history(info: dict[str, Any], notice: str = "") -> str:
    """Facture, journal complet, étapes en file et bouton de relance si une étape est arrêtée."""
    events = "".join(
        f"<tr><td>{e['at']:%Y-%m-%d %H:%M:%S}</td><td>{_e(e['kind'])}</td>"
        f"<td><pre>{_e(json.dumps(e['detail'], ensure_ascii=False, default=str))}</pre></td></tr>"
        for e in info["events"]
    )
    jobs = "".join(
        f"<tr><td>{_e(j['step'])}</td><td>{j['attempts']}</td>"
        f"<td>{'arrêtée' if j['dead'] else 'en attente'}</td>"
        f"<td class=err>{_e(j['last_error'])}</td></tr>"
        for j in info["jobs"]
    )
    replay = ""
    if any(j["dead"] for j in info["jobs"]):
        replay = (
            f'<form method="post" action="/invoice/{info["id"]}/replay">'
            "<button>Relancer les étapes arrêtées</button></form>"
            '<p class="mute">À faire après avoir corrigé la cause dans l\'ERP.</p>'
        )
    note = f'<div class="note">{_e(notice)}</div>' if notice else ""
    jobs_table = (
        '<h2>Étapes en file</h2><div class="table"><table><thead><tr><th>Étape</th>'
        f"<th>Échecs</th><th>Statut</th><th>Erreur</th></tr></thead><tbody>{jobs}</tbody></table></div>"
        if jobs
        else ""
    )
    return (
        '<nav><a href="/">← Toutes les factures</a></nav>'
        f"<h1>{_e(info['business_key'])} {_badge(info['state'])}</h1>"
        f'<p class="mute">Source {_e(info["source"])} · identifiant plateforme '
        f"{_e(info['external_id']) or '-'} · reçue {info['received_at']:%Y-%m-%d %H:%M:%S}</p>"
        f"{note}{replay}{jobs_table}<h2>Journal</h2>"
        '<div class="table"><table><thead><tr><th>Date</th><th>Évènement</th><th>Détail</th></tr>'
        f"</thead><tbody>{events}</tbody></table></div>"
    )


def same_origin(headers: Any) -> bool:
    """Une écriture n'est acceptée que depuis une page de ce serveur (défense contre le CSRF)."""
    origin = headers.get("Origin")
    host = headers.get("Host")
    if not origin or not host:
        return False
    return bool(urlsplit(origin).netloc == host)


def make_handler(dsn: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "erp-hub"

        def log_message(self, format: str, *args: Any) -> None:  # silencieux dans les tests
            return

        def _send(self, status: HTTPStatus, body: str, location: str | None = None) -> None:
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'",
            )
            if location:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(data)

        def _error(self, status: HTTPStatus, message: str) -> None:
            self._send(
                *_page(
                    message, f'<nav><a href="/">← Retour</a></nav><h1>{_e(message)}</h1>', status
                )
            )

        def _invoice_id(self, parts: list[str]) -> UUID | None:
            try:
                return UUID(parts[1])
            except (IndexError, ValueError):
                return None

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            parts = [p for p in url.path.split("/") if p]
            args = {k: v[0] for k, v in parse_qs(url.query).items()}
            with store.connect(dsn) as conn:
                if not parts:
                    try:
                        page = query.search(
                            conn,
                            text=args.get("text") or None,
                            states=[args["state"]] if args.get("state") else [],
                            blocked={"1": True, "0": False}.get(args.get("blocked", "")),
                            cursor=args.get("cursor") or None,
                        )
                    except ValueError as exc:
                        return self._error(HTTPStatus.BAD_REQUEST, str(exc))
                    shown = {k: args.get(k, "") for k in ("text", "state", "blocked")}
                    return self._send(*_page("Suivi des factures", render_list(page, shown)))
                if len(parts) == 2 and parts[0] == "invoice" and (ident := self._invoice_id(parts)):
                    try:
                        info = query.history(conn, ident)
                    except LookupError:
                        return self._error(HTTPStatus.NOT_FOUND, "Facture inconnue")
                    notice = args.get("relance")
                    text = ""
                    if notice and notice.isdigit():
                        text = (
                            f"{int(notice)} étape(s) relancée(s)."
                            if int(notice)
                            else "Aucune étape arrêtée : rien à relancer."
                        )
                    return self._send(*_page(info["business_key"], render_history(info, text)))
            self._error(HTTPStatus.NOT_FOUND, "Page introuvable")

        def do_POST(self) -> None:
            parts = [p for p in urlsplit(self.path).path.split("/") if p]
            if not (len(parts) == 3 and parts[0] == "invoice" and parts[2] == "replay"):
                return self._error(HTTPStatus.NOT_FOUND, "Page introuvable")
            if not same_origin(self.headers):
                return self._error(HTTPStatus.FORBIDDEN, "Origine refusée")
            if (ident := self._invoice_id(parts)) is None:
                return self._error(HTTPStatus.NOT_FOUND, "Facture inconnue")
            with store.connect(dsn) as conn:
                count = store.replay(conn, ident)
            self._send(HTTPStatus.SEE_OTHER, "", f"/invoice/{ident}?relance={count}")

    return Handler


def serve(dsn: str, host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(dsn))
