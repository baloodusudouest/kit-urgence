"""Tests d'écran du kit, sur PC et sur iPhone, contre un jeu inventé et une fausse liseuse."""
from __future__ import annotations

import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
RACINE = Path(__file__).resolve().parents[2]
MDP = "mot-de-passe-essai"


@pytest.fixture(scope="module")
def adresse():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "tests.interface.serveur", str(port)], cwd=RACINE,
                            stdout=subprocess.PIPE, text=True)
    base = f"http://127.0.0.1:{port}"
    for _ in range(300):
        try:
            if urllib.request.urlopen(base + "/health", timeout=1).status == 200:
                break
        except OSError:
            time.sleep(0.1)
    else:
        proc.terminate()
        pytest.fail("Le kit de démonstration n'a pas démarré.")
    yield base
    proc.terminate()


@pytest.fixture(scope="module")
def navigateur():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture(params=["pc", "iphone"])
def page(request, navigateur, adresse):
    mobile = request.param == "iphone"
    ctx = navigateur.new_context(viewport={"width": 390, "height": 844} if mobile else {"width": 1280, "height": 860},
                                 is_mobile=mobile, has_touch=mobile)
    pg = ctx.new_page()
    pg.set_default_timeout(10000)
    pg.mobile = mobile
    erreurs = []
    pg.on("pageerror", lambda e: erreurs.append(str(e)))
    pg.goto(adresse)
    pg.get_by_label(re.compile("Mot de passe")).fill(MDP)
    pg.get_by_role("button", name="Se connecter").click()
    pg.get_by_role("heading", level=1, name="Kit", exact=True).wait_for()     # l'appli s'ouvre sur son Kit
    pg.locator("#phrase").wait_for()
    yield pg
    assert not erreurs, erreurs
    ctx.close()


def aller(page, nom):
    page.locator(f"nav a[aria-label^='{nom}']").click()
    page.get_by_role("heading", level=1, name=nom).wait_for()


def tuile(page, nom):
    return page.locator("button", has=page.locator(".nom-tuile", has_text=re.compile(f"^{re.escape(nom)}$")))


def supprimer(page, racine, nom):
    """Un geste d'effacement (BoutonMaintenu). PC à la souris : appui maintenu 1,5 s. iPhone : « nom » puis « Valider »."""
    bouton = racine.get_by_role("button", name=nom, exact=True)
    if page.mobile:
        bouton.click()
        valider = racine.get_by_role("button", name=re.compile("^Valider"))
        valider.wait_for()
        page.wait_for_timeout(700)                                  # la garde contre le double toucher
        valider.click()
    else:
        bouton.hover()
        page.mouse.down()
        page.wait_for_timeout(1800)
        page.mouse.up()


def ouvrir_journal(page):
    zone = page.get_by_role("region", name="Journal")
    zone.wait_for()
    zone.get_by_text(re.compile("Dernières lignes|Le journal est vide")).first.wait_for()
    bloc = zone.locator("details[data-repliable]").first
    if bloc.count() and bloc.get_attribute("open") is None:      # plus de 5 lignes : replié au départ
        bloc.locator("> summary").click()
    return zone


def test_mauvais_mot_de_passe(navigateur, adresse):
    pg = navigateur.new_page()
    pg.goto(adresse)
    pg.get_by_label(re.compile("Mot de passe")).fill("faux")
    pg.get_by_role("button", name="Se connecter").click()
    pg.get_by_role("alert").wait_for()
    assert pg.locator("#phrase").count() == 0
    pg.close()


