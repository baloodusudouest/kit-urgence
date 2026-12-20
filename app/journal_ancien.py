"""L'ancien journal des gestes du kit (jusqu'à la 2.9.0), `/state/journal.jsonl` : lu seulement, pour être repris dans le
Journal commun (`app/journal.py`, 2.10.0). Le fichier n'est jamais réécrit ni effacé ; plus rien n'y est écrit.

Une ligne : {"le": date ISO, "par": « écran » ou « jeton », "quoi": phrase}. Jamais de nom de papier ni de contact."""
from __future__ import annotations

import json

from .config import STATE

CHEMIN = STATE / "journal.jsonl"


def lire_tout(sautees: list[int] | None = None) -> list[dict]:
    """Toutes les lignes gardées, de la plus ancienne à la plus récente. Une ligne illisible est sautée ; son numéro (à partir
    de 1) est ajouté à `sautees` quand on en donne une, pour que la reprise la nomme."""
    if not CHEMIN.exists():
        return []
    sortie = []
    for n, ligne in enumerate(CHEMIN.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not ligne.strip():
            continue
        try:
            d = json.loads(ligne)
        except json.JSONDecodeError:
            d = None
        if isinstance(d, dict) and d.get("quoi"):
            sortie.append({"le": str(d.get("le") or ""), "par": str(d.get("par") or "écran"), "quoi": str(d["quoi"])})
        elif sautees is not None:
            sautees.append(n)
    return sortie
