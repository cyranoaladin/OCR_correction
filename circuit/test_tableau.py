"""Recherche et orientation dans une évaluation fictive longue."""

import json
from urllib.parse import parse_qs, urlsplit

from modele import Circuit
from test_app import env, jeton, vues  # noqa: F401 - fixtures partagées


def ajouter_copies(base, personnes):
    for copie in personnes:
        (base / "01_pages" / copie).mkdir()
    fichier = base / "prive" / "correspondance.json"
    correspondance = json.loads(fichier.read_text(encoding="utf-8"))
    correspondance["copies"].update({copie: {"nom": nom} for copie, nom in personnes.items()})
    fichier.write_text(json.dumps(correspondance, ensure_ascii=False), encoding="utf-8")


def rechercher(client, chemin, terme, *, etat="toutes", effacer=False):
    adresse = f"{chemin}?etat={etat}"
    champs = {"csrf": jeton(client, adresse), "q": terme}
    if effacer:
        champs["effacer"] = "1"
    reponse = client.post(adresse, data=champs)
    assert reponse.status_code == 303
    cible = urlsplit(reponse.location)
    assert parse_qs(cible.query) == {"etat": [etat]}
    assert cible.fragment == "file-copies"
    return client.get(reponse.location)


def test_recherche_par_code_ou_nom_sans_accents(env, vues):
    base, client = env
    ajouter_copies(base, {"N-14": "DŒUVER Éléonore", "Q03": "DUPONT François"})

    page = rechercher(client, "/", "  ELEonore doe  ")
    assert page.status_code == 200
    vue = vues[-1]
    assert vue["requete"] == "ELEonore doe"
    assert [ligne["copie"] for ligne in vue["lignes"]] == ["N-14"]
    assert vue["total"] == 3 and vue["nombre_correspondances"] == 1
    assert 'data-copie-ligne="N-14"' in page.get_data(as_text=True)

    assert rechercher(client, "/copies", "q03").status_code == 200
    assert [ligne["copie"] for ligne in vues[-1]["lignes"]] == ["Q03"]


def test_recherche_garde_la_file_et_les_compteurs_corrects(env, vues):
    base, client = env
    ajouter_copies(base, {f"C{n:02d}": "MARTIN Éloïse" if n in (11, 12) else "Nom fictif"
                          for n in range(2, 31)})
    Circuit(base).enregistrer_saisie("C12", {"1.1": 4}, {})

    page = rechercher(client, "/copies", "eloise martin", etat="brouillon")
    assert page.status_code == 200
    vue = vues[-1]
    assert vue["total"] == 30 and vue["nombre_correspondances"] == 2
    assert [(l["copie"], l["action_url"]) for l in vue["lignes"]] == [("C12", "/copie/C12?etat=brouillon")]
    assert "C01" in vue["codes_reprise"]  # la reprise inclut les copies hors recherche
    options = {option["code"]: option for option in vue["filtres"]}
    assert options[""]["compte"] == 2 and options["a_noter"]["compte"] == 1
    assert options["brouillon"]["compte"] == 1 and options["arbitrage"]["compte"] == 0
    assert sum(etape["compte"] for etape in vue["etapes"]) == 2
    assert parse_qs(urlsplit(options["a_noter"]["url"]).query) == {"etat": ["a_noter"]}
    assert 'action="/copies?etat=brouillon#file-copies"' in page.get_data(as_text=True)


def test_recherche_sans_resultat_offre_un_effacement_du_champ(env, vues):
    _, client = env
    page = rechercher(client, "/", "<inconnue>", etat="a_noter")
    assert page.status_code == 200
    vue = vues[-1]
    assert vue["total"] == 1 and vue["nombre_correspondances"] == 0 and vue["lignes"] == []
    html = page.get_data(as_text=True)
    assert "Aucune copie trouvée" in html and "Effacer la recherche" in html
    assert "&lt;inconnue&gt;" in html and "<inconnue>" not in html
    assert 'form="recherche-copies"' in html
    assert 'data-copie-ligne="C01"' in rechercher(client, "/", "<inconnue>", etat="a_noter", effacer=True).text


def test_tableau_avec_une_etape_vide_garde_les_options_et_le_resultat(env):
    _, client = env
    page = rechercher(client, "/", "alice", etat="bilan_valide")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Aucun résultat dans cet état" in html
    assert "Chercher dans tous les états" in html
    assert 'name="q" value="alice"' in html
    assert 'data-code-file="a_noter"' in html and 'data-code-file="bilan_valide"' in html


def test_tableau_fournit_les_controles_semantiques_et_son_style_local(env):
    _, client = env
    page = client.get("/")
    html = page.get_data(as_text=True)
    assert 'data-recherche-copies' in html and 'data-tableau-copies' in html
    assert 'scope="row"' in html and 'scope="col"' in html
    assert client.get("/static/tableau.css").status_code == 200


def test_tableau_relie_la_recherche_aux_resultats_et_preserve_le_sigle_ia(env):
    _, client = env
    html = rechercher(client, "/copies", "C01").get_data(as_text=True)
    assert 'action="/copies?etat=toutes#file-copies"' in html
    assert 'id="file-copies" tabindex="-1"' in html
    assert 'href="#filtres-copies">Modifier les filtres' in html
    assert '>Vérification IA disponible<' in html


def test_la_recherche_ignore_le_nom_dans_url_et_exige_une_session_csrf(env, vues):
    _, client = env
    page = client.get("/copies?etat=a_noter&q=NomConfidentiel", follow_redirects=True)
    assert page.status_code == 200 and b"NomConfidentiel" not in page.data
    assert [ligne["copie"] for ligne in vues[-1]["lignes"]] == ["C01"]
    assert client.post("/copies?etat=a_noter", data={"q": "alice"}).status_code == 400


def test_la_file_distingue_un_fichier_illisible_d_une_notation_alteree(env, vues):
    base, client = env
    assert 'data-code-file="alteree"' not in client.get("/copies").text
    circuit = Circuit(base)
    circuit.enregistrer_saisie("C01", {"1.1": 1, "1.2": 2}, {})
    saisie = circuit._fichier("saisie", "C01")
    initiale = saisie.read_bytes()
    saisie.write_bytes(b"{ fichier fictif illisible ")
    assert client.get("/copies").status_code == 200
    assert vues[-1]["lignes"][0]["code"] == "illisible"
    saisie.write_bytes(initiale)
    circuit.verrouiller("C01")
    changee = json.loads(initiale)
    changee["points"]["1.1"] = 3
    saisie.write_text(json.dumps(changee))
    reponse = client.get("/copies")
    assert reponse.status_code == 200 and "Copie altérée" in reponse.text
    assert vues[-1]["lignes"][0]["code"] == "alteree"
