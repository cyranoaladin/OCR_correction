from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import os
from threading import local

import httpx
import pytest
from PIL import Image

from atelier import providers
from atelier.jobs import RESTORED_PROVIDER_JOBS, budget, claim, recover, set_budget
from atelier.store import Store, dump, one
from atelier.worker import process
from test_assisted_workflow import assigned_copy
from test_circuit_preparation import _confirm, _evaluation, _instructions, _preview, _route
from test_receipts import browser


@pytest.fixture
def poste(tmp_path, monkeypatch):
    from atelier import circuit_verification as service
    from atelier.circuit_runtime import charger_circuit, charger_module

    store, _, _ = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        assessment = one(conn, "SELECT id FROM assessment")["id"]
        set_budget(conn, "3", api_explicit=True)
    monkeypatch.setattr(providers, "_secret_service_available", lambda: False)
    providers.configure_provider(store.config, {"api_key": "cle-fictive", "project": "proj_temoin"})
    base = tmp_path / "circuit"
    source = tmp_path / "bareme.json"
    source.write_text(json.dumps({"unite_en_points": 0.25, "questions": [
        {"id": "Q1", "max_unites": 4, "criteres": [{"id": "Q1-C1", "max_unites": 4, "attendu": "Calculer x."}]},
    ]}))
    manifest = charger_module("initialiser").initialiser_evaluation(base, source)
    references = base / "00_references"
    scan = base / "01_pages" / "C01" / "p01_vue.jpg"
    scan.parent.mkdir(parents=True, exist_ok=True)
    im = BytesIO()
    Image.new("RGB", (80, 80), (255, 255, 255)).save(im, "JPEG")
    scan.write_bytes(im.getvalue())
    (references / "dossier_circuit.json").write_text(json.dumps({
        **manifest, "source_revision": "a" * 64, "subject": "Sujet fictif : calculer x.",
        "correction": "On trouve x = 2.", "instructions": ["Vérifier les méthodes équivalentes."],
        "copies": {"C01": {"pages": {scan.name: hashlib.sha256(scan.read_bytes()).hexdigest()}}},
    }))
    monkeypatch.setattr(service, "circuit_base", lambda _, identifier, **kwargs: base)
    client = browser(store)
    client.get("/")
    circuit = charger_circuit(store, assessment, base)
    scope = f"/api/v1/assessments/{assessment}/circuit"
    return client, store, circuit, scope, scan


def terminal(answer):
    return {
        "id": "resp_fictive", "model": "gpt-6-astra", "status": "completed", "service_tier": "default",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(answer)}]}],
        "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
                  "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}},
    }


def proposition(unites=4, page=1):
    return {"criteres": [{"id": "Q1-C1", "unites": unites, "statut": "valide",
                          "preuve": "x = 2", "page_pdf": page}]}


def reserve(client, path, model="gpt-6-astra", estimate="0.50"):
    values = {"model": model, "estimate": estimate}
    quote = client.post(path + "/preview", json=values)
    assert quote.status_code == 200, quote.text
    assert quote.json()["send_blocker"] is None, quote.text
    return {**values, "preview_token": quote.json()["preview_token"]}


def traiter(store):
    with store.transaction(write=True) as conn:
        job = claim(conn)
        assert job
    process(store, job)


def qualifier(poste, monkeypatch):
    client, store, circuit, scope, _ = poste
    witness = scope + "/verification-qualification"
    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=terminal(proposition())))))
    assert client.post(witness + "/confirm", json=reserve(client, witness)).status_code == 202
    traiter(store)
    circuit.enregistrer_saisie("C01", {"Q1": 1}, {})
    circuit.verrouiller("C01")
    return scope + "/verification/C01"