def test_l_appli_s_ouvre_sur_le_kit_avec_un_rail_dans_l_ordre(page):
    """Format commun : l'icône et le nom en haut du rail (PC), À traiter en premier, Connexion et Réglages en dernier,
    la version en bas ; aucun surtitre ; la phrase d'état est celle du Kit."""
    assert "essayé" in page.locator("#phrase").inner_text()
    noms = page.evaluate("[...document.querySelectorAll('nav[aria-label=Sections] a')].map(a => a.getAttribute('aria-label'))")
    assert [re.split(r"[ ,]", n)[0] for n in noms] == ["À", "Kit", "Connexion", "Réglages"], noms
    assert noms[0].startswith("À traiter")
    assert page.locator("main p.etiquette").count() == 0            # plus de surtitre
    if not page.mobile:
        assert page.locator("nav[aria-label=Sections] img[src='/icone.svg']").is_visible()
        assert "Kit d'urgence" in page.locator("nav[aria-label=Sections]").inner_text()
        page.locator("nav button[data-version]").click()
        page.get_by_role("dialog").wait_for()                       # le changelog
        page.get_by_role("dialog").get_by_text("2.10.0").first.wait_for()
        page.keyboard.press("Escape")
        page.get_by_role("dialog").wait_for(state="detached")
    else:
        aller(page, "Réglages")                                     # iPhone : la version est en bas de Réglages
        page.get_by_role("button", name=re.compile("^Nouveautés de la version")).click()
        page.get_by_role("dialog").wait_for()
        page.keyboard.press("Escape")


def test_a_traiter_ne_montre_que_ce_qui_attend_une_decision(page):
    aller(page, "À traiter")
    for nom in ("Essai du kit", "À compléter", "Numéros à vérifier", "Guides incomplets", "Mot de passe des papiers court"):
        tuile(page, nom).wait_for()                       # les tuiles arrivent après la lecture de l'état
        assert tuile(page, nom).count() == 1, nom
    assert tuile(page, "Erreur").count() == 0                       # une tuile à zéro s'efface
    assert page.locator("#phrase").count() == 0                     # plus de phrase d'état ici : elle est sur le Kit
    tuile(page, "Guides incomplets").click()
    assert "il manque" in page.get_by_role("region", name="Guides incomplets").inner_text()
    compteur = page.locator("nav[aria-label=Sections] a[aria-label^='À traiter']").get_attribute("aria-label")
    assert re.search(r", \d+$", compteur), compteur                 # le nombre du rail est celui de l'écran


def test_j_accepte_un_mot_de_passe_court_puis_je_annule(page):
    """Remarque du propriétaire : le seuil reste à 12, et « J'accepte » fait taire l'avertissement pour CE mot de passe ; le geste
    est au Journal et s'annule (l'avertissement revient)."""
    aller(page, "À traiter")
    avant = int(re.search(r", (\d+)$", page.locator("nav[aria-label=Sections] a[aria-label^='À traiter']").get_attribute("aria-label")).group(1))
    tuile(page, "Mot de passe des papiers court").click()
    region = page.get_by_role("region", name="Mot de passe des papiers court")
    assert "court" in region.inner_text() and "12" in region.inner_text()
    region.get_by_role("button", name="J'accepte").click()
    page.locator("#message", has_text="C'est noté").wait_for()
    assert tuile(page, "Mot de passe des papiers court").count() == 0
    page.wait_for_function("(n) => { const a = document.querySelector(\"nav[aria-label=Sections] a[aria-label^='À traiter']\"); return !a || !a.getAttribute('aria-label').endsWith(', ' + n) }", arg=str(avant))
    assert "acceptations" not in page.evaluate("fetch('/status').then(r => r.text())")     # l'empreinte ne sort jamais
    aller(page, "Réglages")
    zone = ouvrir_journal(page)
    ligne = zone.locator("li", has_text="Avertissement accepté").first
    assert re.search(r"\d{4}-\d{2}-\d{2}", ligne.inner_text()) is None      # pas de date au format machine
    ligne.get_by_role("button", name="Annuler", exact=True).click()
    page.get_by_role("region", name="Journal").get_by_text(re.compile("annulée", re.I)).first.wait_for()
    aller(page, "À traiter")
    tuile(page, "Mot de passe des papiers court").wait_for()          # il revient : l'état de départ est rétabli


def test_rien_ne_deborde_et_les_boutons_se_touchent(page):
    for nom in ("À traiter", "Kit", "Connexion", "Réglages"):
        aller(page, nom)
        largeur = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
        assert largeur[0] <= largeur[1], (nom, largeur)
        if page.mobile:
            petits = page.evaluate("""() => [...document.querySelectorAll('main button, nav a')]
                .filter(e => e.offsetParent && (e.getBoundingClientRect().height < 36)).map(e => e.textContent.trim())""")
            assert not petits, (nom, petits)


