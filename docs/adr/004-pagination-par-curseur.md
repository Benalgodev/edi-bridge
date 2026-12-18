# 004 — Pagination par curseur pour la console

**Contexte.** La console feuillette des factures pendant que le hub en reçoit de nouvelles. Avec `OFFSET`, une facture arrivée entre deux pages décale tout : une ligne est vue deux fois ou jamais.

**Décision.** Tri `(received_at, id)` décroissant, et la page suivante demande « strictement avant » le dernier couple vu (`query.search`). `id` départage deux factures reçues à la même microseconde.

**On accepte.** Pas de « page 7 » directe, seulement suivant. Une facture reçue pendant la lecture n'apparaît pas dans la liste en cours ; elle sera en tête au prochain rafraîchissement. Pas d'index dédié tant que la table reste petite : `received_at` sera indexé quand la mesure de charge le demandera.