def test_verification_aveugle_apres_prevol_qualification_et_verrou(poste, monkeypatch):
    client, store, circuit, scope, _ = poste
    witness = scope + "/verification-qualification"
    copy = scope + "/verification/C01"
    seen = []

    def responses(request):
        body = json.loads(request.content)
        seen.append(body)
        assert body["store"] is False
        assert body["text"]["format"]["strict"] is True
        assert "NOTE_PROF_PRIVEE" not in str(body)
        assert "reference_verification" not in str(body)
        assert "evaluation_id" not in str(body)
        assert "C01" not in body["input"][0]["content"][0]["text"]
        return httpx.Response(200, json=terminal(proposition()), headers={"x-request-id": "req_fictive"})

    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(responses)))
    assert client.post(copy + "/preview", json={"model": "gpt-6-astra", "estimate": "0.50"}).status_code == 409
    assert client.post(witness + "/confirm", json=reserve(client, witness)).status_code == 202
    traiter(store)
    assert client.get(witness).json()["qualified_models"] == ["gpt-6-astra"]
    circuit.enregistrer_saisie("C01", {"Q1": 1}, {"Q1": "NOTE_PROF_PRIVEE"})
    circuit.verrouiller("C01")
    confirmation = reserve(client, copy)
    assert len(seen) == 1
    first = client.post(copy + "/confirm", json=confirmation)
    assert first.status_code == 202, first.text
    assert client.post(copy + "/confirm", json=confirmation).json()["id"] == first.json()["id"]
    with store.transaction() as conn:
        assert budget(conn)["reserved"] == "0.5"
    traiter(store)
    assert len(seen) == 2
    state = client.get(copy).json()["job"]
    assert state["state"] == "succeeded"
    assert state["receipt"]["request_id"] == "req_fictive"
    assert circuit.etat_verification("C01")["code"] == "disponible"
    assert circuit.confrontation("C01") is None
    assert not client.get("/api/v1/jobs").json()
    assert client.get(f"/api/v1/jobs/{first.json()['id']}").status_code == 404


def test_verification_refuse_une_page_changee_entre_prevol_et_confirmation(poste, monkeypatch):
    client, store, _, _, scan = poste
    copy = qualifier(poste, monkeypatch)
    confirmation = reserve(client, copy)
    scan.write_bytes(b"page remplacee")
    rejected = client.post(copy + "/confirm", json=confirmation)
    assert rejected.status_code == 409
    assert "page" in rejected.json()["detail"]
    assert client.get(copy).json()["job"] is None
    with store.transaction() as conn:
        assert budget(conn)["reserved"] == "0"


def test_prevol_suggere_le_chiffrage_local_sans_envoyer_ni_reserver(poste, monkeypatch):
    from atelier import circuit_verification

    client, store, _, _, _ = poste
    path = qualifier(poste, monkeypatch)
    monkeypatch.setattr(providers, "_http_client", lambda: pytest.fail("Toute émission doit être confirmée."))
    preview = client.post(path + "/preview", json={"model": "gpt-6-astra", "fallback_estimate": "0.50"})
    assert preview.status_code == 200, preview.text
    prepared = preview.json()
    assert prepared["estimate"] == prepared["cost_estimate"] and prepared["estimate"] != "0.50"
    assert prepared["maximum_sends"] == 1 and not prepared["send_blocker"]

    monkeypatch.setattr(circuit_verification, "api_quote", lambda *args: {"cost_usd": None})
    assert client.post(path + "/preview", json={"model": "gpt-6-astra"}).status_code == 422
    fallback = client.post(path + "/preview", json={"model": "gpt-6-astra", "fallback_estimate": ".50"})
    assert fallback.status_code == 200, fallback.text
    assert fallback.json()["estimate"] == "0.50" and fallback.json()["cost_estimate"] is None

    assert client.get(path).json()["job"] is None
    with store.transaction() as conn:
        assert budget(conn)["reserved"] == "0"


def test_file_de_verifications_ne_retourne_que_les_codes_des_copies_pretes(poste, monkeypatch):
    client, store, circuit, scope, _ = poste
    route = scope + "/verification-queue"
    assert client.get(route).json()["codes"] == []
    path = qualifier(poste, monkeypatch)
    view = client.get(route).json()
    assert view == {"evaluation_id": circuit.identite["evaluation_id"], "codes": ["C01"]}
    assert client.post(path + "/confirm", json=reserve(client, path)).status_code == 202
    assert client.get(route).json()["codes"] == []
    traiter(store)
    assert client.get(route).json()["codes"] == []


