"""Publication des copies dont le manifeste de préparation est déjà validé."""

from fastapi import HTTPException

from .copies import CopyInput, create_copy, get_copy, persist
from .documents import DocumentError, PreparationInterrupted, limits, prepare_upload
from .jobs import transition
from .prepared_manifest import intake_paths, intake_settings, load_lot, pdf_pages, unique_by, validate_source_bytes
from .prepared_routes import Selection, destination, proposal
from .privacy import validate_import_against_purge
from .publication import publication, publish
from .store import dump, one, require_version

PAGE_ROLES = {"annexe": "annex", "vierge": "blank", "continuation": "continuation"}


def process_prepared_import(store, job, entry, check_pending, *, apply_import):
    configuration = intake_settings(store)
    if configuration is None or entry["workspace"] != configuration.workspace:
        raise DocumentError("L’espace de destination de la remise a changé.")
    selection = Selection.model_validate({field: entry[field] for field in ("workspace", "assessment", "copies")})
    root = intake_paths(store)
    if root is None:
        raise DocumentError("La réception n’est plus configurée.")
    if root.stamp != entry["roots_stamp"]:
        raise DocumentError("Les dossiers de remise ont changé depuis la confirmation.")
    lot, digest, base = load_lot(root.metadata, entry["lot"], separated=root.separated)
    if digest != entry["manifest_digest"]:
        raise DocumentError("L’index ou le manifeste a changé depuis la confirmation.")
    copy_assets = unique_by(lot.copies, "copy_id")
    picked = [(pick, copy_assets[pick.copy_id]) for pick in selection.copies]
    needed = {page.source_id for _, item in picked for page in [*item.pages_ordonnees, *item.zones_non_incluses]}
    sources = [item for item in lot.sources if item.source_id in needed]
    if (sum(asset.taille_octets for asset in sources) > 1536 * 1024**2
            or sum(item.nombre_pages for _, item in picked) > limits()["pages"]):
        raise DocumentError("Le périmètre de remise choisi dépasse les limites locales.")
    with publication(store, f"reception-{job['id']}") as staged:
        checked_sources = {}
        for source in sources:
            location = validate_source_bytes(root.files, base, source, staged, check_pending)
            if location not in checked_sources:
                checked_sources[location] = pdf_pages(location)
            if checked_sources[location] != source.nombre_pages:
                raise DocumentError("Le nombre de pages déclaré pour un original n’est pas exact.")
        derived = []
        for pick, asset in picked:
            if asset.taille_octets > limits()["upload_bytes"]:
                raise DocumentError("Une copie préparée dépasse la taille maximale d’un import.")
            location = validate_source_bytes(root.files, base, asset, staged, check_pending)
            records = prepare_upload("copie-preparee.pdf", location.read_bytes(), staged,
                                     check_pending=check_pending, private_workspace=True)
            if (len(records) != 1 or "error" in records[0] or records[0]["digest"] != asset.sha256
                    or len(records[0]["pages"]) != asset.nombre_pages):
                raise DocumentError("Le PDF préparé ne correspond pas aux pages déclarées.")
            if sum(file.stat().st_size for file in staged.iterdir() if file.name not in {s.sha256 for s in sources}) > limits()["derived_bytes"]:
                raise DocumentError("Les fichiers de travail générés dépassent le plafond de la remise.")
            derived.append((pick, asset, records[0]))
        check_pending()
        with store.transaction(write=True) as conn:
            if one(conn, "SELECT state FROM job WHERE id=?", (job["id"],))["state"] != "running":
                raise PreparationInterrupted()
            if configuration != intake_settings(store) or root != intake_paths(store):
                raise HTTPException(409, "La destination de la remise a changé pendant la préparation.")
            evaluation, _ = destination(conn, selection.workspace, selection.assessment)
            require_version(evaluation, entry["assessment_version"])
            if proposal(conn, root, lot.lot_id, selection)["token"] != entry["preview_token"]:
                raise HTTPException(409, "La destination, le lot ou une attribution a changé pendant la préparation.")
            validate_import_against_purge(conn, selection.assessment, [
                *[{"digest": source.sha256, "pages": []} for source in sources],
                *[record for _, _, record in derived],
            ], "scan")
            origins = {}
            for source in sources:
                record = one(conn, """INSERT INTO prepared_origin(assessment_id,namespace,lot_id,source_id,
                            digest,private_name,byte_count,page_count) VALUES (?,?,?,?,?,?,?,?)
                            ON CONFLICT(assessment_id,namespace,lot_id,source_id) DO UPDATE SET source_id=excluded.source_id
                            RETURNING id,digest""", (selection.assessment, lot.espace_noms, lot.lot_id, source.source_id,
                                                    source.sha256, source.nom_original_prive, source.taille_octets,
                                                    source.nombre_pages))
                if record["digest"] != source.sha256:
                    raise HTTPException(409, "Un original de ce lot est déjà enregistré avec une autre empreinte.")
                origins[source.source_id] = record["id"]
            identifiers = []
            for pick, asset, record in derived:
                imported = apply_import(conn, selection.assessment, [record], "scan")
                if len(imported["file_ids"]) != 1:
                    raise HTTPException(409, "Un PDF préparé est déjà utilisé dans l’évaluation. Vérifiez la collision avant de continuer.")
                copy = create_copy(conn, selection.assessment,
                                   CopyInput(student_id=pick.student, page_ids=imported["page_ids"],
                                             duplicate_reason=pick.duplicate_reason))
                prepared = one(conn, """INSERT INTO prepared_copy(workspace_id,assessment_id,namespace,lot_id,manifest_version,
                    manifest_digest,external_id,derivative_version,copy_id,source_file_id,validation,decisions)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                               (selection.workspace, selection.assessment, lot.espace_noms, lot.lot_id, lot.version_manifeste,
                                digest, asset.copy_id, asset.version_derive, copy["id"], imported["file_ids"][0],
                                dump(lot.validation.model_dump()), dump({"notes": asset.decisions,
                                    "omissions": [item.model_dump() for item in asset.zones_non_incluses]})))
                for page_id, page in zip(imported["page_ids"], asset.pages_ordonnees, strict=True):
                    role = PAGE_ROLES.get(page.etat_zone, "answer")
                    conn.execute("UPDATE assignment SET role=? WHERE page_id=?", (role, page_id))
                    conn.execute("INSERT INTO prepared_page VALUES (?,?,?,?,?,?)",
                                 (page_id, prepared["id"], origins[page.source_id], page.page_source,
                                  page.page_derivee, dump(page.model_dump(exclude={"source_id", "page_source", "page_derivee"}))))
                persist(conn, get_copy(conn, copy["id"]), "provenance d’une copie préparée", invalidate_snapshot=False)
                identifiers.append(copy["id"])
            publish(store.blobs, staged)
            transition(conn, job["id"], "succeeded", result={"copy_ids": identifiers, "sources": len(sources)})
