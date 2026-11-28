import hashlib
import os
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "scripts/package_code.py"


def command(source, manifest, output, command="stage"):
    return subprocess.run([sys.executable, str(PROGRAM), command, str(source), str(manifest), str(output)],
                          text=True, capture_output=True)


def test_candidates_test_workspace_and_tar_select_only_audited_code(tmp_path):
    source = tmp_path / "repository"
    code = {"backend/atelier/release.py": b'VERSION = "fictive"\n',
            "frontend/dist/assets/index-fictif.js": b"export {}\n",
            "tests/test_fictif.py": b"def test_fake(): pass\n",
            "scripts/package_code.py": b"\n"}
    sentinels = ["Copies/sentinelle.pdf", "PAP/sentinelle.pdf", "backend/temp/data.sqlite3",
                 "frontend/src/scan-prive.pdf", "frontend/dist/trace.csv", "tests/hors-fixture.txt",
                 "demo/eleves-reels.csv", "docs/preuves/secrete.json", ".env"]
    manifest = tmp_path / "software.sha256"
    for asset, content in {**code, **dict.fromkeys(sentinels, b"PRIVATE_FAKE")}.items():
        location = source / asset
        location.parent.mkdir(parents=True, exist_ok=True)
        location.write_bytes(content)
    manifest.write_text("".join(f"{hashlib.sha256(blob).hexdigest()}  {name}\n" for name, blob in code.items()))
    for name in ("candidate", "test-instance", "bundler-input"):
        staged = tmp_path / name
        result = command(source, manifest, staged)
        assert result.returncode == 0, result.stderr
        assert {p.relative_to(staged).as_posix() for p in staged.rglob("*") if p.is_file()} == set(code)
    archive = tmp_path / "programme.tar.gz"
    result = command(source, manifest, archive, "archive")
    assert result.returncode == 0, result.stderr
    with tarfile.open(archive) as file:
        assert set(file.getnames()) == set(code)


def test_authorized_name_cannot_be_symlink_hardlink_or_unverified(tmp_path):
    source = tmp_path / "repository"
    (source / "backend/atelier").mkdir(parents=True)
    private = source / "Copies"
    private.mkdir()
    sentinel = private / "sentinelle.txt"
    sentinel.write_text("PRIVATE_FAKE")
    manifest = tmp_path / "software.sha256"
    asset = "backend/atelier/release.py"
    manifest.write_text(f"{hashlib.sha256(sentinel.read_bytes()).hexdigest()}  {asset}\n")
    for kind in ("symlink", "hardlink", "modified"):
        destination = source / asset
        if kind == "symlink":
            destination.symlink_to(sentinel)
        elif kind == "hardlink":
            os.link(sentinel, destination)
        else:
            destination.write_text("edited after manifest")
        target = tmp_path / kind
        assert command(source, manifest, target).returncode != 0
        assert not target.exists()
        destination.unlink()
    manifest.write_text(f"{hashlib.sha256(sentinel.read_bytes()).hexdigest()}  Copies/sentinelle.txt\n")
    assert command(source, manifest, tmp_path / "listed", "archive").returncode != 0
    assert not (tmp_path / "listed").exists()
