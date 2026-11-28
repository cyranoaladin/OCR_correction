from test_core import new_client


def test_mapped_lists_reuse_reliable_identity_across_groups_and_block_ambiguity(tmp_path):
    with new_client(tmp_path) as client:
        route = "/api/v1/students"
        input = {"year": "2026-2027", "role": "roster", "default_group": "Première NSI",
                 "csv": "Identifiant,Nom de famille,Prénom,Option\n0007,Garçon,Noé,Blanc",
                 "column_map": {"student_id": 0, "nom": 1, "prenom": 2},
                 "trusted_ids": True}
        assert client.post(route + "/import", json=input).status_code == 200
        assert client.post(route + "/import", json={**input, "default_group": "Première mathématiques"}).status_code == 200
        state = client.get("/api/v1/state").json()
        student = state["students"][0]
        assert student["student_id"] == "0007"
        assert len(state["students"]) == 1 and len(student["groups"].split(",")) == 2
        homonym = {**input, "csv": input["csv"].replace("0007", "0013")}
        assert client.post(route + "/import", json=homonym).status_code == 200
        uncertain = {**input, "trusted_ids": False}
        preview = client.post(route + "/preview", json=uncertain).json()
        assert preview["rows"][0]["action"] == "à confirmer"
        assert len(preview["rows"][0]["candidates"]) == 2
        assert client.post(route + "/import", json=uncertain).status_code == 422
        chosen = {**uncertain, "identities": {"2": student["id"]}}
        assert client.post(route + "/import", json=chosen).status_code == 200
        other = client.post("/api/v1/workspaces", json={"name": "Autres données fictives"}).json()["id"]
        assert client.post(route + "/import", json={**chosen, "workspace": other}).status_code == 422


def test_mapping_csv_cannot_create_students(tmp_path):
    with new_client(tmp_path) as client:
        route = "/api/v1/students"
        data = {"role": "mapping", "csv": "nom;prenom;classe\nValeur;Fictive;Indice", "year": "2026-2027"}
        preview = client.post(route + "/preview", json=data)
        assert preview.status_code == 200 and preview.json()["detected_rows"] == 1
        assert client.post(route + "/import", json=data).status_code == 422
        assert not client.get("/api/v1/state").json()["students"]


def test_inconsistent_reused_reliable_identifier_does_not_bind_namesakes(tmp_path):
    with new_client(tmp_path) as client:
        route = "/api/v1/students"
        payload = {"role": "roster", "trusted_ids": True, "year": "2026-2027",
                   "csv": "student_id;nom;prenom;classe\n0007;Garçon;Noé;Maths\n0007;Durand;Lou;NSI"}
        preview = client.post(route + "/preview", json=payload).json()
        assert preview["errors"] and preview["errors"][0]["line"] == 3
        assert client.post(route + "/import", json=payload).status_code == 422
        assert not client.get("/api/v1/state").json()["students"]
        matching = {**payload, "csv": payload["csv"].replace("Durand;Lou", "Garçon;Noé")}
        assert client.post(route + "/import", json=matching).status_code == 200
        assert len(client.get("/api/v1/state").json()["students"]) == 1


def test_single_name_column_needs_a_verified_convention_and_a_human_identity_choice(tmp_path):
    with new_client(tmp_path) as client:
        route = "/api/v1/students"
        data = {"role": "roster", "default_group": "Première fictive", "year": "2026-2027",
                "csv": "Élèves,Champ ignoré\nLE ROUX Léa-Marie,donnée"}
        preview = client.post(route + "/preview", json=data).json()
        assert preview["proposed_map"]["full_name"] == 0
        assert preview["errors"]
        data["full_name_convention"] = "surname_uppercase_first"
        view = client.post(route + "/preview", json=data).json()
        assert view["rows"][0]["action"] == "à confirmer"
        assert (view["rows"][0]["nom"], view["rows"][0]["prenom"]) == ("LE ROUX", "Léa-Marie")
        new_identity = {**data, "identities": {"2": 0}}
        assert client.post(route + "/import", json=new_identity).status_code == 428
        headers = {"Idempotency-Key": "identite-fictive-un"}
        assert client.post(route + "/import", json=new_identity, headers=headers).status_code == 200
        assert client.post(route + "/import", json=new_identity, headers=headers).json()["replayed"]
        assert len(client.get("/api/v1/state").json()["students"]) == 1
        other = client.post(route + "/preview", json={**data, "default_group": "Autre groupe fictif"}).json()
        assert other["rows"][0]["candidates"][0]["nom"] == "LE ROUX"
        assert client.post(route + "/import", json=new_identity, headers={"Idempotency-Key": "identite-fictive-deux"}).status_code == 200
        assert len(client.get("/api/v1/state").json()["students"]) == 2
