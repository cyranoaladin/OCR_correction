#!/usr/bin/env python3
"""Page locale du professeur pour le circuit « enseignant d'abord ».

Usage : python circuit/app.py <dossier de l'évaluation> [--port 8790]
Elle n'écoute que sur 127.0.0.1. La correction par l'IA, faite par la chaîne habituelle, transmet les images des copies à un service extérieur.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from bisect import bisect_left
from collections import Counter
from datetime import datetime
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from unicodedata import combining, normalize
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, send_file, session, url_for
from PIL import Image
from werkzeug.middleware.proxy_fix import ProxyFix

sys.path.insert(0, str(Path(__file__).parent))
from classe import installer_statistiques  # noqa: E402
from edition import installer_edition  # noqa: E402
from initialiser import lire_identite, valider_bareme  # noqa: E402
from modele import COPIE, Alteration, BrouillonPerime, Circuit, Refus, empreinte, lire_json  # noqa: E402
from restitution import installer_restitution  # noqa: E402
from retouches import lecture_retours  # noqa: E402
from revue import installer_revue  # noqa: E402
from scan_image import CACHE_PRIVE, etag_scan, vignette_jpeg  # noqa: E402

IMAGE = re.compile(r"^p\d{2}_vue\.jpg$")
ETATS = {
    "a_noter": ("à noter", "Noter la copie", "copie"),
    "brouillon": ("saisie en cours", "Reprendre la saisie", "copie"),
    "attente_ia": ("notée et verrouillée, vérification IA à faire", "Voir la notation", "copie"),
    "verification_disponible": ("vérification IA disponible", "Confronter les corrections", "copie"),
    "verification_refusee": ("vérification IA refusée", "Voir le motif", "copie"),
    "arbitrage": ("hausses proposées par l’IA à décider", "Arbitrer les hausses", "arbitrage"),
    "bilan_a_relire": ("bilan à relire", "Relire le bilan", "bilan"),
    "revision_a_valider": ("révision à valider", "Relire la révision", "bilan"),
    "bilan_valide": ("bilan validé", "Voir le bilan", "bilan"),
    "alteree": ("Copie altérée", "Examiner la copie", "copie"),
    "illisible": ("Copie illisible", "Voir le problème de lecture", "copie"),
}
ETATS_VERIFICATION = {"attente": "attente_ia", "disponible": "verification_disponible", "refusee": "verification_refusee"}
ETAPES_TABLEAU = (
    ("Notation", ("a_noter", "brouillon")),
    ("Vérification IA", ("attente_ia", "verification_disponible", "verification_refusee")),
    ("Arbitrage", ("arbitrage",)),
    ("Bilan", ("bilan_a_relire", "revision_a_valider", "bilan_valide")),
    ("Intégrité", ("alteree", "illisible")),
)
ROUTES_FILE = {
    "liste", "toutes_les_copies", "reprendre_copie", "copie", "saisie", "brouillon",
    "confirmation_verrouillage", "verrouiller", "verifier", "arbitrage",
    "arbitrer", "annuler_arbitrage", "annuler_confrontation", "renoncer_verification", "bilan",
    "valider_bilan", "harmonisation", "annuler_harmonisation", "revue_classe", "statistiques_classe", "apercu_eleve", "modifier_retours",
}


def _normaliser_recherche(valeur):
    texte = valeur.casefold().replace("œ", "oe").replace("æ", "ae").replace("’", "'")
    return "".join(c for c in normalize("NFKD", texte) if not combining(c))


def creer_app(base, horloge=None, demo=False, *, controle_bareme=False, controle_identite=False,
              secret_session=None, atelier_id=None, atelier_port=None, eleves_tableau=None, circuit=None):
    """demo=True : démonstration publique en lecture seule, derrière Nginx (préfixe /correction-demo)."""
    base = Path(base).resolve()
    if controle_identite and lire_identite(base) is None:
        raise Refus("Ce dossier n’a pas d’identité d’évaluation. "
                    "Créez un dossier neuf avec circuit/initialiser.py et le barème de l’évaluation.")
    if controle_bareme:
        valider_bareme(lire_json(base / "00_references" / "bareme_valide.json"))
    circuit = circuit or Circuit(base, horloge=horloge)
    pas = Fraction(str(circuit.bareme["unite_en_points"]))
    app = Flask(__name__, template_folder=str(Path(__file__).parent / "templates"), static_folder=str(Path(__file__).parent / "static"))
    hotes = ("127.0.0.1", "localhost", "labomaths.tn") if demo else ("127.0.0.1", "localhost")
    if demo:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=0, x_prefix=1)
        app.config.update(SESSION_COOKIE_SECURE=True)
    app.config["CIRCUIT_DEMO"] = demo
    bareme_questions = {question["id"]: question for question in circuit.bareme["questions"]}
    repere_evaluation = circuit.identite["evaluation_id"] if circuit.identite else str(base)
    reprise_evaluation = None if demo else empreinte({"evaluation": repere_evaluation})

    def file_choisie():
        valeur = request.args.get("etat", "")
        return valeur if valeur in ETATS or valeur == "toutes" else ""

    @app.context_processor
    def mode():
        return {"demo": demo, "bareme_questions": bareme_questions, "file_active": file_choisie(),
                "reprise_evaluation": reprise_evaluation, "atelier_id": atelier_id}

    @app.url_defaults
    def conserver_file(endpoint, values):
        if not demo and endpoint in ROUTES_FILE and "etat" not in values:
            file = file_choisie()
            if file:
                values["etat"] = file

    app.secret_key = secrets.token_hex(32) if secret_session is None else secret_session
    app.config.update(SESSION_COOKIE_SAMESITE="Strict", MAX_CONTENT_LENGTH=64 * 1024)
    if atelier_id is not None:
        app.config.update(SESSION_COOKIE_NAME=f"circuit_enseignant_{atelier_port}", SESSION_COOKIE_PATH=f"/circuit/{atelier_id}")

    def noms():
        f = base / "prive" / "correspondance.json"
        try:
            valeurs = json.loads(f.read_text(encoding="utf-8"))["copies"]
            if not isinstance(valeurs, dict) or any(not isinstance(v, dict) or not isinstance(v.get("nom", ""), str)
                                                   for v in valeurs.values()):
                raise ValueError("Liste de copies invalide")
            return {k: v.get("nom", "") for k, v in valeurs.items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            g.correspondance_invalide = True
            return {}

    def copies():
        d = base / "01_pages"
        return sorted(p.name for p in d.iterdir() if p.is_dir() and COPIE.fullmatch(p.name)) if d.exists() else []

    def copie_ou_404(copie):
        if copie not in copies():
            abort(404)
        return copie

    def csrf():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    @app.before_request
    def verifier_hote_et_csrf():
        # Contre le « DNS rebinding » : seule une adresse locale peut piloter la page.
        if request.host.split(":")[0] not in hotes:
            abort(400)
        if demo and request.method != "GET" and request.method != "HEAD":
            abort(403)
        if request.method == "POST":
            fourni = (request.headers.get("X-Circuit-CSRF", "") if request.endpoint == "brouillon" and request.is_json
                      else request.form.get("csrf", ""))
            attendu = session.get("csrf", "")
            if not fourni or not attendu or not hmac.compare_digest(fourni.encode(), attendu.encode()):
                abort(400)

    @app.errorhandler(Refus)
    def refus(e):
        return render_template("refus.html", message=str(e), copie=None), 409

    @app.after_request
    def entetes(r):
        image_privee = request.endpoint == "page" and r.status_code in (200, 206, 304)
        r.headers["Cache-Control"] = CACHE_PRIVE if image_privee else "no-store"
        r.headers["X-Frame-Options"] = "DENY"
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["X-Robots-Tag"] = "noindex, nofollow"
        r.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
                                                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        return r

    pts = lambda u: f"{float(pas * u):g}".replace(".", ",")
    app.jinja_env.filters["pts"] = pts
    app.jinja_env.filters["libelle_points"] = lambda u: f"{pts(u)} {'point' if pas * u < 2 else 'points'}"
    app.jinja_env.filters["note"] = lambda x: f"{x:.2f}".replace(".", ",")
    try:
        fuseau = ZoneInfo(os.environ.get("ATELIER_TZ", "Africa/Tunis"))
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise Refus("Le fuseau ATELIER_TZ est inconnu. Indiquez un fuseau IANA, par exemple Africa/Tunis.") from e
    app.jinja_env.filters["jour"] = lambda iso: datetime.fromisoformat(iso).astimezone(fuseau).strftime("%d/%m/%Y")

    def pages_copie(copie):
        return sorted(p.name for p in (base / "01_pages" / copie).iterdir()
                      if IMAGE.fullmatch(p.name) and p.is_file() and not p.is_symlink())

    def identification(copie):
        return {"copie": copie, "nom": noms().get(copie, ""), "pages": pages_copie(copie), "csrf": csrf(),
                "navigation": None if demo else navigation_copie(copie),
                "motif_renoncement": circuit.motif_renoncement(copie)}

    def hausses_ouvertes(confrontation, decisions):
        return {q for q, v in confrontation["questions"].items() if v["nature"] == "hausse_proposee" and q not in decisions}

    def etat(copie, code, *, cause=None, note=None, en_attente=0, provisoire=False):
        libelle, action, destination = ETATS[code]
        return {"code": code, "etat": libelle, "cause": cause, "note": note, "en_attente": en_attente, "provisoire": provisoire,
                "action_libelle": action, "action_url": url_for(destination, copie=copie)}

    def etat_bilan(lecture):
        if lecture["trace"]["validation_bilan"]:
            return "bilan_valide"
        return "revision_a_valider" if lecture["deja_valide"] else "bilan_a_relire"

    def etat_copie(copie):
        try:
            if orphelins := circuit._fichiers_sans_trace(circuit._entrees(), copie):
                raise Alteration("; ".join(orphelins))
            s = circuit.saisie(copie)
            if s is None:
                return etat(copie, "a_noter")
            if not circuit.est_verrouillee(copie):
                return etat(copie, "brouillon")
            note_professeur = {"note_sur_20": circuit._sur_20(sum(s["points"].values()))}
            confrontation = circuit.confrontation(copie)
            if confrontation is None:
                verification = circuit.etat_verification(copie)
                return {**etat(copie, ETATS_VERIFICATION[verification["code"]], cause=verification["cause"],
                               note=note_professeur, provisoire=True),
                        "revision_verification": verification.get("revision")}
            ouvertes = hausses_ouvertes(confrontation, circuit.arbitrages(copie))
            if ouvertes:
                return etat(copie, "arbitrage", en_attente=len(ouvertes), note=note_professeur, provisoire=True)
            lecture = circuit.lecture_bilan(copie)
            validee = lecture["trace"]["complet"]
            note = lecture["note"] if eleves_tableau is None or validee else note_professeur
            return etat(copie, etat_bilan(lecture), note=note, cause=lecture["erreur_bilan"], provisoire=not validee)
        except Alteration as e:
            return etat(copie, "alteree", cause=str(e))
        except Refus as e:
            return etat(copie, "illisible", cause=str(e))

    def tableau():
        recherche_locale = not demo and eleves_tableau is not None
        noms_copies = eleves_tableau() if recherche_locale else noms()
        journal = circuit.verifier_chaine_journal()
        codes = copies()
        requete = "" if demo or recherche_locale else session.get("recherche_copies", "")
        mots = _normaliser_recherche(requete).split()
        lignes = []
        for code in codes:
            nom = noms_copies.get(code) or ""
            if mots:
                cible = _normaliser_recherche(f"{code} {nom}")
                if any(mot not in cible for mot in mots):
                    continue
            ligne = {"copie": code, "nom": nom, **etat_copie(code)}
            if journal:
                ligne["action_url"] = None
            lignes.append(ligne)
        comptes = Counter(ligne["code"] for ligne in lignes)
        nombre_correspondances = len(lignes)
        filtre = file_choisie()
        filtre = filtre if filtre in ETATS else ""
        ancre_resultats = "file-copies" if requete else None
        filtres = [{"code": "", "libelle": "Tous les états", "compte": nombre_correspondances,
                    "url": url_for(request.endpoint, etat=None if demo else "toutes", _anchor=ancre_resultats)}]
        filtres.extend({"code": code, "libelle": libelle, "compte": comptes[code],
                        "url": url_for(request.endpoint, etat=code, _anchor=ancre_resultats)}
                       for code, (libelle, _, _) in ETATS.items())
        options = {option["code"]: option for option in filtres}
        etapes = []
        for libelle, codes_etape in ETAPES_TABLEAU:
            choix = [options[code] for code in codes_etape
                     if code not in ("alteree", "illisible") or comptes[code] or filtre == code]
            if choix:
                etapes.append({"libelle": libelle, "options": choix, "compte": sum(option["compte"] for option in choix)})
        if filtre:
            lignes = [ligne for ligne in lignes if ligne["code"] == filtre]
        return {
            "lignes": lignes, "journal": journal, "total": len(codes), "filtres": filtres, "filtre": filtre,
            "etapes": etapes, "codes_reprise": [] if journal else codes, "restaurer_file": "etat" not in request.args,
            "titre_evaluation": circuit.bareme.get("titre", ""), "requete": requete,
            "nombre_correspondances": nombre_correspondances, "recherche_locale": recherche_locale,
            "url_recherche": url_for(request.endpoint, etat=file_choisie() or "toutes", _anchor="file-copies"),
            "csrf_recherche": csrf() if not demo and not recherche_locale else None,
        }

    def navigation_copie(copie):
        file = file_choisie()
        retour = url_for("toutes_les_copies")
        if circuit.verifier_chaine_journal():
            return {"retour": retour, "precedente": None, "suivante": None, "position": None, "total": 0}
        codes = copies()
        etats = {}
        if file in ETATS:
            etats = {code: etat_copie(code) for code in codes}
            codes = [code for code in codes if etats[code]["code"] == file]
        position = bisect_left(codes, copie)
        courante = position < len(codes) and codes[position] == copie

        def voisine(index):
            if not 0 <= index < len(codes):
                return None
            code = codes[index]
            return {"copie": code, **(etats[code] if code in etats else etat_copie(code))}

        return {
            "retour": retour, "precedente": voisine(position - 1), "suivante": voisine(position + int(courante)),
            "position": position + 1 if courante else None, "total": len(codes),
        }

    @app.get("/reprendre/<copie>")
    def reprendre_copie(copie):
        if demo:
            abort(404)
        copie_ou_404(copie)
        if circuit.verifier_chaine_journal():
            raise Refus("Vérifiez le journal avant de reprendre la correction.")
        return redirect(etat_copie(copie)["action_url"])

    @app.route("/", methods=["GET", "POST"])
    def liste():
        if demo:
            # Un seul lien à donner au public : l'accueil explique la démarche et mène à chaque copie.
            return render_template("demarche.html", **tableau())
        return liste_tableau()

    @app.route("/copies", methods=["GET", "POST"])
    def toutes_les_copies():
        return liste_tableau()

    def liste_tableau():
        if request.method == "POST":
            if eleves_tableau is not None:
                abort(405)
            requete = request.form.get("q", "").strip()[:120]
            if requete and "effacer" not in request.form:
                session["recherche_copies"] = requete
            else:
                session.pop("recherche_copies", None)
            return redirect(url_for(request.endpoint, etat=file_choisie() or "toutes", _anchor="file-copies"), code=303)
        if "q" in request.args:
            return redirect(url_for(request.endpoint), code=303)
        return render_template("liste.html", **tableau())

    @app.get("/demarche")
    def demarche():
        if demo:
            return redirect(url_for("liste"), code=301)
        return render_template("demarche.html")

    @app.get("/copie/<copie>")
    def copie(copie):
        return vue_copie(copie_ou_404(copie))

    def heure_brouillon(saisie):
        if saisie and saisie.get("enregistree_le"):
            try:
                return datetime.fromisoformat(saisie["enregistree_le"]).astimezone(fuseau).strftime("%H h %M")
            except (TypeError, ValueError):
                return None
        return None

    def vue_copie(copie, *, valeurs=None, commentaires=None, erreurs=None, points_soumis=None, conflit=None, revision=None):
        saisie = circuit.saisie(copie)
        a_corriger = (saisie or {}).get("a_corriger", {})
        points = {q: u for q, u in (saisie or {}).get("points", {}).items() if q not in a_corriger}
        if points_soumis is not None:
            points = points_soumis
        if valeurs is None:
            valeurs = {**{q: pts(u) for q, u in points.items()}, **a_corriger}
        if commentaires is None:
            commentaires = (saisie or {}).get("commentaires", {})
        if erreurs is None:
            erreurs = {q: diagnostic(brut, circuit.questions[q])[1] for q, brut in a_corriger.items()}
        return render_template(
            "copie.html", **identification(copie), saisie=saisie,
            verrouillee=circuit.est_verrouillee(copie), questions=circuit.questions,
            confrontation=circuit.confrontation(copie), etat=etat_copie(copie),
            circuit_autonome=circuit.identite is not None,
            renoncement_possible=not demo and circuit.peut_renoncer_verification(copie),
            valeurs=valeurs, commentaires=commentaires, erreurs=erreurs, conflit=conflit,
            revision_brouillon=empreinte(saisie) if revision is None else revision, brouillon_modifie=bool(conflit),
            renseignees=len(points), total_unites=sum(points.values()),
            maximum_unites=circuit.max_unites, pas_points=float(pas), pas_exact=str(pas),
            heure_enregistrement=heure_brouillon(saisie),
        )

    @app.get("/page/<copie>/<fichier>")
    def page(copie, fichier):
        copie_ou_404(copie)
        if not IMAGE.fullmatch(fichier):
            abort(404)
        f = base / "01_pages" / copie / fichier
        if f.parent.is_symlink() or f.is_symlink() or not f.is_file():
            abort(404)
        largeur = request.args.get("w")
        if largeur not in (None, "1600"):
            abort(400)
        try:
            contenu = f.read_bytes()
        except FileNotFoundError:
            abort(404)
        tag = etag_scan(hashlib.sha256(contenu).hexdigest(), largeur is not None)
        if request.if_none_match.contains_weak(tag):
            r = app.response_class(status=304)
            r.set_etag(tag)
            return r
        if largeur is not None:
            try:
                contenu = vignette_jpeg(contenu)
            except (OSError, Image.DecompressionBombError):
                abort(422, "Ce scan ne peut pas être affiché en vignette.")
        return send_file(BytesIO(contenu), mimetype="image/jpeg", etag=tag, conditional=True)

    def unites(brut, maximum):
        try:
            v = Fraction(brut.strip().replace(",", ".")) / pas
        except (ValueError, ZeroDivisionError):
            raise Refus("Saisissez un nombre, par exemple 1,25.") from None
        if v.denominator != 1 or not 0 <= v <= maximum:
            raise Refus(f"Saisissez de 0 à {pts(maximum)} par pas de {pts(1)}.")
        return int(v)

    def diagnostic(brut, maximum):
        try:
            return unites(brut, maximum), None
        except Refus as erreur:
            return None, str(erreur)

    def lire_saisie(valeurs, *, preparer=False):
        points, erreurs, a_corriger = {}, {}, {}
        for q, brut in valeurs.items():
            if brut.strip():
                valeur, erreur = diagnostic(brut, circuit.questions[q])
                if erreur:
                    erreurs[q] = erreur
                    a_corriger[q] = brut
                else:
                    points[q] = valeur
            elif preparer:
                erreurs[q] = "Renseignez les points de cette question avant le verrouillage."
        return points, erreurs, a_corriger

    @app.post("/copie/<copie>/saisie")
    def saisie(copie):
        copie_ou_404(copie)
        action = request.form.get("action", "enregistrer")
        if action not in ("enregistrer", "preparer_verrouillage"):
            abort(400)
        valeurs = {q: request.form.get(f"points_{q}", "") for q in circuit.questions}
        commentaires = {q: request.form.get(f"commentaire_{q}", "") for q in circuit.questions}
        points, erreurs, a_corriger = lire_saisie(valeurs, preparer=action == "preparer_verrouillage")
        revision = request.form.get("revision", empreinte(None))
        try:
            circuit.enregistrer_saisie(copie, points, commentaires, revision_attendue=revision, a_corriger=a_corriger)
        except BrouillonPerime as e:
            return vue_copie(copie, valeurs=valeurs, commentaires=commentaires, erreurs=erreurs, points_soumis=points,
                             conflit=str(e), revision=revision), 409
        except Refus as e:
            return render_template("refus.html", copie=copie, message=str(e)), 409
        if erreurs:
            return vue_copie(copie, valeurs=valeurs, commentaires=commentaires, erreurs=erreurs,
                             points_soumis=points), 400 if a_corriger else 409
        suite = "confirmation_verrouillage" if action == "preparer_verrouillage" else "copie"
        return redirect(url_for(suite, copie=copie), code=303)

    @app.post("/copie/<copie>/brouillon")
    def brouillon(copie):
        copie_ou_404(copie)
        if not request.is_json:
            abort(415)
        donnees = request.get_json(silent=True)
        if (not isinstance(donnees, dict) or donnees.keys() != {"revision", "points", "commentaires"}
                or not isinstance(donnees["revision"], str) or not re.fullmatch(r"[a-f0-9]{64}", donnees["revision"])
                or not all(isinstance(donnees[cle], dict) and donnees[cle].keys() == circuit.questions.keys()
                           and all(isinstance(brut, str) for brut in donnees[cle].values())
                           for cle in ("points", "commentaires"))):
            return jsonify(code="brouillon_invalide", message="Le brouillon transmis est incomplet."), 400
        points, erreurs, a_corriger = lire_saisie(donnees["points"])
        try:
            enregistre = circuit.enregistrer_saisie(copie, points, donnees["commentaires"],
                                                   revision_attendue=donnees["revision"], a_corriger=a_corriger)
        except BrouillonPerime as e:
            return jsonify(code="brouillon_perime", message=str(e), url_courante=url_for("copie", copie=copie)), 409
        except Refus as e:
            return jsonify(code="ecriture_refusee", message=str(e)), 409
        return jsonify(revision=empreinte(enregistre), enregistree_le=enregistre["enregistree_le"],
                       heure_enregistrement=heure_brouillon(enregistre), erreurs=erreurs)

    def etape(fonction, copie, suite, *args, ancre=None, **mots_cles):
        try:
            fonction(copie, *args, **mots_cles)
        except Refus as e:
            return render_template("refus.html", message=str(e), copie=copie), 409
        return redirect(url_for(suite, copie=copie, _anchor=ancre), code=303)

    @app.get("/copie/<copie>/confirmation-verrouillage")
    def confirmation_verrouillage(copie):
        copie_ou_404(copie)
        if demo:
            abort(404)
        saisie = circuit.saisie(copie)
        if circuit.est_verrouillee(copie):
            raise Refus("Cette copie est déjà verrouillée.")
        if not saisie or saisie.get("a_corriger") or set(saisie["points"]) != circuit.questions.keys():
            return render_template("refus.html", copie=copie, message="Complétez la saisie de chaque question avant le verrouillage."), 409
        return render_template(
            "confirmation_verrouillage.html", **identification(copie), saisie=saisie,
            questions=circuit.questions, total_unites=sum(saisie["points"].values()),
            maximum_unites=circuit.max_unites, renseignees=len(saisie["points"]), pas_points=float(pas),
            revision=empreinte(saisie),
        )

    @app.post("/copie/<copie>/verrouiller")
    def verrouiller(copie):
        copie_ou_404(copie)
        revision = request.form.get("revision")
        if not revision:
            return render_template("refus.html", copie=copie, message="Relisez la saisie complète avant de la verrouiller."), 409
        return etape(circuit.verrouiller, copie, "copie", revision)

    @app.get("/copie/<copie>/fiche-verification")
    def fiche_verification(copie):
        if demo:
            abort(404)
        copie_ou_404(copie)
        reponse = jsonify(circuit.fiche_verification(copie))
        reponse.headers["Content-Disposition"] = f'attachment; filename="verification-{copie}.json"'
        return reponse

    @app.post("/copie/<copie>/verifier")
    def verifier(copie):
        return etape(circuit.confronter, copie_ou_404(copie), "arbitrage",
                     revision_attendue=request.form.get("revision_verification", ""))

    @app.post("/copie/<copie>/terminer-sans-verification")
    def renoncer_verification(copie):
        return etape(circuit.renoncer_verification, copie_ou_404(copie), "bilan", request.form.get("motif"))

    @app.get("/copie/<copie>/arbitrage")
    def arbitrage(copie):
        copie_ou_404(copie)
        lecture = circuit.lecture_arbitrage(copie)
        if lecture is None:
            abort(404)
        conf, decisions = lecture["confrontation"], lecture["decisions"]
        if circuit.verification_abandonnee(copie):
            return redirect(url_for("bilan", copie=copie))
        ouvertes = hausses_ouvertes(conf, decisions)
        questions = dict(sorted(conf["questions"].items(), key=lambda item: item[0] not in ouvertes))
        preuve_erreur = None
        try:
            detail = circuit.preuves_confrontees(copie, confrontation=conf)
        except Refus as e:
            detail = dict.fromkeys(questions, ())
            preuve_erreur = str(e)
        return render_template(
            "arbitrage.html", **identification(copie), conf={**conf, "questions": questions}, detail=detail,
            conforme=preuve_erreur is None, preuve_erreur=preuve_erreur, decisions=decisions,
            saisie=lecture["saisie"], valide=lecture["visa_courant_valide"],
            en_attente=len(ouvertes), bilan_disponible=not ouvertes, rectifications=lecture["planchers"],
            revision_confrontation=lecture["revision"], revisions_decisions=lecture["revisions_decisions"],
            revisions_decisions_a_prendre=lecture["revisions_decisions_a_prendre"],
        )

    @app.post("/copie/<copie>/annuler-arbitrage/<question>")
    def annuler_arbitrage(copie, question):
        copie_ou_404(copie)
        revision_confrontation = request.form.get("revision_confrontation")
        revision_decision = request.form.get("revision_decision")
        if not revision_confrontation or not revision_decision:
            return render_template("refus.html", copie=copie, message="Relisez la décision avant de l’annuler."), 409
        return etape(circuit.annuler_arbitrage, copie, "arbitrage", question, request.form.get("motif", ""),
                     revision_confrontation_attendue=revision_confrontation, empreinte_attendue=revision_decision)

    @app.post("/copie/<copie>/annuler-confrontation")
    def annuler_confrontation(copie):
        copie_ou_404(copie)
        revision = request.form.get("revision_confrontation")
        if not revision:
            return render_template("refus.html", copie=copie, message="Relisez la confrontation avant de l’écarter."), 409
        return etape(circuit.annuler_confrontation, copie, "copie", request.form.get("motif", ""), revision_attendue=revision)

    @app.post("/copie/<copie>/arbitrage/<question>")
    def arbitrer(copie, question):
        copie_ou_404(copie)
        decision = request.form.get("decision")
        if decision not in ("accepter", "refuser"):
            abort(400)
        revision = request.form.get("revision_confrontation")
        if not revision:
            return render_template("refus.html", copie=copie, message="Relisez la confrontation avant de décider."), 409
        points = None
        brut = request.form.get("points_acceptes")
        if decision == "accepter" and brut is not None and question in circuit.questions:
            try:
                points = unites(brut, circuit.questions[question])
            except Refus as e:
                return render_template("refus.html", copie=copie, message=str(e)), 409
        return etape(circuit.arbitrer, copie, "arbitrage", question, decision == "accepter", request.form.get("motif", ""),
                     points=points, revision_attendue=revision, revision_question_attendue=request.form.get("revision_question", ""),
                     ancre="decision-suivante" if request.form.get("continuer_arbitrage") == "oui" else None)

    def cibles_harmonisation(codes_copies, question):
        noms_copies = noms()
        lignes = []
        for copie in codes_copies:
            acquis, cause = None, None
            if question in circuit.questions:
                try:
                    acquis = circuit.points_question(copie, question)
                except Refus as e:
                    cause = str(e)
            lignes.append({"copie": copie, "nom": noms_copies.get(copie, ""), "points_acquis": acquis, "cause": cause})
        return lignes

    @app.route("/harmonisation", methods=["GET", "POST"])
    def harmonisation():
        if demo:
            abort(404)
        donnees = request.form if request.method == "POST" else request.args
        source = donnees.get("source", "")
        if source:
            copie_ou_404(source)
        origine = donnees.get("origine", "reexamen")
        question = donnees.get("question", "")
        motif = donnees.get("motif", "")
        codes_copies = copies()
        selection = donnees.getlist("cibles")
        valeurs = {c: donnees.get(f"points_{c}", "") for c in codes_copies}
        apercu, erreur = None, None

        if request.method == "POST":
            action = donnees.get("action")
            if action not in ("apercu", "confirmer"):
                abort(400)
            try:
                if not source or question not in circuit.questions:
                    raise Refus("Choisissez une copie source et une question du barème.")
                if len(set(selection)) != len(selection) or not set(selection).issubset(codes_copies):
                    raise Refus("Sélectionnez des copies de cette évaluation, une seule fois chacune.")
                cibles = {}
                for cible in selection:
                    try:
                        cibles[cible] = unites(valeurs[cible], circuit.questions[question])
                    except Refus as e:
                        raise Refus(f"{cible} · {e}") from None
                if action == "apercu":
                    apercu = circuit.apercu_harmonisation(source, question, cibles, motif, origine=origine)
                else:
                    revision = donnees.get("revision")
                    if not revision:
                        raise Refus("Préparez et relisez l’aperçu avant de confirmer.")
                    confirmation = circuit.confirmer_harmonisation(
                        source, question, cibles, motif, origine=origine, revision_attendue=revision,
                        depassement_confirme=donnees.get("depassement_confirme") == "oui",
                    )
                    relevees = sum(v["credit"] > 0 for v in confirmation["cibles"].values())
                    if relevees:
                        libelle = "copie" if relevees == 1 else "copies"
                        flash(f"Rectification enregistrée pour {relevees} {libelle}.")
                    else:
                        flash("Les points visés sont déjà acquis.")
                    return redirect(etat_copie(source)["action_url"], code=303)
            except Refus as e:
                erreur = str(e)

        return render_template(
            "harmonisation.html", source=source, question=question, origine=origine, motif=motif, questions=circuit.questions,
            copies_cibles=cibles_harmonisation(codes_copies, question), cibles=selection, valeurs=valeurs,
            historique=circuit.harmonisations_source(source) if source else [],
            apercu=apercu, erreur=erreur, pas_points=float(pas), maximum_unites=circuit.max_unites, csrf=csrf(),
        ), 409 if erreur else 200

    @app.post("/harmonisation/annuler")
    def annuler_harmonisation():
        source = copie_ou_404(request.form.get("source", ""))
        evenement = circuit.annuler_harmonisation(source, request.form.get("harmonisation"), request.form.get("motif"))
        flash("Harmonisation annulée. Relisez les bilans des copies concernées.")
        return redirect(url_for("harmonisation", source=source, question=evenement["question"]), code=303)

    @app.get("/copie/<copie>/bilan")
    def bilan(copie):
        copie_ou_404(copie)
        try:
            lecture = circuit.lecture_bilan(copie)
        except Refus as e:
            return render_template("refus.html", message=str(e), copie=copie), 409
        note, bilan = lecture["note"], lecture["bilan"]
        retours = {q["id"]: q.get("retour") for q in (bilan or {}).get("questions", [])}
        questions = [{"id": q, "points": note["points"][q], "maximum": maximum, "retour": retours.get(q)}
                     for q, maximum in circuit.questions.items()]
        retours_manquants = {q["id"]: i for i, q in enumerate(questions, 1) if q["points"] < q["maximum"]
                             and not (isinstance(q["retour"], str) and q["retour"].strip())}
        erreur = lecture["erreur_bilan"]
        bilan_reparable = False
        if erreur and not demo:
            try:
                edition = lecture_retours(circuit, copie)
            except Refus:
                pass
            else:
                bilan_reparable = (edition["empreinte_bilan"], edition["revision_note"]) == (
                    lecture["empreinte_bilan"], lecture["revision_note"])
        return render_template(
            "bilan.html", **identification(copie), note=note, bilan=bilan, trace=lecture["trace"],
            empreinte_journal=lecture["empreinte_journal"],
            questions_bilan=questions, empreinte_bilan=lecture["empreinte_bilan"], revision_notation=lecture["revision_note"],
            retours_manquants=retours_manquants,
            bilan_erreur=erreur, bilan_reparable=bilan_reparable, revision_requise=etat_bilan(lecture) == "revision_a_valider",
        ), 409 if erreur else 200

    @app.post("/copie/<copie>/valider-bilan")
    def valider_bilan(copie):
        copie_ou_404(copie)
        empreinte_bilan = request.form.get("empreinte_bilan")
        revision_notation = request.form.get("revision_notation")
        if not empreinte_bilan or not revision_notation:
            return render_template("refus.html", copie=copie, message="Relisez le bilan et la note avant de valider."), 409
        return etape(circuit.valider_bilan, copie, "bilan", empreinte_attendue=empreinte_bilan, revision_attendue=revision_notation)

    installer_restitution(app, circuit, copie_ou_404, pages_copie)
    installer_revue(app, circuit, copies, eleves_tableau or noms)
    installer_statistiques(app, circuit, copies)
    installer_edition(app, circuit, copie_ou_404, identification)
    return app


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("evaluation")
    a.add_argument("--port", type=int, default=8790)
    o = a.parse_args()
    try:
        application = creer_app(o.evaluation, controle_bareme=True, controle_identite=True)
    except Refus as erreur:
        a.error(str(erreur))
    application.run(host="127.0.0.1", port=o.port)


def demo_wsgi():
    """Point d'entrée gunicorn de la démonstration publique : CIRCUIT_DEMO désigne l'évaluation fictive."""
    return creer_app(os.environ["CIRCUIT_DEMO"], demo=True)


def enseignant_wsgi():
    """Point d'entrée WSGI du poste enseignant, à servir sur l'interface locale."""
    evaluation = os.environ.get("CIRCUIT_EVALUATION")
    if not evaluation:
        raise RuntimeError("Renseignez CIRCUIT_EVALUATION avec le dossier de l’évaluation.")
    return creer_app(evaluation, controle_bareme=True, controle_identite=True)
