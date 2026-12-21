# 005 — Console web en bibliothèque standard, une seule écriture

**Contexte.** La console doit lister, filtrer, montrer le journal d'une facture et relancer une étape arrêtée. Un cadriciel web ou une application JavaScript ajouterait des dépendances, une chaîne de build et une surface d'attaque pour quatre pages.

**Décision.** `http.server` (`web.py`), HTML produit côté serveur, tout texte venant de la base échappé, politique `Content-Security-Policy` sans script. La console lit via `query` ; son seul effet est `store.replay`, en `POST` uniquement. Le `POST` exige un en-tête `Origin` identique à `Host` : un site tiers ouvert dans le navigateur du comptable ne peut pas déclencher de relance. Le serveur écoute sur `127.0.0.1` ; `--expose` est un choix explicite.

**On accepte.** Pas d'authentification : qui atteint le port peut relancer. Pour l'exposer, il faut un proxy qui authentifie (la sécurité est une case de la feuille de route). Pas de rafraîchissement automatique. `ThreadingHTTPServer` ouvre une connexion PostgreSQL par requête : suffisant pour un outil de suivi, pas pour un public.
