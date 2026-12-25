# Correspondance IDoc INVOIC02 → facture EN 16931

**Aucun vrai SAP n'a été utilisé.** Les IDoc de test (`samples/idoc_invoic02_fictif.xml` et les variantes des tests) sont fictifs, construits d'après la structure documentée d'INVOIC02. Ce qui n'a pas pu être vérifié contre un système réel est dit ici : avant d'utiliser le connecteur sur un vrai SAP, ces points sont à confirmer avec l'équipe qui le paramètre.

Format lu : IDoc **XML** (racine `INVOIC02`, un ou plusieurs `IDOC`). Le format fichier plat à largeur fixe n'est pas lu. Les DTD et entités sont refusées.

## Champs lus

| Segment.champ | Usage | Si absent ou inattendu |
|---|---|---|
| `EDI_DC40` : `IDOCTYP`, `MESTYP`, `SNDPRN` | contrôle du type ; `SNDPRN` entre dans la clé métier | fichier refusé à la lecture |
| `E1EDK01.BELNR` | numéro de facture (BT-1) ; clé métier = `SNDPRN/BELNR` | fichier refusé à la lecture |
| `E1EDK01.CURCY` | devise (BT-5) | `PermanentError` |
| `E1EDK01.BSART` | type : `DOCUMENT_TYPES` (`INVO`→380, `CRME`→381) | `PermanentError` |
| `E1EDK03` (`IDDAT`=012).`DATUM` | date de la facture (BT-2), AAAAMMJJ | `PermanentError` |
| `E1EDKA1` (`PARVW`=RS).`NAME1`, `STCEG`, `LAND1` | vendeur | `PermanentError` si absent, en double, sans nom ni pays |
| `E1EDKA1` (`PARVW`=RE) | acheteur, mêmes champs | idem |
| `E1EDK04.MWSBT` | TVA du document, comparée au calcul EN 16931 | `PermanentError` si le segment manque ou si l'écart dépasse 0 centime |
| `E1EDP01.POSEX` | identifiant de ligne (BT-126), unique | `PermanentError` |
| `E1EDP01.MENGE`, `MENEE` | quantité, unité (table `UNITS` vers UN/ECE Rec. 20) | `PermanentError` si l'unité n'est pas dans la table |
| `E1EDP01.VPREI`, `PEINH` | prix et unité de prix : `PEINH` devient la quantité de base (BT-149), aucune division | `PermanentError` si ≤ 0 |
| `E1EDP01.NETWR` | valeur nette de la position ; `quantité × prix / PEINH − NETWR` est repris comme remise de position | `PermanentError` si `NETWR` dépasse `quantité × prix / PEINH` |
| `E1EDP04.MSATZ` | taux de TVA de la position, une seule taxe par position | `PermanentError` si 0 % ou plusieurs taxes |
| `E1EDP19.KTEXT` | désignation (BT-153) | `PermanentError` |

## Ce qui est ignoré, et pourquoi

- `DOCNUM`, dates et heures de création : techniques. SAP renvoie un même document sous un autre numéro d'IDoc ; le renvoi identique est un doublon, un contenu différent après dépôt est un conflit (voir ADR 002).
- `E1EDS01` (sommes) : leurs qualificateurs n'ont pas pu être confirmés. Le HT n'a pas besoin d'eux : il vaut la somme des `NETWR`.
- Conditions de paiement (`E1EDK18`) : l'échéance exige une date de base ; la calculer serait la deviner. La facture part sans échéance, et le Schematron officiel l'accepte.
- `E1EDP05` (conditions de la position), `NAME2` et adresses : non utilisés par le modèle actuel d'einvoice-core.

## Hypothèses de paramétrage à confirmer

Les trois tables suivantes sont des constantes de `connectors/sap_idoc.py`, pas des vérités SAP :

- rôles partenaires : `RS` (émetteur de la facture) et `RE` (destinataire de la facture) ;
- types de document `BSART` : `INVO` et `CRME` ;
- unités : `PCE` et `ST` → `H87`, `KGM`/`KG`, `LTR`/`L`, `MTR`/`M`, `HUR`, `DAY`.

Tout le reste est refusé avec un message qui nomme la position et la valeur reçue.

## Non géré

TVA à 0 % (la catégorie ne se déduit pas du taux), remises et frais au niveau du document, plusieurs taxes par position, avoirs exprimés par des montants négatifs, retour de statut vers SAP (case suivante de la feuille de route : IDoc `SYSTAT01`).

## Rejouer

```bash
erp-hub idoc samples/idoc_invoic02_fictif.xml     # met en file ; relancer donne « duplicate »
pytest -q tests/test_sap_idoc.py                  # PostgreSQL requis, Schematron officiel
```
