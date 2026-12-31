# app/api/v1/endpoints/formations.py
"""
Formations/Training endpoints
"""
import io
import os
import shutil
import uuid
import slugify
from datetime import datetime, timezone
from fastapi import APIRouter, BackgroundTasks, HTTPException, status, UploadFile, Depends, File, Form, Query, Response
from sqlmodel import select, or_, func
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlalchemy import case
from sqlalchemy.orm import selectinload
from typing import Optional, List

from app.core.config import settings
from app.database.session import get_db
from app.models.formation import Formation, FormationRubrique, FormationInscription, Certificat, FormationModule, FormationLecon, FormationProgression, FormationAvis, FormationTentative, CatalogueFormation
from app.models.users import User
from app.schemas.formation import (
    FormationCreate, FormationRead, FormationUpdate, FormationReadWithRelations,
    FormationRubriqueCreate, FormationRubriqueRead, FormationRubriqueUpdate,
    FormationInscriptionCreate, FormationInscriptionRead, CertificatRead,
    PaiementInitierResponse, PaiementWebhookPayload,
    FormationModuleCreate, FormationModuleUpdate, FormationModuleRead,
    FormationLeconCreate, FormationLeconUpdate, FormationLeconRead,
    FormationAvisCreate, FormationAvisRead,
    CatalogueFormationRead,
)
from app.core.auth import get_current_user, get_current_staff_user, get_current_redacteur_or_staff, get_current_redacteur_crasc_or_staff, get_optional_current_user, get_current_superuser
from app.services.cinetpay import cinetpay_service
from app.services import formation_acces
from app.services.journal import journaliser
from app.services.email import (
    send_inscription_confirmation,
    send_paiement_confirme,
    send_certificat_emis,
    send_instructions_paiement_manuel,
    send_paiement_rejete,
)
from app.core.config import settings
from pydantic import BaseModel as PydanticBaseModel, Field as PydanticField


class SoumettreTransactionBody(PydanticBaseModel):
    transaction_id: str
    operateur: Optional[str] = None


class RejeterPaiementBody(PydanticBaseModel):
    raison: Optional[str] = None


class ReinitialiserPaiementsBody(PydanticBaseModel):
    """Vidage de la liste des paiements à traiter (super administrateur).

    portee = "en_attente" : inscriptions jamais payées (payment_status "pending")
    portee = "tout"       : y compris les paiements soumis non encore validés
    """

    portee: str = "en_attente"
    formation_id: Optional[int] = None


formations_router = APIRouter()


# ─────────────────────────────────────────────────────────────
# CATALOGUE  (doit être AVANT les routes /{formation_slug})
# ─────────────────────────────────────────────────────────────

STATIC_DIR = os.path.join(os.path.dirname(__file__), "../../../../static")


@formations_router.get("/catalogue", response_model=List[CatalogueFormationRead])
async def list_catalogues(
    active_only: bool = Query(True),
    db: AsyncSession = Depends(get_db),
):
    """Liste les catalogues de formation (publique)."""
    query = select(CatalogueFormation).order_by(CatalogueFormation.created_at.desc())
    if active_only:
        query = query.where(CatalogueFormation.is_active == True)
    result = await db.execute(query)
    return result.scalars().all()


