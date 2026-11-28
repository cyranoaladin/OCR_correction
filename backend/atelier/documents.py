"""Préparation et masquage de documents dans un processus confiné."""

from __future__ import annotations

import codecs
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath


DRAFT_LIMIT = 100_000


class DocumentError(ValueError):
    """Le document a été refusé sans modifier ses sources."""


class PreparationInterrupted(Exception):
    """La tâche a été suspendue ou annulée par sa commande de contrôle."""


def _limit(name: str, default: int, maximum: int) -> int:
    try:
        return max(1, min(maximum, int(os.getenv(f"ATELIER_{name}", default))))
    except ValueError as error:
        raise DocumentError(f"Limite d’import invalide ({name}).") from error


def limits() -> dict[str, int]:
    return {
        "upload_bytes": _limit("UPLOAD_MIB", 72, 256) * 1024**2,
        "expanded_bytes": _limit("ZIP_MIB", 512, 1024) * 1024**2,
        "zip_entries": _limit("ZIP_ENTRIES", 512, 1000),
        "zip_ratio": _limit("ZIP_RATIO", 150, 500),
        "pages": _limit("MAX_PAGES", 400, 1000),
        "pixels": _limit("PAGE_PIXELS", 25_000_000, 40_000_000),
        "dpi": _limit("PDF_DPI", 300, 360),
        "derived_bytes": _limit("DERIVED_MIB", 768, 1536) * 1024**2,
        "timeout": _limit("PREPARE_TIMEOUT", 300, 900),
    }


