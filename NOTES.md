# NOTES (erp-hub)

Le dépôt s'appelait edi-bridge ; le paquet Python est `erp_hub`.

## Conventions
- Une étape = une méthode `Pipeline._xxx(msg) -> Advance`, rejouable deux fois sans double effet.
- `TransientError` = on réessaie ; `PermanentError` = arrêt et retour dans l'ERP. Ne jamais deviner une donnée : `PermanentError` avec un message utile à un comptable.
- Toute écriture d'un job passe par `store._release` (jeton de bail). Jamais d'appel réseau dans une transaction.
- Nouvelle source : un module dans `connectors/` avec `to_invoice(payload)`, déclaré dans `pipeline.MAPPERS`.
- Nouvelle garantie = un test qui échoue si on la retire (vérifier en sabotant le code).
- Modèle de facture : celui d'einvoice-core (version figée dans pyproject). Ne pas en recréer un.

## Pièges Odoo
- `write_date` est stockée à la microseconde, renvoyée à la seconde : paginer par `id`.
- Une transaction longue rend visible une facture « dans le passé » : d'où `OVERLAP`.
- Corriger un client ne change pas la `write_date` de ses factures : d'où `failed_payload_ids`.
- Arrondi de TVA par ligne par défaut. Le plan comptable dépend du pays : le fixer avant d'installer la comptabilité.
- JSON-RPC répond HTTP 200 même en erreur ; XML-RPC échoue sur les clés entières.

## État
- Console web faite (`web.py`, `erp-hub serve`, ADR 005) : testée sur PostgreSQL réel + vrai serveur HTTP + Chromium (1280 et 390 px). Non testée contre Odoo.
- Démo Pages faite (`demo_site.py`, ADR 006, `pages.yml`) : enregistrement réel (PostgreSQL + plateforme fictive) rejoué en pages statiques ; vérifiée localement en 1280 et 390 px. NON vérifié : la mise en ligne (Pages doit être sur « GitHub Actions » : action Bénédiction) ; au prochain passage, contrôler le run Pages puis mettre l'URL dans le README.
- Console : relance = `POST` same-origin seulement ; pas d'authentification (proxy requis hors localhost).

- SAP IDoc INVOIC02 fait (`connectors/sap_idoc.py`, `erp-hub idoc`, ADR 007, `docs/mapping-idoc.md`) : testé sur PostgreSQL réel + Schematron officiel ; aucun SAP réel, hypothèses (RS/RE, INVO/CRME, unités) à confirmer. Non testé contre Odoo (code Odoo inchangé).
- Pages : dernier run en échec « Failed to create deployment (404) » = Pages pas activé (Settings → Pages → Source « GitHub Actions ») : action Bénédiction. L'URL n'est donc pas dans le README.
- EDIFACT INVOIC D96A fait (`connectors/edifact_invoic.py`, `erp-hub edifact`, ADR 008, `docs/mapping-edifact.md`) : testé sur PostgreSQL réel + Schematron officiel, chaque garantie sabotée une fois ; aucun échange réel, qualificateurs d'après EANCOM public ; jeu de caractères lu dans UNB. Non testé contre Odoo (code Odoo inchangé). Prochaine case : ORDERS → `sale.order` (nécessitera Odoo réel).
- CI : le build Docker télécharge le Schematron ; un 503 transitoire de la source fait échouer le job `odoo` (vu le 25/12) : relancer, ce n'est pas le code.
- ORDERS D96A → `sale.order` (case découpée) : lecture + création rejouable FAITES (`edifact_orders.py`, `odoo_orders.py`, ADR 009, `docs/mapping-orders.md`), testées sur Odoo 18 réel (module `sale` installé par le test), chaque garde sabotée une fois. Reste le câblage dans la file : `message.state` n'a pas d'état « devis créé » (CHECK à étendre), pas de `Pipeline._xxx` ni de `MAPPERS` pour les commandes, pas de CLI. Client = `res.partner.ref` = GLN (hypothèse). Pas de contrainte Odoo : fenêtre de double création si bail expiré (ADR 009). Un article en double est impossible (barcode unique), donc non testé.

## Vérifier
- `ruff check . && ruff format --check . && mypy && pytest -q` (PostgreSQL sur 5433, ou `TEST_DSN`).
- Avec Odoo : `scripts/odoo_sans_docker.sh`, puis `ODOO_URL=http://localhost:8069 pytest -q`.
