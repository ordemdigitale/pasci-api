import io, json, os, re, shutil, uuid, slugify, secrets
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, BackgroundTasks, HTTPException, status, UploadFile, Depends, File, Form, Request, Query, Response
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter
from sqlalchemy import and_, or_
from sqlalchemy.orm import selectinload, joinedload
from sqlmodel import desc, select, func
from sqlmodel.ext.asyncio.session import AsyncSession
from typing import Optional, List, Annotated, Literal

from app.core.config import settings
from app.core.auth import (
    get_current_user,
    get_current_superuser,
    get_current_staff_user,
    get_current_staff_or_superuser,
    get_current_redacteur_crasc_or_staff,
    get_optional_current_user,
    get_current_osc_user,
    check_crasc_ownership,
    check_osc_ownership,
)
from app.database.session import get_db
from app.models.users import User, email_egal
from app.services.notifications import create_notification
from app.schemas.users import UserRead, CrascAdminCreate, OscUserCreate
from app.schemas.crasc import (
   CrascRead,
   CrascListRead,
   CrascReadDetail,
   CrascUpdate,
   CrascContactCreate,
   RegionRead,
   RegionReadDetail,
   RegionUpdate,
   OscTypeRead,
   OscTypeReadDetail,
   OscTypeUpdate,
   OscRead,
   OscReadDetail,
   OscModificationRequestRead,
   OscUpdate,
   NewsCreate,
   NewsRead,
   NewsReadDetail,
   NewsUpdate,
   EvenementCreate,
   EvenementRead,
   EvenementUpdate,
   CrascVideoCreate,
   CrascVideoUpdate,
   CrascVideoRead,
   PaginatedResponse
)
from app.models.crasc import (
   Crasc, Region, OscType, Osc, OscModificationRequest, News, Evenement, CrascVideo
)
from app.models.forum import PoleConcertation
from app.services.email import send_crasc_contact, send_welcome_osc
from app.services.file_uploads import save_formalisation_file, save_supporting_document
from app.services.rattachement import rattacher_osc
from app.services.osc_autoevaluation import BAREME, COULEUR_HEX, TRANCHES_COULEUR, calculer_score_autoevaluation, expression_score_sql
from app.services.recherche import contient, egal, libelles_uniques, normaliser
from app.services import osc_dynamisme, osc_historique, osc_ocd
from app.models.osc_historique import OscEvaluationOcd
from pydantic import BaseModel as PydanticBaseModel, Field as PydanticFieldOcd
from app.services.journal import journaliser
from app.services.osc_etiquettes import CATEGORIE_SYNONYMES, TERMES_FAITIERE, filtre_categorie, filtre_faitiere


crasc_router = APIRouter()


def _adhesion_crasc_to_bool(statut: Optional[str], fallback: Optional[bool] = None) -> Optional[bool]:
    if statut == "oui":
        return True
    if statut == "non":
        return False
    return fallback


def _serialize_osc_modification_request(request: OscModificationRequest) -> dict:
    osc = request.osc
    return {
        "id": request.id,
        "osc_id": request.osc_id,
        "osc_name": osc.name if osc else None,
        "osc_slug": osc.slug if osc else None,
        "crasc_id": osc.crasc_id if osc else None,
        "status": request.status,
        "changes": request.changes or {},
        "pole_ids": request.pole_ids,
        "created_at": request.created_at,
        "updated_at": request.updated_at,
        "reviewed_at": request.reviewed_at,
        "review_comment": request.review_comment,
    }


def _parse_pole_ids(raw_pole_ids: Optional[str]) -> Optional[List[int]]:
    if raw_pole_ids is None or raw_pole_ids == "":
        return None
    try:
        data = json.loads(raw_pole_ids)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Format invalide pour les pôles de concertation.")
    if not isinstance(data, list):
        raise HTTPException(status_code=400, detail="Les pôles de concertation doivent être une liste.")
    try:
        return [int(item) for item in data]
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Les identifiants de pôles sont invalides.")


# Champs qu'une OSC doit pouvoir vider : le formulaire envoie "" pour effacer
# un domaine choisi par erreur, stocké ensuite à NULL.
CHAMPS_EFFACABLES = {
    "domaine_prioritaire",
    "domaine_prioritaire_2",
    "domaine_prioritaire_3",
    "domaine_prioritaire_4",
    "domaine_prioritaire_5",
    "axe",
    "specialites",
}


def _valeur_osc(key: str, value):
    if key in CHAMPS_EFFACABLES and value == "":
        return None
    return value


def _same_osc_value(current_value, submitted_value) -> bool:
    if current_value is None and submitted_value == "":
        return True
    if submitted_value is None and current_value == "":
        return True
    return current_value == submitted_value


def _save_osc_thumbnail(thumbnail: Optional[UploadFile]) -> Optional[str]:
    if not thumbnail or not thumbnail.filename:
        return None
    allowed_extensions = ["jpg", "jpeg", "png", "webp"]
    file_extension = thumbnail.filename.split(".")[-1].lower()
    if file_extension not in allowed_extensions:
        raise HTTPException(status_code=400, detail=f"Format invalide. Formats acceptés: {', '.join(allowed_extensions)}")
    filename = f"{uuid.uuid4()}.{file_extension}"
    file_path = os.path.join(settings.UPLOAD_DIR, filename)
    with open(file_path, "wb") as buffer:
        shutil.copyfileobj(thumbnail.file, buffer)
    return filename


def _toucher_osc(osc: Osc) -> None:
    """
    Date de dernière modification de la fiche OSC.

    `updated_at` porte bien `onupdate`, mais celui-ci ne se déclenche que si
    une **colonne** de la table change : rattacher l'OSC à un autre pôle,
    la masquer ou la valider ne touchait aucune colonne de `osc` et la date
    restait figée. On l'écrit donc explicitement à chaque modification.
    """
    osc.updated_at = datetime.now(timezone.utc)


async def _apply_osc_changes(
    osc: Osc,
    changes: dict,
    pole_ids: Optional[List[int]],
    db: AsyncSession,
    current_user: User,
) -> None:
    update_data = dict(changes or {})
    if not current_user.is_superuser:
        update_data.pop("crasc_id", None)
    if "name" in update_data and update_data["name"]:
        conflict = await db.execute(select(Osc).where(Osc.name == update_data["name"], Osc.id != osc.id))
        if conflict.scalars().first():
            raise HTTPException(status_code=409, detail="Une OSC avec ce nom existe déjà.")

    for key, value in update_data.items():
        setattr(osc, key, _valeur_osc(key, value))

    if "name" in update_data and update_data["name"]:
        base_slug = slugify.slugify(osc.name)[:95]
        new_slug = base_slug
        n = 1
        while True:
            conflict = await db.execute(select(Osc).where(Osc.slug == new_slug, Osc.id != osc.id))
            if not conflict.scalars().first():
                break
            n += 1
            new_slug = f"{base_slug}-{n}"
        osc.slug = new_slug

    if pole_ids is not None:
        if pole_ids:
            poles_result = await db.execute(select(PoleConcertation).where(PoleConcertation.id.in_(pole_ids)))
            osc.poles = list(poles_result.scalars().all())
        else:
            osc.poles = []

    _toucher_osc(osc)
    await osc_historique.enregistrer_changements(db, osc, current_user)


# ─────────────────────────── CRASC ───────────────────────────

def _parse_region_ids(brut: Optional[str]) -> List[int]:
   """Régions envoyées en JSON (`[1,2]`) ou séparées par des virgules."""
   if not brut or not brut.strip():
      return []
   texte = brut.strip()
   try:
      donnees = json.loads(texte) if texte.startswith("[") else [p for p in texte.split(",") if p.strip()]
      return [int(item) for item in donnees]
   except (json.JSONDecodeError, TypeError, ValueError):
      raise HTTPException(
         status_code=400,
         detail={"type": "validation_error", "errors": [{"field": "region_ids", "message": "Identifiants de régions invalides."}]},
      )


async def _rattacher_regions_au_crasc(db: AsyncSession, crasc: Crasc, region_ids: List[int]) -> None:
   """
   Un CRASC est défini par les régions qu'il couvre. La liste reçue fait foi :
   les régions qui n'y figurent plus sont détachées, et une région déjà prise
   par un autre CRASC est refusée (une région appartient à un seul CRASC).
   """
   regions = (await db.execute(select(Region).where(Region.id.in_(region_ids)))).scalars().all() if region_ids else []
   manquantes = set(region_ids) - {region.id for region in regions}
   if manquantes:
      raise HTTPException(
         status_code=404,
         detail={"type": "not_found", "errors": [{"field": "region_ids", "message": f"Régions introuvables : {sorted(manquantes)}"}]},
      )
   deja_prises = [r.name for r in regions if r.crasc_id is not None and r.crasc_id != crasc.id]
   if deja_prises:
      raise HTTPException(
         status_code=409,
         detail={
            "type": "conflict",
            "errors": [{"field": "region_ids", "message": f"Déjà rattachée(s) à un autre CRASC : {', '.join(deja_prises)}"}],
         },
      )
   actuelles = (await db.execute(select(Region).where(Region.crasc_id == crasc.id))).scalars().all()
   for region in actuelles:
      if region.id not in region_ids:
         region.crasc_id = None
   for region in regions:
      region.crasc_id = crasc.id


@crasc_router.post("/crasc", response_model=CrascReadDetail, status_code=status.HTTP_201_CREATED)
async def create_crasc(
   name: str = Form(...),
   description: Optional[str] = Form(None),
   email_pca: Optional[str] = Form(None),
   region_ids: Optional[str] = Form(None),
   db: AsyncSession = Depends(get_db),
   current_user: User = Depends(get_current_superuser),
):
   """Crée un CRASC. Le nombre de CRASC n'est pas limité : ce sont les régions
   rattachées qui définissent la zone couverte."""
   ids_regions = _parse_region_ids(region_ids)
   if not ids_regions:
      raise HTTPException(
         status_code=422,
         detail={"type": "validation_error", "errors": [{"field": "region_ids", "message": "Sélectionner au moins une région."}]},
      )
   result = await db.execute(select(Crasc).where(func.lower(func.btrim(Crasc.name)) == name.strip().lower()))
   if result.scalars().first():
      raise HTTPException(
         status_code=status.HTTP_409_CONFLICT,
         detail={
            "type": "duplicate_error",
            "errors": [{"field": "name", "message": f"{name} existe déjà."}]
         }
      )
   try:
      db_crasc = Crasc(name=name.strip(), description=description, email_pca=email_pca, osc_count=0)
      db.add(db_crasc)
      await db.flush()
      await _rattacher_regions_au_crasc(db, db_crasc, ids_regions)
      await db.commit()
   except HTTPException:
      await db.rollback()
      raise
   except Exception as e:
      await db.rollback()
      raise HTTPException(status_code=500, detail={"type": "database_error", "errors": [{"field": "database", "message": str(e)}]})
   return await _charger_crasc_detail(db, db_crasc.id)


def _osc_publiee(osc: Osc) -> bool:
   """Critère unique d'appartenance à l'annuaire, partagé par tous les comptages."""
   return osc.statut_publication == "publie" and osc.is_visible


async def _charger_crasc_detail(db: AsyncSession, crasc_id: int) -> CrascReadDetail:
   """
   Fiche complète d'un CRASC.

   La liste des OSC et le compteur `osc_count` appliquent le même filtre
   (publiée **et** visible) : sans cela l'en-tête annonçait un nombre et la
   liste en dessous en affichait un autre.
   """
   crasc = (await db.execute(
      select(Crasc)
      .options(
         selectinload(Crasc.oscs),
         selectinload(Crasc.regions),
         selectinload(Crasc.news_items),
         selectinload(Crasc.evenements),
         selectinload(Crasc.videos),
      )
      .where(Crasc.id == crasc_id)
   )).scalars().first()
   if not crasc:
      raise HTTPException(status_code=404, detail="CRASC non trouvé.")
   detail = CrascReadDetail.model_validate(crasc)
   detail.oscs = [OscRead.model_validate(osc) for osc in crasc.oscs if _osc_publiee(osc)]
   detail.osc_count = len(detail.oscs)
   return detail


