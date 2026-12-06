"""Erreurs de structure remontées avec leur position, pour un diagnostic exploitable."""


class StructureError(ValueError):
    """Message EDI mal formé (segment, compteur ou enveloppe invalide).

    `position` est le rang (1-based) du segment fautif, 0 si non applicable.
    """

    def __init__(self, message: str, position: int = 0):
        self.position = position
        suffix = f" (segment n°{position})" if position else ""
        super().__init__(f"{message}{suffix}")
