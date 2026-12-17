# 001. PostgreSQL comme file d'attente, pas Kafka

**Contexte.** Il faut une file durable, avec reprise, délai entre deux essais et file morte. Volume visé : quelques dizaines de milliers de factures par an, avec des pointes en fin de mois.

**Décision.** La file est une table PostgreSQL, lue avec `FOR UPDATE SKIP LOCKED`.

**Pourquoi.** L'état de la facture, son journal et son job suivant changent dans **la même transaction**. Avec un courtier séparé, il faudrait une table *outbox* et un relais pour obtenir la même garantie, plus un cluster à exploiter.

**Ce qu'on accepte.** Les workers interrogent la base. Pour des millions de messages par jour, ou si plusieurs équipes doivent consommer le même flux, Kafka redeviendrait le bon choix : `store.py` est le seul module à remplacer.
