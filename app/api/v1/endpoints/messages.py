# api/v1/endpoints/messages.py | Messages adressés à une sélection d'OSC ou de PTF
import json
import logging
from typing import List, Optional, Tuple

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy.orm import selectinload
from sqlmodel import and_, desc, func, or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.auth import get_current_staff_user
from app.core.config import settings
from app.database.session import get_db
from app.models.crasc import Crasc, Osc, OscType, Region
from app.models.forum import PoleConcertation, TaskForceOsc, task_force_osc_membre
from app.models.contact import ContactMessage
from app.models.formation import Formation, FormationInscription
from app.models.message_groupe import MessageGroupe
from app.models.notification import Notification
from app.models.ptf import Ptf
from app.models.users import User
from app.models.volontaire import Volontaire
from app.schemas.message_groupe import (
    ApercuDestinataires,
    CriteresDestinataires,
    CriteresDisponibles,
    DestinataireApercu,
    MessageGroupeCreate,
    MessageGroupeRead,
    PieceJointeMessage,
    OptionCritere,
    OscChoisissable,
)
from app.services.email import send_message_groupe
from app.services.file_uploads import save_message_attachment
from app.services.journal import journaliser
from app.services.osc_etiquettes import CATEGORIES, filtre_categorie
from app.services.recherche import contient, egal

logger = logging.getLogger(__name__)
messages_router = APIRouter()

APERCU_MAX = 25


def _crasc_impose(current_user: User) -> Optional[int]:
    """
    CRASC auquel l'expéditeur est limité.

    Un administrateur rattaché à un CRASC n'écrit qu'à ses membres : quels que
    soient les critères cochés, la sélection est ramenée à son CRASC et les
    PTF, qui sont nationaux, lui sont fermés. Un superutilisateur n'est pas
    limité.
    """
    if current_user.is_superuser:
        return None
    return current_user.crasc_id


def _criteres_renseignes(criteres: CriteresDestinataires) -> bool:
    return bool(
        criteres.crasc_ids or criteres.type_osc_ids or criteres.categories
        or criteres.regions or criteres.pole_ids or criteres.task_force_ids
        or criteres.osc_ids or criteres.formation_ids or criteres.contact_motifs
        or criteres.volontaire_domaines or criteres.tous_les_volontaires
        or criteres.emails_associes
        or criteres.toutes_les_osc or criteres.ptf_categories or criteres.tous_les_ptf
    )


async def _oscs_ciblees(
    db: AsyncSession, criteres: CriteresDestinataires, crasc_impose: Optional[int] = None
) -> List[Osc]:
    """OSC correspondant aux critères (ET entre critères, OU à l'intérieur)."""
    vise_osc = bool(
        criteres.toutes_les_osc or criteres.crasc_ids or criteres.type_osc_ids
        or criteres.categories or criteres.regions or criteres.pole_ids
        or criteres.task_force_ids
    )
    if not vise_osc and not criteres.osc_ids:
        return []

    # Une fiche masquée de l'annuaire public reste une OSC membre de la
    # plateforme : elle doit recevoir les messages. Seules les fiches rejetées
    # sont écartées. Les effectifs affichés correspondent ainsi exactement à
    # ceux des pôles, des CRASC et de l'annuaire.
    conditions = [Osc.statut_publication == "publie"]
    if crasc_impose:
        conditions.append(Osc.crasc_id == crasc_impose)
    if criteres.crasc_ids:
        conditions.append(Osc.crasc_id.in_(criteres.crasc_ids))
    if criteres.type_osc_ids:
        conditions.append(Osc.type_id.in_(criteres.type_osc_ids))
    if criteres.categories:
        conditions.append(or_(*[filtre_categorie(Osc.categorie, c) for c in criteres.categories]))
    if criteres.regions:
        conditions.append(or_(*[egal(Osc.region_nom, r) for r in criteres.regions]))
    if criteres.pole_ids:
        conditions.append(Osc.poles.any(PoleConcertation.id.in_(criteres.pole_ids)))
    if criteres.task_force_ids:
        # Task forces de l'espace collaboratif : groupes d'OSC
        membres = select(task_force_osc_membre.c.osc_id).where(
            task_force_osc_membre.c.task_force_id.in_(criteres.task_force_ids)
        )
        conditions.append(Osc.id.in_(membres))

    # OSC choisies une à une : elles s'ajoutent au résultat des critères, et
    # restent soumises au périmètre du CRASC de l'expéditeur.
    choisies = []
    if criteres.osc_ids:
        choisies = [Osc.id.in_(criteres.osc_ids), Osc.statut_publication == "publie"]
        if crasc_impose:
            choisies.append(Osc.crasc_id == crasc_impose)

    if not vise_osc:
        result = await db.execute(
            select(Osc).options(selectinload(Osc.poles)).where(*choisies).order_by(Osc.name)
        )
        return list(result.scalars().unique().all())

    requete = select(Osc).options(selectinload(Osc.poles)).where(*conditions)
    if choisies:
        requete = select(Osc).options(selectinload(Osc.poles)).where(
            or_(and_(*conditions), and_(*choisies))
        )
    result = await db.execute(requete.order_by(Osc.name))
    return list(result.scalars().unique().all())


