<script>
  // « À traiter » (format.md § 1) : seulement ce qui attend une décision, en tuiles à nombre. Une tuile à zéro s'efface ;
  // tout à zéro : « Rien à traiter. ». Les nombres sont ceux de l'Anneau (GET /api/etat : le même calcul que
  // GET /api/maison/a-traiter). « À savoir » n'attend rien : elle est « pour information », hors des deux compteurs.
  // 2.10.0 : « Mot de passe des papiers court » porte « J'accepte » : l'avertissement se tait pour CE mot de passe (le
  // serveur n'en garde qu'une empreinte) et revient si le mot de passe change ; le geste est au Journal, annulable.
  import { onMount } from 'svelte'
  import TriangleAlert from '@lucide/svelte/icons/triangle-alert'
  import BookX from '@lucide/svelte/icons/book-x'
  import RefreshCw from '@lucide/svelte/icons/refresh-cw'
  import TabletSmartphone from '@lucide/svelte/icons/tablet-smartphone'
  import Printer from '@lucide/svelte/icons/printer'
  import ClipboardCheck from '@lucide/svelte/icons/clipboard-check'
  import PenLine from '@lucide/svelte/icons/pen-line'
  import PhoneCall from '@lucide/svelte/icons/phone-call'
  import FileQuestion from '@lucide/svelte/icons/file-question'
  import Clock from '@lucide/svelte/icons/clock'
  import Info from '@lucide/svelte/icons/info'
  import KeyRound from '@lucide/svelte/icons/key-round'
  import HardDrive from '@lucide/svelte/icons/hard-drive'
  import { api } from '$lib/api.js'
  import { lienLivre } from '$lib/format.js'
  import { dateCourte } from '$lib/dates.ts'
  import { maj, rafraichir } from '$lib/rafraichir.svelte.js'
  import Attente from '$lib/components/Attente.svelte'
  import Vide from '$lib/components/Vide.svelte'
  import { Button } from '$lib/components/ui/button/index.js'
  import Repliable from '$lib/components/Repliable.svelte'
  import BoutonMaintenu from '$lib/components/BoutonMaintenu.svelte'
  import AllerALaTuile from '$lib/services/AllerALaTuile.svelte'   // 2.8.0 : contrat 4, « #/a-traiter?tuile=<id> »

  let { lectureSeule = false, ondeconnecte, oncompte } = $props()

  const DEFS = [
    { cle: 'erreur', nom: 'Erreur', icone: TriangleAlert },
    { cle: 'disparition', nom: 'Livre à retirer ?', icone: BookX },
    { cle: 'modifie', nom: 'Kit à refabriquer', icone: RefreshCw },
    { cle: 'liseuse', nom: 'Liseuse pas à jour', icone: TabletSmartphone },
    { cle: 'papier', nom: 'Papier à réimprimer', icone: Printer },
    { cle: 'essai', nom: 'Essai du kit', icone: ClipboardCheck },
    { cle: 'completer', nom: 'À compléter', icone: PenLine },
    { cle: 'verifier', nom: 'Numéros à vérifier', icone: PhoneCall },
    { cle: 'guides', nom: 'Guides incomplets', icone: FileQuestion },
    { cle: 'papiers-court', nom: 'Mot de passe des papiers court', icone: KeyRound },
    { cle: 'silence', nom: 'Sans nouvelles', icone: Clock },
    { cle: 'donnees', nom: 'Dossier de données', icone: HardDrive },
    { cle: 'avertissement', nom: 'À savoir', icone: Info, info: true },
  ]

  let d = $state(null)
  let choisie = $state(null)
  let message = $state('')
  let attente = $state('')
  let points = $state({})

  const visibles = $derived(d ? DEFS.filter((t) => !t.info && d.tuiles[t.cle]?.nombre) : [])
  const infos = $derived(d ? DEFS.filter((t) => t.info && d.tuiles[t.cle]?.nombre) : [])
  const t = $derived(d && choisie ? d.tuiles[choisie] : null)

  // 2.8.0 : l'Anneau ouvre l'écran sur une tuile (« #/a-traiter?tuile=<id> ») ; la tuile s'ouvre aussi, une seule fois.
  let viseeFaite = false
  function recevoir(etat) {
    d = etat
    oncompte?.(etat.total)
    if (choisie && !etat.tuiles[choisie]?.nombre) choisie = null
    if (!viseeFaite) {
      viseeFaite = true
      const h = location.hash, i = h.indexOf('?')
      const v = i < 0 ? '' : new URLSearchParams(h.slice(i + 1)).get('tuile')
      if (v && DEFS.some((x) => x.cle === v) && etat.tuiles[v]?.nombre) choisie = v
    }
  }
  async function lire() {
    try { recevoir(await api.get('/api/etat')) } catch (e) { if (e.statut === 401) ondeconnecte?.(); else message = e.message }
  }
  async function geste(nom, chemin, corps, dit) {
    attente = nom; message = ''
    try { recevoir(await api.post(chemin, corps)); message = dit }
    catch (e) { if (e.statut === 401) ondeconnecte?.(); else message = e.message }
    attente = ''
  }
  // « J'accepte » : sort l'avertissement d'« À traiter » pour ce mot de passe-là (permis aussi en lecture seule)
  async function accepter(cle, dit) {
    attente = cle; message = ''
    try {
      await api.post(`/api/avertissements/${cle}/accepter`, {})
      recevoir(await api.get('/api/etat')); message = dit; rafraichir()
    } catch (e) { if (e.statut === 401) ondeconnecte?.(); else message = e.message }
    attente = ''
  }
  const essaiComplet = $derived(d ? d.tuiles.essai.points.every((p) => points[p.cle]) : false)
  onMount(lire)