def test_preparer_verification_explique_un_journal_altere(poste, monkeypatch):
    client, _, circuit, _, _ = poste
    route = qualifier(poste, monkeypatch)
    payload = {"model": "gpt-6-astra", "estimate": "0.50"}
    assert client.post(route + "/preview", json=payload).status_code == 200
    circuit.journal.write_bytes(b"{journal invalide}\n")
    reponse = client.post(route + "/preview", json=payload)
    assert reponse.status_code == 409
    message = reponse.json()["detail"].lower()
    assert "journal" in message and "altéré" in message and "verrouillez" not in message


@pytest.mark.parametrize("interruption", [False, True])
def test_ecarter_une_reponse_alteree_archive_les_octets_et_permet_une_nouvelle_verification(poste, monkeypatch, interruption):
    client, store, circuit, scope, _ = poste
    route = qualifier(poste, monkeypatch)
    assert client.post(route + "/confirm", json=reserve(client, route)).status_code == 202
    traiter(store)
    assert client.get(route).json()["job"]["state"] == "succeeded"
    confrontation = circuit.confronter("C01")
    fichier = circuit._fichier_ia("C01")
    alteree = json.loads(fichier.read_bytes())
    alteree["criteres"][0]["preuve"] = "Preuve modifiée dans le fichier fictif"
    contenu = json.dumps(alteree).encode()
    fichier.write_bytes(contenu)

    if interruption:
        modele = __import__("modele")
        lien = modele.os.link

        def interrompre_archive_reponse(source, destination):
            if source == fichier:
                raise OSError("Écriture de l’archive interrompue")
            return lien(source, destination)

        with monkeypatch.context() as panne:
            panne.setattr(modele.os, "link", interrompre_archive_reponse)
            with pytest.raises(OSError, match="archive interrompue"):
                circuit.annuler_confrontation("C01", "Réexaminer cette vérification.")
        assert fichier.read_bytes() == contenu
    else:
        circuit.annuler_confrontation("C01", "Réexaminer cette vérification.")
    assert circuit.confrontation("C01") is None
    file = scope + "/verification-queue"
    archive = fichier.with_name("decisions_finales.annulee-1.json.bak")
    with monkeypatch.context() as controle:
        controle.setattr(providers, "_http_client", lambda: pytest.fail("Aucun envoi avant confirmation."))
        assert client.get(file).json()["codes"] == ["C01"]
        if interruption:
            assert fichier.read_bytes() == contenu and not archive.exists()
        relance = client.post(route + "/preview", json={"model": "gpt-6-astra", "estimate": "0.50"})
        assert relance.status_code == 200 and relance.json()["send_blocker"] is None
        assert client.get(route).json()["job"]["state"] == "succeeded"
    assert not fichier.exists()
    assert archive.read_bytes() == contenu
    fichier.write_bytes(b'{"copie": "C01", "version": "nouvelle reponse"}')
    assert client.get(file).json()["codes"] == []
    assert fichier.exists()
    fichier.unlink()
    _, annulation = circuit._evenements("C01", "verification_ia", "annulation_confrontation")
    assert annulation["donnees"]["confrontation"]["empreinte_correction_ia"] == confrontation["empreinte_correction_ia"]
    assert annulation["donnees"]["correction_ecartee"] == hashlib.sha256(contenu).hexdigest()
    assert client.post(route + "/confirm", json=reserve(client, route)).status_code == 202
    traiter(store)
    assert client.get(route).json()["job"]["state"] == "succeeded"
    assert circuit.confronter("C01")["empreinte_correction_ia"] != confrontation["empreinte_correction_ia"]


def test_ecarter_diagnostique_une_reponse_illisible_sans_modifier_le_journal(poste, monkeypatch):
    import re

    from atelier.circuit_runtime import charger_module

    client, store, circuit, _, _ = poste
    route = qualifier(poste, monkeypatch)
    assert client.post(route + "/confirm", json=reserve(client, route)).status_code == 202
    traiter(store)
    circuit.confronter("C01")
    app = charger_module("app").creer_app(circuit.base, circuit=circuit)
    professeur = app.test_client()
    arbitrage = professeur.get("/copie/C01/arbitrage")
    champs = {nom: re.search(fr'name="{nom}" value="([^"]+)"', arbitrage.text)[1]
              for nom in ("csrf", "revision_confrontation")}
    fichier = circuit._fichier_ia("C01")
    avant = circuit.journal.read_bytes()
    lire = type(fichier).read_bytes

    def refuser_lecture(chemin):
        if chemin == fichier:
            raise PermissionError("Fichier fictif illisible")
        return lire(chemin)

    monkeypatch.setattr(type(fichier), "read_bytes", refuser_lecture)
    reponse = professeur.post("/copie/C01/annuler-confrontation", data={**champs, "motif": "Réexaminer cette vérification."})
    assert reponse.status_code == 409 and "illisible" in reponse.text
    assert circuit.journal.read_bytes() == avant


