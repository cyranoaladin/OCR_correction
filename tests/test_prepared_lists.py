from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import shutil
import subprocess

import pytest

from atelier.backup import create_backup, restore_backup
from atelier.store import dump, load
from test_core import new_client


BASE = "/api/v1/imports/lists"
ROUTE = BASE + "/liste-fictive"
CSV = "student_id;nom;prenom\n001;L’Écuyer;Éli\n002;L’Écuyer;Éli\n"


def publish(root, raw, *, state="pret", group="Groupe fictif"):
    path = root / "referentiels/listes_groupes/liste-fictive.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    (root / "remise-v1.json").write_text(dump({
        "schema": "atelier.remise_copies", "version_manifeste": 1, "etat": state,
        "espace_noms": "verification-fictive", "lots": [], "referentiels": [
            {"roster_id": "liste-fictive", "groupe_id": group, "effectif": 2,
             "role": "liste_groupe", "chemin_relatif": path.relative_to(root).as_posix(),
             "taille_octets": len(raw), "sha256": digest},
        ],
    }))
    return path, digest


def configure(tmp_path, monkeypatch):
    root = tmp_path / "remise-fictive"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("ATELIER_INTAKE", str(root))
    monkeypatch.setenv("ATELIER_INTAKE_WORKSPACE", "1")
    return root


def options(digest, **values):
    return {"workspace": 1, "year": "2026-2027", "sha256": digest, **values}


