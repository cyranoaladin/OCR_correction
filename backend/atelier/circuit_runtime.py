"""Charge les modules du poste enseignant depuis la même version que l’Atelier."""

import importlib
import fcntl
import os
import sys
from contextlib import contextmanager
from pathlib import Path


DOSSIER_CIRCUIT = Path(__file__).resolve().parents[2] / "circuit"
if str(DOSSIER_CIRCUIT) not in sys.path:
    sys.path.insert(0, str(DOSSIER_CIRCUIT))


def charger_module(nom):
    return importlib.import_module(nom)


def charger_circuit(store, identifier, base, *, horloge=None):
    """Construire un lecteur/écrivain lié au coffre de cette installation Atelier."""
    from .circuit_integrite import AncrageCircuit

    modele = charger_module("modele")
    identite = charger_module("initialiser").lire_identite(base)
    if identite is None:
        raise modele.Refus("Identité de l’évaluation indisponible pour l’ancrage du journal.")
    ancrage = AncrageCircuit(store.config, identifier, identite["evaluation_id"])
    circuit = modele.Circuit(base, horloge=horloge, ancrage=ancrage)
    circuit.initialiser_ancre()
    return circuit


@contextmanager
def verrou_espace(store, *, exclusif=False):
    fichier = store.root / ".verrou_circuits"
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(fichier, flags, 0o600), "rb+") as flux:
        fcntl.flock(flux, fcntl.LOCK_EX if exclusif else fcntl.LOCK_SH)
        yield
