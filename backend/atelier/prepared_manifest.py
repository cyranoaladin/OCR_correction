"""Contrat v1 avec la zone privée détenue par le préparateur."""

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from .documents import DocumentError


OPAQUE = r"^[A-Za-z0-9_.:-]{1,120}$"
SHA256 = r"^[a-f0-9]{64}$"
MAX_MANIFEST = 2 * 1024**2
MAX_ORIGINAL = 512 * 1024**2
Identifier = Annotated[str, StringConstraints(pattern=OPAQUE)]
Digest = Annotated[str, StringConstraints(pattern=SHA256)]
Line = Annotated[str, StringConstraints(min_length=1, max_length=240)]
Angle = Literal[0, 90, 180, 270]
Box = Annotated[list[Annotated[float, Field(allow_inf_nan=False)]], Field(min_length=4, max_length=4)]


class Document(BaseModel):
    chemin_relatif: str = Field(min_length=1, max_length=320)
    sha256: Digest
    taille_octets: int = Field(ge=1, le=MAX_ORIGINAL)


class RosterList(Document):
    roster_id: Identifier
    groupe_id: Line
    effectif: int = Field(ge=1, le=5000)
    role: Literal["liste_groupe"]


class Original(Document):
    source_id: Identifier
    nom_original_prive: Line
    nombre_pages: int = Field(ge=1, le=400)
    role: Literal["scan_original"]


class Location(BaseModel):
    source_id: Identifier
    page_source: int = Field(ge=1, le=400)
    recadrage_pt: Box
    placement_a4_pt: Box
    rotation_source_pdf_horaire_deg: Angle
    rotation_apres_affichage_horaire_deg: Angle
    moitie: Literal["G", "D"]


class Page(Location):
    page_derivee: int = Field(ge=1, le=100)
    etat_zone: Literal["avec_contenu", "vierge", "annexe", "continuation"]


class Omission(Location):
    motif: Literal["sans_reponse", "zone_sans_feuille", "scan_alternatif_conserve"]


class Identity(BaseModel):
    etat: Literal["propose", "confirme_preparation", "a_revoir"]
    roster_id: Identifier
    student_id_propose: Line | None = None
    student_id_confirme: Line | None = None
    student_id_atelier: None = None
    ligne_donnees: int | None = Field(default=None, ge=1)


class PreparedCopy(Document):
    copy_id: Identifier
    version_derive: int = Field(ge=1)
    nombre_pages: int = Field(ge=1, le=100)
    role: Literal["copie_preparee"]
    etat: Literal["pret", "a_revoir"]
    affectation: Identity
    pages_ordonnees: list[Page] = Field(min_length=1, max_length=100)
    zones_non_incluses: list[Omission] = Field(max_length=400)
    decisions: list[str] = Field(max_length=100)


class ValidatedBy(BaseModel):
    auteur: Line
    date_utc: Line
    portee: Line


class Manifest(BaseModel):
    schema_name: Literal["atelier.copies_preparees"] = Field(alias="schema")
    lot_id: Identifier
    version_manifeste: int = Field(ge=1)
    espace_noms: Identifier
    etat: Literal["pret"]
    annee_scolaire: str = Field(pattern=r"^\d{4}-\d{4}$")
    groupe_propose: Line
    evaluation_proposee: dict[str, str | None]
    validation: ValidatedBy
    convention_pages: dict
    sources: list[Original] = Field(min_length=1, max_length=50)
    copies: list[PreparedCopy] = Field(min_length=1, max_length=400)


class LotLink(BaseModel):
    lot_id: Identifier
    version_manifeste: int = Field(ge=1)
    etat: Literal["pret"]
    manifeste_relatif: str = Field(min_length=1, max_length=320)
    sha256: Digest
    taille_octets: int = Field(ge=1, le=MAX_MANIFEST)


class Delivery(BaseModel):
    schema_name: Literal["atelier.remise_copies"] = Field(alias="schema")
    version_manifeste: Literal[1]
    etat: Literal["pret"]
    espace_noms: Identifier
    lots: list[LotLink] = Field(max_length=100)
    referentiels: list[RosterList] = Field(default_factory=list, max_length=100)


