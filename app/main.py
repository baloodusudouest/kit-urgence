"""Kit d'urgence : générateur, livraison vers la liseuse, et (2.0.0) interface.

Deux portes, deux clés :
- l'interface et `/api/…` : mot de passe commun (MAISON_PASSWORD seul depuis la 2.5), session par cookie ;
- `/generer`, `/synchroniser`, `/papier/imprime`, `/cle-publique` : jeton de Home Assistant (API_TOKEN) ;
  le jeton commun de la maison (MAISON_JETON, MAISON_JETON_ANCIEN) y est accepté en plus, pour carnet.
  API_TOKEN reste obligatoire tant que Home Assistant s'en sert : sans lui ces adresses refusent (503),
  même si MAISON_JETON est posé. Un jeton vide ne vaut jamais « ouvert à tous ».
- `/externe/sauvegarde` (2.5) : jeton commun seul (MAISON_JETON), pour l'Anneau ; MAISON_JETON vide = 404.
Sans clé : `/health` et `/status` (lu par les capteurs de Home Assistant ; aucun nom de papier dedans).

2.10.0 (charte commune 0.17.0, socle 0.17.3) : Journal commun (`journal.db` dans le dossier d'état, hors partage, `/api/journal…`),
reprise de l'ancien journal des gestes (`/state/journal.jsonl`), `/api/etat` (dossier de données et lecture seule en plus
des tuiles « À traiter »), `/api/changelog`, `/api/avertissements/{cause}/accepter` (« J'accepte »), contrôle de même
origine sur toute écriture `/api/` et sur « Vérifier » des fiches.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from . import (__version__, acceptations, config, contacts, ecrits, etat, generate, journal as historique, journal_ancien, maison,
               sauvegarde, status, sync)
from .auth import COMMUN, DUREE, Sessions, en_https
from .garde import LectureSeule, exiger_ecriture, lecture_seule, origine as origine_lecture_seule

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("kit")
for bavard in ("weasyprint", "fontTools"):
    logging.getLogger(bavard).setLevel(logging.ERROR)

_TRAVAIL = threading.Lock()  # une seule génération / livraison à la fois
STATIQUE = Path(__file__).parent / "static"
GENERATION = config.STATE / "session_generation"
ETAT: dict = {}
# 2.4 : la page a-t-elle été ouverte par le réseau privé (Tailscale) ? Posé à chaque requête par la garde,
# lu pour choisir l'adresse de carnet donnée au navigateur.
_PRIVE: contextvars.ContextVar[bool] = contextvars.ContextVar("prive", default=False)

app = FastAPI(title="kit-urgence", version=__version__, docs_url=None, redoc_url=None)

# 2.6.0 : tâches de fond suivies dans /health (maison.TACHES, socle 0.9.0 ; un seul worker uvicorn).
TACHE_SCRUTATION = "scrutation"     # régulière : recherche de la liseuse, toutes les scrutation_secondes (15 s au moins)
TACHE_FABRICATION = "fabrication"   # à la demande : fabrication des livres
TACHE_LIVRAISON = "livraison"       # à la demande : envoi des livres sur la liseuse
maison.TACHES.declarer(TACHE_FABRICATION, type="demande")
maison.TACHES.declarer(TACHE_LIVRAISON, type="demande")


def jeton() -> str:
    """Jeton de Home Assistant (API_TOKEN). Obligatoire : sans lui, les adresses à jeton restent fermées."""
    return os.environ.get("API_TOKEN", "")


def jetons_acceptes() -> tuple[str, ...]:
    """2.4 : API_TOKEN (Home Assistant, et carnet tant qu'il l'envoie), puis le jeton commun de la maison
    (MAISON_JETON, MAISON_JETON_ANCIEN) pour carnet."""
    return tuple(j for j in (jeton(), *maison.jetons()) if j)


def sessions() -> Sessions:
    if "sessions" not in ETAT:
        mdp = config.mot_de_passe()
        if len(mdp) < 12:
            raise SystemExit("MAISON_PASSWORD est absent ou trop court (12 caractères au moins) : "
                             "le kit d'urgence ne démarre pas.")
        try:
            generation = int(GENERATION.read_text().strip())
        except (OSError, ValueError):
            generation = 0
        ETAT["sessions"] = Sessions("kit", mdp, generation)
    return ETAT["sessions"]


# ================================================================ sécurité

@app.middleware("http")
async def garde(request: Request, appel):
    chemin = request.url.path
    _PRIVE.set(maison.est_prive(request.headers.get("host", "")))
    if chemin.startswith("/api/"):
        libre = chemin == "/api/session" or (chemin == "/api/connexion" and request.method == "POST")
        s = sessions()
        if not libre and not s.connecte(request.cookies):
            return JSONResponse({"detail": "Connexion nécessaire."}, status_code=401)
        # 2.10.0 : toute écriture venue d'un autre site est refusée, quelle que soit la route (le mot de passe de
        # `/api/connexion` est exclu : il se tape sur la page de connexion)
        if request.method not in ("GET", "HEAD", "OPTIONS") and chemin != "/api/connexion":
            try:
                _origine_permise(request)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    reponse = await appel(request)
    if chemin.startswith("/api/"):
        reponse.headers["Cache-Control"] = "no-store"
    return reponse


def _origine_permise(request: Request) -> None:
    """Origin / Sec-Fetch-Site ne doivent pas montrer un autre site. Sec-Fetch-Site est posé par le navigateur lui-même
    (fiable derrière un relais qui réécrit Host) ; sans lui, on compare Origin et Host."""
    site = request.headers.get("sec-fetch-site")
    if site:
        if site not in ("same-origin", "none"):
            raise HTTPException(403, "Demande venue d'un autre site : refusée.")
        return
    origine = request.headers.get("origin")
    if origine:
        hote = origine.split("://", 1)[-1].split("/", 1)[0]
        if hote != request.headers.get("host"):
            raise HTTPException(403, "Demande venue d'un autre site : refusée.")


# ================================================================ Journal commun (2.10.0, charte § 11)
# Une ligne par chose faite, en phrase du quotidien, sans nom de papier ni de contact (règle 5 de REPRISE.md).
# Origines : « ecran » (un geste de l'écran), « automatique » (la liseuse apparaît, fabrication au démarrage),
# « externe » (Home Assistant ou carnet, par jeton).

def _noter(quoi: str, phrase: str, origine: str = "ecran", service: str | None = None, avant: dict | None = None,
           apres: dict | None = None, annulable: bool = False, detail: str | None = None, maintenir: bool = False):
    """Écrit au Journal ; rend le numéro de la ligne (None si le Journal est absent ou en panne : une panne du Journal
    n'empêche jamais le geste, il est déjà fait)."""
    j = ETAT.get("journal")
    if j is None:
        return None
    try:
        return j.ecrire(quoi, phrase, origine, service, avant=avant, apres=apres, annulable=annulable, detail=detail,
                        maintenir=maintenir)
    except Exception as exc:  # noqa: BLE001
        log.warning("geste fait, mais non noté au Journal (%s)", maison.message_erreur(exc))
        return None


def _echec(libelle: str, exc: Exception) -> dict:
    """K4 : l'erreur gardée dans l'état (tuile « Erreur », /status, Home Assistant) est une PHRASE nettoyée (ni adresse, ni
    secret) ; le texte brut ne va que dans le Détail du Journal (ETAT["erreur_brute"], repris par `_noter_resultat`)."""
    ETAT["erreur_brute"] = f"{exc.__class__.__name__} : {exc}"
    propre = maison.nettoyer_detail(exc) or exc.__class__.__name__
    return status.update(derniere_erreur=f"{status.now()} : {libelle} ({propre})")


def _noter_resultat(quoi: str, fait: str, rate: str, resultat: dict, origine: str, service: str | None = None) -> bool:
    """K2 : le Journal est écrit APRÈS le geste, d'après son résultat : « Livraison ratée. » avec la raison brute en Détail."""
    brute = ETAT.pop("erreur_brute", None)
    ok = not resultat.get("derniere_erreur")
    if ok:
        _noter(quoi, fait, origine, service=service)
    else:
        _noter(quoi, rate, origine, service=service, detail=brute or str(resultat.get("derniere_erreur")))
    return ok


def _quand(iso: str | None) -> str:
    """« 20 déc. 2026, 11:06 » (heure du conteneur), « jamais » sans date."""
    if not iso:
        return "jamais"
    try:
        d = datetime.fromisoformat(str(iso)).astimezone()
    except ValueError:
        return "jamais"
    mois = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")
    return f"{d.day} {mois[d.month - 1]} {d.year}, {d.hour:02d}:{d.minute:02d}"


@app.exception_handler(ecrits.Refus)
async def _refus(_: Request, exc: ecrits.Refus):
    return JSONResponse({"detail": str(exc)}, status_code=exc.code)


@app.exception_handler(LectureSeule)
async def _lecture_seule(_: Request, exc: LectureSeule):
    return JSONResponse({"detail": str(exc)}, status_code=409)


def _auth(request: Request) -> None:
    """Jeton de Home Assistant et de carnet. Vide = refusé (avant la 2.0.0 : ouvert à tous).
    2.4 : API_TOKEN ou MAISON_JETON (comparaison en temps constant) ; API_TOKEN reste obligatoire
    tant que Home Assistant s'en sert : sans lui, refus même avec MAISON_JETON."""
    if not jeton():
        raise HTTPException(503, "Jeton non réglé : définis KIT_API_TOKEN dans la stack.")
    if not maison.jeton_valide(maison.jeton_propose(request.headers), jetons_acceptes()):
        raise HTTPException(401, "Jeton invalide")
    status.update(dernier_appel_jeton=status.now())


# ================================================================ travail

def _generer_si_besoin(cfg: config.Config, forcer: bool = False, origine: str = "automatique") -> None:
    e = status.read()
    if forcer or not e.get("version_nas") or e.get("sources") != generate.sha_sources(cfg):
        log.info("Génération du kit…")
        with maison.TACHES.tour(TACHE_FABRICATION):
            generate.generer(cfg)
        _noter("fabrication", "Kit refabriqué : des sources avaient changé.", origine)


def _generer(cfg: config.Config, forcer: bool = True) -> dict:
    with _TRAVAIL:
        try:
            with maison.TACHES.tour(TACHE_FABRICATION):
                _contacts_deja_recus()      # carnet dépose puis demande la fabrication : le premier dépôt est noté
                return generate.generer(cfg, forcer=forcer)
        except Exception as exc:  # noqa: BLE001 — l'erreur est montrée à l'écran et à Home Assistant
            log.exception("Échec de la génération")
            return _echec("La fabrication a échoué", exc)


def _session_kindle(cfg: config.Config, origine: str = "automatique") -> dict:
    """Régénère si les sources ont changé, puis livre et vérifie."""
    with _TRAVAIL:
        try:
            _generer_si_besoin(cfg, origine=origine)
            exiger_ecriture("sur la liseuse")    # 2.6.0 : un refus (lecture seule) n'est pas une livraison ratée
            with maison.TACHES.tour(TACHE_LIVRAISON):
                return sync.livrer(cfg)
        except LectureSeule:
            raise
        except Exception as exc:  # noqa: BLE001 — l'erreur est remontée à HA
            log.exception("Échec de la livraison")
            return _echec("La livraison a échoué", exc)


def _periode_scrutation(cfg: config.Config) -> int:
    return max(15, cfg.scrutation_secondes)


def _tour_de_scrutation(cfg: config.Config, memoire: dict) -> None:
    """Un tour de scrutation. 2.6.0 : la détection est suivie comme tâche régulière « scrutation » ; la
    livraison qui peut suivre a sa propre tâche (« livraison ») : un envoi long ne fait pas croire à un blocage.
    `memoire` garde d'un tour à l'autre `deja_livre` et `dernier_vu`."""
    maison.TACHES.declarer(TACHE_SCRUTATION, _periode_scrutation(cfg))   # l'intervalle se change dans Réglages
    try:
        with maison.TACHES.tour(TACHE_SCRUTATION):
            joignable = sync.port_ouvert(cfg)
            if joignable != status.read().get("kindle_joignable"):
                status.update(kindle_joignable=joignable)
                log.info("Liseuse %s", "joignable" if joignable else "hors ligne")
            if joignable and time.monotonic() - memoire["dernier_vu"] > 3600:   # « vue le » : une écriture par heure au plus
                status.update(kindle_vu_le=status.now())
                memoire["dernier_vu"] = time.monotonic()
        if joignable and not memoire["deja_livre"] and not lecture_seule():
            e = _session_kindle(cfg, "automatique")
            memoire["deja_livre"] = e.get("derniere_erreur") is None
            if memoire["deja_livre"]:
                _noter("livraison", "Kit livré sur la liseuse, qui venait d'apparaître.", "automatique", service="liseuse")
        if not joignable:
            memoire["deja_livre"] = False
    except Exception:  # noqa: BLE001
        log.exception("Erreur de scrutation")


def _scrutation() -> None:
    """Détecte l'apparition de la liseuse (port SSH ouvert) et livre une fois par présence."""
    memoire = {"deja_livre": False, "dernier_vu": 0.0}
    while True:
        cfg = config.load()
        _tour_de_scrutation(cfg, memoire)
        time.sleep(_periode_scrutation(cfg))


TACHE_DONNEES = "ecriture-du-dossier"
PERIODE_DONNEES_S = 3600
ID_TUILE_DONNEES = "donnees"
DOSSIER_COPIES = "copies"
HISTORIQUE_RELU = "historique-relu"


def _essai_ecriture(dossier: Path) -> str:
    """Écrit un fichier d'essai puis l'efface. « ok » ; « ecriture » : l'écriture est refusée (volume plein, en lecture
    seule, parti) ; « effacement » : l'écriture passe mais le fichier d'essai ne s'efface pas (le dossier reste utilisable)."""
    essai = dossier / ".essai-ecriture"
    try:
        essai.write_text("ok")
    except OSError:
        return "ecriture"
    try:
        essai.unlink()
    except OSError:
        return "effacement"
    return "ok"


def _inscriptible(dossier: Path) -> bool:
    resultat = _essai_ecriture(dossier)
    if resultat == "effacement":
        log.warning("un dossier de données accepte l'écriture mais pas l'effacement du fichier d'essai")
    return resultat != "ecriture"


def verifier_donnees() -> bool:
    """Essaie d'écrire dans les deux dossiers du kit (les sources dans `/data`, l'état dans `/state` : fichier d'essai créé
    puis retiré) et garde le résultat dans ETAT. Au démarrage, puis toutes les heures (tâche « ecriture-du-dossier »). Un
    refus devient la tuile « À traiter » `donnees`, ET le tour échoue (OSError) : la tâche passe en erreur dans /health.
    Un fichier d'essai qui ne s'efface pas n'est pas un refus d'écriture (avertissement seulement)."""
    avant = ETAT.get("donnees_ecriture")
    ok = all([_inscriptible(config.DATA), _inscriptible(config.STATE)])
    ETAT["donnees_ecriture"] = ok
    if avant is not ok and "a_traiter" in ETAT:
        ETAT["a_traiter"].oublier()          # l'« À traiter » se recalcule à la prochaine lecture
    if not ok:
        log.warning("le dossier de données refuse l'écriture")
        raise OSError("le dossier de données refuse l'écriture")
    return ok


async def surveiller_donnees(dormir=asyncio.sleep, tours: int | None = None) -> None:
    """Boucle d'une heure (tâche régulière du registre TACHES) ; `dormir` et `tours` servent aux tests."""
    fait = 0
    while tours is None or fait < tours:
        await dormir(PERIODE_DONNEES_S)
        try:
            async with maison.TACHES.tour_async(TACHE_DONNEES):
                await asyncio.to_thread(verifier_donnees)
        except Exception as exc:                                  # noqa: BLE001 — la boucle ne meurt pas
            log.warning("essai d'écriture du dossier de données raté (%s)", maison.message_erreur(exc))
        fait += 1


def _calcul_etat() -> dict:
    """Le calcul de l'écran « À traiter » (le MÊME pour l'écran, l'Anneau et /status), dossier de données compris."""
    return etat.tuiles(config.load(), donnees_ecriture=ETAT.get("donnees_ecriture", True))


def _deplacer_journal_du_dossier_de_donnees() -> None:
    """K1 : le Journal vit dans le dossier d'état (hors partage). Un `journal.db` resté dans le dossier de données (il n'y
    a jamais eu de 2.10.0 en vrai : par prudence) est déplacé, avec ses fichiers annexes, s'il n'y en a pas déjà un ici."""
    ancien, nouveau = config.DATA / "journal.db", config.STATE / "journal.db"
    if not ancien.exists() or nouveau.exists():
        return
    try:
        for suffixe in ("", "-wal", "-shm"):
            if (config.DATA / f"journal.db{suffixe}").exists():
                shutil.move(str(config.DATA / f"journal.db{suffixe}"), str(config.STATE / f"journal.db{suffixe}"))
    except OSError as exc:
        log.warning("ancien journal.db non déplacé (%s)", maison.message_erreur(exc))


@app.on_event("startup")
def _demarrage_journal() -> None:
    """2.10.0 : le Journal commun (journal.db, dans le dossier d'état : hors partage réseau) s'ouvre AVANT tout ce qui y écrit, et l'essai
    d'écriture des dossiers passe le premier. Base illisible : le kit démarre quand même (Journal absent, routes en 503,
    aucun geste refusé)."""
    ETAT["a_traiter"] = A_TRAITER
    maison.TACHES.declarer(TACHE_DONNEES, PERIODE_DONNEES_S)
    try:
        with maison.TACHES.tour(TACHE_DONNEES):
            verifier_donnees()
    except OSError:
        pass                                  # déjà dit : ETAT["donnees_ecriture"] vaut False, la tâche est en erreur
    ETAT["journal"] = app.state.journal = None
    try:
        config.STATE.mkdir(parents=True, exist_ok=True)
        _deplacer_journal_du_dossier_de_donnees()
        j = historique.Journal(config.STATE / "journal.db")
        j.annuleur("reglage", _defaire_reglage)
        j.annuleur("restauration", _defaire_reglage)
        j.annuleur("acceptation", _defaire_acceptation)
        j.annuleur("papier-imprime", _defaire_papier_imprime)
        j.annuleur("texte", _defaire_texte)
        j.annuleur("numero-supprime", _defaire_numero_supprime)
        j.annuleur("guide-retire", _defaire_guide_retire)
        j.annuleur("papier-retire", _defaire_papier_retire)
        ETAT["journal"] = app.state.journal = j
    except (OSError, sqlite3.Error) as exc:
        log.warning("journal indisponible (%s)", maison.message_erreur(exc))


@app.on_event("startup")
def _demarrage() -> None:
    try:                                   # 2.5.4 : réordonnancement des papiers coupé par un arrêt
        n = ecrits.reprendre_ordre_interrompu()
        if n:
            log.warning("%s papier(s) remis sous leur nom après un réordonnancement interrompu", n)
    except OSError:
        log.exception("Reprise du réordonnancement des papiers impossible")
    sessions()                                   # refuse de démarrer sans mot de passe
    try:                                   # 2.5.7 (M45) : anciennes empreintes rapides réécrites une fois
        n = generate.reprendre_empreintes_anciennes(config.load())
        if n:
            log.info("%s empreinte(s) du mot de passe des papiers réécrite(s) en empreinte lente", n)
    except Exception:  # noqa: BLE001 — au pire, le livre des papiers est refait une fois
        log.exception("Reprise des anciennes empreintes impossible")
    if not jeton():
        log.warning("API_TOKEN est vide : Home Assistant et carnet ne pourront rien lancer "
                    "(MAISON_JETON seul ne suffit pas, API_TOKEN reste obligatoire).")
    cle = sync.assurer_cle()
    log.info("Clé publique à autoriser sur la liseuse :\n%s", cle)
    cfg = config.load()
    with _TRAVAIL:
        try:
            _generer_si_besoin(cfg)
        except Exception as exc:  # noqa: BLE001
            log.exception("Génération initiale impossible")
            _echec("La fabrication au démarrage a échoué", exc)
    if not os.environ.get("KIT_SANS_SCRUTATION"):
        maison.TACHES.declarer(TACHE_SCRUTATION, _periode_scrutation(cfg))
        threading.Thread(target=_scrutation, daemon=True, name="scrutation").start()


@app.on_event("startup")
async def _demarrage_taches() -> None:
    """2.10.0 : essai d'écriture toutes les heures, purge du Journal la nuit, copie de nuit de `journal.db`, reprise de
    l'ancien journal des gestes (par lots, hors du démarrage : /health répond pendant ce temps)."""
    fonds = [asyncio.create_task(surveiller_donnees())]
    j = ETAT.get("journal")
    if j is not None:
        fonds.append(asyncio.create_task(j.planifier_purge()))
        if not os.environ.get("KIT_SANS_TACHES"):           # K9 : drapeau à part (tests), la scrutation a le sien
            fonds.append(asyncio.create_task(
                maison.planifier_copie(sauvegarde.APPLI, [j.chemin], config.STATE / DOSSIER_COPIES,
                                       maison.heure_copie(sauvegarde.APPLI))))
        if os.environ.get("KIT_SANS_TACHES"):
            _reprendre_ancien_journal(j)             # tests : tout est repris avant la première requête
        else:
            fonds.append(asyncio.create_task(_reprendre_en_fond(j)))
    ETAT["fonds"] = fonds


@app.on_event("shutdown")
async def _arret_taches() -> None:
    fonds = ETAT.pop("fonds", [])
    for f in fonds:
        f.cancel()
    await asyncio.gather(*fonds, return_exceptions=True)


# ================================================================ sans clé

def _session_ok(request: Request) -> bool:
    try:
        return sessions().connecte(request.cookies)
    except SystemExit:                   # mot de passe absent : l'appli n'aurait pas démarré
        return False


# ================================================================ fiches « Connexion » (2.7.0, contrat 3, socle 0.11.0)
# Les services du kit, au format commun (maison.Services) : GET /api/maison/services, POST …/{id}/verifier.
# Textes « lit » et « écrit » repris de l'ancien écran (pages/Services.svelte, retiré). « Vérifier » n'écrit jamais
# chez le service ; « Livrer » (POST /api/livrer, route existante) est le geste de la fiche Liseuse.
# L'adresse, le port et le dossier de la liseuse ne sont pas dans la stack : ils se règlent dans Réglages.

def _essai_liseuse() -> tuple[bool, str]:
    """Le port SSH de KOReader répond-il ? Si oui, relit les empreintes des livres du kit sur la liseuse et les
    compare au NAS (sync.comparer, la vérification de toujours) : rien n'est écrit sur la liseuse. Pendant une
    fabrication ou une livraison, la comparaison n'est pas lancée (on n'attend pas le verrou)."""
    cfg = config.load()
    joignable = sync.port_ouvert(cfg)
    if joignable != status.read().get("kindle_joignable"):      # comme l'ancien écran : l'état suit l'essai
        status.update(kindle_joignable=joignable, **({"kindle_vu_le": status.now()} if joignable else {}))
    if not joignable:
        return False, "La liseuse ne répond pas : ouvre KOReader et démarre son serveur SSH."
    if not _TRAVAIL.acquire(blocking=False):
        return True, "Elle répond. Une fabrication ou une livraison est en cours : comparaison à refaire ensuite."
    try:
        r = sync.comparer(cfg)
    finally:
        _TRAVAIL.release()
    ecarts = [f"Différents : {', '.join(r['differents'])}." if r["differents"] else "",
              f"Absents de la liseuse : {', '.join(r['absents'])}." if r["absents"] else "",
              f"Sur la liseuse mais plus dans le kit : {', '.join(r['en_trop'])}." if r["en_trop"] else ""]
    if not r["differents"] and not r["absents"]:
        return True, " ".join(x for x in [f"{len(r['identiques'])} livre(s) identiques : la liseuse a bien le kit "
                                           "du NAS.", *ecarts] if x)
    return True, " ".join(x for x in [f"{len(r['identiques'])} livre(s) identiques.", *ecarts] if x)


def _contacts_deja_recus() -> bool:
    """Vrai dès qu'un fichier de contacts lisible a été vu une fois, même s'il a disparu depuis ; le note au passage."""
    if status.read().get("contacts_recus_le"):
        return True
    chemin = config.DATA / "config" / config.load().contacts_vcf
    if not chemin.exists():
        return False
    try:
        contacts.lire_vcf(chemin)
    except Exception:  # noqa: BLE001 — fichier illisible : rien à noter, l'essai dira la panne
        return True
    status.update(contacts_recus_le=status.now())
    return True


def _essai_carnet() -> tuple[bool, str]:
    """Lecture locale seulement : le fichier de contacts déposé par carnet (le kit ne joint pas carnet)."""
    cfg = config.load()
    chemin = config.DATA / "config" / cfg.contacts_vcf
    if not chemin.exists():
        if _contacts_deja_recus():
            return False, "Le fichier de contacts déposé par carnet a disparu."
        return False, "Aucun contact reçu : carnet n'a encore rien déposé."
    nombre = len(contacts.lire_vcf(chemin))
    _contacts_deja_recus()
    return True, f"{nombre} contact(s) reçus {_quand(etat._iso_fichier(chemin))}."


def _attente_carnet() -> str | None:
    """Fiche carnet « En attente » (gris) tant que carnet n'a jamais rien déposé ; ensuite l'essai parle."""
    if _contacts_deja_recus():
        return None
    return "carnet n'a encore rien déposé : c'est lui qui envoie les contacts du groupe Urgence."


def _essai_home_assistant() -> tuple[bool, str]:
    """Rien n'est demandé à Home Assistant (c'est lui qui appelle le kit) : on dit son dernier appel."""
    dernier = status.read().get("dernier_appel_jeton")
    if not dernier:
        return True, "Jeton réglé dans la stack ; aucun appel avec jeton noté pour l'instant."
    return True, f"Jeton réglé dans la stack ; dernier appel avec jeton {_quand(dernier)}."


def _guide_liseuse() -> dict:
    """Marche à suivre de la fiche Liseuse (appareil qu'on allume soi-même), reprise de l'ancien écran Connexion,
    d'À traiter, du README, du livre 00 et du paquet Home Assistant. Ni utilisateur SSH ni mot de passe."""
    cfg = config.load()
    e = status.read()
    secondes = _periode_scrutation(cfg)
    return {
        "reglages": [
            {"nom": "Adresse", "valeur": "réglée" if cfg.kindle.host else "pas réglée (sur cette fiche, plus bas)"},
            {"nom": "Dossier des livres", "valeur": cfg.kindle.dossier},
            {"nom": "Recherche de la liseuse", "valeur": f"toutes les {secondes} secondes"},
            {"nom": "Vue", "valeur": _quand(e.get("kindle_vu_le"))},
            {"nom": "Dernière livraison", "valeur": _quand(e.get("derniere_livraison"))},
            {"nom": "Kit dessus", "valeur": "le même que sur le NAS" if e.get("a_jour")
             else "plus ancien que celui du NAS"},
        ],
        "allumer": [
            "Charger la liseuse et désactiver le mode avion.",
            "Allumer la liseuse et ouvrir KOReader (dans la bibliothèque : KUAL, puis KOReader, puis Start KOReader).",
            "Activer le Wi-Fi, puis dans le menu Outils › Plus d'outils › SSH, démarrer le serveur SSH "
            "(Réseau › Serveur SSH › Démarrer selon la version de KOReader).",
            f"La laisser allumée une minute : le kit la cherche toutes les {secondes} secondes, la voit et livre tout "
            "seul ce qui a changé, puis relit chaque livre sur la liseuse pour vérifier. Home Assistant confirme par "
            "« Kit d'urgence à jour sur le Kindle ».",
            "Ensuite : couper le serveur SSH dans KOReader et remettre le mode avion.",
        ],
        "pannes": [
            {"signe": "« Pas relié » : l'adresse de la liseuse n'est pas réglée",
             "faire": ["Sur cette fiche, plus bas : adresse de la liseuse (IP fixe), port SSH (2222 pour le serveur "
                       "SSH de KOReader) et dossier des livres sur la liseuse."],
             "commandes": []},
            {"signe": "« Ne répond pas » : la liseuse ne répond pas",
             "faire": ["Est-elle allumée, KOReader ouvert, Wi-Fi activé, hors mode avion ? Le serveur SSH de KOReader "
                       "est-il démarré ?",
                       "L'adresse réglée est-elle toujours la sienne ? Sinon la corriger sur cette fiche, ou réserver son "
                       "adresse dans la box (bail DHCP statique).",
                       "Pas vue depuis deux mois : elle est peut-être déchargée (À traiter le signale)."],
             "commandes": []},
            {"signe": "Elle répond, mais « Vérifier » ou « Livrer » échoue (lecture impossible)",
             "faire": ["La clé du kit est-elle autorisée sur la liseuse ? Voir « Installation (une seule fois) ».",
                       "La clé d'hôte de la liseuse est épinglée à la première connexion (fichier known_hosts du "
                       "dossier d'état du kit) : si KOReader ou la liseuse a été réinstallé, elle a changé et "
                       "la connexion est refusée."],
             "commandes": []},
            {"signe": "Livraison refusée : dossier trop large",
             "faire": ["La livraison effacerait des livres qui ne sont pas au kit. Choisir un dossier à lui "
                       "(ex. /mnt/us/documents/Urgence) sur cette fiche."],
             "commandes": []},
            {"signe": "La liseuse s'endort pendant l'envoi",
             "faire": ["Un livre arrivé incomplet est effacé et l'ancien reste. La garder allumée, puis relancer "
                       "« Livrer »."],
             "commandes": []},
            {"signe": "« Livrer » reste grisé",
             "faire": ["Mode lecture seule : le kit fabrique ses livres mais n'écrit ni sur la liseuse ni dans ses "
                       "sources. À retirer dans la stack quand tout va bien."],
             "commandes": []},
            {"signe": "Plan B : serveur SSH hors service",
             "faire": ["Copier le contenu de output/Urgence/ (dossier de données du kit) dans documents/Urgence/ du "
                       "Kindle par USB. Les PDF s'ouvrent aussi sans KOReader ; les EPUB nécessitent KOReader."],
             "commandes": []},
        ],
        "une_fois": [
            {"texte": "Prérequis : un Kindle jailbreaké, avec KOReader (lancé depuis KUAL).", "commande": ""},
            {"texte": "Kindle branché en USB, KOReader fermé, ajouter la clé du kit (la ligne ci-dessous) dans le "
                      "fichier koreader/settings/SSH/authorized_keys de la liseuse.",
             "commande": sync.assurer_cle()},
            {"texte": "Donner à la liseuse une adresse fixe dans la box (bail DHCP statique), puis la noter sur "
                      "cette fiche avec le port SSH de KOReader (2222) et un dossier à lui "
                      "(ex. /mnt/us/documents/Urgence).", "commande": ""},
        ],
        "note": "Rappel de Home Assistant le 1er du mois et en vigilance orange ou rouge. Le kit ne retire jamais "
                "seul un livre de la liseuse : il attend un oui dans À traiter.",
    }


SERVICES = maison.Services(sauvegarde.APPLI)
SERVICES.ajouter(
    "liseuse", "Liseuse",
    lit="Le kit n'y lit que les empreintes de ses propres livres : « Vérifier » relit chaque livre sur la liseuse et "
        "le compare à celui du NAS, sans rien écrire.",
    ecrit="Le kit y écrit ses livres, dans son dossier de la liseuse, par le serveur SSH de KOReader. « Livrer » "
          "envoie ce qui diffère, puis relit chaque livre sur la liseuse pour vérifier.",
    regle=lambda: bool(config.load().kindle.host),
    reglage="Aucune variable : l'adresse de la liseuse se règle sur cette fiche (Réglages de la liseuse)",
    reglages_lien=[("liseuse_adresse", "Adresse de la liseuse"), ("liseuse_port", "Port du serveur SSH de KOReader"),
                   ("liseuse_dossier", "Dossier des livres sur la liseuse"),
                   ("scrutation_secondes", "Recherche de la liseuse, toutes les (secondes)")],
    essai=_essai_liseuse, geste={"id": "livrer", "nom": "Livrer"},
    derniere_ecriture=lambda: status.read().get("derniere_livraison"), guide=_guide_liseuse)
SERVICES.ajouter(
    "carnet", "carnet", genre="maison", cible="carnet",
    lit="Le kit ne lit pas carnet : c'est carnet qui dépose ici les contacts du groupe Urgence, puis demande une "
        "fabrication.",
    ecrit="Rien : le kit n'écrit rien dans carnet.",
    regle=lambda: bool(jeton()), reglage="KIT_API_TOKEN",
    essai=_essai_carnet, attente=_attente_carnet)
SERVICES.ajouter(
    "home-assistant", "Home Assistant",
    lit="Le kit ne lit rien chez lui : Home Assistant lit l'état du kit sans clé (/status), et lance fabrication, "
        "livraison et « papier imprimé » avec un jeton (/generer, /synchroniser, /papier/imprime).",
    ecrit="Rien : le kit ne lui écrit rien.",
    regle=lambda: bool(jeton()), reglage="KIT_API_TOKEN",
    essai=_essai_home_assistant)
# Monté APRÈS la garde : le dernier middleware ajouté passe en premier (sinon la garde refuserait l'Anneau).
maison.monter_services(app, SERVICES, _session_ok)


# ================================================================ « À traiter » lu par l'Anneau (2.8.0, contrat 4, socle 0.12.0)
# GET /api/maison/a-traiter : une entrée par tuile de l'écran « À traiter » qui attend une décision du propriétaire, avec le
# MÊME calcul que l'écran (`etat.tuiles`, route /api/etat). « À savoir » (avertissement) n'est qu'une information :
# elle n'est pas publiée. Libellés génériques, jamais un nom de papier ni de contact.

TUILES_A_TRAITER = (
    ("erreur", "Erreur"), ("disparition", "Livre à retirer ?"), ("modifie", "Kit à refabriquer"),
    ("liseuse", "Liseuse pas à jour"), ("papier", "Papier à réimprimer"), ("essai", "Essai du kit"),
    ("completer", "À compléter"), ("verifier", "Numéros à vérifier"), ("guides", "Guides incomplets"),
    ("papiers-court", "Mot de passe des papiers court"),
    ("silence", "Sans nouvelles"), (ID_TUILE_DONNEES, "Dossier de données"),
)


def _tuiles_a_traiter() -> list[dict]:
    calcul = _calcul_etat()["tuiles"]
    return [{"id": cle, "nom": nom, "nombre": int(calcul[cle]["nombre"])} for cle, nom in TUILES_A_TRAITER]


@app.middleware("http")
async def _meme_origine_des_fiches(request: Request, appel):
    """« Vérifier » d'une fiche (POST /api/maison/services/{id}/verifier) passe par la route du socle, montée avant la
    garde : le contrôle de même origine est refait ici. L'Anneau appelle depuis son serveur, sans en-tête de navigateur :
    rien à refuser."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith(maison.CHEMIN_SERVICES + "/"):
        try:
            _origine_permise(request)
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return await appel(request)


A_TRAITER = maison.monter_a_traiter(app, _tuiles_a_traiter, _session_ok, lien="#/a-traiter")


@app.middleware("http")
async def _oublier_a_traiter(request: Request, appel):
    """Après chaque geste qui écrit (POST/PUT/DELETE, par la session ou par jeton), l'Anneau relit des nombres frais."""
    try:
        return await appel(request)
    finally:
        if request.method in ("POST", "PUT", "DELETE", "PATCH"):
            A_TRAITER.oublier()


@app.get("/health")
def health(request: Request) -> dict:
    """2.6.0 : + version_socle, taches, copie_base (la copie de nuit de journal.db, depuis la 2.10.0) ; messages d'erreur
    des tâches seulement avec le jeton commun (MAISON_JETON) ou une session."""
    return {"ok": True, "version": __version__,
            **maison.sante(request, jeton_commun=maison.jetons(), session_ok=_session_ok(request))}


PREFIXE_PUBLIC_COURT = "05 – Papiers : mot de passe des papiers court"
INTERNES = ("sources", "papier_instantane", "essai", "disparitions_acceptees", "dernier_appel_jeton", "acceptations",
            "contacts_recus_le")


def _etat_public(e: dict | None = None) -> dict:
    """K5 : la forme PUBLIQUE de l'état (GET /status, et la réponse de /generer, /synchroniser, /papier/imprime que lisent
    Home Assistant et carnet) : aucune clé interne (empreintes, sources, instantané du papier, appel avec jeton), l'avertissement
    « mot de passe court » sans le nombre de caractères et absent s'il est accepté (K8)."""
    e = dict(status.read() if e is None else e)
    for interne in INTERNES:
        e.pop(interne, None)
    cfg = config.load()
    avertissements = []
    for a in e.get("avertissements") or []:
        if a.startswith(etat.PREFIXE_MOT_DE_PASSE_COURT):
            if acceptations.accepte(cfg):
                continue
            a = PREFIXE_PUBLIC_COURT
        avertissements.append(a)
    if "avertissements" in e:
        e["avertissements"] = avertissements
    e["a_traiter"] = etat.nombre_a_traiter(cfg, ETAT.get("donnees_ecriture", True))
    e["version"] = __version__
    return e


@app.get("/status")
def get_status() -> dict:
    """Lu par Home Assistant. Mêmes clés qu'en 1.0 ; les réglages internes n'en sortent pas."""
    return _etat_public()


# ================================================================ par jeton (Home Assistant, carnet)

@app.get("/cle-publique", response_class=PlainTextResponse, dependencies=[Depends(_auth)])
def cle_publique() -> str:
    return sync.assurer_cle() + "\n"


@app.post("/generer", dependencies=[Depends(_auth)])
def generer() -> dict:
    resultat = _generer(config.load())
    _noter_resultat("fabrication", "Kit refabriqué à la demande de Home Assistant ou de carnet.", "Fabrication ratée.", resultat, "externe")
    return _etat_public(resultat)


@app.post("/synchroniser", dependencies=[Depends(_auth)])
def synchroniser() -> dict:
    exiger_ecriture("sur la liseuse")
    cfg = config.load()
    if not sync.port_ouvert(cfg):
        raise HTTPException(status_code=409, detail="Kindle injoignable : ouvre KOReader et démarre le SSH")
    resultat = _session_kindle(cfg, "externe")
    _noter_resultat("livraison", "Kit livré sur la liseuse à la demande de Home Assistant.", "Livraison ratée.", resultat, "externe", "liseuse")
    return _etat_public(resultat)


@app.post("/papier/imprime", dependencies=[Depends(_auth)])
def papier_imprime() -> dict:
    return _etat_public(_papier_imprime("externe"))


def _papier_imprime(origine: str = "ecran") -> dict:
    """Marque la version papier comme imprimée. Une ligne annulable au Journal : l'annuleur remet l'état d'avant
    (version, instantané, date) tant que rien n'a changé depuis."""
    cfg = config.load()
    avant = status.read()
    resultat = status.update(version_papier_imprimee=avant.get("version_papier"),
                             papier_instantane=generate.instantane_papier(cfg), papier_imprime_le=status.now())
    _noter("papier-imprime", "Version papier marquée imprimée.", origine,
           avant={"version": avant.get("version_papier_imprimee"), "instantane": avant.get("papier_instantane"),
                  "le": avant.get("papier_imprime_le")},
           apres={"le": resultat["papier_imprime_le"]}, annulable=True,
           maintenir=not avant.get("papier_imprime_le"))     # premier papier : annuler efface la marque
    return resultat


# ================================================================ connexion à l'interface

@app.get("/api/session")
def session(request: Request):
    s = sessions()
    return {"connecte": s.connecte(request.cookies), "version": __version__,
            "lecture_seule": lecture_seule(), "lecture_seule_origine": origine_lecture_seule()}


@app.post("/api/connexion")
async def connexion(request: Request, corps: dict = Body(...)):
    s = sessions()
    if not os.environ.get("KIT_SANS_ATTENTE"):
        await asyncio.sleep(s.attente())
    if not s.verifier_mot_de_passe(str(corps.get("mot_de_passe", ""))):
        raise HTTPException(401, "Mot de passe incorrect.")
    r = JSONResponse({"ok": True})
    r.set_cookie(s.cookie, s.creer(), max_age=DUREE, httponly=True, samesite="strict", secure=en_https(request))
    return r


@app.post("/api/deconnexion")
def deconnexion():
    s = sessions()
    s.generation += 1
    try:
        GENERATION.parent.mkdir(parents=True, exist_ok=True)
        GENERATION.write_text(str(s.generation))
    except OSError:
        pass
    r = JSONResponse({"ok": True})
    r.delete_cookie(s.cookie)
    r.delete_cookie(COMMUN)      # « Se déconnecter » ferme aussi la connexion commune
    return r


# ================================================================ lecture pour l'écran

@app.get("/api/etat")
def api_etat():
    """L'écran « À traiter » (phrase, tuiles, total) et, depuis 2.10.0, l'état du dossier de données et de l'écriture
    (lignes d'état de Réglages) : `donnees_ecriture`, `lecture_seule`, `origine_lecture_seule`."""
    return {**_calcul_etat(), "donnees_ecriture": bool(ETAT.get("donnees_ecriture", True)),
            "lecture_seule": lecture_seule(), "origine_lecture_seule": origine_lecture_seule()}


CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"    # dans l'image : /app/CHANGELOG.md (Dockerfile)


@app.get("/api/changelog")
def api_changelog():
    """Les 10 dernières versions (Markdown brut, jamais d'HTML) : {"version", "versions": [{version, date, titre, texte}]}."""
    return {"version": __version__, "versions": maison.lire_changelog(CHANGELOG, 10)}


@app.get("/api/livres")
def api_livres():
    cfg = config.load()
    return {"livres": etat.livres(cfg), "textes": etat.textes(), "guides": etat.guides(),
            "papiers": etat.liste_papiers(), "pieces": ecrits.pieces(), "retires": ecrits.papiers_retires(), "numeros": etat.numeros(),
            **etat.liste_contacts(cfg, prive=_PRIVE.get())}


@app.get("/api/textes/{nom}")
def api_texte(nom: str):
    chemin = _texte(nom)
    return {"nom": chemin.name, "contenu": chemin.read_text(encoding="utf-8"), "versions": ecrits.versions(chemin)}


@app.get("/api/textes/{nom}/versions/{ident}")
def api_version(nom: str, ident: str):
    return {"nom": nom, "id": ident, "contenu": ecrits.lire_version(_texte(nom), ident)}


def _texte(nom: str) -> Path:
    """Un texte existant du dossier des procédures, désigné par son seul nom."""
    for p in (config.DATA / "procedures").glob("*.md"):
        if p.name == nom:
            return p
    raise HTTPException(404, "Texte introuvable.")


@app.get("/api/livres/fichier")
def api_fichier(nom: str):
    """Télécharge un livre fabriqué (celui des papiers sort chiffré). Jamais un fichier déposé."""
    chemin = etat.chemin_livre(nom)
    if chemin is None:
        raise HTTPException(404, "Livre introuvable.")
    if chemin.name == generate.NOM_05:           # K12 : sortir le livre des papiers (chiffré) est écrit au Journal
        _noter("export", "Le livre des papiers (chiffré) a été téléchargé.", "ecran")
    return FileResponse(chemin, filename=chemin.name)


@app.get("/api/reglages")
def api_reglages():
    return {**etat.reglages(config.load()), "version": __version__, "lecture_seule": lecture_seule(),
            "lecture_seule_origine": origine_lecture_seule(), "noms": REGLAGES_LIBELLES,
            "sauvegarde_possible": bool(maison.jetons())}


# ================================================================ gestes de l'écran

@app.post("/api/generer")
def api_generer():
    resultat = _generer(config.load(), forcer=False)       # ne refait que ce qui a changé : les autres livres gardent leur date
    _noter_resultat("fabrication", "Kit refabriqué.", "Fabrication ratée.", resultat, "ecran")
    return _calcul_etat()


@app.post("/api/livrer")
def api_livrer():
    exiger_ecriture("sur la liseuse")
    cfg = config.load()
    if not sync.port_ouvert(cfg):
        raise HTTPException(409, "La liseuse ne répond pas : ouvre KOReader et démarre son serveur SSH.")
    e = _session_kindle(cfg, "ecran")
    ok = _noter_resultat("livraison", "Kit livré sur la liseuse.", "Livraison ratée.", e, "ecran", "liseuse")   # 2.7.0 : sert aussi d'essai
    SERVICES.noter("liseuse", ok, "Livraison faite et vérifiée." if ok else "Livraison ratée.")
    return _calcul_etat()


@app.post("/api/papier/imprime")
def api_papier_imprime():
    _papier_imprime("ecran")
    return _calcul_etat()


@app.post("/api/essai")
def api_essai(corps: dict = Body(...)):
    """L'essai en vrai : les quatre points doivent être cochés, sinon rien n'est noté."""
    faits = corps.get("points") or {}
    manquent = [p["texte"] for p in etat.POINTS_ESSAI if not faits.get(p["cle"])]
    if manquent:
        raise HTTPException(422, "L'essai n'est noté que si les quatre points sont faits.")
    cfg = config.load()
    status.update(essai={"le": status.now(), "mot_de_passe": etat.empreinte_mot_de_passe(cfg.papiers_password)})
    # pas annulable : l'essai garde l'empreinte du mot de passe, qui n'a pas sa place dans le Journal
    _noter("essai", "Essai du kit noté : les quatre points cochés.", "ecran")
    return _calcul_etat()


@app.post("/api/disparitions")
def api_disparitions(corps: dict = Body(...)):
    """Le oui demandé avant qu'un livre soit retiré du kit, puis de la liseuse."""
    exiger_ecriture("sur la liseuse")
    en_attente = set(status.read().get("disparitions") or [])
    acceptes = [n for n in corps.get("livres") or [] if n in en_attente]
    if not acceptes:
        raise HTTPException(422, "Aucun de ces livres n'attend d'être retiré.")
    status.update(disparitions_acceptees=acceptes)
    _noter("retrait", f"{len(acceptes)} livre(s) retiré(s) du kit après confirmation.", "ecran",
           detail="Le livre quittera la liseuse à la prochaine livraison. Pas annulable : le livre n'a plus de source.")
    _generer(config.load(), forcer=False)
    return _calcul_etat()


# ================================================================ écritures dans les sources (2.1.0)
# Chaque route : lecture seule refusée d'abord, puis le verrou (pas d'écriture pendant une fabrication),
# puis l'écriture (qui refuse une seconde fois), puis le journal — sans nom de papier ni de contact.

def _ecrire(quoi: str, faire, *args, defaire=None, detail: str | None = None):
    """Un geste sur les sources. `defaire` (2.10.0) : (type de ligne, avant, apres) tirés du résultat du geste, la ligne est
    alors ANNULABLE au Journal (comme « Remettre » à l'écran) ; sans lui, la ligne est seulement écrite."""
    exiger_ecriture("dans les sources du kit")
    with _TRAVAIL:
        resultat = faire(*args)
    if defaire is None:
        _noter("ecriture", quoi + ".", "ecran")
    else:
        genre, avant, apres = (json.loads(json.dumps(x, default=str)) for x in defaire(resultat))   # dates YAML en texte
        _noter(genre, quoi + ".", "ecran", avant=avant, apres=apres, annulable=True, detail=detail)
    return resultat


async def _corps_brut(request: Request, maxi: int) -> bytes:
    """Le fichier déposé arrive tel quel dans le corps de la requête ; on s'arrête dès qu'il dépasse."""
    annonce = request.headers.get("content-length", "")
    if annonce.isdigit() and int(annonce) > maxi:
        raise ecrits.Refus("Fichier trop lourd.", 413)
    morceaux, total = [], 0
    async for morceau in request.stream():
        total += len(morceau)
        if total > maxi:
            raise ecrits.Refus("Fichier trop lourd.", 413)
        morceaux.append(morceau)
    return b"".join(morceaux)


def _apres() -> dict:
    return api_livres()


@app.put("/api/textes/{nom}")
def api_enregistrer_texte(nom: str, corps: dict = Body(...)):
    exiger_ecriture("dans les sources du kit")
    chemin = _texte(nom)
    avant = chemin.read_bytes()
    with _TRAVAIL:
        ecrits.enregistrer_texte(nom, corps.get("contenu"))
    apres = chemin.read_bytes()
    if apres != avant:                        # un texte inchangé n'est pas une écriture
        anciennes = ecrits.versions(chemin)
        _noter("texte", "Un texte modifié.", "ecran",
               avant={"nom": nom, "version": anciennes[0]["id"] if anciennes else None},
               apres={"nom": nom, "sha": hashlib.sha256(apres).hexdigest()}, annulable=bool(anciennes),
               detail="L'ancienne version reste dans « Versions gardées » du texte (Kit).")
    return api_texte(nom)


@app.post("/api/textes")
def api_creer_texte(corps: dict = Body(...)):
    nom = _ecrire("Un texte créé", ecrits.creer_texte, corps.get("titre"), corps.get("numero"))
    return {"nom": nom, **_apres()}


@app.post("/api/textes/{nom}/revenir")
def api_revenir(nom: str, corps: dict = Body(...)):
    _ecrire("Un texte remis à une ancienne version", ecrits.revenir_texte, nom, str(corps.get("version", "")))
    return api_texte(nom)


@app.delete("/api/textes/{nom}")
def api_supprimer_texte(nom: str):
    _ecrire("Un texte supprimé (gardé dans les versions)", ecrits.supprimer_texte, nom)
    return _apres()


@app.post("/api/numeros/{cat}")
def api_ajouter_numero(cat: int, corps: dict = Body(...)):
    _ecrire("Un numéro public ajouté", ecrits.enregistrer_numero, cat, None, corps)
    return _apres()


@app.put("/api/numeros/{cat}/{indice}")
def api_numero(cat: int, indice: int, corps: dict = Body(...)):
    _ecrire("Un numéro public modifié", ecrits.enregistrer_numero, cat, indice, corps)
    return _apres()


@app.post("/api/numeros/{cat}/{indice}/verifie")
def api_numero_verifie(cat: int, indice: int):
    _ecrire("Un numéro public marqué vérifié", ecrits.numero_verifie, cat, indice)
    return _apres()


@app.delete("/api/numeros/{cat}/{indice}")
def api_supprimer_numero(cat: int, indice: int):
    _ecrire("Un numéro public supprimé", ecrits.supprimer_numero, cat, indice,
            defaire=lambda r: ("numero-supprime", r, {"cat": r["cat"], "longueur": r["longueur"]}),
            detail="« Annuler » remet le numéro à sa place, tant que la liste n'a pas changé.")
    return _apres()


@app.put("/api/guides/fichier")
async def api_deposer_guide(request: Request, nom: str, titre: str = "", editeur: str = "", url: str = "",
                            date: str = "", langue: str = ""):
    exiger_ecriture("dans les sources du kit")
    contenu = await _corps_brut(request, ecrits.MAX_GUIDE)
    fiche = {"titre": titre, "editeur": editeur, "url": url, "date": date, "langue": langue}
    _ecrire("Un guide déposé", ecrits.deposer_guide, nom, contenu, fiche)
    return _apres()


@app.put("/api/guides/{indice}/fichier")
async def api_joindre_guide(indice: int, request: Request, nom: str = ""):
    exiger_ecriture("dans les sources du kit")
    contenu = await _corps_brut(request, ecrits.MAX_GUIDE)
    _ecrire("Le fichier d'un guide déposé", ecrits.joindre_guide, indice, nom, contenu)
    return _apres()


@app.put("/api/guides/{indice}")
def api_guide(indice: int, corps: dict = Body(...)):
    _ecrire("La fiche d'un guide modifiée", ecrits.enregistrer_guide, indice, corps)
    return _apres()


@app.delete("/api/guides/{indice}")
def api_retirer_guide(indice: int):
    _ecrire("Un guide retiré (fichier mis de côté)", ecrits.retirer_guide, indice,
            defaire=lambda r: ("guide-retire", r, {"longueur": r["longueur"]}),
            detail="« Annuler » remet la fiche et son fichier, tant que la liste des guides n'a pas changé.")
    return _apres()


@app.put("/api/papiers")
async def api_deposer_papier(request: Request, nom: str, piece: str | None = None):
    exiger_ecriture("dans les sources du kit")
    contenu = await _corps_brut(request, ecrits.MAX_PAPIER)
    _ecrire("Un papier déposé", ecrits.deposer_papier, nom, contenu, piece)
    return _apres()


@app.post("/api/papiers/conseille")
def api_piece(corps: dict = Body(...)):
    _ecrire("La liste des papiers conseillés réglée", ecrits.ecarter_piece, str(corps.get("cle", "")), bool(corps.get("ecartee")))
    return _apres()


@app.post("/api/papiers/ordre")
def api_ordre(corps: dict = Body(...)):
    _ecrire("L'ordre des papiers changé", ecrits.ordonner_papiers, [str(n) for n in corps.get("noms") or []])
    return _apres()


@app.post("/api/papiers/renommer")
def api_renommer(corps: dict = Body(...)):
    _ecrire("Un papier renommé", ecrits.renommer_papier, str(corps.get("nom", "")), str(corps.get("nouveau", "")))
    return _apres()


@app.post("/api/papiers/retirer")
def api_retirer(corps: dict = Body(...)):
    _ecrire("Un papier retiré du livre (mis de côté)", ecrits.retirer_papier, str(corps.get("nom", "")),
            defaire=lambda ident: ("papier-retire", {"id": ident}, {"id": ident}),
            detail="« Annuler » le remet dans le livre, tant qu'il est encore mis de côté.")
    return _apres()


@app.post("/api/papiers/remettre")
def api_remettre(corps: dict = Body(...)):
    _ecrire("Un papier remis dans le livre", ecrits.remettre_papier, str(corps.get("id", "")))
    return _apres()


@app.post("/api/papiers/effacer")
def api_effacer(corps: dict = Body(...)):
    _ecrire("Un papier mis de côté effacé définitivement", ecrits.effacer_papier, str(corps.get("id", "")))
    return _apres()


# Noms affichés des réglages : UNE seule table, celle de l'écran (GET /api/reglages, « noms ») et du Journal
REGLAGES_LIBELLES = {
    "titre_foyer": "Nom du foyer", "liseuse_adresse": "Adresse de la liseuse",
    "liseuse_port": "Port du serveur SSH de KOReader", "liseuse_dossier": "Dossier des livres sur la liseuse",
    "scrutation_secondes": "Recherche de la liseuse",
}
# Le kit n'a aucun réglage d'usage secret (charte § 3.9) : l'utilisateur de la connexion SSH, la clé et les mots de passe vivent
# dans la stack ou dans le dossier d'état, jamais dans `config.yaml` renvoyé à l'écran. Liste explicite, même vide.
REGLAGES_SECRETS: tuple[str, ...] = ()
_PUBLICS = tuple(REGLAGES_LIBELLES)


def _libelle_reglage(cle: str) -> str:
    return REGLAGES_LIBELLES.get(cle, "Un réglage")


def _publics(plats: dict) -> dict:
    return {k: plats[k] for k in _PUBLICS if k in plats}


def _noter_reglages(avant: dict, apres: dict, debut: str = "Réglage modifié", quoi: str = "reglage",
                    origine: str = "ecran") -> None:
    """Écrit au Journal ce qui a changé : UNE ligne annulable (valeurs d'avant et d'après, jamais dans la phrase)."""
    avant, apres = _publics(avant), _publics(apres)
    changes = [k for k in apres if apres[k] != avant.get(k)]
    if changes:
        noms = ", ".join(_libelle_reglage(k) for k in changes)
        _noter(quoi, f"{debut} : {noms}.", origine, avant={k: avant.get(k) for k in changes},
               apres={k: apres[k] for k in changes}, annulable=True,
               # annuler une première saisie efface la valeur tapée : appui maintenu
               maintenir=any(avant.get(k) in (None, "", [], {}) for k in changes))


def _defaire_reglage(avant, apres) -> None:
    """Annuleur du Journal : remet les anciennes valeurs seulement si les valeurs actuelles sont encore celles d'après.
    Refusé en lecture seule (2.5.1, choix du propriétaire : les réglages du kit y restent figés), avec sa phrase."""
    exiger_ecriture("dans les réglages du kit")
    avant, apres = avant or {}, apres or {}
    with _TRAVAIL:
        actuels = sauvegarde.actuels(config.load())
        if any(actuels.get(k) != v for k, v in apres.items()):
            raise historique.PlusAnnulable("Ce réglage a changé depuis : rien n'a été remis.")
        try:
            ecrits.enregistrer_reglages(sauvegarde.corps_ecran({**actuels, **avant}))
        except ecrits.Refus as exc:
            raise historique.PlusAnnulable(f"L'ancienne valeur n'est plus acceptée : {exc}") from exc


def _defaire_acceptation(avant, apres) -> None:
    """Annuleur de « J'accepte » : l'avertissement revient, seulement si l'acceptation gardée est encore celle-là."""
    apres = apres or {}
    if not acceptations.retirer(apres.get("cause") or acceptations.PAPIERS_COURT, seulement_id=apres.get("id")):
        raise historique.PlusAnnulable("Cette acceptation a déjà été retirée ou refaite depuis : rien n'a été remis.")
    A_TRAITER.oublier()


def _defaire_papier_imprime(avant, apres) -> None:
    """Annuleur de « Papier imprimé » : remet l'état d'avant, seulement si la date d'impression est encore celle-là."""
    avant, apres = avant or {}, apres or {}
    if status.read().get("papier_imprime_le") != (apres or {}).get("le"):
        raise historique.PlusAnnulable("La version papier a été marquée imprimée une autre fois depuis : rien n'a été remis.")
    status.update(version_papier_imprimee=avant.get("version"), papier_instantane=avant.get("instantane"),
                  papier_imprime_le=avant.get("le"))
    A_TRAITER.oublier()


def _defaire_numero_supprime(avant, apres) -> None:
    try:
        ecrits.remettre_numero(int(avant["cat"]), int(avant["indice"]), dict(avant["ligne"]), int(avant["longueur"]))
    except ecrits.Refus as exc:
        raise historique.PlusAnnulable("La liste de numéros a changé depuis : rien n'a été remis.") from exc


def _defaire_guide_retire(avant, apres) -> None:
    try:
        ecrits.remettre_guide(dict(avant["fiche"]), int(avant["indice"]), avant.get("mis_de_cote"), int(avant["longueur"]))
    except ecrits.Refus as exc:
        raise historique.PlusAnnulable(str(exc)) from exc


def _defaire_papier_retire(avant, apres) -> None:
    with _TRAVAIL:
        try:
            ecrits.remettre_papier(str((avant or {}).get("id") or ""))
        except ecrits.Refus as exc:
            raise historique.PlusAnnulable("Ce papier n'est plus mis de côté, ou son nom est repris : rien n'a été remis.") from exc


def _defaire_texte(avant, apres) -> None:
    """Annuleur de « Un texte modifié » : remet la version d'avant, seulement si le texte est encore celui d'après."""
    exiger_ecriture("dans les sources du kit")
    avant, apres = avant or {}, apres or {}
    try:
        chemin = _texte(str(avant.get("nom") or ""))
    except HTTPException as exc:
        raise historique.PlusAnnulable("Ce texte n'existe plus : rien n'a été remis.") from exc
    with _TRAVAIL:
        if hashlib.sha256(chemin.read_bytes()).hexdigest() != apres.get("sha"):
            raise historique.PlusAnnulable("Ce texte a changé depuis : rien n'a été remis.")
        try:
            ecrits.revenir_texte(chemin.name, str(avant.get("version") or ""))
        except ecrits.Refus as exc:
            raise historique.PlusAnnulable("L'ancienne version n'est plus gardée : rien n'a été remis.") from exc


@app.put("/api/reglages")
def api_enregistrer_reglages(corps=Body(...)):
    """Réglages du kit. 2.5.1 (choix du propriétaire) : refusés en lecture seule, comme avant la 2.5.
    Mauvais type → 400, hors bornes → 422. Une ligne annulable au Journal."""
    exiger_ecriture("dans les réglages du kit")
    with _TRAVAIL:
        avant = sauvegarde.actuels(config.load())
        ecrits.enregistrer_reglages(corps)
        apres = sauvegarde.actuels(config.load())
    _noter_reglages(avant, apres)
    return api_reglages()


# ================================================================ avertissement accepté (2.10.0, charte § 10)

CAUSES_ACCEPTABLES = {acceptations.PAPIERS_COURT: "Avertissement accepté : le mot de passe des papiers est court."}


@app.post("/api/avertissements/{cause}/accepter")
def api_accepter(cause: str):
    """« J'accepte » : l'avertissement sort d'« À traiter » (et de l'Anneau) pour ce mot de passe-là. L'appli garde l'empreinte
    HMAC du mot de passe, jamais le mot de passe ; l'avertissement revient si le mot de passe change. Permis en lecture
    seule : rien n'est écrit chez un service, seulement dans l'état du kit. Une ligne annulable au Journal."""
    if cause not in CAUSES_ACCEPTABLES:
        raise HTTPException(404, "Cet avertissement n'existe pas.")
    cfg = config.load()
    if acceptations.accepte(cfg, cause):
        return _calcul_etat()
    try:
        le, identifiant = acceptations.accepter(cfg, cause)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _noter("acceptation", CAUSES_ACCEPTABLES[cause], "ecran", avant={"cause": cause}, apres={"cause": cause, "le": le, "id": identifiant},
           annulable=True, detail="Il revient si le mot de passe des papiers change, ou si tu annules cette ligne.")
    return _calcul_etat()


# ================================================================ reprise de l'ancien journal des gestes (2.10.0)

def _cle_reprise(ligne: dict, rang: int) -> str:
    """Clé stable d'une ancienne ligne : son empreinte (date, auteur, texte) et son rang parmi les lignes identiques. Pas de
    marque globale : un Journal refait se rattrape seul au démarrage suivant, sans doublon."""
    graine = "\x1f".join((ligne["le"], ligne["par"], ligne["quoi"]))
    return f"kit-{hashlib.sha1(graine.encode()).hexdigest()[:16]}-{rang}"


def _lignes_a_reprendre(j) -> list[tuple[dict, str]]:
    try:
        c = sqlite3.connect(f"file:{j.chemin}?mode=ro", uri=True, timeout=5)
        try:
            deja = {r[0] for r in c.execute("SELECT cle FROM migrations")}
        finally:
            c.close()
    except sqlite3.Error:
        deja = set()
    vues: dict[str, int] = {}
    sortie = []
    sautees: list[int] = []
    for ligne in journal_ancien.lire_tout(sautees):
        base = _cle_reprise(ligne, 0)[:-2]
        vues[base] = vues.get(base, 0) + 1
        cle = f"{base}-{vues[base] - 1}"
        if cle not in deja:
            sortie.append((ligne, cle))
    if sautees:                                  # K3 : une ligne illisible est sautée, et nommée (une seule ligne au Journal)
        numeros = ", ".join(str(n) for n in sautees)
        log.warning("ancien journal : ligne(s) illisible(s) sautée(s) : %s", numeros)
        cle = "kit-sautees-" + hashlib.sha1(numeros.encode()).hexdigest()[:12]
        if cle not in deja:
            sortie.append(({"le": "", "par": "écran", "quoi": f"Ancien journal : {len(sautees)} ligne(s) illisible(s) sautée(s) (numéro(s) {numeros})"}, cle))
    return sortie


def _ligne_ancienne(ligne: dict) -> dict:
    """Une ancienne ligne pour `migrer`. Date illisible : `le` reste vide (le Journal met l'instant de la reprise) et la date
    d'origine est gardée en clair dans le Détail."""
    detail = "Ancien journal du kit (avant la 2.10.0)."
    le = ligne["le"] or None
    if le:
        try:
            datetime.fromisoformat(le.replace("Z", "+00:00"))
        except ValueError:
            detail += f" Date d'origine illisible : {le[:60]}."
            le = None
    return {"phrase": ligne["quoi"].rstrip(".") + ".", "le": le,
            "origine": "externe" if ligne["par"] == "jeton" else "ecran", "detail": detail}


def _reprendre_lot(j, lot: list[tuple[dict, str]]) -> int:
    """Un essai par ligne : une ligne qui ne passe pas est notée dans les traces et sautée, les autres sont reprises."""
    n = 0
    for ligne, cle in lot:
        try:
            n += j.migrer([_ligne_ancienne(ligne)], cle)
        except Exception as exc:  # noqa: BLE001
            log.warning("ligne de l'ancien journal non reprise (%s)", maison.message_erreur(exc))
    return n


def _reprendre_ancien_journal(j) -> int:
    """Reprise sans perte de `/state/journal.jsonl`, d'un seul tenant (tests, petit fichier : 300 lignes au plus) : chaque
    ligne entre au Journal commun, NON annulable et jamais purgée. Toute erreur est notée, jamais bloquante."""
    try:
        return _reprendre_lot(j, _lignes_a_reprendre(j))
    except Exception as exc:  # noqa: BLE001
        log.warning("reprise de l'ancien journal ratée (%s)", maison.message_erreur(exc))
        return 0


async def _reprendre_en_fond(j, lot: int = 100) -> int:
    """La même reprise, hors du démarrage : par lots, dans un fil ; le kit répond (/health) pendant ce temps."""
    repris = 0
    try:
        restantes = await asyncio.to_thread(_lignes_a_reprendre, j)
        for i in range(0, len(restantes), lot):
            repris += await asyncio.to_thread(_reprendre_lot, j, restantes[i:i + lot])
            await asyncio.sleep(0)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("reprise de l'ancien journal ratée (%s)", maison.message_erreur(exc))
    return repris


# ================================================================ sauvegarde chez l'Anneau (2.5, contrat 1)

@app.get("/externe/sauvegarde")
def externe_sauvegarde(request: Request):
    """Lue chaque nuit par l'Anneau, avec le jeton commun (API_TOKEN n'ouvre pas cette porte).
    Réglages d'usage et version seulement : ni papier, ni clé SSH, ni mot de passe, ni variable."""
    acceptes = maison.jetons()
    if not acceptes:
        raise HTTPException(404, "Not Found")                 # MAISON_JETON vide : porte fermée
    if not maison.jeton_valide(maison.jeton_propose(request.headers), acceptes):
        raise HTTPException(401, "Jeton commun manquant ou invalide.")
    return maison.sauvegarde(sauvegarde.APPLI, __version__, sauvegarde.actuels(config.load()),
                             exclus=sauvegarde.EXCLUS)


# Pour les tests : un faux Anneau (fonction (adresse, jeton) → dict) remplace la demande HTTP
LIRE_ANNEAU = None


def _demander_anneau(le: str = "") -> dict:
    """Demande à l'Anneau ; ses pannes deviennent des messages clairs (404 rien à restaurer, 503 injoignable)."""
    if le:
        try:
            if not sauvegarde.JOUR.match(le):
                raise ValueError(le)
            datetime.fromisoformat(le)                            # « 2026-13-45 » a la bonne forme mais n'est pas une date
        except ValueError as exc:
            raise HTTPException(400, "Date attendue sous la forme AAAA-MM-JJ.") from exc
    if not maison.jeton_a_envoyer():
        raise HTTPException(503, "Jeton commun absent (MAISON_JETON) : l'Anneau ne peut pas être interrogé.")
    try:
        reponse = maison.lire_sauvegarde(sauvegarde.APPLI, le, lire=LIRE_ANNEAU)
    except Exception as exc:                                  # noqa: BLE001 — urllib, réseau, JSON…
        if getattr(exc, "code", None) == 404:
            raise HTTPException(404, "L'Anneau n'a aucune sauvegarde du kit"
                                     f"{' le ' + le if le else ''}.") from exc
        raise HTTPException(503, "L'Anneau ne répond pas : restauration impossible pour l'instant "
                                 f"({exc.__class__.__name__}).") from exc
    if not isinstance(reponse, dict):
        raise HTTPException(503, "Réponse de l'Anneau illisible.")
    if le and not isinstance(reponse.get("reglages"), dict):
        raise HTTPException(404, f"L'Anneau n'a aucune sauvegarde du kit le {le}.")
    return reponse


@app.get("/api/restaurer")
def api_restaurer_voir(le: str = ""):
    if not le:
        dates = _demander_anneau().get("dates") or []
        return {"dates": [d for d in dates if isinstance(d, str)]}
    sauve = _demander_anneau(le)
    return {"le": le, "version": sauve.get("version", ""),
            "differences": maison.differences(sauvegarde.actuels(config.load()), sauve["reglages"],
                                              sauvegarde.EXCLUS)}


@app.post("/api/restaurer")
def api_restaurer(corps: dict = Body(...)):
    """Applique les réglages d'une sauvegarde qui diffèrent d'aujourd'hui. Refusé en lecture seule (2.5.1,
    choix du propriétaire). Les valeurs passent par les mêmes contrôles que l'écran."""
    exiger_ecriture("dans les réglages du kit")
    le = str(corps.get("le", ""))
    if not le:
        raise HTTPException(400, "Choisis la date de la sauvegarde à restaurer.")
    sauve = _demander_anneau(le)
    actuels = sauvegarde.actuels(config.load())
    diffs = maison.differences(actuels, sauve["reglages"], sauvegarde.EXCLUS)
    if diffs:
        nouveaux = {**actuels, **{d["cle"]: d["sauve"] for d in diffs}}
        try:
            with _TRAVAIL:
                ecrits.enregistrer_reglages(sauvegarde.corps_ecran(nouveaux))
        except ecrits.Refus as exc:
            raise HTTPException(422, f"Sauvegarde du {le} non appliquée : {exc}") from exc
    if diffs:
        _noter_reglages(actuels, nouveaux, f"Réglages restaurés depuis la sauvegarde du {historique.date_courte(le)}",
                        quoi="restauration")
    return {"le": le, "appliques": [d["cle"] for d in diffs], **api_reglages()}


# ================================================================ Journal commun (routes)
# AVANT la route qui sert l'interface (adresse fourre-tout), APRÈS la garde et la lecture seule.
historique.monter(app, _session_ok, exiger_ecriture)


# ================================================================ interface

@app.get("/{chemin:path}")
def interface(chemin: str):
    if chemin.startswith("api/"):
        raise HTTPException(404, "Adresse inconnue.")
    fichier = (STATIQUE / chemin).resolve() if chemin else None
    if fichier and fichier.is_file() and STATIQUE.resolve() in fichier.parents:
        return FileResponse(fichier)
    index = STATIQUE / "index.html"
    if index.is_file():
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return JSONResponse({"detail": "Interface non compilée."}, status_code=404)
