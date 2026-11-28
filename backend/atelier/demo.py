import io
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Request
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from .assessment_routes import AssessmentInput, create_assessment, update_rubric
from .copies import CopyInput, CopyPatch, create_copy, finalize, patch_copy, record_decision
from .documents import prepare_upload
from .grading import DecisionInput, RubricInput
from .publication import publication, publish
from .school import CsvInput, PROFILES, import_csv
from .store import dump, load, one
from .worker import apply_import, apply_reference_import

router = APIRouter()
ROOT = Path(__file__).resolve().parents[2]
DATA = [
    ("Variation d’un trinôme", "Étudier le signe de la dérivée puis les variations de f(x)=x²−4x+3.",
     "f′(x)=2x−4. La fonction décroît jusqu’à 2 puis croît.", "Calcul et variations",
     "f′(x) = 2x − 4", "Le signe de f′ change en 2.", "f′(x) = 2x + 4", "Je trouve un minimum en −2."),
    ("Suite et récurrence", "Prouver que la suite définie par u₀=1 et uₙ₊₁=2uₙ vaut 2ⁿ.",
     "Par récurrence, vérifier u₀=1 et la multiplication par 2.", "Justifier par récurrence",
     "u₀ = 1 = 2⁰", "Si uₙ = 2ⁿ, alors uₙ₊₁ = 2 × 2ⁿ.", "u₀ = 0", "La formule est vraie sans preuve."),
    ("Équation complexe", "Résoudre z² + 4 = 0 dans ℂ.",
     "Les solutions sont 2i et −2i. On peut factoriser.", "Calculer dans ℂ",
     "z² = −4", "z = 2i ou z = −2i.", "z² = 4", "z = 2 ou z = −2."),
    ("Parcours d’une liste Python", "Écrire une fonction taille qui compte les éléments d’une liste.",
     "Initialiser un compteur à 0 et l’incrémenter une fois par élément.", "Écrire un parcours",
     "    n = 0", "    return n", "    n = 1", "    return n"),
    ("Résolution DNS", "Expliquer l’utilité du DNS avant d’établir une connexion à un site.",
     "Le DNS associe un nom de domaine à une ou plusieurs adresses IP.", "Expliquer un service réseau",
     "Le navigateur demande l’adresse IP", "qui correspond au nom du site.", "Le DNS ressemble au Wi-Fi.", "Il donne du réseau au navigateur."),
]


def lines_for(index, formula, explanation):
    if index != 3:
        return [formula, explanation]
    return ["def taille(L):", formula, "    for element in L:", "        n = n + 1", explanation]


def fixture_pdf(index, name, correct, incorrect):
    font = "AtelierDemo"
    pdfmetrics.registerFont(TTFont(font, "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"))
    output = io.BytesIO()
    book = Canvas(output, pagesize=A4, invariant=1)
    for page, lines in enumerate((correct, incorrect, ["Annexe | copie 002", "Vérification de la question 1."])):
        # A rotated source is intentional. Draw the content with a matching
        # inverse so the decoded page is legible at its initial orientation.
        if page == 1:
            book.setPageRotation(180)
            book.translate(A4[0], A4[1])
            book.rotate(180)
        else:
            book.setPageRotation(0)
        book.setFillColor(HexColor("#64748b"))
        book.setFont("Helvetica", 11)
        book.drawString(56, 790, "COPIE FICTIVE   /   " + ("001" if page == 0 else "002"))
        book.drawString(56, 760, name)
        book.setStrokeColor(HexColor("#d7e2f5"))
        for row in range(24):
            y = 716 - row * 27
            book.line(45, y, 550, y)
        book.setFillColor(HexColor("#244476"))
        book.setFont(font, 14)
        for row, line in enumerate(lines):
            book.drawString(62, 702 - row * 27, line)
        book.showPage()
    book.save()
    return output.getvalue()


