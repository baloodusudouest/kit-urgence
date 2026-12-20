"""Avertissements acceptés en connaissance de cause (2.10.0, charte § 10).

Aujourd'hui un seul : le mot de passe des papiers plus court que `config.PAPIERS_MIN` caractères. « J'accepte » le fait
sortir d'« À traiter » (et donc de l'Anneau) tant que le mot de passe ne change pas.

Ce qui est gardé : l'EMPREINTE HMAC du mot de passe (clé secrète de l'appli, `config.empreinte_acceptation`), la date de
l'acceptation. Jamais le mot de passe, jamais un hachage simple. Rien de tout cela n'est renvoyé par une route, ni écrit
au Journal : le Journal ne garde que la date de l'acceptation, pour la défaire.
"""
from __future__ import annotations

import uuid

from . import config, status

PAPIERS_COURT = "papiers-court"


def _cause_papiers_court(cfg: config.Config) -> bool:
    return bool(cfg.papiers_avertissement)


def accepte(cfg: config.Config, cause: str = PAPIERS_COURT) -> bool:
    """Vrai si l'avertissement est accepté POUR LE MOT DE PASSE ACTUEL (un autre mot de passe : plus accepté)."""
    if cause != PAPIERS_COURT or not _cause_papiers_court(cfg):
        return False
    gardee = (status.read().get("acceptations") or {}).get(cause) or {}
    return bool(gardee.get("empreinte")) and gardee["empreinte"] == config.empreinte_acceptation(cause, cfg.papiers_password)


def le(cause: str = PAPIERS_COURT) -> str | None:
    """Date (ISO) de l'acceptation gardée, quelle que soit la valeur d'aujourd'hui."""
    return ((status.read().get("acceptations") or {}).get(cause) or {}).get("le")


def accepter(cfg: config.Config, cause: str = PAPIERS_COURT) -> tuple[str, str]:
    """Garde l'acceptation pour le mot de passe actuel. Rend (date, identifiant au hasard : l'annulation se fait par lui). Refuse (ValueError) s'il n'y a rien à accepter."""
    if cause != PAPIERS_COURT or not _cause_papiers_court(cfg):
        raise ValueError("Aucun avertissement à accepter pour l'instant.")
    maintenant = status.now()
    gardees = dict(status.read().get("acceptations") or {})
    identifiant = uuid.uuid4().hex
    gardees[cause] = {"empreinte": config.empreinte_acceptation(cause, cfg.papiers_password), "le": maintenant, "id": identifiant}
    status.update(acceptations=gardees)
    return maintenant, identifiant


def retirer(cause: str = PAPIERS_COURT, seulement_id: str | None = None) -> bool:
    """Retire l'acceptation. Avec `seulement_id` : seulement si elle porte encore cet identifiant (rien n'a changé depuis).
    Rend vrai si quelque chose a été retiré."""
    gardees = dict(status.read().get("acceptations") or {})
    actuelle = gardees.get(cause)
    if not actuelle or (seulement_id is not None and actuelle.get("id") != seulement_id):
        return False
    del gardees[cause]
    status.update(acceptations=gardees)
    return True
