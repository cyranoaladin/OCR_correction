"""Separate an approved scan batch before erasing an individual dossier."""

from collections import defaultdict
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException

from .backup import BackupError, _regular_file
from .documents import DocumentError, limits, prepare_upload
from .publication import _kept_digests, publication
from .purge_registry import BLOB_ID
from .store import all_rows, dump, load


def separation_plan(conn, target, shared, containers, *, residual_assessment=None):
    retired = sorted(shared | containers)
    assessments = ({residual_assessment} if residual_assessment is not None
                   else {page["assessment_id"] for page in target})
    target_ids = {page["id"] for page in target}
    rows = all_rows(conn, """SELECT f.id AS file_id,f.digest AS original_digest,f.kind,f.name,
        f.assessment_id,f.container_digest,f.text_draft,p.id,p.number,p.digest,p.thumbnail,s.student_id,a.copy_id
        FROM source_file f LEFT JOIN source_page p ON p.file_id=f.id
        LEFT JOIN assignment a ON a.page_id=p.id LEFT JOIN submission s ON s.id=a.copy_id
        WHERE f.digest IN (SELECT value FROM json_each(?))
           OR f.container_digest IN (SELECT value FROM json_each(?)) ORDER BY f.id,p.number""",
                    (dump(retired), dump(retired)))
    if any(row["id"] is None or row["assessment_id"] not in assessments or row["kind"] != "scan"
           or (row["original_digest"] in shared and row["container_digest"] and row["container_digest"] not in containers)
           or row["text_draft"] or (row["id"] not in target_ids and row["student_id"] is None)
           for row in rows):
        return None
    container_pages = defaultdict(list)
    for row in rows:
        if row["container_digest"] in containers:
            container_pages[row["container_digest"]].append(row["id"])
    for digest, page_ids in container_pages.items():
        proofs = conn.execute("""SELECT result FROM job WHERE kind='import' AND state='succeeded'
            AND json_extract(payload,'$.digest')=? AND json_array_length(result,'$.errors')=0
            AND json_array_length(result,'$.duplicates')=0""", (digest,))
        if not any(sorted(load(row[0]).get("page_ids", [])) == sorted(page_ids) for row in proofs):
            return None
    kept = [row for row in rows if row["id"] not in target_ids]
    raster = [row for row in kept if row["original_digest"] in shared]
    if any(not row["name"].lower().endswith(".pdf") or row["digest"] in retired for row in raster):
        return None
    replacement_keys = [(row["assessment_id"], row["digest"]) for row in raster]
    if len(set(replacement_keys)) != len(replacement_keys) or any(
        conn.execute("SELECT 1 FROM source_file WHERE assessment_id=? AND kind='scan' AND digest=?",
                     key).fetchone() for key in replacement_keys
    ):
        return None
    derived = [row[0] for row in conn.execute("""SELECT digest FROM image_transform
        WHERE page_id IN (SELECT value FROM json_each(?)) ORDER BY id""", (dump([page["id"] for page in kept]),))]
    return {"retired": retired, "containers": sorted(containers), "kept": kept, "raster": raster, "derived": derived}


def residual_roles(conn, digests):
    rows = conn.execute("""SELECT digest,container_digest FROM source_file
        WHERE digest IN (SELECT value FROM json_each(?))
        OR container_digest IN (SELECT value FROM json_each(?))""", (dump(digests), dump(digests)))
    shared, containers = set(), set()
    for row in rows:
        if row["digest"] in digests:
            shared.add(row["digest"])
        if row["container_digest"] in digests:
            containers.add(row["container_digest"])
    return shared, containers


def residual_history_conflict(conn, kept):
    live = [{key: page[key] for key in ("id", "copy_id", "student_id", "original_digest")} for page in kept]
    for table, pages, student in (("copy_revision", "$.pages", "$.student_id"),
                                  ("snapshot", "$.copy.pages", "$.student.id")):
        if conn.execute(f"""SELECT 1 FROM {table} h, json_each(h.data,?) AS page
            JOIN json_each(?) AS current ON json_extract(page.value,'$.id')=json_extract(current.value,'$.id')
            WHERE (json_extract(h.data,?) IS NOT NULL AND (h.copy_id<>json_extract(current.value,'$.copy_id')
                    OR json_extract(h.data,?)<>json_extract(current.value,'$.student_id')))
               OR json_extract(page.value,'$.original_digest')<>json_extract(current.value,'$.original_digest')
            LIMIT 1""", (pages, dump(live), student, student)).fetchone():
            return True
    return False