def test_renoncement_annule_un_envoi_encore_en_file_et_bloque_un_nouveau_prevol(poste, monkeypatch):
    client, store, circuit, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    assert client.post(copy + "/confirm", json=reserve(client, copy)).status_code == 202
    circuit.renoncer_verification("C01", "Le scan est trop peu lisible.")
    appels = []

    def fournisseur(request):
        appels.append(request)
        return httpx.Response(200, json=terminal(proposition()))

    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(fournisseur)))
    traiter(store)
    assert appels == []
    rejet = client.post(copy + "/preview", json={"model": "gpt-6-astra", "estimate": "0.50"})
    assert rejet.status_code == 409 and "sans vérification IA" in rejet.json()["detail"]
    assert circuit.note_finale("C01")["points"] == {"Q1": 1}


@pytest.mark.parametrize("answer,error", [(proposition(page=9), "page"), (proposition(unites=True), "invalid_response")])
def test_verification_rejette_sortie_hors_contrat(poste, monkeypatch, answer, error):
    client, store, circuit, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=terminal(answer)))))
    assert client.post(copy + "/confirm", json=reserve(client, copy)).status_code == 202
    traiter(store)
    state = client.get(copy).json()["job"]
    assert state["state"] == "failed"
    assert error in state["error"]
    assert circuit.etat_verification("C01")["code"] == "attente"


def test_verification_issue_inconnue_ne_renvoie_jamais_sur_le_meme_prevol(poste, monkeypatch):
    client, store, circuit, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    attempts = []

    def cut(request):
        attempts.append(request)
        raise httpx.ReadTimeout("coupure fictive après départ")

    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(cut)))
    confirmation = reserve(client, copy)
    accepted = client.post(copy + "/confirm", json=confirmation)
    assert accepted.status_code == 202
    traiter(store)
    assert client.post(copy + "/confirm", json=confirmation).json()["id"] == accepted.json()["id"]
    state = client.get(copy).json()["job"]
    assert state["state"] == "outcome_unknown" and state["receipt"]["consumption_unknown"]
    assert len(attempts) == 1 and circuit.etat_verification("C01")["code"] == "attente"
    with store.transaction(write=True) as conn:
        assert claim(conn) is None
        assert budget(conn)["unknown"] == "0.5"


def test_depot_rejouable_apres_defaillance_disque_sans_deuxieme_appel(poste, monkeypatch):
    from atelier import circuit_verification as service

    client, store, circuit, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    accepted = client.post(copy + "/confirm", json=reserve(client, copy))
    install = os.link

    def disk_failure(*args):
        raise OSError("panne de disque fictive")

    monkeypatch.setattr(os, "link", disk_failure)
    traiter(store)
    monkeypatch.setattr(os, "link", install)
    assert client.get(copy).json()["job"]["deposit_pending"] is True
    monkeypatch.setattr(providers, "_http_client", lambda: pytest.fail("nouvel appel fournisseur interdit"))
    for _ in range(2):
        deposited = client.post(copy + "/deposit", json={"job_id": accepted.json()["id"]})
        assert deposited.status_code == 200
        assert deposited.json()["state"] == "succeeded"
    assert circuit.etat_verification("C01")["code"] == "disponible"
    assert len(circuit._evenements("C01", "depot_verification_ia")) == 1


