<script>
  // Navigation commune aux applis (socle 0.17.0, format.md § 1) : rail à gauche sur PC (l'icône de l'appli, son nom, la version
  // en bas), barre d'icônes collée en bas sur iPhone (lib/components/Rail.svelte). Entrées, dans cet ordre : « À traiter » en
  // premier (avec son nombre), « Kit » (l'écran de travail), puis « Connexion » et « Réglages » en dernier.
  // L'appli s'ouvre sur son Kit (ECRAN_PRINCIPAL, lib/config.js) quand l'adresse est vide ; une adresse précise ouvre
  // toujours l'écran demandé (« #/a-traiter?tuile=… » : contrat 4, l'Anneau ; « #/kit/02 » : le livre 02).
  import { onMount } from 'svelte'
  import { fly } from 'svelte/transition'
  import ListTodo from '@lucide/svelte/icons/list-todo'
  import LibraryBig from '@lucide/svelte/icons/library-big'
  import Network from '@lucide/svelte/icons/network'
  import SlidersHorizontal from '@lucide/svelte/icons/sliders-horizontal'
  import { api } from '$lib/api.js'
  import { NOM_APPLI, ICONE_APPLI, ECRAN_PRINCIPAL } from '$lib/config.js'
  import { maj } from '$lib/rafraichir.svelte.js'
  import Rail from '$lib/components/Rail.svelte'
  import Changelog from '$lib/components/Changelog.svelte'
  import Connexion from './pages/Connexion.svelte'
  import ATraiter from './pages/ATraiter.svelte'
  import Kit from './pages/Kit.svelte'
  import EcranConnexion from './pages/EcranConnexion.svelte'
  import Reglages from './pages/Reglages.svelte'

  // Menu : À traiter, puis le travail de l'appli, puis Connexion et Réglages
  const onglets = [
    { page: 'a-traiter', nom: 'À traiter', icone: ListTodo },
    { page: 'kit', nom: 'Kit', icone: LibraryBig },
    { page: 'connexion', nom: 'Connexion', icone: Network },
    { page: 'reglages', nom: 'Réglages', icone: SlidersHorizontal },
  ]

  let connecte = $state(null) // null : on ne sait pas encore
  let session = $state({ version: '', lecture_seule: false, lecture_seule_origine: '' })
  let page = $state(lirePage())
  let cible = $state(lireCible())   // ce qui suit la page dans l'adresse : « #/kit/02 » ouvre le livre 02
  let aTraiter = $state(0)          // le nombre de « À traiter » : celui de l'écran (/api/etat), le même que celui de l'Anneau
  let changelog = $state(false)
  let retourFocus = $state(null)
  function ouvrirChangelog() { retourFocus = document.activeElement; changelog = true }

  // Ce qui suit « ? » n'est pas la route (« #/a-traiter?tuile=erreur » ouvre « À traiter »).
  function coupe(hash) {
    return hash.split('?')[0].replace('#/', '')
  }
  // Adresse vide : écran principal. Adresse inconnue : réécrite vers l'écran principal (l'adresse affichée dit vrai).
  function lirePage() {
    const p = coupe(location.hash).split('/')[0]
    if (onglets.some((o) => o.page === p)) return p
    if (p) history.replaceState(null, '', '#/' + ECRAN_PRINCIPAL)
    return ECRAN_PRINCIPAL
  }
  function lireCible() {
    return coupe(location.hash).split('/').slice(1).map(decodeURIComponent)
  }

  const entrees = $derived(onglets.map((o) => (o.page === 'a-traiter' && aTraiter > 0 ? { ...o, compteur: aTraiter } : o)))

  async function verifier() {
    try {
      const s = await api.get('/api/session')
      session = s
      connecte = s.connecte
      if (connecte) lireATraiter()
    } catch {
      connecte = false
    }
  }

  async function lireATraiter() {
    try { aTraiter = (await api.get('/api/etat')).total ?? 0 } catch { /* le compteur se tait */ }
  }

  async function deconnecter() {
    try { await api.post('/api/deconnexion') } catch { /* déjà déconnecté */ }
    connecte = false
  }

  const sortir = () => (connecte = false)

  // « Livrer », geste de la fiche Liseuse (route existante). Une erreur (401 compris) remonte à la fiche.
  async function geste(service, g) {
    if (service.id !== 'liseuse' || g.id !== 'livrer') return ''
    try {
      await api.post('/api/livrer')
    } catch (e) {
      if (e.statut === 401) sortir()
      throw e
    }
    return 'Livraison faite et vérifiée.'
  }

  onMount(() => {
    verifier()
    const id = setInterval(() => { if (connecte) lireATraiter() }, 60000)
    return () => clearInterval(id)
  })
  // Un geste (livraison, fabrication, « J'accepte »…) change le nombre du rail
  $effect(() => { maj.n; if (connecte) lireATraiter() })
</script>

<svelte:window onhashchange={() => { page = lirePage(); cible = lireCible() }} />

{#if connecte === false}
  <Connexion onconnecte={verifier} />
{:else if connecte}
  <!-- Modale ouverte : tout le reste est inerte -->
  <div class="md:pl-52" inert={changelog}>
    <Rail nom={NOM_APPLI} icone={ICONE_APPLI} {entrees} liens={[]} {page} version={session.version} onversion={ouvrirChangelog} />

    <main
      class="mx-auto max-w-4xl px-[max(1rem,env(safe-area-inset-left))] pt-[calc(1.25rem+env(safe-area-inset-top))] pb-[calc(6rem+env(safe-area-inset-bottom))] md:px-8 md:pt-8 md:pb-10"
    >
      {#if session.lecture_seule}
        <p class="mb-4 rounded-xl border border-primary/50 px-4 py-2 text-secondaire" role="status">
          Lecture seule : rien n'est écrit{session.lecture_seule_origine === 'maison' ? ' (pour toute la maison)' : ''}. Le kit fabrique ses livres mais n'écrit ni sur la liseuse ni dans ses sources.
        </p>
      {/if}
      {#key page + '/' + cible.join('/')}
        <div in:fly={{ y: 6, duration: 180 }}>
          {#if page === 'kit'}
            <Kit lectureSeule={session.lecture_seule} ondeconnecte={sortir} {cible} />
          {:else if page === 'connexion'}
            <EcranConnexion lectureSeule={session.lecture_seule} ondeconnecte={sortir} ongeste={geste} />
          {:else if page === 'reglages'}
            <Reglages {session} {deconnecter} ondeconnecte={sortir} onversion={ouvrirChangelog} />
          {:else}
            <ATraiter lectureSeule={session.lecture_seule} ondeconnecte={sortir} oncompte={(n) => (aTraiter = n)} />
          {/if}
        </div>
      {/key}
    </main>
  </div>
  <Changelog ouvert={changelog} retour={retourFocus} onferme={() => (changelog = false)} />
{/if}
