"""Deux familles d'échec, car elles n'appellent pas la même réaction."""


class TransientError(Exception):
    """Panne passagère (réseau, 429, 5xx) : l'étape sera rejouée."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class PermanentError(Exception):
    """Rejouer ne servirait à rien (donnée invalide, 4xx) : il faut une correction humaine."""


class LeaseLost(Exception):
    """Un autre worker a repris le job : le résultat de celui-ci doit être jeté."""
