"""2.10.0 (charte commune 0.17.0) : secrets, origine, Journal commun, « J'accepte », changelog."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, main, status
from app.main import ETAT  # noqa: F401

from .conftest import JETON, MDP, MDP_PAPIERS, brancher_liseuse
from .test_api import client, ecran  # noqa: F401  (fixtures communes)

RACINE = Path(__file__).resolve().parents[1]
COURT = "court-11car"
AUTRE = "tout-autre-mot-de-passe"


def test_aucune_valeur_secrete_dans_aucune_reponse_de_lecture(ecran, monkeypatch):
    monkeypatch.setenv("MAISON_JETON", "jeton-commun-essai-123")
    monkeypatch.setenv("ANNEAU_CLE", "cle-anneau-essai-123456")
    secrets = [MDP, JETON, MDP_PAPIERS, "jeton-commun-essai-123", "cle-anneau-essai-123456"]
    for chemin in ("/api/etat", "/api/livres", "/api/reglages", "/api/journal", "/api/changelog", "/api/maison/services",
                   "/api/maison/a-traiter", "/api/session", "/status", "/health", "/api/restaurer"):
        r = ecran.get(chemin)
        for s in secrets:
            assert s not in r.text, (chemin, s)
    assert "user" not in ecran.get("/api/reglages").json()["liseuse"]       # l'utilisateur SSH ne sort pas non plus
    texte = json.dumps(ecran.get("/api/maison/services").json())
    assert "127.0.0.1" not in texte and "192.168" not in texte               # aucune adresse privée sur les fiches


def test_une_ecriture_d_un_autre_site_est_refusee(ecran):
    autre = {"Origin": "https://autre.exemple", "Sec-Fetch-Site": "cross-site"}
    assert ecran.post("/api/generer", headers=autre).status_code == 403
    assert ecran.post("/api/maison/services/liseuse/verifier", headers=autre).status_code == 403
    assert ecran.post("/api/maison/services/liseuse/verifier", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_le_changelog_est_dans_l_image_et_lu():
    dockerfile = RACINE / "Dockerfile"
    if not dockerfile.exists():                                   # dans l'image, le Dockerfile n'est pas là : le changelog, si
        assert (RACINE / "CHANGELOG.md").exists()
        return
    assert "COPY CHANGELOG.md" in dockerfile.read_text(encoding="utf-8")


def test_changelog_route(ecran):
    r = ecran.get("/api/changelog")
    assert r.status_code == 200 and "2.10.0" in r.text


def test_le_dossier_de_donnees_est_surveille(ecran):
    etat = ecran.get("/api/etat").json()
    assert etat["donnees_ecriture"] is True and etat["tuiles"]["donnees"]["nombre"] == 0


# ---------------------------------------------------------------- « J'accepte »

@pytest.fixture()
def court(jeu, monkeypatch):
    monkeypatch.setenv("PAPIERS_PASSWORD", COURT)
    main.ETAT.clear()
    brancher_liseuse(monkeypatch)
    with TestClient(main.app) as c:
        assert c.post("/api/connexion", json={"mot_de_passe": MDP}).status_code == 200
        yield c
    main.ETAT.clear()


def _tuile(c):
    return c.get("/api/etat").json()["tuiles"]["papiers-court"]["nombre"]


def test_j_accepte_fait_taire_l_avertissement_pour_ce_mot_de_passe(court, monkeypatch):
    assert _tuile(court) == 1
    anneau = {t["id"]: t["nombre"] for t in court.get("/api/maison/a-traiter").json()["tuiles"]}
    assert anneau["papiers-court"] == 1
    assert court.post("/api/avertissements/papiers-court/accepter").status_code == 200
    assert _tuile(court) == 0
    assert {t["id"]: t["nombre"] for t in court.get("/api/maison/a-traiter").json()["tuiles"]}["papiers-court"] == 0
    # jamais le mot de passe, ni son empreinte, nulle part
    fichier = (config.STATE / "status.json").read_text(encoding="utf-8")
    assert COURT not in fichier and COURT not in court.get("/api/journal").text
    assert "acceptations" not in court.get("/status").text
    # le mot de passe change : l'avertissement revient (la valeur ne se garde pas, seulement une empreinte)
    monkeypatch.setenv("PAPIERS_PASSWORD", "autre-court")
    assert _tuile(court) == 1
    monkeypatch.setenv("PAPIERS_PASSWORD", COURT)
    assert _tuile(court) == 0


def test_j_accepte_est_au_journal_et_s_annule(court):
    court.post("/api/avertissements/papiers-court/accepter")
    lignes = court.get("/api/journal").json()["lignes"]
    ligne = next(l for l in lignes if "accepté" in l["phrase"])
    assert ligne["annulable"] and ligne["origine"] == "ecran"
    assert court.post(f"/api/journal/{ligne['id']}/annuler").status_code == 200
    assert _tuile(court) == 1


def test_une_acceptation_ne_s_annule_pas_si_elle_a_change(court, monkeypatch):
    court.post("/api/avertissements/papiers-court/accepter")
    ligne = next(l for l in court.get("/api/journal").json()["lignes"] if "accepté" in l["phrase"])
    monkeypatch.setenv("PAPIERS_PASSWORD", "autre-court")
    court.post("/api/avertissements/papiers-court/accepter")            # une autre acceptation, pour l'autre mot de passe
    r = court.post(f"/api/journal/{ligne['id']}/annuler")
    assert r.status_code == 409 and "refaite depuis" in r.text


def test_j_accepte_inconnu_ou_sans_objet(ecran, monkeypatch):
    assert ecran.post("/api/avertissements/inconnu/accepter").status_code == 404
    assert ecran.post("/api/avertissements/papiers-court/accepter").status_code == 422     # mot de passe assez long : rien à accepter


def test_j_accepte_est_permis_en_lecture_seule(court, monkeypatch):
    monkeypatch.setenv("KIT_LECTURE_SEULE", "1")
    assert court.post("/api/avertissements/papiers-court/accepter").status_code == 200


# ---------------------------------------------------------------- Journal commun et reprise de l'ancien

def test_un_geste_ecrit_une_phrase_au_journal(ecran):
    ecran.post("/api/generer")
    phrases = [l["phrase"] for l in ecran.get("/api/journal").json()["lignes"]]
    assert any(p.endswith(".") and "refabriqué" in p for p in phrases)


def test_reglage_annulable_seulement_si_inchange(ecran):
    r = ecran.get("/api/reglages").json()
    corps = {"titre_foyer": "Maison du Verger", "scrutation_secondes": r["scrutation_secondes"],
             "liseuse": {"host": r["liseuse"]["host"], "port": r["liseuse"]["port"], "dossier": r["liseuse"]["dossier"]}}
    assert ecran.put("/api/reglages", json=corps).status_code == 200
    ligne = next(l for l in ecran.get("/api/journal").json()["lignes"] if l["annulable"] and "foyer" in l["phrase"].lower())
    corps["titre_foyer"] = "Maison des Tilleuls 2"
    ecran.put("/api/reglages", json=corps)
    refus = ecran.post(f"/api/journal/{ligne['id']}/annuler")
    assert refus.status_code == 409
    assert config.load().titre_foyer == "Maison des Tilleuls 2"


def test_l_ancien_journal_est_repris_sans_perte_ni_doublon(jeu, monkeypatch):
    from app import journal_ancien
    journal_ancien.CHEMIN.write_text("\n".join(json.dumps(l) for l in [
        {"le": "2026-12-01T10:00:00+00:00", "par": "ecran", "quoi": "Kit livré sur la liseuse"},
        {"le": "2026-12-02T10:00:00+00:00", "par": "ecran", "quoi": "Kit livré sur la liseuse"}]) + "\n", encoding="utf-8")
    main.ETAT.clear()
    brancher_liseuse(monkeypatch)
    for _ in range(2):                                                       # deux démarrages : pas de doublon
        with TestClient(main.app) as c:
            c.post("/api/connexion", json={"mot_de_passe": MDP})
            phrases = [l["phrase"] for l in c.get("/api/journal", params={"page": 1}).json()["lignes"]]
            assert sum("livré" in p for p in phrases) == 2, phrases
    main.ETAT.clear()


def test_reprise_robuste_date_illisible_ligne_illisible_et_identiques(jeu, monkeypatch):
    from app import journal_ancien
    journal_ancien.CHEMIN.write_text("\n".join([
        json.dumps({"le": "2026-12-01T10:00:00+00:00", "par": "ecran", "quoi": "Kit livré sur la liseuse"}),
        json.dumps({"le": "2026-12-01T10:00:00+00:00", "par": "ecran", "quoi": "Kit livré sur la liseuse"}),
        json.dumps({"le": "hier soir", "par": "jeton", "quoi": "Un geste à date cassée"}),
        "{ pas du json",
        json.dumps({"le": "2026-12-03T10:00:00+00:00", "par": "ecran", "quoi": "Dernier geste"})]) + "\n", encoding="utf-8")
    main.ETAT.clear()
    brancher_liseuse(monkeypatch)
    for _ in range(2):
        with TestClient(main.app) as c:
            c.post("/api/connexion", json={"mot_de_passe": MDP})
            lignes = c.get("/api/journal").json()["lignes"]
            phrases = [l["phrase"] for l in lignes]
            assert sum("Kit livré sur la liseuse." == p for p in phrases) == 2, phrases
            assert any("date cassée" in p for p in phrases) and any("Dernier geste" in p for p in phrases)
            assert sum("illisible" in p and "4" in p for p in phrases) == 1, phrases        # nommée, une seule fois
    cassee = next(l for l in lignes if "date cassée" in l["phrase"])
    assert "hier soir" in json.dumps(cassee)                      # la date d'origine est gardée dans le Détail
    main.ETAT.clear()


# ---------------------------------------------------------------- relecture d'Ultron (K1, K2, K4, K5, K8)

def test_le_journal_et_ses_copies_vivent_dans_le_dossier_d_etat(ecran):
    assert (config.STATE / "journal.db").exists() and not (config.DATA / "journal.db").exists()


def test_un_journal_resté_dans_les_donnees_est_deplace(jeu, monkeypatch):
    main.ETAT.clear()
    brancher_liseuse(monkeypatch)
    with TestClient(main.app):
        pass
    (config.STATE / "journal.db").rename(config.DATA / "journal.db")        # comme si une version l'avait laissé là
    main.ETAT.clear()
    with TestClient(main.app):
        assert (config.STATE / "journal.db").exists() and not (config.DATA / "journal.db").exists()
    main.ETAT.clear()


def _echec_livraison(client, monkeypatch):
    def rate(cfg):
        raise OSError("Unable to connect to port 2222 on 192.0.2.77")
    monkeypatch.setattr("app.sync.livrer", rate)


def test_une_livraison_ratee_est_notee_ratee_avec_sa_raison_en_detail(ecran, monkeypatch):
    _echec_livraison(ecran, monkeypatch)
    ecran.post("/api/livrer")
    lignes = ecran.get("/api/journal").json()["lignes"]
    ratee = next(l for l in lignes if l["phrase"] == "Livraison ratée.")
    assert "192.0.2.77" in json.dumps(ratee) and not any(l["phrase"] == "Kit livré sur la liseuse." for l in lignes)
    # K4 : la phrase gardée dans l'état et montrée partout est nettoyée
    erreur = ecran.get("/status").json()["derniere_erreur"]
    assert "192.0.2.77" not in erreur and "livraison a échoué" in erreur
    assert "192.0.2.77" not in json.dumps(ecran.get("/api/etat").json()) and "192.0.2.77" not in ecran.get("/api/maison/a-traiter").text


def test_une_livraison_reussie_est_notee_apres_coup(ecran):
    ecran.post("/api/livrer")
    assert any(l["phrase"] == "Kit livré sur la liseuse." for l in ecran.get("/api/journal").json()["lignes"])


INTERNES = ("sources", "papier_instantane", "essai", "disparitions_acceptees", "dernier_appel_jeton", "acceptations")
PORTEUR = {"Authorization": f"Bearer {JETON}"}


def test_une_seule_forme_publique_de_l_etat(court, monkeypatch):
    court.post("/api/avertissements/papiers-court/accepter")
    court.post("/api/papier/imprime", headers=PORTEUR)
    for chemin in ("/generer", "/synchroniser", "/papier/imprime"):
        corps = court.post(chemin, headers=PORTEUR).json()
        for cle in INTERNES:
            assert cle not in corps, (chemin, cle)
        assert "a_traiter" in corps and "version" in corps, chemin
    for cle in INTERNES:
        assert cle not in court.get("/status").json()


def test_l_avertissement_accepte_ne_sort_plus_et_n_a_jamais_de_nombre(court):
    court.post("/generer", headers=PORTEUR)
    texte = court.get("/status").text
    assert "11 caractères" not in texte and "mot de passe des papiers court" in texte      # non accepté : dit, sans nombre
    court.post("/api/avertissements/papiers-court/accepter")
    assert "mot de passe des papiers court" not in court.get("/status").text                 # accepté : plus dans le capteur
    assert court.get("/status").json()["a_traiter"] == court.get("/api/etat").json()["total"]


def test_un_bloc_n_envoie_que_ses_cles(ecran):
    avant = ecran.get("/api/reglages").json()
    assert ecran.put("/api/reglages", json={"titre_foyer": "Maison du Verger"}).status_code == 200
    apres = ecran.get("/api/reglages").json()
    assert apres["titre_foyer"] == "Maison du Verger" and apres["liseuse"] == avant["liseuse"]
    assert apres["scrutation_secondes"] == avant["scrutation_secondes"]
    assert ecran.put("/api/reglages", json={"scrutation_secondes": 90}).status_code == 200
    assert ecran.get("/api/reglages").json()["titre_foyer"] == "Maison du Verger"


# ---------------------------------------------------------------- K12 : annulations et export

def _ligne(c, debut):
    return next(l for l in c.get("/api/journal").json()["lignes"] if l["phrase"].startswith(debut) and l["annulable"])


def test_papier_retire_s_annule_et_ne_nomme_aucun_papier(ecran):
    avant = ecran.get("/api/livres").json()["papiers"]
    nom = avant[0]["nom"]
    ecran.post("/api/papiers/retirer", json={"nom": nom})
    assert not ecran.get("/api/livres").json()["papiers"]
    ligne = _ligne(ecran, "Un papier retiré")
    assert nom not in json.dumps(ecran.get("/api/journal").json())
    assert ecran.post(f"/api/journal/{ligne['id']}/annuler").status_code == 200
    assert [p["nom"] for p in ecran.get("/api/livres").json()["papiers"]] == [nom]


def test_papier_retire_puis_efface_ne_s_annule_plus(ecran):
    nom = ecran.get("/api/livres").json()["papiers"][0]["nom"]
    ecran.post("/api/papiers/retirer", json={"nom": nom})
    ident = ecran.get("/api/livres").json()["retires"][0]["id"]
    ecran.post("/api/papiers/effacer", json={"id": ident})
    assert ecran.post(f"/api/journal/{_ligne(ecran, 'Un papier retiré')['id']}/annuler").status_code == 409


def test_numero_supprime_s_annule_seulement_si_la_liste_n_a_pas_bouge(ecran):
    avant = ecran.get("/api/livres").json()["numeros"][0]["numeros"]
    ecran.delete("/api/numeros/0/0")
    assert len(ecran.get("/api/livres").json()["numeros"][0]["numeros"]) == len(avant) - 1
    assert ecran.post(f"/api/journal/{_ligne(ecran, 'Un numéro public supprimé')['id']}/annuler").status_code == 200
    apres = ecran.get("/api/livres").json()["numeros"][0]["numeros"]
    assert [n["nom"] for n in apres] == [n["nom"] for n in avant]
    ecran.delete("/api/numeros/0/0")
    ligne = _ligne(ecran, "Un numéro public supprimé")
    ecran.post("/api/numeros/0", json={"nom": "Ajout", "numero": "05 00 00 00 99"})        # la liste a bougé
    assert ecran.post(f"/api/journal/{ligne['id']}/annuler").status_code == 409


def test_guide_retire_s_annule(ecran):
    guides = ecran.get("/api/livres").json()["guides"]
    if not guides:
        pytest.skip("pas de guide dans le jeu")
    ecran.delete("/api/guides/0")
    assert len(ecran.get("/api/livres").json()["guides"]) == len(guides) - 1
    assert ecran.post(f"/api/journal/{_ligne(ecran, 'Un guide retiré')['id']}/annuler").status_code == 200
    assert [g["titre"] for g in ecran.get("/api/livres").json()["guides"]] == [g["titre"] for g in guides]


def test_le_telechargement_du_livre_des_papiers_est_au_journal(ecran):
    from app import generate
    ecran.post("/api/generer")
    assert ecran.get("/api/livres/fichier", params={"nom": generate.NOM_05}).status_code == 200
    assert any("papiers (chiffré) a été téléchargé" in l["phrase"] for l in ecran.get("/api/journal").json()["lignes"])
