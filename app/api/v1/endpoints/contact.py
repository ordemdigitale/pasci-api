import io
from datetime import datetime

from fastapi import APIRouter, Depends, BackgroundTasks, HTTPException, Query, Response, status
from pydantic import BaseModel, Field as PydanticField
from sqlmodel import func, or_, select, desc
from sqlmodel.ext.asyncio.session import AsyncSession
from typing import Dict, List, Optional

from app.database.session import get_db
from app.core.config import settings
from app.models.contact import ContactMessage, ContactReponse
from app.models.site_config import SiteConfig
from app.models.users import User
from app.schemas.contact import (
    ContactEmailsRead,
    ContactEmailsUpdate,
    ContactMessageCreate,
    ContactMessageDetail,
    ContactMessageRead,
    ContactMessageUpdate,
    ContactReponseCreate,
    ContactReponseRead,
)
from app.services.email import (
    send_contact_accuse,
    send_contact_notif_admin,
    send_contact_reponse,
)
from app.core.auth import get_current_staff_user, get_current_superuser
from app.services.journal import journaliser
from app.services.email import send_message_groupe
from app.services.recherche import contient

contact_router = APIRouter()

# Clé de configuration : boîtes mails qui reçoivent les nouveaux messages
CLE_EMAILS_NOTIF = "contact_notification_emails"


async def _emails_notification(db: AsyncSession) -> List[str]:
    """Destinataires des notifications de contact.

    Configurés dans le backoffice (liste séparée par des virgules) ; à défaut on
    retombe sur ADMIN_EMAIL. Sans cette configuration les messages partaient vers
    SMTP_FROM (noreply@…) et n'arrivaient dans aucune boîte réelle.
    """
    result = await db.execute(select(SiteConfig).where(SiteConfig.key == CLE_EMAILS_NOTIF))
    row = result.scalars().first()
    emails = [e.strip() for e in (row.value or "").split(",") if e.strip()] if row else []
    return emails or [settings.ADMIN_EMAIL]


async def _get_message_ou_404(db: AsyncSession, contact_id: int) -> ContactMessage:
    result = await db.execute(select(ContactMessage).where(ContactMessage.id == contact_id))
    msg = result.scalar_one_or_none()
    if not msg:
        raise HTTPException(status_code=404, detail="Message non trouvé.")
    return msg


async def _reponses(db: AsyncSession, contact_id: int) -> List[ContactReponse]:
    result = await db.execute(
        select(ContactReponse)
        .where(ContactReponse.contact_id == contact_id)
        .order_by(ContactReponse.created_at.asc())
    )
    return list(result.scalars().all())


