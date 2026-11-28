from .school import PROFILES

RETRIEVED = "2026-11-22"
MINISTRY = "https://www.education.gouv.fr"

MATH = [
    ("chercher", "Chercher"), ("modeliser", "Modéliser"), ("representer", "Représenter"),
    ("raisonner", "Raisonner"), ("calculer", "Calculer"), ("communiquer", "Communiquer"),
]
NSI = [
    ("modeliser", "Modéliser un traitement de l’information"),
    ("decomposer", "Décomposer un problème"),
    ("algorithme", "Construire un algorithme"),
    ("programme", "Programmer et vérifier une solution"),
    ("donnees", "Mettre en œuvre des traitements de données"),
    ("abstraction", "Abstraire et généraliser"),
]
SNT = [
    ("dns", "Internet · Relier nom de domaine et adresse IP"),
    ("protocoles", "Internet · Distinguer les fonctions de TCP et d’IP"),
    ("web", "Web · Distinguer contenu et présentation d’une page"),
    ("reseaux", "Réseaux sociaux · Identifier leurs caractéristiques"),
    ("donnees", "Données · Distinguer descripteur et valeur"),
    ("cartographie", "Cartographie · Expliquer la géolocalisation"),
    ("embarque", "Objets connectés · Relier capteur, programme et actionneur"),
    ("photo", "Photographie · Exploiter les métadonnées d’une image"),
]
PROFILE_DATA = {
    PROFILES[0]: ("Mathématiques", "Première", MATH),
    PROFILES[1]: ("Mathématiques", "Terminale", MATH),
    PROFILES[2]: ("Mathématiques", "Terminale", [*MATH, ("congruences", "Arithmétique · Résoudre une congruence")]),
    PROFILES[3]: ("Numérique et sciences informatiques", "Première", NSI),
    PROFILES[4]: ("Sciences numériques et technologie", "Seconde", SNT),
}
RECORDS = [
    ("math-1-2019", PROFILES[0], 2019, MINISTRY + "/bo/19/Special1/MENE1901632A.htm"),
    ("math-1-2026", PROFILES[0], 2026, MINISTRY + "/bo/2026/Hebdo14/MENE2602917A"),
    ("math-t-2020", PROFILES[1], 2020, MINISTRY + "/bo/19/Special8/MENE1921246A.htm"),
    ("math-t-2027", PROFILES[1], 2027, MINISTRY + "/bo/2026/Hebdo14/MENE2602919A"),
    ("math-e-2020", PROFILES[2], 2020, MINISTRY + "/bo/19/Special8/MENE1921264A.htm"),
    ("nsi-1-2019", PROFILES[3], 2019, MINISTRY + "/bo/19/Special1/MENE1901633A.htm"),
    ("snt-2-2019", PROFILES[4], 2019, "https://eduscol.education.gouv.fr/5841/programmes-et-ressources-en-sciences-numeriques-et-technologie-voie-gt"),
]


def record(key, profile, year, url):
    discipline, level, _ = PROFILE_DATA[profile]
    return {"id": key, "profile": profile, "discipline": discipline, "level": level,
            "effective_year": year, "official_source": url, "retrieved": RETRIEVED}


def objective_labels(curriculum_id):
    profile = next((profile for key, profile, _, _ in RECORDS if key == curriculum_id), None)
    return {f"{curriculum_id}.{key}": label for key, label in PROFILE_DATA[profile][2]} if profile else {}


def catalog():
    return [{**record(key, profile, year, url),
             "objectives": [{"id": identifier, "label": label} for identifier, label in objective_labels(key).items()]}
            for key, profile, year, url in RECORDS]


def select(profile, school_year):
    starting = int(school_year.split("-")[0])
    matches = [record(*entry) for entry in RECORDS if entry[1] == profile and entry[2] <= starting]
    return max(matches, key=lambda entry: entry["effective_year"]) if matches else None
