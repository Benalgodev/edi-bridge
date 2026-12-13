# NOTES

- Python ≥ 3.10, sans dépendance runtime (stdlib seule). Dev : pytest, ruff.
- Code dans `src/edi_bridge/`, tests dans `tests/`, exemples fictifs dans `samples/`.
- `edifact.py` : `parse_interchange(str)` → `Interchange` → `Message` → `Segment`.
  `Segment.get(i, j)` = élément i, composant j (0-based, tag exclu).
- Contrôles d'enveloppe : UNB en tête, UNZ en fin, UNT (compteur = segments UNH..UNT inclus, réf.),
  UNZ (nb messages, réf.). Erreurs : `StructureError` avec `position` du segment.
- Séparateurs par défaut `:+.? '` ; UNA pris en compte ; release `?` gérée.
- Piège : le terminateur doit suivre chaque segment, y compris le dernier.
- Convention : docstrings en français citant les BT/BG/BR concernés.
- Commits en français, un par exécution ; ROADMAP.md coché à chaque case terminée.
- `model.py` : `Invoice`, `Party`, `Line`, `AllowanceCharge` ; montants `Decimal`, arrondi demi-supérieur.
- Totaux et BG-23 toujours calculés ; BT-131 de la source gardé (`declared_net_amount`).
- Hors modèle pour l'instant : BT-114, BT-121, remises et frais de ligne (BG-27/28).
