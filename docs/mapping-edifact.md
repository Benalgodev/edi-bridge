# Correspondance EDIFACT INVOIC D96A → facture EN 16931

Sous-ensemble **EANCOM** de INVOIC **D96A** (`UNH+…+INVOIC:D:96A:UN:EAN008`). Les fichiers de test sont fictifs (`samples/invoic_d96a_fictif.edi`, entreprises et numéros inventés). Aucun échange réel n'a été lu : avant de brancher un partenaire, ses habitudes (qualificateurs, unités, remises) sont à confronter à ce tableau. Les segments non listés sont ignorés, sauf `ALC`, qui est refusé.

L'enveloppe est contrôlée par `connectors/edifact.py` (UNA, caractère d'échappement, compteurs UNT/UNZ, références UNH/UNT et UNB/UNZ). Le jeu de caractères vient de l'identifiant de syntaxe d'UNB : `UNOC` = ISO 8859-1, `UNOY` = UTF-8, `UNOA`/`UNOB` = ASCII ; tout autre est refusé. Un fichier UTF-8 déclaré `UNOC` se lit sans erreur mais avec des caractères erronés : le jeu déclaré fait foi.

## Segments lus

| Segment | Usage | Si absent ou inattendu |
|---|---|---|
| `UNB` expéditeur | clé métier = `expéditeur/numéro de facture` | fichier refusé à la lecture |
| `UNH` | `INVOIC:D:96A` exigé | fichier refusé à la lecture |
| `UNS+S` | sépare lignes et résumé ; exactement un | fichier refusé à la lecture |
| `BGM` 1001 | type : `380` facture, `381` avoir (BT-3) | `PermanentError` (384, 389… refusés) |
| `BGM` 1004 | numéro de facture (BT-1) | fichier refusé à la lecture |
| `BGM` 1225 | doit valoir `9` (original) | `PermanentError` : une copie (31) ou un doublon (7) ne part pas |
| `DTM+137` | date du document (BT-2), format `102` seul | `PermanentError` |
| `CUX+2:EUR:4` | devise de facturation (BT-5) ; un seul segment de ce genre | `PermanentError` |
| `NAD+SU` | vendeur : nom, pays (élément 8), TVA | `PermanentError` si absent, en double, sans nom ni pays |
| `NAD+IV`, sinon `NAD+BY` | acheteur : l'« invoicee » s'il existe, sinon l'acheteur | idem |
| `RFF+VA` après un `NAD` | numéro de TVA de ce `NAD` (BT-31, BT-48) | absent : pas de TVA ; plusieurs : `PermanentError` |
| `LIN` élément 1 | identifiant de ligne (BT-126), unique | `PermanentError` |
| `IMD+F` composant 4 | désignation (BT-153) | `PermanentError` si absente ou répartie sur plusieurs composants |
| `QTY+47` | quantité facturée et unité (table `UNITS` vers UN/ECE Rec. 20 : `PCE`→`H87`, `KGM`, `LTR`, `MTR`, `HUR`, `DAY`) | `PermanentError` |
| `PRI+AAA` | prix net ; composant 5 = base du prix (BT-149), **1 si absent** (définition EANCOM) | `PermanentError` si `PRI+AAB` (brut) seul |
| `MOA+203` | montant de la ligne : doit égaler `quantité × prix / base`, arrondi au centime | `PermanentError` à 0,01 d'écart |
| `TAX+7+VAT` … `S` | taux de TVA de la ligne ; une seule `TAX`, catégorie `S` | `PermanentError` : autre catégorie (Z, E, AE…) ou taux ≤ 0 |
| `MOA+176` (après `UNS+S`) | total de TVA, comparé au calcul EN 16931 | `PermanentError` si absent ou si l'écart dépasse 0 centime (ADR 003) |

## Ignoré, et pourquoi

- `MOA+79` et `MOA+77` du résumé : le HT et le TTC de la facture sont calculés par einvoice-core à partir des lignes, déjà contrôlées une à une (`MOA+203`) ; seule la TVA est recoupée.
- Identifiants GLN (`NAD` C082), adresses, `PAT`, `DTM+13` : le modèle actuel d'einvoice-core ne les porte pas ; la facture part sans échéance, et le Schematron officiel l'accepte.
- `PIA`, `GIN`, `RFF+ON` et autres références : informatifs.
- `UNB` référence, date et heure de préparation, `UNH` référence : techniques. Le renvoi d'une même facture dans un autre échange est un doublon (ADR 002).

## Refusé explicitement

- `ALC` (remises et charges, en-tête ou ligne) : les ignorer fausserait les totaux sans que rien ne le dise.
- Un nom ou une désignation répartis sur plusieurs composants de 35 caractères : recoller sans connaître la coupure serait deviner.
- Une unité absente de la table, ou absente tout court : l'unité par défaut dépend de l'accord entre partenaires.
- Une TVA à 0 % : le taux ne dit pas s'il s'agit d'une exonération, d'une autoliquidation ou d'un taux zéro.

## Rejouer

```bash
erp-hub edifact samples/invoic_d96a_fictif.edi    # met en file ; relancer donne « duplicate »
pytest -q tests/test_edifact_invoic.py            # PostgreSQL requis, Schematron officiel
```
