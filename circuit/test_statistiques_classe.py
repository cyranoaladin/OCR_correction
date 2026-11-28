import csv
from io import StringIO

from modele import Circuit
from test_app import env, vues  # noqa: F401
from test_modele import bilan_fictif, ia


def test_statistiques_sur_les_bilans_valides_et_csv_agrege(env, vues):
    base, client = env
    ev = Circuit(base)
    for copie in ("C02", "C03", "C04"):
        (base / "01_pages" / copie).mkdir()
    for copie, initial in (("C01", 4), ("C02", 8), ("C03", 3)):
        ev.enregistrer_saisie(copie, {"1.1": initial, "1.2": initial}, {})
        ev.verrouiller(copie)
    ia(ev, "C01", {"1.1.1": 4, "1.1.2": 1, "1.2.1": 3})
    ev.confronter("C01")
    ev.arbitrer("C01", "1.1", True, "Démarche correctement justifiée.")
    ev.renoncer_verification("C02", "Copie relue manuellement.")
    ia(ev, "C03", {"1.1.1": 4, "1.1.2": 1, "1.2.1": 3})
    ev.confronter("C03")
    ev.arbitrer("C03", "1.1", False, "Passage insuffisamment justifié.")
    for copie in ("C01", "C02", "C03"):
        bilan_fictif(ev, copie, {"appreciation": "Bilan de la copie fictive."})
    for copie in ("C01", "C02"):
        ev.valider_bilan(copie)

    page = client.get("/statistiques")
    assert page.status_code == 200
    st = vues[-1]["statistiques"]
    assert st["effectif"] == 4 and st["traitees"] == 2
    assert (st["moyenne"], st["mediane"], st["minimum"], st["maximum"]) == (15.625, 15.625, 11.25, 20)
    assert st["histogramme"][5]["effectif"] == 1 and st["histogramme"][9]["effectif"] == 1
    assert sum(barre["effectif"] for barre in st["histogramme"]) == 2
    assert st["questions"] == {"1.1": 81.25, "1.2": 75}
    assert st["ecarts"] == {"acceptees": 1, "refusees": 1, "baisses": 1}
    reponse = client.get("/statistiques.csv")
    assert reponse.status_code == 200 and "statistiques_classe.csv" in reponse.headers["Content-Disposition"]
    texte = reponse.data.decode("utf-8-sig")
    assert "Alice" not in texte and "C01" not in texte
    lignes = list(csv.reader(StringIO(texte), delimiter=";"))
    assert ["Notes", "Médiane sur 20", "15,63"] in lignes
    assert ["Réussite par question", "1.1", "81,25"] in lignes


def test_statistiques_vides_et_journal_altere_n_exposent_aucun_chiffre_non_atteste(env, vues):
    base, client = env
    assert client.get("/statistiques").status_code == 200
    assert vues[-1]["statistiques"]["moyenne"] is None
    assert vues[-1]["statistiques"]["questions"] == {"1.1": None, "1.2": None}
    ev = Circuit(base)
    ev.enregistrer_saisie("C01", {"1.1": 2, "1.2": 2}, {})
    ev.verrouiller("C01")
    ev.journal.write_bytes(b"{fichier endommage}\n")
    assert client.get("/statistiques").status_code == 200
    assert vues[-1]["journal"] and vues[-1]["statistiques"] is None
    assert client.get("/statistiques.csv").status_code == 409