</script>

<header class="mb-5">
  <h1 class="titre">À traiter</h1>
</header>

<AllerALaTuile pret={!!d} />

{#snippet tuile(def)}
  {@const Icone = def.icone}
  <Button
    id={def.cle}
    variant="outline"
    aria-pressed={choisie === def.cle}
    data-selection="propre"
    aria-label="{def.nom} : {d.tuiles[def.cle].nombre}"
    onclick={() => { choisie = choisie === def.cle ? null : def.cle; message = '' }}
    class="h-auto min-h-28 min-w-0 flex-col items-stretch justify-between gap-2 rounded-2xl border-border bg-card p-4 text-left whitespace-normal hover:bg-secondary aria-pressed:border-app-texte aria-pressed:bg-secondary"
  >
    <span class="flex items-start justify-between">
      <Icone class="size-6 text-app-texte" aria-hidden="true" />
      <span class="chiffre text-grand">{d.tuiles[def.cle].nombre}</span>
    </span>
    <span class="nom-tuile text-courant font-medium leading-tight">{def.nom}</span>
  </Button>
{/snippet}

{#if !d}
  <Attente nombre={4} libelle="Lecture de ce qui attend…" />
{:else}
  {#if !visibles.length}
    <Vide ton="calme" titre="Rien à traiter." />
  {:else}
    <div class="grid grid-cols-2 gap-3 md:grid-cols-4" role="group" aria-label="Choses à traiter">
      {#each visibles as def (def.cle)}{@render tuile(def)}{/each}
    </div>
  {/if}

  {#if t}
    <section class="mt-4 rounded-2xl border bg-card p-5" aria-label={DEFS.find((x) => x.cle === choisie).nom}>
      {#if choisie === 'erreur'}
        <Repliable titre="Quelque chose a échoué" nombre={t.lignes.length} ouvert={true}>
          <ul class="list-disc space-y-1 pl-5 text-secondaire">{#each t.lignes as l}<li>{l}</li>{/each}</ul>
        </Repliable>
        <p class="mt-2 text-secondaire text-muted-foreground">Un livre qui échoue ne remplace jamais le dernier bon : l'ancien reste en place.</p>
        <div class="mt-3"><Button onclick={() => geste('fabriquer', '/api/generer', {}, 'Kit refabriqué.')} disabled={!!attente}>{attente ? 'Fabrication…' : 'Refabriquer'}</Button></div>

      {:else if choisie === 'disparition'}
        <h2 class="text-intertitre font-semibold">Ce livre n'a plus de source</h2>
        <p class="mt-1 text-secondaire text-muted-foreground">Le kit ne retire jamais seul un livre : il serait ensuite effacé de la liseuse. Si c'est une erreur
          (papier retiré par mégarde, mot de passe des papiers absent de la stack), corrige la cause et refabrique : le livre reste.</p>
        <Repliable class="mt-3" titre="Livres sans source" nombre={t.livres.length} ouvert={true}>
        <ul class="space-y-2">
          {#each t.livres as nom}
            <li class="flex flex-wrap items-center justify-between gap-2 text-secondaire">
              <span>{nom}</span>
              <BoutonMaintenu nom="Retirer" forme="bouton" disabled={!!attente || lectureSeule}
                              onconfirme={() => geste('retirer', '/api/disparitions', { livres: [nom] }, 'Livre retiré du kit. Il quittera la liseuse à la prochaine livraison.')} />
            </li>
          {/each}
        </ul>
        </Repliable>

      {:else if choisie === 'modifie'}
        <h2 class="text-intertitre font-semibold">Des sources ont changé</h2>
        <p class="mt-1 text-secondaire text-muted-foreground">Un texte, un contact, un papier ou un réglage a changé depuis la dernière fabrication. Les livres seront refaits
          maintenant, ou tout seuls quand la liseuse se présentera.</p>
        <div class="mt-3"><Button onclick={() => geste('fabriquer', '/api/generer', {}, 'Kit refabriqué.')} disabled={!!attente}>{attente ? 'Fabrication…' : 'Fabriquer les livres'}</Button></div>

      {:else if choisie === 'liseuse'}
        <h2 class="text-intertitre font-semibold">La liseuse n'a pas le dernier kit</h2>
        {#if !t.reglee}
          <p class="mt-1 text-secondaire text-muted-foreground">L'adresse de la liseuse n'est pas réglée : elle se règle dans Connexion, sur la fiche Liseuse.</p>
        {:else if t.joignable}
          <p class="mt-1 text-secondaire text-muted-foreground">Elle répond. Livrer envoie les livres qui ont changé, puis relit chacun sur la liseuse pour vérifier.</p>
          <div class="mt-3"><Button onclick={() => geste('livrer', '/api/livrer', {}, 'Livraison faite et vérifiée.')} disabled={!!attente || lectureSeule}>{attente ? 'Livraison…' : 'Livrer'}</Button></div>
        {:else}
          <ol class="mt-2 list-decimal space-y-1 pl-5 text-secondaire">
            <li>Allume la liseuse et ouvre KOReader.</li>
            <li>Active le Wi-Fi, puis dans le menu Outils › Plus d'outils › SSH, démarre le serveur SSH.</li>
            <li>Laisse-la allumée une minute : le kit la voit et livre tout seul.</li>
          </ol>
        {/if}

      {:else if choisie === 'papier'}
        <h2 class="text-intertitre font-semibold">La version papier a changé</h2>
        {#if t.changements === null}
          <p class="mt-1 text-secondaire text-muted-foreground">Elle n'a jamais été marquée imprimée.</p>
        {:else if t.changements.length}
          <p class="mt-1 text-secondaire text-muted-foreground">Changé depuis la dernière impression — à toi de juger si ça vaut une réimpression :</p>
          <Repliable class="mt-1" titre="Changements" nombre={t.changements.length}>
            <ul class="list-disc pl-5 text-secondaire">{#each t.changements as c}<li>{c}</li>{/each}</ul>
          </Repliable>
        {:else}
          <p class="mt-1 text-secondaire text-muted-foreground">Le contenu est le même qu'à la dernière impression ; seule la mise en page a été refaite.</p>
        {/if}
        <div class="mt-3 flex flex-wrap items-center gap-2">
          <Button variant="outline" href={lienLivre('kit-urgence-a-imprimer.pdf')} download>Télécharger le PDF</Button>
          <Button onclick={() => geste('papier', '/api/papier/imprime', {}, 'Noté : la version papier est à jour.')} disabled={!!attente}>Papier imprimé</Button>
        </div>

      {:else if choisie === 'essai'}
        <h2 class="text-intertitre font-semibold">Essayer le kit en vrai</h2>
        <p class="mt-1 text-secondaire text-muted-foreground">
          {t.le ? `Dernier essai le ${dateCourte(t.le)}.` : 'Le kit n\'a jamais été essayé.'}
          {t.mot_de_passe_change ? ' Le mot de passe des papiers a changé depuis : à réessayer.' : ''}
          La machine vérifie que les livres s'ouvrent ; elle ne peut pas vérifier que toi, tu y arrives. Tous les six mois, liseuse en main :
        </p>
        <ul class="mt-3 space-y-2">
          {#each t.points as p}
            <li><label class="flex min-h-11 items-start gap-3 text-secondaire">
              <input type="checkbox" class="mt-0.5 size-5 flex-none accent-[var(--app)]" bind:checked={points[p.cle]} />
              <span>{p.texte}</span></label></li>
          {/each}
        </ul>
        <div class="mt-3"><Button onclick={() => geste('essai', '/api/essai', { points }, 'Essai noté.')} disabled={!!attente || !essaiComplet}>Noter l'essai</Button></div>

      {:else if choisie === 'completer'}
        <Repliable titre="Passages « À COMPLÉTER »" nombre={t.lignes.length}>
        <ul class="space-y-1 text-secondaire">
          {#each t.lignes as l}
            <li><a class="underline" href={l.ou === 'texte' ? `#/kit/${l.nom.startsWith('00') ? '00' : '01'}/${encodeURIComponent(l.nom)}` : '#/kit/02'}>
              {l.ou === 'texte' ? `Texte « ${l.titre} »` : `Numéro « ${l.nom} » (${l.titre})`}</a>{l.nombre > 1 ? ` — ${l.nombre} passages` : ''}</li>
          {/each}
        </ul>
        </Repliable>

      {:else if choisie === 'verifier'}
        <Repliable titre="Numéros jamais vérifiés" sousTitre="À contrôler sur une facture ou le site officiel" nombre={t.lignes.length}>
          <ul class="space-y-1 text-secondaire">{#each t.lignes as l}<li><strong class="font-medium">{l.nom}</strong> : {l.numero}</li>{/each}</ul>
        </Repliable>
        <p class="mt-3 text-secondaire"><a class="underline" href="#/kit/02">Les corriger ou les marquer vérifiés</a></p>

      {:else if choisie === 'guides'}
        <Repliable titre="Guides qui ne partent pas dans le kit" nombre={t.lignes.length}>
          <ul class="space-y-1 text-secondaire">{#each t.lignes as g}<li><strong class="font-medium">{g.titre}</strong> — il manque : {g.manques.join(', ')}</li>{/each}</ul>
        </Repliable>
        <p class="mt-3 text-secondaire"><a class="underline" href="#/kit/04">Déposer les fichiers ou compléter les fiches</a></p>

      {:else if choisie === 'papiers-court'}
        <h2 class="text-intertitre font-semibold">Le mot de passe des papiers est court</h2>
        <ul class="mt-1 space-y-1 text-secondaire">{#each t.lignes as l}<li>{l}</li>{/each}</ul>
        <p class="mt-2 text-secondaire text-muted-foreground">Le livre des papiers est fabriqué et chiffré quand même : un mot de passe plus long protège mieux la copie de tes papiers.
          Si tu le gardes tel quel, accepte : l'avertissement se tait pour ce mot de passe-là, et revient s'il change. Tu peux annuler dans le Journal, dans Réglages.</p>
        <div class="mt-3">
          <Button variant="valider" onclick={() => accepter('papiers-court', "C'est noté : l'avertissement se tait pour ce mot de passe.")} disabled={!!attente}>J'accepte</Button>
        </div>

      {:else if choisie === 'donnees'}
        <h2 class="text-intertitre font-semibold">Le dossier de données refuse l'écriture</h2>
        <p class="mt-1 text-secondaire text-muted-foreground">Les réglages, le journal, les textes et les papiers ne peuvent plus être gardés. C'est à réparer dans la stack
          (les droits du dossier de données du kit) ; la tuile se vide d'elle-même une heure au plus après la réparation.</p>

      {:else}
        <Repliable titre={DEFS.find((x) => x.cle === choisie).nom} nombre={t.lignes.length}>
          <ul class="list-disc space-y-1 pl-5 text-secondaire">{#each t.lignes as l}<li>{l}</li>{/each}</ul>
        </Repliable>
      {/if}
      {#if lectureSeule && ['disparition', 'liseuse'].includes(choisie)}<p class="mt-2 text-secondaire text-muted-foreground">Lecture seule : rien n'est écrit.</p>{/if}
    </section>
  {/if}
  {#if message}<p class="mt-3 text-secondaire" role="status" id="message">{message}</p>{/if}

  {#if infos.length}
    <section class="mt-10" aria-label="Pour information">
      <h2 class="text-intertitre font-semibold">Pour information</h2>
      <p class="mt-1 mb-3 text-secondaire text-muted-foreground">Rien n'attend ici : ce nombre n'est ni dans le compteur du rail ni dans celui de l'Anneau.</p>
      <div class="grid grid-cols-2 gap-3 md:grid-cols-4" role="group" aria-label="Pour information">
        {#each infos as def (def.cle)}{@render tuile(def)}{/each}
      </div>
    </section>
  {/if}
{/if}