@contact_router.post("", response_model=ContactMessageRead, status_code=status.HTTP_201_CREATED)
async def create_contact(
    data: ContactMessageCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """Soumettre un message de contact."""
    msg = ContactMessage(**data.model_dump())
    db.add(msg)
    await db.commit()
    await db.refresh(msg)

    destinataires = await _emails_notification(db)

    # Accusé de réception à l'expéditeur
    background_tasks.add_task(
        send_contact_accuse,
        nom=msg.nom,
        prenoms=msg.prenoms,
        email=msg.email,
        motif=msg.motif,
        categorie=msg.categorie_acteur,
        message=msg.message,
    )

    # Notification interne à l'équipe PASCI
    background_tasks.add_task(
        send_contact_notif_admin,
        nom=msg.nom,
        prenoms=msg.prenoms,
        email=msg.email,
        motif=msg.motif,
        categorie=msg.categorie_acteur,
        fonction=msg.fonction,
        contact=msg.contact,
        pays=msg.pays,
        lieu_residence=msg.lieu_residence,
        message=msg.message,
        destinataires=destinataires,
    )

    return msg


def _filtres_contact(statut: Optional[str], motif: Optional[str], search: Optional[str]) -> list:
    """Conditions communes à la liste, aux statistiques et à l'export."""
    filtres = []
    if statut:
        filtres.append(ContactMessage.statut == statut)
    if motif:
        filtres.append(contient(ContactMessage.motif, motif))
    if search and search.strip():
        # Tri par mot-clé : chaque mot doit figurer dans la fiche, sans tenir
        # compte de la casse ni des accents.
        for mot in search.split():
            filtres.append(or_(
                contient(ContactMessage.nom, mot),
                contient(ContactMessage.prenoms, mot),
                contient(ContactMessage.email, mot),
                contient(ContactMessage.motif, mot),
                contient(ContactMessage.message, mot),
                contient(ContactMessage.fonction, mot),
                contient(ContactMessage.lieu_residence, mot),
                contient(ContactMessage.categorie_acteur, mot),
            ))
    return filtres


@contact_router.get("", response_model=List[ContactMessageRead], status_code=status.HTTP_200_OK)
async def get_contacts(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    statut: Optional[str] = Query(None),
    motif: Optional[str] = Query(None, description="Motif exact ou partiel"),
    search: Optional[str] = Query(None, description="Mots-clés : nom, email, motif, contenu du message"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Lister les messages de contact, avec recherche par mot-clé et filtre par motif."""
    query = (
        select(ContactMessage)
        .where(*_filtres_contact(statut, motif, search))
        .order_by(desc(ContactMessage.created_at))
        .offset(skip)
        .limit(limit)
    )
    result = await db.execute(query)
    return result.scalars().all()


@contact_router.get("/statistiques")
async def statistiques_contact(
    statut: Optional[str] = Query(None),
    motif: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
) -> Dict[str, object]:
    """
    Comptage automatique des messages de contact par motif et par état,
    sur le même périmètre que la liste (filtres et mots-clés compris).
    """
    filtres = _filtres_contact(statut, motif, search)

    async def repartition(colonne):
        lignes = (await db.execute(
            select(colonne, func.count(ContactMessage.id)).where(*filtres).group_by(colonne)
        )).all()
        return [
            {"valeur": valeur or "Non renseigné", "nombre": nombre}
            for valeur, nombre in sorted(lignes, key=lambda l: -l[1])
        ]

    total = (await db.execute(select(func.count(ContactMessage.id)).where(*filtres))).scalar_one()
    return {
        "total": total,
        "par_motif": await repartition(ContactMessage.motif),
        "par_statut": await repartition(ContactMessage.statut),
        "par_categorie_acteur": await repartition(ContactMessage.categorie_acteur),
    }


@contact_router.get("/export")
async def exporter_contacts(
    statut: Optional[str] = Query(None),
    motif: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Messages de contact au format Excel (.xlsx), sur le périmètre filtré."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    filtres = _filtres_contact(statut, motif, search)
    messages = (await db.execute(
        select(ContactMessage).where(*filtres).order_by(desc(ContactMessage.created_at))
    )).scalars().all()

    classeur = Workbook()
    feuille = classeur.active
    feuille.title = "Messages"
    entetes = ["Date", "Motif", "État", "Nom", "Prénoms", "Email", "Téléphone",
               "Catégorie d'acteur", "Fonction", "Sexe", "Tranche d'âge",
               "Pays", "Lieu de résidence", "Message"]
    feuille.append(entetes)
    for cellule in feuille[1]:
        cellule.font = Font(bold=True)
    for m in messages:
        feuille.append([
            m.created_at.replace(tzinfo=None) if m.created_at else None,
            m.motif, m.statut, m.nom, m.prenoms, m.email, m.contact or "",
            m.categorie_acteur or "", m.fonction or "", m.sexe or "", m.tranche_age or "",
            m.pays or "", m.lieu_residence or "", (m.message or "").strip(),
        ])

    # Deuxième feuille : le comptage par motif, demandé avec l'extraction
    recap = classeur.create_sheet("Par motif")
    recap.append(["Motif", "Nombre"])
    for cellule in recap[1]:
        cellule.font = Font(bold=True)
    lignes = (await db.execute(
        select(ContactMessage.motif, func.count(ContactMessage.id)).where(*filtres)
        .group_by(ContactMessage.motif)
    )).all()
    for valeur, nombre in sorted(lignes, key=lambda l: -l[1]):
        recap.append([valeur or "Non renseigné", nombre])
    recap.append(["Total", len(messages)])
    recap[recap.max_row][0].font = Font(bold=True)
    recap[recap.max_row][1].font = Font(bold=True)

    for colonne, largeur in zip("ABCDEFGHIJKLMN", (20, 18, 12, 20, 24, 32, 18, 24, 22, 10, 14, 16, 22, 70)):
        feuille.column_dimensions[colonne].width = largeur
    for cellule in feuille["A"][1:]:
        cellule.number_format = "DD/MM/YYYY HH:MM"
    recap.column_dimensions["A"].width = 24
    recap.column_dimensions["B"].width = 12

    tampon = io.BytesIO()
    classeur.save(tampon)
    horodatage = datetime.now().strftime("%Y-%m-%d")
    return Response(
        content=tampon.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="messages-contact-{horodatage}.xlsx"'},
    )


class MessageGroupeContact(BaseModel):
    """Envoi groupé aux expéditeurs de messages de contact."""

    objet: str = PydanticField(min_length=1, max_length=200)
    message: str = PydanticField(min_length=1)
    lien: Optional[str] = PydanticField(default=None, max_length=500)
    # Messages visés un à un ; à défaut, les filtres de la liste
    contact_ids: List[int] = []
    statut: Optional[str] = None
    motif: Optional[str] = None
    search: Optional[str] = None


@contact_router.post("/message-groupe", status_code=status.HTTP_202_ACCEPTED)
async def envoyer_message_groupe_contacts(
    data: MessageGroupeContact,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
) -> Dict[str, object]:
    """
    Écrire d'un coup à plusieurs expéditeurs de messages de contact : soit à
    une sélection, soit à tous ceux que retiennent les filtres courants
    (motif, état, mots-clés). Un expéditeur n'est écrit qu'une fois, même
    s'il a envoyé plusieurs messages.
    """
    filtres = (
        [ContactMessage.id.in_(data.contact_ids)]
        if data.contact_ids
        else _filtres_contact(data.statut, data.motif, data.search)
    )
    if not data.contact_ids and not filtres:
        raise HTTPException(status_code=400, detail="Sélectionnez des messages ou un filtre.")

    messages = (await db.execute(select(ContactMessage).where(*filtres))).scalars().all()
    destinataires: Dict[str, str] = {}
    for m in messages:
        email = (m.email or "").strip().lower()
        if email and email not in destinataires:
            destinataires[email] = f"{m.prenoms} {m.nom}".strip()
    if not destinataires:
        raise HTTPException(status_code=404, detail="Aucun destinataire ne correspond à cette sélection.")

    auteur = current_user.full_name or current_user.username or current_user.email
    for email, nom in destinataires.items():
        background_tasks.add_task(
            send_message_groupe,
            destinataire=email,
            nom_destinataire=nom,
            objet=data.objet.strip(),
            message=data.message.strip(),
            lien=data.lien,
            auteur=auteur,
        )

    await journaliser(
        db, current_user, action="contact_message_groupe",
        cible_type="contact", cible_id="", cible_libelle=data.objet.strip(),
        details=f"{len(destinataires)} destinataire(s) sur {len(messages)} message(s)",
    )
    return {"destinataires": len(destinataires), "messages": len(messages)}


@contact_router.get("/emails-notification", response_model=ContactEmailsRead)
async def get_emails_notification(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Boîtes mails qui reçoivent les nouveaux messages de contact (staff only)."""
    return ContactEmailsRead(emails=await _emails_notification(db))


@contact_router.put("/emails-notification", response_model=ContactEmailsRead)
async def set_emails_notification(
    data: ContactEmailsUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Définir les boîtes mails destinataires des notifications (staff only)."""
    emails = [e.strip() for e in data.emails if e and e.strip()]
    for email in emails:
        if "@" not in email or email.startswith("@") or email.endswith("@"):
            raise HTTPException(status_code=422, detail=f"Adresse email invalide : {email}")

    result = await db.execute(select(SiteConfig).where(SiteConfig.key == CLE_EMAILS_NOTIF))
    row = result.scalars().first()
    valeur = ", ".join(emails)
    if row:
        row.value = valeur
    else:
        db.add(SiteConfig(key=CLE_EMAILS_NOTIF, value=valeur))
    await db.commit()
    return ContactEmailsRead(emails=emails or [settings.ADMIN_EMAIL])


@contact_router.get("/{contact_id}", response_model=ContactMessageDetail)
async def get_contact(
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    msg = await _get_message_ou_404(db, contact_id)
    detail = ContactMessageDetail.model_validate(msg)
    detail.reponses = [ContactReponseRead.model_validate(r) for r in await _reponses(db, contact_id)]
    return detail


@contact_router.get("/{contact_id}/reponses", response_model=List[ContactReponseRead])
async def list_reponses(
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    await _get_message_ou_404(db, contact_id)
    return await _reponses(db, contact_id)


@contact_router.post(
    "/{contact_id}/reponses",
    response_model=ContactReponseRead,
    status_code=status.HTTP_201_CREATED,
)
async def repondre_contact(
    contact_id: int,
    data: ContactReponseCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Répondre directement à un message depuis le backoffice (staff only).

    La réponse part par email à l'usager, avec en Reply-To l'adresse de
    l'administrateur pour poursuivre l'échange, et reste historisée ici.
    """
    msg = await _get_message_ou_404(db, contact_id)

    auteur_nom = current_user.full_name or current_user.username or current_user.email

    reponse = ContactReponse(
        contact_id=msg.id,
        message=data.message.strip(),
        auteur_id=current_user.id,
        auteur_nom=auteur_nom,
        auteur_email=current_user.email,
    )
    db.add(reponse)

    # Un message auquel on a répondu est considéré comme traité
    msg.statut = "traite"
    await db.commit()
    await db.refresh(reponse)

    await journaliser(
        db, current_user, action="contact_reponse",
        cible_type="contact", cible_id=str(msg.id),
        cible_libelle=f"{msg.prenoms} {msg.nom}", details=msg.motif,
    )

    background_tasks.add_task(
        send_contact_reponse,
        nom=msg.nom,
        prenoms=msg.prenoms,
        email=msg.email,
        motif=msg.motif,
        reponse=reponse.message,
        message_initial=msg.message,
        auteur=auteur_nom,
        reply_to=str(data.reply_to) if data.reply_to else current_user.email,
    )

    return reponse


@contact_router.patch("/{contact_id}", response_model=ContactMessageRead)
async def update_contact(
    contact_id: int,
    data: ContactMessageUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    msg = await _get_message_ou_404(db, contact_id)
    for key, value in data.model_dump(exclude_unset=True).items():
        setattr(msg, key, value)
    await db.commit()
    await db.refresh(msg)
    return msg


@contact_router.delete("/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contact(
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    msg = await _get_message_ou_404(db, contact_id)
    await db.delete(msg)
    await db.commit()
