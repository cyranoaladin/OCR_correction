"""Prepare a source checkout or archive from an explicitly reviewed SHA-256 manifest."""

import argparse
import hashlib
import os
import re
import shutil
import stat
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

ROOT_FILES = {
    "atelier", "atelier.env.example", "pyproject.toml", "uv.lock", "README.md",
    "frontend/index.html", "frontend/package.json", "frontend/package-lock.json", "frontend/tsconfig.json",
    "frontend/eslint.config.mjs", "frontend/typographie.mjs", "circuit/static/theme-poste.css",
    "demo/eleves.csv",
    "tests/fixtures/relecture-maths-fictive.json", "tests/fixtures/bareme-continuite-terminale.json", "circuit/fixtures/bareme_demo.json",
    ".github/workflows/ci.yml", "procedure/controle_bilans.py", "procedure/profils.py",
    "procedure/test_controle_bilans.py", "procedure/test_profils.py",
    "circuit/README.md", "docs/POSTE_ENSEIGNANT.md", "docs/GUIDE.md", "docs/BAREMES_JSON.md",
    "docs/OPENAI_API.md", "docs/SAUVEGARDE.md", "docs/ASSISTANCE_ESPACES.md",
}
CODE_PATH = re.compile(
    r"backend/atelier/(?:[a-z_]+\.py|migrations/[0-9]+_[a-z_]+\.sql|prompts/[a-z0-9.\-]+\.txt)"
    r"|tests/test_[a-z0-9_]+\.py|scripts/[a-z0-9_]+\.py"
    r"|frontend/src/[a-z0-9-]+\.(?:tsx?|css)"
    r"|frontend/tests/(?:[a-z0-9.\-]+\.(?:cjs|ts)|README\.md)"
    r"|frontend/dist/(?:index\.html|build-manifest\.json|assets/[A-Za-z0-9_.-]+\.(?:js|css|woff2?|ttf))"
    r"|circuit/(?:[a-z_]+\.py|[a-z_]+\.cjs|templates/[a-z_]+\.html|static/[a-z_]+\.(?:js|css))"
)
HASH_LINE = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9_./-]+)")


def entries(manifest):
    seen = set()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        fields = HASH_LINE.fullmatch(line)
        if not fields:
            raise ValueError("Ligne de manifeste logiciel invalide.")
        digest, name = fields.groups()
        relative = PurePosixPath(name)
        if (relative.as_posix() != name or relative.is_absolute() or ".." in relative.parts
                or not (name in ROOT_FILES or CODE_PATH.fullmatch(name)) or name in seen):
            raise ValueError("Chemin répété ou hors périmètre du manifeste logiciel.")
        seen.add(name)
        yield relative, digest
    if not seen:
        raise ValueError("Le manifeste logiciel est vide.")


def copy_checked(source, destination, manifest):
    for relative, expected in entries(manifest):
        origin = source / relative
        if origin.resolve() != origin:
            raise ValueError("Le manifeste logiciel désigne un chemin redirigé.")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(origin, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Le manifeste logiciel désigne un objet non régulier ou partagé.")
            with target.open("xb") as copied:
                shutil.copyfileobj(stream, copied)
        with target.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"Empreinte logicielle discordante pour {relative}.")
        target.chmod(0o755 if info.st_mode & stat.S_IXUSR else 0o644)


def package(source, manifest, output, *, archive):
    source = source.resolve(strict=True)
    output = output.absolute()
    if output.exists() or output.is_symlink() or output.resolve().is_relative_to(source):
        raise ValueError("Choisissez une destination neuve hors des sources.")
    with tempfile.TemporaryDirectory(prefix=".atelier-code-", dir=output.parent) as temporary:
        staging = Path(temporary) / "programme"
        staging.mkdir(mode=0o700)
        copy_checked(source, staging, manifest)
        if archive:
            packed = Path(temporary) / "programme.tar.gz"
            with tarfile.open(packed, "w:gz") as stream:
                for relative, _ in entries(manifest):
                    stream.add(staging / relative, arcname=relative.as_posix(), recursive=False)
            packed.chmod(0o600)
            output.hardlink_to(packed)
        else:
            output.mkdir(mode=0o700)
            staging.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("stage", "archive"))
    parser.add_argument("source", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        package(args.source, args.manifest, args.output, archive=args.operation == "archive")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
