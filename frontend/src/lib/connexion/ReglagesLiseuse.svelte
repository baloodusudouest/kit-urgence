<script>
  // Les réglages propres au lien « Liseuse » (fiche Liseuse, `reglages` : adresse, port, dossier, recherche), montrés SOUS la
  // fiche avec leur « Enregistrer » : un réglage n'est qu'à un endroit (Réglages ne les montre plus). Valeurs : GET
  // /api/reglages ; écriture : PUT /api/reglages (le corps complet, comme avant ; le serveur contrôle, écrit au Journal).
  // 2.5.1 (choix du propriétaire, gardé) : en lecture seule, les réglages du kit ne se changent pas.
  import { onMount } from 'svelte'
  import { api } from '$lib/api.js'
  import { Button } from '$lib/components/ui/button/index.js'
  import Champ from '$lib/components/Champ.svelte'

  let { lectureSeule = false, ondeconnecte = null, onchange = () => {} } = $props()
  let serveur = $state(null)        // ce que le serveur a : { titre_foyer, scrutation_secondes, liseuse: { host, port, dossier } }
  let f = $state(null)              // le brouillon
  let message = $state('')
  let erreurs = $state({})
  let envoi = $state(false)
  const modifie = $derived(
    !!serveur && !!f && (f.liseuse.host !== serveur.liseuse.host || Number(f.liseuse.port) !== serveur.liseuse.port
      || f.liseuse.dossier !== serveur.liseuse.dossier || Number(f.scrutation_secondes) !== serveur.scrutation_secondes),
  )

  function prendre(r) {
    serveur = { titre_foyer: r.titre_foyer, scrutation_secondes: r.scrutation_secondes, liseuse: { host: r.liseuse.host, port: r.liseuse.port, dossier: r.liseuse.dossier } }
    f = { titre_foyer: r.titre_foyer, scrutation_secondes: r.scrutation_secondes, liseuse: { ...serveur.liseuse } }
  }
  async function lire() {
    try { prendre(await api.get('/api/reglages')) } catch (e) { if (e.statut === 401) ondeconnecte?.() }
  }
  async function enregistrer(e) {
    e.preventDefault()
    envoi = true; message = ''; erreurs = {}
    try {
      // Ce bloc n'envoie que ses clés ; le serveur complète le reste (nom du foyer, utilisateur SSH)
      prendre(await api.put('/api/reglages', { scrutation_secondes: Number(f.scrutation_secondes),
        liseuse: { host: f.liseuse.host, port: Number(f.liseuse.port), dossier: f.liseuse.dossier } }))
      message = 'Réglages de la liseuse enregistrés.'
      onchange()
    } catch (err) {
      if (err.statut === 401) ondeconnecte?.()
      else if (err.champ) erreurs = { [err.champ]: err.message }
      else message = err.message
    }
    envoi = false
  }
  onMount(lire)
  const champ = 'h-(--hauteur-bouton) min-w-0 rounded-lg border border-input bg-card px-3 text-courant outline-none focus:border-ring'
</script>

{#if f}
  <form class="mt-4 flex min-w-0 flex-col gap-3 rounded-2xl border bg-card p-5" aria-label="Réglages : Liseuse" onsubmit={enregistrer} data-extras="reglages-lien">
    <h2 class="text-intertitre font-semibold">Réglages : Liseuse</h2>
    <Champ label="Adresse de la liseuse (IP fixe)" erreur={erreurs.host ?? ''}>
      <input bind:value={f.liseuse.host} maxlength="100" placeholder="192.0.2.50" disabled={lectureSeule} class={champ} />
    </Champ>
    <Champ label="Port du serveur SSH de KOReader" erreur={erreurs.port ?? ''}>
      <input type="number" min="1" max="65535" bind:value={f.liseuse.port} required disabled={lectureSeule} class={champ} />
    </Champ>
    <Champ label="Dossier des livres sur la liseuse" aide="La livraison y efface les livres qui ne sont plus dans le kit : un dossier réservé au kit." erreur={erreurs.dossier ?? ''}>
      <input bind:value={f.liseuse.dossier} required maxlength="200" disabled={lectureSeule} class={champ} />
    </Champ>
    <Champ label="Recherche de la liseuse, toutes les (secondes)" erreur={erreurs.scrutation_secondes ?? ''}>
      <input type="number" min="15" max="3600" bind:value={f.scrutation_secondes} required disabled={lectureSeule} class={champ} />
    </Champ>
    <div class="flex flex-wrap items-center gap-3">
      <Button type="submit" attente={!modifie} disabled={envoi || lectureSeule}>{envoi ? 'Enregistrement…' : 'Enregistrer'}</Button>
      {#if message}<span class="text-secondaire" role="status" id="message-liseuse">{message}</span>{/if}
    </div>
  </form>
{/if}
