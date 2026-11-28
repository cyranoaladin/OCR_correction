import csv
import io
import re
import unicodedata
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .store import all_rows, one

YEAR = r"^\d{4}-\d{4}$"
PROFILES = [
    "Première EDS mathématiques", "Terminale EDS mathématiques", "Terminale mathématiques expertes",
    "Première EDS NSI", "Seconde SNT",
]
ATTENDANCE = {"present", "absent", "exempt", "not_submitted", "not_imported"}


class GroupInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    year: str = Field(pattern=YEAR)
    workspace: int = 1


class CsvInput(BaseModel):
    csv: str = Field(min_length=1, max_length=1_000_000)
    year: str = Field(pattern=YEAR)
    workspace: int = 1
    separator: str | None = Field(default=None, pattern=r"^[;,\t]$")
    header_row: int = Field(default=1, ge=1, le=50)
    role: Literal["roster", "mapping", "matching"] | None = None
    default_group: str = Field(default="", max_length=120)
    column_map: dict[Literal["student_id", "nom", "prenom", "classe", "groupe", "full_name"], int] | None = None
    full_name_convention: Literal["surname_uppercase_first"] | None = None
    trusted_ids: bool = False
    identities: dict[int, int] = Field(default_factory=dict, max_length=5000)


def group(conn, workspace, year, name):
    name = name.strip()
    if not name:
        raise HTTPException(422, "Nom de groupe vide.")
    conn.execute("INSERT OR IGNORE INTO school_group(workspace_id,year,name) VALUES (?,?,?)",
                 (workspace, year, name))
    return one(conn, "SELECT * FROM school_group WHERE workspace_id=? AND year=? AND name=?",
               (workspace, year, name))


CSV_FIELDS = ("student_id", "nom", "prenom", "classe", "groupe", "full_name")


def _normalized(value):
    return "".join(letter for letter in unicodedata.normalize("NFKD", value.casefold())
                   if not unicodedata.combining(letter)).strip()


