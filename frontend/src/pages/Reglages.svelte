<script>
  // « Réglages » (format.md § 8) : seulement ce qui est propre à l'appli, regroupé par fonction, un « Enregistrer » par bloc ;
  // puis le commun, toujours dans cet ordre : Restaurer les réglages, Journal, lignes d'état, version et déconnexion.
  //  - « Les livres » : le nom du foyer (page de garde de chaque livre).
  //  - Les réglages de la liseuse (adresse, port, dossier, recherche) sont sur la fiche Liseuse, dans Connexion.
  //  - Le mot de passe des papiers ne s'affiche pas et ne se change pas ici : il vit dans la stack.
  //  - 2.5.1 (choix du propriétaire, gardé) : en lecture seule, les réglages du kit ne se changent ni ne se restaurent.
  //  - Aucun nom de variable, d'identifiant ni de date au format machine à l'écran.
  import { onMount } from 'svelte'
  import { api } from '$lib/api.js'
  import { NOM_APPLI } from '$lib/config.js'
  import { dateCourte } from '$lib/dates.ts'
  import { maj, rafraichir } from '$lib/rafraichir.svelte.js'
  import { Button } from '$lib/components/ui/button/index.js'
  import Attente from '$lib/components/Attente.svelte'
  import Champ from '$lib/components/Champ.svelte'
  import Journal from '$lib/components/Journal.svelte'

  let { session, deconnecter, ondeconnecte = () => {}, onversion = () => {} } = $props()

  // Noms affichés des réglages : la table du serveur (`noms`, la même que celle du Journal). Jamais le nom technique d'une clé.
  let noms = $state({})
  const nom = (cle) => noms[cle] ?? 'Un autre réglage'
  const erreur = (err) => { if (err.statut === 401) ondeconnecte(); else return err.message }

  // ------------------------------------------------------------ « Les livres »
  let d = $state(null)              // GET /api/reglages
  let titre = $state('')
  let message = $state('')
  let erreurs = $state({})
  let envoi = $state(false)
  let journal = $state(null)        // le Journal est rechargé par journal.lire(), jamais recréé
  const modifie = $derived(!!d && titre !== d.titre_foyer)
  const lectureSeule = $derived(d ? d.lecture_seule : session.lecture_seule)

  function recevoir(r) {
    d = r
    if (r.noms) noms = r.noms
    titre = r.titre_foyer
  }
  async function lire() {
    try { recevoir(await api.get('/api/reglages')) } catch (err) { message = erreur(err) ?? '' }
  }
  async function enregistrer(e) {
    e.preventDefault()
    envoi = true; message = ''; erreurs = {}
    try {
      // Ce bloc n'envoie que ses clés ; le serveur complète le reste
      recevoir(await api.put('/api/reglages', { titre_foyer: titre }))
      message = 'Réglages enregistrés.'
      journal?.lire()
      rafraichir()
    } catch (err) {
      if (err.champ) erreurs = { [err.champ]: err.message }
      else message = erreur(err) ?? ''
    }
    envoi = false
  }

  // ------------------------------------------------------------ restaurer
  let dates = $state(null)          // null : pas encore demandé
  let choisie = $state('')
  let apercu = $state(null)         // { le, version, differences }
  let confirmer = $state(false)
  let messageRestaurer = $state('')
  let attente = $state(false)
  let lectureDates = $state(false)

  async function lireDates() {
    messageRestaurer = ''
    lectureDates = true
    try {
      dates = (await api.get('/api/restaurer')).dates
      if (dates.length && !choisie) await choisir(dates[0])
    } catch (err) {
      dates = []
      messageRestaurer = erreur(err) ?? ''
    }
    lectureDates = false
  }
  async function choisir(le) {
    choisie = le
    apercu = null
    confirmer = false
    messageRestaurer = ''
    if (!le) return
    try { apercu = await api.get('/api/restaurer?le=' + encodeURIComponent(le)) } catch (err) { messageRestaurer = erreur(err) ?? '' }
  }
  async function restaurer() {
    attente = true
    try {
      const r = await api.post('/api/restaurer', { le: choisie })
      recevoir(r)
      messageRestaurer = `${r.appliques.length} réglage${r.appliques.length > 1 ? 's' : ''} restauré${r.appliques.length > 1 ? 's' : ''}.`
      apercu = { ...apercu, differences: [] }
      journal?.lire()
      rafraichir()
    } catch (err) {
      messageRestaurer = erreur(err) ?? ''
    }
    confirmer = false
    attente = false
  }
  function valeur(v) {
    if (v === true) return 'oui'
    if (v === false) return 'non'
    if (v === '' || v === null || v === undefined) return '(vide)'
    return String(v)
  }

  // ------------------------------------------------------------ lignes d'état (GET /api/etat)
  let etat = $state(null)
  let erreurEtat = $state(false)
  async function lireEtat() {
    try { etat = await api.get('/api/etat') } catch { erreurEtat = true }
  }
  $effect(() => { maj.n; lireEtat() })

  const phraseMotDePasse = $derived.by(() => {
    if (!d) return 'lecture…'
    if (d.mot_de_passe_papiers_probleme) return `${d.mot_de_passe_papiers_probleme} : le livre des papiers n'est pas fabriqué`
    if (d.mot_de_passe_papiers_avertissement) return d.mot_de_passe_papiers_accepte ? 'court, mais accepté : le livre des papiers est fabriqué et chiffré' : 'réglé, mais court : voir « À traiter »'
    return 'réglé dans la stack'
  })

  onMount(lire)
