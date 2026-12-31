# services/osc_dynamisme.py
"""
Score de dynamisme d'une OSC.

À ne pas confondre avec le barème sur 20 points
(app/services/osc_autoevaluation.py), qui est déclaratif et statique : il
note des pièces fournies. Le dynamisme compte des **actes**, mois par mois,
avec un plafond mensuel pour qu'une rafale de publications sur une semaine
ne vaille pas une année d'activité régulière.

Barème retenu (demande PdoC) :

- vidéos publiées .............. 12 points, 1 point par mois au plus
- actualités publiées .......... 12 points, 0,5 point par actualité,
                                 2 actualités par mois au plus
- activités annoncées à l'agenda 12 points, mêmes règles que les actualités
- participation aux formations . 12 points, 1 point par formation suivie,
                                 en ligne comme en présentiel

Le score porte sur les douze derniers mois glissants.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.crasc import Evenement, News, Osc
from app.models.formation import FormationInscription
from app.models.users import User

MOIS_OBSERVES = 12

VOLETS = {
    "videos": {"libelle": "Vidéos publiées", "maximum": 12, "par_acte": 1.0, "actes_par_mois": 1},
    "actualites": {"libelle": "Actualités publiées", "maximum": 12, "par_acte": 0.5, "actes_par_mois": 2},
    "agenda": {"libelle": "Activités annoncées à l'agenda", "maximum": 12, "par_acte": 0.5, "actes_par_mois": 2},
    "formations": {"libelle": "Participation aux formations", "maximum": 12, "par_acte": 1.0, "actes_par_mois": None},
}

MAXIMUM_TOTAL = sum(v["maximum"] for v in VOLETS.values())


def _depuis() -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=30 * MOIS_OBSERVES)


def _points(volet: str, actes_par_mois: dict) -> float:
    """Applique le plafond mensuel puis le plafond du volet."""
    regle = VOLETS[volet]
    total = 0.0
    for nombre in actes_par_mois.values():
        retenus = nombre if regle["actes_par_mois"] is None else min(nombre, regle["actes_par_mois"])
        total += retenus * regle["par_acte"]
    return min(total, regle["maximum"])


async def _par_mois(db, colonne_date, *conditions) -> dict:
    """Nombre d'actes par mois, sur la période observée."""
    mois = func.date_trunc("month", colonne_date)
    lignes = (await db.execute(
        select(mois, func.count()).where(colonne_date >= _depuis(), *conditions).group_by(mois)
    )).all()
    return {str(cle): nombre for cle, nombre in lignes if cle is not None}


async def calculer(db: AsyncSession, osc: Osc) -> dict:
    """Score de dynamisme détaillé, volet par volet."""
    from app.models.crasc import CrascVideo

    comptes = {
        "videos": await _par_mois(
            db, CrascVideo.created_at,
            CrascVideo.osc_id == osc.id, CrascVideo.statut_publication == "publie",
        ),
        "actualites": await _par_mois(
            db, News.created_at,
            News.osc_id == osc.id, News.statut_publication == "publie",
        ),
        "agenda": await _par_mois(db, Evenement.date_debut, Evenement.osc_id == osc.id),
    }

    # Participation aux formations : les inscriptions des comptes rattachés à
    # l'OSC, ou dont la structure déclarée porte son nom. En ligne comme en
    # présentiel : le mode ne change rien aux points.
    comptes_osc = (await db.execute(select(User.id).where(User.osc_id == osc.id))).scalars().all()
    appartenance = [FormationInscription.organisation == osc.name]
    if comptes_osc:
        appartenance.append(FormationInscription.user_id.in_(comptes_osc))
    comptes["formations"] = await _par_mois(db, FormationInscription.created_at, or_(*appartenance))

    detail = {}
    total = 0.0
    for volet, regle in VOLETS.items():
        points = _points(volet, comptes[volet])
        total += points
        detail[volet] = {
            "libelle": regle["libelle"],
            "points": round(points, 1),
            "maximum": regle["maximum"],
            "actes": sum(comptes[volet].values()),
            "plafond_mensuel": regle["actes_par_mois"],
        }

    return {
        "total": round(total, 1),
        "maximum": MAXIMUM_TOTAL,
        "mois_observes": MOIS_OBSERVES,
        "detail": detail,
    }
