# Temps du prévol de lecture OCR

Ce banc hors CI chronomètre la réponse HTTP locale au prévol individuel et au prévol de lot. Il appelle les routes de l’application avec FastAPI TestClient, un budget fictif et un transport fournisseur `httpx.MockTransport` qui fait échouer toute tentative de sortie. Bubblewrap coupe le réseau et monte le code, les tests et l’environnement Python en lecture seule. Le PDF, les bases, les identités et les images sont générés à chaque répétition dans un répertoire temporaire.

## Reproduire les mesures

Utiliser Linux x86-64 avec Bash, Bubblewrap autorisé à créer des espaces de noms, un environnement Python de développement du projet déjà installé et les mêmes bibliothèques système pour tous les arbres. Préparer trois checkouts des versions à comparer. Par exemple, après avoir placé le commit du correctif RGB sur la branche courante, `final` désigne cette tête, `candidat` son parent et `reference` la base de la branche. Utiliser les SHA de la comparaison pour rejouer ultérieurement.

Depuis la racine du dépôt, adapter les chemins et choisir dans `taskset -pc $$` un processeur disponible. L’affinité est optionnelle. Les trois versions utilisent le même environnement.

```bash
bench=scripts/bench_prevol
taskset -c 6 bash "$bench/alterner.sh" .venv 6 ../reference ../candidat ../final > mesures.jsonl
python3 "$bench/resumer.py" mesures.jsonl --repetitions 6
```

Un cycle de six répétitions occupe chaque position d’ordre deux fois par version. Chaque version démarre dans un processus neuf par répétition. L’ordre des trois scénarios est inversé un tour sur deux. On peut omettre le dernier arbre pour une comparaison de deux versions alternées. Le résumé contrôle les dimensions, les empreintes sources, le nombre de pages distinctes, le nombre de rendus et la complétude des répétitions pour les contrats de ces versions.

Pour ventiler un cycle, les mesures de fonctions s’imbriquent. Il faut les lire séparément.

```bash
bash "$bench/isole.sh" ../candidat .venv .venv/bin/python /bench/banc.py candidat 0 --profile > profil.jsonl
```

Le contrôle de fidélité produit 24 empreintes de JPEG masqués par version. Il couvre les sources RGB, RGBA, niveaux de gris, CMYK et palette, les orientations EXIF 1 et 6, avec et sans recadrage. Il vérifie également la suppression du commentaire fictif et des métadonnées.

```bash
for version in candidat final; do
  bash "$bench/isole.sh" "../$version" .venv .venv/bin/python - < "$bench/comparer-jpeg.py" > "jpeg-$version.json"
done
cmp jpeg-candidat.json jpeg-final.json
```

## Résultats locaux

Les chiffres sont des millisecondes écoulées pour le POST complet, du départ du TestClient à sa réponse. Chaque cellule donne la médiane et [minimum–maximum] de six valeurs indépendantes. Pour les passages suivants, une valeur par répétition est la médiane de trois POST consécutifs sur les mêmes copies. Les 216 POST de la campagne ont réussi sans appel fournisseur ni réservation. L’environnement utilisait Linux x86-64, Python 3.12.3, Pillow 13.0.0, FastAPI 0.165.0 et HTTPX 0.28.1.

| Scénario (2481 × 3508 pixels par page) | Passage | Référence | Candidat avec empreinte | Final avec optimisation RGB |
|---|---|---:|---:|---:|
| Page témoin historique | Premier prévol | 24,6 [21,7–28,9] | 299,8 [294,4–342,8] | 276,7 [243,3–355,8] |
| Page témoin historique | Suivants | 17,3 [15,6–21,3] | 20,8 [18,1–24,5] | 20,7 [17,2–23,7] |
| Une page, un rectangle masqué | Premier prévol | 18,8 [15,5–22,7] | 294,4 [292,0–341,9] | 243,9 [242,2–246,5] |
| Une page, un rectangle masqué | Suivants | 18,5 [16,1–20,0] | 20,1 [17,7–23,1] | 20,8 [17,7–21,2] |
| Trois copies, trois pages masquées distinctes | Premier prévol | 30,4 [25,9–32,5] | 872,4 [846,0–905,2] | 703,6 [698,0–856,9] |
| Trois copies, trois pages masquées distinctes | Suivants | 27,3 [24,0–29,7] | 29,5 [29,0–32,7] | 32,1 [28,7–37,6] |

La page historique utilise directement la fixture `ready`, le modèle fictif et la sélection du test de prévol, avec son masque approuvé sans rectangle. Son SHA-256 source est `5ff9f204bc1027f6205d7690b83752ae0124f7f34a1deb217e1132567c8e2b17`. La page masquée est également la première des trois pages distinctes du lot, pour lequel le modèle simulé est `gpt-6-astra`.

Le premier passage commence avec le cache d’empreintes vide dans une nouvelle application locale, après import des sources et amorçage du client. Les caches système peuvent être chauds. L’ancienne référence compte zéro rendu. Le candidat et le final en comptent exactement un par page au premier passage, puis zéro aux trois suivants. Sur un cycle de profilage distinct du candidat, le rendu a pris 268 ms sur 271 ms de calcul d’empreinte pour le témoin et 806 ms sur 819 ms pour le lot.

Le traitement final évite deux conversions RGB vers RGB de la page entière. Sur les six blocs appariés, le premier passage accélère six fois sur six avec le masque et avec le lot. Les médianes baissent respectivement de 50,5 ms et 168,8 ms. Le témoin historique accélère dans quatre blocs sur six. Le premier prévol final reste plus lent que la référence qui ne scellait pas les octets rendus. Les médianes à chaud évoluent de −0,1 ms à +2,6 ms selon le cas et les plages se recouvrent.

Ces mesures évaluent le prévol local, sur une machine et trois cas synthétiques. Elles ne quantifient ni le temps complet par copie validée, ni la qualité pédagogique, ni le coût ou la réutilisation du cache fournisseur.
