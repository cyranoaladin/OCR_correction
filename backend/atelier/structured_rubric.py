import json
import re
from decimal import Decimal, InvalidOperation
from itertools import accumulate

from .grading import IDENTIFIER, display


FORMAT_VERSION = "bareme-ia/1"
MAX_BYTES = 512_000
MAX_CRITERIA = 200
MAX_CREDIT_VALUES = 50
MAX_NUMBER = Decimal(999999)
MAX_DEPTH = 32
KEYS = {"titre", "version", "source", "donnees", "unite_en_points", "max_unites", "exercices",
        "consignes", "questions", "contrat_sortie"}
QUESTION_KEYS = {"id", "exercice", "max_unites", "criteres", "enonce", "consignes"}
CRITERION_KEYS = {"id", "max_unites", "attendu", "consignes"}
FIRST_CREDIT = re.compile(r"(?:^|\()\s*(\d+)\s+unités?\s+(?:si|pour|par)\b", re.IGNORECASE)
ADDITIONAL_CREDIT = re.compile(r"(?:,|\bpuis)\s*(\d+)\s+(?:unités?\s+)?supplémentaires?\b", re.IGNORECASE)
COMPONENT_CREDIT = re.compile(r",\s*(\d+)\s+(?:unités?\s+)?(?:si|pour|par)\b", re.IGNORECASE)
ALTERNATIVE_CREDIT = re.compile(r"\bou\s+(\d+)\s+(?:unités?\s+)?(?:si|pour|par)\b", re.IGNORECASE)

ADAPTATIONS = [
    "Le scan est une preuve. Une contradiction rouvre les critères dépendants et laisse la transcription à revoir.",
    "La rature reste dans la source. Une réponse clairement abandonnée peut être exclue, une rature ambiguë reste à revoir.",
    "Un zéro pour absence exige la vérification des pages, de l’attribution et des éventuels renvois.",
    "valide désigne une proposition au maximum, partiel un crédit positif autorisé, incorrect une tentative à zéro.",
    "non_traite désigne une absence vérifiée. a_verifier garde un score indéterminé et un motif.",
    "corrigee désigne une proposition complète. La validation humaine et l’instantané final restent des actions de l’Atelier.",
    "Le contrat de sortie fourni documente le barème. L’Atelier construit son propre schéma technique.",
]


class ObjectPairs(list):
    """Distingue les paires d’un objet d’un tableau préparé par le décodeur."""


def _path(parent, key):
    return f"{parent}.{key}" if re.fullmatch(r"[\w-]+", key) else f"{parent}[{json.dumps(key, ensure_ascii=True)}]"


def _error(path, explanation):
    raise ValueError(f"{path} — {explanation}")


def _unicode(value, path):
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        _error(path, "Caractère Unicode incomplet. Vérifiez les séquences échappées.")
    return value


def _walk(value, path, depth=0):
    if depth > MAX_DEPTH:
        _error(path, f"Structure trop imbriquée, profondeur maximale {MAX_DEPTH}.")
    if isinstance(value, ObjectPairs):
        result = {}
        for key, entry in value:
            child = _path(path, key)
            if key in result:
                _error(child, "Clé dupliquée. Conservez une seule déclaration.")
            result[_unicode(key, child)] = _walk(entry, child, depth + 1)
        return result
    if isinstance(value, list):
        return [_walk(entry, f"{path}[{index}]", depth + 1) for index, entry in enumerate(value)]
    return _unicode(value, path) if isinstance(value, str) else value


def _nonfinite(_value):
    _error("$", "Nombre non fini. Utilisez une valeur numérique finie.")


def _decode(raw):
    if len(raw) > MAX_BYTES:
        _error("$", f"Fichier trop volumineux ({len(raw)} octets). Maximum {MAX_BYTES} octets.")
    try:
        value = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        _error("$", f"Encodage UTF-8 attendu. Octet invalide à la position {error.start}.")
    try:
        pairs = json.loads(value, object_pairs_hook=ObjectPairs, parse_float=Decimal, parse_constant=_nonfinite)
    except json.JSONDecodeError as error:
        _error("$", f"Syntaxe JSON invalide à la ligne {error.lineno}, colonne {error.colno}.")
    except RecursionError:
        _error("$", f"Structure trop imbriquée, profondeur maximale {MAX_DEPTH}.")
    except (ValueError, InvalidOperation) as error:
        if str(error).startswith("$"):
            raise
        _error("$", "Nombre JSON hors des limites de lecture.")
    return _walk(pairs, "$")


