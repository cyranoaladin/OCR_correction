import re

from test_app import env, evaluer  # noqa: F401
from test_edition import bilan_initial
from test_revue import evaluation_revue  # noqa: F401


def test_tableau_affiche_uniquement_la_note_verrouillee_comme_provisoire(env):
    _, client = env
    circuit = evaluer(env, points={"1.1": 4, "1.2": 5})
    tableau = client.get("/").get_data(as_text=True)
    assert 'data-note-provisoire' in tableau and '11,25' in tableau
    circuit.enregistrer_saisie("C02", {"1.1": 4}, {})
    (env[0] / "01_pages" / "C02").mkdir()
    tableau = client.get("/").get_data(as_text=True)
    ligne = re.search(r'<tr[^>]+data-copie-ligne="C02".*?</tr>', tableau, re.S)[0]
    assert 'data-note-provisoire' not in ligne and 'Note non disponible' in ligne


def test_matrice_total_triable_et_legende_unique(evaluation_revue):
    circuit, app = evaluation_revue
    circuit.enregistrer_saisie("C05", {"1.1": 2, "1.2": 4}, {})
    circuit.verrouiller("C05")
    client = app.test_client()
    table = client.get("/revue?question=1.1&tri=total&ordre=desc")
    html = table.get_data(as_text=True)
    assert table.status_code == 200
    ordre = re.findall(r'data-revue-ligne="([^"]+)"', html)
    assert ordre[:4] == ["C05", "C01", "C02", "C03"]
    assert 'aria-sort="descending"' in html and 'data-revue-total="6"' in html
    assert html.count('Saisie verrouillée') == 1
    assert client.get('/revue?tri=question-inconnue').status_code == 400
    assert client.get('/revue?ordre=binaire').status_code == 400


def test_revue_compare_six_scans_en_gardant_l_etat_et_le_tri(evaluation_revue):
    _, app = evaluation_revue
    client = app.test_client()
    selection = ['C01', 'C02', 'C03', 'C04', 'C05', 'C06']
    args = {'question': '1.1', 'copies': selection, 'etat': 'brouillon', 'tri': 'q:1.1', 'ordre': 'asc'}
    reponse = client.get('/revue', query_string=args)
    html = reponse.get_data(as_text=True)
    assert reponse.status_code == 200
    assert re.findall(r'data-revue-copie="([^"]+)"', html) == selection
    assert 'name="etat" value="brouillon"' in html
    assert all(f'copies={copie}' in html for copie in selection)
    for invalide in (selection + ['C07'], selection + ['C01']):
        assert client.get('/revue', query_string={**args, 'copies': invalide}).status_code == 400
    assert client.get('/revue', query_string={**args, 'copies': selection + ['C99']}).status_code in (400, 404)


def test_bilan_et_restitution_ont_une_feuille_imprimable_et_une_commande(env):
    circuit, client, fichier = bilan_initial(env)
    fichier.write_text('{"appreciation":"Bilan à imprimer."}')
    circuit.valider_bilan("C01")
    for vue in ('bilan', 'restitution'):
        html = client.get(f'/copie/C01/{vue}').get_data(as_text=True)
        assert '/static/impression.css' in html and 'data-imprimer' in html
        assert "Bilan à imprimer." in html
    css = client.get('/static/impression.css').get_data(as_text=True)
    assert '@media print' in css and '@page' in css


def test_matrice_ecarte_le_dernier_point_d_un_champ_a_corriger(evaluation_revue):
    circuit, app = evaluation_revue
    copie = "C04"
    client = app.test_client()
    circuit.enregistrer_saisie(copie, {"1.1": 4, "1.2": 4}, {})
    revision = circuit.revision_saisie(copie)
    circuit.enregistrer_saisie(copie, {"1.2": 4}, {}, revision_attendue=revision, a_corriger={"1.1": "0,3"})
    assert client.get(f"/copie/{copie}/confirmation-verrouillage").status_code == 409
    revue = client.get("/revue?tri=total&ordre=desc").get_data(as_text=True)
    ligne = re.search(r'<tr data-revue-ligne="C04".*?</tr>', revue, re.S)[0]
    assert 'data-revue-etat="a_corriger"' in ligne and 'À corriger' in ligne
    assert 'data-revue-total=""' in ligne

    circuit.enregistrer_saisie(copie, {"1.1": 5, "1.2": 4}, {}, revision_attendue=circuit.revision_saisie(copie))
    assert client.get(f"/copie/{copie}/confirmation-verrouillage").status_code == 200
    revue = client.get("/revue?tri=total&ordre=desc").get_data(as_text=True)
    ligne = re.search(r'<tr data-revue-ligne="C04".*?</tr>', revue, re.S)[0]
    assert 'data-revue-etat="a_corriger"' not in ligne and 'data-revue-total="9"' in ligne
