# Roadmap

- [x] 1. Squelette, CI, analyseur EDIFACT avec contrôle d'enveloppe et erreurs de structure
- [ ] 2. Modèle EN 16931 (dataclasses : facture, parties, lignes, TVA) avec totaux
- [ ] 3. Mapping EDIFACT BGM/DTM/NAD/CUX/PAT → BT d'en-tête (`docs/mapping.md`)
- [ ] 4. Mapping lignes LIN/QTY/PRI/MOA/TAX et totaux MOA/TAX d'en-tête
- [ ] 5. Génération UBL 2.1 Invoice (XML) depuis le modèle
- [ ] 6. CLI `edi-bridge convert fichier.edi -o facture.xml`
- [ ] 7. Lecteur IDoc INVOIC02 (XML : E1EDK01, E1EDKA1, E1EDP01…) vers le modèle
- [ ] 8. Contrôles de cohérence (totaux recalculés, BR-CO-*) avec rapport d'erreurs
- [ ] 9. Jeux d'exemples fictifs complets + tests de bout en bout
- [ ] 10. Documentation finale et limites connues