def _object(value, path):
    if not isinstance(value, dict):
        _error(path, "Objet JSON attendu.")
    return value


def _array(value, path, *, required=True):
    if not isinstance(value, list) or (required and not value):
        _error(path, "Tableau non vide attendu." if required else "Tableau attendu.")
    return value


def _text(value, path, limit):
    if not isinstance(value, str) or not value.strip():
        _error(path, "Texte non vide attendu.")
    if len(value) > limit:
        _error(path, f"Texte de {len(value)} caractères, maximum {limit}.")
    return value


def _identifier(value, path):
    if not isinstance(value, str) or not re.fullmatch(IDENTIFIER, value):
        _error(path, "Identifiant texte attendu (lettres, chiffres, point, tiret ou souligné).")
    return value


def _maximum(value, path):
    if type(value) is not int or value <= 0:
        _error(path, "Nombre entier strictement positif attendu pour le maximum d’unités.")
    return value


def _unit(value):
    path = "$.unite_en_points"
    quantum = Decimal("0.000001")
    if type(value) not in (Decimal, int) or not quantum <= value <= MAX_NUMBER:
        _error(path, "Nombre compris entre 0,000001 et 999999 attendu.")
    unit = Decimal(value).quantize(quantum)
    if unit != value:
        _error(path, "L’unité doit être exacte avec six décimales au maximum.")
    return unit.normalize()


def _points(unit, amount, path):
    points = unit * amount
    if points > MAX_NUMBER:
        _error(path, f"Maximum converti supérieur à {MAX_NUMBER} points.")
    return display(points.normalize())


def _equal_sum(path, declared, computed, components):
    if declared != computed:
        _error(path, f"Maximum déclaré {declared}, somme des {components} {computed}. Vérifiez les poids.")


def _instructions(value, path):
    return [_text(entry, f"{path}[{index}]", 20_000) for index, entry in enumerate(_array(value, path, required=False))]


def _unknown(item, known, path, warnings):
    for key in item:
        if key not in known:
            warnings.append(f"{_path(path, key)} — Champ conservé dans l’original, sans effet sur l’import.")


def _exercise_for_question(question, key, exercises, path):
    if "exercice" in question:
        exercise = _identifier(question["exercice"], path)
        if exercise not in exercises:
            _error(path, f"L’exercice « {exercise} » n’est pas déclaré dans exercices.")
        return exercise
    matches = [exercise for exercise in exercises if key.startswith(exercise + ".")]
    if len(matches) != 1:
        _error(path, f"Rattachement non déterminé pour « {key} ». Renseignez son exercice déclaré.")
    return matches[0]


def _credit_values(texts, maximum):
    values = {0, maximum}
    review = []
    digits = len(str(maximum))
    for rule in texts:
        first = FIRST_CREDIT.search(rule)
        if not first:
            continue
        review.append(rule)
        rest = rule[first.end():]
        additional = ADDITIONAL_CREDIT.findall(rest)
        components = COMPONENT_CREDIT.findall(rest)
        alternatives = ALTERNATIVE_CREDIT.findall(rest)
        if any(len(value) > digits for value in [first.group(1), *additional, *components, *alternatives]):
            continue
        head = int(first.group(1))
        if additional:
            candidates = set(accumulate([head, *map(int, additional)]))
        else:
            candidates = {head}
            for component in map(int, components):
                candidates.update({component, *(value + component for value in candidates)})
                if len(candidates) > MAX_CREDIT_VALUES:
                    break
        candidates.update(map(int, alternatives))
        if len(values | candidates) <= MAX_CREDIT_VALUES and all(0 < value <= maximum for value in candidates):
            values.update(candidates)
    return sorted(values), review


def _preview_json(value):
    if isinstance(value, dict):
        return {key: _preview_json(entry) for key, entry in value.items()}
    if isinstance(value, list):
        return [_preview_json(entry) for entry in value]
    return str(value) if isinstance(value, Decimal) else value


