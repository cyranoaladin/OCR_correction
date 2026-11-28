"""Résultats nominatifs du poste enseignant issus du roster et des visas courants."""

import csv
from io import BytesIO, StringIO
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request, Response
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer

from .circuit_preparation import circuit_base
from .circuit_runtime import charger_circuit, charger_module
from .exports import MARGIN, MUTED, NAVY, _fonts, _text_cell
from .store import all_rows, load

router = APIRouter(prefix="/assessments/{identifier}/circuit")
COLONNES = ("NOM", "PRÉNOM", "NOTE", "ÉTAT")
PRESENCE = {
    "absent": "absent",
    "exempt": "dispensé",
    "not_submitted": "non remise",
    "not_imported": "non importée",
}


def _roster(store, identifier):
    with store.transaction() as conn:
        return all_rows(conn, """
            SELECT r.identity, r.attendance, c.code
            FROM roster r
            LEFT JOIN circuit_copy_source c
                ON c.assessment_id=r.assessment_id AND c.student_id=r.student_id
            WHERE r.assessment_id=?
            ORDER BY r.student_id""", (identifier,))


def noms_tableau(store, identifier):
    noms = {}
    for row in _roster(store, identifier):
        if row["code"] is not None:
            personne = load(row["identity"])
            noms[row["code"]] = f"{personne['prenom']} {personne['nom']}".strip()
    return noms


def _resultats(request, identifier):
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "Ouvrez le relevé depuis le poste enseignant local.")
    store = request.app.state.store
    base = circuit_base(store, identifier)
    modele = charger_module("modele")
    try:
        circuit = charger_circuit(store, identifier, base)
    except modele.Refus as erreur:
        raise HTTPException(409, str(erreur)) from None
    portail = charger_module("portail")
    lignes = []
    for row in _roster(store, identifier):
        identite = load(row["identity"])
        etat = PRESENCE.get(row["attendance"], "non validée")
        note = ""
        if row["code"] is not None and row["attendance"] == "present":
            try:
                publication = portail.bloc_portail(base, row["code"], circuit=circuit)
            except modele.Refus:
                pass
            else:
                note = f"{publication['note']:.2f}".replace(".", ",")
                etat = "validée"
        lignes.append((identite["nom"], identite["prenom"], note, etat))
    return circuit.bareme.get("titre", ""), lignes


@router.get("/resultats.csv")
def pronote(request: Request, identifier: int):
    _, lignes = _resultats(request, identifier)
    flux = StringIO(newline="")
    writer = csv.writer(flux, delimiter=";")
    writer.writerow(COLONNES)
    for nom, prenom, note, etat in lignes:
        writer.writerow((_text_cell(nom), _text_cell(prenom), note, etat))
    return Response(flux.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="saisie_pronote.csv"'})


def _releve_pdf(titre, lignes):
    _fonts()
    flux = BytesIO()
    document = SimpleDocTemplate(flux, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                                 topMargin=42, bottomMargin=42, title="Relevé des résultats")
    titre_style = ParagraphStyle("Titre", fontName="AtelierBold", fontSize=18, leading=23, textColor=NAVY)
    sous_titre = ParagraphStyle("Sous-titre", fontName="AtelierBold", fontSize=11, leading=15, textColor=NAVY)
    corps = ParagraphStyle("Cellule", fontName="AtelierSans", fontSize=9.5, leading=13, textColor=NAVY)
    nombre = ParagraphStyle("Nombre", parent=corps, alignment=TA_RIGHT)
    petit = ParagraphStyle("Légende", parent=corps, textColor=MUTED)
    entete = ParagraphStyle("Entête", parent=corps, fontName="AtelierBold", textColor=colors.white)
    entete_note = ParagraphStyle("Entête note", parent=entete, alignment=TA_RIGHT)

    contenu = [Paragraph("Relevé des résultats", titre_style)]
    if titre:
        contenu.append(Paragraph(escape(titre), sous_titre))
    contenu.extend([Spacer(1, 8), Paragraph("Notes sur 20 après validation du bilan.", petit), Spacer(1, 14)])
    cellules = [[Paragraph(label, entete_note if index == 2 else entete)
                 for index, label in enumerate(("Nom", "Prénom", "Note / 20", "État"))]]
    cellules.extend([Paragraph(escape(valeur), nombre if index == 2 else corps)
                     for index, valeur in enumerate(ligne)] for ligne in lignes)
    largeur = document.width - 12
    table = LongTable(cellules, colWidths=[largeur * fraction for fraction in (.37, .25, .14, .24)],
                      repeatRows=1, hAlign="LEFT", style=[
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f4f7")]),
        ("LINEBELOW", (0, 1), (-1, -1), .3, colors.HexColor("#d8e0e6")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ])
    document.build([*contenu, table])
    return flux.getvalue()


@router.get("/resultats")
def releve_imprimable(request: Request, identifier: int):
    titre, lignes = _resultats(request, identifier)
    return Response(_releve_pdf(titre, lignes), media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="releve_notes.pdf"'})