@pytest.mark.parametrize("interruption_brutale", [False, True])
@pytest.mark.parametrize("modification", [None, "contenu", "octets", "sans signature"])
def test_reprise_entre_fichier_et_journal_exige_les_octets_recus(
        poste, monkeypatch, interruption_brutale, modification):
    class ArretWorker(BaseException):
        pass

    client, store, circuit, _, _ = poste
    route = qualifier(poste, monkeypatch)
    accepte = client.post(route + "/confirm", json=reserve(client, route))
    assert accepte.status_code == 202
    job_id = accepte.json()["id"]
    reception = circuit.chemin_reception_ia(circuit.base, job_id)
    inscrire = type(circuit)._inscrire

    def couper(instance, evenement, copie, donnees, *args, **kwargs):
        if evenement == "reception_verification_ia":
            assert reception.is_file()
            if interruption_brutale:
                raise ArretWorker()
            raise OSError("Coupure fictive avant inscription au journal")
        return inscrire(instance, evenement, copie, donnees, *args, **kwargs)

    with monkeypatch.context() as panne:
        panne.setattr(type(circuit), "_inscrire", couper)
        if interruption_brutale:
            with pytest.raises(ArretWorker):
                traiter(store)
        else:
            traiter(store)
    if interruption_brutale:
        with store.transaction(write=True) as conn:
            recover(conn, all_running=True)
    assert not circuit._evenements("C01", "reception_verification_ia", "depot_verification_ia")
    assert client.get(route).json()["job"]["deposit_pending"] is True
    avant = reception.read_bytes()
    candidat = json.loads(avant)
    if modification == "contenu":
        candidat["response"]["result"]["criteres"][0]["preuve"] = "preuve substituée"
    elif modification == "sans signature":
        del candidat["hmac_v1"]
    if modification == "octets":
        reception.write_bytes(avant + b"\n")
    elif modification:
        reception.write_bytes(json.dumps(candidat, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
    else:
        assert circuit.lire_reception_ia("C01", job_id, candidat["scope"], limite=10000) == candidat["response"]
        assert circuit._evenements("C01", "reception_verification_ia") == []

    monkeypatch.setattr(providers, "_http_client", lambda: pytest.fail("nouvel appel fournisseur interdit"))
    for _ in range(2):
        depose = client.post(route + "/deposit", json={"job_id": job_id})
        if modification:
            assert depose.status_code == 409
            assert "empreinte" in depose.json()["detail"]
        else:
            assert depose.status_code == 200, depose.text
            assert depose.json()["state"] == "succeeded"
    evenements = circuit._evenements("C01", "reception_verification_ia", "depot_verification_ia")
    if modification:
        assert evenements == []
        assert circuit.etat_verification("C01")["code"] == "attente"
    else:
        assert [e["evenement"] for e in evenements] == ["reception_verification_ia", "depot_verification_ia"]
        assert reception.read_bytes() == avant
        assert circuit.etat_verification("C01")["code"] == "disponible"
        with store.transaction() as conn:
            assert budget(conn)["used"] == "0.004"
            assert budget(conn)["unknown"] == "0"


def test_reception_historique_attestee_reste_lisible(poste):
    _, _, circuit, _, _ = poste
    path = circuit.chemin_reception_ia(circuit.base, 7)
    path.parent.mkdir(parents=True, exist_ok=True)
    reponse = {"result": proposition()}
    ancien = {"job_id": 7, "scope": "portee-fictive", "response": reponse}
    brut = json.dumps(ancien, sort_keys=True, separators=(",", ":")).encode()
    path.write_bytes(brut)
    with circuit._verrou():
        circuit._inscrire("reception_verification_ia", "C01",
                          {"job_id": 7, "empreinte_reponse": hashlib.sha256(brut).hexdigest()}, conserver=True)
    assert circuit.lire_reception_ia("C01", 7, "portee-fictive", limite=10000) == reponse


def test_projection_et_refus_de_credit_hors_liste():
    from atelier.circuit_verification import rules, validate_result
    from fastapi import HTTPException

    questions = rules({"questions": [{"id": "Q1", "max_unites": 4, "criteres": [
        {"id": "Q1-C1", "max_unites": 4, "attendu": "x = 2", "valeurs_unites": [0, 2, 4]}
    ]}]})
    assert questions[0]["criteres"][0]["valeurs_unites"] == [0, 2, 4]
    result = {"criteres": [{"id": "Q1-C1", "unites": 3, "statut": "partiel", "preuve": "x = 2", "page_pdf": 1}]}
    with pytest.raises(HTTPException, match="unités"):
        validate_result(result, {"payload": {"questions": questions, "page_numbers": [1]}})


@pytest.mark.parametrize("change", ["budget", "project"])
def test_prevol_refuse_apres_changement_de_projet_ou_de_budget(poste, monkeypatch, change):
    client, store, _, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    confirmation = reserve(client, copy)
    if change == "budget":
        with store.transaction(write=True) as conn:
            set_budget(conn, "2", api_explicit=True)
    else:
        providers.configure_provider(store.config, {"project": "proj_autre"})
    rejected = client.post(copy + "/confirm", json=confirmation)
    assert rejected.status_code == 409
    assert "nouvel aperçu" in rejected.json()["detail"]
    assert client.get(copy).json()["job"] is None


def test_reprise_refuse_une_reponse_locale_retouchee(poste, monkeypatch):
    from atelier import circuit_verification as service

    client, store, circuit, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    accepted = client.post(copy + "/confirm", json=reserve(client, copy))
    install = os.link

    def unavailable(*args):
        raise OSError("panne de disque fictive")

    with monkeypatch.context() as fail:
        fail.setattr(os, "link", unavailable)
        traiter(store)
    assert os.link is install
    job_id = accepted.json()["id"]
    path = service.staged_path(circuit.base, job_id)
    candidate = json.loads(path.read_bytes())
    candidate["response"]["result"]["criteres"][0]["preuve"] = "preuve retouchée mais syntaxiquement valide"
    path.write_text(json.dumps(candidate))
    deposited = client.post(copy + "/deposit", json={"job_id": job_id})
    assert deposited.status_code == 409
    assert "empreinte" in deposited.json()["detail"]
    assert circuit.etat_verification("C01")["code"] == "attente"


def test_critere_indetermine_demande_revue_sans_depot(poste, monkeypatch):
    client, store, circuit, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    answer = {"criteres": [{"id": "Q1-C1", "unites": None, "statut": "a_verifier", "preuve": None, "page_pdf": None}]}
    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=terminal(answer)))))
    assert client.post(copy + "/confirm", json=reserve(client, copy, estimate=".50")).status_code == 202
    traiter(store)
    data = client.get(copy).json()["job"]
    assert data["state"] == "failed"
    assert "Critères indéterminés (1) · Q1-C1." in data["error"]
    assert circuit.etat_verification("C01")["code"] == "attente"
    assert circuit.confrontation("C01") is None


