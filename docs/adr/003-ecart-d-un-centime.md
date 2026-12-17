# 003. Un centime d'écart bloque l'envoi

**Contexte.** Odoo arrondit par défaut la TVA **ligne par ligne**. L'EN 16931 la calcule **par taux**, sur la base totale. Sur la facture DEMO-1, Odoo trouve 606,98 € et la norme 606,99 €.

**Décision.** Le hub compare HT, TVA et TTC au centime. Au moindre écart, il n'envoie pas et l'explique dans le fil de la facture.

**Pourquoi ne pas corriger ?** La facture comptabilisée dans l'ERP fait foi. Envoyer un autre montant créerait un écart entre la comptabilité du vendeur et celle du client, découvert au rapprochement.

**Solution.** Régler Odoo sur « arrondi global ». Les prix saisis TTC peuvent rester insolubles : 3 × 49,99 € ne se décompose pas en HT + TVA au centime (DEMO-2).

**Remarque.** Les Schematron officiels tolèrent certains écarts d'arrondi. Le hub est volontairement plus strict.