def store_blob(root: Path, raw: bytes) -> str:
    """Stocke un original ou dérivé sous une empreinte de contenu, sans écrasement."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()
    destination = root / digest
    if destination.is_file():
        return digest
    with tempfile.NamedTemporaryFile(dir=root) as staged:
        staged.write(raw)
        staged.flush()
        os.fsync(staged.fileno())
        try:
            os.link(staged.name, destination)
        except FileExistsError:
            pass
    return digest


def _canonical_box(box):
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise DocumentError("Une zone doit définir x, y, largeur et hauteur.")
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in box):
        raise DocumentError("Coordonnées de zone invalides.")
    x, y, width, height = box
    if min(x, y) < 0 or min(width, height) <= 0 or x + width > 1.00000001 or y + height > 1.00000001:
        raise DocumentError("Zone hors de la page.")
    return x, y, min(width, 1 - x), min(height, 1 - y)


def transformed_box(box, rotation: int = 0, crop=None):
    """Projette [x, y, largeur, hauteur] après recadrage puis rotation horaire."""
    x, y, w, h = _canonical_box(box)
    if rotation not in (0, 90, 180, 270):
        raise DocumentError("La rotation doit être un multiple de 90° entre 0 et 270.")
    if crop is not None:
        cx, cy, cw, ch = _canonical_box(crop)
        x2, y2 = min(cx + cw, x + w), min(cy + ch, y + h)
        x, y = max(cx, x), max(cy, y)
        if x2 <= x or y2 <= y:
            return None
        x, y, w, h = (x - cx) / cw, (y - cy) / ch, (x2 - x) / cw, (y2 - y) / ch
    return {
        0: (x, y, w, h),
        90: (1 - y - h, x, h, w),
        180: (1 - x - w, 1 - y - h, w, h),
        270: (y, 1 - x - w, h, w),
    }[rotation]


def _pixel_box(box, width: int, height: int):
    x, y, w, h = _canonical_box(box)
    return math.floor(x * width), math.floor(y * height), math.ceil((x + w) * width), math.ceil((y + h) * height)


def crop_size(box, width: int, height: int):
    left, top, right, bottom = _pixel_box(box, width, height)
    return right - left, bottom - top


def _safe_name(name: str) -> str:
    path = PurePosixPath(name)
    if (
        not name or len(name) > 300 or "\\" in name or re.match(r"^[A-Za-z]:", name)
        or path.is_absolute() or ".." in path.parts or not path.name
        or any(ord(char) < 32 or ord(char) == 127 for char in name)
    ):
        raise DocumentError("Chemin de fichier refusé.")
    return path.name


def _sandbox_command(staging: Path, task: str, config: dict, entry_script: Path | None = None) -> list[str]:
    bubblewrap = shutil.which("bwrap")
    if not bubblewrap:
        raise DocumentError("Préparation indisponible sans Bubblewrap (bwrap).")
    source = Path(__file__).resolve()
    entry = entry_script.resolve() if entry_script is not None else source
    cmd = [
        bubblewrap, "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
        "--cap-drop", "ALL", "--clearenv", "--setenv", "LC_ALL", "C.UTF-8",
        "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--ro-bind-try", "/etc/fonts", "/etc/fonts", "--dev", "/dev",
        "--ro-bind", str(staging / "input"), "/input",
        "--bind", str(staging / "output"), "/output",
        "--ro-bind", str(source), "/atelier/documents.py",
        "--chdir", "/",
    ]
    if entry != source:
        cmd += ["--ro-bind", str(entry), f"/atelier/{entry.name}"]
    for module in ("PIL", "pypdfium2", "pypdfium2_raw", "pypdfium2_cfg"):
        spec = importlib.util.find_spec(module)
        if spec is None or not spec.origin:
            if module == "pypdfium2_cfg":
                continue
            raise DocumentError(f"Dépendance de préparation absente ({module}).")
        package = Path(spec.origin).parent
        cmd += ["--ro-bind", str(package), f"/packages/{module}"]
        if module == "PIL":
            libraries = package.parent / "pillow.libs"
            if libraries.is_dir():
                cmd += ["--ro-bind", str(libraries), "/packages/pillow.libs"]
    executable = str(Path(sys._base_executable).resolve())
    cpu_limit = config["timeout"]
    cmd += [
        "--", "/usr/bin/prlimit", "--as=1073741824", f"--cpu={cpu_limit}",
        f"--fsize={max(config['upload_bytes'], 64 * 1024**2)}", "--nofile=64", "--core=0",
        executable, "-I", "-c",
        "import runpy, sys; sys.path[:0] = ['/packages', '/']; runpy.run_path(sys.argv.pop(1), run_name='__main__')",
        f"/atelier/{entry.name}", task,
    ]
    return cmd


def _read_staged(path: Path, maximum: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        file = os.fstat(stream.fileno())
        if not stat.S_ISREG(file.st_mode) or file.st_size > maximum:
            raise DocumentError("Résultat de préparation hors limite.")
        raw = stream.read(maximum + 1)
        if len(raw) > maximum:
            raise DocumentError("Résultat de préparation hors limite.")
        return raw


def _interruptible(command, timeout, check_pending):
    check_pending()
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True) as process:
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    status = process.wait(timeout=min(.2, remaining))
                except subprocess.TimeoutExpired:
                    check_pending()
                else:
                    check_pending()
                    return status
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def _read_progress(path, maximum):
    try:
        sample = json.loads(_read_staged(path, 128))
    except (OSError, ValueError):
        return None
    if not isinstance(sample, dict) or set(sample) != {"pages", "total"}:
        return None
    pages, total = sample["pages"], sample["total"]
    if (type(pages) is not int or not 0 <= pages <= maximum
            or (total is not None and (type(total) is not int or not pages <= total <= maximum or total == 0))):
        return None
    return sample


def _isolated(staging: Path, task: str, raw: bytes, config: dict, *, entry_script: Path | None = None,
              check_pending=None, report_progress=None, **parameters):
    (staging / "input").mkdir(mode=0o700)
    (staging / "output").mkdir(mode=0o700)
    (staging / "input" / "source").write_bytes(raw)
    if task == "prepare" and report_progress is not None:
        parameters["report_progress"] = True
    (staging / "input" / "parameters.json").write_text(
        json.dumps({"config": config, **parameters}, ensure_ascii=False), encoding="utf-8"
    )

    def observe():
        if check_pending is not None:
            check_pending()
        if report_progress is not None:
            sample = _read_progress(staging / "output" / "progress.json", config["pages"])
            if sample is not None:
                report_progress(sample)

    try:
        command = _sandbox_command(staging, task, config, entry_script)
        timeout = config["timeout"] + 2
        if check_pending is None and report_progress is None:
            status = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=timeout, check=False).returncode
        else:
            status = _interruptible(command, timeout, observe)
        if status != 0:
            raise DocumentError("Le processus isolé a échoué. Vérifiez Bubblewrap, l’espace disque et le fichier.")
        report = json.loads(_read_staged(staging / "output" / "result.json", 2 * 1024**2))
    except subprocess.TimeoutExpired as error:
        raise DocumentError("Temps maximal de préparation dépassé.") from error
    except (OSError, json.JSONDecodeError) as error:
        raise DocumentError("Préparation interrompue. Vérifiez le fichier et l’espace disque.") from error
    if "error" in report:
        raise DocumentError(report["error"])
    return report


def prepare_upload(name: str, raw: bytes, root: Path, *, extract_text: bool = False, check_pending=None,
                   private_workspace=False, report_progress=None, restricted_layout=False) -> list[dict]:
    """Prépare les pages et, en mode référence, un brouillon de texte borné."""
    config = limits()
    if restricted_layout:
        config.update(pages=min(config["pages"], 30), dpi=min(config["dpi"], 180),
                      derived_bytes=min(config["derived_bytes"], 48 * 1024**2),
                      timeout=min(config["timeout"], 60), render_forms=True)
    name = _safe_name(name)
    if not raw or len(raw) > config["upload_bytes"]:
        raise DocumentError(f"Fichier vide ou supérieur à {config['upload_bytes'] // 1024**2} Mio.")
    with tempfile.TemporaryDirectory(prefix="atelier-preparation-",
                                     dir=root if check_pending is not None or private_workspace else None) as directory:
        staging = Path(directory)
        records = _isolated(staging, "prepare", raw, config, name=name, extract_text=extract_text,
                            check_pending=check_pending, report_progress=report_progress)["records"]
        digests = set()
        for record in records:
            if "error" in record:
                continue
            digests.add(record["digest"])
            for page in record["pages"]:
                digests.update((page["digest"], page["thumbnail"]))
        remaining = config["expanded_bytes"] + config["derived_bytes"]
        for digest in sorted(digests):
            if check_pending is not None:
                check_pending()
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise DocumentError("Empreinte de préparation invalide.")
            content = _read_staged(staging / "output" / digest, min(config["upload_bytes"], remaining))
            if hashlib.sha256(content).hexdigest() != digest:
                raise DocumentError("Empreinte de préparation incohérente.")
            remaining -= len(content)
            store_blob(root, content)
        if extract_text:
            for record in records:
                if "error" in record:
                    continue
                draft = b""
                if record.pop("has_draft", False):
                    draft = _read_staged(staging / "output" / f"draft-{record['digest']}", 4 * DRAFT_LIMIT)
                record["text_draft"] = draft.decode("utf-8")[:DRAFT_LIMIT]
        if digests and Path(name).suffix.lower() == ".zip":
            archive_digest = store_blob(root, raw)
            for record in records:
                if "error" not in record:
                    record["container_digest"] = archive_digest
        return records


def masked_page(raw: bytes, masks: list[list[float]], *, crop=None) -> bytes:
    """Applique les aplats avant l’éventuel recadrage puis réencode sans métadonnées."""
    config = limits()
    if not raw or len(raw) > config["upload_bytes"] or len(masks) > 100:
        raise DocumentError("Image ou nombre de masques hors limite.")
    masks = [_canonical_box(box) for box in masks]
    with tempfile.TemporaryDirectory(prefix="atelier-masquage-") as directory:
        staging = Path(directory)
        _isolated(staging, "mask", raw, config, masks=masks, crop=_canonical_box(crop) if crop is not None else None)
        return _read_staged(staging / "output" / "masked.jpg", config["upload_bytes"])


def _jpeg(image, *, quality=94):
    from PIL import Image

    # Une image neuve ne transporte ni EXIF, ni XMP, ni profil du document d’origine.
    clean = Image.new("RGB", image.size, "white")
    if "A" in image.getbands():
        clean.paste(image, mask=image.getchannel("A"))
    else:
        clean.paste(image if image.mode == "RGB" else image.convert("RGB"))
    encoded = io.BytesIO()
    clean.save(encoded, format="JPEG", quality=quality, subsampling=0)
    return encoded.getvalue()


def _bound_pixels(width: int, height: int, config: dict):
    if min(width, height) <= 0 or max(width, height) > 12000 or width * height > config["pixels"]:
        raise DocumentError(f"Dimensions d’image hors limite ({width} × {height} px).")


def _image(raw: bytes, config: dict):
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(raw), formats=["PNG", "JPEG"]) as original:
            _bound_pixels(*original.size, config)
            if getattr(original, "n_frames", 1) != 1:
                raise DocumentError("Les images animées ne sont pas prises en charge.")
            orientation = original.getexif().get(274, 1)
            image = ImageOps.exif_transpose(original)
            if "transparency" in original.info or "A" in image.getbands():
                image = image.convert("RGBA")
                flattened = Image.new("RGB", image.size, "white")
                flattened.paste(image, mask=image.getchannel("A"))
                image = flattened
            elif image.mode != "RGB":
                image = image.convert("RGB")
            return image, {3: 180, 5: 90, 6: 90, 7: 270, 8: 270}.get(orientation, 0)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as error:
        if isinstance(error, DocumentError):
            raise
        raise DocumentError("Image illisible ou endommagée.") from error


def _page_record(image, rotation: int, position: int, root: Path, quota: dict) -> dict:
    preview = image.copy()
    preview.thumbnail((320, 440))
    histogram = preview.convert("L").histogram()
    dark_fraction = sum(histogram[:225]) / (preview.width * preview.height)
    digest = _store_derived(root, _jpeg(image), quota)
    thumbnail = _store_derived(root, _jpeg(preview, quality=84), quota)
    return {
        "index": position,
        "digest": digest,
        "thumbnail": thumbnail,
        "width": image.width,
        "height": image.height,
        "source_rotation": rotation,
        "rotation": 0,
        "blank": dark_fraction < 0.0005,
        "dark_fraction": round(dark_fraction, 6),
        "quality": "résolution faible" if min(image.size) < 700 else "à contrôler",
    }


def _store_derived(root: Path, data: bytes, quota: dict) -> str:
    quota["bytes"] -= len(data)
    if quota["bytes"] < 0:
        raise DocumentError("Volume maximal des pages préparées dépassé.")
    return store_blob(root, data)


def _normal_lines(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _page_text(page, maximum: int) -> str:
    with closing(page.get_textpage()) as text:
        # Les sauts de ligne PDFium sont souvent sur deux caractères.
        count = min(text.count_chars(), 2 * maximum)
        return _normal_lines(text.get_text_range(count=count)).strip()[:maximum] if count > 0 else ""


def _write_progress(root, quota):
    if quota["report_progress"]:
        temporary = root / ".progress"
        temporary.write_text(json.dumps({"pages": quota["prepared"], "total": quota["total"]}), encoding="utf-8")
        temporary.replace(root / "progress.json")


def _pdf_pages(raw: bytes, root: Path, config: dict, quota: dict, extract_text: bool) -> tuple[list[dict], str]:
    import pypdfium2 as pdfium

    try:
        with pdfium.PdfDocument(raw) as document:
            render_forms = config.get("render_forms", False)
            if render_forms:
                document.init_forms()
            if not 0 < len(document) <= quota["pages"]:
                raise DocumentError("Nombre maximal de pages dépassé ou document vide.")
            if quota["standalone"]:
                quota["total"] = len(document)
                _write_progress(root, quota)
            pages = []
            drafts = []
            remaining = DRAFT_LIMIT if extract_text else 0
            for index in range(len(document)):
                with closing(document[index]) as page:
                    width, height = page.get_size()
                    if not math.isfinite(width) or not math.isfinite(height) or min(width, height) <= 0:
                        raise DocumentError("Dimensions de page PDF invalides.")
                    target = min(config["dpi"] / 72, math.sqrt(config["pixels"] / (width * height)) * 0.98, 11999 / max(width, height))
                    _bound_pixels(math.ceil(width * target), math.ceil(height * target), config)
                    with closing(page.render(scale=target, may_draw_forms=render_forms)) as bitmap:
                        image = bitmap.to_pil().convert("RGB")
                    pages.append(_page_record(image, page.get_rotation(), index + 1, root, quota))
                    if extract_text:
                        draft = _page_text(page, remaining) if remaining else ""
                        drafts.append(draft)
                        remaining = max(0, remaining - len(draft) - 1)
                quota["prepared"] += 1
                _write_progress(root, quota)
            quota["pages"] -= len(pages)
            return pages, "\f".join(drafts) if any(drafts) else ""
    except pdfium.PdfiumError as error:
        raise DocumentError("PDF illisible, chiffré ou endommagé.") from error


def _txt_draft(raw: bytes) -> str:
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    parts = []
    chars = 0
    try:
        for offset in range(0, len(raw), 65536):
            end = offset + 65536
            text = decoder.decode(raw[offset:end], final=end >= len(raw))
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
                raise DocumentError("Le document TXT contient des caractères de contrôle non admis.")
            if chars < 2 * DRAFT_LIMIT:
                parts.append(text)
                chars += len(text)
    except UnicodeDecodeError as error:
        raise DocumentError("Le document TXT doit être encodé en UTF-8.") from error
    return _normal_lines("".join(parts))[:DRAFT_LIMIT]


def _single_file(name: str, raw: bytes, root: Path, config: dict, quota: dict, extract_text: bool) -> dict:
    suffix = Path(name).suffix.lower()
    if not raw or len(raw) > config["upload_bytes"]:
        raise DocumentError("Fichier vide ou trop volumineux.")
    draft = ""
    if suffix == ".pdf" and raw.startswith(b"%PDF-"):
        pages, draft = _pdf_pages(raw, root, config, quota, extract_text)
    elif suffix == ".txt" and extract_text:
        pages, draft = [], _txt_draft(raw)
    elif (
        (suffix == ".png" and raw.startswith(b"\x89PNG\r\n\x1a\n"))
        or (suffix in (".jpg", ".jpeg") and raw.startswith(b"\xff\xd8\xff"))
    ):
        if quota["pages"] <= 0:
            raise DocumentError("Nombre maximal de pages dépassé.")
        image, rotation = _image(raw, config)
        pages = [_page_record(image, rotation, 1, root, quota)]
        quota["pages"] -= 1
        if quota["standalone"]:
            quota["total"] = 1
        quota["prepared"] += 1
        _write_progress(root, quota)
    else:
        raise DocumentError("Extension et signature du fichier incompatibles, ou format non pris en charge.")
    digest = store_blob(root, raw)
    result = {"name": name, "digest": digest, "size": len(raw), "pages": pages}
    if draft:
        (root / f"draft-{digest}").write_text(draft, encoding="utf-8")
        result["has_draft"] = True
    return result


def _zip_records(raw: bytes, root: Path, config: dict, quota: dict, extract_text: bool) -> list[dict]:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > config["zip_entries"]:
                raise DocumentError("Archive vide ou nombre d’entrées ZIP hors limite.")
            expanded = 0
            for entry in entries:
                _safe_name(entry.orig_filename)
                mode = stat.S_IFMT(entry.external_attr >> 16)
                if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise DocumentError("Lien symbolique ou fichier spécial refusé.")
                if entry.is_dir():
                    continue
                if entry.flag_bits & 1 or Path(entry.filename).suffix.lower() == ".zip":
                    raise DocumentError("Archive imbriquée ou chiffrée refusée.")
                expanded += entry.file_size
                if (
                    entry.file_size > config["upload_bytes"] or expanded > config["expanded_bytes"]
                    or (entry.file_size > 65_536 and entry.file_size > config["zip_ratio"] * max(1, entry.compress_size))
                ):
                    raise DocumentError("Taille décompressée ou ratio de compression ZIP hors limite.")
            results = []
            for entry in entries:
                if entry.is_dir():
                    continue
                name = _safe_name(entry.filename)
                content = None
                prepared = quota["prepared"]
                try:
                    with archive.open(entry) as expanded_file:
                        content = expanded_file.read(entry.file_size + 1)
                    results.append(_single_file(name, content, root, config, quota, extract_text))
                except (DocumentError, zipfile.BadZipFile, NotImplementedError, RuntimeError) as error:
                    if quota["prepared"] != prepared:
                        quota["prepared"] = prepared
                        _write_progress(root, quota)
                    rejected = {"name": name, "error": str(error) if isinstance(error, DocumentError) else "Entrée ZIP illisible."}
                    if content is not None:
                        rejected["rejected_digest"] = hashlib.sha256(content).hexdigest()
                    results.append(rejected)
            if not results:
                raise DocumentError("L’archive ne contient aucun fichier.")
            return results
    except zipfile.BadZipFile as error:
        raise DocumentError("Archive ZIP illisible.") from error


def _child(task: str):
    from PIL import ImageDraw

    root = Path("/output")
    parameters = json.loads(Path("/input/parameters.json").read_text(encoding="utf-8"))
    raw = Path("/input/source").read_bytes()
    config = parameters["config"]
    try:
        if task == "prepare":
            name = parameters["name"]
            extract_text = parameters["extract_text"]
            archive = Path(name).suffix.lower() == ".zip" and raw.startswith((b"PK\x03\x04", b"PK\x05\x06"))
            quota = {"pages": config["pages"], "bytes": config["derived_bytes"], "prepared": 0, "total": None,
                     "standalone": not archive, "report_progress": parameters.get("report_progress", False)}
            if archive:
                records = _zip_records(raw, root, config, quota, extract_text)
            else:
                records = [_single_file(name, raw, root, config, quota, extract_text)]
            result = {"records": records}
        else:
            image, _ = _image(raw, config)
            draw = ImageDraw.Draw(image)
            for mask in parameters["masks"]:
                left, top, right, bottom = _pixel_box(mask, *image.size)
                draw.rectangle((left, top, right - 1, bottom - 1), fill="black")
            if crop := parameters.get("crop"):
                image = image.crop(_pixel_box(crop, *image.size))
            (root / "masked.jpg").write_bytes(_jpeg(image))
            result = {"ok": True}
    except DocumentError as error:
        result = {"error": str(error)}
    (root / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    _child(sys.argv[1])