@crasc_router.get("/crasc", response_model=List[CrascListRead], status_code=status.HTTP_200_OK)
async def get_crascs(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """Liste les CRASCs. Un admin CRASC ne voit que le sien."""
    osc_count_sub = (
        select(func.count(Osc.id))
        .where(Osc.crasc_id == Crasc.id, Osc.statut_publication == "publie", Osc.is_visible == True)
        .correlate(Crasc)
        .scalar_subquery()
    )
    query = (
        select(Crasc, osc_count_sub.label("dynamic_osc_count"))
        .options(selectinload(Crasc.regions))
        .offset(skip).limit(limit).order_by(Crasc.name)
    )
    if current_user and current_user.is_staff and not current_user.is_superuser:
        query = query.where(Crasc.id == current_user.crasc_id)
    result = await db.execute(query)
    rows = result.all()
    crascs = []
    for crasc, dynamic_count in rows:
        crasc.osc_count = dynamic_count
        crascs.append(crasc)
    return crascs


@crasc_router.get("/crasc/{crasc_slug}", response_model=CrascReadDetail, status_code=status.HTTP_200_OK)
async def get_crasc(
    crasc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    crasc = (await db.execute(select(Crasc.id).where(Crasc.slug == crasc_slug))).scalar_one_or_none()
    if crasc is None:
        raise HTTPException(status_code=404, detail="CRASC non trouvé.")
    if current_user and current_user.is_staff and not current_user.is_superuser:
        check_crasc_ownership(current_user, crasc)
    return await _charger_crasc_detail(db, crasc)


@crasc_router.patch("/crasc/{crasc_slug}", response_model=CrascReadDetail, status_code=status.HTTP_200_OK)
async def update_crasc(
    crasc_slug: str,
    crasc_update: CrascUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    result = await db.execute(
        select(Crasc)
        .where(Crasc.slug == crasc_slug)
        .options(selectinload(Crasc.regions))
    )
    crasc = result.scalars().first()
    if not crasc:
        raise HTTPException(status_code=404, detail="CRASC non trouvé.")
    update_data = crasc_update.model_dump(exclude_unset=True)
    update_data.pop("osc_count", None)
    region_ids = update_data.pop("region_ids", None)
    for key, value in update_data.items():
        setattr(crasc, key, value)
    if "name" in update_data:
        crasc.slug = slugify.slugify(crasc.name)
    if region_ids is not None:
        if not region_ids:
            raise HTTPException(
                status_code=422,
                detail={"type": "validation_error", "errors": [{"field": "region_ids", "message": "Un CRASC doit couvrir au moins une région."}]},
            )
        await _rattacher_regions_au_crasc(db, crasc, region_ids)
    await db.commit()
    return await _charger_crasc_detail(db, crasc.id)


@crasc_router.delete("/crasc/{crasc_slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_crasc(
    crasc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    result = await db.execute(select(Crasc).where(Crasc.slug == crasc_slug))
    crasc = result.scalar_one_or_none()
    if not crasc:
        raise HTTPException(status_code=404, detail=f"{crasc_slug} non trouvé.")
    await db.delete(crasc)
    await db.commit()
    return None


# ─────────────────────────── RÉGION ───────────────────────────

@crasc_router.post("/region", response_model=RegionRead, status_code=status.HTTP_201_CREATED)
async def create_region(
    name: str = Form(...),
    crasc_id: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    # Un staff utilise obligatoirement son propre CRASC
    if current_user.is_staff and not current_user.is_superuser:
        resolved_crasc_id = current_user.crasc_id
    else:
        resolved_crasc_id = int(crasc_id) if crasc_id and crasc_id != "" else None

    region_create = Region(name=name, crasc_id=resolved_crasc_id)
    result = await db.execute(select(Region).where(Region.name == region_create.name))
    if result.scalars().first():
        raise HTTPException(
            status_code=409,
            detail={"type": "duplicate_error", "errors": [{"field": "name", "message": f"La région {name} existe déjà."}]}
        )
    try:
        db_region = Region(**region_create.model_dump())
        db.add(db_region)
        await db.commit()
        await db.refresh(db_region)
        return db_region
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail={"type": "database_error", "errors": [{"field": "database", "message": str(e)}]})


@crasc_router.get("/region", response_model=list[RegionReadDetail], status_code=status.HTTP_200_OK)
async def get_regions(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    query = select(Region).options(joinedload(Region.crasc)).offset(skip).limit(limit).order_by(Region.name)
    if current_user and current_user.is_staff and not current_user.is_superuser:
        query = query.where(Region.crasc_id == current_user.crasc_id)
    result = await db.execute(query)
    return result.scalars().all()


@crasc_router.get("/region/{region_slug}", response_model=RegionReadDetail, status_code=status.HTTP_200_OK)
async def get_region(region_slug: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Region).where(Region.slug == region_slug).options(selectinload(Region.crasc)))
    region = result.scalars().first()
    if not region:
        raise HTTPException(status_code=404, detail="Région non trouvée.")
    return region


@crasc_router.patch("/region/{region_slug}", response_model=RegionReadDetail, status_code=status.HTTP_200_OK)
async def update_region_civ_by_slug(
    region_slug: str,
    region_update: RegionUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    result = await db.execute(select(Region).where(Region.slug == region_slug).options(selectinload(Region.crasc)))
    region = result.scalars().first()
    if not region:
        raise HTTPException(status_code=404, detail="Région non trouvée.")
    check_crasc_ownership(current_user, region.crasc_id)
    update_data = region_update.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(region, key, value)
    if "name" in update_data:
        region.slug = slugify.slugify(region.name)
    await db.commit()
    await db.refresh(region)
    return region


@crasc_router.delete("/region/{region_slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_region(
    region_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    result = await db.execute(select(Region).where(Region.slug == region_slug))
    region = result.scalar_one_or_none()
    if not region:
        raise HTTPException(status_code=404, detail=f"Region: {region_slug} non trouvé.")
    await db.delete(region)
    await db.commit()
    return None


# ─────────────────────────── OSC TYPE ───────────────────────────

@crasc_router.post("/osc-type", response_model=OscTypeRead, status_code=status.HTTP_201_CREATED)
async def create_osc_type(
    name: str = Form(...),
    description: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
) -> OscType:
    osctype_create = OscType(name=name, description=description)
    result = await db.execute(select(OscType).where(OscType.name == osctype_create.name))
    if result.scalars().first():
        raise HTTPException(
            status_code=409,
            detail={"type": "duplicate_error", "errors": [{"field": "name", "message": f"Le type {name} existe déjà."}]}
        )
    try:
        db_osctype = OscType(**osctype_create.model_dump())
        db.add(db_osctype)
        await db.commit()
        await db.refresh(db_osctype)
        return db_osctype
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail={"type": "database_error", "errors": [{"field": "database", "message": str(e)}]})


@crasc_router.get("/osc-type", response_model=List[OscTypeRead], status_code=status.HTTP_200_OK)
async def get_all_osc_type(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db)
):
    query = await db.execute(select(OscType).offset(skip).limit(limit).order_by(OscType.name))
    return query.scalars().all()


@crasc_router.get("/osc-type/{osctype_slug}", response_model=OscTypeReadDetail, status_code=status.HTTP_200_OK)
async def get_single_osc_type(osctype_slug: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(OscType).options(selectinload(OscType.oscs)).where(OscType.slug == osctype_slug))
    osc_type = result.scalars().first()
    if not osc_type:
        raise HTTPException(status_code=404, detail="Type de OSC non trouvé.")
    return osc_type


@crasc_router.patch("/osc-type/{osctype_slug}", response_model=OscTypeRead, status_code=status.HTTP_200_OK)
async def update_osc_type(
    osctype_slug: str,
    osctype_update: OscTypeUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    result = await db.execute(select(OscType).where(OscType.slug == osctype_slug).options(selectinload(OscType.oscs)))
    osctype = result.scalars().first()
    if not osctype:
        raise HTTPException(status_code=404, detail="Type de OSC non trouvé.")
    update_data = osctype_update.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(osctype, key, value)
    if "name" in update_data:
        osctype.slug = slugify.slugify(osctype.name)
    await db.commit()
    await db.refresh(osctype)
    return osctype


@crasc_router.delete("/osc-type/{osctype_slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_osc_type(
    osctype_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    result = await db.execute(select(OscType).where(OscType.slug == osctype_slug))
    osctype = result.scalar_one_or_none()
    if not osctype:
        raise HTTPException(status_code=404, detail=f"Type de OSC {osctype_slug} non trouvé.")
    await db.delete(osctype)
    await db.commit()
    return None


# ─────────────────────────── OSC ───────────────────────────

@crasc_router.post("/osc", response_model=OscRead, status_code=status.HTTP_201_CREATED)
async def create_osc(
    name: str = Form(...),
    sigle: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    thumbnail: Optional[UploadFile] = File(None),
    type_id: str = Form(""),
    crasc_id: str = Form(""),
    email: Optional[str] = Form(None),
    phone: Optional[str] = Form(None),
    contact_president: Optional[str] = Form(None),
    contact_osc: Optional[str] = Form(None),
    contact_1: Optional[str] = Form(None),
    contact_2: Optional[str] = Form(None),
    region_nom: Optional[str] = Form(None),
    departement: Optional[str] = Form(None),
    sous_prefecture: Optional[str] = Form(None),
    ville: Optional[str] = Form(None),
    origine_organisation: Optional[str] = Form(None),
    address: Optional[str] = Form(None),
    latitude: Optional[float] = Form(None),
    longitude: Optional[float] = Form(None),
    type_document_formalisation: Optional[str] = Form(None),
    document_formalisation_file: Optional[UploadFile] = File(None),
    plan_action_document_file: Optional[UploadFile] = File(None),
    rapports_annuels_document_file: Optional[UploadFile] = File(None),
    adhesion_crasc_document_file: Optional[UploadFile] = File(None),
    existence_siege: Optional[bool] = Form(None),
    manuel_procedures: Optional[bool] = Form(None),
    plan_action: Optional[bool] = Form(None),
    rapports_annuels: Optional[bool] = Form(None),
    adhesion_crasc: Optional[bool] = Form(None),
    adhesion_crasc_statut: Optional[Literal["oui", "non", "en_cours"]] = Form(None),
    niveau_regroupement: Optional[Literal["Simple", "Réseau", "Fédération", "Plateforme", "Confédération"]] = Form(None),
    categorie: Optional[str] = Form(None),
    domaine_prioritaire: Optional[str] = Form(None),
    domaine_prioritaire_2: Optional[str] = Form(None),
    domaine_prioritaire_3: Optional[str] = Form(None),
    domaine_prioritaire_4: Optional[str] = Form(None),
    domaine_prioritaire_5: Optional[str] = Form(None),
    nb_membres: Optional[int] = Form(None),
    nb_femmes_membres: Optional[int] = Form(None),
    nb_hommes_membres: Optional[int] = Form(None),
    nb_membres_jeunes: Optional[int] = Form(None),
    nb_membres_handicap: Optional[int] = Form(None),
    nb_membres_be: Optional[int] = Form(None),
    nombre_mandats_be: Optional[int] = Form(None),
    duree_mandat_be: Optional[str] = Form(None),
    nb_beneficiaires: Optional[int] = Form(None),
    nb_femmes_beneficiaires: Optional[int] = Form(None),
    nb_jeunes_beneficiaires: Optional[int] = Form(None),
    nb_beneficiaires_handicap: Optional[int] = Form(None),
    organes_gouvernance: Optional[str] = Form(None),
    pays_couverture: Optional[str] = Form(None),
    nb_personnes_engagees: Optional[int] = Form(None),
    nb_cdi: Optional[int] = Form(None),
    nb_cdd: Optional[int] = Form(None),
    date_designation_responsable: Optional[str] = Form(None),
    date_prochaine_designation: Optional[str] = Form(None),
    plan_action_annee_cours: Optional[bool] = Form(None),
    plan_action_annee_cours_details: Optional[str] = Form(None),
    nb_activites: Optional[int] = Form(None),
    date_derniere_activite: Optional[str] = Form(None),
    recommandations: Optional[str] = Form(None),
    recommandations_2: Optional[str] = Form(None),
    axe: Optional[str] = Form(None),
    specialites: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    type_id_int = int(type_id) if type_id and type_id != "" else None
    # Staff utilise toujours son propre CRASC
    if current_user.is_staff and not current_user.is_superuser:
        resolved_crasc_id = current_user.crasc_id
    else:
        resolved_crasc_id = int(crasc_id) if crasc_id and crasc_id != "" else None

    if thumbnail and thumbnail.filename:
        file_extension = thumbnail.filename.split(".")[-1]
        allowed_extensions = ["jpg", "jpeg", "png", "webp"]
        if file_extension.lower() not in allowed_extensions:
            raise HTTPException(
                status_code=400,
                detail={"type": "validation_error", "errors": [{"field": "thumbnail", "message": f"Format invalide. Formats valides: {allowed_extensions}."}]}
            )
        filename = f"{uuid.uuid4()}.{file_extension}"
        file_path = os.path.join(settings.UPLOAD_DIR, filename)
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(thumbnail.file, buffer)
        saved_path = filename
    else:
        saved_path = "default.png"
    saved_document_formalisation_path = save_formalisation_file(document_formalisation_file)
    saved_plan_action_document_path = save_supporting_document(
        plan_action_document_file,
        "plan_action_document_file",
        "osc-justificatifs/plan-action",
    )
    saved_rapports_annuels_document_path = save_supporting_document(
        rapports_annuels_document_file,
        "rapports_annuels_document_file",
        "osc-justificatifs/rapports-annuels",
    )
    saved_adhesion_crasc_document_path = save_supporting_document(
        adhesion_crasc_document_file,
        "adhesion_crasc_document_file",
        "osc-justificatifs/adhesion-crasc",
    )

    resolved_adhesion_crasc = _adhesion_crasc_to_bool(adhesion_crasc_statut, adhesion_crasc)

    db_osc = Osc(
        name=name, sigle=sigle, description=description, thumbnail_path=saved_path,
        type_id=type_id_int, crasc_id=resolved_crasc_id,
        email=email, phone=phone,
        contact_president=contact_president, contact_osc=contact_osc,
        contact_1=contact_1, contact_2=contact_2,
        region_nom=region_nom, departement=departement,
        sous_prefecture=sous_prefecture, ville=ville, origine_organisation=origine_organisation, address=address,
        latitude=latitude, longitude=longitude,
        type_document_formalisation=type_document_formalisation,
        document_formalisation_path=saved_document_formalisation_path,
        existence_siege=existence_siege,
        manuel_procedures=manuel_procedures,
        plan_action=plan_action,
        plan_action_document_path=saved_plan_action_document_path,
        rapports_annuels=rapports_annuels,
        rapports_annuels_document_path=saved_rapports_annuels_document_path,
        adhesion_crasc=resolved_adhesion_crasc,
        adhesion_crasc_statut=adhesion_crasc_statut,
        adhesion_crasc_document_path=saved_adhesion_crasc_document_path,
        niveau_regroupement=niveau_regroupement,
        categorie=categorie,
        domaine_prioritaire=domaine_prioritaire,
        domaine_prioritaire_2=domaine_prioritaire_2,
        domaine_prioritaire_3=domaine_prioritaire_3,
        domaine_prioritaire_4=domaine_prioritaire_4,
        domaine_prioritaire_5=domaine_prioritaire_5,
        nb_membres=nb_membres,
        nb_femmes_membres=nb_femmes_membres,
        nb_hommes_membres=nb_hommes_membres,
        nb_membres_jeunes=nb_membres_jeunes,
        nb_membres_handicap=nb_membres_handicap,
        nb_membres_be=nb_membres_be,
        nombre_mandats_be=nombre_mandats_be,
        duree_mandat_be=duree_mandat_be,
        nb_beneficiaires=nb_beneficiaires,
        nb_femmes_beneficiaires=nb_femmes_beneficiaires,
        nb_jeunes_beneficiaires=nb_jeunes_beneficiaires,
        nb_beneficiaires_handicap=nb_beneficiaires_handicap,
        organes_gouvernance=organes_gouvernance,
        pays_couverture=pays_couverture,
        nb_personnes_engagees=nb_personnes_engagees,
        nb_cdi=nb_cdi,
        nb_cdd=nb_cdd,
        date_designation_responsable=date_designation_responsable,
        date_prochaine_designation=date_prochaine_designation,
        plan_action_annee_cours=plan_action_annee_cours,
        plan_action_annee_cours_details=plan_action_annee_cours_details,
        nb_activites=nb_activites,
        date_derniere_activite=date_derniere_activite,
        recommandations=recommandations,
        recommandations_2=recommandations_2,
        axe=axe, specialites=specialites,
        # Créée par un admin : publiée directement, sans passer par /admin/moderation.
        statut_publication="publie",
    )
    result = await db.execute(select(Osc).where(Osc.name == db_osc.name))
    if result.scalars().first():
        raise HTTPException(
            status_code=409,
            detail={"type": "duplicate_error", "errors": [{"field": "name", "message": "Une OSC avec ce nom existe déjà."}]}
        )
    try:
        osc_create = Osc(**db_osc.model_dump())
        # Deux noms distincts peuvent produire le même slug : garantir l'unicité
        base_slug = osc_create.slug or slugify.slugify(db_osc.name)[:95]
        candidate_slug = base_slug
        counter = 1
        while True:
            existing_slug = await db.execute(select(Osc).where(Osc.slug == candidate_slug))
            if not existing_slug.scalars().first():
                break
            candidate_slug = f"{base_slug}-{counter}"
            counter += 1
        osc_create.slug = candidate_slug
        db.add(osc_create)
        await db.flush()
        # Comme à la validation d'une adhésion : pôle (1er domaine), région et CRASC
        await rattacher_osc(db, osc_create)
        await db.commit()
        await db.refresh(osc_create)
        return osc_create
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail={"type": "database_error", "errors": [{"field": "database", "message": str(e)}]})


@crasc_router.get("/osc/admin/en-attente", response_model=List[OscReadDetail], status_code=status.HTTP_200_OK)
async def list_osc_en_attente(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Liste toutes les OSC en attente de validation (staff only)."""
    query = select(Osc).where(Osc.statut_publication == "en_attente").options(
        selectinload(Osc.type), selectinload(Osc.crasc), selectinload(Osc.news_items), selectinload(Osc.poles)
    ).order_by(Osc.created_at.asc())
    if not current_user.is_superuser:
        query = query.where(Osc.crasc_id == current_user.crasc_id)
    result = await db.execute(query)
    return result.scalars().all()


@crasc_router.patch("/osc/admin/publier-en-attente", status_code=status.HTTP_200_OK)
async def publier_osc_en_attente(
    ids: Optional[str] = Query(
        None,
        description="IDs d'OSC séparés par des virgules. Vide = toutes les OSC en attente.",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """
    Publie plusieurs OSC en attente en une seule fois (rattrapage).

    Les OSC concernées passent en statut_publication="publie" et is_visible=True
    afin d'apparaître réellement dans l'annuaire public. Les OSC déjà publiées
    ou explicitement rejetées ne sont jamais touchées.
    """
    query = select(Osc).where(Osc.statut_publication == "en_attente")
    if not current_user.is_superuser:
        query = query.where(Osc.crasc_id == current_user.crasc_id)

    if ids:
        try:
            id_list = [int(value) for value in ids.split(",") if value.strip()]
        except ValueError:
            raise HTTPException(status_code=400, detail="Paramètre 'ids' invalide.")
        if not id_list:
            raise HTTPException(status_code=400, detail="Aucun identifiant fourni.")
        query = query.where(Osc.id.in_(id_list))

    oscs = (await db.execute(query)).scalars().all()
    for osc in oscs:
        osc.statut_publication = "publie"
        osc.is_visible = True
    await db.commit()

    return {
        "published": len(oscs),
        "ids": [osc.id for osc in oscs],
        "names": [osc.name for osc in oscs],
    }


@crasc_router.patch("/osc/{osc_slug}/valider", response_model=OscReadDetail, status_code=status.HTTP_200_OK)
async def valider_osc(
    osc_slug: str,
    action: str = Query(..., description="publie ou rejete"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Approuver ou rejeter une OSC (staff only)."""
    if action not in ("publie", "rejete"):
        raise HTTPException(status_code=400, detail="Action invalide. Utilisez 'publie' ou 'rejete'.")
    result = await db.execute(
        select(Osc).where(Osc.slug == osc_slug).options(
            selectinload(Osc.type), selectinload(Osc.crasc), selectinload(Osc.news_items), selectinload(Osc.poles)
        )
    )
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée.")
    osc.statut_publication = action
    if action == "publie":
        # Sans is_visible, l'OSC resterait absente de l'annuaire malgré la publication
        osc.is_visible = True
    await db.commit()
    await db.refresh(osc)
    return osc


# Catégories d'organisation (OdF, OdJ, OPSH, mixte) : voir app/services/osc_etiquettes.py

# Colonnes balayées par la recherche libre.
COLONNES_RECHERCHE_OSC = (
    "name", "sigle", "description", "region_nom", "departement", "sous_prefecture",
    "ville", "categorie", "secteurs_activites", "savoir_faire", "populations_cibles",
    "numero_recepisse", "nom_president", "reseau_appartenance",
    "domaine_prioritaire", "domaine_prioritaire_2", "domaine_prioritaire_3",
    "domaine_prioritaire_4", "domaine_prioritaire_5",
)

COLONNES_DOMAINES_OSC = (
    "secteurs_activites", "domaine_prioritaire", "domaine_prioritaire_2",
    "domaine_prioritaire_3", "domaine_prioritaire_4", "domaine_prioritaire_5",
)

# Tri : tous les champs du questionnaire (et dates de la fiche). Les chemins de
# fichiers, coordonnées et champs techniques sont exclus.
_COLONNES_NON_TRIABLES = {
    "id", "slug", "thumbnail_path", "type_id", "crasc_id", "region_id", "latitude", "longitude",
    "document_formalisation_path", "plan_action_document_path", "rapports_annuels_document_path",
    "adhesion_crasc_document_path", "is_visible", "statut_publication",
}
TRI_OSC = {
    colonne.name: getattr(Osc, colonne.name)
    for colonne in Osc.__table__.columns
    if colonne.name not in _COLONNES_NON_TRIABLES
}
# Tris calculés (hors colonnes)
TRIS_SPECIAUX = ("document_formalisation", "score_autoevaluation")


def _filtre_categorie(valeur: str):
    """Accepte le code interne, le libellé complet ou le sigle (OdJ, OdF, OPSH)."""
    return filtre_categorie(Osc.categorie, valeur)


def _filtre_annee_creation(annee: str):
    """`date_creation` est une chaîne libre : AAAA-MM-JJ, JJ/MM/AAAA ou AAAA."""
    annee = annee.strip()
    return or_(Osc.date_creation.like(f"{annee}%"), Osc.date_creation.like(f"%{annee}"))


# Mots ignorés dans la recherche libre (« femmes de Yopougon » = femmes + yopougon)
MOTS_VIDES = {"de", "des", "du", "la", "le", "les", "l", "d", "et", "a", "au", "aux", "en", "un", "une", "pour", "sur"}


def _condition_recherche_osc(search: str):
    """
    Recherche libre : **chaque mot** doit figurer dans la fiche (nom, sigle,
    description, localisation, thématiques…), dans n'importe quel ordre, sans
    tenir compte de la casse ni des accents.

    Seuls les sigles et libellés explicites de catégorie (OdF, OdJ, OPSH,
    « organisation de femmes »…) et « faîtière » renvoient aussi à la
    catégorie : un simple mot comme « femmes » reste un mot du texte. Avant,
    « femmes dynamiques » ramenait toutes les organisations de femmes (le mot
    « femme » valait catégorie OdF), même sans « dynamique » dans leur fiche.
    """
    colonnes = [getattr(Osc, nom) for nom in COLONNES_RECHERCHE_OSC]
    terme = normaliser(search)

    # Expression complète désignant une catégorie (« organisation de femmes », « OPSH »…)
    categories_expression = [
        code for code, ecritures in CATEGORIE_SYNONYMES.items()
        if terme in {normaliser(e) for e in ecritures}
    ]
    if categories_expression or terme in TERMES_FAITIERE:
        options = [_filtre_categorie(code) for code in categories_expression]
        if terme in TERMES_FAITIERE:
            options.append(filtre_faitiere(Osc.niveau_regroupement))
        return or_(*options, *[contient(c, search) for c in colonnes])

    mots = [m for m in terme.split() if m not in MOTS_VIDES] or terme.split()
    conditions_mots = []
    for mot in mots:
        options = [contient(c, mot) for c in colonnes]
        # Sigle de catégorie utilisé comme mot (« odf yopougon »)
        for code, ecritures in CATEGORIE_SYNONYMES.items():
            if mot in {normaliser(e) for e in ecritures if " " not in normaliser(e)}:
                options.append(_filtre_categorie(code))
        if mot in TERMES_FAITIERE:
            options.append(filtre_faitiere(Osc.niveau_regroupement))
        conditions_mots.append(or_(*options))
    return and_(*conditions_mots)


def _filtres_osc_annuaire(
    *,
    type_id, region_id, search, region_nom, departement, sous_prefecture,
    domaine_activite, categorie, type_document_formalisation, has_document_formalisation,
    existence_siege, manuel_procedures, plan_action, rapports_annuels,
    adhesion_crasc_statut, niveau_regroupement, niveau_couverture,
    annee_creation, score_min, score_max, faitiere=None, pole_id=None,
) -> list:
    """Construit la liste des conditions SQL communes au comptage et à la page."""
    filters = []
    if type_id:
        filters.append(Osc.type_id == type_id)
    if pole_id:
        # Pôle de concertation : table de liaison osc_pole
        filters.append(Osc.poles.any(PoleConcertation.id == pole_id))
    if region_id:
        filters.append(Osc.region_id == region_id)
    if search and search.strip():
        filters.append(_condition_recherche_osc(search))
    if region_nom:
        filters.append(contient(Osc.region_nom, region_nom))
    if departement:
        filters.append(contient(Osc.departement, departement))
    if sous_prefecture:
        filters.append(contient(Osc.sous_prefecture, sous_prefecture))
    if domaine_activite:
        filters.append(or_(*[contient(getattr(Osc, nom), domaine_activite) for nom in COLONNES_DOMAINES_OSC]))
    if categorie:
        filters.append(_filtre_categorie(categorie))
    if type_document_formalisation:
        filters.append(Osc.type_document_formalisation == type_document_formalisation)
    if has_document_formalisation is True:
        filters.append(Osc.document_formalisation_path.is_not(None))
    elif has_document_formalisation is False:
        filters.append(Osc.document_formalisation_path.is_(None))
    # Critères du barème : « non » recouvre aussi les fiches non renseignées.
    for valeur, colonne in (
        (existence_siege, Osc.existence_siege),
        (manuel_procedures, Osc.manuel_procedures),
        (plan_action, Osc.plan_action),
        (rapports_annuels, Osc.rapports_annuels),
    ):
        if valeur is True:
            filters.append(colonne == True)  # noqa: E712
        elif valeur is False:
            filters.append(or_(colonne == False, colonne.is_(None)))  # noqa: E712
    if adhesion_crasc_statut:
        if adhesion_crasc_statut == "oui":
            filters.append(or_(Osc.adhesion_crasc_statut == "oui", and_(Osc.adhesion_crasc_statut.is_(None), Osc.adhesion_crasc == True)))  # noqa: E712
        else:
            filters.append(Osc.adhesion_crasc_statut == adhesion_crasc_statut)
    if niveau_regroupement:
        filters.append(egal(Osc.niveau_regroupement, niveau_regroupement))
    if faitiere is True:
        filters.append(filtre_faitiere(Osc.niveau_regroupement))
    elif faitiere is False:
        filters.append(or_(~filtre_faitiere(Osc.niveau_regroupement), Osc.niveau_regroupement.is_(None)))
    if niveau_couverture:
        filters.append(egal(Osc.niveau_couverture, niveau_couverture))
    if annee_creation:
        filters.append(_filtre_annee_creation(annee_creation))
    if score_min is not None:
        filters.append(expression_score_sql(Osc) >= score_min)
    if score_max is not None:
        filters.append(expression_score_sql(Osc) <= score_max)
    return filters


@crasc_router.get("/osc", response_model=PaginatedResponse[OscReadDetail], status_code=status.HTTP_200_OK)
async def get_all_osc(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    type_id: Optional[int] = Query(None),
    crasc_id: Optional[int] = Query(None),
    region_id: Optional[int] = Query(None),
    search: Optional[str] = Query(None),
    region_nom: Optional[str] = Query(None),
    departement: Optional[str] = Query(None),
    sous_prefecture: Optional[str] = Query(None),
    domaine_activite: Optional[str] = Query(None),
    categorie: Optional[str] = Query(None),
    type_document_formalisation: Optional[str] = Query(None),
    has_document_formalisation: Optional[bool] = Query(None),
    existence_siege: Optional[bool] = Query(None),
    manuel_procedures: Optional[bool] = Query(None),
    plan_action: Optional[bool] = Query(None),
    rapports_annuels: Optional[bool] = Query(None),
    adhesion_crasc_statut: Optional[Literal["oui", "non", "en_cours"]] = Query(None),
    niveau_regroupement: Optional[str] = Query(None),
    niveau_couverture: Optional[str] = Query(None),
    annee_creation: Optional[str] = Query(None),
    score_min: Optional[int] = Query(None, ge=0, le=20),
    score_max: Optional[int] = Query(None, ge=0, le=20),
    faitiere: Optional[bool] = Query(None, description="Organisations faîtières (réseau, fédération, plateforme, confédération)"),
    pole_id: Optional[int] = Query(None, description="Pôle de concertation auquel l'OSC est rattachée"),
    sort_by: str = Query("name", description="Champ du questionnaire, document_formalisation ou score_autoevaluation"),
    sort_order: Literal["asc", "desc"] = Query("asc"),
    inclure_non_publiees: bool = Query(
        False,
        description="Back-office (rédaction) : inclure les OSC pas encore mises en ligne, pour les associer à un contenu",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    filters = _filtres_osc_annuaire(
        type_id=type_id, region_id=region_id, search=search,
        region_nom=region_nom, departement=departement, sous_prefecture=sous_prefecture,
        domaine_activite=domaine_activite, categorie=categorie,
        type_document_formalisation=type_document_formalisation,
        has_document_formalisation=has_document_formalisation,
        existence_siege=existence_siege, manuel_procedures=manuel_procedures,
        plan_action=plan_action, rapports_annuels=rapports_annuels,
        adhesion_crasc_statut=adhesion_crasc_statut,
        niveau_regroupement=niveau_regroupement, niveau_couverture=niveau_couverture,
        annee_creation=annee_creation, score_min=score_min, score_max=score_max,
        faitiere=faitiere, pole_id=pole_id,
    )
    if sort_by not in TRI_OSC and sort_by not in TRIS_SPECIAUX:
        raise HTTPException(status_code=422, detail=f"Tri impossible sur « {sort_by} ».")

    # Un admin CRASC (ou un rédacteur CRASC) ne voit que les OSCs de son CRASC
    if current_user and not current_user.is_superuser and current_user.crasc_id and (
        current_user.is_staff or current_user.is_redacteur
    ):
        filters.append(Osc.crasc_id == current_user.crasc_id)
    elif current_user and current_user.is_staff and not current_user.is_superuser:
        filters.append(Osc.crasc_id == current_user.crasc_id)
    elif crasc_id:
        filters.append(Osc.crasc_id == crasc_id)

    # Seules les OSCs publiées et visibles sont comptées (identique partout),
    # sauf pour associer une OSC à un contenu depuis le back-office
    redaction = current_user and (current_user.is_superuser or current_user.is_staff or current_user.is_redacteur)
    if not (inclure_non_publiees and redaction):
        filters.append(Osc.is_visible == True)
        filters.append(Osc.statut_publication == "publie")

    count_query = select(func.count()).select_from(Osc).where(*filters)
    total = (await db.execute(count_query)).scalar()

    offset = (page - 1) * size
    query = select(Osc).options(
        selectinload(Osc.type), selectinload(Osc.crasc), selectinload(Osc.news_items), selectinload(Osc.poles)
    ).where(*filters)

    descendant = sort_order == "desc"
    if sort_by == "document_formalisation":
        # « asc » = les OSC avec justificatif d'abord.
        sans_justificatif = Osc.document_formalisation_path.is_(None)
        colonne_tri = sans_justificatif.desc() if descendant else sans_justificatif.asc()
    elif sort_by == "score_autoevaluation":
        score = expression_score_sql(Osc)
        colonne_tri = score.desc() if descendant else score.asc()
    else:
        colonne = TRI_OSC[sort_by]
        colonne_tri = colonne.desc().nulls_last() if descendant else colonne.asc().nulls_last()
    query = query.order_by(colonne_tri, Osc.name.asc()).offset(offset).limit(size)

    result = await db.execute(query)
    items = result.scalars().all()

    return PaginatedResponse(
        items=[_sans_contact_president(osc, current_user) for osc in items],
        total=total, page=page, size=size, pages=-(-total // size),
    )


# Colonnes de l'export : (en-tête, extracteur, largeur)
def _valeur_poles(osc) -> str:
    return " · ".join(sorted(p.name for p in (osc.poles or []))) if osc.poles else ""


def _oui_non(valeur) -> str:
    return "" if valeur is None else ("Oui" if valeur else "Non")


ORIGINES_OSC = {"cote_ivoire": "Côte d'Ivoire", "etranger": "À l'étranger"}


def _valeur_excel(valeur):
    """Retire les caractères de contrôle qu'Excel refuse (copier-coller des formulaires)."""
    return ILLEGAL_CHARACTERS_RE.sub("", valeur) if isinstance(valeur, str) else valeur


COLONNES_EXPORT_OSC = [
    ("Nom de l'organisation", lambda o: o.name, 42),
    ("Sigle", lambda o: o.sigle, 16),
    ("Type d'OSC", lambda o: o.type.name if o.type else "", 26),
    ("CRASC", lambda o: o.crasc.name if o.crasc else "", 18),
    ("Pôles de concertation", _valeur_poles, 34),
    ("Catégorie", lambda o: o.categorie, 24),
    ("Niveau de regroupement", lambda o: o.niveau_regroupement, 20),
    ("Région", lambda o: o.region_nom, 20),
    ("Département", lambda o: o.departement, 20),
    ("Sous-préfecture", lambda o: o.sous_prefecture, 20),
    ("Ville", lambda o: o.ville, 18),
    ("Lieu de naissance de l'OSC", lambda o: ORIGINES_OSC.get(o.origine_organisation, o.origine_organisation), 20),
    ("Email", lambda o: o.email, 30),
    ("Téléphone", lambda o: o.phone, 18),
    ("Contact président", lambda o: o.contact_president, 18),
    ("Contact OSC", lambda o: o.contact_osc, 18),
    ("Site web", lambda o: o.website, 28),
    ("Date de création", lambda o: o.date_creation, 16),
    ("N° récépissé", lambda o: o.numero_recepisse, 20),
    ("Document de formalisation", lambda o: o.type_document_formalisation, 24),
    ("Justificatif fourni", lambda o: _oui_non(bool(o.document_formalisation_path)), 16),
    ("Domaine prioritaire", lambda o: o.domaine_prioritaire, 28),
    ("Domaine 2", lambda o: o.domaine_prioritaire_2, 24),
    ("Domaine 3", lambda o: o.domaine_prioritaire_3, 24),
    ("Domaine 4", lambda o: o.domaine_prioritaire_4, 24),
    ("Domaine 5", lambda o: o.domaine_prioritaire_5, 24),
    ("Zone de couverture", lambda o: o.zone_couverture, 22),
    ("Niveau de couverture", lambda o: o.niveau_couverture, 20),
    ("Pays couverts hors Côte d'Ivoire", lambda o: o.pays_couverture, 26),
    ("Siège", lambda o: _oui_non(o.existence_siege), 10),
    ("Manuel de procédures", lambda o: _oui_non(o.manuel_procedures), 18),
    ("Plan d'action", lambda o: _oui_non(o.plan_action), 14),
    ("Plan d'action de l'année en cours", lambda o: _oui_non(o.plan_action_annee_cours), 18),
    ("Activités et initiatives à venir", lambda o: o.plan_action_annee_cours_details, 40),
    ("Rapports annuels", lambda o: _oui_non(o.rapports_annuels), 16),
    ("Adhésion CRASC", lambda o: o.adhesion_crasc_statut, 16),
    ("Nombre de membres", lambda o: o.nb_membres, 16),
    ("Dont femmes", lambda o: o.nb_femmes_membres, 12),
    ("Dont hommes", lambda o: o.nb_hommes_membres, 12),
    ("Dont jeunes", lambda o: o.nb_membres_jeunes, 12),
    ("Dont en situation de handicap", lambda o: o.nb_membres_handicap, 16),
    ("Membres du bureau exécutif", lambda o: o.nb_membres_be, 16),
    ("Organes de gouvernance", lambda o: o.organes_gouvernance, 40),
    ("Nombre de mandats du BE ou DE", lambda o: o.nombre_mandats_be, 16),
    ("Durée du mandat du BE ou DE", lambda o: o.duree_mandat_be, 16),
    ("Personnes engagées", lambda o: o.nb_personnes_engagees, 16),
    ("CDI", lambda o: o.nb_cdi, 8),
    ("CDD", lambda o: o.nb_cdd, 8),
    ("Bénéficiaires", lambda o: o.nb_beneficiaires, 14),
    ("Femmes bénéficiaires", lambda o: o.nb_femmes_beneficiaires, 14),
    ("Jeunes bénéficiaires", lambda o: o.nb_jeunes_beneficiaires, 14),
    ("Bénéficiaires en situation de handicap", lambda o: o.nb_beneficiaires_handicap, 18),
    ("Activités réalisées", lambda o: o.nb_activites, 14),
    ("Dernière activité", lambda o: o.date_derniere_activite, 16),
    ("Budget annuel (FCFA)", lambda o: o.budget_annuel, 18),
    ("Types de financement", lambda o: o.type_financement, 26),
    ("Président(e)", lambda o: o.nom_president, 24),
    ("Sexe du président", lambda o: o.sexe_president, 14),
    ("Désignation du responsable actuel", lambda o: o.date_designation_responsable, 18),
    ("Prochaine désignation", lambda o: o.date_prochaine_designation, 18),
    ("Recommandation 1", lambda o: o.recommandations, 40),
    ("Recommandation 2", lambda o: o.recommandations_2, 40),
    ("Publiée", lambda o: _oui_non(o.statut_publication == "publie" and o.is_visible), 10),
]


@crasc_router.get("/osc/export")
async def exporter_osc(
    type_id: Optional[int] = Query(None),
    crasc_id: Optional[int] = Query(None),
    region_id: Optional[int] = Query(None),
    pole_id: Optional[int] = Query(None),
    search: Optional[str] = Query(None),
    region_nom: Optional[str] = Query(None),
    departement: Optional[str] = Query(None),
    sous_prefecture: Optional[str] = Query(None),
    domaine_activite: Optional[str] = Query(None),
    categorie: Optional[str] = Query(None),
    type_document_formalisation: Optional[str] = Query(None),
    has_document_formalisation: Optional[bool] = Query(None),
    existence_siege: Optional[bool] = Query(None),
    manuel_procedures: Optional[bool] = Query(None),
    plan_action: Optional[bool] = Query(None),
    rapports_annuels: Optional[bool] = Query(None),
    adhesion_crasc_statut: Optional[Literal["oui", "non", "en_cours"]] = Query(None),
    niveau_regroupement: Optional[str] = Query(None),
    niveau_couverture: Optional[str] = Query(None),
    annee_creation: Optional[str] = Query(None),
    score_min: Optional[int] = Query(None, ge=0, le=20),
    score_max: Optional[int] = Query(None, ge=0, le=20),
    faitiere: Optional[bool] = Query(None),
    inclure_non_publiees: bool = Query(
        True,
        description="Inclure les fiches pas encore mises en ligne (export de la base complète)",
    ),
    sort_by: str = Query("name"),
    sort_order: Literal["asc", "desc"] = Query("asc"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """Annuaire des OSC au format Excel, avec les filtres et le tri de la liste.

    Les mêmes critères que la page de consultation sont acceptés : le fichier
    exporté correspond exactement à ce que l'administrateur a sous les yeux.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    filters = _filtres_osc_annuaire(
        type_id=type_id, region_id=region_id, search=search,
        region_nom=region_nom, departement=departement, sous_prefecture=sous_prefecture,
        domaine_activite=domaine_activite, categorie=categorie,
        type_document_formalisation=type_document_formalisation,
        has_document_formalisation=has_document_formalisation,
        existence_siege=existence_siege, manuel_procedures=manuel_procedures,
        plan_action=plan_action, rapports_annuels=rapports_annuels,
        adhesion_crasc_statut=adhesion_crasc_statut,
        niveau_regroupement=niveau_regroupement, niveau_couverture=niveau_couverture,
        annee_creation=annee_creation, score_min=score_min, score_max=score_max,
        faitiere=faitiere, pole_id=pole_id,
    )
    if sort_by not in TRI_OSC and sort_by not in TRIS_SPECIAUX:
        raise HTTPException(status_code=422, detail=f"Tri impossible sur « {sort_by} ».")

    # Un admin CRASC n'exporte que les OSC de son CRASC
    if not current_user.is_superuser and current_user.crasc_id:
        filters.append(Osc.crasc_id == current_user.crasc_id)
    elif crasc_id:
        filters.append(Osc.crasc_id == crasc_id)

    # Par défaut l'export couvre toute la base ; décocher l'option le restreint
    # à ce que le public voit, comme la liste de consultation.
    if not inclure_non_publiees:
        filters.append(Osc.is_visible == True)  # noqa: E712
        filters.append(Osc.statut_publication == "publie")

    query = select(Osc).options(
        selectinload(Osc.type), selectinload(Osc.crasc), selectinload(Osc.poles)
    ).where(*filters)

    descendant = sort_order == "desc"
    if sort_by == "document_formalisation":
        sans_justificatif = Osc.document_formalisation_path.is_(None)
        colonne_tri = sans_justificatif.desc() if descendant else sans_justificatif.asc()
    elif sort_by == "score_autoevaluation":
        score = expression_score_sql(Osc)
        colonne_tri = score.desc() if descendant else score.asc()
    else:
        colonne = TRI_OSC[sort_by]
        colonne_tri = colonne.desc().nulls_last() if descendant else colonne.asc().nulls_last()

    result = await db.execute(query.order_by(colonne_tri, Osc.name.asc()))
    oscs = result.scalars().unique().all()

    classeur = Workbook()
    feuille = classeur.active
    feuille.title = "Annuaire des OSC"
    feuille.append([entete for entete, _, _ in COLONNES_EXPORT_OSC])
    entete_fond = PatternFill("solid", fgColor="E05017")
    for cellule in feuille[1]:
        cellule.font = Font(bold=True, color="FFFFFF")
        cellule.fill = entete_fond
        cellule.alignment = Alignment(vertical="center", wrap_text=True)
    feuille.row_dimensions[1].height = 30

    for osc in oscs:
        feuille.append([_valeur_excel(extraire(osc)) for _, extraire, _ in COLONNES_EXPORT_OSC])
        # Une saisie qui commence par « = » reste du texte, jamais une formule
        for cellule in feuille[feuille.max_row]:
            if cellule.data_type == "f":
                cellule.data_type = "s"

    for index, (_, _, largeur) in enumerate(COLONNES_EXPORT_OSC, start=1):
        feuille.column_dimensions[get_column_letter(index)].width = largeur
    # En-têtes figées : la lecture d'un fichier de plusieurs milliers de lignes
    # devient impossible si les titres de colonnes défilent.
    feuille.freeze_panes = "A2"
    feuille.auto_filter.ref = feuille.dimensions

    tampon = io.BytesIO()
    classeur.save(tampon)

    await journaliser(
        db, current_user, action="export_osc", cible_type="osc",
        details=f"{len(oscs)} OSC exportée(s)",
    )

    horodatage = datetime.now().strftime("%Y%m%d-%H%M")
    return Response(
        content=tampon.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="annuaire-osc-{horodatage}.xlsx"'},
    )


@crasc_router.get("/osc/{osc_slug}/historique", status_code=status.HTTP_200_OK)
async def historique_osc(
    osc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
):
    """
    Fiche de suivi d'une OSC pour le back-office :

    - **publications** : ses actualités et les activités annoncées en son nom ;
    - **bonnes_pratiques** : chaque élément du barème, son état, depuis quand,
      et le signalement « manquant » ou « non mis à jour » ;
    - **notation** : le barème sur 20 points et le score de dynamisme.
    """
    osc = (await db.execute(select(Osc).where(Osc.slug == osc_slug))).scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée")
    if not current_user.is_superuser and current_user.crasc_id and osc.crasc_id != current_user.crasc_id:
        raise HTTPException(status_code=403, detail="Cette OSC n'est pas rattachée à votre CRASC.")

    pratiques = await osc_historique.bonnes_pratiques(db, osc)
    return {
        "osc": {"id": osc.id, "nom": osc.name, "slug": osc.slug},
        "publications": await osc_historique.publications(db, osc),
        "bonnes_pratiques": pratiques,
        "a_signaler": [p["libelle"] for p in pratiques if p["signalement"]],
        "notation": {
            "bareme": {
                # `score_autoevaluation` est calculé par le schéma de lecture ;
                # ici on part du modèle, donc on appelle le service directement.
                "score": calculer_score_autoevaluation(
                    osc.type_document_formalisation, osc.existence_siege, osc.manuel_procedures,
                    osc.plan_action, osc.rapports_annuels, osc.adhesion_crasc, osc.adhesion_crasc_statut,
                ),
                "maximum": 20,
            },
            "dynamisme": await osc_dynamisme.calculer(db, osc),
        },
    }


# ── Formulaire OCD : diagnostic des capacités organisationnelles ──────────

class EvaluationOcdEcriture(PydanticBaseModel):
    """Saisie ou mise à jour d'un diagnostic OCD."""

    reponses: dict = PydanticFieldOcd(default_factory=dict)
    commentaire: Optional[str] = None
    recommandations: Optional[str] = None
    date_evaluation: Optional[datetime] = None
    statut: Literal["brouillon", "validee"] = "brouillon"


def _evaluation_lue(evaluation: OscEvaluationOcd) -> dict:
    reponses = json.loads(evaluation.reponses) if evaluation.reponses else {}
    return {
        "id": evaluation.id,
        "osc_id": evaluation.osc_id,
        "statut": evaluation.statut,
        "date_evaluation": evaluation.date_evaluation,
        "reponses": reponses,
        "commentaire": evaluation.commentaire,
        "recommandations": evaluation.recommandations,
        "evaluateur_nom": evaluation.evaluateur_nom,
        "created_at": evaluation.created_at,
        "updated_at": evaluation.updated_at,
        "restitution": osc_ocd.restitution(reponses),
    }


async def _osc_du_compte(db: AsyncSession, osc_slug: str, current_user: User) -> Osc:
    osc = (await db.execute(select(Osc).where(Osc.slug == osc_slug))).scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée")
    if not current_user.is_superuser and current_user.crasc_id and osc.crasc_id != current_user.crasc_id:
        raise HTTPException(status_code=403, detail="Cette OSC n'est pas rattachée à votre CRASC.")
    return osc


@crasc_router.get("/osc/ocd/referentiel", status_code=status.HTTP_200_OK)
async def referentiel_ocd() -> dict:
    """Les six domaines, leurs trente questions, l'échelle de cotation et les niveaux."""
    return {
        "domaines": osc_ocd.REFERENTIEL,
        "echelle": osc_ocd.ECHELLE,
        "niveaux": osc_ocd.NIVEAUX,
        "questions": osc_ocd.TOTAL_QUESTIONS,
        "score_maximum": osc_ocd.SCORE_MAXIMUM,
    }


@crasc_router.get("/osc/{osc_slug}/ocd", status_code=status.HTTP_200_OK)
async def lister_evaluations_ocd(
    osc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
) -> List[dict]:
    """Diagnostics OCD de l'OSC, du plus récent au plus ancien."""
    osc = await _osc_du_compte(db, osc_slug, current_user)
    evaluations = (await db.execute(
        select(OscEvaluationOcd).where(OscEvaluationOcd.osc_id == osc.id)
        .order_by(OscEvaluationOcd.created_at.desc())
    )).scalars().all()
    return [_evaluation_lue(e) for e in evaluations]


@crasc_router.post("/osc/{osc_slug}/ocd", status_code=status.HTTP_201_CREATED)
async def creer_evaluation_ocd(
    osc_slug: str,
    payload: EvaluationOcdEcriture,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
) -> dict:
    """Enregistre un nouveau diagnostic OCD pour l'OSC."""
    osc = await _osc_du_compte(db, osc_slug, current_user)
    reponses = osc_ocd.nettoyer_reponses(payload.reponses)
    resultat = osc_ocd.restitution(reponses)
    evaluation = OscEvaluationOcd(
        osc_id=osc.id,
        statut=payload.statut,
        date_evaluation=payload.date_evaluation or datetime.now(timezone.utc),
        reponses=json.dumps(reponses, ensure_ascii=False),
        score=resultat["score"],
        pourcentage=resultat["pourcentage"],
        commentaire=(payload.commentaire or "").strip() or None,
        recommandations=(payload.recommandations or "").strip() or None,
        evaluateur_id=current_user.id,
        evaluateur_nom=current_user.full_name or current_user.email,
    )
    db.add(evaluation)
    await db.commit()
    await db.refresh(evaluation)
    await journaliser(
        db, current_user, action="osc_evaluation_ocd",
        cible_type="osc", cible_id=str(osc.id), cible_libelle=osc.name,
        details=f"{resultat['score']}/{resultat['maximum']} — {resultat['niveau']['libelle']}",
    )
    return _evaluation_lue(evaluation)


@crasc_router.patch("/osc/ocd/{evaluation_id}", status_code=status.HTTP_200_OK)
async def modifier_evaluation_ocd(
    evaluation_id: int,
    payload: EvaluationOcdEcriture,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
) -> dict:
    """Reprend un diagnostic : réponses, commentaire, recommandations, état."""
    evaluation = await db.get(OscEvaluationOcd, evaluation_id)
    if not evaluation:
        raise HTTPException(status_code=404, detail="Évaluation introuvable.")
    osc = await db.get(Osc, evaluation.osc_id)
    if osc and not current_user.is_superuser and current_user.crasc_id and osc.crasc_id != current_user.crasc_id:
        raise HTTPException(status_code=403, detail="Cette OSC n'est pas rattachée à votre CRASC.")

    reponses = osc_ocd.nettoyer_reponses(payload.reponses)
    resultat = osc_ocd.restitution(reponses)
    evaluation.reponses = json.dumps(reponses, ensure_ascii=False)
    evaluation.score = resultat["score"]
    evaluation.pourcentage = resultat["pourcentage"]
    evaluation.statut = payload.statut
    evaluation.commentaire = (payload.commentaire or "").strip() or None
    evaluation.recommandations = (payload.recommandations or "").strip() or None
    if payload.date_evaluation:
        evaluation.date_evaluation = payload.date_evaluation
    evaluation.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(evaluation)
    return _evaluation_lue(evaluation)


@crasc_router.delete("/osc/ocd/{evaluation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def supprimer_evaluation_ocd(
    evaluation_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    evaluation = await db.get(OscEvaluationOcd, evaluation_id)
    if not evaluation:
        raise HTTPException(status_code=404, detail="Évaluation introuvable.")
    await db.delete(evaluation)
    await db.commit()
    return None


@crasc_router.get("/osc/filtres", status_code=status.HTTP_200_OK)
async def get_osc_filtres(db: AsyncSession = Depends(get_db)):
    """
    Valeurs réellement présentes dans l'annuaire, pour alimenter les listes
    déroulantes de la recherche avancée. Les proposer plutôt que de les faire
    saisir évite les recherches sans résultat dues à une faute de frappe.
    """
    publiees = (Osc.statut_publication == "publie", Osc.is_visible == True)  # noqa: E712

    async def valeurs(colonne) -> List[str]:
        resultat = await db.execute(
            select(colonne).where(*publiees, colonne.is_not(None), func.btrim(colonne) != "").distinct()
        )
        return libelles_uniques(v for (v,) in resultat.all())

    domaines = set()
    for nom in COLONNES_DOMAINES_OSC:
        if nom != "secteurs_activites":
            domaines.update(await valeurs(getattr(Osc, nom)))

    annees = set()
    lignes = (await db.execute(select(Osc.date_creation).where(*publiees, Osc.date_creation.is_not(None)))).all()
    for (date_creation,) in lignes:
        annees.update(re.findall(r"(?:19|20)\d{2}", date_creation or ""))

    types = (await db.execute(select(OscType).order_by(OscType.name))).scalars().all()
    crascs = (await db.execute(select(Crasc).order_by(Crasc.name))).scalars().all()

    return {
        "regions": await valeurs(Osc.region_nom),
        "departements": await valeurs(Osc.departement),
        "sous_prefectures": await valeurs(Osc.sous_prefecture),
        "villes": await valeurs(Osc.ville),
        "domaines": libelles_uniques(domaines),
        "niveaux_couverture": await valeurs(Osc.niveau_couverture),
        "niveaux_regroupement": await valeurs(Osc.niveau_regroupement),
        "annees_creation": sorted(annees, reverse=True),
        "types_osc": [{"id": t.id, "name": t.name} for t in types],
        "crascs": [{"id": c.id, "name": c.name} for c in crascs],
        "bareme": BAREME,
        "tranches_couleur": [{**tranche, "hex": COULEUR_HEX[tranche["couleur"]]} for tranche in TRANCHES_COULEUR],
    }


@crasc_router.get("/osc/me", response_model=OscReadDetail, status_code=status.HTTP_200_OK)
async def get_my_osc(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_osc_user),
):
    """Retourne l'OSC du compte utilisateur connecté."""
    query = select(Osc).where(Osc.id == current_user.osc_id).options(
        selectinload(Osc.type), selectinload(Osc.crasc), selectinload(Osc.news_items), selectinload(Osc.poles)
    )
    result = await db.execute(query)
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC introuvable.")
    return osc


def _sans_contact_president(osc, current_user: Optional[User]) -> OscReadDetail:
    """Fiche OSC destinée au public, sans le contact personnel du président.

    Retour PdoC : seuls les contacts de l'organisation (email, téléphone,
    contact OSC) sont publics. Le contact du/de la président(e) reste visible
    au back-office et au compte de l'OSC elle-même.
    """
    fiche = OscReadDetail.model_validate(osc)
    autorise = bool(
        current_user
        and (
            current_user.is_staff
            or current_user.is_superuser
            or current_user.osc_id == osc.id
        )
    )
    if autorise:
        return fiche
    return fiche.model_copy(update={"contact_president": None})


@crasc_router.get("/osc/{osc_slug}", response_model=OscReadDetail, status_code=status.HTTP_200_OK)
async def get_osc_by_slug(
    osc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    query = select(Osc).where(Osc.slug == osc_slug).options(
        selectinload(Osc.type), selectinload(Osc.crasc), selectinload(Osc.news_items), selectinload(Osc.poles)
    )
    result = await db.execute(query)
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée")
    # Les utilisateurs non-admin ne peuvent pas voir les OSC non publiées
    if osc.statut_publication != "publie" and (not current_user or not (current_user.is_staff or current_user.is_superuser)):
        raise HTTPException(status_code=404, detail="OSC non trouvée")
    if current_user and current_user.is_staff and not current_user.is_superuser:
        check_crasc_ownership(current_user, osc.crasc_id)
    return _sans_contact_president(osc, current_user)


async def get_osc_update_form(
    name: Optional[str] = Form(None),
    sigle: Optional[str] = Form(None),
    description: Optional[str] = Form(""),
    type_id: str = Form(""),
    crasc_id: str = Form(""),
    address: Optional[str] = Form(""),
    email: Optional[str] = Form(None),
    phone: Optional[str] = Form(None),
    contact_president: Optional[str] = Form(None),
    contact_osc: Optional[str] = Form(None),
    contact_1: Optional[str] = Form(None),
    contact_2: Optional[str] = Form(None),
    region_nom: Optional[str] = Form(None),
    departement: Optional[str] = Form(None),
    sous_prefecture: Optional[str] = Form(None),
    ville: Optional[str] = Form(None),
    origine_organisation: Optional[str] = Form(None),
    latitude: Optional[str] = Form(None),
    longitude: Optional[str] = Form(None),
    website: Optional[str] = Form(None),
    reseaux_sociaux: Optional[str] = Form(None),
    date_creation: Optional[str] = Form(None),
    numero_recepisse: Optional[str] = Form(None),
    type_document_formalisation: Optional[str] = Form(None),
    existence_siege: Optional[str] = Form(None),
    manuel_procedures: Optional[str] = Form(None),
    plan_action: Optional[str] = Form(None),
    rapports_annuels: Optional[str] = Form(None),
    niveau_couverture: Optional[str] = Form(None),
    zone_couverture: Optional[str] = Form(None),
    categorie: Optional[str] = Form(None),
    domaine_prioritaire: Optional[str] = Form(None),
    domaine_prioritaire_2: Optional[str] = Form(None),
    domaine_prioritaire_3: Optional[str] = Form(None),
    domaine_prioritaire_4: Optional[str] = Form(None),
    domaine_prioritaire_5: Optional[str] = Form(None),
    nb_membres: Optional[str] = Form(None),
    nb_femmes_membres: Optional[str] = Form(None),
    nb_hommes_membres: Optional[str] = Form(None),
    nb_membres_jeunes: Optional[str] = Form(None),
    nb_membres_handicap: Optional[str] = Form(None),
    nb_membres_be: Optional[str] = Form(None),
    nombre_mandats_be: Optional[str] = Form(None),
    nb_personnes_engagees: Optional[str] = Form(None),
    nb_cdi: Optional[str] = Form(None),
    nb_cdd: Optional[str] = Form(None),
    nb_beneficiaires: Optional[str] = Form(None),
    nb_femmes_beneficiaires: Optional[str] = Form(None),
    nb_jeunes_beneficiaires: Optional[str] = Form(None),
    nb_beneficiaires_handicap: Optional[str] = Form(None),
    nb_activites: Optional[str] = Form(None),
    date_derniere_activite: Optional[str] = Form(None),
    budget_annuel: Optional[str] = Form(None),
    type_financement: Optional[str] = Form(None),
    etat_cotisations: Optional[str] = Form(None),
    montant_cotisation: Optional[str] = Form(None),
    nom_president: Optional[str] = Form(None),
    sexe_president: Optional[str] = Form(None),
    mode_designation_president: Optional[str] = Form(None),
    date_designation_responsable: Optional[str] = Form(None),
    date_prochaine_designation: Optional[str] = Form(None),
    duree_mandat_be: Optional[str] = Form(None),
    adhesion_crasc: Optional[str] = Form(None),
    adhesion_crasc_statut: Optional[str] = Form(None),
    niveau_regroupement: Optional[str] = Form(None),
    reseau_appartenance: Optional[str] = Form(None),
    organes_gouvernance: Optional[str] = Form(None),
    pays_couverture: Optional[str] = Form(None),
    plan_action_annee_cours: Optional[str] = Form(None),
    plan_action_annee_cours_details: Optional[str] = Form(None),
    secteurs_activites: Optional[str] = Form(None),
    populations_cibles: Optional[str] = Form(None),
    savoir_faire: Optional[str] = Form(None),
    difficultes: Optional[str] = Form(None),
    recommandations: Optional[str] = Form(None),
    recommandations_2: Optional[str] = Form(None),
    axe: Optional[str] = Form(None),
    specialites: Optional[str] = Form(None),
) -> OscUpdate:
    def to_int(v): return int(v) if v and v.strip() != "" else None
    def to_float(v): return float(v) if v and v.strip() != "" else None
    def to_bool(v): return True if v == "true" else (False if v == "false" else None)
    resolved_adhesion_crasc = _adhesion_crasc_to_bool(adhesion_crasc_statut, to_bool(adhesion_crasc))

    return OscUpdate(
        name=name, sigle=sigle, description=description,
        type_id=to_int(type_id), crasc_id=to_int(crasc_id),
        address=address, email=email, phone=phone,
        contact_president=contact_president, contact_osc=contact_osc,
        contact_1=contact_1, contact_2=contact_2,
        region_nom=region_nom,
        departement=departement, sous_prefecture=sous_prefecture, ville=ville,
        origine_organisation=origine_organisation,
        latitude=to_float(latitude), longitude=to_float(longitude),
        website=website, reseaux_sociaux=reseaux_sociaux,
        date_creation=date_creation, numero_recepisse=numero_recepisse,
        type_document_formalisation=type_document_formalisation,
        existence_siege=to_bool(existence_siege),
        manuel_procedures=to_bool(manuel_procedures),
        plan_action=to_bool(plan_action),
        rapports_annuels=to_bool(rapports_annuels),
        niveau_couverture=niveau_couverture, zone_couverture=zone_couverture,
        categorie=categorie,
        domaine_prioritaire=domaine_prioritaire, domaine_prioritaire_2=domaine_prioritaire_2,
        domaine_prioritaire_3=domaine_prioritaire_3, domaine_prioritaire_4=domaine_prioritaire_4,
        domaine_prioritaire_5=domaine_prioritaire_5,
        nb_membres=to_int(nb_membres), nb_femmes_membres=to_int(nb_femmes_membres),
        nb_hommes_membres=to_int(nb_hommes_membres),
        nb_membres_jeunes=to_int(nb_membres_jeunes),
        nb_membres_handicap=to_int(nb_membres_handicap),
        nb_membres_be=to_int(nb_membres_be),
        nombre_mandats_be=to_int(nombre_mandats_be),
        nb_personnes_engagees=to_int(nb_personnes_engagees),
        nb_cdi=to_int(nb_cdi), nb_cdd=to_int(nb_cdd),
        nb_beneficiaires=to_int(nb_beneficiaires),
        nb_femmes_beneficiaires=to_int(nb_femmes_beneficiaires),
        nb_jeunes_beneficiaires=to_int(nb_jeunes_beneficiaires),
        nb_beneficiaires_handicap=to_int(nb_beneficiaires_handicap),
        nb_activites=to_int(nb_activites), date_derniere_activite=date_derniere_activite,
        budget_annuel=to_int(budget_annuel), type_financement=type_financement,
        etat_cotisations=etat_cotisations, montant_cotisation=to_int(montant_cotisation),
        nom_president=nom_president, sexe_president=sexe_president,
        mode_designation_president=mode_designation_president,
        date_designation_responsable=date_designation_responsable,
        date_prochaine_designation=date_prochaine_designation,
        duree_mandat_be=duree_mandat_be,
        adhesion_crasc=resolved_adhesion_crasc, adhesion_crasc_statut=adhesion_crasc_statut,
        niveau_regroupement=niveau_regroupement,
        reseau_appartenance=reseau_appartenance, organes_gouvernance=organes_gouvernance,
        pays_couverture=pays_couverture,
        plan_action_annee_cours=to_bool(plan_action_annee_cours),
        plan_action_annee_cours_details=plan_action_annee_cours_details,
        secteurs_activites=secteurs_activites, populations_cibles=populations_cibles,
        savoir_faire=savoir_faire, difficultes=difficultes, recommandations=recommandations,
        recommandations_2=recommandations_2,
        axe=axe, specialites=specialites,
    )


@crasc_router.get("/osc-modification-requests/en-attente", response_model=List[OscModificationRequestRead])
async def get_pending_osc_modification_requests(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Liste les modifications OSC en attente de validation admin."""
    query = select(OscModificationRequest).where(OscModificationRequest.status == "en_attente").options(
        selectinload(OscModificationRequest.osc)
    )
    if current_user.is_staff and not current_user.is_superuser:
        query = query.join(Osc).where(Osc.crasc_id == current_user.crasc_id)
    query = query.order_by(OscModificationRequest.created_at.asc())
    result = await db.execute(query)
    return [_serialize_osc_modification_request(request) for request in result.scalars().all()]


@crasc_router.post("/osc/{osc_slug}/modification-requests", response_model=OscModificationRequestRead, status_code=status.HTTP_202_ACCEPTED)
async def submit_osc_modification_request(
    osc_slug: str,
    osc_update: OscUpdate = Depends(get_osc_update_form),
    thumbnail: Optional[UploadFile] = File(None),
    document_formalisation_file: Optional[UploadFile] = File(None),
    plan_action_document_file: Optional[UploadFile] = File(None),
    rapports_annuels_document_file: Optional[UploadFile] = File(None),
    adhesion_crasc_document_file: Optional[UploadFile] = File(None),
    pole_ids: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_osc_user),
):
    """Crée ou remplace la demande de modification en attente d'une OSC."""
    result = await db.execute(
        select(Osc).where(Osc.slug == osc_slug).options(selectinload(Osc.type), selectinload(Osc.crasc), selectinload(Osc.poles))
    )
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée")
    check_osc_ownership(current_user, osc.id)

    submitted_changes = {k: v for k, v in osc_update.model_dump().items() if v is not None}
    submitted_changes.pop("crasc_id", None)
    changes = {
        key: value
        for key, value in submitted_changes.items()
        if not _same_osc_value(getattr(osc, key, None), value)
    }

    saved_thumbnail_path = _save_osc_thumbnail(thumbnail)
    if saved_thumbnail_path:
        changes["thumbnail_path"] = saved_thumbnail_path

    saved_document_formalisation_path = save_formalisation_file(document_formalisation_file)
    if saved_document_formalisation_path:
        changes["document_formalisation_path"] = saved_document_formalisation_path

    saved_plan_action_document_path = save_supporting_document(
        plan_action_document_file,
        "plan_action_document_file",
        "osc-justificatifs/plan-action",
    )
    if saved_plan_action_document_path:
        changes["plan_action_document_path"] = saved_plan_action_document_path

    saved_rapports_annuels_document_path = save_supporting_document(
        rapports_annuels_document_file,
        "rapports_annuels_document_file",
        "osc-justificatifs/rapports-annuels",
    )
    if saved_rapports_annuels_document_path:
        changes["rapports_annuels_document_path"] = saved_rapports_annuels_document_path

    saved_adhesion_crasc_document_path = save_supporting_document(
        adhesion_crasc_document_file,
        "adhesion_crasc_document_file",
        "osc-justificatifs/adhesion-crasc",
    )
    if saved_adhesion_crasc_document_path:
        changes["adhesion_crasc_document_path"] = saved_adhesion_crasc_document_path

    parsed_pole_ids = _parse_pole_ids(pole_ids)
    if parsed_pole_ids is not None:
        current_pole_ids = sorted(pole.id for pole in (osc.poles or []) if pole.id is not None)
        if sorted(parsed_pole_ids) == current_pole_ids:
            parsed_pole_ids = None
    if not changes and parsed_pole_ids is None:
        raise HTTPException(status_code=400, detail="Aucune modification à soumettre.")

    pending_result = await db.execute(
        select(OscModificationRequest).where(
            OscModificationRequest.osc_id == osc.id,
            OscModificationRequest.status == "en_attente",
        ).options(selectinload(OscModificationRequest.osc))
    )
    request = pending_result.scalar_one_or_none()
    if request:
        request.changes = changes
        request.pole_ids = parsed_pole_ids
        request.requested_by_id = str(current_user.id)
        request.updated_at = datetime.now(timezone.utc)
    else:
        request = OscModificationRequest(
            osc_id=osc.id,
            osc=osc,
            changes=changes,
            pole_ids=parsed_pole_ids,
            requested_by_id=str(current_user.id),
        )
        db.add(request)

    await db.commit()
    await db.refresh(request)
    request.osc = osc
    await create_notification(
        db,
        user_id=current_user.id,
        title="Demande en cours de traitement",
        message=f"Votre demande de modification pour {osc.name} a été envoyée en modération. Elle est en cours de traitement par l'administration.",
        type="osc_modification",
        link_url="/admin/mon-osc",
    )
    await db.commit()
    return _serialize_osc_modification_request(request)


@crasc_router.patch("/osc-modification-requests/{request_id}/review", response_model=OscModificationRequestRead)
async def review_osc_modification_request(
    request_id: int,
    action: Literal["approuvee", "rejetee", "approuve", "rejete"] = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Approuve ou rejette une modification OSC soumise en modération."""
    result = await db.execute(
        select(OscModificationRequest).where(OscModificationRequest.id == request_id).options(
            selectinload(OscModificationRequest.osc).selectinload(Osc.poles)
        )
    )
    request = result.scalar_one_or_none()
    if not request or not request.osc:
        raise HTTPException(status_code=404, detail="Demande de modification introuvable.")
    if request.status != "en_attente":
        raise HTTPException(status_code=400, detail="Cette demande a déjà été traitée.")

    if current_user.is_staff and not current_user.is_superuser:
        check_crasc_ownership(current_user, request.osc.crasc_id)

    normalized_action = "approuvee" if action == "approuve" else ("rejetee" if action == "rejete" else action)
    if normalized_action == "approuvee":
        await _apply_osc_changes(request.osc, request.changes, request.pole_ids, db, current_user)

    request.status = normalized_action
    request.reviewed_by_id = str(current_user.id)
    request.reviewed_at = datetime.now(timezone.utc)
    request.updated_at = datetime.now(timezone.utc)

    target_users: list[User] = []
    if request.requested_by_id:
        try:
            requester = await db.get(User, uuid.UUID(request.requested_by_id))
            if requester:
                target_users.append(requester)
        except ValueError:
            pass
    if not target_users:
        users_result = await db.execute(
            select(User).where(User.osc_id == request.osc_id, User.is_active == True)
        )
        target_users = users_result.scalars().all()
    notification_title = "Modification OSC approuvée" if normalized_action == "approuvee" else "Modification OSC rejetée"
    notification_message = (
        f"Votre demande de modification pour {request.osc.name} a été approuvée."
        if normalized_action == "approuvee"
        else f"Votre demande de modification pour {request.osc.name} a été rejetée."
    )
    for target_user in target_users:
        await create_notification(
            db,
            user_id=target_user.id,
            title=notification_title,
            message=notification_message,
            type="osc_modification",
            link_url="/admin/mon-osc",
        )

    try:
        await db.commit()
        await db.refresh(request)
        return _serialize_osc_modification_request(request)
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail={"type": "database_error", "errors": [{"field": "database", "message": str(e)}]})


@crasc_router.patch("/osc/{osc_slug}", response_model=OscRead)
async def update_osc_with_form(
    osc_slug: str,
    osc_update: OscUpdate = Depends(get_osc_update_form),
    thumbnail: Optional[UploadFile] = File(None),
    document_formalisation_file: Optional[UploadFile] = File(None),
    plan_action_document_file: Optional[UploadFile] = File(None),
    rapports_annuels_document_file: Optional[UploadFile] = File(None),
    adhesion_crasc_document_file: Optional[UploadFile] = File(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Osc).where(Osc.slug == osc_slug).options(selectinload(Osc.type), selectinload(Osc.crasc), selectinload(Osc.poles))
    )
    osc = result.scalars().first()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée")

    # Vérification des droits
    if not (current_user.is_staff or current_user.is_superuser):
        check_osc_ownership(current_user, osc.id)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Les modifications d'une OSC doivent être soumises en modération.",
        )

    if current_user.is_staff and not current_user.is_superuser:
        check_crasc_ownership(current_user, osc.crasc_id)

    if thumbnail and thumbnail.filename:
        allowed_extensions = ["jpg", "jpeg", "png", "webp"]
        file_extension = thumbnail.filename.split(".")[-1].lower()
        if file_extension not in allowed_extensions:
            raise HTTPException(status_code=400, detail=f"Format invalide. Formats acceptés: {', '.join(allowed_extensions)}")
        filename = f"{uuid.uuid4()}.{file_extension}"
        file_path = os.path.join(settings.UPLOAD_DIR, filename)
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(thumbnail.file, buffer)
        osc.thumbnail_path = filename

    saved_document_formalisation_path = save_formalisation_file(document_formalisation_file)
    if saved_document_formalisation_path:
        osc.document_formalisation_path = saved_document_formalisation_path
    saved_plan_action_document_path = save_supporting_document(
        plan_action_document_file,
        "plan_action_document_file",
        "osc-justificatifs/plan-action",
    )
    if saved_plan_action_document_path:
        osc.plan_action_document_path = saved_plan_action_document_path
    saved_rapports_annuels_document_path = save_supporting_document(
        rapports_annuels_document_file,
        "rapports_annuels_document_file",
        "osc-justificatifs/rapports-annuels",
    )
    if saved_rapports_annuels_document_path:
        osc.rapports_annuels_document_path = saved_rapports_annuels_document_path
    saved_adhesion_crasc_document_path = save_supporting_document(
        adhesion_crasc_document_file,
        "adhesion_crasc_document_file",
        "osc-justificatifs/adhesion-crasc",
    )
    if saved_adhesion_crasc_document_path:
        osc.adhesion_crasc_document_path = saved_adhesion_crasc_document_path

    update_data = {k: v for k, v in osc_update.model_dump().items() if v is not None}
    # Staff et utilisateurs OSC ne peuvent pas changer le crasc_id
    if not current_user.is_superuser:
        update_data.pop("crasc_id", None)
    for key, value in update_data.items():
        setattr(osc, key, _valeur_osc(key, value))
    if "name" in update_data:
        base_slug = slugify.slugify(osc.name)[:95]
        new_slug = base_slug
        n = 1
        while True:
            conflict = await db.execute(select(Osc).where(Osc.slug == new_slug, Osc.id != osc.id))
            if not conflict.scalars().first():
                break
            n += 1
            new_slug = f"{base_slug}-{n}"
        osc.slug = new_slug

    _toucher_osc(osc)
    await osc_historique.enregistrer_changements(db, osc, current_user)

    try:
        await db.commit()
        await db.refresh(osc)
        return osc
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail={"type": "database_error", "errors": [{"field": "database", "message": str(e)}]})


@crasc_router.delete("/osc/{osc_slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_osc(
    osc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    result = await db.execute(select(Osc).where(Osc.slug == osc_slug))
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail=f"Osc {osc_slug} non trouvée.")
    check_crasc_ownership(current_user, osc.crasc_id)
    await db.delete(osc)
    await db.commit()
    return None


@crasc_router.patch("/osc/{osc_slug}/visibility", response_model=OscRead)
async def toggle_osc_visibility(
    osc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Bascule la visibilité publique d'une OSC (afficher/masquer dans l'annuaire)."""
    result = await db.execute(select(Osc).where(Osc.slug == osc_slug))
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail=f"Osc {osc_slug} non trouvée.")
    check_crasc_ownership(current_user, osc.crasc_id)
    osc.is_visible = not osc.is_visible
    _toucher_osc(osc)
    await db.commit()
    await db.refresh(osc)
    return osc


@crasc_router.patch("/osc/{osc_slug}/poles", response_model=OscReadDetail)
async def update_osc_poles(
    osc_slug: str,
    pole_ids: List[int],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Remplace les pôles de concertation (domaines prioritaires) d'une OSC."""
    result = await db.execute(
        select(Osc).where(Osc.slug == osc_slug).options(
            selectinload(Osc.type), selectinload(Osc.crasc),
            selectinload(Osc.news_items), selectinload(Osc.poles)
        )
    )
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée")

    if not (current_user.is_staff or current_user.is_superuser):
        check_osc_ownership(current_user, osc.id)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Les modifications des pôles d'une OSC doivent être soumises en modération.",
        )
    if current_user.is_staff and not current_user.is_superuser:
        check_crasc_ownership(current_user, osc.crasc_id)

    # Charger les pôles demandés
    poles_result = await db.execute(
        select(PoleConcertation).where(PoleConcertation.id.in_(pole_ids))
    )
    new_poles = list(poles_result.scalars().all())
    osc.poles = new_poles
    _toucher_osc(osc)

    await db.commit()
    await db.refresh(osc)
    return osc


# ─────────────────────────── NEWS ───────────────────────────

@crasc_router.post("/news", response_model=NewsRead, status_code=status.HTTP_201_CREATED)
async def create_news(
    title: str = Form(...),
    content: Optional[str] = Form(None),
    thumbnail: Optional[UploadFile] = File(None),
    crasc_id: str = Form(""),
    osc_id: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    osc_id_int = int(osc_id) if osc_id and osc_id != "" else None
    # Staff utilise son propre CRASC
    if current_user.is_staff and not current_user.is_superuser:
        resolved_crasc_id = current_user.crasc_id
    else:
        resolved_crasc_id = int(crasc_id) if crasc_id and crasc_id != "" else None

    if thumbnail and thumbnail.filename:
        file_extension = thumbnail.filename.split(".")[-1]
        allowed_extensions = ["jpg", "jpeg", "png", "webp"]
        if file_extension.lower() not in allowed_extensions:
            raise HTTPException(
                status_code=400,
                detail={"type": "validation_error", "errors": [{"field": "thumbnail", "message": f"Format invalide. Formats valides: {allowed_extensions}."}]}
            )
        filename = f"{uuid.uuid4()}.{file_extension}"
        file_path = os.path.join(settings.UPLOAD_DIR, filename)
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(thumbnail.file, buffer)
        saved_path = filename
    else:
        saved_path = "default.png"

    news_create = News(title=title, content=content, crasc_id=resolved_crasc_id, osc_id=osc_id_int, thumbnail_path=saved_path)
    result = await db.execute(select(News).where(News.title == news_create.title))
    if result.scalars().first():
        raise HTTPException(
            status_code=409,
            detail={"type": "duplicate_error", "errors": [{"field": "title", "message": "Une actualité avec ce titre existe déjà."}]}
        )
    try:
        db_news = News(**news_create.model_dump())
        db.add(db_news)
        await db.commit()
        await db.refresh(db_news)
        return db_news
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail={"type": "database_error", "errors": [{"field": "database", "message": str(e)}]})


@crasc_router.get("/news", response_model=List[NewsReadDetail], status_code=status.HTTP_200_OK)
async def get_all_news(
    db: AsyncSession = Depends(get_db),
    skip: int = 0,
    limit: int = 100,
    crasc_id: Optional[int] = None,
    osc_id: Optional[int] = None,
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    statement = select(News).options(selectinload(News.crasc), selectinload(News.osc)).offset(skip).limit(limit).order_by(desc(News.id))

    # Un admin CRASC ne voit que les news de son CRASC
    if current_user and current_user.is_staff and not current_user.is_superuser:
        statement = statement.where(News.crasc_id == current_user.crasc_id)
    else:
        if crasc_id:
            statement = statement.where(News.crasc_id == crasc_id)

    if osc_id:
        statement = statement.where(News.osc_id == osc_id)

    result = await db.execute(statement)
    return result.scalars().all()


@crasc_router.get("/news/{news_slug}", response_model=NewsReadDetail, status_code=status.HTTP_200_OK)
async def get_single_news_item(news_slug: str, db: AsyncSession = Depends(get_db)):
    query = select(News).where(News.slug == news_slug).options(selectinload(News.crasc), selectinload(News.osc))
    result = await db.execute(query)
    news = result.scalar_one_or_none()
    if not news:
        raise HTTPException(status_code=404, detail="Actualité non trouvée.")
    return news


@crasc_router.delete("/news/{news_slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_news(
    news_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    result = await db.execute(select(News).where(News.slug == news_slug))
    news = result.scalar_one_or_none()
    if not news:
        raise HTTPException(status_code=404, detail=f"Article {news_slug} non trouvé.")
    check_crasc_ownership(current_user, news.crasc_id)
    await db.delete(news)
    await db.commit()
    return None


# ─────────────────────────── ADMIN CRASC ───────────────────────────

@crasc_router.get("/crasc/{crasc_slug}/admin", response_model=Optional[UserRead], status_code=status.HTTP_200_OK)
async def get_crasc_admin(
    crasc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Retourne l'admin (staff) rattaché à ce CRASC."""
    result = await db.execute(select(Crasc).where(Crasc.slug == crasc_slug))
    crasc = result.scalar_one_or_none()
    if not crasc:
        raise HTTPException(status_code=404, detail="CRASC non trouvé.")
    admin_result = await db.execute(
        select(User).where(User.crasc_id == crasc.id, User.is_staff == True)
    )
    return admin_result.scalar_one_or_none()


@crasc_router.post("/crasc/{crasc_slug}/admin", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def create_crasc_admin(
    crasc_slug: str,
    admin_data: CrascAdminCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Crée un compte admin pour ce CRASC (superuser uniquement)."""
    result = await db.execute(select(Crasc).where(Crasc.slug == crasc_slug))
    crasc = result.scalar_one_or_none()
    if not crasc:
        raise HTTPException(status_code=404, detail="CRASC non trouvé.")

    # Vérifier qu'il n'y a pas déjà un admin pour ce CRASC
    existing = await db.execute(
        select(User).where(User.crasc_id == crasc.id, User.is_staff == True)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ce CRASC a déjà un administrateur. Supprimez-le avant d'en créer un nouveau."
        )

    # Vérifier l'unicité email / username
    if (await db.execute(select(User).where(email_egal(admin_data.email)))).scalars().first():
        raise HTTPException(status_code=400, detail="Cet email est déjà utilisé.")
    if admin_data.username:
        if (await db.execute(select(User).where(User.username == admin_data.username))).scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Ce nom d'utilisateur est déjà pris.")

    new_admin = User(
        email=admin_data.email,
        username=admin_data.username,
        first_name=admin_data.first_name,
        last_name=admin_data.last_name,
        is_staff=True,
        is_active=True,
        crasc_id=crasc.id,
    )
    new_admin.set_password(admin_data.password)
    db.add(new_admin)
    await db.commit()
    await db.refresh(new_admin)
    return new_admin


@crasc_router.put("/crasc/{crasc_slug}/admin/{user_id}", response_model=UserRead, status_code=status.HTTP_200_OK)
async def assign_crasc_admin(
    crasc_slug: str,
    user_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Assigne un utilisateur existant comme admin de ce CRASC (superuser uniquement)."""
    result = await db.execute(select(Crasc).where(Crasc.slug == crasc_slug))
    crasc = result.scalar_one_or_none()
    if not crasc:
        raise HTTPException(status_code=404, detail="CRASC non trouvé.")

    # Vérifier qu'il n'y a pas déjà un admin différent pour ce CRASC
    existing = await db.execute(
        select(User).where(User.crasc_id == crasc.id, User.is_staff == True, User.id != user_id)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ce CRASC a déjà un administrateur. Révoquez-le avant d'en assigner un nouveau."
        )

    user_result = await db.execute(select(User).where(User.id == user_id))
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="Utilisateur non trouvé.")

    user.is_staff = True
    user.crasc_id = crasc.id
    await db.commit()
    await db.refresh(user)
    return user


@crasc_router.delete("/crasc/{crasc_slug}/admin", status_code=status.HTTP_204_NO_CONTENT)
async def remove_crasc_admin(
    crasc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Révoque l'admin de ce CRASC (désactive is_staff et détache du CRASC)."""
    result = await db.execute(select(Crasc).where(Crasc.slug == crasc_slug))
    crasc = result.scalar_one_or_none()
    if not crasc:
        raise HTTPException(status_code=404, detail="CRASC non trouvé.")
    admin_result = await db.execute(
        select(User).where(User.crasc_id == crasc.id, User.is_staff == True)
    )
    admin = admin_result.scalar_one_or_none()
    if not admin:
        raise HTTPException(status_code=404, detail="Aucun admin trouvé pour ce CRASC.")
    admin.is_staff = False
    admin.crasc_id = None
    await db.commit()
    return None


# ─────────────────────────── OSC USER MANAGEMENT ───────────────────────────

@crasc_router.get("/osc/{osc_slug}/user", response_model=Optional[UserRead], status_code=status.HTTP_200_OK)
async def get_osc_user(
    osc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Retourne le compte utilisateur rattaché à cette OSC."""
    result = await db.execute(select(Osc).where(Osc.slug == osc_slug))
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée.")
    user_result = await db.execute(select(User).where(User.osc_id == osc.id))
    return user_result.scalar_one_or_none()


@crasc_router.post("/osc/{osc_slug}/user", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def create_osc_user(
    osc_slug: str,
    user_data: OscUserCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Crée un compte utilisateur pour une OSC (staff/superuser uniquement)."""
    result = await db.execute(select(Osc).where(Osc.slug == osc_slug))
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée.")
    if current_user.is_staff and not current_user.is_superuser:
        check_crasc_ownership(current_user, osc.crasc_id)

    existing = await db.execute(select(User).where(User.osc_id == osc.id))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Cette OSC a déjà un compte utilisateur.")

    if (await db.execute(select(User).where(email_egal(user_data.email)))).scalars().first():
        raise HTTPException(status_code=400, detail="Cet email est déjà utilisé.")
    if user_data.username:
        if (await db.execute(select(User).where(User.username == user_data.username))).scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Ce nom d'utilisateur est déjà pris.")

    # Générer un mot de passe automatiquement si non fourni
    plain_password = user_data.password if user_data.password else secrets.token_urlsafe(12)

    token = secrets.token_urlsafe(32)
    new_user = User(
        email=user_data.email,
        username=user_data.username,
        first_name=user_data.first_name,
        last_name=user_data.last_name,
        is_active=True,
        osc_id=osc.id,
        reset_token=token,
        reset_token_expires=datetime.now(timezone.utc) + timedelta(hours=24),
    )
    new_user.set_password(plain_password)
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    try:
        await send_welcome_osc(
            user_name=new_user.full_name or new_user.get_username(),
            user_email=new_user.email,
            osc_name=osc.name,
            token=token,
            username=new_user.email,
            password=plain_password,
        )
    except Exception:
        pass  # Ne pas bloquer la création si l'email échoue

    return new_user


@crasc_router.delete("/osc/{osc_slug}/user", status_code=status.HTTP_204_NO_CONTENT)
async def delete_osc_user(
    osc_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Supprime le compte utilisateur rattaché à cette OSC."""
    result = await db.execute(select(Osc).where(Osc.slug == osc_slug))
    osc = result.scalar_one_or_none()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC non trouvée.")
    if current_user.is_staff and not current_user.is_superuser:
        check_crasc_ownership(current_user, osc.crasc_id)
    user_result = await db.execute(select(User).where(User.osc_id == osc.id))
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="Aucun compte utilisateur trouvé pour cette OSC.")
    user.osc_id = None
    await db.commit()
    return None


# ─────────────────────────── AGENDA / ÉVÉNEMENTS ───────────────────────────

@crasc_router.post("/evenement", response_model=EvenementRead, status_code=status.HTTP_201_CREATED)
async def create_evenement(
    evenement_in: EvenementCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Crée un événement dans l'agenda d'un CRASC."""
    if current_user.is_staff and not current_user.is_superuser:
        resolved_crasc_id = current_user.crasc_id
    else:
        resolved_crasc_id = evenement_in.crasc_id

    db_evt = Evenement(
        title=evenement_in.title,
        description=evenement_in.description,
        date_debut=evenement_in.date_debut,
        date_fin=evenement_in.date_fin,
        lieu=evenement_in.lieu,
        statut=evenement_in.statut,
        crasc_id=resolved_crasc_id,
        osc_id=evenement_in.osc_id,
    )
    db.add(db_evt)
    try:
        await db.commit()
        await db.refresh(db_evt)
        return db_evt
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail={"type": "database_error", "errors": [{"field": "database", "message": str(e)}]})


@crasc_router.get("/evenement", response_model=List[EvenementRead], status_code=status.HTTP_200_OK)
async def get_evenements(
    crasc_id: Optional[int] = None,
    a_venir: bool = Query(True, description="Si True, retourne uniquement les événements futurs"),
    db: AsyncSession = Depends(get_db),
):
    """Liste les événements. Filtre par CRASC et/ou par date (futurs uniquement par défaut)."""
    from datetime import datetime, timezone as tz
    stmt = select(Evenement).order_by(Evenement.date_debut)
    if crasc_id:
        stmt = stmt.where(Evenement.crasc_id == crasc_id)
    if a_venir:
        stmt = stmt.where(Evenement.date_debut >= datetime.now(tz.utc))
    result = await db.execute(stmt)
    return result.scalars().all()


@crasc_router.get("/evenement/{evenement_id}", response_model=EvenementRead, status_code=status.HTTP_200_OK)
async def get_evenement(evenement_id: int, db: AsyncSession = Depends(get_db)):
    evt = await db.get(Evenement, evenement_id)
    if not evt:
        raise HTTPException(status_code=404, detail="Événement non trouvé.")
    return evt


@crasc_router.patch("/evenement/{evenement_id}", response_model=EvenementRead, status_code=status.HTTP_200_OK)
async def update_evenement(
    evenement_id: int,
    evt_update: EvenementUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    evt = await db.get(Evenement, evenement_id)
    if not evt:
        raise HTTPException(status_code=404, detail="Événement non trouvé.")
    check_crasc_ownership(current_user, evt.crasc_id)
    for key, value in evt_update.model_dump(exclude_unset=True).items():
        setattr(evt, key, value)
    await db.commit()
    await db.refresh(evt)
    return evt


@crasc_router.delete("/evenement/{evenement_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_evenement(
    evenement_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    evt = await db.get(Evenement, evenement_id)
    if not evt:
        raise HTTPException(status_code=404, detail="Événement non trouvé.")
    check_crasc_ownership(current_user, evt.crasc_id)
    await db.delete(evt)
    await db.commit()
    return None


# ─────────────────────────── CONTACT CRASC ───────────────────────────

@crasc_router.post("/crasc/{crasc_slug}/contact", status_code=status.HTTP_200_OK)
async def contact_crasc(
    crasc_slug: str,
    data: CrascContactCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """Envoie un message de contact au PDOC et au PCA du CRASC. Public."""
    result = await db.execute(select(Crasc).where(Crasc.slug == crasc_slug))
    crasc = result.scalar_one_or_none()
    if not crasc:
        raise HTTPException(status_code=404, detail="CRASC non trouvé.")

    background_tasks.add_task(
        send_crasc_contact,
        nom=data.nom,
        email=data.email,
        telephone=data.telephone,
        objet=data.objet,
        message=data.message,
        crasc_name=crasc.name,
        email_pca=crasc.email_pca,
    )
    return {"detail": "Message transmis avec succès."}


# ─────────────────────────── CRASC VIDEOS ───────────────────────────

@crasc_router.get("/video", response_model=List[CrascVideoRead], status_code=status.HTTP_200_OK)
async def list_crasc_videos(
    crasc_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Lister les vidéos publiées d'un CRASC (public)."""
    query = select(CrascVideo).where(CrascVideo.statut_publication == "publie").order_by(CrascVideo.ordre, CrascVideo.created_at)
    if crasc_id:
        query = query.where(CrascVideo.crasc_id == crasc_id)
    result = await db.execute(query)
    return result.scalars().all()


@crasc_router.get("/video/admin/en-attente", response_model=List[CrascVideoRead], status_code=status.HTTP_200_OK)
async def list_crasc_videos_en_attente(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Lister les vidéos en attente de validation."""
    query = select(CrascVideo).where(CrascVideo.statut_publication == "en_attente").order_by(CrascVideo.created_at)
    if not current_user.is_superuser:
        query = query.where(CrascVideo.crasc_id == current_user.crasc_id)
    result = await db.execute(query)
    return result.scalars().all()


@crasc_router.patch("/video/{video_id}/valider", response_model=CrascVideoRead, status_code=status.HTTP_200_OK)
async def valider_crasc_video(
    video_id: int,
    action: str = Query(..., description="publie ou rejete"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Approuver ou rejeter une vidéo soumise par un rédacteur."""
    video = await db.get(CrascVideo, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Vidéo non trouvée.")
    if action not in ("publie", "rejete"):
        raise HTTPException(status_code=400, detail="Action invalide. Utilisez 'publie' ou 'rejete'.")
    check_crasc_ownership(current_user, video.crasc_id)
    video.statut_publication = action
    await db.commit()
    await db.refresh(video)
    return video


@crasc_router.post("/video", response_model=CrascVideoRead, status_code=status.HTTP_201_CREATED)
async def create_crasc_video(
    data: CrascVideoCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
):
    """Ajouter une vidéo à un CRASC."""
    crasc = await db.get(Crasc, data.crasc_id)
    if not crasc:
        raise HTTPException(status_code=404, detail="CRASC non trouvé.")
    check_crasc_ownership(current_user, data.crasc_id)
    statut = "publie" if (current_user.is_staff or current_user.is_superuser) else "en_attente"
    video = CrascVideo(**data.model_dump(), statut_publication=statut)
    db.add(video)
    await db.commit()
    await db.refresh(video)
    return video


@crasc_router.patch("/video/{video_id}", response_model=CrascVideoRead, status_code=status.HTTP_200_OK)
async def update_crasc_video(
    video_id: int,
    data: CrascVideoUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
):
    """Modifier les informations d'une vidéo CRASC."""
    video = await db.get(CrascVideo, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Vidéo non trouvée.")
    check_crasc_ownership(current_user, video.crasc_id)
    update_data = data.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(video, key, value)
    if current_user.is_redacteur and not current_user.is_staff and not current_user.is_superuser:
        video.statut_publication = "en_attente"
    await db.commit()
    await db.refresh(video)
    return video


@crasc_router.delete("/video/{video_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_crasc_video(
    video_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_or_superuser),
):
    """Supprimer une vidéo d'un CRASC."""
    video = await db.get(CrascVideo, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Vidéo non trouvée.")
    check_crasc_ownership(current_user, video.crasc_id)
    await db.delete(video)
    await db.commit()
    return None


@crasc_router.get("/news-spotlight-crasc", response_model=List[NewsReadDetail], status_code=status.HTTP_200_OK)
async def get_spotlight_news_per_crasc(db: AsyncSession = Depends(get_db)):
    query = (
        select(News)
        .distinct(News.crasc_id)
        .where(News.crasc_id.is_not(None))
        .options(joinedload(News.crasc), joinedload(News.osc))
        .order_by(News.crasc_id, News.id.desc())
    )
    result = await db.execute(query)
    return result.unique().scalars().all()