@formations_router.post("/catalogue", response_model=CatalogueFormationRead, status_code=status.HTTP_201_CREATED)
async def upload_catalogue(
    titre: str = Form(...),
    description: Optional[str] = Form(None),
    fichier: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Uploader un nouveau catalogue de formation (PDF). Réservé au staff et rédacteurs CRASC."""
    if not fichier.content_type or "pdf" not in fichier.content_type:
        raise HTTPException(status_code=400, detail="Le fichier doit être un PDF.")
    ext = "pdf"
    filename = f"catalogues/{uuid.uuid4().hex}.{ext}"
    dest_dir = os.path.join(STATIC_DIR, "catalogues")
    os.makedirs(dest_dir, exist_ok=True)
    dest_path = os.path.join(STATIC_DIR, filename)
    with open(dest_path, "wb") as f:
        shutil.copyfileobj(fichier.file, f)
    catalogue = CatalogueFormation(titre=titre, description=description, fichier_path=filename)
    db.add(catalogue)
    await db.commit()
    await db.refresh(catalogue)
    return catalogue


@formations_router.delete("/catalogue/{catalogue_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_catalogue(
    catalogue_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Supprimer un catalogue."""
    cat = await db.get(CatalogueFormation, catalogue_id)
    if not cat:
        raise HTTPException(status_code=404, detail="Catalogue non trouvé.")
    # Supprimer le fichier physique
    file_path = os.path.join(STATIC_DIR, cat.fichier_path)
    if os.path.exists(file_path):
        os.remove(file_path)
    await db.delete(cat)
    await db.commit()
    return None


@formations_router.patch("/catalogue/{catalogue_id}", response_model=CatalogueFormationRead)
async def toggle_catalogue(
    catalogue_id: int,
    is_active: bool = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Activer/désactiver un catalogue."""
    cat = await db.get(CatalogueFormation, catalogue_id)
    if not cat:
        raise HTTPException(status_code=404, detail="Catalogue non trouvé.")
    cat.is_active = is_active
    await db.commit()
    await db.refresh(cat)
    return cat


# ─────────────────────────────────────────────────────────────
# RUBRIQUES  (doit être AVANT les routes /{formation_slug})
# ─────────────────────────────────────────────────────────────

@formations_router.get("/rubriques", response_model=List[FormationRubriqueRead])
async def list_rubriques(
    active_only: bool = Query(False),
    db: AsyncSession = Depends(get_db),
):
    """Liste toutes les rubriques (filtre optionnel actives seulement)"""
    query = select(FormationRubrique).order_by(FormationRubrique.name)
    if active_only:
        query = query.where(FormationRubrique.is_active == True)
    result = await db.execute(query)
    return result.scalars().all()


@formations_router.post("/rubriques", response_model=FormationRubriqueRead, status_code=status.HTTP_201_CREATED)
async def create_rubrique(
    rubrique: FormationRubriqueCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    db_r = FormationRubrique(**rubrique.model_dump())
    db.add(db_r)
    await db.commit()
    await db.refresh(db_r)
    return db_r


@formations_router.patch("/rubriques/{rubrique_id}", response_model=FormationRubriqueRead)
async def update_rubrique(
    rubrique_id: int,
    rubrique_update: FormationRubriqueUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    result = await db.execute(select(FormationRubrique).where(FormationRubrique.id == rubrique_id))
    rubrique = result.scalar_one_or_none()
    if not rubrique:
        raise HTTPException(status_code=404, detail="Rubrique non trouvée.")
    for key, value in rubrique_update.model_dump(exclude_unset=True).items():
        setattr(rubrique, key, value)
    await db.commit()
    await db.refresh(rubrique)
    return rubrique


@formations_router.delete("/rubriques/{rubrique_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rubrique(
    rubrique_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    result = await db.execute(select(FormationRubrique).where(FormationRubrique.id == rubrique_id))
    rubrique = result.scalar_one_or_none()
    if not rubrique:
        raise HTTPException(status_code=404, detail="Rubrique non trouvée.")
    await db.delete(rubrique)
    await db.commit()
    return None


# ─────────────────────────────────────────────────────────────
# VÉRIFICATION CERTIFICAT (doit être AVANT /{formation_slug})
# ─────────────────────────────────────────────────────────────

@formations_router.post("/lecons/{lecon_id}/vue")
async def marquer_lecon_vue(
    lecon_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Marque une leçon comme vue et vérifie si la formation est complétée à 100%"""
    # Vérifier que la leçon existe
    lecon_result = await db.execute(select(FormationLecon).where(FormationLecon.id == lecon_id))
    lecon = lecon_result.scalar_one_or_none()
    if not lecon:
        raise HTTPException(status_code=404, detail="Leçon introuvable.")

    # Récupérer le module puis la formation
    module_result = await db.execute(select(FormationModule).where(FormationModule.id == lecon.module_id))
    module = module_result.scalar_one()
    formation_id = module.formation_id

    # Trouver l'inscription de l'utilisateur
    inscription = await formation_acces.inscription_de(db, formation_id, current_user)
    if not inscription:
        raise HTTPException(status_code=403, detail="Vous n'êtes pas inscrit à cette formation.")
    if not formation_acces.a_acces(inscription):
        raise HTTPException(
            status_code=403,
            detail="Votre paiement n'est pas encore validé : le contenu sera accessible après sa vérification.",
        )

    # Enregistrer la vue si pas déjà faite
    existing = await db.execute(
        select(FormationProgression).where(
            FormationProgression.inscription_id == inscription.id,
            FormationProgression.lecon_id == lecon_id,
        )
    )
    if not existing.scalar_one_or_none():
        db.add(FormationProgression(inscription_id=inscription.id, lecon_id=lecon_id))
        await db.flush()

    total_vues, total_lecons = await formation_acces.progression(db, formation_id, inscription.id)
    progression = round((total_vues / total_lecons) * 100) if total_lecons > 0 else 0

    # Toutes les leçons vues → certificat, sauf si une évaluation finale reste à réussir
    formation = (await db.execute(select(Formation).where(Formation.id == formation_id))).scalar_one()
    certificat = await formation_acces.delivrer_certificat_si_eligible(db, formation, inscription)
    await db.commit()
    certificat_code = None
    if certificat:
        await db.refresh(certificat)
        certificat_code = certificat.code
        await send_certificat_emis(
            participant_name=inscription.participant_name,
            participant_email=inscription.participant_email,
            formation_title=formation.title,
            cert_code=certificat.code,
        )

    nb_questions = await formation_acces.nombre_questions(db, formation_id)
    return {
        "lecon_id": lecon_id,
        "progression": progression,
        "total_lecons": total_lecons,
        "lecons_vues": total_vues,
        "completed": inscription.is_completed,
        "certificat_code": certificat_code,
        # Leçons terminées mais évaluation finale encore à réussir
        "evaluation_a_passer": bool(
            nb_questions and total_vues >= total_lecons and not inscription.certificate_issued
        ),
    }


@formations_router.get("/{formation_slug}/ma-progression")
async def ma_progression(
    formation_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retourne la progression de l'utilisateur connecté pour une formation"""
    form_result = await db.execute(select(Formation).where(Formation.slug == formation_slug))
    formation = form_result.scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation introuvable.")

    inscription = await formation_acces.inscription_de(db, formation.id, current_user)
    nb_questions = await formation_acces.nombre_questions(db, formation.id)
    if not inscription:
        return {
            "progression": 0, "lecons_vues": [], "completed": False, "certificat_code": None,
            "inscrit": False, "acces": False, "payment_status": None,
            "evaluation": {"nb_questions": nb_questions, "reussie": False, "note_minimale": formation.note_minimale},
        }

    # Leçons vues
    vues_result = await db.execute(
        select(FormationProgression).where(FormationProgression.inscription_id == inscription.id)
    )
    vues = vues_result.scalars().all()
    lecons_vues_ids = [v.lecon_id for v in vues]

    # Total leçons
    all_lecons_result = await db.execute(
        select(FormationLecon)
        .join(FormationModule, FormationLecon.module_id == FormationModule.id)
        .where(FormationModule.formation_id == formation.id)
    )
    total_lecons = len(all_lecons_result.scalars().all())
    progression = round((len(lecons_vues_ids) / total_lecons) * 100) if total_lecons > 0 else 0

    # Code certificat si émis
    cert_code = None
    if inscription.certificate_issued:
        cert_result = await db.execute(
            select(Certificat).where(Certificat.inscription_id == inscription.id)
        )
        cert = cert_result.scalar_one_or_none()
        if cert:
            cert_code = cert.code

    return {
        "progression": progression,
        "lecons_vues": lecons_vues_ids,
        "total_lecons": total_lecons,
        "completed": inscription.is_completed,
        "certificat_code": cert_code,
        "inscrit": True,
        "inscription_id": inscription.id,
        # Contenu accessible : formation gratuite ou paiement validé
        "acces": formation_acces.a_acces(inscription),
        "payment_status": inscription.payment_status,
        "evaluation": {
            "nb_questions": nb_questions,
            "reussie": await formation_acces.evaluation_reussie(db, inscription.id),
            "note_minimale": formation.note_minimale,
        },
    }


@formations_router.post("/{formation_slug}/avis", response_model=FormationAvisRead, status_code=status.HTTP_201_CREATED)
async def soumettre_avis(
    formation_slug: str,
    avis_data: FormationAvisCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Soumettre un avis sur une formation (inscrits uniquement, un seul avis par inscription)"""
    form_result = await db.execute(select(Formation).where(Formation.slug == formation_slug))
    formation = form_result.scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation introuvable.")

    inscription = await formation_acces.inscription_de(db, formation.id, current_user)
    if not inscription:
        raise HTTPException(status_code=403, detail="Vous devez être inscrit pour laisser un avis.")

    # Vérifier qu'il n'a pas déjà laissé un avis
    existing = await db.execute(
        select(FormationAvis).where(FormationAvis.inscription_id == inscription.id)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Vous avez déjà laissé un avis pour cette formation.")

    participant_name = [current_user.first_name, current_user.last_name]
    participant_name = " ".join(p for p in participant_name if p) or current_user.username or current_user.email.split("@")[0]

    avis = FormationAvis(
        formation_id=formation.id,
        inscription_id=inscription.id,
        participant_name=participant_name,
        note=avis_data.note,
        commentaire=avis_data.commentaire,
    )
    db.add(avis)
    await db.commit()
    await db.refresh(avis)
    return avis


@formations_router.get("/{formation_slug}/mon-avis")
async def mon_avis(
    formation_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retourne l'avis de l'utilisateur connecté pour cette formation, ou null"""
    form_result = await db.execute(select(Formation).where(Formation.slug == formation_slug))
    formation = form_result.scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation introuvable.")

    inscription = await formation_acces.inscription_de(db, formation.id, current_user)
    if not inscription:
        return None

    avis_result = await db.execute(
        select(FormationAvis).where(FormationAvis.inscription_id == inscription.id)
    )
    avis = avis_result.scalar_one_or_none()
    if not avis:
        return None
    return {"id": avis.id, "note": avis.note, "commentaire": avis.commentaire}


@formations_router.get("/{formation_slug}/avis", response_model=List[FormationAvisRead])
async def liste_avis(
    formation_slug: str,
    db: AsyncSession = Depends(get_db),
):
    """Liste les avis d'une formation (public)"""
    form_result = await db.execute(select(Formation).where(Formation.slug == formation_slug))
    formation = form_result.scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation introuvable.")

    result = await db.execute(
        select(FormationAvis)
        .where(FormationAvis.formation_id == formation.id)
        .order_by(FormationAvis.created_at.desc())
    )
    return result.scalars().all()


@formations_router.get("/mes-certificats", response_model=List[CertificatRead])
async def mes_certificats(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retourne les certificats de l'utilisateur connecté (par email)"""
    result = await db.execute(
        select(Certificat)
        .where(func.lower(func.btrim(Certificat.participant_email)) == (current_user.email or "").strip().lower())
        .order_by(Certificat.issued_at.desc())
    )
    return result.scalars().all()


@formations_router.get("/certificats/verifier/{code}", response_model=CertificatRead)
async def verifier_certificat(code: str, db: AsyncSession = Depends(get_db)):
    """Vérifier l'authenticité d'un certificat via son code unique (public)"""
    result = await db.execute(select(Certificat).where(Certificat.code == code.upper()))
    certificat = result.scalar_one_or_none()
    if not certificat:
        raise HTTPException(status_code=404, detail="Certificat introuvable ou invalide.")
    return certificat


# ─────────────────────────────────────────────────────────────
# ÉMETTRE CERTIFICAT (doit être AVANT /{formation_slug})
# ─────────────────────────────────────────────────────────────

@formations_router.post("/inscriptions/{inscription_id}/certifier", response_model=CertificatRead, status_code=status.HTTP_201_CREATED)
async def emettre_certificat(
    inscription_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Émettre un certificat numérique pour une inscription (staff only)"""
    result = await db.execute(
        select(FormationInscription).where(FormationInscription.id == inscription_id)
    )
    inscription = result.scalar_one_or_none()
    if not inscription:
        raise HTTPException(status_code=404, detail="Inscription non trouvée.")
    if inscription.certificate_issued:
        cert_result = await db.execute(
            select(Certificat).where(Certificat.inscription_id == inscription_id)
        )
        return cert_result.scalar_one()

    form_result = await db.execute(select(Formation).where(Formation.id == inscription.formation_id))
    formation = form_result.scalar_one()

    if not inscription.is_completed:
        inscription.is_completed = True
        inscription.completed_at = datetime.utcnow()

    certificat = Certificat(
        inscription_id=inscription.id,
        formation_title=formation.title,
        participant_name=inscription.participant_name,
        participant_email=inscription.participant_email,
    )
    db.add(certificat)
    inscription.certificate_issued = True
    await db.commit()
    await db.refresh(certificat)

    # Email avec le code du certificat
    await send_certificat_emis(
        participant_name=inscription.participant_name,
        participant_email=inscription.participant_email,
        formation_title=formation.title,
        cert_code=certificat.code,
    )

    return certificat


MODES_FORMATION = {"en_ligne", "presentiel", "hybride"}
DOCUMENTS_DELIVRES = {"attestation", "certificat", "diplome", "neant"}
MAX_EPINGLEES = 3


def _verifier_fiche(mode: Optional[str], document_delivre: Optional[str]) -> None:
    if mode and mode not in MODES_FORMATION:
        raise HTTPException(status_code=422, detail="Mode invalide : en_ligne, presentiel ou hybride.")
    if document_delivre and document_delivre not in DOCUMENTS_DELIVRES:
        raise HTTPException(status_code=422, detail="Document délivré invalide : attestation, certificat, diplome ou neant.")


async def _limiter_epinglees(db: AsyncSession, formation: Formation) -> None:
    """Au plus MAX_EPINGLEES formations épinglées : la plus ancienne épinglée cède sa place."""
    requete = select(Formation).where(Formation.is_pinned == True)  # noqa: E712
    if formation.id:
        requete = requete.where(Formation.id != formation.id)
    autres = (await db.execute(requete.order_by(Formation.updated_at.desc()))).scalars().all()
    for ancienne in autres[MAX_EPINGLEES - 1:]:
        ancienne.is_pinned = False


def _places(valeur: Optional[str], libelle: str) -> Optional[int]:
    """Quota de places saisi dans le formulaire ; vide = pas de limite."""
    if valeur is None or not str(valeur).strip():
        return None
    try:
        nombre = int(str(valeur).strip())
    except ValueError:
        nombre = -1
    if nombre < 0:
        raise HTTPException(status_code=422, detail=f"{libelle} doit être un nombre entier de places.")
    return nombre


def _duree_heures(valeur: Optional[str]) -> Optional[float]:
    """Durée saisie dans le formulaire (« 12 », « 2,5 ») ; vide = non précisée."""
    if valeur is None or not valeur.strip():
        return None
    try:
        duree = float(valeur.strip().replace(",", "."))
    except ValueError:
        duree = -1
    if duree < 0:
        raise HTTPException(status_code=422, detail="La durée doit être un nombre d'heures (ex. 12 ou 2,5).")
    return duree


@formations_router.post("", response_model=FormationRead, status_code=status.HTTP_201_CREATED)
async def create_formation(
    title: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    trainer: Optional[str] = Form(None),
    location: Optional[str] = Form(None),
    start_date: Optional[str] = Form(None),  # Format: YYYY-MM-DD HH:MM
    end_date: Optional[str] = Form(None),
    registration_deadline: Optional[str] = Form(None),
    max_participants: Optional[int] = Form(None),
    max_presentiel: Optional[str] = Form(None, description="Places en présentiel ; vide = pas de limite"),
    max_en_ligne: Optional[str] = Form(None, description="Places en ligne ; vide = pas de limite"),
    registration_link: Optional[str] = Form(None),
    materials_link: Optional[str] = Form(None),
    is_published: bool = Form(False),
    type: str = Form("gratuite"),
    price: Optional[float] = Form(None),
    rubrique_id: str = Form(""),
    crasc_id: str = Form(""),
    osc_id: str = Form(""),
    categorie: Optional[str] = Form(None),
    lien_visio: Optional[str] = Form(None),
    mode: Optional[str] = Form(None),
    duree_heures: Optional[str] = Form(None, description="Heures ; vide = non précisée, virgule acceptée"),
    document_delivre: Optional[str] = Form(None),
    competences_requises: Optional[str] = Form(None),
    chronogramme: Optional[str] = Form(None),
    is_pinned: bool = Form(False),
    tous_crasc: bool = Form(False),
    thumbnail: Optional[UploadFile] = File(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_or_staff),
) -> Formation:
    """
    Create a new formation/training

    - **title**: Title of the formation (required)
    - **description**: Detailed description
    - **trainer**: Trainer name
    - **location**: Training location
    - **start_date**: Start date (YYYY-MM-DD HH:MM)
    - **end_date**: End date
    - **registration_deadline**: Registration deadline
    - **max_participants**: Maximum number of participants
    - **thumbnail**: Image file
    - **crasc_id**: Associated CRASC
    - **osc_id**: Associated OSC
    """
    # Validate title
    if not title or not title.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "type": "validation_error",
                "errors": [{
                    "field": "title",
                    "message": "Le titre est requis et ne peut pas être vide."
                }]
            }
        )
    
    _verifier_fiche(mode, document_delivre)
    if not (current_user.is_staff or current_user.is_superuser):
        is_pinned = False  # l'épinglage reste au staff

    # Parse IDs
    crasc_id_int = int(crasc_id) if crasc_id and crasc_id != "" else None
    osc_id_int = int(osc_id) if osc_id and osc_id != "" else None
    rubrique_id_int = int(rubrique_id) if rubrique_id and rubrique_id != "" else None

    # Rédacteur CRASC : forcer son propre CRASC
    if current_user.is_redacteur and not current_user.is_staff and not current_user.is_superuser:
        crasc_id_int = current_user.crasc_id
        tous_crasc = False
    if tous_crasc:
        crasc_id_int = None  # commune à tous les CRASC

    # Parse dates
    start_date_parsed = datetime.fromisoformat(start_date) if start_date else None
    end_date_parsed = datetime.fromisoformat(end_date) if end_date else None
    registration_deadline_parsed = datetime.fromisoformat(registration_deadline) if registration_deadline else None

    # Handle image upload
    saved_path = "default.png"
    if thumbnail and thumbnail.filename:
        file_extension = thumbnail.filename.split(".")[-1].lower()
        allowed_extensions = ["jpg", "jpeg", "png", "webp"]
        if file_extension not in allowed_extensions:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "type": "validation_error",
                    "errors": [{
                        "field": "thumbnail",
                        "message": f"Format d'image invalide. Formats acceptés: {', '.join(allowed_extensions)}."
                    }]
                }
            )
        filename = f"{uuid.uuid4()}.{file_extension}"
        file_path = os.path.join(settings.UPLOAD_DIR, filename)
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(thumbnail.file, buffer)
        saved_path = filename

    # Check for duplicate title
    result = await db.execute(select(Formation).where(Formation.title == title.strip()))
    existing_formation = result.scalars().first()
    if existing_formation:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "type": "duplicate_error",
                "errors": [{
                    "field": "title",
                    "message": f"Une formation avec le titre '{title.strip()}' existe déjà."
                }]
            }
        )

    # Staff et superadmin publient directement ; un rédacteur CRASC passe par la validation
    statut_pub = "publie" if (current_user.is_staff or current_user.is_superuser) else "en_attente"

    # Synchroniser categorie avec le nom de la rubrique si rubrique_id fourni
    if rubrique_id_int:
        rubrique_result = await db.execute(select(FormationRubrique).where(FormationRubrique.id == rubrique_id_int))
        rubrique_obj = rubrique_result.scalar_one_or_none()
        if rubrique_obj:
            categorie = rubrique_obj.name

    duree = _duree_heures(duree_heures)
    try:
        formation = Formation(
            title=title.strip(),
            description=description,
            trainer=trainer,
            location=location,
            start_date=start_date_parsed,
            end_date=end_date_parsed,
            registration_deadline=registration_deadline_parsed,
            max_participants=max_participants,
            max_presentiel=_places(max_presentiel, "Le nombre de places en présentiel"),
            max_en_ligne=_places(max_en_ligne, "Le nombre de places en ligne"),
            registration_link=registration_link,
            materials_link=materials_link,
            is_published=is_published,
            type=type,
            price=price,
            rubrique_id=rubrique_id_int,
            crasc_id=crasc_id_int,
            osc_id=osc_id_int,
            categorie=categorie,
            lien_visio=lien_visio or None,
            mode=mode or None,
            duree_heures=duree,
            document_delivre=document_delivre or None,
            competences_requises=competences_requises or None,
            chronogramme=chronogramme or None,
            is_pinned=is_pinned,
            tous_crasc=tous_crasc,
            thumbnail_path=saved_path,
            statut_publication=statut_pub,
        )
        if is_pinned:
            await _limiter_epinglees(db, formation)
        db.add(formation)
        await db.commit()
        await db.refresh(formation)
        return formation
    except Exception as e:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "type": "database_error",
                "errors": [{
                    "field": "database",
                    "message": f"Erreur lors de la création: {str(e)}"
                }]
            }
        )


@formations_router.get("", response_model=List[FormationReadWithRelations], status_code=status.HTTP_200_OK)
async def get_formations(
    skip: int = Query(0, ge=0, description="Nombre d'enregistrements à ignorer"),
    limit: int = Query(20, ge=1, le=100, description="Nombre d'enregistrements à retourner"),
    published_only: bool = Query(False, description="Afficher uniquement les formations publiées"),
    upcoming_only: bool = Query(False, description="Afficher uniquement les formations à venir"),
    search: Optional[str] = Query(None, description="Rechercher dans titre/description"),
    crasc_id: Optional[int] = Query(None, description="Filtrer par CRASC"),
    osc_id: Optional[int] = Query(None, description="Filtrer par OSC"),
    rubrique_id: Optional[int] = Query(None, description="Filtrer par rubrique"),
    mode: Optional[str] = Query(None, description="en_ligne | presentiel | hybride"),
    statut: Optional[str] = Query(
        None, description="a_venir | en_cours | terminees (terminée = cochée terminée ou date de fin passée)"
    ),
    db: AsyncSession = Depends(get_db)
):
    """
    Get all formations with filtering and pagination

    - **skip**: Number of records to skip
    - **limit**: Maximum number of records (max 100)
    - **published_only**: Show only published formations
    - **upcoming_only**: Show only upcoming formations
    - **search**: Search in title and description
    - **crasc_id**: Filter by CRASC
    - **osc_id**: Filter by OSC
    """
    query = select(Formation).options(
        selectinload(Formation.crasc),
        selectinload(Formation.osc),
        selectinload(Formation.rubrique),
    ).where(Formation.statut_publication == "publie")

    # Apply filters
    if published_only:
        query = query.where(Formation.is_published == True)

    if upcoming_only:
        query = query.where(Formation.start_date >= datetime.now())
        query = query.where(Formation.is_completed == False)

    if search:
        search_term = f"%{search}%"
        query = query.where(
            or_(
                Formation.title.ilike(search_term),
                Formation.description.ilike(search_term)
            )
        )

    if crasc_id:
        # Les formations communes à tous les CRASC apparaissent dans chaque CRASC
        query = query.where(or_(Formation.crasc_id == crasc_id, Formation.tous_crasc == True))  # noqa: E712

    if osc_id:
        query = query.where(Formation.osc_id == osc_id)

    if rubrique_id:
        query = query.where(Formation.rubrique_id == rubrique_id)

    if mode:
        query = query.where(Formation.mode == mode)

    # Une formation est terminée si elle est cochée « terminée » OU si sa date de
    # fin (à défaut, de début) est passée : le simple drapeau manuel laissait des
    # formations finies marquées « en cours » et invisibles dans « Terminé ».
    maintenant = datetime.now()
    fin = func.coalesce(Formation.end_date, Formation.start_date)
    terminee = or_(Formation.is_completed == True, fin < maintenant)  # noqa: E712
    if statut == "terminees":
        query = query.where(terminee)
    elif statut == "a_venir":
        query = query.where(~terminee, Formation.start_date > maintenant)
    elif statut == "en_cours":
        query = query.where(~terminee, or_(Formation.start_date == None, Formation.start_date <= maintenant))  # noqa: E711

    # Ordre : épinglées d'abord, puis par date d'expiration (date limite
    # d'inscription, à défaut date de début) de la plus proche à la plus
    # lointaine ; les terminées ensuite, des plus récentes aux plus anciennes.
    expiration = func.coalesce(Formation.registration_deadline, Formation.start_date)
    query = query.offset(skip).limit(limit).order_by(
        Formation.is_pinned.desc(),
        case((terminee, 1), else_=0),
        case((terminee, None), else_=expiration).asc().nulls_last(),
        fin.desc().nulls_last(),
    )

    result = await db.execute(query)
    # Liste publique : le lien de la séance en ligne reste sur la fiche, pour les inscrits
    return [
        FormationReadWithRelations.model_validate(f).model_copy(update={"lien_visio": None})
        for f in result.scalars().all()
    ]


@formations_router.get("/upcoming", response_model=List[FormationRead], status_code=status.HTTP_200_OK)
async def get_upcoming_formations(
    limit: int = Query(5, ge=1, le=20, description="Nombre de formations à retourner"),
    db: AsyncSession = Depends(get_db)
):
    """
    Get upcoming published formations

    Returns the next upcoming published formations
    """
    query = (
        select(Formation)
        .where(Formation.is_published == True)
        .where(Formation.is_completed == False)
        .where(Formation.start_date >= datetime.now())
        .where(Formation.statut_publication == "publie")
        .order_by(Formation.start_date.asc())
        .limit(limit)
    )

    result = await db.execute(query)
    formations = result.scalars().all()
    return formations


@formations_router.get("/{formation_slug}", response_model=FormationReadWithRelations, status_code=status.HTTP_200_OK)
async def get_formation(
    formation_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Get a single formation by slug with related CRASC and OSC
    """
    query = select(Formation).where(Formation.slug == formation_slug).options(
        selectinload(Formation.crasc),
        selectinload(Formation.osc),
        selectinload(Formation.rubrique),
    )

    result = await db.execute(query)
    formation = result.scalars().first()

    if not formation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Formation non trouvée."
        )
    can_view_pending = bool(
        current_user
        and (
            current_user.is_staff
            or current_user.is_superuser
            or (current_user.is_redacteur and current_user.crasc_id == formation.crasc_id)
        )
    )
    if formation.statut_publication != "publie" and not can_view_pending:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Formation non trouvée.")

    # Le lien de la séance en ligne n'est donné qu'aux inscrits (paiement validé) et au staff
    reponse = FormationReadWithRelations.model_validate(formation)
    if reponse.lien_visio and not can_view_pending:
        if not formation_acces.a_acces(await formation_acces.inscription_de(db, formation.id, current_user)):
            reponse.lien_visio = None
    return reponse


async def get_formation_update_form(
    title: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    trainer: Optional[str] = Form(None),
    location: Optional[str] = Form(None),
    start_date: Optional[str] = Form(None),
    end_date: Optional[str] = Form(None),
    registration_deadline: Optional[str] = Form(None),
    max_participants: Optional[int] = Form(None),
    max_presentiel: Optional[str] = Form(None),
    max_en_ligne: Optional[str] = Form(None),
    current_participants: Optional[int] = Form(None),
    registration_link: Optional[str] = Form(None),
    materials_link: Optional[str] = Form(None),
    is_published: Optional[bool] = Form(None),
    is_full: Optional[bool] = Form(None),
    is_completed: Optional[bool] = Form(None),
    type: Optional[str] = Form(None),
    price: Optional[float] = Form(None),
    rubrique_id: str = Form(""),
    crasc_id: str = Form(""),
    osc_id: str = Form(""),
    categorie: Optional[str] = Form(None),
    lien_visio: Optional[str] = Form(None),
    mode: Optional[str] = Form(None),
    duree_heures: Optional[str] = Form(None),
    document_delivre: Optional[str] = Form(None),
    competences_requises: Optional[str] = Form(None),
    chronogramme: Optional[str] = Form(None),
    is_pinned: Optional[bool] = Form(None),
    tous_crasc: Optional[bool] = Form(None),
) -> FormationUpdate:
    """Parse form data into FormationUpdate"""
    # Only include fields that are actually provided
    update_dict = {}
    
    if title is not None:
        update_dict["title"] = title
    
    if description is not None:
        update_dict["description"] = description
    
    if trainer is not None:
        update_dict["trainer"] = trainer
    
    if location is not None:
        update_dict["location"] = location
    
    # Parse dates only if provided
    if start_date:
        update_dict["start_date"] = datetime.fromisoformat(start_date)
    
    if end_date:
        update_dict["end_date"] = datetime.fromisoformat(end_date)
    
    if registration_deadline:
        update_dict["registration_deadline"] = datetime.fromisoformat(registration_deadline)
    
    if max_participants is not None:
        update_dict["max_participants"] = max_participants
    if max_presentiel is not None:
        update_dict["max_presentiel"] = _places(max_presentiel, "Le nombre de places en présentiel")
    if max_en_ligne is not None:
        update_dict["max_en_ligne"] = _places(max_en_ligne, "Le nombre de places en ligne")
    
    if current_participants is not None:
        update_dict["current_participants"] = current_participants
    
    if registration_link is not None:
        update_dict["registration_link"] = registration_link if registration_link != "" else None

    if materials_link is not None:
        update_dict["materials_link"] = materials_link if materials_link != "" else None
    
    if is_published is not None:
        update_dict["is_published"] = is_published
    
    if is_full is not None:
        update_dict["is_full"] = is_full
    
    if is_completed is not None:
        update_dict["is_completed"] = is_completed
    
    if type is not None:
        update_dict["type"] = type

    if price is not None:
        update_dict["price"] = price

    # Parse IDs - only include if provided
    if rubrique_id and rubrique_id != "":
        update_dict["rubrique_id"] = int(rubrique_id)

    if crasc_id and crasc_id != "":
        update_dict["crasc_id"] = int(crasc_id)

    if osc_id and osc_id != "":
        update_dict["osc_id"] = int(osc_id)

    if categorie is not None:
        update_dict["categorie"] = categorie if categorie != "" else None

    # Fiche de la formation : une chaîne vide efface le champ
    _verifier_fiche(mode, document_delivre)
    for cle, valeur in (
        ("lien_visio", lien_visio),
        ("mode", mode),
        ("document_delivre", document_delivre),
        ("competences_requises", competences_requises),
        ("chronogramme", chronogramme),
    ):
        if valeur is not None:
            update_dict[cle] = valeur if valeur != "" else None
    if duree_heures is not None:
        update_dict["duree_heures"] = _duree_heures(duree_heures)
    if is_pinned is not None:
        update_dict["is_pinned"] = is_pinned
    if tous_crasc is not None:
        update_dict["tous_crasc"] = tous_crasc
        if tous_crasc:
            update_dict["crasc_id"] = None  # commune à tous les CRASC

    return FormationUpdate(**update_dict)


@formations_router.delete("/inscriptions/{inscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def supprimer_inscription(
    inscription_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Supprimer (désinscrire) un participant d'une formation.

    Une inscription liée à un paiement n'est supprimable que par le super
    administrateur : c'est une pièce comptable, pas une simple désinscription.
    """
    result = await db.execute(
        select(FormationInscription).where(FormationInscription.id == inscription_id)
    )
    inscription = result.scalar_one_or_none()
    if not inscription:
        raise HTTPException(status_code=404, detail="Inscription non trouvée.")

    if inscription.payment_status != "gratuite" and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Seul le super administrateur peut supprimer une inscription payante.",
        )

    participant = inscription.participant_name
    inscription_id_str = str(inscription.id)
    statut = inscription.payment_status
    await _supprimer_inscription(db, inscription)
    await db.commit()
    await journaliser(
        db, current_user, action="inscription_supprimee",
        cible_type="inscription", cible_id=inscription_id_str,
        cible_libelle=participant, details=f"Statut du paiement : {statut}",
    )


@formations_router.patch("/inscriptions/{inscription_id}/completer", response_model=FormationInscriptionRead)
async def marquer_inscription_completee(
    inscription_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Marquer une inscription comme complétée (staff only)"""
    result = await db.execute(
        select(FormationInscription).where(FormationInscription.id == inscription_id)
    )
    inscription = result.scalar_one_or_none()
    if not inscription:
        raise HTTPException(status_code=404, detail="Inscription non trouvée.")
    inscription.is_completed = True
    inscription.completed_at = datetime.utcnow()
    await db.commit()
    await db.refresh(inscription)
    return inscription


# ─────────────────────────────────────────────────────────────
# PAIEMENT MANUEL — inscriptions
# ─────────────────────────────────────────────────────────────

@formations_router.get("/inscriptions/en-attente", response_model=List[FormationInscriptionRead])
async def inscriptions_en_attente(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Liste toutes les inscriptions en attente de validation paiement (admin)."""
    result = await db.execute(
        select(FormationInscription, Formation.title)
        .join(Formation, Formation.id == FormationInscription.formation_id)
        .where(FormationInscription.payment_status.in_(["pending", "soumis"]))
        .order_by(FormationInscription.created_at.asc())
    )
    # Titre de la formation : indispensable dès qu'il y a plusieurs formations payantes
    return [
        FormationInscriptionRead.model_validate(inscription).model_copy(update={"formation_title": titre})
        for inscription, titre in result.all()
    ]


@formations_router.post("/inscriptions/{inscription_id}/soumettre-paiement", response_model=FormationInscriptionRead)
async def soumettre_paiement_inscription(
    inscription_id: int,
    data: SoumettreTransactionBody,
    db: AsyncSession = Depends(get_db),
):
    """Soumettre un code de transaction Wave/OM pour une inscription (pas d'auth requise)."""
    result = await db.execute(
        select(FormationInscription).where(FormationInscription.id == inscription_id)
    )
    inscription = result.scalar_one_or_none()
    if not inscription:
        raise HTTPException(status_code=404, detail="Inscription non trouvée.")
    # « failed » : paiement rejeté par l'équipe, le participant peut soumettre un nouveau code.
    if inscription.payment_status not in ("pending", "failed"):
        raise HTTPException(
            status_code=400,
            detail=f"Ce paiement ne peut pas être soumis (statut actuel : {inscription.payment_status})."
        )
    dup = await db.execute(
        select(FormationInscription).where(
            FormationInscription.payment_transaction_id == data.transaction_id
        )
    )
    if dup.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Ce code de transaction est déjà utilisé.")

    inscription.payment_status = "soumis"
    inscription.payment_transaction_id = data.transaction_id
    inscription.payment_operator = data.operateur
    await db.commit()
    await db.refresh(inscription)
    return inscription


@formations_router.patch("/inscriptions/{inscription_id}/valider-paiement", response_model=FormationInscriptionRead)
async def valider_paiement_inscription(
    inscription_id: int,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Valider le paiement d'une inscription (admin)."""
    result = await db.execute(
        select(FormationInscription).where(FormationInscription.id == inscription_id)
    )
    inscription = result.scalar_one_or_none()
    if not inscription:
        raise HTTPException(status_code=404, detail="Inscription non trouvée.")

    inscription.payment_status = "confirmed"
    inscription.payment_date = datetime.utcnow()

    form_result = await db.execute(
        select(Formation).where(Formation.id == inscription.formation_id)
    )
    formation = form_result.scalar_one_or_none()
    if formation:
        formation.current_participants += 1
        if formation.max_participants and formation.current_participants >= formation.max_participants:
            formation.is_full = True

    await db.commit()
    await db.refresh(inscription)

    await journaliser(
        db, current_user, action="paiement_valide",
        cible_type="inscription", cible_id=str(inscription.id),
        cible_libelle=f"{inscription.participant_name} — {formation.title if formation else ''}".strip(" —"),
        details=f"{inscription.payment_amount or 0:.0f} FCFA · {inscription.payment_transaction_id or 'sans référence'}",
    )

    if formation:
        payment_date_str = inscription.payment_date.strftime("%d/%m/%Y à %H:%M") if inscription.payment_date else None
        background_tasks.add_task(
            send_paiement_confirme,
            participant_name=inscription.participant_name,
            participant_email=inscription.participant_email,
            formation_title=formation.title,
            formation_slug=formation.slug,
            amount=float(inscription.payment_amount or 0),
            transaction_id=inscription.payment_transaction_id,
            payment_date=payment_date_str,
        )

    return inscription


@formations_router.patch("/inscriptions/{inscription_id}/rejeter-paiement", response_model=FormationInscriptionRead)
async def rejeter_paiement_inscription(
    inscription_id: int,
    data: RejeterPaiementBody,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Rejeter le paiement d'une inscription (admin)."""
    result = await db.execute(
        select(FormationInscription).where(FormationInscription.id == inscription_id)
    )
    inscription = result.scalar_one_or_none()
    if not inscription:
        raise HTTPException(status_code=404, detail="Inscription non trouvée.")

    inscription.payment_status = "failed"
    await db.commit()
    await db.refresh(inscription)

    await journaliser(
        db, current_user, action="paiement_rejete",
        cible_type="inscription", cible_id=str(inscription.id),
        cible_libelle=inscription.participant_name,
        details=(data.raison or "").strip() or None,
    )

    form_result = await db.execute(
        select(Formation).where(Formation.id == inscription.formation_id)
    )
    formation = form_result.scalar_one_or_none()
    if formation:
        background_tasks.add_task(
            send_paiement_rejete,
            participant_name=inscription.participant_name,
            participant_email=inscription.participant_email,
            formation_title=formation.title,
            formation_slug=formation.slug,
            raison=data.raison,
        )

    return inscription


async def _supprimer_inscription(db: AsyncSession, inscription: FormationInscription) -> None:
    """Supprime une inscription et tout ce qui en dépend.

    Les places occupées sont rendues à la formation lorsque le paiement avait
    été confirmé, sinon le compteur de participants resterait faussé.
    """
    for modele in (Certificat, FormationAvis, FormationProgression, FormationTentative):
        lignes = await db.execute(
            select(modele).where(modele.inscription_id == inscription.id)
        )
        for ligne in lignes.scalars().all():
            await db.delete(ligne)

    if inscription.payment_status in ("confirmed", "gratuite"):
        form_result = await db.execute(
            select(Formation).where(Formation.id == inscription.formation_id)
        )
        formation = form_result.scalar_one_or_none()
        if formation:
            formation.current_participants = max(0, (formation.current_participants or 0) - 1)
            if formation.max_participants and formation.current_participants < formation.max_participants:
                formation.is_full = False

    await db.delete(inscription)


@formations_router.post("/inscriptions/reinitialiser", status_code=status.HTTP_200_OK)
async def reinitialiser_paiements(
    data: ReinitialiserPaiementsBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Vider la liste des paiements à traiter (super administrateur uniquement).

    Les paiements confirmés ne sont jamais touchés : la réinitialisation ne
    porte que sur la liste affichée dans le backoffice.
    """
    if data.portee not in ("en_attente", "tout"):
        raise HTTPException(
            status_code=400,
            detail="Portée invalide. Utilisez 'en_attente' ou 'tout'.",
        )

    statuts = ["pending"] if data.portee == "en_attente" else ["pending", "soumis"]
    query = select(FormationInscription).where(
        FormationInscription.payment_status.in_(statuts)
    )
    if data.formation_id:
        query = query.where(FormationInscription.formation_id == data.formation_id)

    result = await db.execute(query)
    inscriptions = result.scalars().all()
    for inscription in inscriptions:
        await _supprimer_inscription(db, inscription)
    await db.commit()

    await journaliser(
        db, current_user, action="paiements_reinitialises",
        cible_type="paiement",
        details=f"{len(inscriptions)} inscription(s) supprimée(s) · portée « {data.portee} »",
    )

    return {"supprimees": len(inscriptions), "portee": data.portee}


@formations_router.patch("/{formation_slug}", response_model=FormationReadWithRelations, status_code=status.HTTP_200_OK)
async def update_formation(
    formation_slug: str,
    formation_update: FormationUpdate = Depends(get_formation_update_form),
    thumbnail: Optional[UploadFile] = File(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
):
    """
    Update a formation

    All fields are optional
    """
    # Fetch existing formation
    result = await db.execute(
        select(Formation).where(Formation.slug == formation_slug).options(
            selectinload(Formation.crasc),
            selectinload(Formation.osc),
            selectinload(Formation.rubrique),
        )
    )
    formation = result.scalars().first()

    if not formation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Formation non trouvée."
        )
    is_redacteur_only = current_user.is_redacteur and not current_user.is_staff and not current_user.is_superuser
    if is_redacteur_only and formation.crasc_id != current_user.crasc_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Vous ne pouvez modifier que les formations de votre CRASC.",
        )

    # Handle thumbnail upload
    if thumbnail and thumbnail.filename:
        file_extension = thumbnail.filename.split(".")[-1].lower()
        allowed_extensions = ["jpg", "jpeg", "png", "webp"]
        if file_extension not in allowed_extensions:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Format d'image invalide. Formats acceptés: {', '.join(allowed_extensions)}"
            )
        filename = f"{uuid.uuid4()}.{file_extension}"
        file_path = os.path.join(settings.UPLOAD_DIR, filename)
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(thumbnail.file, buffer)
        formation.thumbnail_path = filename

    # Update other fields
    update_data = formation_update.model_dump(exclude_unset=True)
    if is_redacteur_only:
        update_data.pop("is_pinned", None)  # l'épinglage reste au staff
        update_data.pop("tous_crasc", None)  # une formation commune se décide au niveau du staff
        if "crasc_id" in update_data and update_data["crasc_id"] is None:
            update_data.pop("crasc_id")
    for key, value in update_data.items():
        setattr(formation, key, value)
    if update_data.get("is_pinned"):
        await _limiter_epinglees(db, formation)
    if is_redacteur_only:
        formation.statut_publication = "en_attente"
        formation.is_published = False

    # Synchroniser categorie avec le nom de la rubrique si rubrique_id mis à jour
    if "rubrique_id" in update_data and update_data["rubrique_id"]:
        rubrique_result = await db.execute(select(FormationRubrique).where(FormationRubrique.id == update_data["rubrique_id"]))
        rubrique_obj = rubrique_result.scalar_one_or_none()
        if rubrique_obj:
            formation.categorie = rubrique_obj.name

    # Update slug if title changed
    if "title" in update_data:
        formation.slug = slugify.slugify(formation.title)

    # Auto-set is_full if max capacity reached
    if formation.max_participants and formation.current_participants >= formation.max_participants:
        formation.is_full = True
    else:
        formation.is_full = False

    # Update timestamp
    formation.updated_at = datetime.now()

    try:
        await db.commit()
        await db.refresh(formation)
        return formation
    except Exception as e:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "type": "database_error",
                "errors": [{
                    "field": "database",
                    "message": f"Erreur lors de la mise à jour: {str(e)}"
                }]
            }
        )


@formations_router.delete("/{formation_slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_formation(
    formation_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Delete a formation by slug (staff only)."""
    result = await db.execute(select(Formation).where(Formation.slug == formation_slug))
    formation = result.scalar_one_or_none()

    if not formation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Formation '{formation_slug}' non trouvée."
        )

    await db.delete(formation)
    await db.commit()
    return None


@formations_router.get("/admin/en-attente", response_model=List[FormationRead])
async def list_formations_en_attente(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Liste toutes les formations en attente de validation (staff only)."""
    query = select(Formation).where(Formation.statut_publication == "en_attente").order_by(Formation.created_at.asc())
    if not current_user.is_superuser:
        query = query.where(Formation.crasc_id == current_user.crasc_id)
    result = await db.execute(query)
    return result.scalars().all()


@formations_router.patch("/{formation_slug}/valider", response_model=FormationRead)
async def valider_formation(
    formation_slug: str,
    action: str = Query(..., description="publie ou rejete"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Approuver ou rejeter une formation (staff only)."""
    if action not in ("publie", "rejete"):
        raise HTTPException(status_code=400, detail="Action invalide.")
    result = await db.execute(select(Formation).where(Formation.slug == formation_slug))
    formation = result.scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation non trouvée.")
    formation.statut_publication = action
    formation.is_published = action == "publie"
    await db.commit()
    await db.refresh(formation)
    return formation


# ─────────────────────────────────────────────────────────────
# INSCRIPTIONS  (/{formation_slug}/...)
# ─────────────────────────────────────────────────────────────

@formations_router.get("/{formation_slug}/check-inscription")
async def check_inscription(
    formation_slug: str,
    email: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Vérifie si un email est déjà inscrit à une formation."""
    result = await db.execute(
        select(Formation).where(Formation.slug == formation_slug)
    )
    formation = result.scalar_one_or_none()
    if not formation:
        return {"registered": False}

    existing = await db.execute(
        select(FormationInscription).where(
            FormationInscription.formation_id == formation.id,
            func.lower(func.btrim(FormationInscription.participant_email)) == email.strip().lower(),
        )
    )
    inscription = existing.scalars().first()
    return {
        "registered": inscription is not None,
        "payment_status": inscription.payment_status if inscription else None,
    }


# ── Modification groupée ─────────────────────────────────────────────────

class ModificationGroupee(PydanticBaseModel):
    """
    Même valeur appliquée d'un coup à plusieurs formations.

    Seuls les champs présents dans `modifications` sont écrits : on peut donc
    ne reprendre qu'une partie du contenu (la catégorie, le mode, le document
    délivré…) sans toucher au reste de chaque fiche.
    """

    formation_ids: List[int] = PydanticField(default_factory=list)
    toutes: bool = False
    modifications: dict = PydanticField(default_factory=dict)


# Champs modifiables en groupe : ceux qui se partagent d'une formation à
# l'autre. Titre, slug, description et contenu pédagogique en sont exclus,
# ils sont propres à chaque fiche.
CHAMPS_GROUPES = {
    "categorie": str,
    "rubrique_id": int,
    "trainer": str,
    "location": str,
    "mode": str,
    "document_delivre": str,
    "duree_heures": float,
    "note_minimale": int,
    "max_participants": int,
    "max_presentiel": int,
    "max_en_ligne": int,
    "lien_visio": str,
    "type": str,
    "price": float,
    "is_published": bool,
    "is_pinned": bool,
    "tous_crasc": bool,
    "statut_publication": str,
}


@formations_router.patch("/admin/groupe")
async def modifier_formations_en_groupe(
    data: ModificationGroupee,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
) -> dict:
    """
    Applique les mêmes valeurs à plusieurs formations à la fois.

    `toutes` reprend toutes les formations visibles par le compte ; sinon la
    sélection est donnée par `formation_ids`. Un administrateur de CRASC ne
    modifie que les formations de son CRASC.
    """
    inconnus = [c for c in data.modifications if c not in CHAMPS_GROUPES]
    if inconnus:
        raise HTTPException(status_code=422, detail=f"Champs non modifiables en groupe : {', '.join(inconnus)}")
    if not data.modifications:
        raise HTTPException(status_code=400, detail="Choisissez au moins un champ à appliquer.")
    if not data.toutes and not data.formation_ids:
        raise HTTPException(status_code=400, detail="Sélectionnez au moins une formation.")

    requete = select(Formation)
    if not data.toutes:
        requete = requete.where(Formation.id.in_(data.formation_ids))
    if not current_user.is_superuser and current_user.crasc_id:
        requete = requete.where(Formation.crasc_id == current_user.crasc_id)
    formations = (await db.execute(requete)).scalars().all()
    if not formations:
        raise HTTPException(status_code=404, detail="Aucune formation correspondante.")

    # L'épinglage reste réservé au superutilisateur, comme à l'unité
    valeurs = dict(data.modifications)
    if not current_user.is_superuser:
        valeurs.pop("is_pinned", None)
        valeurs.pop("tous_crasc", None)

    for formation in formations:
        for champ, valeur in valeurs.items():
            setattr(formation, champ, None if valeur in ("", None) else CHAMPS_GROUPES[champ](valeur))
        formation.updated_at = datetime.now(timezone.utc)

    await db.commit()

    await journaliser(
        db, current_user, action="formations_modifiees_en_groupe",
        cible_type="formation", cible_id="", cible_libelle=f"{len(formations)} formation(s)",
        details=" · ".join(f"{c} = {v}" for c, v in valeurs.items()),
    )
    return {"modifiees": len(formations), "champs": sorted(valeurs)}


@formations_router.get("/{formation_slug}/places")
async def places_formation(formation_slug: str, db: AsyncSession = Depends(get_db)) -> dict:
    """
    Places restantes par mode, pour que le formulaire d'inscription n'affiche
    que les modes encore ouverts. Une formation hybride dont le présentiel est
    complet ne propose plus que la participation en ligne.
    """
    formation = (await db.execute(select(Formation).where(Formation.slug == formation_slug))).scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation non trouvée.")
    detail = await formation_acces.places_par_mode(db, formation)
    return {
        "mode": formation.mode,
        "presentiel": detail["presentiel"],
        "en_ligne": detail["en_ligne"],
        "modes_ouverts": [m for m in formation_acces.MODES_PARTICIPATION if detail[m]["ouvert"]],
        "complet": formation.is_full or not any(detail[m]["ouvert"] for m in formation_acces.MODES_PARTICIPATION),
    }


@formations_router.post("/{formation_slug}/inscrire", response_model=FormationInscriptionRead, status_code=status.HTTP_201_CREATED)
async def inscrire_participant(
    formation_slug: str,
    data: FormationInscriptionCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """
    Inscrire un participant à une formation.
    - Si gratuite  → inscription directe, payment_status='gratuite'
    - Si payante   → inscription créée avec payment_status='pending',
                     l'utilisateur doit ensuite appeler /{slug}/paiement/initier
    """
    result = await db.execute(select(Formation).where(Formation.slug == formation_slug))
    formation = result.scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation non trouvée.")
    if formation.is_full:
        raise HTTPException(status_code=400, detail="Formation complète.")
    # Mêmes règles que l'affichage (FormationRead.est_terminee / inscriptions_ouvertes) :
    # l'API ne doit pas accepter ce que le site ne propose plus.
    if formation_acces.est_terminee(formation):
        raise HTTPException(status_code=400, detail="Formation déjà terminée.")
    if not formation_acces.inscriptions_ouvertes(formation):
        raise HTTPException(status_code=400, detail="La date limite d'inscription est dépassée.")
    existing = await db.execute(
        select(FormationInscription).where(
            FormationInscription.formation_id == formation.id,
            func.lower(func.btrim(FormationInscription.participant_email)) == data.participant_email.strip().lower(),
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Cet email est déjà inscrit à cette formation.")

    # Mode suivi : imposé par la formation, choisi par le participant si
    # elle est hybride. Un mode dont le quota est atteint n'est plus proposé.
    places = await formation_acces.places_par_mode(db, formation)
    if formation.mode == "hybride":
        mode_participation = data.mode_participation
        if not mode_participation:
            # Sans choix explicite, on retombe sur le seul mode encore ouvert
            ouverts = [m for m in formation_acces.MODES_PARTICIPATION if places[m]["ouvert"]]
            if len(ouverts) != 1:
                raise HTTPException(status_code=400, detail="Choisissez le présentiel ou la participation en ligne.")
            mode_participation = ouverts[0]
        if formation_acces.mode_complet(places, mode_participation):
            detail = (
                "Les places en présentiel sont épuisées : inscrivez-vous en ligne."
                if mode_participation == "presentiel"
                else "Les places en ligne sont épuisées."
            )
            raise HTTPException(status_code=400, detail=detail)
    else:
        mode_participation = formation.mode if formation.mode in formation_acces.MODES_PARTICIPATION else None
        if mode_participation and formation_acces.mode_complet(places, mode_participation):
            raise HTTPException(status_code=400, detail="Formation complète.")

    payment_status = "gratuite" if formation.type == "gratuite" else "pending"

    participant_name = data.participant_name or f"{data.participant_nom} {data.participant_prenoms}".strip()

    inscription = FormationInscription(
        formation_id=formation.id,
        participant_name=participant_name,
        participant_nom=data.participant_nom,
        participant_prenoms=data.participant_prenoms,
        participant_email=data.participant_email.strip().lower(),
        participant_phone=data.participant_phone,
        categorie_acteur=data.categorie_acteur,
        organisation=(data.organisation or "").strip() or None,
        zone_crasc=data.zone_crasc,
        residence=data.residence,
        mode_participation=mode_participation,
        payment_status=payment_status,
        payment_amount=formation.price if formation.type == "payante" else None,
    )
    db.add(inscription)

    # On incrémente le compteur seulement pour les formations gratuites
    # Pour les payantes, on attend la confirmation du paiement
    if formation.type == "gratuite":
        formation.current_participants += 1
        if formation.max_participants and formation.current_participants >= formation.max_participants:
            formation.is_full = True

    await db.flush()
    # Quotas par mode : la formation est complète quand plus aucun mode
    # proposé n'a de place.
    if formation.max_presentiel is not None or formation.max_en_ligne is not None:
        restant = await formation_acces.places_par_mode(db, formation)
        if not any(restant[m]["ouvert"] for m in formation_acces.MODES_PARTICIPATION):
            formation.is_full = True

    await db.commit()
    await db.refresh(inscription)

    # Email de confirmation pour les formations gratuites (en arrière-plan)
    if formation.type == "gratuite":
        start_date_str = (
            formation.start_date.strftime("%d/%m/%Y à %H:%M")
            if formation.start_date else None
        )
        background_tasks.add_task(
            send_inscription_confirmation,
            participant_name=inscription.participant_name,
            participant_email=inscription.participant_email,
            formation_title=formation.title,
            formation_slug=formation_slug,
            start_date=start_date_str,
            location=formation.location,
            trainer=formation.trainer,
        )

    # Email d'instructions de paiement pour les formations payantes
    if formation.type == "payante":
        background_tasks.add_task(
            send_instructions_paiement_manuel,
            participant_name=inscription.participant_name,
            participant_email=inscription.participant_email,
            formation_title=formation.title,
            formation_slug=formation_slug,
            montant=float(formation.price or 0),
            inscription_id=inscription.id,
        )

    return inscription


@formations_router.post("/{formation_slug}/paiement/initier", response_model=PaiementInitierResponse)
async def initier_paiement(
    formation_slug: str,
    data: FormationInscriptionCreate,
    db: AsyncSession = Depends(get_db),
):
    """
    Initie le paiement CinetPay pour une formation payante.
    Crée ou retrouve l'inscription pending, puis retourne l'URL de paiement.
    """
    result = await db.execute(select(Formation).where(Formation.slug == formation_slug))
    formation = result.scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation non trouvée.")
    if formation.type != "payante":
        raise HTTPException(status_code=400, detail="Cette formation est gratuite.")
    if formation.is_full:
        raise HTTPException(status_code=400, detail="Formation complète.")
    if not formation.price:
        raise HTTPException(status_code=400, detail="Prix non défini pour cette formation.")

    # Retrouver ou créer l'inscription pending
    existing_result = await db.execute(
        select(FormationInscription).where(
            FormationInscription.formation_id == formation.id,
            func.lower(func.btrim(FormationInscription.participant_email)) == data.participant_email.strip().lower(),
        )
    )
    inscription = existing_result.scalar_one_or_none()

    if not inscription:
        participant_name = data.participant_name or f"{data.participant_nom} {data.participant_prenoms}".strip()
        inscription = FormationInscription(
            formation_id=formation.id,
            participant_name=participant_name,
            participant_nom=data.participant_nom,
            participant_prenoms=data.participant_prenoms,
            participant_email=data.participant_email.strip().lower(),
            participant_phone=data.participant_phone,
            categorie_acteur=data.categorie_acteur,
            payment_status="pending",
            payment_amount=formation.price,
        )
        db.add(inscription)
        await db.commit()
        await db.refresh(inscription)
    elif formation_acces.a_acces(inscription):
        raise HTTPException(status_code=409, detail="Cet email a déjà payé cette formation.")

    # Initier le paiement via CinetPay
    try:
        paiement = await cinetpay_service.initier_paiement(
            amount=formation.price,
            participant_name=inscription.participant_name,
            participant_email=inscription.participant_email,
            description=f"Inscription : {formation.title}",
            formation_slug=formation_slug,
            participant_phone=data.participant_phone,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Erreur CinetPay : {str(e)}")

    # Sauvegarder le transaction_id et le notify_token
    inscription.payment_transaction_id = paiement["transaction_id"]
    inscription.payment_notify_token = paiement.get("notify_token", "")
    await db.commit()

    return PaiementInitierResponse(
        inscription_id=inscription.id,
        payment_url=paiement["payment_url"],
        transaction_id=paiement["transaction_id"],
        amount=formation.price,
        currency=settings.CINETPAY_CURRENCY,
        cinetpay_configured=settings.cinetpay_configured,
    )


@formations_router.post("/paiement/webhook")
async def cinetpay_webhook(
    payload: PaiementWebhookPayload,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """
    Webhook appelé automatiquement par CinetPay v1 après chaque paiement.
    Vérifie le notify_token puis confirme le statut via l'API.
    """
    result = await db.execute(
        select(FormationInscription).where(
            FormationInscription.payment_transaction_id == payload.merchant_transaction_id
        )
    )
    inscription = result.scalar_one_or_none()
    if not inscription:
        # CinetPay réessaie → on retourne 200 pour éviter les retry infinis
        return {"status": "not_found"}

    # Vérification timing-safe du notify_token
    stored_token = inscription.payment_notify_token or ""
    received_token = payload.notify_token
    if stored_token and stored_token != received_token:
        return {"status": "invalid_token"}

    # Confirmer le statut auprès de CinetPay
    try:
        verification = await cinetpay_service.verifier_paiement(payload.transaction_id)
        paiement_status = verification.get("status", "PENDING")
    except Exception:
        paiement_status = "PENDING"

    if paiement_status == "SUCCESS":
        inscription.payment_status = "confirmed"
        inscription.payment_date = datetime.utcnow()
        inscription.payment_operator = verification.get("operator", "")

        # Incrémenter le compteur de participants
        form_result = await db.execute(
            select(Formation).where(Formation.id == inscription.formation_id)
        )
        formation = form_result.scalar_one_or_none()
        if formation:
            formation.current_participants += 1
            if formation.max_participants and formation.current_participants >= formation.max_participants:
                formation.is_full = True

        await db.commit()

        # Email de confirmation de paiement (en arrière-plan)
        payment_date_str = inscription.payment_date.strftime("%d/%m/%Y à %H:%M") if inscription.payment_date else None
        background_tasks.add_task(
            send_paiement_confirme,
            participant_name=inscription.participant_name,
            participant_email=inscription.participant_email,
            formation_title=formation.title if formation else payload.merchant_transaction_id,
            formation_slug=formation.slug if formation else "",
            amount=float(inscription.payment_amount or 0),
            transaction_id=payload.merchant_transaction_id,
            payment_date=payment_date_str,
        )
    elif paiement_status == "FAILED":
        inscription.payment_status = "failed"
        await db.commit()

    return {"status": "ok"}


@formations_router.post("/paiement/simulation/confirmer/{inscription_id}", response_model=FormationInscriptionRead)
async def simuler_paiement_confirme(
    inscription_id: int,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """
    Endpoint de simulation uniquement (désactivé automatiquement en production).
    Permet de simuler un paiement accepté sans CinetPay.
    """
    if settings.cinetpay_configured:
        raise HTTPException(status_code=403, detail="Simulation désactivée en production.")

    result = await db.execute(
        select(FormationInscription).where(FormationInscription.id == inscription_id)
    )
    inscription = result.scalar_one_or_none()
    if not inscription:
        raise HTTPException(status_code=404, detail="Inscription non trouvée.")

    inscription.payment_status = "confirmed"
    inscription.payment_date = datetime.utcnow()
    inscription.payment_operator = "SIMULATION"

    form_result = await db.execute(
        select(Formation).where(Formation.id == inscription.formation_id)
    )
    formation = form_result.scalar_one_or_none()
    if formation:
        formation.current_participants += 1
        if formation.max_participants and formation.current_participants >= formation.max_participants:
            formation.is_full = True

    await db.commit()
    await db.refresh(inscription)

    # Email de confirmation paiement simulé (en arrière-plan)
    if formation:
        background_tasks.add_task(
            send_paiement_confirme,
            participant_name=inscription.participant_name,
            participant_email=inscription.participant_email,
            formation_title=formation.title,
            formation_slug=formation.slug,
            amount=inscription.payment_amount or 0,
            transaction_id="SIMULATION",
            payment_date=inscription.payment_date.strftime("%d/%m/%Y à %H:%M"),
        )

    return inscription


async def _inscrits_de(db: AsyncSession, formation_slug: str, current_user: User) -> tuple:
    """Formation et ses inscriptions, pour le staff ou un rédacteur du CRASC de la formation."""
    result = await db.execute(select(Formation).where(Formation.slug == formation_slug))
    formation = result.scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation non trouvée.")
    if not (current_user.is_staff or current_user.is_superuser) and formation.crasc_id != current_user.crasc_id:
        raise HTTPException(status_code=403, detail="Vous ne voyez que les inscrits des formations de votre CRASC.")
    insc_result = await db.execute(
        select(FormationInscription)
        .where(FormationInscription.formation_id == formation.id)
        .order_by(FormationInscription.created_at.desc())
    )
    return formation, insc_result.scalars().all()


@formations_router.get("/{formation_slug}/inscriptions", response_model=List[FormationInscriptionRead])
async def list_inscriptions(
    formation_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
):
    """Liste des inscriptions (staff, ou rédacteur du CRASC de la formation)"""
    _, inscriptions = await _inscrits_de(db, formation_slug, current_user)
    return inscriptions


LIBELLES_RESIDENCE = {
    "resident": "Résident (habite la ville de la formation)",
    "non_resident": "Non-résident (habite hors de la ville)",
}

STATUTS_PAIEMENT = {
    "gratuite": "Gratuite", "pending": "À payer", "soumis": "En vérification",
    "confirmed": "Payée", "failed": "Refusée",
}


@formations_router.get("/{formation_slug}/inscriptions/export")
async def exporter_inscriptions(
    formation_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
):
    """Liste des inscrits au format Excel (.xlsx)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    formation, inscriptions = await _inscrits_de(db, formation_slug, current_user)
    classeur = Workbook()
    feuille = classeur.active
    feuille.title = "Inscrits"
    entetes = ["Nom", "Prénoms", "Email", "Téléphone", "Catégorie d'acteurs",
               "OSC / institution", "Zone CRASC", "Résidence", "Date d'inscription",
               "Paiement", "Montant (FCFA)", "Formation terminée", "Certificat"]
    feuille.append(entetes)
    for cellule in feuille[1]:
        cellule.font = Font(bold=True)
    for i in sorted(inscriptions, key=lambda x: x.created_at):
        feuille.append([
            i.participant_nom or i.participant_name,
            i.participant_prenoms or "",
            i.participant_email,
            i.participant_phone or "",
            i.categorie_acteur or "Non renseigné",
            i.organisation or "",
            i.zone_crasc or "",
            LIBELLES_RESIDENCE.get(i.residence, ""),
            i.created_at.replace(tzinfo=None) if i.created_at else None,
            STATUTS_PAIEMENT.get(i.payment_status, i.payment_status),
            i.payment_amount,
            "Oui" if i.is_completed else "Non",
            "Oui" if i.certificate_issued else "Non",
        ])
    for colonne, largeur in zip("ABCDEFGHIJKLM", (20, 24, 32, 18, 34, 30, 14, 16, 20, 16, 14, 18, 12)):
        feuille.column_dimensions[colonne].width = largeur
    # Colonne I : date d'inscription
    for cellule in feuille["I"][1:]:
        cellule.number_format = "DD/MM/YYYY HH:MM"

    tampon = io.BytesIO()
    classeur.save(tampon)
    nom_fichier = f"inscrits-{formation.slug}.xlsx"
    return Response(
        content=tampon.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{nom_fichier}"'},
    )


# ─────────────────────────────────────────────────────────────
# MODULES & LEÇONS
# ─────────────────────────────────────────────────────────────

async def _get_formation_or_404(slug: str, db: AsyncSession) -> Formation:
    result = await db.execute(select(Formation).where(Formation.slug == slug))
    formation = result.scalar_one_or_none()
    if not formation:
        raise HTTPException(status_code=404, detail="Formation non trouvée.")
    return formation


async def _get_module_or_404(module_id: int, db: AsyncSession) -> FormationModule:
    result = await db.execute(select(FormationModule).where(FormationModule.id == module_id))
    module = result.scalar_one_or_none()
    if not module:
        raise HTTPException(status_code=404, detail="Module non trouvé.")
    return module


@formations_router.get("/{formation_slug}/modules", response_model=List[FormationModuleRead])
async def list_modules(
    formation_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Liste les modules d'une formation avec leurs leçons (public).

    Le programme (titres, types, durées) est public, mais le contenu des
    leçons (lien vidéo, texte, PDF) n'est renvoyé qu'aux participants qui y
    ont accès (formation gratuite ou paiement validé), au staff, et pour les
    leçons marquées « aperçu ». Sinon la leçon est renvoyée « verrouillée ».
    """
    formation = await _get_formation_or_404(formation_slug, db)
    result = await db.execute(
        select(FormationModule)
        .where(FormationModule.formation_id == formation.id)
        .order_by(FormationModule.order)
        .options(selectinload(FormationModule.lecons))
    )
    modules = result.scalars().all()
    acces_complet = formation_acces.est_staff(current_user) or formation_acces.a_acces(
        await formation_acces.inscription_de(db, formation.id, current_user)
    )
    reponse = []
    for module in modules:
        data = FormationModuleRead.model_validate(module)
        for lecon in data.lecons:
            if not acces_complet and not lecon.is_preview:
                lecon.content = None
                lecon.file_path = None
                lecon.verrouillee = True
        reponse.append(data)
    return reponse


@formations_router.post("/{formation_slug}/modules", response_model=FormationModuleRead, status_code=201)
async def create_module(
    formation_slug: str,
    data: FormationModuleCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Créer un module (staff only)"""
    formation = await _get_formation_or_404(formation_slug, db)
    module = FormationModule(formation_id=formation.id, **data.model_dump())
    db.add(module)
    await db.commit()
    await db.refresh(module)
    # reload with lecons
    result = await db.execute(
        select(FormationModule).where(FormationModule.id == module.id)
        .options(selectinload(FormationModule.lecons))
    )
    return result.scalar_one()


@formations_router.patch("/{formation_slug}/modules/{module_id}", response_model=FormationModuleRead)
async def update_module(
    formation_slug: str,
    module_id: int,
    data: FormationModuleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Modifier un module (staff only)"""
    module = await _get_module_or_404(module_id, db)
    for key, value in data.model_dump(exclude_unset=True).items():
        setattr(module, key, value)
    await db.commit()
    result = await db.execute(
        select(FormationModule).where(FormationModule.id == module_id)
        .options(selectinload(FormationModule.lecons))
    )
    return result.scalar_one()


@formations_router.delete("/{formation_slug}/modules/{module_id}", status_code=204)
async def delete_module(
    formation_slug: str,
    module_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Supprimer un module et toutes ses leçons (staff only)"""
    module = await _get_module_or_404(module_id, db)
    await db.delete(module)
    await db.commit()
    return None


@formations_router.post("/{formation_slug}/modules/{module_id}/lecons", response_model=FormationLeconRead, status_code=201)
async def create_lecon(
    formation_slug: str,
    module_id: int,
    data: FormationLeconCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Créer une leçon dans un module (staff only)"""
    module = await _get_module_or_404(module_id, db)
    lecon = FormationLecon(module_id=module.id, **data.model_dump())
    db.add(lecon)
    await db.commit()
    await db.refresh(lecon)
    return lecon


@formations_router.patch("/{formation_slug}/modules/{module_id}/lecons/{lecon_id}", response_model=FormationLeconRead)
async def update_lecon(
    formation_slug: str,
    module_id: int,
    lecon_id: int,
    data: FormationLeconUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Modifier une leçon (staff only)"""
    result = await db.execute(select(FormationLecon).where(FormationLecon.id == lecon_id))
    lecon = result.scalar_one_or_none()
    if not lecon:
        raise HTTPException(status_code=404, detail="Leçon non trouvée.")
    for key, value in data.model_dump(exclude_unset=True).items():
        setattr(lecon, key, value)
    await db.commit()
    await db.refresh(lecon)
    return lecon


@formations_router.delete("/{formation_slug}/modules/{module_id}/lecons/{lecon_id}", status_code=204)
async def delete_lecon(
    formation_slug: str,
    module_id: int,
    lecon_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Supprimer une leçon (staff only)"""
    result = await db.execute(select(FormationLecon).where(FormationLecon.id == lecon_id))
    lecon = result.scalar_one_or_none()
    if not lecon:
        raise HTTPException(status_code=404, detail="Leçon non trouvée.")
    # Supprimer le fichier PDF si existant
    if lecon.file_path:
        full_path = os.path.join("static", lecon.file_path)
        if os.path.exists(full_path):
            os.remove(full_path)
    await db.delete(lecon)
    await db.commit()
    return None


@formations_router.post("/{formation_slug}/modules/{module_id}/lecons/{lecon_id}/upload", response_model=FormationLeconRead)
async def upload_lecon_pdf(
    formation_slug: str,
    module_id: int,
    lecon_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Uploader un fichier PDF pour une leçon (staff only)"""
    if not file.content_type in ["application/pdf"]:
        raise HTTPException(status_code=400, detail="Seuls les fichiers PDF sont acceptés.")

    result = await db.execute(select(FormationLecon).where(FormationLecon.id == lecon_id))
    lecon = result.scalar_one_or_none()
    if not lecon:
        raise HTTPException(status_code=404, detail="Leçon non trouvée.")

    # Supprimer l'ancien fichier si existant
    if lecon.file_path:
        old_path = os.path.join("static", lecon.file_path)
        if os.path.exists(old_path):
            os.remove(old_path)

    upload_dir = "static/formations/pdf"
    os.makedirs(upload_dir, exist_ok=True)
    # Nom d'origine nettoyé : jamais de chemin ni de caractère spécial dans le nom stocké
    nom_propre = slugify.slugify(os.path.splitext(os.path.basename(file.filename or ""))[0])[:80] or "document"
    filename = f"{uuid.uuid4().hex}_{nom_propre}.pdf"
    file_path = os.path.join(upload_dir, filename)

    with open(file_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    lecon.file_path = f"formations/pdf/{filename}"
    # Une leçon vidéo garde sa vidéo : le PDF devient son support complémentaire.
    # Seules les leçons texte deviennent des leçons PDF.
    if lecon.type != "video":
        lecon.type = "pdf"
    await db.commit()
    await db.refresh(lecon)
    return lecon
