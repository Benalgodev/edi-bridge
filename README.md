# edi-bridge

Convertisseur **EDIFACT INVOIC (D96A / EANCOM)** et **SAP IDoc INVOIC02** vers le modèle sémantique
**EN 16931**, puis vers **UBL 2.1**.

## Problème métier

Un négociant qui facture la grande distribution émet encore ses factures en EDIFACT (ou en IDoc
depuis SAP). La réforme de la facturation électronique impose des formats structurés EN 16931
(UBL, CII, Factur-X) via une plateforme agréée. Il faut un pont fiable, testable et documenté
entre les deux mondes, avec des erreurs de structure explicites plutôt qu'un échec silencieux.

## Ce que fait le projet

- Analyse EDIFACT (UNA, caractère d'échappement, contrôle des compteurs UNT/UNZ) — **fait**
- Mapping segment/champ → BT EN 16931 (`docs/mapping.md`) — à venir
- Modèle EN 16931 et génération UBL — à venir
- Lecture des IDoc INVOIC02 (XML) — à venir

Toutes les données d'exemple sont fictives.

## Usage

```bash
pip install -e ".[dev]"
pytest -q
```

```python
from edi_bridge import parse_interchange
ich = parse_interchange(open("samples/invoic_d96a_minimal.edi").read())
print(ich.messages[0].find("BGM")[0].get(1))  # numéro de facture (BT-1)
```
