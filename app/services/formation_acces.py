# services/formation_acces.py
"""
Règles d'accès et de certification des formations, partagées par tous les
endpoints (une seule définition, pour qu'aucun écran ne s'en écarte) :

- accès au contenu (leçons non « aperçu », supports réservés, évaluation) :
  inscription gratuite ou paiement validé. Un paiement « en attente » ou
  « soumis » (code Wave / Orange en cours de vérification) ne donne pas accès ;
- certificat : toutes les leçons suivies ET, si la formation comporte une
  évaluation finale, une tentative réussie (score >= note minimale). Un
  certificat ou un diplôme ne s'obtient que par l'évaluation : sans question
  enregistrée, aucun n'est délivré. Une attestation de participation reste
  acquise en suivant les leçons.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.formation import (
    Certificat,
    Formation,
    FormationInscription,
    FormationLecon,
    FormationModule,
    FormationProgression,
    FormationQuestion,
    FormationTentative,
)
from app.models.users import User

# « paid » : ancien libellé, conservé pour les inscriptions déjà en base
STATUTS_AVEC_ACCES = {"gratuite", "confirmed", "paid"}


def _maintenant(reference: datetime) -> datetime:
    return datetime.now(reference.tzinfo) if reference.tzinfo else datetime.now()


def est_terminee(formation) -> bool:
    """Cochée « terminée » ou date de fin (à défaut, de début) passée."""
    if formation.is_completed:
        return True
    fin = formation.end_date or formation.start_date
    return bool(fin and fin < _maintenant(fin))


def inscriptions_ouvertes(formation) -> bool:
    """Non terminée, non complète et date limite d'inscription non dépassée."""
    if est_terminee(formation) or formation.is_full:
        return False
    limite = formation.registration_deadline
    return not limite or limite >= _maintenant(limite)


def est_staff(user: Optional[User]) -> bool:
    return bool(user and (user.is_staff or user.is_superuser))


def a_acces(inscription: Optional[FormationInscription]) -> bool:
    return bool(inscription and inscription.payment_status in STATUTS_AVEC_ACCES)


async def inscription_de(db: AsyncSession, formation_id: int, user: Optional[User]) -> Optional[FormationInscription]:
    """Inscription de l'utilisateur (par compte, sinon par email sans tenir compte de la casse)."""
    if not user:
        return None
    rows = (await db.execute(
        select(FormationInscription).where(
            FormationInscription.formation_id == formation_id,
            (FormationInscription.user_id == user.id)
            | (func.lower(func.btrim(FormationInscription.participant_email)) == (user.email or "").strip().lower()),
        ).order_by(FormationInscription.id)
    )).scalars().all()
    # Priorité à une inscription qui donne accès (doublons éventuels)
    return next((i for i in rows if a_acces(i)), rows[0] if rows else None)


async def progression(db: AsyncSession, formation_id: int, inscription_id: int) -> tuple:
    """(leçons vues, total des leçons) de la formation."""
    total = (await db.execute(
        select(func.count(FormationLecon.id))
        .join(FormationModule, FormationLecon.module_id == FormationModule.id)
        .where(FormationModule.formation_id == formation_id)
    )).scalar() or 0
    vues = (await db.execute(
        select(func.count(func.distinct(FormationProgression.lecon_id)))
        .join(FormationLecon, FormationLecon.id == FormationProgression.lecon_id)
        .join(FormationModule, FormationLecon.module_id == FormationModule.id)
        .where(FormationProgression.inscription_id == inscription_id, FormationModule.formation_id == formation_id)
    )).scalar() or 0
    return vues, total


MODES_PARTICIPATION = ("presentiel", "en_ligne")


async def places_par_mode(db: AsyncSession, formation: Formation) -> dict:
    """
    Places prises et restantes pour chaque mode d'une formation.

    Une formation hybride peut fixer un quota distinct en présentiel et en
    ligne. Quand le présentiel est complet, il n'est plus proposé et seule
    l'inscription en ligne reste ouverte ; quand les deux quotas sont
    atteints, la formation est complète. Une formation qui ne fixe aucun
    quota par mode reste pilotée par `max_participants`.
    """
    pris = {m: 0 for m in MODES_PARTICIPATION}
    lignes = (await db.execute(
        select(FormationInscription.mode_participation, func.count(FormationInscription.id))
        .where(FormationInscription.formation_id == formation.id)
        .group_by(FormationInscription.mode_participation)
    )).all()
    for mode, nombre in lignes:
        if mode in pris:
            pris[mode] = nombre

    maxima = {"presentiel": formation.max_presentiel, "en_ligne": formation.max_en_ligne}
    detail = {}
    for mode in MODES_PARTICIPATION:
        maximum = maxima[mode]
        propose = formation.mode == "hybride" or formation.mode == mode
        restantes = None if maximum is None else max(0, maximum - pris[mode])
        detail[mode] = {
            "maximum": maximum,
            "pris": pris[mode],
            "restantes": restantes,
            # Un mode non proposé par la formation, ou dont le quota est
            # atteint, disparaît du formulaire d'inscription.
            "ouvert": bool(propose and (restantes is None or restantes > 0)),
        }
    return detail


def mode_complet(detail: dict, mode: str) -> bool:
    return not detail.get(mode, {}).get("ouvert", False)


async def nombre_questions(db: AsyncSession, formation_id: int) -> int:
    return (await db.execute(
        select(func.count(FormationQuestion.id)).where(FormationQuestion.formation_id == formation_id)
    )).scalar() or 0


async def evaluation_reussie(db: AsyncSession, inscription_id: int) -> bool:
    return bool((await db.execute(
        select(func.count(FormationTentative.id)).where(
            FormationTentative.inscription_id == inscription_id, FormationTentative.reussi == True  # noqa: E712
        )
    )).scalar())


async def certificat_de(db: AsyncSession, inscription_id: int) -> Optional[Certificat]:
    return (await db.execute(
        select(Certificat).where(Certificat.inscription_id == inscription_id)
    )).scalars().first()


async def delivrer_certificat_si_eligible(
    db: AsyncSession, formation: Formation, inscription: FormationInscription
) -> Optional[Certificat]:
    """
    Marque l'inscription complétée et émet le certificat si les conditions
    sont réunies. Retourne le certificat NOUVELLEMENT émis (None sinon).
    Ne commit pas.
    """
    if not a_acces(inscription):
        return None
    vues, total = await progression(db, formation.id, inscription.id)
    lecons_ok = vues >= total  # une formation sans leçon n'est validée que par l'évaluation
    nb_q = await nombre_questions(db, formation.id)
    if total == 0 and nb_q == 0:
        return None
    if not lecons_ok:
        return None
    # Un certificat (ou un diplôme) s'obtient par l'évaluation : tant que la
    # formation n'a aucune question, rien n'est délivré. Une attestation de
    # participation, elle, reste acquise en suivant les leçons.
    exige_evaluation = (formation.document_delivre or "") in ("certificat", "diplome")
    if exige_evaluation and nb_q == 0:
        return None
    if nb_q > 0 and not await evaluation_reussie(db, inscription.id):
        return None

    if not inscription.is_completed:
        inscription.is_completed = True
        inscription.completed_at = datetime.utcnow()
    if inscription.certificate_issued or await certificat_de(db, inscription.id):
        inscription.certificate_issued = True
        return None
    certificat = Certificat(
        inscription_id=inscription.id,
        formation_title=formation.title,
        participant_name=inscription.participant_name,
        participant_email=inscription.participant_email,
    )
    db.add(certificat)
    inscription.certificate_issued = True
    return certificat