def test_published_roster_homonyms_preview_and_concurrent_retry(tmp_path, monkeypatch):
    _, digest = publish(configure(tmp_path, monkeypatch), CSV.encode())
    with new_client(tmp_path / "atelier") as client:
        catalog = BASE + "?workspace=1"
        assert client.get(catalog).status_code == 403
        client.get("/api/v1/health")
        assert client.get(catalog).json()["lists"][0]["status"] == "published"
        assert client.get(catalog, headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
        assert client.get(BASE + "?workspace=2").status_code == 403
        assert client.get(ROUTE + "/csv?workspace=1").content == CSV.encode()
        first = client.post(ROUTE + "/preview", json=options(digest)).json()
        assert first["pending"] == 2
        assert first["token"] is None
        assert not client.get("/api/v1/state").json()["students"]
        entry = client.get(catalog).json()["lists"][0]
        assert entry["status"] == "analysed" and entry["pending"] == 2
        received = client.post(ROUTE + "/preview", json=options(digest, trusted_ids=True)).json()
        assert not received["pending"] and received["token"]
        command = options(digest, trusted_ids=True, token=received["token"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: client.post(ROUTE + "/import", json=command), range(2)))
        assert [response.status_code for response in replies] == [200, 200]
        assert replies[0].json() == replies[1].json()
        assert replies[0].json()["created"] == 2
        assert client.get(catalog).json()["lists"][0]["status"] == "imported"
    with new_client(tmp_path / "atelier") as client:
        client.get("/api/v1/health")
        assert client.post(ROUTE + "/import", json=command).json() == replies[0].json()
        students = client.get("/api/v1/state").json()["students"]
        assert {(item["student_id"], item["nom"], item["prenom"]) for item in students} == {
            ("001", "L’Écuyer", "Éli"), ("002", "L’Écuyer", "Éli"),
        }


def test_roster_confirmation_rechecks_bytes_and_versions(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    path, digest = publish(root, CSV.encode())
    with new_client(tmp_path / "atelier") as client:
        client.get("/api/v1/health")
        receipt = client.post(ROUTE + "/preview", json=options(digest, trusted_ids=True))
        assert receipt.status_code == 200, receipt.text
        command = options(digest, trusted_ids=True, token=receipt.json()["token"])
        path.write_bytes(CSV.replace("Éli", "Éla").encode())
        assert client.post(ROUTE + "/import", json=command).status_code == 409
        assert not client.get("/api/v1/state").json()["students"]
        _, changed = publish(root, path.read_bytes())
        assert client.post(ROUTE + "/import", json=command).status_code == 409
        assert client.get(BASE + "?workspace=1").json()["lists"][0]["status"] == "published"
        for extra in [{"role": "mapping"}, {"csv": CSV}]:
            assert client.post(ROUTE + "/preview", json=options(changed, **extra)).status_code == 422
        path.unlink()
        path.symlink_to(root / "remise-v1.json")
        assert client.post(ROUTE + "/preview", json=options(changed, trusted_ids=True)).status_code == 409


def test_confirmation_rechecks_concurrent_identity_while_reusing_existing_one(tmp_path, monkeypatch):
    _, digest = publish(configure(tmp_path, monkeypatch), CSV.encode())
    with new_client(tmp_path / "atelier") as client:
        client.get("/api/v1/health")
        args = options(digest, trusted_ids=True)
        first = client.post(ROUTE + "/preview", json=args).json()
        existing = {"year": "2026-2027", "csv": "student_id;nom;prenom;classe\n001;L’Écuyer;Éli;Autre groupe"}
        assert client.post("/api/v1/students/import", json=existing).status_code == 200
        assert client.post(ROUTE + "/import", json={**args, "token": first["token"]}).status_code == 409
        seen = client.post(ROUTE + "/preview", json=args).json()
        assert [row["action"] for row in seen["rows"]] == ["rattacher", "créer"]
        result = client.post(ROUTE + "/import", json={**args, "token": seen["token"]}).json()
        assert result["matched"] == 1 and result["created"] == 1
        assert len(client.get("/api/v1/state").json()["students"]) == 2


def test_separated_published_roster_ignores_unused_private_columns(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    files = tmp_path / "fichiers-fictifs"
    files.mkdir(mode=0o700)
    monkeypatch.setenv("ATELIER_INTAKE_FILES", str(files))
    raw = ("Nom;Prénom;Sexe;Date;Courriel\n"
           "FICTIF;Éli;X;2008-01-01;adresse-inutilisee-invalide\n"
           "FICTIF;Éli;Y;2009-01-01;autre-adresse-inutilisee\n").encode()
    initial, digest = publish(root, raw)
    target = files / "output/csv_nettoyes/liste-fictive.csv"
    target.parent.mkdir(parents=True)
    initial.rename(target)
    index = root / "remise-v1.json"
    values = load(index.read_text())
    reference = values["referentiels"][0]
    reference["chemin_relatif"] = target.relative_to(files).as_posix()
    index.write_text(dump(values))
    with new_client(tmp_path / "atelier") as client:
        client.get("/api/v1/health")
        response = client.post(ROUTE + "/preview", json=options(digest, trusted_ids=True))
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["pending"] == 2 and preview["token"] is None
        assert preview["proposed_map"] == {"nom": 0, "prenom": 1}
        assert not any(value in response.text for value in ("2008-01-01", "2009-01-01",
                                                             "adresse-inutilisee", "autre-adresse"))
        assert not client.get("/api/v1/state").json()["students"]
        reference["chemin_relatif"] = "output/other/liste-fictive.csv"
        forbidden = files / reference["chemin_relatif"]
        forbidden.parent.mkdir()
        forbidden.write_bytes(raw)
        index.write_text(dump(values))
        assert client.get(ROUTE + "/csv?workspace=1").status_code == 409


def test_deferred_rows_can_resume_only_with_the_same_mapping(tmp_path, monkeypatch):
    _, digest = publish(configure(tmp_path, monkeypatch), CSV.encode())
    data = tmp_path / "atelier"
    with new_client(data) as client:
        client.get("/api/v1/health")
        first = options(digest, identities={"2": 0, "3": -1})
        preview = client.post(ROUTE + "/preview", json=first).json()
        command = {**first, "token": preview["token"]}
        reply = client.post(ROUTE + "/import", json=command).json()
        assert reply["status"] == "partial" and reply["deferred"] == 1
    with new_client(data) as client:
        client.get("/api/v1/health")
        catalog = client.get(BASE + "?workspace=1").json()["lists"][0]
        assert catalog["status"] == "partial" and catalog["resume"]["year"] == "2026-2027"
        deferred = client.post(ROUTE + "/preview", json=options(digest)).json()
        assert deferred["deferred_lines"] == [3]
        assert [row["action"] for row in deferred["rows"]] == ["déjà importée", "à confirmer"]
        assert client.post(ROUTE + "/preview", json=options(digest, identities={"2": 0})).status_code == 409
        assert client.post(ROUTE + "/preview", json=options(digest, separator=",")).status_code == 409
        again = options(digest, identities={"3": 0})
        revised = client.post(ROUTE + "/preview", json=again).json()
        assert revised["token"]
        response = client.post(ROUTE + "/import", json={**again, "token": revised["token"]}).json()
        assert response["status"] == "imported" and response["deferred"] == 0 and response["created"] == 2
        assert client.post(ROUTE + "/import", json=command).json() == reply
        assert len(client.get("/api/v1/state").json()["students"]) == 2


@pytest.mark.skipif(not shutil.which("age") or not shutil.which("age-keygen"), reason="age est nécessaire")
def test_partial_roster_and_receipts_survive_restore(tmp_path, monkeypatch):
    _, digest = publish(configure(tmp_path, monkeypatch), CSV.encode())
    registry = tmp_path / "registre-fictif"
    monkeypatch.setenv("ATELIER_PURGE_REGISTRY", str(registry))
    identity = tmp_path / "recette.agekey"
    subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
    recipient = subprocess.check_output(["age-keygen", "-y", str(identity)], text=True).strip()
    archive, target = tmp_path / "recette.age", tmp_path / "isolat-restaure"
    with new_client(tmp_path / "atelier") as client:
        client.get("/api/v1/health")
        args = options(digest, identities={"2": 0, "3": -1})
        token = client.post(ROUTE + "/preview", json=args).json()["token"]
        args["token"] = token
        reply = client.post(ROUTE + "/import", json=args).json()
        assert reply["status"] == "partial"
        report = create_backup(client.app.state.store, recipient, archive)
        assert report["blobs"] == []
    assert restore_backup(archive, identity, target, registry=registry) == report
    with new_client(target) as client:
        client.get("/api/v1/health")
        assert client.post(ROUTE + "/import", json=args).json() == reply
        assert len(client.get("/api/v1/state").json()["students"]) == 1
        preview = client.post(ROUTE + "/preview", json=options(digest)).json()
        assert preview["receipt"]["status"] == "partial" and preview["deferred_lines"] == [3]
