# app/api/v1/endpoints/news.py | News endpoints
import html
import os
import uuid
from datetime import date, datetime, timezone
from typing import Literal, Optional, List

import slugify
from fastapi import APIRouter, BackgroundTasks, HTTPException, status, UploadFile, Depends, File, Form, Query
from PIL import Image
from sqlalchemy.orm import selectinload
from sqlmodel import desc, func, select, or_
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.database.session import get_db
from app.schemas.fiche_actualite import FicheActualiteComplete
from app.services.file_uploads import save_supporting_document
from app.services.photos_actualite import PHOTOS_MINIMUM, enregistrer_photo
from app.schemas.crasc import (
    NewsRead,
    NewsReadDetail,
    NewsUpdate, MaNewsRead, NewsAdminListe, NewsAdminRead,
)
from app.models.crasc import Crasc, News, Osc
from app.models.fiche_actualite import FicheActualite, NewsPhoto
from app.models.users import User
from app.services.email import send_actualite_rejetee
from app.services.journal import journaliser
from pydantic import BaseModel as PydanticBaseModel
from app.core.auth import get_current_user, get_current_staff_user, get_current_redacteur_or_staff, get_current_redacteur_crasc_or_staff, get_optional_current_user

news_router = APIRouter()

# Configuration for image uploads
ALLOWED_EXTENSIONS = ["jpg", "jpeg", "png", "webp"]
MAX_FILE_SIZE = 5 * 1024 * 1024  # 5MB
THUMBNAIL_SIZE = (800, 600)  # Max dimensions for thumbnails


def validate_and_process_image(file: UploadFile) -> str:
    """
    Validate and process uploaded image
    Returns the saved filename
    Raises HTTPException if validation fails
    """
    # Check file extension
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "type": "validation_error",
                "errors": [{
                    "field": "thumbnail",
                    "message": "Aucun fichier fourni."
                }]
            }
        )

    file_extension = file.filename.split(".")[-1].lower()
    if file_extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "type": "validation_error",
                "errors": [{
                    "field": "thumbnail",
                    "message": f"Format d'image invalide. Formats acceptés: {', '.join(ALLOWED_EXTENSIONS)}."
                }]
            }
        )

    # Check file size
    file.file.seek(0, 2)  # Seek to end
    file_size = file.file.tell()
    file.file.seek(0)  # Reset to beginning

    if file_size > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "type": "validation_error",
                "errors": [{
                    "field": "thumbnail",
                    "message": f"Fichier trop volumineux. Taille maximale: {MAX_FILE_SIZE // (1024*1024)}MB."
                }]
            }
        )

    # Generate unique filename
    filename = f"{uuid.uuid4()}.{file_extension}"
    file_path = os.path.join(settings.UPLOAD_DIR, filename)

    # Save and optimize image
    try:
        with Image.open(file.file) as img:
            # Convert RGBA to RGB if necessary
            if img.mode in ('RGBA', 'LA', 'P'):
                background = Image.new('RGB', img.size, (255, 255, 255))
                if img.mode == 'P':
                    img = img.convert('RGBA')
                background.paste(img, mask=img.split()[-1] if img.mode == 'RGBA' else None)
                img = background

            # Resize if too large
            img.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)

            # Save with optimization
            img.save(file_path, optimize=True, quality=85)

        return filename
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "type": "processing_error",
                "errors": [{
                    "field": "thumbnail",
                    "message": f"Erreur lors du traitement de l'image: {str(e)}"
                }]
            }
        )


def _active():
    """Actualité sans date d'expiration, ou dont la date n'est pas passée."""
    return or_(News.date_expiration.is_(None), News.date_expiration >= date.today())


def _date_expiration(valeur: Optional[str]) -> Optional[date]:
    if not valeur or not valeur.strip():
        return None
    try:
        return date.fromisoformat(valeur.strip()[:10])
    except ValueError:
        raise HTTPException(status_code=422, detail="Date d'expiration invalide (format AAAA-MM-JJ).")


