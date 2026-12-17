"""Client de la plateforme agréée (fictive) : dépôt et suivi d'un flux."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from ..errors import PermanentError, TransientError


class PlatformClient:
    def __init__(self, url: str, timeout: float = 10):
        self.url, self.timeout = url.rstrip("/"), timeout

    def deposit(self, ubl: bytes, idempotency_key: str) -> str:
        """Dépose une facture. Même clé = même flux : on peut redéposer sans risque.

        Cas critique : la plateforme accepte, mais la réponse se perd. Sans clé, rejouer
        créerait une seconde facture chez le client.
        """
        answer = self._send(
            "POST",
            "/flux",
            ubl,
            {"Content-Type": "application/xml", "Idempotency-Key": idempotency_key},
        )
        return str(answer["id"])

    def status(self, flux_id: str) -> tuple[int, str]:
        answer = self._send("GET", f"/flux/{flux_id}")
        return int(answer["code"]), str(answer.get("motif") or "")

    def _send(
        self,
        method: str,
        path: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        request = urllib.request.Request(self.url + path, data, headers or {}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                result: dict[str, Any] = json.load(response)
                return result
        except urllib.error.HTTPError as exc:
            text = f"plateforme {exc.code} : {exc.read().decode(errors='replace')[:300]}"
            if exc.code in (408, 425, 429) or exc.code >= 500:
                after = exc.headers.get("Retry-After", "")
                raise TransientError(text, float(after) if after.isdigit() else None) from exc
            raise PermanentError(text) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as exc:
            raise TransientError(f"plateforme injoignable : {exc}") from exc
