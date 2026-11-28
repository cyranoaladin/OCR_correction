"""Montage du poste enseignant sur l’origine locale de l’Atelier."""

import hmac
import os
import secrets
import stat
from functools import lru_cache
from tempfile import NamedTemporaryFile

from a2wsgi import WSGIMiddleware
from fastapi import HTTPException
from werkzeug.wrappers import Response

from .circuit_runtime import charger_circuit, charger_module, verrou_espace
from .circuit_resultats import noms_tableau


def circuit_base(store, identifier):
    from .circuit_preparation import circuit_base as dossier_actif

    return dossier_actif(store, identifier)


def _secret_session(configuration):
    chemin = configuration / "circuit-session"
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        descripteur = os.open(chemin, flags)
    except FileNotFoundError:
        with NamedTemporaryFile(dir=configuration) as provisoire:
            provisoire.write(secrets.token_bytes(32))
            provisoire.flush()
            os.fsync(provisoire.fileno())
            try:
                os.link(provisoire.name, chemin)
            except FileExistsError:
                pass
        descripteur = os.open(chemin, flags)

    with os.fdopen(descripteur, "rb") as flux:
        info = os.fstat(flux.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size != 32:
            raise OSError("La clé de session du poste doit être un fichier privé valide.")
        return flux.read(32)


def monter_circuit(app, port):
    store = app.state.store

    @lru_cache(maxsize=16)
    def poste(dossier, identifier, identite):
        secret = hmac.digest(_secret_session(store.config), f"{identifier}:{identite}".encode(), "sha256")
        return charger_module("app").creer_app(dossier, controle_bareme=True, controle_identite=True,
                                               secret_session=secret, atelier_id=identifier, atelier_port=port,
                                               eleves_tableau=lambda: noms_tableau(store, identifier),
                                               circuit=charger_circuit(store, identifier, dossier))

    def distribuer(environ, start_response):
        identifier = int(environ["SCRIPT_NAME"].rsplit("/", 1)[-1])
        with verrou_espace(store):
            try:
                dossier = circuit_base(store, identifier)
                identite = charger_module("initialiser").lire_identite(dossier)
                if not identite:
                    raise HTTPException(409, "Identité du poste enseignant indisponible.")
                application = poste(dossier, identifier, identite["evaluation_id"])
            except HTTPException as erreur:
                return Response(str(erreur.detail), status=erreur.status_code, mimetype="text/plain")(environ, start_response)
            except charger_module("modele").Refus as erreur:
                return Response(str(erreur), status=409, mimetype="text/plain")(environ, start_response)
            return application(environ, start_response)

    app.mount("/circuit/{assessment_id:int}", WSGIMiddleware(distribuer), name="poste_enseignant")