def test_deux_prevols_concurrents_ne_reservent_qu_une_fois(poste, monkeypatch):
    client, store, _, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    confirmations = [reserve(client, copy), reserve(client, copy)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda values: client.post(copy + "/confirm", json=values), confirmations))
    assert sorted(response.status_code for response in results) == [202, 409]
    with store.transaction() as conn:
        assert budget(conn)["reserved"] == "0.5"


def test_resolution_sous_sql_conserve_l_ordre_espace_puis_transaction(poste, monkeypatch):
    from atelier import circuit_verification as service
    from atelier.circuit_runtime import verrou_espace

    client, store, _, _, _ = poste
    path = qualifier(poste, monkeypatch)
    accepted = client.post(path + "/confirm", json=reserve(client, path))
    assert accepted.status_code == 202
    etat = local()
    transaction = Store.transaction
    resolution = service.circuit_base
    observed = []

    @contextmanager
    def espace(s, **kwargs):
        assert not getattr(etat, "transactions", 0), "Verrou de l’espace demandé après l’ouverture de SQLite"
        with verrou_espace(s, **kwargs):
            etat.espace = True
            try:
                yield
            finally:
                etat.espace = False

    @contextmanager
    def tracer_sql(s, *args, **kwargs):
        with transaction(s, *args, **kwargs) as conn:
            etat.transactions = getattr(etat, "transactions", 0) + 1
            try:
                yield conn
            finally:
                etat.transactions -= 1

    def verifier_resolution(s, identifier, **kwargs):
        if getattr(etat, "transactions", 0):
            assert getattr(etat, "espace", False), "Résolution sous SQLite sans verrou de l’espace préalable"
            assert kwargs.get("conn") is not None, "Résolution sous SQLite sans réutiliser sa transaction"
            observed.append("dans la transaction de l’espace")
        return resolution(s, identifier)

    def inference(request):
        assert not getattr(etat, "espace", False), "Le fournisseur ne doit pas retenir le verrou de l’espace"
        return httpx.Response(200, json=terminal(proposition()))

    monkeypatch.setattr(Store, "transaction", tracer_sql)
    monkeypatch.setattr(service, "verrou_espace", espace)
    monkeypatch.setattr(service, "circuit_base", verifier_resolution)
    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(inference)))
    traiter(store)
    assert client.get(path).json()["job"]["state"] == "succeeded"
    assert len(observed) >= 4