@news_router.post("", response_model=NewsRead, status_code=status.HTTP_201_CREATED)
async def create_news(
    title: Optional[str] = Form(None),
    content: Optional[str] = Form(None),
    thumbnail: Optional[UploadFile] = File(None),
    crasc_id: str = Form(""),
    osc_id: str = Form(""),
    date_expiration: str = Form("", description="AAAA-MM-JJ ; vide = jamais désactivée"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_or_staff),
):
    """
    Create a new news article

    - **title**: Title of the news article (required)
    - **content**: Content of the article
    - **thumbnail**: Image file (optional, max 5MB)
    - **crasc_id**: Associated CRASC ID
    - **osc_id**: Associated OSC ID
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
    
    # Parse IDs
    crasc_id_int = int(crasc_id) if crasc_id and crasc_id != "" else None
    osc_id_int = int(osc_id) if osc_id and osc_id != "" else None

    # Rédacteur CRASC : forcer son propre CRASC
    if current_user.is_redacteur and not current_user.is_staff and not current_user.is_superuser:
        crasc_id_int = current_user.crasc_id

    # Handle image upload
    if thumbnail and thumbnail.filename:
        saved_path = validate_and_process_image(thumbnail)
    else:
        saved_path = "default.png"

    # Si rédacteur → en attente de validation, si staff → publié directement
    statut = "publie" if (current_user.is_staff or current_user.is_superuser) else "en_attente"

    # Create database record
    news_create = News(
        title=title.strip(),
        content=content,
        crasc_id=crasc_id_int,
        osc_id=osc_id_int,
        date_expiration=_date_expiration(date_expiration),
        thumbnail_path=saved_path,
        statut_publication=statut,
        auteur_id=current_user.id,
    )

    # Check for duplicate title
    result = await db.execute(select(News).where(News.title == news_create.title))
    existing_news = result.scalars().first()
    if existing_news:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "type": "duplicate_error",
                "errors": [{
                    "field": "title",
                    "message": "Une actualité avec ce titre existe déjà."
                }]
            }
        )

    try:
        db.add(news_create)
        await db.commit()
        await db.refresh(news_create)
        return news_create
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


async def _osc_du_compte(db: AsyncSession, user: User):
    from app.models.crasc import Osc
    if not user.osc_id:
        raise HTTPException(status_code=403, detail="Réservé aux comptes rattachés à une OSC.")
    osc = (await db.execute(select(Osc).where(Osc.id == user.osc_id))).scalars().first()
    if not osc:
        raise HTTPException(status_code=404, detail="OSC introuvable.")
    return osc


# ——— « Publier mon actualité » : fiche de collecte ANNEXE 1 ———

MOTS_CLES_MIN = 3
MOTS_CLES_MAX = 5


def _texte(valeur: Optional[str]) -> Optional[str]:
    return valeur.strip() if valeur and valeur.strip() else None


def _erreur_champ(champ: str, message: str):
    return HTTPException(
        status_code=422,
        detail={"type": "validation_error", "errors": [{"field": champ, "message": message}]},
    )


def _requis(valeur: Optional[str], champ: str, libelle: str) -> str:
    propre = _texte(valeur)
    if not propre:
        raise _erreur_champ(champ, f"{libelle} est obligatoire.")
    return propre


def _entier(valeur: Optional[str], champ: str, libelle: str) -> Optional[int]:
    propre = _texte(valeur)
    if propre is None:
        return None
    try:
        nombre = int(propre)
    except ValueError:
        raise _erreur_champ(champ, f"{libelle} doit être un nombre entier.")
    if nombre < 0:
        raise _erreur_champ(champ, f"{libelle} ne peut pas être négatif.")
    return nombre


def _date_champ(valeur: Optional[str], champ: str, libelle: str, obligatoire: bool = False) -> Optional[date]:
    propre = _texte(valeur)
    if not propre:
        if obligatoire:
            raise _erreur_champ(champ, f"{libelle} est obligatoire.")
        return None
    try:
        return date.fromisoformat(propre[:10])
    except ValueError:
        raise _erreur_champ(champ, f"{libelle} : date invalide (format AAAA-MM-JJ).")


def _duree_totale(heure_debut: Optional[str], heure_fin: Optional[str], fournie: Optional[str]) -> Optional[str]:
    """Durée saisie si elle existe, sinon calculée à partir des heures."""
    if fournie:
        return fournie[:50]
    if not heure_debut or not heure_fin:
        return None
    try:
        debut_h, debut_m = (int(p) for p in heure_debut.split(":")[:2])
        fin_h, fin_m = (int(p) for p in heure_fin.split(":")[:2])
    except ValueError:
        return None
    minutes = (fin_h * 60 + fin_m) - (debut_h * 60 + debut_m)
    if minutes <= 0:  # activité à cheval sur minuit ou heures incohérentes
        return None
    heures, reste = divmod(minutes, 60)
    if heures and reste:
        return f"{heures} h {reste:02d}"
    return f"{heures} h" if heures else f"{reste} min"


def _mots_cles(valeur: Optional[str]) -> str:
    mots = [m.strip() for m in (_texte(valeur) or "").replace(";", ",").split(",") if m.strip()]
    if not MOTS_CLES_MIN <= len(mots) <= MOTS_CLES_MAX:
        raise _erreur_champ(
            "mots_cles",
            f"Indiquez entre {MOTS_CLES_MIN} et {MOTS_CLES_MAX} mots-clés, séparés par des virgules.",
        )
    return ", ".join(mots)


def _supprimer_fichier(chemin_relatif: Optional[str]) -> None:
    """Nettoyage après un envoi refusé : pas de fichier orphelin dans uploads."""
    if not chemin_relatif:
        return
    chemin = os.path.join(settings.UPLOAD_DIR, chemin_relatif)
    if os.path.exists(chemin):
        os.remove(chemin)


def _contenu_article(fiche: FicheActualite) -> str:
    """
    Pré-rédaction de l'article à partir de la fiche : le point focal CRASC la
    relit et la réécrit dans l'admin avant publication.
    """
    def paragraphes(texte: Optional[str]) -> str:
        if not texte:
            return ""
        return "".join(f"<p>{html.escape(ligne.strip())}</p>" for ligne in texte.splitlines() if ligne.strip())

    def bloc(titre: str, texte: Optional[str]) -> str:
        corps = paragraphes(texte)
        return f"<h3>{html.escape(titre)}</h3>{corps}" if corps else ""

    morceaux = [paragraphes(fiche.resume)]

    lieu = ", ".join(filter(None, [fiche.lieu_precis, fiche.ville, fiche.region]))
    if fiche.date_activite:
        contexte = f"Activité organisée le {fiche.date_activite.strftime('%d/%m/%Y')}"
        if lieu:
            contexte += f" à {lieu}"
        if fiche.structure_organisatrice:
            contexte += f", par {fiche.structure_organisatrice}"
        morceaux.append(f"<p><em>{html.escape(contexte)}.</em></p>")

    morceaux.append(bloc("Objectif de l'activité", fiche.objectif_activite))
    morceaux.append(bloc("Pourquoi cette activité ?", fiche.problemes_besoins))
    morceaux.append(bloc("Déroulement", fiche.deroulement))
    morceaux.append(bloc("Résultats et changements constatés", fiche.resultats))

    if fiche.nb_participants:
        details = []
        for libelle, valeur in (
            ("femmes", fiche.nb_femmes),
            ("hommes", fiche.nb_hommes),
            ("personnes de moins de 35 ans", fiche.nb_moins_35_ans),
            ("personnes vivant avec un handicap", fiche.nb_personnes_handicap),
            ("OSC représentées", fiche.nb_osc_representees),
        ):
            if valeur:
                details.append(f"{valeur} {libelle}")
        phrase = f"{fiche.nb_participants} participants"
        if details:
            phrase += " — dont " + ", ".join(details)
        morceaux.append(bloc("Participation", phrase))

    acteurs = []
    if fiche.partenaires:
        acteurs.append(f"Partenaires : {fiche.partenaires}")
    if fiche.beneficiaires:
        acteurs.append(f"Bénéficiaires : {fiche.beneficiaires}")
    if fiche.autorites_presentes:
        acteurs.append(f"Autorités présentes : {fiche.autorites_presentes}")
    morceaux.append(bloc("Acteurs de l'activité", "\n".join(acteurs)))

    return "".join(m for m in morceaux if m)


@news_router.post("/mon-osc", response_model=MaNewsRead, status_code=status.HTTP_201_CREATED)
async def publier_mon_actualite(
    # ——— En-tête de la fiche ———
    zone_crasc: Optional[str] = Form(None),
    date_fiche: Optional[str] = Form(None),
    # ——— Section A : identification de l'activité ———
    intitule_activite: Optional[str] = Form(None),
    objectif_activite: Optional[str] = Form(None),
    structure_organisatrice: Optional[str] = Form(None),
    partenaires: Optional[str] = Form(None),
    beneficiaires: Optional[str] = Form(None),
    autorites_presentes: Optional[str] = Form(None),
    date_activite: Optional[str] = Form(None),
    heure_debut: Optional[str] = Form(None),
    heure_fin: Optional[str] = Form(None),
    duree_totale: Optional[str] = Form(None),
    region: Optional[str] = Form(None),
    departement: Optional[str] = Form(None),
    sous_prefecture: Optional[str] = Form(None),
    ville: Optional[str] = Form(None),
    lieu_precis: Optional[str] = Form(None),
    problemes_besoins: Optional[str] = Form(None),
    deroulement: Optional[str] = Form(None),
    resultats: Optional[str] = Form(None),
    # ——— Section B : données quantitatives ———
    nb_participants: Optional[str] = Form(None),
    nb_femmes: Optional[str] = Form(None),
    nb_hommes: Optional[str] = Form(None),
    nb_moins_35_ans: Optional[str] = Form(None),
    nb_personnes_handicap: Optional[str] = Form(None),
    nb_osc_representees: Optional[str] = Form(None),
    # ——— Section C : propositions éditoriales ———
    titre_article: Optional[str] = Form(None),
    mots_cles: Optional[str] = Form(None),
    resume: Optional[str] = Form(None),
    # ——— Section D : photos et consentement ———
    photos: List[UploadFile] = File(default_factory=list),
    photo_descriptions: List[str] = Form(default_factory=list),
    fiche_consentement: Optional[UploadFile] = File(None),
    # ——— Section E : déclaration de l'agent collecteur ———
    agent_nom: Optional[str] = Form(None),
    agent_fonction: Optional[str] = Form(None),
    agent_zone_crasc: Optional[str] = Form(None),
    agent_date_collecte: Optional[str] = Form(None),
    agent_email: Optional[str] = Form(None),
    agent_telephone: Optional[str] = Form(None),
    source_verification: Optional[str] = Form(None),
    attestation: str = Form("false"),
    date_expiration: str = Form("", description="AAAA-MM-JJ ; vide = jamais désactivée"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    « Publier mon actualité » : l'OSC remplit la fiche de collecte des données
    pour les actualités de la PDOC (ANNEXE 1). L'actualité est rattachée à
    l'OSC du compte et à son CRASC, et attend la validation du CRASC
    (modération) avant d'être visible sur le site.

    Sont bloquants à l'envoi les éléments qui constituent un motif de rejet :
    identification de l'activité, propositions éditoriales, 5 photos paysage
    minimum, fiche de consentement signée et source de vérification.
    """
    osc = await _osc_du_compte(db, current_user)

    # ——— Section C : le titre de l'article est le titre de l'actualité ———
    titre = _requis(titre_article, "titre_article", "Le titre de l'article")
    if (await db.execute(select(News).where(News.title == titre))).scalars().first():
        raise HTTPException(status_code=409, detail="Une actualité avec ce titre existe déjà.")
    resume_propre = _requis(resume, "resume", "Le résumé / accroche")
    mots_cles_propres = _mots_cles(mots_cles)

    # ——— Section A ———
    intitule = _requis(intitule_activite, "intitule_activite", "L'intitulé de l'activité")
    objectif = _requis(objectif_activite, "objectif_activite", "L'objectif de l'activité")
    organisatrice = _requis(structure_organisatrice, "structure_organisatrice", "La structure organisatrice")
    jour_activite = _date_champ(date_activite, "date_activite", "La date de l'activité", obligatoire=True)
    region_propre = _requis(region, "region", "La région")
    ville_propre = _requis(ville, "ville", "La ville")
    pourquoi = _requis(problemes_besoins, "problemes_besoins", "Les problèmes ou besoins justifiant l'activité")
    comment = _requis(deroulement, "deroulement", "Le déroulement de l'activité")
    quels_resultats = _requis(resultats, "resultats", "Les résultats de l'activité")

    # ——— Section E ———
    agent = _requis(agent_nom, "agent_nom", "Le nom de l'agent collecteur")
    source = _requis(source_verification, "source_verification", "La source de vérification")
    if attestation.strip().lower() not in ("true", "1", "on", "oui"):
        raise _erreur_champ("attestation", "Vous devez attester l'exactitude des informations.")

    # ——— Section D : photos et fiche de consentement ———
    photos_reelles = [p for p in photos if p and p.filename]
    if len(photos_reelles) < PHOTOS_MINIMUM:
        raise _erreur_champ(
            "photos",
            f"{PHOTOS_MINIMUM} photos minimum sont demandées ({len(photos_reelles)} fournie(s)).",
        )
    if not fiche_consentement or not fiche_consentement.filename:
        raise _erreur_champ("fiche_consentement", "La fiche de consentement signée est obligatoire.")

    chemin_consentement = save_supporting_document(
        fiche_consentement,
        field_name="fiche_consentement",
        relative_dir="actualites-consentements",
    )
    photos_enregistrees = []
    try:
        for numero, photo in enumerate(photos_reelles, start=1):
            photos_enregistrees.append(enregistrer_photo(photo, osc.name, jour_activite, numero))
    except HTTPException:
        # Une photo refusée (portrait, format…) ne doit pas laisser les
        # précédentes ni le consentement sur le disque
        for enregistree in photos_enregistrees:
            _supprimer_fichier(enregistree["chemin"])
        _supprimer_fichier(chemin_consentement)
        raise

    news = News(
        title=titre,
        content="",  # rempli juste après, à partir de la fiche
        osc_id=osc.id,
        crasc_id=osc.crasc_id,
        date_expiration=_date_expiration(date_expiration),
        thumbnail_path=photos_enregistrees[0]["chemin"],  # la 1re photo illustre l'actualité
        statut_publication="en_attente",
        auteur_id=current_user.id,
    )
    db.add(news)
    await db.flush()

    fiche = FicheActualite(
        news_id=news.id,
        zone_crasc=_texte(zone_crasc),
        osc_nom=osc.name,
        date_fiche=_date_champ(date_fiche, "date_fiche", "La date de la fiche") or date.today(),
        intitule_activite=intitule,
        objectif_activite=objectif,
        structure_organisatrice=organisatrice,
        partenaires=_texte(partenaires),
        beneficiaires=_texte(beneficiaires),
        autorites_presentes=_texte(autorites_presentes),
        date_activite=jour_activite,
        heure_debut=_texte(heure_debut),
        heure_fin=_texte(heure_fin),
        duree_totale=_duree_totale(_texte(heure_debut), _texte(heure_fin), _texte(duree_totale)),
        region=region_propre,
        departement=_texte(departement),
        sous_prefecture=_texte(sous_prefecture),
        ville=ville_propre,
        lieu_precis=_texte(lieu_precis),
        problemes_besoins=pourquoi,
        deroulement=comment,
        resultats=quels_resultats,
        nb_participants=_entier(nb_participants, "nb_participants", "Le nombre de participants"),
        nb_femmes=_entier(nb_femmes, "nb_femmes", "Le nombre de femmes"),
        nb_hommes=_entier(nb_hommes, "nb_hommes", "Le nombre d'hommes"),
        nb_moins_35_ans=_entier(nb_moins_35_ans, "nb_moins_35_ans", "Le nombre de moins de 35 ans"),
        nb_personnes_handicap=_entier(nb_personnes_handicap, "nb_personnes_handicap", "Le nombre de personnes vivant avec un handicap"),
        nb_osc_representees=_entier(nb_osc_representees, "nb_osc_representees", "Le nombre d'OSC représentées"),
        titre_article=titre,
        mots_cles=mots_cles_propres,
        resume=resume_propre,
        fiche_consentement_path=chemin_consentement,
        agent_nom=agent,
        agent_fonction=_texte(agent_fonction),
        agent_zone_crasc=_texte(agent_zone_crasc) or _texte(zone_crasc),
        agent_date_collecte=_date_champ(agent_date_collecte, "agent_date_collecte", "La date de collecte") or date.today(),
        agent_email=_texte(agent_email) or current_user.email,
        agent_telephone=_texte(agent_telephone),
        source_verification=source,
        attestation=True,
        attestation_le=datetime.now(timezone.utc),
    )
    db.add(fiche)

    for numero, photo in enumerate(photos_enregistrees, start=1):
        description = photo_descriptions[numero - 1] if numero - 1 < len(photo_descriptions) else None
        db.add(NewsPhoto(
            news_id=news.id,
            chemin=photo["chemin"],
            nom_fichier=photo["nom_fichier"],
            description=_texte(description),
            ordre=numero,
        ))

    news.content = _contenu_article(fiche)
    db.add(news)
    await db.commit()

    result = await db.execute(
        select(News).where(News.id == news.id).options(selectinload(News.crasc), selectinload(News.osc))
    )
    return result.scalars().first()


