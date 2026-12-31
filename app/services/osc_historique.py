# services/osc_historique.py
"""
Historique d'une OSC : publications, bonnes pratiques, documents manquants.

Le barème de notation (osc_autoevaluation.py) donne un état instantané. Ici
on garde la trace datée de chaque changement, on signale ce qui manque et ce
qui n'a pas été mis à jour depuis trop longtemps.
"""
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from sqlalchemy import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.crasc import Evenement, News, Osc
from app.models.osc_historique import OscBonnePratique
from app.models.users import User

# Les six éléments du barème, avec leur poids et la durée au-delà de laquelle
# la pièce est considérée comme non mise à jour. Un récépissé ne périme pas ;
# un plan d'action ou un rapport annuel, si.
CRITERES = {
    "document_formalisation": {"libelle": "Document de formalisation", "points": 7, "validite_mois": None},
    "existence_siege": {"libelle": "Existence d'un siège", "points": 3, "validite_mois": None},
    "manuel_procedures": {"libelle": "Manuel de procédures", "points": 3, "validite_mois": 36},
    "plan_action": {"libelle": "Plan d'action", "points": 3, "validite_mois": 12},
    "rapports_annuels": {"libelle": "Rapports annuels d'activités", "points": 3, "validite_mois": 12},
    "adhesion_crasc": {"libelle": "Adhésion au CRASC", "points": 1, "validite_mois": None},
}

LIBELLES_FORMALISATION = {
    "journal_officiel": "Déclaration au Journal Officiel",
    "recepisse_declaration": "Récépissé de déclaration",
    "agrement_decret": "Agrément / décret",
    "recepisse_depot": "Récépissé de dépôt",
    "statuts_reglement": "Statuts et règlement intérieur",
}


def etat_actuel(osc: Osc) -> dict:
    """État du jour de chaque critère : acquis ou manquant, avec sa précision."""
    formalisation = osc.type_document_formalisation or ""
    adhesion = (osc.adhesion_crasc_statut == "oui") if osc.adhesion_crasc_statut else bool(osc.adhesion_crasc)
    return {
        "document_formalisation": (
            "acquis" if formalisation else "manquant",
            LIBELLES_FORMALISATION.get(formalisation, formalisation or None),
        ),
        "existence_siege": ("acquis" if osc.existence_siege else "manquant", None),
        "manuel_procedures": ("acquis" if osc.manuel_procedures else "manquant", None),
        "plan_action": ("acquis" if osc.plan_action else "manquant", None),
        "rapports_annuels": ("acquis" if osc.rapports_annuels else "manquant", None),
        "adhesion_crasc": ("acquis" if adhesion else "manquant", None),
    }


async def _derniers_releves(db: AsyncSession, osc_id: int) -> dict:
    """Dernière ligne enregistrée pour chaque critère."""
    lignes = (await db.execute(
        select(OscBonnePratique)
        .where(OscBonnePratique.osc_id == osc_id)
        .order_by(OscBonnePratique.constate_le.desc(), OscBonnePratique.id.desc())
    )).scalars().all()
    derniers = {}
    for ligne in lignes:
        derniers.setdefault(ligne.critere, ligne)
    return derniers


async def enregistrer_changements(
    db: AsyncSession, osc: Osc, auteur: Optional[User] = None
) -> List[OscBonnePratique]:
    """
    Compare l'état du jour au dernier relevé et ajoute une ligne par
    changement. Appelé à chaque enregistrement d'une fiche OSC. Ne commit pas.
    """
    derniers = await _derniers_releves(db, osc.id)
    nouvelles = []
    for critere, (etat, detail) in etat_actuel(osc).items():
        precedent = derniers.get(critere)
        if precedent and precedent.etat == etat and (precedent.detail or None) == (detail or None):
            continue
        ligne = OscBonnePratique(
            osc_id=osc.id,
            critere=critere,
            etat=etat,
            detail=detail,
            auteur_id=auteur.id if auteur else None,
            auteur_nom=(auteur.full_name or auteur.email) if auteur else None,
        )
        db.add(ligne)
        nouvelles.append(ligne)
    return nouvelles


def _perime(critere: str, depuis: Optional[datetime]) -> bool:
    validite = CRITERES[critere]["validite_mois"]
    if not validite or depuis is None:
        return False
    reference = depuis if depuis.tzinfo else depuis.replace(tzinfo=timezone.utc)
    return reference < datetime.now(timezone.utc) - timedelta(days=30 * validite)


async def bonnes_pratiques(db: AsyncSession, osc: Osc) -> List[dict]:
    """
    Un bloc par élément du barème : état du jour, date du dernier changement,
    signalement « manquant » ou « non mis à jour », et historique daté.
    """
    lignes = (await db.execute(
        select(OscBonnePratique)
        .where(OscBonnePratique.osc_id == osc.id)
        .order_by(OscBonnePratique.constate_le.desc(), OscBonnePratique.id.desc())
    )).scalars().all()

    actuel = etat_actuel(osc)
    resultat = []
    for critere, info in CRITERES.items():
        historique = [l for l in lignes if l.critere == critere]
        etat, detail = actuel[critere]
        depuis = historique[0].constate_le if historique else None
        perime = etat == "acquis" and _perime(critere, depuis)
        resultat.append({
            "critere": critere,
            "libelle": info["libelle"],
            "points": info["points"],
            "etat": etat,
            "detail": detail,
            "depuis": depuis,
            "validite_mois": info["validite_mois"],
            # Ce que l'écran doit signaler : rien, « manquant » ou « non mis à jour »
            "signalement": "manquant" if etat == "manquant" else ("non_mis_a_jour" if perime else None),
            "historique": [
                {
                    "etat": l.etat, "detail": l.detail, "constate_le": l.constate_le,
                    "auteur": l.auteur_nom, "commentaire": l.commentaire,
                }
                for l in historique[:10]
            ],
        })
    return resultat


async def publications(db: AsyncSession, osc: Osc, limite: int = 50) -> List[dict]:
    """
    Historique de publication de l'OSC : ses actualités, quel que soit leur
    état, et les activités annoncées à l'agenda en son nom.
    """
    elements = []
    for news in (await db.execute(
        select(News).where(News.osc_id == osc.id).order_by(News.created_at.desc()).limit(limite)
    )).scalars().all():
        elements.append({
            "type": "actualite",
            "titre": news.title,
            "statut": news.statut_publication,
            "date": news.created_at,
            "lien": f"/admin/gestion-des-actualites/{news.slug}/modifier" if news.slug else None,
        })

    for evenement in (await db.execute(
        select(Evenement).where(Evenement.osc_id == osc.id).order_by(Evenement.date_debut.desc()).limit(limite)
    )).scalars().all():
        elements.append({
            "type": "agenda",
            "titre": evenement.title,
            "statut": evenement.statut,
            "date": evenement.date_debut,
            "lien": "/admin/gestion-des-crasc/agenda",
        })

    def _horodatage(element) -> datetime:
        date = element["date"]
        return date if date and date.tzinfo else (date or datetime.min).replace(tzinfo=timezone.utc)

    elements.sort(key=_horodatage, reverse=True)
    return elements[:limite]
