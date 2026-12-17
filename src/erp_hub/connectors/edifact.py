"""Analyse syntaxique EDIFACT (ISO 9735) : enveloppe UNB/UNZ, messages UNH/UNT.

Gère le segment UNA (séparateurs), le caractère d'échappement (release) et
contrôle les compteurs de segments (UNT) et de messages (UNZ).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .edifact_errors import StructureError

_DEFAULT_SEPS = ":+.? '"  # composant, élément, décimal, release, (réservé), terminateur


@dataclass(frozen=True)
class Segment:
    """Un segment : étiquette et éléments, chacun étant une liste de composants."""

    tag: str
    elements: list[list[str]]
    position: int = 0

    def get(self, i: int, j: int = 0, default: str = "") -> str:
        """Composant j de l'élément i (0-based), `default` s'il est absent."""
        try:
            return self.elements[i][j]
        except IndexError:
            return default


@dataclass
class Message:
    """Un message UNH…UNT."""

    reference: str
    type: str
    segments: list[Segment] = field(default_factory=list)

    def find(self, tag: str) -> list[Segment]:
        """Tous les segments d'une étiquette donnée, dans l'ordre."""
        return [s for s in self.segments if s.tag == tag]


@dataclass
class Interchange:
    """Un échange UNB…UNZ."""

    sender: str
    recipient: str
    reference: str
    messages: list[Message] = field(default_factory=list)


def _split(text: str, sep: str, release: str) -> list[str]:
    """Découpe sur `sep` en respectant le caractère d'échappement."""
    parts, cur, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c == release and i + 1 < len(text):
            cur.append(text[i + 1])
            i += 2
            continue
        if c == sep:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return parts


def _tokenize(raw: str) -> list[Segment]:
    text = raw.lstrip("﻿")
    seps = _DEFAULT_SEPS
    stripped = text.lstrip()
    if stripped.startswith("UNA"):
        if len(stripped) < 9:
            raise StructureError("Segment UNA tronqué")
        seps = stripped[3:9]
        text = stripped[9:]
    comp, elem, rel, term = seps[0], seps[1], seps[3], seps[5]
    # Découpe des segments sur le terminateur non échappé.
    chunks, cur, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c == rel and i + 1 < len(text):
            cur.append(c + text[i + 1])
            i += 2
            continue
        if c == term:
            chunks.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        raise StructureError("Terminateur de segment manquant en fin de fichier", len(chunks) + 1)
    segments = []
    for n, chunk in enumerate(chunks, 1):
        chunk = chunk.strip("\r\n ")
        if not chunk:
            continue
        parts = _split(chunk, elem, rel)
        tag = parts[0]
        if not (len(tag) == 3 and tag.isalnum() and tag.isupper()):
            raise StructureError(f"Étiquette de segment invalide : {tag!r}", n)
        segments.append(Segment(tag, [_split(p, comp, rel) for p in parts[1:]], n))
    return segments


def parse_interchange(raw: str) -> Interchange:
    """Analyse un échange EDIFACT complet et valide son enveloppe.

    Contrôles : UNB en tête, UNZ en fin, UNT.compteur = nombre de segments du
    message (UNH et UNT inclus), UNZ.compteur = nombre de messages, références
    UNH/UNT et UNB/UNZ concordantes.
    """
    segs = _tokenize(raw)
    if not segs or segs[0].tag != "UNB":
        raise StructureError("L'échange doit commencer par UNB", segs[0].position if segs else 0)
    if segs[-1].tag != "UNZ":
        raise StructureError("L'échange doit se terminer par UNZ", segs[-1].position)
    unb, unz = segs[0], segs[-1]
    ich = Interchange(unb.get(1), unb.get(2), unb.get(4))
    current: Message | None = None
    for s in segs[1:-1]:
        if s.tag == "UNH":
            if current is not None:
                raise StructureError("UNH imbriqué : UNT manquant", s.position)
            current = Message(s.get(0), s.get(1), [s])
        elif s.tag == "UNT":
            if current is None:
                raise StructureError("UNT sans UNH", s.position)
            current.segments.append(s)
            if s.get(1) != current.reference:
                raise StructureError(
                    f"Référence UNT {s.get(1)!r} ≠ UNH {current.reference!r}", s.position
                )
            if s.get(0) != str(len(current.segments)):
                raise StructureError(
                    f"Compteur UNT {s.get(0)!r} ≠ {len(current.segments)} segments", s.position
                )
            ich.messages.append(current)
            current = None
        elif current is None:
            raise StructureError(f"Segment {s.tag} hors message", s.position)
        else:
            current.segments.append(s)
    if current is not None:
        raise StructureError("Message non clos : UNT manquant", unz.position)
    if unz.get(0) != str(len(ich.messages)):
        raise StructureError(
            f"Compteur UNZ {unz.get(0)!r} ≠ {len(ich.messages)} messages", unz.position
        )
    if unz.get(1) != ich.reference:
        raise StructureError(f"Référence UNZ {unz.get(1)!r} ≠ UNB {ich.reference!r}", unz.position)
    return ich