@contextmanager
def private_file(root, relative):
    parts = PurePosixPath(relative)
    if parts.is_absolute() or ".." in parts.parts or not parts.parts or parts.as_posix() != relative or "\\" in relative:
        raise DocumentError("Chemin de remise non autorisé.")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    descriptor = os.open(root, flags)
    try:
        for part in parts.parts[:-1]:
            nested = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = nested
        with os.fdopen(os.open(parts.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor), "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise DocumentError("La remise doit contenir des fichiers ordinaires appartenant à la session.")
            yield file, info
    finally:
        os.close(descriptor)


class IntakeConfig(BaseModel):
    root: str = Field(min_length=1, max_length=512)
    workspace: int = Field(ge=1)
    files_root: str | None = Field(default=None, min_length=1, max_length=512)


@dataclass(frozen=True)
class IntakePaths:
    metadata: Path
    files: Path
    stamp: str

    @property
    def separated(self):
        return self.metadata != self.files


def intake_settings(store=None):
    if value := os.environ.get("ATELIER_INTAKE"):
        target = os.environ.get("ATELIER_INTAKE_WORKSPACE", "")
        if not target.isascii() or not target.isdecimal() or len(target) > 12 or int(target) < 1:
            raise DocumentError("Configurez explicitement l’espace de destination de cette remise.")
        return IntakeConfig(root=value, workspace=int(target), files_root=os.environ.get("ATELIER_INTAKE_FILES") or None)
    if store is not None:
        try:
            with private_file(store.config, "reception.json") as (file, info):
                if stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > 4096:
                    raise DocumentError("La configuration de remise doit rester privée.")
                return IntakeConfig.model_validate_json(file.read(4097))
        except FileNotFoundError:
            return None
        except (OSError, ValidationError):
            raise DocumentError("La configuration de remise locale est invalide.") from None
    return None


def private_root(value, store):
    root = Path(value).expanduser().absolute()
    try:
        info = root.lstat()
    except OSError:
        raise DocumentError("Une zone configurée de la remise est indisponible.") from None
    if (root.resolve() != root or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077 or (store is not None and
            (root.is_relative_to(store.root.resolve()) or store.root.resolve().is_relative_to(root)))):
        raise DocumentError("La remise exige des dossiers privés distincts des données administrées.")
    return root, (info.st_dev, info.st_ino)


def intake_paths(store=None):
    configuration = intake_settings(store)
    if configuration is None:
        return None
    metadata, metadata_id = private_root(configuration.root, store)
    if configuration.files_root:
        files, files_id = private_root(configuration.files_root, store)
        if files.is_relative_to(metadata) or metadata.is_relative_to(files):
            raise DocumentError("La racine de métadonnées et la racine canonique doivent être distinctes.")
    else:
        files, files_id = metadata, metadata_id
    stamp = sha256(repr((metadata, metadata_id, files, files_id, configuration.workspace)).encode()).hexdigest()
    return IntakePaths(metadata, files, stamp)


def unique_by(entries, attribute):
    index = {getattr(item, attribute): item for item in entries}
    if len(index) != len(entries):
        raise DocumentError("Identifiant ou version répété dans la remise.")
    return index


def delivery(root):
    try:
        with private_file(root, "remise-v1.json") as (file, info):
            if info.st_size > MAX_MANIFEST:
                raise DocumentError("Index de remise hors limite.")
            return Delivery.model_validate_json(file.read(MAX_MANIFEST + 1))
    except (OSError, ValidationError):
        raise DocumentError("Index de remise absent, non finalisé ou invalide.") from None


def load_lot(root, identifier, *, separated=False):
    index = delivery(root)
    reference = unique_by(index.lots, "lot_id").get(identifier)
    if reference is None:
        raise DocumentError("Ce lot ne figure pas dans la remise publiée.")
    path = PurePosixPath(reference.manifeste_relatif)
    if (len(path.parts) != 4 or path.parts[0] != "lots" or path.parts[2] != "manifestes"
            or path.as_posix() != reference.manifeste_relatif or path.suffix != ".json"):
        raise DocumentError("Emplacement de manifeste interdit.")
    try:
        with private_file(root, path.as_posix()) as (file, info):
            if info.st_size != reference.taille_octets:
                raise DocumentError("Taille du manifeste différente de l’index publié.")
            raw = file.read(MAX_MANIFEST + 1)
        if sha256(raw).hexdigest() != reference.sha256:
            raise DocumentError("Empreinte du manifeste différente de l’index publié.")
        lot = Manifest.model_validate_json(raw)
    except (OSError, ValidationError):
        raise DocumentError("Manifeste de lot absent ou invalide.") from None
    if (lot.lot_id != identifier or lot.espace_noms != index.espace_noms
            or lot.version_manifeste != reference.version_manifeste):
        raise DocumentError("Identité ou version du lot différente de l’index publié.")
    sources = unique_by(lot.sources, "source_id")
    unique_by(lot.copies, "copy_id")
    for role, objects in (("originaux", lot.sources), ("copies_preparees", lot.copies)):
        unique_by(objects, "chemin_relatif")
        for item in objects:
            asset_path = PurePosixPath(item.chemin_relatif)
            if separated:
                role_path = (len(asset_path.parts) == 1 if role == "originaux" else
                             len(asset_path.parts) == 4 and asset_path.parts[:2] == ("output", "pdf"))
            else:
                role_path = len(asset_path.parts) == 2 and asset_path.parts[0] == role
            if (not role_path or asset_path.is_absolute() or ".." in asset_path.parts
                    or asset_path.suffix.lower() != ".pdf" or asset_path.as_posix() != item.chemin_relatif
                    or "\\" in item.chemin_relatif):
                raise DocumentError("Emplacement de PDF de remise non autorisé.")
    for item in lot.copies:
        if [page.page_derivee for page in item.pages_ordonnees] != list(range(1, item.nombre_pages + 1)):
            raise DocumentError("La suite de pages dérivées du manifeste est incomplète ou mal ordonnée.")
        locations = set()
        for region in [*item.pages_ordonnees, *item.zones_non_incluses]:
            source = sources.get(region.source_id)
            locator = (region.source_id, region.page_source, tuple(region.recadrage_pt))
            if source is None or region.page_source > source.nombre_pages or locator in locations:
                raise DocumentError("Un repère d’origine est manquant, hors limites ou répété dans une copie.")
            locations.add(locator)
    return lot, reference.sha256, PurePosixPath() if separated else PurePosixPath(*path.parts[:2])


def validate_source_bytes(root, base, asset, staged, check_pending):
    location = staged / asset.sha256
    temporary = staged / f".checking-{asset.sha256}"
    hasher = sha256()
    remaining = asset.taille_octets
    try:
        with private_file(root, (base / asset.chemin_relatif).as_posix()) as (source, info), temporary.open("xb") as file:
            if info.st_size != remaining:
                raise DocumentError("Un PDF de la remise a une taille différente du manifeste.")
            while remaining:
                check_pending()
                content = source.read(min(4 * 1024**2, remaining))
                if not content:
                    raise DocumentError("Un PDF de la remise est incomplet.")
                hasher.update(content)
                file.write(content)
                remaining -= len(content)
            if source.read(1) or hasher.hexdigest() != asset.sha256:
                raise DocumentError("L’empreinte d’un PDF a changé depuis la remise.")
            file.flush()
            os.fsync(file.fileno())
        try:
            location.hardlink_to(temporary)
        except FileExistsError:
            pass
    except OSError:
        raise DocumentError("Un PDF déclaré dans la remise est inaccessible ou ne peut être préparé.") from None
    finally:
        temporary.unlink(missing_ok=True)
    return location


def pdf_pages(path):
    command = ["bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
               "--cap-drop", "ALL", "--clearenv", "--setenv", "LC_ALL", "C",
               "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
               "--dev", "/dev", "--ro-bind", str(path), "/document.pdf",
               "--", "/usr/bin/prlimit", "--as=1073741824", "--cpu=30", "--core=0",
               "/usr/bin/pdfinfo", "/document.pdf"]
    try:
        result = subprocess.run(command, capture_output=True, check=True, timeout=35)
        counted = re.search(rb"(?m)^Pages:\s+(\d+)\s*$", result.stdout)
        if counted:
            return int(counted.group(1))
    except (OSError, subprocess.SubprocessError):
        pass
    raise DocumentError("Le nombre de pages d’un original n’est pas vérifiable dans l’espace isolé.")