async def _ptfs_ciblees(
    db: AsyncSession, criteres: CriteresDestinataires, crasc_impose: Optional[int] = None
) -> List[Ptf]:
    """Partenaires techniques et financiers visés, par catégorie."""
    if crasc_impose:
        return []
    if not (criteres.ptf_categories or criteres.tous_les_ptf):
        return []
    requete = select(Ptf).order_by(Ptf.name)
    if not criteres.tous_les_ptf:
        requete = requete.where(or_(*[egal(Ptf.categorie, c) for c in criteres.ptf_categories]))
    result = await db.execute(requete)
    return list(result.scalars().unique().all())


async def _comptes_des_oscs(db: AsyncSession, osc_ids: List[int]) -> dict:
    """Comptes utilisateurs actifs rattachés aux OSC visées (osc_id → User)."""
    if not osc_ids:
        return {}
    result = await db.execute(
        select(User).where(User.osc_id.in_(osc_ids), User.is_active == True)  # noqa: E712
    )
    comptes = {}
    for utilisateur in result.scalars().all():
        comptes.setdefault(utilisateur.osc_id, utilisateur)
    return comptes


async def _resoudre(
    db: AsyncSession, criteres: CriteresDestinataires, crasc_impose: Optional[int] = None
) -> Tuple[List[DestinataireApercu], List[Tuple[str, str]], List[User]]:
    """Destinataires, couples (nom, email) à écrire et comptes à notifier."""
    oscs = await _oscs_ciblees(db, criteres, crasc_impose)
    ptfs = await _ptfs_ciblees(db, criteres, crasc_impose)
    comptes = await _comptes_des_oscs(db, [o.id for o in oscs])

    destinataires: List[DestinataireApercu] = []
    emails: List[Tuple[str, str]] = []
    a_notifier: List[User] = []

    for osc in oscs:
        compte = comptes.get(osc.id)
        email = (osc.email or (compte.email if compte else "") or "").strip()
        destinataires.append(
            DestinataireApercu(nom=osc.name, email=email or None, type="osc", a_un_compte=compte is not None)
        )
        if email:
            emails.append((osc.name, email))
        if compte:
            a_notifier.append(compte)

    for ptf in ptfs:
        email = (ptf.email or "").strip()
        destinataires.append(
            DestinataireApercu(nom=ptf.name, email=email or None, type="ptf", a_un_compte=False)
        )
        if email:
            emails.append((ptf.name, email))

    # Publics hors annuaire : inscrits aux formations, candidats au bénévolat,
    # personnes passées par le formulaire de contact, adresses associées.
    # Une même adresse n'est servie qu'une fois, tous publics confondus.
    deja = {email.lower() for _, email in emails}

    def ajouter(nom: str, email: Optional[str], type_: str) -> None:
        adresse = (email or "").strip()
        if not adresse or adresse.lower() in deja:
            return
        deja.add(adresse.lower())
        destinataires.append(DestinataireApercu(nom=nom or adresse, email=adresse, type=type_, a_un_compte=False))
        emails.append((nom or adresse, adresse))

    if criteres.formation_ids:
        lignes = (await db.execute(
            select(FormationInscription).where(
                FormationInscription.formation_id.in_(criteres.formation_ids)
            ).order_by(FormationInscription.participant_name)
        )).scalars().all()
        for inscription in lignes:
            ajouter(inscription.participant_name, inscription.participant_email, "formation")

    if criteres.tous_les_volontaires or criteres.volontaire_domaines:
        requete = select(Volontaire).order_by(Volontaire.nom)
        if not criteres.tous_les_volontaires:
            requete = requete.where(or_(*[egal(Volontaire.domaine, d) for d in criteres.volontaire_domaines]))
        for volontaire in (await db.execute(requete)).scalars().all():
            ajouter(volontaire.nom, volontaire.email, "volontaire")

    if criteres.contact_motifs:
        lignes = (await db.execute(
            select(ContactMessage)
            .where(or_(*[egal(ContactMessage.motif, m) for m in criteres.contact_motifs]))
            .order_by(ContactMessage.created_at.desc())
        )).scalars().all()
        for message in lignes:
            ajouter(f"{message.prenoms} {message.nom}".strip(), message.email, "contact")

    for adresse in criteres.emails_associes:
        ajouter(adresse.strip(), adresse, "associe")

    return destinataires, emails, a_notifier


