"""Parcours du poste de notation et de confrontation."""

from test_app import env, evaluer, saisir  # noqa: F401 - fixture partagée


def test_le_poste_marque_la_phase_active_apres_le_verrouillage(env):
    _, client = env

    html = client.get("/copie/C01").get_data(as_text=True)
    assert "data-etapes-copie" in html
    assert 'data-etape="notation" aria-current="step"' in html

    saisir(client)
    html = client.get("/copie/C01").get_data(as_text=True)
    assert 'data-etape="verification" aria-current="step"' in html
    assert html.index("Vérification IA</h2>") < html.index("Notation du professeur</h2>")


def test_les_hausses_a_decider_precedent_la_comparaison_repliee(env):
    _, client = env
    circuit = evaluer(env, confronter=True)
    html = client.get("/copie/C01/arbitrage").get_data(as_text=True)

    assert 'data-etape="arbitrage" aria-current="step"' in html
    assert html.index("data-arbitrages-en-attente") < html.index('data-arbitrage-question="1.1"')
    assert html.index('data-arbitrage-question="1.1"') < html.index("data-arbitrages-secondaires")
    assert html.index("data-arbitrages-secondaires") < html.index('data-arbitrage-question="1.2"')
    # Les contrôles de décision et la baisse restent visibles dans les sections appropriées.
    assert 'action="/copie/C01/arbitrage/1.1"' in html
    assert 'action="/copie/C01/arbitrage/1.2"' not in html
    assert 'data-arbitrages-secondaires open' not in html

    circuit.arbitrer("C01", "1.1", True, "Justification relue.")
    html = client.get("/copie/C01/arbitrage").get_data(as_text=True)
    assert "data-arbitrages-en-attente" not in html
    assert html.index('href="/copie/C01/bilan"') < html.index("data-arbitrages-secondaires")
    assert "Justification relue." in html

    html = client.get("/copie/C01").get_data(as_text=True)
    assert 'data-etape="bilan" aria-current="step"' in html
    assert 'href="/copie/C01/bilan"' in html