</script>

<header class="mb-5">
  <h1 class="titre">Réglages</h1>
</header>

<div class="grid gap-3 md:grid-cols-2 md:gap-4">
  <section class="flex min-w-0 flex-col gap-4 rounded-2xl border bg-card p-5 md:col-span-2" aria-label="Les livres">
    <div>
      <h2 class="text-intertitre font-semibold">Les livres</h2>
      <p class="mt-1 text-secondaire text-muted-foreground">Le nom du foyer s'écrit sur la page de garde de chaque livre. L'adresse de la liseuse et ses réglages sont dans Connexion, sur la fiche Liseuse.</p>
    </div>
    {#if !d}
      {#if message}<p class="text-secondaire text-muted-foreground" role="status">{message}</p>{:else}<Attente forme="liste" nombre={2} libelle="Lecture des réglages…" />{/if}
    {:else}
      <form class="flex flex-col gap-3" onsubmit={enregistrer}>
        <Champ label="Nom du foyer" erreur={erreurs.titre_foyer ?? ''}>
          <input bind:value={titre} required maxlength="80" disabled={lectureSeule}
                 class="h-(--hauteur-bouton) min-w-0 rounded-lg border border-input bg-card px-3 text-courant outline-none focus:border-ring" />
        </Champ>
        <div class="flex flex-wrap items-center gap-3">
          <Button type="submit" attente={!modifie} disabled={envoi || lectureSeule}>{envoi ? 'Enregistrement…' : 'Enregistrer'}</Button>
          {#if message}<p class="text-secondaire" role="status" id="message">{message}</p>{/if}
        </div>
      </form>
    {/if}
  </section>

  <section class="flex min-w-0 flex-col gap-4 rounded-2xl border bg-card p-5 md:col-span-2" aria-label="Restaurer les réglages">
    <div>
      <h2 class="text-intertitre font-semibold">Restaurer les réglages</h2>
      <p class="mt-1 text-secondaire text-muted-foreground">Reprendre les réglages d'un jour gardé par l'Anneau (ni papiers, ni clé de la liseuse, ni mot de passe). Seuls les réglages du kit changent.</p>
    </div>
    {#if d && !d.sauvegarde_possible}
      <p class="text-secondaire text-muted-foreground">Pas de sauvegarde chez l'Anneau : le jeton commun de la maison n'est pas dans la stack.</p>
    {:else if dates === null}
      <div><Button variant="outline" onclick={lireDates} disabled={lectureDates}>{lectureDates ? 'Lecture…' : 'Voir les sauvegardes'}</Button></div>
    {:else if dates.length === 0}
      <p class="text-secondaire text-muted-foreground" role="status">{messageRestaurer || "L'Anneau n'a encore aucune sauvegarde du kit."}</p>
      <div><Button variant="outline" onclick={lireDates} disabled={lectureDates}>Vérifier</Button></div>
    {:else}
      <Champ label="Sauvegarde du">
        <select
          id="date-sauvegarde"
          value={choisie}
          onchange={(e) => choisir(e.currentTarget.value)}
          class="h-(--hauteur-bouton) min-w-0 rounded-lg border border-input bg-card px-3 text-courant outline-none focus:border-ring"
        >
          {#each dates as j}<option value={j}>{dateCourte(j)}</option>{/each}
        </select>
      </Champ>
      {#if apercu}
        {#if apercu.differences.length === 0}
          <p class="text-secondaire text-muted-foreground">Rien ne diffère des réglages actuels.</p>
        {:else}
          <ul class="flex flex-col divide-y rounded-xl border" aria-label="Différences">
            {#each apercu.differences as x}
              <li class="flex min-w-0 flex-col gap-0.5 px-3 py-2 text-secondaire">
                <span class="font-medium">{nom(x.cle)}</span>
                <span class="min-w-0 break-words text-muted-foreground">
                  {valeur(x.actuel)} <span aria-hidden="true">→</span><span class="sr-only">devient</span> <span class="text-foreground">{valeur(x.sauve)}</span>
                </span>
              </li>
            {/each}
          </ul>
          {#if confirmer}
            <div class="flex flex-wrap items-center gap-2" role="group" aria-label="Confirmer la restauration">
              <span class="text-secondaire">Remplacer {apercu.differences.length} réglage{apercu.differences.length > 1 ? 's' : ''} ?</span>
              <Button variant="valider" onclick={restaurer} disabled={attente}>Confirmer</Button>
              <Button variant="outline" onclick={() => (confirmer = false)}>Annuler</Button>
            </div>
          {:else}
            <div><Button onclick={() => (confirmer = true)} disabled={lectureSeule}>Restaurer</Button></div>
          {/if}
        {/if}
      {/if}
      {#if messageRestaurer}<p class="text-secondaire" role="status" id="message-restaurer">{messageRestaurer}</p>{/if}
    {/if}
  </section>

  <div class="min-w-0 md:col-span-2"><Journal bind:this={journal} onchange={() => { lire(); rafraichir() }} /></div>

  <section class="rounded-2xl border bg-card p-5 md:col-span-2" aria-label="État">
    <h2 class="text-intertitre font-semibold">État</h2>
    <dl class="mt-3 grid gap-x-6 gap-y-2 text-secondaire sm:grid-cols-[auto_1fr]">
      <dt class="text-muted-foreground">Données</dt>
      <dd>{#if etat}{etat.donnees_ecriture ? 'écriture possible' : 'écriture refusée'}{:else if erreurEtat}état indisponible{:else}lecture…{/if}</dd>
      <dt class="text-muted-foreground">Écriture</dt>
      <dd>{lectureSeule ? 'lecture seule' : 'permise'}</dd>
      <dt class="text-muted-foreground">Mot de passe des papiers</dt>
      <dd>{phraseMotDePasse}</dd>
    </dl>
    {#if lectureSeule}
      <p class="mt-2 text-secondaire text-muted-foreground">
        {(d?.lecture_seule_origine ?? session.lecture_seule_origine) === 'maison' ? 'Lecture seule pour toute la maison' : 'Lecture seule pour cette appli'} :
        le kit fabrique ses livres mais n'écrit ni sur la liseuse, ni dans ses sources, ni dans ses réglages. Elle se lève dans la stack.
      </p>
    {/if}
    <p class="mt-2 text-secondaire text-muted-foreground">Le mot de passe des papiers ne s'affiche pas et ne se change pas ici : il vit dans la stack, et sur la fiche manuscrite rangée à part.</p>
  </section>
</div>

<p class="mt-6 flex items-center justify-between gap-3 text-secondaire text-muted-foreground">
  <Button variant="ghost" onclick={onversion} aria-haspopup="dialog" aria-label={`Nouveautés de la version ${session.version}`}>{NOM_APPLI} {session.version}</Button>
  <Button variant="outline" onclick={deconnecter}>Se déconnecter</Button>
</p>