def seed(store):
    with store.transaction() as conn:
        cached = conn.execute("SELECT value FROM settings WHERE key='demo'").fetchone()
        if cached:
            return load(cached["value"])
    with publication(store, "demo") as staged:
        return create_seed(store, staged)


def create_seed(store, staged):
    sources = []
    for index, (title, _, _, _, formula, explanation, mistake, wrong) in enumerate(DATA):
        correct, incorrect = lines_for(index, formula, explanation), lines_for(index, mistake, wrong)
        name = f"fictif-{index+1}.pdf"
        raw = fixture_pdf(index, title, correct, incorrect)
        sources.append((prepare_upload(name, raw, staged, private_workspace=True), correct, incorrect))
    with store.transaction(write=True) as conn:
        cached = conn.execute("SELECT value FROM settings WHERE key='demo'").fetchone()
        if cached:
            return load(cached["value"])
        publish(store.blobs, staged)
        workspace = one(conn, "INSERT INTO workspace(name) VALUES ('Démonstration fictive') RETURNING id")["id"]
        import_csv(conn, CsvInput(csv=(ROOT / "demo/eleves.csv").read_text(), year="2026-2027", workspace=workspace))
        group = one(conn, "SELECT id FROM school_group WHERE workspace_id=? AND name='Classe Démo A'", (workspace,))["id"]
        first = {"workspace_id": workspace}
        for index, (entry, source) in enumerate(zip(DATA, sources)):
            title, subject, reference, skill, *_ = entry
            records, correct, incorrect = source
            assessment = create_assessment(conn, AssessmentInput(title=title, date=f"2026-11-{12+index:02d}",
                                                                profile=PROFILES[index], group_id=group))
            aid = assessment["id"]
            update_rubric(conn, aid, RubricInput(version=1, subject=subject, reference=reference, rubric=[
                {"id": "Q1-C1", "question": "Q1", "label": "Méthode et production attendue", "max": "2",
                 "skill": skill, "rules": "Accepter une méthode équivalente. Séparer la méthode du résultat."}
            ]))
            pages = apply_import(conn, aid, records, "scan")["page_ids"]
            students = [one(conn, "SELECT id FROM student WHERE workspace_id=? AND student_id=?", (workspace, external))["id"]
                        for external in ("001", "002", "003")]
            conn.execute("UPDATE roster SET attendance='absent' WHERE assessment_id=? AND student_id=?", (aid, students[2]))
            for position, (student, related, lines) in enumerate(zip(students, (pages[:1], pages[1:]), (correct, incorrect))):
                kind = "code" if index == 3 else "text"
                copy = create_copy(conn, aid, CopyInput(student_id=student, page_ids=related, complete=True))
                region = {"id": "R1", "page_id": related[0], "box": [.09, .142, .78, .17], "question": "Q1",
                          "kind": kind, "text": "\n".join(lines), "validated": position == 0,
                          "impact": 2 if position else 0, "issue": "Vérifier le signe et la lecture de la ligne." if position else None}
                data = patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], regions=[region],
                    annotations=([{"id": "A1", "region_id": "R1", "text": "Votre démarche est étayée par cette ligne.",
                                   "visible": True}] if not position else []),
                    feedback="La réponse répond à la consigne et montre la méthode." if not position else ""),
                    author="jeu_fictif")["copy"]
                if not position:
                    data = record_decision(conn, copy["id"], DecisionInput(version=data["version"], criterion_id="Q1-C1",
                                          points="2", region_id="R1", motive="Méthode et résultat visibles dans la copie."),
                                          author="jeu_fictif")["copy"]
                    finalize(conn, copy["id"], data["version"], author="jeu_fictif")
                elif index == 0:
                    first.update({"assessment_id": aid, "copy_id": copy["id"]})
        first["workspace"] = workspace
        first["assessments"] = len(DATA)
        conn.execute("INSERT INTO settings(key,value) VALUES ('demo',?)", (dump(first),))
        return first


@router.post("/demo")
def create_demo(request: Request):
    return seed(request.app.state.store)


