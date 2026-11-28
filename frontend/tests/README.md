# Recette navigateur de l’Atelier

Depuis le dossier du projet, installez les dépendances et compilez avec `./atelier install`. La recette utilise une base temporaire. Elle ajoute une classe, charge le jeu fictif et modifie une copie de démonstration.

```bash
atelier_recette_data="$(mktemp -d)"
ATELIER_DATA="$atelier_recette_data" ATELIER_PORT=8772 ./atelier start --no-browser
ATELIER_DATA="$atelier_recette_data" ATELIER_PORT=8772 ATELIER_RECETTE_RESTART=1 \
  ATELIER_RECETTE_URL=http://127.0.0.1:8772 \
  ATELIER_RECETTE_BROWSER=/usr/bin/google-chrome \
  ATELIER_RECETTE_PROOFS=/tmp/atelier-frontend-proof \
  ATELIER_RECETTE_HEADLESS=1 node frontend/tests/e2e.cjs
ATELIER_DATA="$atelier_recette_data" ATELIER_PORT=8772 ./atelier stop
```

Le scénario utilise `pdftotext` (paquet Linux Mint `poppler-utils`) pour lire la note dans le PDF. Chrome doit être installé à l’emplacement indiqué ou fourni avec un chemin différent. Avec le Chromium de Playwright, exécutez d’abord `npm --prefix frontend exec -- playwright install chromium` et omettez `ATELIER_RECETTE_BROWSER`. La valeur `ATELIER_RECETTE_HEADLESS=1` permet l’usage sans affichage. Le script affiche les étapes vérifiées et enregistre les captures et le PDF dans le dossier de preuves choisi.

Le contrôle de cohérence lit la note affichée, la décision par critère, le CSV téléchargé, le PDF et la ligne du bilan qui porte le même identifiant d’instantané. La recette garde ces valeurs dans `coherence-resultats.json`. Le redémarrage cible une base sous `/tmp` et un port distinct de celui de l’Atelier utilisé au quotidien.

## Parcours simulé du forfait ChatGPT

Ce test simule le catalogue, le compte, la réponse d’inférence et le compteur du forfait. Il bloque les requêtes du navigateur hors de l’instance locale et garde l’envoi au fournisseur sous interception. Il ajoute des copies fictives à une nouvelle base de recette.

```bash
atelier_recette_data="$(mktemp -d)"
ATELIER_DATA="$atelier_recette_data" ATELIER_PORT=8774 ./atelier start --no-browser
ATELIER_DATA="$atelier_recette_data" ATELIER_PORT=8774 \
  ATELIER_RECETTE_URL=http://127.0.0.1:8774 \
  ATELIER_RECETTE_BROWSER=/usr/bin/google-chrome \
  ATELIER_RECETTE_HEADLESS=1 node frontend/tests/plan-trial.cjs
ATELIER_DATA="$atelier_recette_data" ATELIER_PORT=8774 ./atelier stop
```

Les vérifications couvrent les trois statuts du compte, l’attestation des réglages de crédits, l’aperçu avant envoi, la restriction aux copies sélectionnées et l’arrêt du flux lorsque les six tentatives sont épuisées. Les captures sont écrites dans `/tmp/atelier-plan-trial-proof` ou dans `ATELIER_RECETTE_PROOFS`.