@news_router.get("/{slug}/fiche", response_model=FicheActualiteComplete)
async def fiche_actualite(
    slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Fiche de collecte et photos d'une actualité : relue par le point focal
    CRASC au moment de la validation, et consultable par l'OSC qui l'a envoyée.
    """
    news = (await db.execute(select(News).where(News.slug == slug))).scalars().first()
    if not news:
        raise HTTPException(status_code=404, detail="Actualité introuvable.")

    autorise = (
        current_user.is_staff
        or current_user.is_superuser
        or (current_user.is_redacteur and current_user.crasc_id and current_user.crasc_id == news.crasc_id)
        or (current_user.osc_id and current_user.osc_id == news.osc_id)
    )
    if not autorise:
        raise HTTPException(status_code=403, detail="Accès réservé au CRASC relecteur et à l'OSC autrice.")

    fiche = (await db.execute(select(FicheActualite).where(FicheActualite.news_id == news.id))).scalars().first()
    photos = (await db.execute(
        select(NewsPhoto).where(NewsPhoto.news_id == news.id).order_by(NewsPhoto.ordre)
    )).scalars().all()

    return FicheActualiteComplete(
        news_id=news.id,
        titre=news.title,
        slug=news.slug,
        statut_publication=news.statut_publication,
        fiche=fiche,
        photos=photos,
    )


@news_router.get("/mon-osc", response_model=List[MaNewsRead])
async def mes_actualites(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Actualités de l'OSC du compte, quel que soit leur état (en attente, publiée, refusée)."""
    osc = await _osc_du_compte(db, current_user)
    result = await db.execute(
        select(News).where(News.osc_id == osc.id)
        .options(selectinload(News.crasc), selectinload(News.osc))
        .order_by(desc(News.created_at))
    )
    return result.scalars().all()


@news_router.get("", response_model=List[NewsReadDetail], status_code=status.HTTP_200_OK)
async def get_all_news(
    skip: int = Query(0, ge=0, description="Nombre d'articles à ignorer"),
    limit: int = Query(20, ge=1, le=100, description="Nombre d'articles à retourner"),
    crasc_id: Optional[int] = Query(None, description="Filtrer par CRASC ID"),
    osc_id: Optional[int] = Query(None, description="Filtrer par OSC ID"),
    search: Optional[str] = Query(None, description="Rechercher dans titre/contenu"),
    sort_by: str = Query("created_at", description="Champ de tri (created_at, title)"),
    sort_order: str = Query("desc", description="Ordre de tri (asc, desc)"),
    statut: str = Query("actives", description="actives (par défaut) | archives | toutes"),
    db: AsyncSession = Depends(get_db)
):
    """
    Get all news articles with filtering and pagination

    - **skip**: Number of records to skip (pagination)
    - **limit**: Maximum number of records to return (max 100)
    - **crasc_id**: Filter by CRASC
    - **osc_id**: Filter by OSC
    - **search**: Search in title and content
    - **sort_by**: Sort field (created_at, title)
    - **sort_order**: Sort order (asc, desc)
    """
    # Base query with relationships — public : uniquement publiés
    query = select(News).options(
        selectinload(News.crasc),
        selectinload(News.osc)
    ).where(News.statut_publication == "publie")

    # Désactivation automatique : les actualités expirées passent dans les archives
    if statut == "archives":
        query = query.where(~_active())
    elif statut != "toutes":
        query = query.where(_active())

    # Apply filters
    if crasc_id:
        query = query.where(News.crasc_id == crasc_id)

    if osc_id:
        query = query.where(News.osc_id == osc_id)

    if search:
        search_term = f"%{search}%"
        query = query.where(
            or_(
                News.title.ilike(search_term),
                News.content.ilike(search_term)
            )
        )

    # Apply sorting
    if sort_by == "title":
        order_column = News.title
    else:  # default to created_at
        order_column = News.created_at

    if sort_order == "asc":
        query = query.order_by(order_column.asc())
    else:
        query = query.order_by(order_column.desc())

    # Apply pagination
    query = query.offset(skip).limit(limit)

    result = await db.execute(query)
    news_list = result.scalars().all()

    return news_list


@news_router.get("/spotlight", response_model=List[NewsReadDetail], status_code=status.HTTP_200_OK)
async def get_spotlight_news_per_crasc(db: AsyncSession = Depends(get_db)):
    """
    Get spotlight news - one latest news per CRASC
    Useful for homepage/dashboard displays
    """
    query = (
        select(News)
        .distinct(News.crasc_id)
        .where(News.crasc_id.is_not(None), News.statut_publication == "publie", _active())
        .options(selectinload(News.crasc), selectinload(News.osc))
        .order_by(News.crasc_id, News.id.desc())
    )

    result = await db.execute(query)
    news_items = result.unique().scalars().all()

    return news_items


@news_router.get("/recent", response_model=List[NewsReadDetail], status_code=status.HTTP_200_OK)
async def get_recent_news(
    limit: int = Query(5, ge=1, le=20, description="Nombre d'articles récents"),
    db: AsyncSession = Depends(get_db)
):
    """
    Get most recent news articles
    """
    query = (
        select(News)
        .where(News.statut_publication == "publie", _active())
        .options(selectinload(News.crasc), selectinload(News.osc))
        .order_by(desc(News.created_at))
        .limit(limit)
    )

    result = await db.execute(query)
    news_list = result.scalars().all()

    return news_list


@news_router.get("/compte")
async def compter_news(
    crasc_id: Optional[int] = Query(None),
    osc_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Nombre d'actualités en ligne (publiées, non archivées) : compteurs du site, sans limite de page."""
    query = select(func.count(News.id)).where(News.statut_publication == "publie", _active())
    if crasc_id:
        query = query.where(News.crasc_id == crasc_id)
    if osc_id:
        query = query.where(News.osc_id == osc_id)
    return {"total": (await db.execute(query)).scalar_one()}


@news_router.get("/admin/liste", response_model=NewsAdminListe)
async def lister_news_admin(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    search: Optional[str] = Query(None, description="Titre, texte, CRASC ou OSC"),
    statut_publication: Optional[Literal["publie", "en_attente", "rejete", "depublie"]] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_or_staff),
):
    """
    Liste paginée du back-office : toutes les actualités (publiées, en attente,
    rejetées, archivées), les plus récentes d'abord. Un compte rattaché à un
    CRASC ne voit que celles de son CRASC. Les compteurs portent sur toutes les
    actualités visibles par le compte, pas seulement sur la page.
    """
    portee = []
    if not current_user.is_superuser and current_user.crasc_id:
        portee.append(News.crasc_id == current_user.crasc_id)

    compteurs = (await db.execute(
        select(
            func.count(News.id),
            func.count(News.id).filter(News.crasc_id.is_not(None)),
            func.count(News.id).filter(News.osc_id.is_not(None)),
            func.count(News.id).filter(News.created_at >= func.date_trunc("month", func.now())),
            func.count(News.id).filter(News.statut_publication == "en_attente"),
            func.count(News.id).filter(News.statut_publication == "depublie"),
        ).where(*portee)
    )).one()

    filtres = list(portee)
    if statut_publication:
        filtres.append(News.statut_publication == statut_publication)
    if search and search.strip():
        motif = f"%{search.strip()}%"
        filtres.append(or_(
            News.title.ilike(motif),
            News.content.ilike(motif),
            News.crasc.has(Crasc.name.ilike(motif)),
            News.osc.has(Osc.name.ilike(motif)),
        ))
    total = (await db.execute(select(func.count(News.id)).where(*filtres))).scalar_one()
    items = (await db.execute(
        select(News).where(*filtres)
        .options(selectinload(News.crasc), selectinload(News.osc))
        .order_by(News.created_at.desc(), News.id.desc())
        .offset((page - 1) * size).limit(size)
    )).scalars().all()
    return {
        "items": items,
        "total": total,
        "page": page,
        "size": size,
        "pages": max(1, -(-total // size)),
        "compteurs": {
            "total": compteurs[0],
            "crasc": compteurs[1],
            "osc": compteurs[2],
            "ce_mois": compteurs[3],
            "en_attente": compteurs[4],
            "depubliees": compteurs[5],
        },
    }


class MotifRejetRead(PydanticBaseModel):
    code: str
    libelle: str


MOTIFS_REJET_ACTUALITE = {
    "consentement": "Absence de fiche de consentement",
    "politique": "Article à caractère politique",
    "donnees_sensibles": "Données sensibles",
    "donnees_incoherentes": "Données incohérentes",
    "source_verification": "Absence de source de vérification",
    "autre": "Autre",
}


def _libelles_motifs(codes: List[str], detail: Optional[str] = None) -> List[str]:
    """Libellés lisibles des motifs cochés, la précision suivant « Autre »."""
    libelles = []
    for code in codes:
        libelle = MOTIFS_REJET_ACTUALITE.get(code)
        if not libelle:
            continue
        if code == "autre" and detail:
            libelle = f"{libelle} : {detail.strip()}"
        libelles.append(libelle)
    return libelles


@news_router.get("/motifs-rejet", response_model=List[MotifRejetRead])
async def lister_motifs_rejet():
    """Motifs de rejet proposés au point focal lors de la modération."""
    return [MotifRejetRead(code=code, libelle=libelle) for code, libelle in MOTIFS_REJET_ACTUALITE.items()]


@news_router.get("/{news_slug}", response_model=NewsReadDetail, status_code=status.HTTP_200_OK)
async def get_single_news(
    news_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Get a single news article by slug
    """
    query = select(News).where(News.slug == news_slug).options(
        selectinload(News.crasc),
        selectinload(News.osc)
    )

    result = await db.execute(query)
    news = result.scalar_one_or_none()

    if not news:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Actualité non trouvée."
        )
    can_view_pending = bool(
        current_user
        and (
            current_user.is_staff
            or current_user.is_superuser
            or (current_user.is_redacteur and current_user.crasc_id == news.crasc_id)
        )
    )
    if news.statut_publication != "publie" and not can_view_pending:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Actualité non trouvée.")

    return news


async def get_news_update_form(
    title: Optional[str] = Form(None),
    content: Optional[str] = Form(None),
    crasc_id: str = Form(""),
    osc_id: str = Form(""),
    date_expiration: Optional[str] = Form(None),
) -> NewsUpdate:
    """Parse form data into NewsUpdate"""
    # Only include fields that are actually provided
    update_dict = {}
    
    if title is not None:
        update_dict["title"] = title
    
    if content is not None:
        update_dict["content"] = content
    
    # Parse IDs - only include if provided
    if crasc_id and crasc_id != "":
        update_dict["crasc_id"] = int(crasc_id)
    
    if osc_id and osc_id != "":
        update_dict["osc_id"] = int(osc_id)

    # Champ envoyé vide : l'actualité n'expire plus
    if date_expiration is not None:
        update_dict["date_expiration"] = _date_expiration(date_expiration)

    return NewsUpdate(**update_dict)


@news_router.patch("/{news_slug}", response_model=NewsReadDetail, status_code=status.HTTP_200_OK)
async def update_news(
    news_slug: str,
    news_update: NewsUpdate = Depends(get_news_update_form),
    thumbnail: Optional[UploadFile] = File(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
):
    """
    Update a news article

    - **title**: New title (optional)
    - **content**: New content (optional)
    - **thumbnail**: New image (optional)
    - **crasc_id**: New CRASC association (optional)
    - **osc_id**: New OSC association (optional)
    """
    # Fetch existing news
    result = await db.execute(
        select(News).where(News.slug == news_slug).options(
            selectinload(News.crasc),
            selectinload(News.osc)
        )
    )
    news = result.scalars().first()

    if not news:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Actualité non trouvée."
        )

    # Rédacteur CRASC : vérifier l'appartenance
    is_redacteur_only = current_user.is_redacteur and not current_user.is_staff and not current_user.is_superuser
    if current_user.is_redacteur and not current_user.is_staff and not current_user.is_superuser:
        if news.crasc_id != current_user.crasc_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Vous ne pouvez modifier que les actualités de votre CRASC."
            )

    # Handle thumbnail upload
    if thumbnail and thumbnail.filename:
        saved_path = validate_and_process_image(thumbnail)
        news.thumbnail_path = saved_path

    # Update other fields (only fields that were provided in the form)
    update_data = news_update.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(news, key, value)
    if is_redacteur_only:
        news.statut_publication = "en_attente"
        news.auteur_id = news.auteur_id or current_user.id

    # Update slug if title changed
    if "title" in update_data:
        news.slug = slugify.slugify(news.title)

    # Update timestamp
    news.updated_at = datetime.now()

    try:
        await db.commit()
        await db.refresh(news)
        return news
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


@news_router.get("/admin/en-attente", response_model=List[NewsReadDetail])
async def list_news_en_attente(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
):
    """
    Actualités en attente de validation. Le point focal du CRASC y accède
    aussi, limité à son CRASC, pour pouvoir rejeter un article.
    """
    query = select(News).where(News.statut_publication == "en_attente").options(selectinload(News.crasc), selectinload(News.osc)).order_by(News.created_at.asc())
    if not current_user.is_superuser:
        query = query.where(News.crasc_id == current_user.crasc_id)
    result = await db.execute(query)
    return result.scalars().all()


# Motifs de rejet d'un article, cochés par le point focal lors de la modération
async def _destinataires_rejet(db: AsyncSession, news: News) -> List[str]:
    """
    Point focal communication à prévenir d'un rejet : l'auteur de l'actualité ;
    pour les actualités antérieures (sans auteur), les rédacteurs du CRASC,
    à défaut le compte de l'OSC.
    """
    if news.auteur_id:
        auteur = await db.get(User, news.auteur_id)
        if auteur and auteur.email and auteur.is_active:
            return [auteur.email]
    for condition in (
        (User.crasc_id == news.crasc_id) & (User.is_redacteur == True) if news.crasc_id else None,
        User.osc_id == news.osc_id if news.osc_id else None,
    ):
        if condition is None:
            continue
        emails = (await db.execute(select(User.email).where(condition, User.is_active == True))).scalars().all()
        if emails:
            return sorted(set(emails))
    return []


@news_router.patch("/{news_slug}/valider", response_model=NewsReadDetail)
async def valider_news(
    news_slug: str,
    background_tasks: BackgroundTasks,
    action: str = Query(..., description="publie ou rejete"),
    motif: Optional[str] = Query(None, max_length=1000, description="Précision libre du motif de rejet"),
    motifs: Optional[str] = Query(
        None,
        max_length=500,
        description="Codes des motifs cochés, séparés par des virgules (voir GET /news/motifs-rejet)",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_redacteur_crasc_or_staff),
):
    """
    Approuver ou rejeter une actualité.

    La publication reste réservée au staff. Le **point focal** du CRASC
    (rédacteur rattaché à un CRASC) peut en revanche rejeter un article de
    son CRASC : le rejet motivé part par courriel à l'expéditeur, c'est-à-dire
    au compte qui a soumis l'article.
    """
    if action not in ("publie", "rejete"):
        raise HTTPException(status_code=400, detail="Action invalide. Utilisez 'publie' ou 'rejete'.")

    est_point_focal = not (current_user.is_staff or current_user.is_superuser)
    if est_point_focal and action != "rejete":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Le point focal peut rejeter un article ; sa publication revient au CRASC.",
        )

    codes = [c.strip() for c in (motifs or "").split(",") if c.strip()]
    inconnus = [c for c in codes if c not in MOTIFS_REJET_ACTUALITE]
    if inconnus:
        raise HTTPException(status_code=400, detail=f"Motif de rejet inconnu : {', '.join(inconnus)}")
    if action == "rejete" and not codes and not (motif or "").strip():
        raise HTTPException(status_code=400, detail="Indiquez au moins un motif de rejet.")
    result = await db.execute(
        select(News).where(News.slug == news_slug).options(selectinload(News.crasc), selectinload(News.osc))
    )
    news = result.scalar_one_or_none()
    if not news:
        raise HTTPException(status_code=404, detail="Actualité non trouvée.")
    # Un admin CRASC ou un point focal ne modère que les actualités de son CRASC
    if not current_user.is_superuser and news.crasc_id != current_user.crasc_id:
        raise HTTPException(status_code=403, detail="Vous ne pouvez modérer que les actualités de votre CRASC.")
    news.statut_publication = action
    news.updated_at = datetime.now()
    if action == "rejete":
        news.motifs_rejet = ",".join(codes) or None
        news.motif_rejet_detail = (motif or "").strip() or None
    else:
        # Un article republié ne doit pas conserver les motifs de son rejet
        news.motifs_rejet = None
        news.motif_rejet_detail = None
    await db.commit()
    await db.refresh(news)

    await journaliser(
        db,
        current_user,
        action="actualite_publiee" if action == "publie" else "actualite_rejetee",
        cible_type="actualite",
        cible_id=str(news.id),
        cible_libelle=news.title,
        details=" · ".join(_libelles_motifs(codes, news.motif_rejet_detail)) or news.motif_rejet_detail,
    )

    if action == "rejete":
        libelles = _libelles_motifs(codes, news.motif_rejet_detail)
        for email in await _destinataires_rejet(db, news):
            background_tasks.add_task(
                send_actualite_rejetee,
                destinataire=email,
                titre=news.title,
                contenu=news.content or "",
                motif=(motif or "").strip() or None,
                motifs=libelles,
                crasc=news.crasc.name if news.crasc else None,
                osc=news.osc.name if news.osc else None,
            )
    return news


@news_router.patch("/{news_slug}/publication", response_model=NewsAdminRead)
async def changer_publication_news(
    news_slug: str,
    action: Literal["depublier", "republier"] = Query(..., description="depublier ou republier"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """
    Retirer un article de la publication, ou le remettre en ligne.

    Dépublier n'est pas rejeter : l'article reste intact, aucun motif n'est
    exigé et aucun courriel n'est envoyé à son auteur. Il quitte simplement
    les listes publiques jusqu'à ce qu'on le republie.
    """
    result = await db.execute(
        select(News).where(News.slug == news_slug).options(selectinload(News.crasc), selectinload(News.osc))
    )
    news = result.scalar_one_or_none()
    if not news:
        raise HTTPException(status_code=404, detail="Actualité non trouvée.")
    if not current_user.is_superuser and news.crasc_id != current_user.crasc_id:
        raise HTTPException(status_code=403, detail="Vous ne pouvez gérer que les actualités de votre CRASC.")

    if action == "depublier":
        if news.statut_publication != "publie":
            raise HTTPException(status_code=400, detail="Seul un article publié peut être dépublié.")
        news.statut_publication = "depublie"
    else:
        if news.statut_publication not in ("depublie", "rejete"):
            raise HTTPException(status_code=400, detail="Cet article n'est pas dépublié.")
        news.statut_publication = "publie"
        # Un article republié ne conserve pas les motifs de son rejet
        news.motifs_rejet = None
        news.motif_rejet_detail = None
    news.updated_at = datetime.now(timezone.utc)

    await db.commit()
    await db.refresh(news)

    await journaliser(
        db,
        current_user,
        action="actualite_depubliee" if action == "depublier" else "actualite_republiee",
        cible_type="actualite",
        cible_id=str(news.id),
        cible_libelle=news.title,
    )
    return news


@news_router.delete("/{news_slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_news(
    news_slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_staff_user),
):
    """
    Delete a news article by slug (staff only)
    """
    result = await db.execute(select(News).where(News.slug == news_slug))
    news = result.scalar_one_or_none()

    if not news:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Actualité '{news_slug}' non trouvée."
        )

    await db.delete(news)
    await db.commit()
    return None
