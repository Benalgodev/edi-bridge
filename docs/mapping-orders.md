# Correspondance EDIFACT ORDERS D96A → devis Odoo (`sale.order`)

Sous-ensemble **EANCOM** de ORDERS **D96A** (`UNH+…+ORDERS:D:96A:UN:EAN008`). Fichier de test fictif : `samples/orders_d96a_fictif.edi` (GLN et EAN inventés, avec clé de contrôle exacte). Aucun échange réel n'a été lu. **État** : lecture et création du devis faites et testées sur un vrai Odoo 18 ; pas encore branchées sur la file (ni `erp-hub`, ni `Pipeline`).

La lecture (`connectors/edifact_orders.py`, `parse`) contrôle l'enveloppe et garde des chaînes ; `to_order` interprète et refuse. La création (`connectors/odoo_orders.py`) interroge Odoo. Les deux lèvent `PermanentError` dès qu'il faudrait deviner.

## Lu

| Segment | Usage | Refus (`PermanentError`) |
|---|---|---|
| `BGM` 1001 / 1004 / 1225 | `220` = commande ; numéro ; `9` = original | autre type ; autre fonction (modification, annulation, copie) |
| `DTM+137` | date du document, format `102` | absente, autre format, date impossible |
| `NAD+BY` | acheteur = **GLN** (13 chiffres, clé GS1, agence `9`) | absent, double, pas un GLN |
| `NAD+SU` | si présent, doit être un GLN | pas un GLN |
| `NAD+DP` | si présent, doit être le même GLN que l'acheteur | autre lieu de livraison |
| `CUX+2:<devise>:9` | devise de la commande ; un seul `CUX` | absent, double |
| `LIN` éléments 0 et 2 | position (unique) ; code article **EAN**, type `EN`, clé de contrôle exacte | absent, autre type (`SA`…), clé fausse |
| `QTY+21` | quantité commandée (> 0) et unité : `PCE`, `KGM`, `LTR`, `MTR`, `HUR`, `DAY` | absente, nulle, unité absente ou inconnue, plusieurs `QTY` |
| `PRI+AAA` | prix net unitaire (≥ 0), base 1 | absent, `PRI+AAB` seul, base ≠ 1 |
| `ALC` | — | toute remise ou charge |

Ignorés : `DTM+2` (date de livraison souhaitée), `CNT`, `UNS`. La date de livraison n'est donc **pas** transmise à Odoo.

## Côté Odoo

| Donnée | Recherche | Si elle ne correspond pas |
|---|---|---|
| Client | `res.partner.ref` = GLN de l'acheteur (hypothèse : à confirmer pour chaque ERP) | 0 ou plusieurs clients : refus |
| Article | `product.product.barcode` = EAN (Odoo impose l'unicité) | 0 article : refus |
| Unité | identifiant externe de l'unité de l'article = unité de la commande | refus, **aucune conversion** |
| Devise | devise de la liste de prix du client = devise de la commande | refus |
| Prix | `lst_price` de l'article = prix commandé ; la liste de prix du client ne doit avoir **aucune règle** (sinon le prix attendu n'est pas calculable ici) | écart : refus, c'est un humain qui arbitre |

Le devis est créé à l'état **brouillon**, jamais confirmé. `origin` vaut `EDIFACT <expéditeur>/<numéro>`. Rejouer la même commande retrouve ce devis (même client, même `client_order_ref`, même `origin`) et ne crée rien. Un devis de même référence sans cette `origin` (saisie manuelle) n'est **pas** pris pour un rejeu : refus. Toutes les lignes sont contrôlées avant le premier appel d'écriture : une commande refusée ne laisse rien dans Odoo.
