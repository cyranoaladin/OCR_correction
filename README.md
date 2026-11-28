# Atelier de correction

L’Atelier est un poste local de correction. L’enseignant peut préparer une évaluation, relire les transcriptions, appliquer le barème, arbitrer les écarts, valider le bilan et exporter les résultats. Le dépôt contient le logiciel et des fixtures fictives.

## Démarrer sous Linux

Le projet utilise Python 3.12 ou 3.13, uv et Node.js 22 avec npm. Les traitements de documents nécessitent Bubblewrap, libseccomp, util-linux, les fontes DejaVu, Poppler et Tesseract avec le français. La sauvegarde utilise age. Sur un poste équipé, depuis la racine du projet :

```bash
./atelier install
./atelier poste
```

Le poste s’ouvre sur la boucle locale, port 8794. Le dossier de données peut être choisi avec la variable `ATELIER_DATA`. L’écran Paramètres propose un parcours de démonstration fictif.

## Vérifier le logiciel

Après installation, les commandes ci-dessous exécutent les tests du poste, du circuit de notation et des procédures. La recette Chromium nécessite Google Chrome. Elle crée son propre espace temporaire et simule le fournisseur.

```bash
./atelier test -q
.venv/bin/python -m pytest -q circuit procedure
node --test circuit/test_notation_unitaire.cjs
npm --prefix frontend run lint
npm --prefix frontend run build
node frontend/tests/poste-production.cjs
```