@messages_router.get("/criteres", response_model=CriteresDisponibles)
async def criteres_disponibles(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Valeurs sélectionnables et nombre d'OSC publiées derrière chacune."""
    # Même règle que pour la sélection : les fiches masquées comptent parmi
    # les destinataires, les fiches rejetées non.
    crasc_impose = _crasc_impose(current_user)
    publiees = (Osc.statut_publication == "publie",)
    if crasc_impose:
        # L'admin CRASC ne voit que son CRASC : les effectifs affichés sont
        # ceux de ses membres, pas ceux de toute la plateforme.
        publiees = publiees + (Osc.crasc_id == crasc_impose,)

    async def compter(colonne) -> dict:
        result = await db.execute(
            select(colonne, func.count(Osc.id)).where(*publiees).group_by(colonne)
        )
        return {cle: nb for cle, nb in result.all() if cle is not None}

    par_crasc = await compter(Osc.crasc_id)
    par_type = await compter(Osc.type_id)
    par_region = await compter(Osc.region_nom)

    requete_crascs = select(Crasc).order_by(Crasc.name)
    if crasc_impose:
        requete_crascs = requete_crascs.where(Crasc.id == crasc_impose)
    crascs = (await db.execute(requete_crascs)).scalars().all()
    types = (await db.execute(select(OscType).order_by(OscType.name))).scalars().all()
    poles = (await db.execute(select(PoleConcertation).order_by(PoleConcertation.name))).scalars().all()
    task_forces = (await db.execute(
        select(TaskForceOsc).where(TaskForceOsc.actif == True).order_by(TaskForceOsc.ordre, TaskForceOsc.nom)  # noqa: E712
    )).scalars().unique().all()
    regions = (await db.execute(select(Region).order_by(Region.name))).scalars().all()

    categories = []
    for code, (sigle, libelle, _) in CATEGORIES.items():
        nb = (await db.execute(
            select(func.count(Osc.id)).where(*publiees, filtre_categorie(Osc.categorie, code))
        )).scalar_one()
        categories.append(OptionCritere(valeur=code, libelle=f"{libelle} ({sigle})", nombre=nb))

    async def nb_osc_pole(pole_id: int) -> int:
        return (await db.execute(
            select(func.count(Osc.id)).where(*publiees, Osc.poles.any(PoleConcertation.id == pole_id))
        )).scalar_one()

    async def nb_osc_task_force(tf_id: int) -> int:
        membres = select(task_force_osc_membre.c.osc_id).where(
            task_force_osc_membre.c.task_force_id == tf_id
        )
        return (await db.execute(
            select(func.count(Osc.id)).where(*publiees, Osc.id.in_(membres))
        )).scalar_one()

    # PTF regroupés par catégorie (bailleurs, agences, ONG internationales…).
    # Nationaux : ils ne sont pas proposés à un administrateur de CRASC.
    categories_ptf = []
    if not crasc_impose:
        ptf_par_categorie = await db.execute(
            select(Ptf.categorie, func.count(Ptf.id)).group_by(Ptf.categorie)
        )
        categories_ptf = [
            OptionCritere(valeur=cat, libelle=cat, nombre=nb)
            for cat, nb in ptf_par_categorie.all() if cat
        ]

    # Formations : inscrits joignables par session. Un administrateur de CRASC
    # ne voit que les formations de son CRASC.
    requete_formations = select(Formation).order_by(Formation.start_date.desc().nullslast(), Formation.title)
    if crasc_impose:
        requete_formations = requete_formations.where(
            or_(Formation.crasc_id == crasc_impose, Formation.tous_crasc == True)  # noqa: E712
        )
    formations = []
    for formation in (await db.execute(requete_formations.limit(100))).scalars().all():
        nb = (await db.execute(
            select(func.count(FormationInscription.id)).where(FormationInscription.formation_id == formation.id)
        )).scalar_one()
        formations.append(OptionCritere(valeur=str(formation.id), libelle=formation.title, nombre=nb))

    # Bénévolat et messages de contact : listes nationales, non proposées à un
    # administrateur de CRASC, dont les envois restent limités à ses membres.
    volontaire_domaines = []
    contact_motifs = []
    if not crasc_impose:
        lignes = (await db.execute(
            select(Volontaire.domaine, func.count(Volontaire.id)).group_by(Volontaire.domaine)
        )).all()
        volontaire_domaines = [
            OptionCritere(valeur=domaine, libelle=domaine, nombre=nb)
            for domaine, nb in sorted(lignes, key=lambda l: -l[1]) if domaine
        ]
        lignes = (await db.execute(
            select(ContactMessage.motif, func.count(ContactMessage.id)).group_by(ContactMessage.motif)
        )).all()
        contact_motifs = [
            OptionCritere(valeur=motif, libelle=motif, nombre=nb)
            for motif, nb in sorted(lignes, key=lambda l: -l[1]) if motif
        ]

    return CriteresDisponibles(
        crasc=[OptionCritere(valeur=str(c.id), libelle=c.name, nombre=par_crasc.get(c.id, 0)) for c in crascs],
        formations=formations,
        volontaire_domaines=volontaire_domaines,
        contact_motifs=contact_motifs,
        types_osc=[OptionCritere(valeur=str(t.id), libelle=t.name, nombre=par_type.get(t.id, 0)) for t in types],
        categories=categories,
        regions=[OptionCritere(valeur=r.name, libelle=r.name, nombre=par_region.get(r.name, 0)) for r in regions],
        poles=[OptionCritere(valeur=str(p.id), libelle=p.name, nombre=await nb_osc_pole(p.id)) for p in poles],
        task_forces=[
            OptionCritere(valeur=str(tf.id), libelle=tf.nom, nombre=await nb_osc_task_force(tf.id))
            for tf in task_forces
        ],
        categories_ptf=sorted(categories_ptf, key=lambda o: o.libelle),
    )


def _url_piece(chemin: str) -> str:
    return f"{settings.API_BASE_URL}/static/{chemin}"


@messages_router.post("/pieces-jointes", response_model=PieceJointeMessage, status_code=status.HTTP_201_CREATED)
async def deposer_piece_jointe(
    fichier: UploadFile = File(...),
    current_user: User = Depends(get_current_staff_user),
):
    """
    Dépose une pièce jointe (PDF, Word, image, audio, vidéo) et renvoie son
    lien. Le message porte le lien de téléchargement plutôt que le fichier
    lui-même : une pièce lourde expédiée en nombre dégraderait la réputation
    d'expédition de toute la plateforme.
    """
    chemin, taille = save_message_attachment(fichier)
    return PieceJointeMessage(nom=fichier.filename or "Document", chemin=chemin, taille=taille,
                              url=_url_piece(chemin))


@messages_router.get("/osc", response_model=List[OscChoisissable])
async def rechercher_osc(
    search: Optional[str] = Query(None, description="Nom, sigle ou région"),
    ids: Optional[str] = Query(None, description="Identifiants déjà sélectionnés, séparés par des virgules"),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """
    OSC proposées à la sélection nominative. La recherche est tolérante à la
    casse et aux accents. `ids` permet de réafficher les OSC déjà cochées,
    même si elles ne figurent pas dans la recherche en cours.
    """
    crasc_impose = _crasc_impose(current_user)
    conditions = [Osc.statut_publication == "publie"]
    if crasc_impose:
        conditions.append(Osc.crasc_id == crasc_impose)

    deja_choisies = [int(i) for i in (ids or "").split(",") if i.strip().isdigit()]
    if search and search.strip():
        conditions.append(or_(
            contient(Osc.name, search),
            contient(Osc.sigle, search),
            contient(Osc.region_nom, search),
        ))

    requete = select(Osc).options(selectinload(Osc.crasc)).where(*conditions)
    if deja_choisies:
        requete = select(Osc).options(selectinload(Osc.crasc)).where(
            or_(and_(*conditions), and_(Osc.id.in_(deja_choisies), *([Osc.crasc_id == crasc_impose] if crasc_impose else [])))
        )
    oscs = (await db.execute(requete.order_by(Osc.name).limit(limit + len(deja_choisies)))).scalars().unique().all()
    return [
        OscChoisissable(
            id=osc.id,
            nom=osc.name,
            crasc=osc.crasc.name if osc.crasc else None,
            email=(osc.email or "").strip() or None,
        )
        for osc in oscs
    ]


@messages_router.post("/destinataires", response_model=ApercuDestinataires)
async def previsualiser_destinataires(
    criteres: CriteresDestinataires,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Qui recevra le message, avant de l'envoyer."""
    if not _criteres_renseignes(criteres):
        raise HTTPException(status_code=400, detail="Sélectionnez au moins un critère de destinataires.")
    destinataires, emails, a_notifier = await _resoudre(db, criteres, _crasc_impose(current_user))
    return ApercuDestinataires(
        total=len(destinataires),
        avec_email=len(emails),
        avec_compte=len(a_notifier),
        sans_email=sum(1 for d in destinataires if not d.email),
        apercu=destinataires[:APERCU_MAX],
    )


@messages_router.post("", response_model=MessageGroupeRead, status_code=status.HTTP_201_CREATED)
async def envoyer_message_groupe(
    data: MessageGroupeCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Envoyer un message à la sélection : email + notification dans la plateforme."""
    if not _criteres_renseignes(data.criteres):
        raise HTTPException(status_code=400, detail="Sélectionnez au moins un critère de destinataires.")

    destinataires, emails, a_notifier = await _resoudre(db, data.criteres, _crasc_impose(current_user))
    if not destinataires:
        raise HTTPException(status_code=404, detail="Aucun destinataire ne correspond à cette sélection.")

    auteur_nom = current_user.full_name or current_user.username or current_user.email

    for compte in a_notifier:
        db.add(
            Notification(
                user_id=compte.id,
                title=data.objet,
                message=data.message,
                type="message",
                link_url=data.lien,
            )
        )

    pieces = [
        {"nom": p.nom, "chemin": p.chemin, "taille": p.taille, "url": _url_piece(p.chemin)}
        for p in data.pieces_jointes
    ]

    envoi = MessageGroupe(
        objet=data.objet.strip(),
        message=data.message.strip(),
        criteres=json.dumps(data.criteres.model_dump(), ensure_ascii=False),
        lien=data.lien,
        pieces_jointes=json.dumps(pieces, ensure_ascii=False) if pieces else None,
        nb_destinataires=len(destinataires),
        nb_emails=len(emails),
        nb_notifications=len(a_notifier),
        auteur_id=current_user.id,
        auteur_nom=auteur_nom,
    )
    db.add(envoi)
    await db.commit()
    await db.refresh(envoi)

    for nom, email in emails:
        background_tasks.add_task(
            send_message_groupe,
            destinataire=email,
            nom_destinataire=nom,
            objet=envoi.objet,
            message=envoi.message,
            lien=envoi.lien,
            auteur=auteur_nom,
            pieces_jointes=pieces,
        )

    await journaliser(
        db, current_user, action="message_groupe_envoye",
        cible_type="message", cible_id=str(envoi.id), cible_libelle=envoi.objet,
        details=f"{len(destinataires)} destinataire(s) · {len(emails)} email(s) · {len(a_notifier)} notification(s)",
    )

    return envoi


@messages_router.get("", response_model=List[MessageGroupeRead])
async def historique_messages(
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """
    Messages groupés déjà envoyés, du plus récent au plus ancien. Un
    administrateur rattaché à un CRASC ne voit que ses propres envois.
    """
    requete = select(MessageGroupe).order_by(desc(MessageGroupe.created_at)).limit(limit)
    if _crasc_impose(current_user):
        requete = requete.where(MessageGroupe.auteur_id == current_user.id)
    result = await db.execute(requete)
    return result.scalars().all()