def test_noter_l_essai_demande_les_quatre_points(page):
    aller(page, "À traiter")
    tuile(page, "Essai du kit").click()
    noter = page.get_by_role("button", name="Noter l'essai")
    assert noter.is_disabled()
    cases = page.get_by_role("checkbox")
    assert cases.count() == 4
    for i in range(3):
        cases.nth(i).check()
    assert noter.is_disabled()


def test_les_papiers_ne_montrent_que_des_noms(page):
    aller(page, "Kit")
    page.get_by_role("button", name=re.compile("Papiers")).click()
    liste = page.get_by_role("list", name="Papiers", exact=True)
    assert "01-carte.png" in liste.inner_text()
    assert page.locator("main img").count() == 0                    # aucun aperçu
    lien = page.get_by_role("link", name=re.compile("Télécharger"))
    assert "chiffré" in lien.inner_text() and "Papiers" in lien.get_attribute("href")


def test_les_contacts_se_lisent_et_les_textes_s_ouvrent(page):
    aller(page, "Kit")
    page.get_by_role("button", name=re.compile("^Contacts")).click()
    contacts = page.get_by_role("list", name="Contacts").inner_text()
    assert "Camille Voisin" in contacts and "06 00 00 00 02" in contacts
    page.get_by_role("button", name=re.compile("^Procédures")).click()
    page.get_by_role("list", name="Textes").get_by_role("button").first.click()
    page.locator("textarea").wait_for()
    assert len(page.locator("textarea").input_value()) > 100




# ---------------------------------------------------------------- 2.1.0 : écrire depuis l'écran
# Ces tests changent le jeu : ils viennent après ceux qui le lisent, et chacun défait ce qu'il a fait
# ou travaille sur un objet qu'il crée.

def ouvrir_livre(page, nom):
    aller(page, "Kit")
    page.locator("li > button", has_text=re.compile(nom)).first.click()


def test_ecrire_un_texte_et_revenir_a_l_ancien(page):
    ouvrir_livre(page, "Procédures")
    page.get_by_role("list", name="Textes").get_by_role("button", name=re.compile("^Eau")).click()
    zone = page.locator("textarea")
    zone.wait_for()
    avant = zone.input_value()
    enregistrer = page.get_by_role("button", name="Enregistrer")
    assert enregistrer.is_disabled()                                # rien n'a changé : rien à enregistrer
    marque = "Ligne ajoutée pendant l'essai " + ("iPhone" if page.mobile else "PC")
    zone.fill(avant + "\n" + marque + "\n")
    enregistrer.click()
    page.get_by_role("status").filter(has_text="Enregistré").wait_for()
    versions = page.get_by_role("list", name="Versions")
    versions.get_by_role("button", name="Revenir à cette version").first.click()
    page.get_by_role("status").filter(has_text="Ancienne version remise").wait_for()
    assert marque not in zone.input_value()


def test_deposer_ranger_retirer_remettre_un_papier(page, tmp_path):
    ouvrir_livre(page, "Papiers")
    nom = "permis-iphone.png" if page.mobile else "permis-pc.png"
    from tests.conftest import PNG
    fichier = tmp_path / nom
    fichier.write_bytes(PNG)
    page.locator("input[type=file][aria-label='Déposer des papiers']").set_input_files(str(fichier))
    page.locator("#message-papiers", has_text="déposé").wait_for()
    liste = page.get_by_role("list", name="Papiers", exact=True)
    liste.locator("li", has_text=nom.split(".")[0]).wait_for()
    assert page.locator("main img").count() == 0                    # toujours aucun aperçu
    depose = liste.locator("li", has_text=nom.split(".")[0])
    depose.get_by_role("button", name=re.compile("^Monter")).click()
    page.locator("#message-papiers", has_text="Ordre changé").wait_for()
    depose = liste.locator("li", has_text=nom.split(".")[0])
    supprimer(page, depose, "Retirer")
    page.locator("#message-papiers", has_text="mis de côté").wait_for()
    cote = page.get_by_role("list", name="Papiers mis de côté")
    ligne = cote.locator("li", has_text=nom.split(".")[0])
    if not page.mobile:                                              # jamais en un seul clic
        ligne.get_by_role("button", name="Effacer définitivement").click()
        page.wait_for_timeout(300)
        assert ligne.count() == 1
    supprimer(page, ligne, "Effacer définitivement")
    page.locator("#message-papiers", has_text="effacé").wait_for()
    assert nom.split(".")[0] not in page.locator("main").inner_text()