def verify_retired_sources(store, plan, workspace):
    """Reprepare only the named sources and match witnesses for every retained page."""
    retired = set(plan["retired"])
    retained_files = {page["original_digest"] for page in plan["kept"]} - retired
    retained = {(page["original_digest"], page["number"]): (page["digest"], page["thumbnail"]) for page in plan["kept"]}
    maximum = limits()["upload_bytes"]
    witnessed, original_files, page_digests, derivatives = set(), set(), set(), set()
    stamps = {}
    try:
        for digest in plan["retired"]:
            with _regular_file(store.blobs / digest, missing="Une source résiduelle est absente.") as (file, info):
                if info.st_size > maximum:
                    raise BackupError("Empreinte du lot altérée ou taille hors limite.")
                raw = file.read(maximum + 1)
                stamps[digest] = _stamp(info)
            if sha256(raw).hexdigest() != digest:
                raise BackupError("Empreinte du lot altérée ou taille hors limite.")
            name = "lot.zip" if digest in plan["containers"] else "lot.pdf"
            with TemporaryDirectory(prefix="source-", dir=workspace) as directory:
                records = prepare_upload(name, raw, Path(directory), private_workspace=True)
            if any("error" in record for record in records) or len({record["digest"] for record in records}) != len(records):
                raise BackupError("La préparation exhaustive du lot n’a pas abouti.")
            for record in records:
                original_files.add(record["digest"])
                for page in record["pages"]:
                    key = (record["digest"], page["index"])
                    image, thumbnail = page["digest"], page["thumbnail"]
                    if key in retained:
                        if retained[key] != (image, thumbnail):
                            raise BackupError("La préparation ne reproduit pas une page voisine.")
                        witnessed.add(key)
                    else:
                        derivatives.update((image, thumbnail))
                        if not page["blank"]:
                            page_digests.add(image)
        if witnessed != retained.keys():
            raise BackupError("Une page voisine est absente des originaux réputés partagés.")
    except (BackupError, DocumentError, OSError):
        raise HTTPException(409, "Vérification de la provenance du PDF ou du ZIP impossible. La source est conservée.") from None
    return original_files - retained_files, page_digests, derivatives, stamps


def verified_sizes(store, plan):
    sizes, stamps = {}, {}
    raster_ids = {page["id"] for page in plan["raster"]}
    digests = set(plan["derived"])
    for page in plan["kept"]:
        digests.update({page["digest"], page["thumbnail"]} - {None})
        if page["id"] not in raster_ids:
            digests.add(page["original_digest"])
    try:
        for digest in sorted(digests):
            if not BLOB_ID.fullmatch(digest):
                raise BackupError("Empreinte de remplacement invalide.")
            path = store.blobs / digest
            with _regular_file(path, missing="Une page voisine est absente.") as (file, metadata):
                if file_digest(file, "sha256").hexdigest() != digest:
                    raise BackupError("Empreinte de remplacement invalide.")
                sizes[digest] = metadata.st_size
                stamps[digest] = _stamp(metadata)
    except (OSError, BackupError):
        raise HTTPException(409, "Une source voisine est absente ou son empreinte est invalide.") from None
    return sizes, stamps


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def verify_separation(store, plan):
    sizes, retained_stamps = verified_sizes(store, plan)
    with publication(store, "purge-verify") as workspace:
        sources, pages, derivatives, retired_stamps = verify_retired_sources(store, plan, workspace)
    return {"sizes": sizes, "stamps": {**retained_stamps, **retired_stamps},
            "sources": sources, "page_digests": pages, "derivatives": derivatives}


def check_verified_stamps(store, proof):
    try:
        if all(_stamp((store.blobs / digest).lstat()) == expected for digest, expected in proof["stamps"].items()):
            return
    except OSError:
        pass
    raise HTTPException(409, "Un fichier a changé depuis la vérification. Actualisez l’aperçu.")


def _repair_provenance(conn, replacements):
    if not replacements:
        return
    for table, path in (("copy_revision", "$.pages"), ("snapshot", "$.copy.pages")):
        rows = conn.execute(f"""SELECT rowid AS entry_id,data FROM {table} WHERE EXISTS (
            SELECT 1 FROM json_each(data,?) WHERE json_extract(value,'$.id')
                IN (SELECT value FROM json_each(?)))""", (path, dump(sorted(replacements)))).fetchall()
        for row in rows:
            payload = load(row["data"])
            pages = payload["pages"] if table == "copy_revision" else payload["copy"]["pages"]
            for page in pages:
                if page["id"] in replacements:
                    page.update(replacements[page["id"]])
            conn.execute(f"UPDATE {table} SET data=? WHERE rowid=?", (dump(payload), row["entry_id"]))


def separate_sources(conn, plan, sizes):
    replacements = {}
    raster_files = set()
    for page in plan["raster"]:
        name = f"scan-page-{page['id']}.jpg"
        file_id = conn.execute("""INSERT INTO source_file(assessment_id,kind,name,digest,byte_count)
            VALUES (?,'scan',?,?,?) RETURNING id""",
                               (page["assessment_id"], name, page["digest"], sizes[page["digest"]])).fetchone()[0]
        conn.execute("UPDATE source_page SET file_id=?,number=1 WHERE id=?", (file_id, page["id"]))
        replacements[page["id"]] = {"file_id": file_id, "number": 1, "name": name,
                                    "original_digest": page["digest"]}
        raster_files.add(page["file_id"])
    _repair_provenance(conn, replacements)
    retired = dump(plan["retired"])
    conn.execute("DELETE FROM source_file WHERE id IN (SELECT value FROM json_each(?))",
                 (dump(sorted(raster_files)),))
    conn.execute("UPDATE source_file SET container_digest=NULL WHERE container_digest IN (SELECT value FROM json_each(?))",
                 (retired,))


def check_no_live_reference(conn, removed):
    try:
        referenced = _kept_digests(conn)
    except BackupError:
        raise HTTPException(409, "Une référence de fichier de l’Atelier est invalide. Vérifiez le stockage.") from None
    if removed & referenced:
        raise HTTPException(409, "Un fichier reste référencé dans l’Atelier. Aucune suppression n’a été appliquée.")
