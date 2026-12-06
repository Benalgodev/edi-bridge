"""edi-bridge : conversion EDIFACT INVOIC / IDoc INVOIC02 vers EN 16931 puis UBL."""

from .edifact import Interchange, Message, Segment, parse_interchange
from .errors import StructureError

__all__ = ["Interchange", "Message", "Segment", "StructureError", "parse_interchange"]