def csv_preview(conn, request):
    if request.role is None:
        request = request.model_copy(update={"role": "roster", "trusted_ids": True})
    one(conn, "SELECT id FROM workspace WHERE id=?", (request.workspace,))
    result = {"role": request.role, "rows": [], "errors": [], "columns": [], "proposed_map": {},
              "detected_rows": 0, "encoding": "UTF-8", "separator": request.separator, "pending": 0}
    rows, errors = result["rows"], result["errors"]
    line = request.header_row
    try:
        lines = request.csv.removeprefix("\ufeff").splitlines(keepends=True)
        header_line = lines[line - 1]
        separator = request.separator or csv.Sniffer().sniff(header_line, delimiters=";,\t").delimiter
        reader = csv.reader(io.StringIO("".join(lines[line - 1:]), newline=""), delimiter=separator, strict=True)
        columns = next(reader)
        if len(columns) > 100 or any(len(value) > 160 for value in columns):
            raise ValueError("Nombre de colonnes ou longueur d’en-tête hors limite.")
        proposed = {}
        names = [_normalized(value) for value in columns]
        for field in CSV_FIELDS:
            aliases = {field, "nom de famille"} if field == "nom" else {field}
            if field == "full_name":
                aliases |= {"eleve", "eleves", "nom prenom", "nom et prenom"}
            if field == "student_id":
                aliases |= {"identifiant", "ine", "identifiant eleve"}
            positions = [index for index, name in enumerate(names) if name in aliases]
            if len(positions) == 1:
                proposed[field] = positions[0]
        result.update(columns=columns, proposed_map=proposed, separator=separator)
        if request.role != "roster":
            for raw in reader:
                if raw:
                    result["detected_rows"] += 1
                if result["detected_rows"] > 5000:
                    raise ValueError("Le CSV dépasse 5 000 lignes.")
            return result
        mapping = proposed if request.column_map is None else request.column_map
        positions = list(mapping.values())
        separate = {"nom", "prenom"}.issubset(mapping)
        joined = "full_name" in mapping and request.full_name_convention == "surname_uppercase_first"
        if (not (separate or joined) or ("classe" not in mapping and not request.default_group.strip())
                or (request.trusted_ids and request.column_map is not None and "student_id" not in mapping)
                or len(set(positions)) != len(positions) or any(not 0 <= index < len(columns) for index in positions)):
            raise ValueError("Choisissez des colonnes distinctes ou confirmez la présentation du nom complet, puis la destination.")
        students = all_rows(conn, "SELECT id,student_id,nom,prenom FROM student WHERE workspace_id=? ORDER BY id",
                            (request.workspace,))
        by_external = {student["student_id"]: student for student in students}
        by_id = {student["id"]: student for student in students}
        by_name = {}
        for student in students:
            by_name.setdefault((_normalized(student["nom"]), _normalized(student["prenom"])), []).append(student)
        seen, imported_identity = set(), {}
        for raw in reader:
            line = reader.line_num + request.header_row - 1
            if not raw:
                continue
            result["detected_rows"] += 1
            if result["detected_rows"] > 5000:
                raise ValueError("Le CSV dépasse 5 000 lignes.")
            if len(raw) != len(columns):
                errors.append({"line": line, "message": "Le nombre de cellules ne correspond pas à l’en-tête."})
                continue
            values = {field: raw[mapping[field]] if field in mapping else "" for field in CSV_FIELDS if field != "full_name"}
            if joined and not separate:
                full_name = raw[mapping["full_name"]]
                tokens = list(re.finditer(r"\S+", full_name))
                first_given = next((word.start() for word in tokens if not word.group().isupper()), 0)
                values.update(nom=full_name[:first_given].strip(), prenom=full_name[first_given:].strip())
            if request.identities.get(line) == -1:
                rows.append(dict(values, line=line, action="laisser en attente"))
                continue
            values["classe"] = values["classe"].strip() or request.default_group.strip()
            values["groupe"] = values["groupe"].strip()
            if (not all(values[field].strip() for field in ("nom", "prenom", "classe")) or any(
                    len(value) > 160 or re.search(r"[\x00-\x1f]", value) for value in values.values())):
                errors.append({"line": line, "message": "Valeur obligatoire absente, trop longue ou caractère de contrôle."})
                continue
            choice = request.identities.get(line)
            namesake = by_name.get((_normalized(values["nom"]), _normalized(values["prenom"])), [])
            external = values["student_id"]
            reliable = request.trusted_ids and bool(external.strip())
            existing = by_external.get(external) if reliable else None
            if choice is not None and choice > 0:
                selected = by_id.get(choice)
                if not selected or (existing and selected != existing):
                    errors.append({"line": line, "message": "L’identité sélectionnée est incompatible avec cet espace ou cet identifiant."})
                    continue
                rows.append(dict(values, line=line, action="rattacher", internal_id=choice))
                continue
            same_name = existing is not None and existing in namesake
            if reliable and choice is None and (existing is None or same_name):
                identity = (_normalized(values["nom"]), _normalized(values["prenom"]))
                if imported_identity.setdefault(external, identity) != identity:
                    errors.append({"line": line, "message": "Un même identifiant attribue la liste à plusieurs identités."})
                    continue
                key = (external, values["classe"], values["groupe"])
                if key in seen:
                    errors.append({"line": line, "message": "Identifiant et inscription répétés dans cette liste."})
                    continue
                seen.add(key)
                rows.append(dict(values, line=line, action="rattacher" if existing else "créer",
                                 internal_id=existing["id"] if existing else None))
            elif choice == 0 and existing is None:
                rows.append(dict(values, student_id="", line=line, action="créer"))
            else:
                matches = [existing] if existing is not None else namesake
                rows.append(dict(values, line=line, action="à confirmer", candidates=[
                    {**match, "groups": [record["name"] for record in all_rows(conn, """
                        SELECT g.name FROM enrollment e JOIN school_group g ON g.id=e.group_id
                        WHERE e.student_id=? AND g.year=? ORDER BY g.name""", (match["id"], request.year))]}
                    for match in matches]))
                result["pending"] += 1
    except (csv.Error, ValueError, IndexError, StopIteration) as error:
        errors.append({"line": line, "message": str(error) if isinstance(error, ValueError) else
                       "CSV illisible. Vérifiez l’en-tête et le séparateur."})
    return result


def import_csv(conn, request):
    if request.role in {"mapping", "matching"}:
        raise HTTPException(422, "Ce CSV fournit des propositions de provenance ou de rapprochement. Sélectionnez le parcours du lot.")
    preview = csv_preview(conn, request)
    if preview["errors"] or preview.get("pending"):
        raise HTTPException(422, {**preview, "message": "Vérifiez les colonnes et confirmez ou écartez les rapprochements en attente."})
    for row in preview["rows"]:
        if row["action"] == "laisser en attente":
            continue
        student_id = row.get("internal_id")
        if student_id is None:
            row["student_id"] = row["student_id"] or "local-" + uuid4().hex[:20]
            student_id = one(conn, """INSERT INTO student(workspace_id,student_id,nom,prenom) VALUES (?,?,?,?)
                ON CONFLICT(workspace_id,student_id) DO UPDATE SET student_id=excluded.student_id RETURNING id""",
                             (request.workspace, row["student_id"], row["nom"], row["prenom"]))["id"]
        for name in dict.fromkeys((row["classe"], row["groupe"])):
            if name:
                target = group(conn, request.workspace, request.year, name)
                conn.execute("INSERT OR IGNORE INTO enrollment VALUES (?,?)", (target["id"], student_id))
    return preview
