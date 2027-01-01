# Feuille de route

- [x] Analyseur EDIFACT avec contrôle d'enveloppe
- [x] Noyau : file PostgreSQL, baux, reprise, journal en ajout seul
- [x] Odoo 18 → UBL → plateforme → Odoo, testé contre un vrai Odoo en CI
- [x] Console, couche de lecture : recherche paginée, filtres, historique (`query.py`, `erp-hub status/history`)
- [x] Console de suivi, interface web : liste, filtres, historique d'une facture, bouton de relance ; claire et sobre
- [x] Démo en ligne de la console (GitHub Pages) : rejoue un passage réel enregistré, pannes comprises, sans serveur ; mention « enregistrement » visible
- [x] SAP : lecture des IDoc INVOIC02 (segments E1EDK01, E1EDKA1, E1EDP01…), avec `docs/mapping-idoc.md`
- [x] EDIFACT INVOIC D96A → facture, avec `docs/mapping-edifact.md`
- [x] Flux entrant : commande EDIFACT ORDERS → `sale.order` dans Odoo, sans doublon
  - [x] Lecture ORDERS D96A et création rejouable du devis, testées sur Odoo réel (`docs/mapping-orders.md`, ADR 009)
  - [x] Câblage dans la file : étape `quote`, état `quoted`, `erp-hub orders`, reprise après refus, test de bout en bout sur Odoo réel (ADR 010)
- [ ] Module Odoo natif : la comptabilisation pousse l'événement (outbox dans la transaction), sans collecte périodique
- [ ] Observabilité : métriques Prometheus (âge du plus vieux job, taux d'échec, file morte) et journaux corrélés
- [ ] Charge : banc de mesure reproductible, 100 000 factures, résultats et goulot publiés
- [ ] Retour SAP : IDoc de statut (SYSTAT01)
- [ ] Odoo 19 : connecteur JSON-2 avec clé d'API, même suite de tests
- [ ] Sécurité : utilisateur Odoo à droits minimaux, secrets hors environnement, signature des appels
- [ ] Runbook d'exploitation : pannes types, diagnostic, reprise
