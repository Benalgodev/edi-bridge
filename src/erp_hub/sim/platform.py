"""Plateforme agréée fictive, avec injection de pannes.

Les statuts reprennent les codes du cycle de vie de la réforme : 200 déposée, 202 reçue,
205 approuvée, 210 refusée, 213 rejetée. Aucun lien avec une plateforme réelle.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CBC = "{urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2}"
LIFECYCLE = (200, 202, 205)


@dataclass
class Flux:
    id: str
    number: str
    polls: int = 0
    refusal: str = ""


@dataclass
class State:
    flux: dict[str, Flux] = field(default_factory=dict)
    by_key: dict[str, str] = field(default_factory=dict)
    faults: deque[str] = field(default_factory=deque)  # panne à jouer au prochain dépôt
    lock: threading.Lock = field(default_factory=threading.Lock)


class Handler(BaseHTTPRequestHandler):
    server: Simulator

    def do_POST(self) -> None:
        state, body = self.server.state, self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with state.lock:
            fault = state.faults.popleft() if state.faults else ""
        if fault == "503":
            return self._reply(503, {"erreur": "maintenance"})
        if fault == "429":
            return self._reply(429, {"erreur": "trop de requêtes"}, {"Retry-After": "0"})
        key = self.headers.get("Idempotency-Key", "")
        if self.path != "/flux" or not key:
            return self._reply(400, {"erreur": "POST /flux avec Idempotency-Key attendu"})
        try:
            number = ET.fromstring(body).findtext(f"{CBC}ID", "")
        except ET.ParseError:
            return self._reply(422, {"erreur": "XML illisible"})
        with state.lock:  # dépôt et clé enregistrés ensemble
            if key not in state.by_key:
                flux = Flux(
                    uuid.uuid4().hex[:12],
                    number,
                    refusal="Commande inconnue" if b"REFUS" in body else "",
                )
                state.flux[flux.id] = flux
                state.by_key[key] = flux.id
            flux_id = state.by_key[key]
        if fault == "accuse-perdu":  # accepté, mais le client ne le saura pas
            self.close_connection = True
            self.connection.close()
            return None
        if fault == "lent":
            time.sleep(1.5)
        return self._reply(202, {"id": flux_id})

    def do_GET(self) -> None:
        if self.path == "/sante":
            return self._reply(200, {"ok": True})
        flux = self.server.state.flux.get(self.path.rpartition("/")[2])
        if flux is None:
            return self._reply(404, {"erreur": "flux inconnu"})
        code = LIFECYCLE[min(flux.polls, len(LIFECYCLE) - 1)]
        flux.polls += 1
        if code == 205 and flux.refusal:
            return self._reply(200, {"code": 210, "motif": flux.refusal})
        return self._reply(200, {"code": code})

    def _reply(self, status: int, body: object, headers: dict[str, str] | None = None) -> None:
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        for name, value in {
            "Content-Type": "application/json",
            "Content-Length": str(len(data)),
            **(headers or {}),
        }.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        pass


class Simulator(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        super().__init__((host, port), Handler)
        self.state = State()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def handle_error(self, request: object, client_address: object) -> None:
        pass  # les coupures de connexion sont volontaires


if __name__ == "__main__":
    Simulator("0.0.0.0", 8080).serve_forever()
