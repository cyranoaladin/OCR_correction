"""Compiler l’interface et attester les fichiers que le lanceur peut servir."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
MANIFESTE = "build-manifest.json"
COMMANDE = "npm --prefix frontend run build"


class BuildError(RuntimeError):
    pass


def erreur(message):
    return BuildError(f"{message} Exécutez {COMMANDE}.")


@contextmanager
def verrou(frontend, mode):
    dossier = os.open(frontend, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(dossier, mode)
        yield
    finally:
        os.close(dossier)


def empreintes(base, fichiers):
    resultat = {}
    for fichier in sorted(fichiers):
        with fichier.open("rb") as flux:
            resultat[fichier.relative_to(base).as_posix()] = hashlib.file_digest(flux, "sha256").hexdigest()
    return resultat


def sources(racine):
    frontend = racine / "frontend"
    fichiers = [frontend / nom for nom in ("index.html", "package.json", "package-lock.json", "tsconfig.json")]
    fichiers.append(racine / "circuit/static/theme-poste.css")
    fichiers.extend(frontend.glob("vite.config.*"))
    for dossier in ("src", "public"):
        fichiers.extend(p for p in (frontend / dossier).rglob("*") if p.is_file())
    return empreintes(racine, fichiers)


def actifs(dist):
    return empreintes(dist, (p for p in dist.rglob("*") if p.is_file() and p != dist / MANIFESTE))


def verifier(racine=ROOT, dist=None):
    frontend = racine / "frontend"
    dist = frontend / "dist" if dist is None else dist
    try:
        with verrou(frontend, fcntl.LOCK_SH):
            brut = (dist / MANIFESTE).read_bytes()
            manifeste = json.loads(brut)
            if not isinstance(manifeste, dict) or manifeste.get("version") != 1:
                raise erreur("Attestation de compilation de l’interface invalide.")
            if manifeste.get("sources") != sources(racine):
                raise erreur("Interface compilée périmée selon les sources actuelles.")
            compilations = actifs(dist)
            if "index.html" not in compilations or manifeste.get("actifs") != compilations:
                raise erreur("Les fichiers de l’interface diffèrent de la compilation attestée.")
    except FileNotFoundError:
        raise erreur("Interface compilée ou attestation manquante.") from None
    except (OSError, ValueError):
        raise erreur("Interface compilée ou attestation illisible.") from None
    return hashlib.sha256(brut).hexdigest()


def construire(racine=ROOT):
    frontend = racine / "frontend"
    destination = frontend / "dist"
    with verrou(frontend, fcntl.LOCK_EX), tempfile.TemporaryDirectory(prefix=".compilation-", dir=frontend) as temp:
        dossier = Path(temp)
        candidat = dossier / "dist"
        ancien = dossier / "ancien"
        entrees = sources(racine)
        subprocess.run(["node", "node_modules/typescript/bin/tsc", "-p", "tsconfig.json"], cwd=frontend, check=True)
        subprocess.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(candidat)], cwd=frontend, check=True)
        if sources(racine) != entrees:
            raise erreur("Les sources ont changé pendant la compilation.")
        compilation = actifs(candidat)
        if "index.html" not in compilation:
            raise erreur("La compilation n’a généré aucun index.")
        manifeste = {"version": 1, "sources": entrees, "actifs": compilation}
        (candidat / MANIFESTE).write_text(json.dumps(manifeste, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        if destination.exists():
            destination.rename(ancien)
        try:
            candidat.rename(destination)
        except OSError:
            if ancien.exists():
                ancien.rename(destination)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commande", choices=("build", "check"))
    parser.add_argument("--dist", type=Path)
    args = parser.parse_args()
    try:
        if args.commande == "build":
            construire()
        print(f"Compilation vérifiée · {verifier(dist=args.dist)}")
    except (OSError, BuildError) as message:
        parser.exit(1, f"{message}\n")
    except subprocess.CalledProcessError as cause:
        parser.exit(cause.returncode)


if __name__ == "__main__":
    main()
