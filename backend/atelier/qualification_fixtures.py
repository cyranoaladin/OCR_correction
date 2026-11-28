"""Les deux cas imprimés de la recette IA et leurs empreintes admises."""

CASES = {
    "math": {
        "profile": "Première EDS mathématiques",
        "subject": "Résoudre x² − 4 = 0 dans ℝ en justifiant.",
        "reference": "Factoriser (x − 2)(x + 2) puis appliquer la règle du produit nul.",
        "literal": "x² − 4 = 0\nx² = 4\nx = 2 ou x = −2",
        "rubric": [
            {"id": "M1", "question": "Q1", "label": "Transformation valide et justification",
             "max": "1", "rules": "Une méthode valide par racine carrée donne le même crédit."},
            {"id": "M2", "question": "Q1", "label": "Deux solutions opposées exactes", "max": "1"},
        ],
        "expected_points": {"M1": "1", "M2": "1"},
    },
    "python": {
        "profile": "Première EDS NSI",
        "subject": "Écrire la fonction carre(n) qui renvoie le carré d’un entier n.",
        "reference": "def carre(n):\n    return n ** 2",
        "literal": "def carre(n):\n    return n * n",
        "rubric": [
            {"id": "P1", "question": "Q1", "label": "Carré calculé pour toute entrée entière", "max": "1",
             "rules": "Le produit de n par lui-même est correct."},
            {"id": "P2", "question": "Q1", "label": "Bloc de fonction correctement indenté", "max": "1"},
        ],
        "expected_points": {"P1": "1", "P2": "1"},
    },
}

PRINTED_DIGESTS = {
    "math": ("46d419322d843f1320091c65f174766eafd9f2173d313778aa1ba04ce64e1c26",
             "c322094380608a2891a6b7c47121ecbe0801d00881036146745fd41982bbb25f"),
    "python": ("fd88e641df129b1d92c254e048c8b7324699114d7e7b2f88511ed0d22093f950",
               "64621e5c787438708a6a44f3734c4d399bee385488e828e4e23b84c4a3e84c71"),
}
