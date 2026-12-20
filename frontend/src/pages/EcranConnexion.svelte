<script>
  // « Connexion » : l'écran commun des services (Services, signé) et, SOUS la fiche de la Liseuse, ses réglages propres
  // (adresse, port, dossier, recherche : `reglages_lien` de la fiche, avec leur « Enregistrer »). Services ne sait pas les
  // dessiner : ils vivent juste en dessous, et suivent la tuile ouverte (aria-expanded) ; avec peu de services (pas de
  // tuiles), tout est montré.
  import { onMount } from 'svelte'
  import Services from '$lib/services/Services.svelte'
  import ReglagesLiseuse from '$lib/connexion/ReglagesLiseuse.svelte'
  import { rafraichir } from '$lib/rafraichir.svelte.js'

  let { lectureSeule = false, ondeconnecte = null, ongeste = null } = $props()
  let racine = $state(null)
  let ouvert = $state('')            // id du service dont la fiche est ouverte ; « * » : pas de tuiles, tout est montré
  let services = $state([])

  const montrer = $derived(ouvert === '*' ? services.some((s) => s.id === 'liseuse') : ouvert === 'liseuse')

  function suivre() {
    if (!racine) return
    const tuiles = racine.querySelectorAll('[id^="tuile-"]')
    if (!tuiles.length) { ouvert = services.length && services.length <= 3 ? '*' : ''; return }
    const t = racine.querySelector('[id^="tuile-"][aria-expanded="true"]')
    ouvert = t ? t.id.slice('tuile-'.length) : ''
  }
  async function lireServices() {
    try {
      const r = await fetch('/api/maison/services', { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      if (r.status === 401) { ondeconnecte?.(); return }
      services = (await r.json()).services ?? []
      suivre()
    } catch { services = [] }
  }
  onMount(() => {
    lireServices()
    const observateur = new MutationObserver(suivre)
    observateur.observe(racine, { subtree: true, childList: true, attributes: true, attributeFilter: ['aria-expanded'] })
    suivre()
    return () => observateur.disconnect()
  })
</script>

<div bind:this={racine}>
  <Services {lectureSeule} {ondeconnecte} {ongeste} />
  <div id="extras-connexion" class="min-w-0" aria-label="Ce qui est propre à ce lien">
    {#if montrer}<ReglagesLiseuse {lectureSeule} {ondeconnecte} onchange={rafraichir} />{/if}
  </div>
</div>
