import io

from reportlab.pdfgen.canvas import Canvas

from test_core import new_client


def multi_pdf():
    buffer = io.BytesIO()
    book = Canvas(buffer)
    for index, text in enumerate(["001 | x² - 4 = 0", "002 | def carre(n):", "002 | Annexe"]):
        book.setPageRotation(180 if index == 1 else 0)
        book.drawString(60, 700, text)
        book.showPage()
    book.save()
    return buffer.getvalue()


def post(client, path, **data):
    response = client.post("/api/v1" + path, json=data)
    assert response.status_code in (200, 202), response.text
    return response.json()


def test_real_import_assembly_manual_scoring_export_and_invalidation(tmp_path):
    from atelier.jobs import claim
    from atelier.worker import process
    with new_client(tmp_path) as browser:
        post(browser, "/students/import", csv="student_id;nom;prenom;classe\n001;Cas fictif;Éli;1A\n002;Cas fictif;Éli;1A",
             year="2026-2027")
        state = browser.get("/api/v1/state").json()
        assessment = post(browser, "/assessments", title="Essai fictif", date="2026-11-21",
                          profile="Première EDS mathématiques", group_id=state["groups"][0]["id"])
        base = "/api/v1/assessments/" + str(assessment["id"])
        grade_grid = {"version": 1, "rubric": [{"id": "C1", "question": "Q1", "label": "Lecture et preuve",
                                              "max": "2", "skill": "Calcul"}], "rounding": "0.25"}
        assert browser.put(base + "/rubric", json=grade_grid).status_code == 200
        raw = multi_pdf()
        response = browser.post(base + "/upload", files={"file": ("lot.pdf", raw, "application/pdf")})
        assert response.status_code == 202, response.text
        store = browser.app.state.store
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
        data = browser.get(base).json()
        assert len(data["pages"]) == 3
        assert data["pages"][1]["source_rotation"] == 180
        assert browser.post(base + "/upload", files={"file": ("copie.pdf", raw, "application/pdf")}).status_code == 409
        own_pages = [page["id"] for page in data["pages"]]
        identity = [student["id"] for student in state["students"]]
        copy = post(browser, base.removeprefix("/api/v1") + "/copies", student_id=identity[0],
                    page_ids=own_pages[:1], complete=True)
        other = post(browser, base.removeprefix("/api/v1") + "/copies", student_id=identity[1],
                     page_ids=own_pages[1:], complete=False)
        assert other["score"]["grade"] is None
        path = f"/api/v1/copies/{copy['id']}"
        region = {"id": "R1", "page_id": own_pages[0], "box": [.05,.10,.65,.1], "question": "Q1",
                  "text": "x² + 4 = 0", "validated": False, "impact": 3, "issue": "Signe incertain"}
        response = browser.patch(path, json={"version": copy["version"], "regions": [region]})
        assert response.status_code == 200, response.text
        copy = response.json()["copy"]
        request = {"version": copy["version"], "criterion_id": "C1", "points": "1.5", "region_id": "R1",
                   "motive": "Méthode vérifiée sur la page."}
        assert browser.post(path + "/decisions", json=request).status_code == 409
        region.update(text="x² − 4 = 0", validated=True, issue=None)
        annotation = {"id": "A1", "region_id": "R1", "text": "Vous avez conservé le signe −.", "visible": True}
        response = browser.patch(path, json={"version": copy["version"], "regions": [region], "annotations": [annotation]})
        assert response.status_code == 200, response.text
        assert browser.patch(path, json={"version": copy["version"], "feedback": "onglet 2"}).status_code == 409
        copy = response.json()["copy"]
        assert copy["annotations"][0]["text"] == annotation["text"]
        request["version"] = copy["version"]
        response = browser.post(path + "/decisions", json=request)
        assert response.status_code == 200, response.text
        version = response.json()["copy"]["version"]
        final = browser.post(path + "/finalize", json={"version": version})
        assert final.status_code == 200, final.text
        assert final.json()["score"]["grade"] == "15.00"
        assert browser.get(path + "/export").content.startswith(b"%PDF")
        assert "15,00" in browser.get(base + "/export").text
        assert browser.get(base + "/report").json()["average"] == "15.00"
        grade_grid["version"] = 2
        grade_grid["rubric"][0]["max"] = "3"
        assert browser.put(base + "/rubric", json=grade_grid).status_code == 200
        assert browser.get(path + "/export").status_code == 409
        assert browser.get(path + f"/export?snapshot={final.json()['id']}").content.startswith(b"%PDF")
        assert browser.get(path).json()["copy"]["decisions"]["C1"]["status"] == "a_revoir"
        assert browser.get(base + "/report").json()["count"] == 0
