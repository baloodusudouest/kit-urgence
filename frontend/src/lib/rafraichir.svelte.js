// Signal de rafraîchissement commun : un geste (livraison, fabrication, « J'accepte »…) change ce que montrent « À traiter »
// et le compteur du rail. Chacun lit `maj.n` dans un $effect et relit ses données quand il change.
export const maj = $state({ n: 0 })
export const rafraichir = () => { maj.n += 1 }
