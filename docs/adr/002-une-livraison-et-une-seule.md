# 002. Une livraison, et une seule

**Contexte.** La plateforme accepte la facture, puis la connexion tombe avant la réponse. Le hub ne peut pas savoir si elle est passée. S'il renvoie : doublon chez le client. S'il abandonne : facture perdue.

**Décision.** « Au moins une fois » côté hub, et une clé d'idempotence côté plateforme.

| Panne | Protection |
|---|---|
| Odoo renvoie deux fois la même facture | unicité `(source, facture)` |
| Réponse de la plateforme perdue | `Idempotency-Key` dérivée du message, identique à chaque essai |
| Worker tué en plein travail | bail de 60 s, puis reprise par un autre |
| Worker figé qui se réveille après son bail | jeton de bail : son écriture est refusée |
| Retour dans Odoo rejoué | marqueur cherché dans le fil avant d'écrire |

**Limite connue.** Le retour dans Odoo lit puis écrit, sans verrou : deux workers exactement simultanés pourraient laisser deux notes. Le bail rend le cas très improbable, et l'effet est cosmétique.

**Si la plateforme n'acceptait pas de clé ?** Il faudrait rechercher le flux par numéro de facture avant chaque renvoi.