def test_le_worker_refuse_un_perimetre_change_sans_envoi_ni_reservation(poste, monkeypatch):
    client, store, _, _, scan = poste
    path = qualifier(poste, monkeypatch)
    accepted = client.post(path + "/confirm", json=reserve(client, path))
    assert accepted.status_code == 202
    scan.write_bytes(b"scan remplace apres confirmation")
    monkeypatch.setattr(providers, "_http_client", lambda: pytest.fail("Le périmètre périmé ne doit pas partir."))

    traiter(store)
    assert client.get(path).json()["job"]["state"] == "failed"
    with store.transaction() as conn:
        assert budget(conn)["reserved"] == "0"
        assert budget(conn)["used"] == "0.002"
        assert conn.execute("SELECT COUNT(*) FROM audit WHERE kind='api_send' AND entity=?",
                            (accepted.json()["id"],)).fetchone()[0] == 0


def test_coffre_indisponible_au_depot_conserve_le_recu_sans_appliquer(poste, monkeypatch):
    client, store, circuit, _, _ = poste
    path = qualifier(poste, monkeypatch)
    assert client.post(path + "/confirm", json=reserve(client, path)).status_code == 202
    coffre = circuit.ancrage.fichier

    def retour(request):
        coffre.chmod(0o644)
        return httpx.Response(200, json=terminal(proposition()), headers={"x-request-id": "req_coffre"})

    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(retour)))
    try:
        traiter(store)
    finally:
        coffre.chmod(0o600)
    job = client.get(path).json()["job"]
    assert job["state"] == "failed" and "coffre" in job["error"]
    assert job["receipt"]["request_id"] == "req_coffre"
    assert job["calculated_cost_usd"] == "0.002"
    assert circuit.etat_verification("C01")["code"] == "attente"


def test_arret_apres_reponse_reconcilie_budget_et_depot_local(poste, monkeypatch):
    from atelier import circuit_verification as service

    class StopWorker(BaseException):
        pass

    client, store, circuit, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    accepted = client.post(copy + "/confirm", json=reserve(client, copy))
    install = os.link

    def interrupted(source, destination):
        install(source, destination)
        raise StopWorker

    with monkeypatch.context() as stopped:
        stopped.setattr(os, "link", interrupted)
        with pytest.raises(StopWorker):
            traiter(store)
    with store.transaction(write=True) as conn:
        recover(conn, all_running=True)
        assert budget(conn)["unknown"] == "0.5"
    job = client.get(copy).json()["job"]
    assert job["state"] == "outcome_unknown" and job["deposit_pending"]
    monkeypatch.setattr(providers, "_http_client", lambda: pytest.fail("nouvel appel fournisseur interdit"))
    result = client.post(copy + "/deposit", json={"job_id": accepted.json()["id"]})
    assert result.status_code == 200, result.text
    assert result.json()["calculated_cost_usd"] == "0.002"
    assert result.json()["receipt"]["consumption"]["total_tokens"] == 120
    with store.transaction() as conn:
        assert budget(conn)["unknown"] == "0"
        assert budget(conn)["used"] == "0.004"
    assert len(circuit._evenements("C01", "depot_verification_ia")) == 1


