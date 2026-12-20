"""Contrat 4 (socle 0.12.0) : GET /api/maison/a-traiter, les nombres « À traiter » lus par l'Anneau.
Données inventées (jeu de tests) ; mêmes nombres que l'écran (/api/etat)."""
import pytest
from fastapi.testclient import TestClient

from app import etat, main, maison
from tests.conftest import MDP, brancher_liseuse

CLE = "cle-anneau-de-test-1234567890"
JETON = "jeton-commun-de-test-12345"
IDS = ["erreur", "disparition", "modifie", "liseuse", "papier", "essai", "completer", "verifier", "guides", "papiers-court",
       "silence", "donnees"]


@pytest.fixture()
def client(jeu, monkeypatch):
    for v in ("MAISON_JETON", "MAISON_JETON_ANCIEN", "ANNEAU_CLE", "MAISON_LECTURE_SEULE", "KIT_LECTURE_SEULE"):
        monkeypatch.delenv(v, raising=False)
    main.ETAT.clear()
    main.A_TRAITER.oublier()
    brancher_liseuse(monkeypatch)
    with TestClient(main.app) as c:
        yield c
    main.ETAT.clear()
    main.A_TRAITER.oublier()


def _nombres(reponse):
    return {t["id"]: t["nombre"] for t in reponse.json()["tuiles"]}


def test_acces_session_ou_cle_anneau_seulement(client, monkeypatch):
    assert client.get("/api/maison/a-traiter").status_code == 401
    monkeypatch.setenv("MAISON_JETON", JETON)
    assert client.get("/api/maison/a-traiter", headers={"Authorization": f"Bearer {JETON}"}).status_code == 401
    monkeypatch.setenv("ANNEAU_CLE", CLE)
    r = client.get("/api/maison/a-traiter", headers={"Authorization": f"Bearer {CLE}"})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json()["contrat"] == maison.CONTRAT_A_TRAITER and r.json()["lien"] == "#/a-traiter"
    assert client.get("/api/maison/a-traiter", headers={"Authorization": "Bearer mauvaise"}).status_code == 401
    assert client.post("/api/maison/a-traiter", headers={"Authorization": f"Bearer {CLE}"}).status_code == 405


def test_ids_et_nombres_egaux_a_ceux_de_l_ecran(client, monkeypatch):
    monkeypatch.setenv("ANNEAU_CLE", CLE)
    entete = {"Authorization": f"Bearer {CLE}"}
    assert client.post("/api/connexion", json={"mot_de_passe": MDP}).status_code == 200
    r = client.get("/api/maison/a-traiter", headers=entete)
    assert r.status_code == 200
    assert [t["id"] for t in r.json()["tuiles"]] == IDS            # « À savoir » (information) n'est pas publiée
    ecran = client.get("/api/etat").json()["tuiles"]
    assert _nombres(r) == {cle: ecran[cle]["nombre"] for cle in IDS}
    assert all(t["lien"] == f"#/a-traiter?tuile={t['id']}" for t in r.json()["tuiles"])
    assert _nombres(r)["essai"] == 1 and _nombres(r)["liseuse"] == 1     # jeu inventé : jamais essayé, pas livré
    assert "Plomberie" not in str(r.json()) and "Camille" not in str(r.json())


def test_un_geste_change_le_nombre_et_la_lecture_suivante_le_voit(client, monkeypatch):
    monkeypatch.setenv("ANNEAU_CLE", CLE)
    entete = {"Authorization": f"Bearer {CLE}"}
    assert client.post("/api/connexion", json={"mot_de_passe": MDP}).status_code == 200
    assert _nombres(client.get("/api/maison/a-traiter", headers=entete))["essai"] == 1     # mis en mémoire 60 s
    points = {p["cle"]: True for p in etat.POINTS_ESSAI}
    assert client.post("/api/essai", json={"points": points}).status_code == 200
    r = client.get("/api/maison/a-traiter", headers=entete)
    assert _nombres(r)["essai"] == 0
    assert _nombres(r) == {cle: client.get("/api/etat").json()["tuiles"][cle]["nombre"] for cle in IDS}


def test_un_geste_refuse_n_empeche_pas_la_lecture(client, monkeypatch):
    monkeypatch.setenv("ANNEAU_CLE", CLE)
    entete = {"Authorization": f"Bearer {CLE}"}
    client.post("/api/connexion", json={"mot_de_passe": MDP})
    assert client.post("/api/essai", json={"points": {}}).status_code == 422
    assert client.get("/api/maison/a-traiter", headers=entete).status_code == 200