def parse_structured_rubric(raw: bytes):
    document = _object(_decode(raw), "$")
    warnings = []
    _unknown(document, KEYS, "$", warnings)
    title = _text(document.get("titre"), "$.titre", 240)
    version = _text(document.get("version"), "$.version", 120)
    source = _text(document.get("source"), "$.source", 1000)
    data = {key: _text(value, _path("$.donnees", key), 20_000)
            for key, value in _object(document.get("donnees"), "$.donnees").items()}
    rules = _instructions(document.get("consignes"), "$.consignes")
    contract = _object(document.get("contrat_sortie"), "$.contrat_sortie")
    maximum = _maximum(document.get("max_unites"), "$.max_unites")
    unit = _unit(document.get("unite_en_points"))
    total = _points(unit, maximum, "$.max_unites")
    exercises = {}
    for key, value in _object(document.get("exercices"), "$.exercices").items():
        path = _path("$.exercices", key)
        exercises[_identifier(key, path)] = _maximum(value, path)
    _equal_sum("$.max_unites", maximum, sum(exercises.values()), "exercices")

    exercise_sums = dict.fromkeys(exercises, 0)
    questions = []
    criteria = []
    credit_reviews = []
    question_ids = set()
    criterion_ids = set()
    for index, entry in enumerate(_array(document.get("questions"), "$.questions")):
        path = f"$.questions[{index}]"
        question = _object(entry, path)
        _unknown(question, QUESTION_KEYS, path, warnings)
        key = _identifier(question.get("id"), f"{path}.id")
        if key in question_ids:
            _error(f"{path}.id", f"Question « {key} » déjà déclarée. Utilisez des identifiants distincts.")
        question_ids.add(key)
        exercise = _exercise_for_question(question, key, exercises, f"{path}.exercice")
        amount = _maximum(question.get("max_unites"), f"{path}.max_unites")
        statement = _text(question["enonce"], f"{path}.enonce", 100_000) if "enonce" in question else ""
        instructions = _instructions(question.get("consignes", []), f"{path}.consignes")
        criteria_sum = 0
        children = []
        for child_index, child in enumerate(_array(question.get("criteres"), f"{path}.criteres")):
            child_path = f"{path}.criteres[{child_index}]"
            item = _object(child, child_path)
            _unknown(item, CRITERION_KEYS, child_path, warnings)
            identifier = _identifier(item.get("id"), f"{child_path}.id")
            if identifier in criterion_ids:
                _error(f"{child_path}.id", f"Critère « {identifier} » déjà déclaré. Utilisez des identifiants distincts.")
            criterion_ids.add(identifier)
            if len(criterion_ids) > MAX_CRITERIA:
                _error("$.questions", f"Maximum {MAX_CRITERIA} critères par évaluation.")
            limit = _maximum(item.get("max_unites"), f"{child_path}.max_unites")
            label = _text(item.get("attendu"), f"{child_path}.attendu", 1000)
            item_rules = "\n".join(_instructions(item.get("consignes", []), f"{child_path}.consignes"))
            if len(item_rules) > 5000:
                _error(f"{child_path}.consignes", "Maximum 5000 caractères pour les consignes d’un critère.")
            mention = re.compile(r"(?<![\w.-])" + re.escape(identifier) + r"(?![\w.-])")
            allowed, sources = _credit_values([label, *item_rules.splitlines(),
                                                *(rule for rule in rules + instructions if mention.search(rule))], limit)
            if sources:
                credit_reviews.append({"criterion_id": identifier, "allowed_units": allowed,
                                       "source": "\n".join(sources),
                                       "reason": "Crédits proposés à partir du texte. Confirmer leurs conditions et les voies alternatives."})
            criteria.append({"id": identifier, "question": key, "label": label,
                             "max": _points(unit, limit, f"{child_path}.max_unites"), "step": display(unit),
                             "values": [_points(unit, value, f"{child_path}.max_unites") for value in allowed],
                             "rules": item_rules})
            children.append(identifier)
            criteria_sum += limit
        _equal_sum(f"{path}.max_unites", amount, criteria_sum, "critères")
        exercise_sums[exercise] += amount
        questions.append({"id": key, "exercise": exercise, "max_units": amount, "criteria_ids": children,
                          "total_points": _points(unit, amount, f"{path}.max_unites"),
                          "statement": statement, "instructions": instructions})

    for key, amount in exercises.items():
        _equal_sum(_path("$.exercices", key), amount, exercise_sums[key], "questions")
    return {"title": title, "declared_version": version, "format_version": FORMAT_VERSION,
            "source": source, "unit": display(unit), "max_units": maximum, "total_points": total,
            "exercises": [{"id": key, "max_units": amount, "total_points": _points(unit, amount, _path("$.exercices", key))}
                          for key, amount in exercises.items()],
            "questions": questions, "criteria": criteria, "data": data, "rules": rules,
            "output_contract": _preview_json(contract), "credit_reviews": credit_reviews,
            "adaptations": ADAPTATIONS, "warnings": warnings}