def test_deux_evaluations_atelier_ont_un_prevol_et_un_depot_isoles(tmp_path, monkeypatch):
    from atelier.circuit_preparation import circuit_base
    from atelier.circuit_runtime import charger_circuit

    store = Store(tmp_path)
    store.init()
    first, _, _ = _evaluation(store, criterion={"rules": "Accepter une justification équivalente."})
    second, _, _ = _evaluation(store, "Autre calcul")
    with store.transaction(write=True) as conn:
        set_budget(conn, "3", api_explicit=True)
    monkeypatch.setattr(providers, "_secret_service_available", lambda: False)
    providers.configure_provider(store.config, {"api_key": "cle-fictive", "project": "proj_temoin"})
    client = browser(store)
    client.get("/")
    circuits, paths = [], []
    for identifier in (first, second):
        assert _instructions(client, identifier).status_code == 200
        prepared = _confirm(client, identifier, _preview(client, identifier)["revision"])
        assert prepared.status_code == 200, prepared.text
        base = circuit_base(store, identifier)
        code, = json.loads((base / "00_references" / "dossier_circuit.json").read_bytes())["copies"]
        circuit = charger_circuit(store, identifier, base)
        circuit.enregistrer_saisie(code, {"Q1": 1}, {})
        circuit.verrouiller(code)
        circuits.append((circuit, code))
        paths.append(_route(identifier) + "/verification/" + code)
    assert circuits[0][1] == circuits[1][1]

    def synthetic(request):
        payload = json.loads(json.loads(request.content)["input"][0]["content"][0]["text"])
        assert "PERSONNEFICTIVE" not in str(payload)
        criterion = payload["questions"][0]["criteres"][0]
        if criterion["id"] == "C1":
            assert criterion["consignes"] == "Accepter une justification équivalente."
        answer = proposition(criterion["max_unites"])
        answer["criteres"][0]["id"] = criterion["id"]
        return httpx.Response(200, json=terminal(answer))

    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(synthetic)))
    witness = _route(first) + "/verification-qualification"
    assert client.post(witness + "/confirm", json=reserve(client, witness)).status_code == 202
    traiter(store)
    quoted = reserve(client, paths[0])
    assert client.post(paths[1] + "/confirm", json=quoted).status_code == 409
    assert client.post(paths[0] + "/confirm", json=quoted).status_code == 202
    traiter(store)
    assert [circuit.etat_verification(code)["code"] for circuit, code in circuits] == ["disponible", "attente"]


def test_reservation_restauree_peut_etre_annulee_avant_un_nouveau_prevol(poste, monkeypatch):
    client, store, _, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    accepted = client.post(copy + "/confirm", json=reserve(client, copy))
    job_id = accepted.json()["id"]
    with store.transaction(write=True) as conn:
        fingerprint = one(conn, "SELECT fingerprint FROM job WHERE id=?", (job_id,))["fingerprint"]
        conn.execute("INSERT INTO settings VALUES (?,?)", (RESTORED_PROVIDER_JOBS, dump({str(job_id): fingerprint})))
        assert claim(conn) is None
        assert budget(conn)["reserved"] == "0.5"
    assert client.get(copy).json()["job"]["restored_provider_hold"]
    cancelled = client.post(copy + "/cancel", json={"job_id": job_id})
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"
    with store.transaction() as conn:
        assert budget(conn)["reserved"] == "0"
    assert client.post(copy + "/confirm", json=reserve(client, copy)).status_code == 202


@pytest.mark.parametrize("attested", [True, False], ids=["terminal", "identifier-only"])
def test_late_circuit_response_distinguishes_terminal_status_from_an_identifier(poste, monkeypatch, attested):
    client, store, circuit, _, _ = poste
    copy = qualifier(poste, monkeypatch)
    calls = []
    def interrupted(request):
        calls.append(request)
        with store.transaction(write=True) as conn:
            recover(conn, all_running=True)
        remote = terminal(proposition()) if attested else {"id": "resp_fictive", "status": "in_progress"}
        return httpx.Response(200, json=remote)
    monkeypatch.setattr(providers, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(interrupted)))
    assert client.post(copy + "/confirm", json=reserve(client, copy)).status_code == 202
    traiter(store)
    job = client.get(copy).json()["job"]
    assert job["state"] == "outcome_unknown" and job["receipt"]["response_id"]
    assert job["late_response"] is attested
    assert not job["deposit_pending"] and circuit.etat_verification("C01")["code"] == "attente"
    assert len(calls) == 1