def test_glisser_deposer_un_papier(page):
    """2.1.1 : un fichier lâché sur la zone est déposé ; un fichier d'un autre type est écarté."""
    import base64
    from tests.conftest import PNG
    ouvrir_livre(page, "Papiers")
    nom = "glisse-iphone.png" if page.mobile else "glisse-pc.png"
    zone = page.get_by_role("group", name="Déposer des papiers")
    donnees = page.evaluate_handle("""([b64, nom]) => {
        const octets = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
        const dt = new DataTransfer()
        dt.items.add(new File([octets], nom, { type: 'image/png' }))
        dt.items.add(new File(['bonjour'], 'note.txt', { type: 'text/plain' }))
        return dt
    }""", [base64.b64encode(PNG).decode(), nom])
    zone.dispatch_event("dragover", {"dataTransfer": donnees})
    assert "Lâche ici" in zone.inner_text()
    zone.dispatch_event("drop", {"dataTransfer": donnees})
    page.locator("#message-papiers", has_text="1 fichier(s) déposé(s)").wait_for()
    assert page.get_by_text("1 fichier(s) écarté(s)").count() == 1
    liste = page.get_by_role("list", name="Papiers", exact=True)
    depose = liste.locator("li", has_text=nom.split(".")[0])
    depose.wait_for()                                               # la liste se relit après le message
    assert "note" not in liste.inner_text()
    supprimer(page, depose, "Retirer")                              # on range derrière soi
    page.locator("#message-papiers", has_text="mis de côté").wait_for()


def test_corriger_un_numero(page):
    ouvrir_livre(page, "Contacts")
    mairie = page.get_by_role("list", name="Commune et santé").locator("> li", has_text="Mairie")
    mairie.get_by_role("button", name="Modifier").click()
    numero = "05 55 00 00 4" + ("2" if page.mobile else "1")
    mairie.get_by_label("Numéro").fill(numero)
    mairie.get_by_role("button", name="Enregistrer").click()
    page.get_by_role("status").filter(has_text="Numéro enregistré").wait_for()
    assert numero in page.get_by_role("list", name="Commune et santé").locator("> li", has_text="Mairie").inner_text()


def test_un_guide_sans_adresse_officielle_n_entre_pas(page):
    aller(page, "Kit")
    page.get_by_role("button", name="Ajouter un guide").click()
    enregistrer = page.locator("#guides form").get_by_role("button", name="Enregistrer")
    assert enregistrer.is_disabled()                                # pas de fichier : pas de bouton
    assert page.locator("#guides form input[required]").count() == 3   # titre, éditeur, adresse (le fichier : bouton éteint sans lui)
    assert page.locator("#guides form").get_by_role("group", name="Fichier du guide").count() == 1


def test_un_lien_de_a_traiter_ouvre_le_bon_texte(page):
    aller(page, "À traiter")
    tuile(page, "À compléter").click()
    # plus de 5 passages : la liste part repliée, on l'ouvre (socle 0.15.0)
    page.get_by_role("region", name="À compléter").locator("summary").first.click()
    page.get_by_role("region", name="À compléter").get_by_role("link").first.click()
    page.locator("textarea").wait_for()
    assert "À COMPLÉTER" in page.locator("textarea").input_value()


def test_un_lien_de_l_anneau_ouvre_a_traiter_sur_la_tuile(page, adresse):
    """Contrat 4 : « #/a-traiter?tuile=<id> » ouvre l'écran « À traiter », la tuile existe et s'ouvre."""
    page.goto(adresse + "/#/a-traiter?tuile=essai")
    page.reload()                       # l'Anneau ouvre un nouvel onglet : l'appli démarre sur ce lien
    page.get_by_role("heading", level=1, name="À traiter").wait_for()
    page.locator("#essai").wait_for()
    assert page.locator("#essai").get_attribute("aria-pressed") == "true"
    assert page.get_by_role("region", name="Essai du kit").count() == 1


