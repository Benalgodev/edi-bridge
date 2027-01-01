# erp-hub

[![CI](https://github.com/Benalgodev/edi-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/Benalgodev/edi-bridge/actions)

**Un hub d'intégration ERP qui livre chaque facture une fois, et une seule, même quand tout tombe en panne.**

Il lit les factures d'un vrai **Odoo 18** et des IDoc SAP INVOIC02 (fictifs, au format XML) et des factures EDIFACT INVOIC D96A (fictives, sous-ensemble EANCOM), les traduit en UBL EN 16931, les contrôle avec les règles officielles, les dépose sur une plateforme agréée (fictive) et réécrit le statut dans Odoo.

```mermaid
flowchart LR
  O[Odoo 18] -- JSON-RPC --> I[Ingestion<br/>idempotente]
  S[SAP IDoc XML] -- erp-hub idoc --> I
  E[EDIFACT INVOIC] -- erp-hub edifact --> I
  subgraph PostgreSQL
    I --> M[map] --> V[validate] --> D[deliver] --> T[track]
  end
  D -- UBL + clé d'idempotence --> P[Plateforme agréée<br/>fictive]
  T -- statut --> P
  T --> W[writeback] -- note sur la facture --> O
```

Ce que voit le comptable dans Odoo quand une facture est bloquée :

![Facture Odoo avec, dans le fil à droite, le message du hub expliquant le centime d'écart](docs/images/odoo-facture-bloquee.png)

## Essayer

```bash
docker compose up --build
docker compose exec hub erp-hub status
docker compose exec hub erp-hub status --state failed --text INV/3
docker compose exec hub erp-hub history <id>   # journal complet d'une facture
```

Console web (liste, filtres, journal, bouton « Relancer »), hors Docker : `HUB_DSN=postgresql://hub:hub@localhost:5433/hub erp-hub serve`, puis http://127.0.0.1:8080/. Elle n'a pas d'authentification : elle n'écoute que sur la boucle locale (voir [ADR 005](docs/adr/005-console-web-bibliotheque-standard.md)).

Démo sans serveur : `python -m erp_hub.demo_site construire demo/enregistrement.json site/` écrit des pages statiques à partir de l'enregistrement d'un passage réel (`demo/enregistrement.json`, produit par `python -m erp_hub.demo_site enregistrer <DSN> demo/enregistrement.json` : vrai pipeline, vrai PostgreSQL, plateforme fictive avec pannes 503, 429, accusé perdu, total incohérent, refus). Le workflow `pages.yml` les publie sur GitHub Pages ; chaque page porte la mention « Enregistrement » et n'a ni formulaire ni script (voir [ADR 006](docs/adr/006-demo-statique-depuis-un-enregistrement.md)).

Un IDoc SAP fictif se met en file avec `erp-hub idoc samples/idoc_invoic02_fictif.xml` (relancer la commande répond « duplicate »). Aucun vrai SAP n'a été utilisé ; la correspondance et ses hypothèses sont dans [docs/mapping-idoc.md](docs/mapping-idoc.md) et l'[ADR 007](docs/adr/007-sap-refuser-plutot-que-deviner.md).

Une facture EDIFACT fictive se met en file avec `erp-hub edifact samples/invoic_d96a_fictif.edi` (relancer répond « duplicate »). Aucun échange réel n'a été lu ; segments lus, ignorés et refusés : [docs/mapping-edifact.md](docs/mapping-edifact.md) et [ADR 008](docs/adr/008-edifact-meme-principe-que-sap.md).

Six factures fictives partent d'Odoo : trois sont acceptées, une est refusée par le client, deux sont bloquées avec leur raison (un centime d'écart, un pays manquant). Ajoute le pays dans la fiche client d'Odoo : la facture repart toute seule.

## Ce qui est difficile, et comment c'est traité

| Problème | Réponse | Preuve |
|---|---|---|
| La plateforme accepte, mais sa réponse se perd | Clé d'idempotence stable | Suites de pannes aléatoires : toujours un seul dépôt |
| `kill -9` en plein dépôt | Bail, puis reprise | Le test tue un vrai processus |
| Un worker figé se réveille trop tard | Jeton de bail (*fencing token*) | Son écriture est refusée |
| Plusieurs workers en parallèle | `FOR UPDATE SKIP LOCKED` | 120 jobs, 8 workers, aucun partage |
| Odoo tronque ses dates à la seconde | Pagination par identifiant et fenêtre relue | Testé contre un vrai Odoo |
| TVA d'Odoo différente de la norme d'un centime | Blocage expliqué, jamais de correction silencieuse | Test par propriétés (Hypothesis) |

Les choix sont expliqués dans [docs/adr](docs/adr) : [PostgreSQL plutôt que Kafka](docs/adr/001-postgresql-comme-file.md), [une livraison et une seule](docs/adr/002-une-livraison-et-une-seule.md), [l'écart d'un centime](docs/adr/003-ecart-d-un-centime.md), [la pagination par curseur](docs/adr/004-pagination-par-curseur.md).

## Le code

| Fichier | Rôle |
|---|---|
| `query.py` | Recherche paginée, filtres et historique d'une facture (lecture seule) |
| `store.py`, `schema.sql` | File, baux, journal en ajout seul, reprise |
| `pipeline.py` | Les cinq étapes d'une facture |
| `connectors/odoo.py` | Collecte, correspondance Odoo → EN 16931, retour de statut |
| `connectors/platform.py` | Dépôt et suivi ; distingue panne passagère et refus définitif |
| `connectors/sap_idoc.py` | Lecture des IDoc INVOIC02 (XML), correspondance SAP → EN 16931 |
| `connectors/edifact.py` | Analyseur d'enveloppe EDIFACT (UNA, UNB/UNZ, UNH/UNT, compteurs) |
| `connectors/edifact_invoic.py` | Lecture des INVOIC D96A, correspondance EDIFACT → EN 16931 |
| `connectors/edifact_orders.py`, `odoo_orders.py` | Lecture des ORDERS D96A ; création rejouable d'un devis `sale.order` ; étape `quote` de la file (`pipeline.py`) |
| `sim/platform.py` | Plateforme fictive avec pannes à la demande |

Le modèle de facture, l'UBL et les Schematron viennent de [einvoice-core](https://github.com/Benalgodev/einvoice-core).

## Limites

- La console web n'a pas d'authentification (voir ci-dessus) ; la démo en ligne est un enregistrement, pas un serveur : pas de filtre ni de relance.
- Odoo et SAP (IDoc INVOIC02 XML fictifs, testés sans SAP réel : rôles, types de document et unités sont des hypothèses à confirmer). Pas de retour de statut vers SAP.
- EDIFACT INVOIC D96A (EANCOM) : fichiers fictifs, aucun partenaire réel ; remises `ALC`, noms sur plusieurs composants et TVA à 0 % sont refusés ; pas d'accusé CONTRL ; la commande ORDERS se met en file avec `erp-hub orders samples/orders_d96a_fictif.edi`, crée un devis Odoo brouillon (état `quoted`, testé sur Odoo 18 réel, rejeu sans doublon, refus puis `erp-hub replay` après correction dans Odoo) ; aucun accusé de réception (ORDRSP) n'est renvoyé : [docs/mapping-orders.md](docs/mapping-orders.md), [ADR 009](docs/adr/009-commande-entrante-rejouable-sans-contrainte-odoo.md), [ADR 010](docs/adr/010-commande-etape-unique-etat-quoted.md) (voir la [feuille de route](ROADMAP.md)).
- TVA à 0 % : export de biens et exonérations avec mention légale. Les livraisons intracommunautaires et les services à l'export sont refusés avec un message clair.
- La plateforme est une simulation. Entreprises et montants sont fictifs.

## Développer

```bash
pip install -e ".[dev]"
docker compose up -d --wait odoo hub-db
ODOO_URL=http://localhost:8069 pytest -q
```

Sans Docker : `scripts/odoo_sans_docker.sh`.
