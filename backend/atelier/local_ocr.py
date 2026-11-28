"""Brouillon OCR textuel hors ligne. Toute ligne produite reste à vérifier."""

import csv
import io
import shutil
import subprocess


class LocalOCRError(RuntimeError):
    pass


def available():
    return bool(shutil.which("tesseract") and shutil.which("bwrap") and shutil.which("prlimit"))


def read_page(image, page_id, dimensions, question):
    if not available():
        raise LocalOCRError("Installez Tesseract et son dictionnaire français pour la lecture locale.")
    executable = shutil.which("tesseract")
    if not executable.startswith("/usr/"):
        raise LocalOCRError("L’installation de Tesseract dans /usr est requise pour le confinement.")
    command = ["bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
               "--cap-drop", "ALL", "--clearenv", "--setenv", "OMP_THREAD_LIMIT", "1",
               "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
               "--symlink", "usr/lib64", "/lib64", "--dev", "/dev", "--size", "2097152", "--tmpfs", "/tmp",
               "--", "/usr/bin/prlimit", "--as=805306368", "--cpu=24", "--nproc=16", "--", executable,
               "stdin", "stdout", "-l", "fra", "--psm", "6", "tsv"]
    try:
        result = subprocess.run(command, input=image, capture_output=True, timeout=28, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise LocalOCRError("La lecture locale a été interrompue. Essayez une page plus simple ou transcrivez-la.") from None
    if result.returncode or len(result.stdout) > 3_000_000:
        raise LocalOCRError("Lecture locale indisponible. Vérifiez Tesseract, tesseract-ocr-fra et Bubblewrap.")
    width, height = dimensions
    groups = {}
    for row in csv.DictReader(io.StringIO(result.stdout.decode("utf-8", errors="replace")), delimiter="\t"):
        if row.get("level") != "5" or not (row.get("text") or "").strip():
            continue
        key = (row["block_num"], row["par_num"], row["line_num"])
        coordinates = [int(row[field]) for field in ("left", "top", "width", "height")]
        if len(groups) < 250 or key in groups:
            groups.setdefault(key, []).append((coordinates, row["text"]))
    regions = []
    for words in groups.values():
        left = max(0, min(box[0] for box, _ in words))
        top = max(0, min(box[1] for box, _ in words))
        right = min(width, max(box[0] + box[2] for box, _ in words))
        bottom = min(height, max(box[1] + box[3] for box, _ in words))
        if right > left and bottom > top:
            regions.append({"page_id": str(page_id), "box": [left/width, top/height, (right-left)/width, (bottom-top)/height],
                            "kind": "text", "text": " ".join(word for _, word in words), "presentation": None,
                            "question": question, "issue": "Brouillon OCR local à confronter au manuscrit.",
                            "impact": 2, "alternatives": []})
    return regions