def test_la_fiche_liseuse_porte_ses_reglages_et_refuse_un_dossier_dangereux(page):
    """2.10.0 : les réglages de la liseuse sont sur sa fiche (Connexion), avec leur propre « Enregistrer » ; un seul par bloc."""
    aller(page, "Connexion")
    formulaire = page.get_by_role("form", name="Réglages : Liseuse")
    formulaire.wait_for()
    assert formulaire.get_by_role("button", name="Enregistrer").count() == 1
    dossier = formulaire.get_by_label(re.compile("Dossier des livres"))
    bon = dossier.input_value()
    dossier.fill("/mnt")
    formulaire.get_by_role("button", name="Enregistrer").click()
    page.locator("#message-liseuse", has_text="au moins deux niveaux").wait_for()
    page.reload()
    page.get_by_role("form", name="Réglages : Liseuse").get_by_label(re.compile("Dossier des livres")).wait_for()
    assert page.get_by_role("form", name="Réglages : Liseuse").get_by_label(re.compile("Dossier des livres")).input_value() == bon


def test_reglages_un_enregistrer_par_bloc_et_aucun_nom_de_variable(page):
    aller(page, "Réglages")
    page.get_by_role("region", name="Les livres").wait_for()
    assert page.get_by_role("region", name="Les livres").get_by_role("button", name="Enregistrer").count() == 1
    texte = page.locator("main").inner_text()
    for interdit in ("KIT_", "MAISON_", "PAPIERS_PASSWORD", "API_TOKEN", "ANNEAU_CLE"):
        assert interdit not in texte, interdit
    assert re.search(r"\d{4}-\d{2}-\d{2}", texte) is None          # aucune date au format machine
    assert "Écriture" in texte and "Données" in texte               # les lignes d'état


def test_restaurer_les_reglages(page):
    """2.5 : choisir une sauvegarde de l'Anneau (faux Anneau du serveur de démonstration), voir, confirmer."""
    aller(page, "Réglages")
    zone = page.get_by_role("region", name="Restaurer les réglages")
    zone.get_by_role("button", name="Voir les sauvegardes").click()
    zone.locator("#date-sauvegarde").wait_for()
    differences = zone.get_by_role("list", name="Différences")
    differences.wait_for()
    assert "Recherche de la liseuse" in differences.inner_text() and "→" in differences.inner_text()
    largeur = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
    assert largeur[0] <= largeur[1], largeur
    avant = page.evaluate("fetch('/api/reglages').then(r => r.json()).then(r => r.scrutation_secondes)")
    zone.get_by_role("button", name="Restaurer", exact=True).click()
    zone.get_by_role("button", name="Confirmer").click()
    page.locator("#message-restaurer", has_text="restauré").wait_for()
    assert page.evaluate("fetch('/api/reglages').then(r => r.json()).then(r => r.scrutation_secondes)") != avant
    assert "restaurés" in ouvrir_journal(page).inner_text()


def test_verifier_puis_livrer_depuis_connexion(page):
    """Dernier test du module : il change l'état (le kit est livré). 2.7.0 : écran commun (contrat 3), trois fiches
    dépliées ; « Livrer » est le geste plein de la fiche Liseuse, avec son guide."""
    aller(page, "Connexion")
    assert page.get_by_role("article").count() == 3
    fiche = page.get_by_role("article", name="Liseuse")
    for mot in ("Ce qui est lu", "Ce qui est écrit", "Allumer normalement", "En cas de problème"):
        assert mot in fiche.inner_text()
    fiche.locator("summary", has_text="Installation (une seule fois)").click()
    assert "authorized_keys" in fiche.inner_text() and "ssh-ed25519 " in fiche.inner_text()
    fiche.get_by_role("button", name="Vérifier").click()
    fiche.get_by_text(re.compile("Vérifié")).wait_for()
    assert "Répond" in fiche.inner_text()
    fiche.get_by_role("button", name="Livrer").click()
    fiche.locator("p[role=status]", has_text="Livraison faite").wait_for(timeout=20000)
    fiche.get_by_text("Livraison faite et vérifiée. · Vérifié").wait_for()
    largeur = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
    assert largeur[0] <= largeur[1], largeur
    aller(page, "À traiter")
    assert tuile(page, "Liseuse pas à jour").count() == 0
    aller(page, "Kit")
    page.locator("#phrase", has_text="à jour sur la liseuse").wait_for()


