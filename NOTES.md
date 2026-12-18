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
- Console : couche de lecture faite (`query.py`, testée sur PostgreSQL réel, non testée contre Odoo car sans lien). Reste l'interface web (HTTP stdlib, lecture + `store.replay`), puis la démo Pages.

## Vérifier
- `ruff check . && ruff format --check . && mypy && pytest -q` (PostgreSQL sur 5433, ou `TEST_DSN`).
- Avec Odoo : `scripts/odoo_sans_docker.sh`, puis `ODOO_URL=http://localhost:8069 pytest -q`.