def preparer_demo_circuit(store):
    """Créer une évaluation distincte, avec des pièces et scans générés localement."""
    with store.transaction() as conn:
        existante = conn.execute("SELECT value FROM settings WHERE key='demo_circuit'").fetchone()
        if existante:
            return load(existante["value"])
    titre, sujet, corrige, _, formule, explication, erreur, seconde = DATA[0]
    scans = fixture_pdf(0, titre, [formule, explication], [erreur, seconde])
    with publication(store, "demo-circuit") as staged:
        pages_scan = prepare_upload("copies-fictives.pdf", scans, staged, private_workspace=True)
        documents = {kind: prepare_upload(f"{kind}-fictif.txt", texte.encode(), staged, extract_text=True)
                     for kind, texte in (("subject", sujet), ("reference", corrige))}
        with store.transaction(write=True) as conn:
            existante = conn.execute("SELECT value FROM settings WHERE key='demo_circuit'").fetchone()
            if existante:
                return load(existante["value"])
            publish(store.blobs, staged)
            workspace = one(conn, "INSERT INTO workspace(name) VALUES ('Démonstration du poste enseignant') RETURNING id")["id"]
            import_csv(conn, CsvInput(csv="student_id;nom;prenom;classe\n001;FICTIF;Camille;Groupe démo\n002;TEMOIN;Sacha;Groupe démo",
                                     year="2026-2027", workspace=workspace))
            groupe = one(conn, "SELECT id FROM school_group WHERE workspace_id=?", (workspace,))["id"]
            evaluation = create_assessment(conn, AssessmentInput(title=f"Évaluation fictive · {titre}", date="2026-11-12",
                                                                  profile=PROFILES[0], group_id=groupe))["id"]
            update_rubric(conn, evaluation, RubricInput(version=1, subject=sujet, reference=corrige, rubric=[
                {"id": "DERIVEE", "question": "Q1", "label": "Calculer la dérivée et déterminer son signe", "max": "2"},
                {"id": "VARIATIONS", "question": "Q2", "label": "Justifier les variations", "max": "2"},
            ]))
            for kind, document in documents.items():
                apply_reference_import(conn, evaluation, document, kind)
            pages = apply_import(conn, evaluation, pages_scan, "scan")["page_ids"]
            eleves = conn.execute("SELECT id FROM student WHERE workspace_id=? ORDER BY student_id", (workspace,)).fetchall()
            for eleve, selection in zip(eleves, (pages[:1], pages[1:]), strict=True):
                copie = create_copy(conn, evaluation, CopyInput(student_id=eleve["id"], page_ids=selection, complete=True))
                patch_copy(conn, copie["id"], CopyPatch(version=copie["version"],
                    masks=[{"page_id": page, "approved": True, "boxes": []} for page in selection]), author="jeu_fictif")
            consignes = {"version": 1, "instructions": ["Accepter les méthodes équivalentes si le raisonnement est justifié.",
                                                       "Indiquer la page et le passage qui justifient chaque crédit."]}
            conn.execute("INSERT INTO circuit_preparation(assessment_id,link_id,instructions) VALUES (?,?,?)",
                         (evaluation, uuid4().hex, dump(consignes)))
            resultat = {"workspace_id": workspace, "assessment_id": evaluation}
            conn.execute("INSERT INTO settings(key,value) VALUES ('demo_circuit',?)", (dump(resultat),))
            return resultat


@router.post("/demo/circuit")
def ouvrir_demo_circuit(request: Request):
    from .circuit_preparation import _lire_statut, ouvrir_preparation

    store = request.app.state.store
    demo = preparer_demo_circuit(store)
    evaluation = demo["assessment_id"]
    apercu = _lire_statut(store, evaluation, preview=True)
    if not apercu["active"]:
        apercu = ouvrir_preparation(store, evaluation, apercu["revision"], [])
    return {**demo, "url": apercu["url"]}