def test_papiers_conseilles_deposer_depuis_une_ligne(page, tmp_path):
    ouvrir_livre(page, "Papiers")
    from tests.conftest import PNG
    fichier = tmp_path / "scan.png"
    fichier.write_bytes(PNG)
    sante = page.get_by_role("list", name="Papiers conseillés : Santé")
    ligne = sante.locator("li", has_text="Carte de mutuelle")
    if "Dans le livre" not in ligne.inner_text():
        assert "À déposer" in ligne.inner_text()
        page.locator("input[type=file][aria-label='Déposer : Carte de mutuelle']").set_input_files(str(fichier))
        page.locator("#message-papiers", has_text="Carte de mutuelle").wait_for()
    assert "Carte-de-mutuelle" in sante.locator("li", has_text="Carte de mutuelle").inner_text()
    animaux = page.get_by_role("list", name="Papiers conseillés : Animaux").locator("li")
    animaux.get_by_role("button", name=re.compile("^Pas concerné")).click()
    page.locator("#message-papiers", has_text="ne te sera plus proposé").wait_for()
    animaux.get_by_role("button", name="Proposer de nouveau").click()
    page.locator("#message-papiers", has_text="de nouveau proposé").wait_for()
    assert page.locator("main img").count() == 0


def test_papiers_conseilles_glisser_sur_une_ligne(page):
    ouvrir_livre(page, "Papiers")
    ligne = page.get_by_role("list", name="Papiers conseillés : Logement").locator("li", has_text="Justificatif de domicile")
    avant = ligne.inner_text().count("Justificatif-de-domicile")
    import base64
    from tests.conftest import PNG
    donnees = page.evaluate_handle("""(b64) => { const d = new DataTransfer();
        d.items.add(new File([Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))], 'scan.png', { type: 'image/png' })); return d }""",
        base64.b64encode(PNG).decode())
    ligne.dispatch_event("dragover", {"dataTransfer": donnees})
    assert "Lâche ici" in ligne.inner_text()
    ligne.dispatch_event("drop", {"dataTransfer": donnees})
    page.locator("#message-papiers", has_text="Justificatif de domicile").wait_for()
    assert ligne.inner_text().count("Justificatif-de-domicile") == avant + 1


# ---------------------------------------------------------------- 2.9.0 : listes repliables (socle 0.15.0)

def test_une_liste_de_plus_de_cinq_elements_est_repliee_puis_s_ouvre(page):
    """Le jeu a 5 textes dans Procédures : on en crée un sixième, la liste « Textes » doit partir repliée."""
    cree = page.evaluate("""async () => {
        const r = await fetch('/api/textes', {method: 'POST', headers: {'Content-Type': 'application/json'},
                              body: JSON.stringify({titre: 'Sixieme essai', numero: 90})})
        return (await r.json()).nom
    }""")
    try:
        page.reload()
        page.locator("#phrase").wait_for()
        aller(page, "Kit")
        page.get_by_role("button", name=re.compile("^Procédures")).click()
        en_tete = page.locator("details[data-repliable] > summary", has_text="Textes").first
        bloc = en_tete.locator("xpath=..")
        en_tete.wait_for()
        assert bloc.get_attribute("open") is None                     # plus de 5 : replié au départ
        assert "6" in en_tete.inner_text()            # le nombre reste visible
        en_tete.click()                               # un clic sur l'en-tête l'ouvre
        page.get_by_role("list", name="Textes").wait_for()
        assert "Sixieme essai" in page.get_by_role("list", name="Textes").inner_text()
        # une liste de 5 éléments ou moins reste ouverte au départ : ses lignes se voient sans clic
        assert page.get_by_role("list", name="Guides").is_visible()
    finally:
        page.evaluate("async (n) => { await fetch('/api/textes/' + encodeURIComponent(n), {method: 'DELETE'}) }", cree)
