# app/schemas/formation.py
"""
Pydantic schemas for Formation model
"""
from datetime import datetime
from typing import Literal, Optional, List
from uuid import UUID
from pydantic import BaseModel, Field, computed_field, field_validator
from app.core.config import settings


# ── Catalogue ─────────────────────────────────────────────────

class CatalogueFormationRead(BaseModel):
    id: int
    titre: str
    description: Optional[str] = None
    fichier_path: str
    is_active: bool
    created_at: datetime

    @computed_field
    @property
    def fichier_url(self) -> str:
        return f"{settings.API_BASE_URL}/static/{self.fichier_path}"

    class Config:
        from_attributes = True


# ── Rubrique ──────────────────────────────────────────────────

class FormationRubriqueCreate(BaseModel):
    name: str
    description: Optional[str] = None
    color: Optional[str] = "#E05017"
    is_active: bool = True


class FormationRubriqueRead(BaseModel):
    id: int
    name: str
    slug: str
    description: Optional[str] = None
    color: Optional[str] = None
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True


class FormationRubriqueUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    color: Optional[str] = None
    is_active: Optional[bool] = None


# ── Inscription ────────────────────────────────────────────────

CATEGORIES_ACTEURS = (
    "Organisation de la Société Civile OSC",
    "Acteurs étatiques",
    "Partenaires Techniques et Financiers PTF",
    "Grand public",
)
# Catégories comptées comme « OSC formées » (« OSC » : anciennes inscriptions)
CATEGORIES_OSC = ("Organisation de la Société Civile OSC", "OSC")


class FormationInscriptionCreate(BaseModel):
    """Tous les champs sont obligatoires (retours PdoC)."""
    participant_nom: str = Field(..., min_length=1)
    participant_prenoms: str = Field(..., min_length=1)
    participant_email: str = Field(..., min_length=3)
    participant_phone: str = Field(..., min_length=8, description="Contact téléphonique")
    categorie_acteur: str
    # Structure représentée ; facultative pour le grand public
    organisation: Optional[str] = Field(default=None, max_length=300)
    zone_crasc: Optional[str] = Field(default=None, max_length=50)
    # resident : habite la ville où se tient la formation ; sinon non_resident
    residence: Optional[Literal["resident", "non_resident"]] = None
    # Mode suivi : obligatoire pour une formation hybride, déduit sinon
    mode_participation: Optional[Literal["presentiel", "en_ligne"]] = None
    # Compat backward : si fourni directement
    participant_name: Optional[str] = None

    @field_validator("participant_nom", "participant_prenoms", "participant_email", "participant_phone")
    @classmethod
    def _non_vide(cls, valeur: str) -> str:
        if not valeur or not valeur.strip():
            raise ValueError("Ce champ est obligatoire.")
        return valeur.strip()

    @field_validator("categorie_acteur")
    @classmethod
    def _categorie_connue(cls, valeur: str) -> str:
        if valeur not in CATEGORIES_ACTEURS:
            raise ValueError(f"Catégorie d'acteurs inconnue : {', '.join(CATEGORIES_ACTEURS)}.")
        return valeur


class FormationInscriptionRead(BaseModel):
    id: int
    formation_id: int
    user_id: Optional[UUID] = None
    participant_name: str
    participant_nom: Optional[str] = None
    participant_prenoms: Optional[str] = None
    participant_email: str
    participant_phone: Optional[str] = None
    categorie_acteur: Optional[str] = None
    organisation: Optional[str] = None
    zone_crasc: Optional[str] = None
    residence: Optional[str] = None
    mode_participation: Optional[str] = None
    is_completed: bool
    completed_at: Optional[datetime] = None
    certificate_issued: bool
    # Paiement
    payment_status: str
    payment_transaction_id: Optional[str] = None
    payment_amount: Optional[float] = None
    payment_date: Optional[datetime] = None
    payment_operator: Optional[str] = None
    created_at: datetime
    # Renseigné dans les listes multi-formations (paiements à valider)
    formation_title: Optional[str] = None

    class Config:
        from_attributes = True


class FormationAvisCreate(BaseModel):
    note: int = Field(ge=1, le=5)
    commentaire: Optional[str] = None


class FormationAvisRead(BaseModel):
    id: int
    formation_id: int
    participant_name: str
    note: int
    commentaire: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class PaiementInitierResponse(BaseModel):
    """Réponse lors de l'initiation d'un paiement CinetPay"""
    inscription_id: int
    payment_url: str
    transaction_id: str
    amount: float
    currency: str
    cinetpay_configured: bool  # False = mode simulation (pas encore d'API)


class PaiementWebhookPayload(BaseModel):
    """Payload reçu par CinetPay v1 après paiement (notify_url)"""
    notify_token: str          # token à vérifier contre celui stocké à l'initiation
    transaction_id: str        # ID CinetPay de la transaction
    merchant_transaction_id: str  # notre ID (PASCI-...)
    user: Optional[dict] = None


# ── Certificat ─────────────────────────────────────────────────

class CertificatRead(BaseModel):
    id: int
    code: str
    inscription_id: int
    formation_title: str
    participant_name: str
    participant_email: str
    issued_at: datetime

    class Config:
        from_attributes = True


class FormationBase(BaseModel):
    """Base Formation schema"""
    title: str = Field(..., min_length=3, max_length=200)
    description: Optional[str] = None
    trainer: Optional[str] = Field(None, max_length=200)
    location: Optional[str] = Field(None, max_length=200)
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None
    registration_deadline: Optional[datetime] = None
    max_participants: Optional[int] = Field(None, ge=1)
    # Formation hybride : quota distinct par mode
    max_presentiel: Optional[int] = Field(None, ge=0)
    max_en_ligne: Optional[int] = Field(None, ge=0)
    registration_link: Optional[str] = Field(None, max_length=500)
    materials_link: Optional[str] = Field(None, max_length=500)
    is_published: bool = False
    type: str = Field(default="gratuite")  # "gratuite" ou "payante"
    price: Optional[float] = None
    rubrique_id: Optional[int] = None
    categorie: Optional[str] = None
    lien_visio: Optional[str] = Field(None, max_length=500)
    mode: Optional[str] = None
    duree_heures: Optional[float] = Field(None, ge=0)
    document_delivre: Optional[str] = None
    competences_requises: Optional[str] = None
    chronogramme: Optional[str] = None
    is_pinned: bool = False
    tous_crasc: bool = False


class FormationCreate(FormationBase):
    """Schema for creating a formation"""
    crasc_id: Optional[int] = None
    osc_id: Optional[int] = None


class FormationUpdate(BaseModel):
    """Schema for updating a formation"""
    title: Optional[str] = Field(None, min_length=3, max_length=200)
    description: Optional[str] = None
    trainer: Optional[str] = Field(None, max_length=200)
    location: Optional[str] = Field(None, max_length=200)
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None
    registration_deadline: Optional[datetime] = None
    max_participants: Optional[int] = Field(None, ge=1)
    max_presentiel: Optional[int] = Field(None, ge=0)
    max_en_ligne: Optional[int] = Field(None, ge=0)
    current_participants: Optional[int] = Field(None, ge=0)
    registration_link: Optional[str] = Field(None, max_length=500)
    materials_link: Optional[str] = Field(None, max_length=500)
    is_published: Optional[bool] = None
    is_full: Optional[bool] = None
    is_completed: Optional[bool] = None
    type: Optional[str] = None
    price: Optional[float] = None
    rubrique_id: Optional[int] = None
    crasc_id: Optional[int] = None
    osc_id: Optional[int] = None
    categorie: Optional[str] = None
    lien_visio: Optional[str] = Field(None, max_length=500)
    mode: Optional[str] = None
    duree_heures: Optional[float] = Field(None, ge=0)
    document_delivre: Optional[str] = None
    competences_requises: Optional[str] = None
    chronogramme: Optional[str] = None
    is_pinned: Optional[bool] = None
    tous_crasc: Optional[bool] = None


class FormationRead(FormationBase):
    """Schema for reading a formation"""
    id: int
    slug: str
    current_participants: int
    is_full: bool
    is_completed: bool
    thumbnail_path: str
    rubrique_id: Optional[int] = None
    crasc_id: Optional[int] = None
    osc_id: Optional[int] = None
    note_minimale: int = 70
    created_at: datetime
    updated_at: datetime

    # Mêmes règles que l'API (services/formation_acces) : affichage et
    # contrôles d'inscription ne peuvent pas diverger.
    @computed_field
    @property
    def est_terminee(self) -> bool:
        """Cochée « terminée » ou date de fin (à défaut, de début) passée."""
        from app.services.formation_acces import est_terminee
        return est_terminee(self)

    @computed_field
    @property
    def inscriptions_ouvertes(self) -> bool:
        """Non terminée, non complète et date limite d'inscription non dépassée."""
        from app.services.formation_acces import inscriptions_ouvertes
        return inscriptions_ouvertes(self)

    @computed_field
    @property
    def thumbnail_url(self) -> Optional[str]:
        """Generate full URL for thumbnail image"""
        if self.thumbnail_path and self.thumbnail_path != "default.png":
            return f"{settings.API_BASE_URL}/static/{self.thumbnail_path}"
        return None

    class Config:
        from_attributes = True


class CrascSimple(BaseModel):
    """Simple CRASC schema for relations"""
    id: int
    name: str
    slug: str

    class Config:
        from_attributes = True


class OscSimple(BaseModel):
    """Simple OSC schema for relations"""
    id: int
    name: str
    slug: str

    class Config:
        from_attributes = True


# ── Modules & Leçons ───────────────────────────────────────────

class FormationLeconCreate(BaseModel):
    title: str
    type: str = "text"  # "video" | "pdf" | "text"
    content: Optional[str] = None
    duration_minutes: Optional[int] = None
    is_preview: bool = False
    order: int = 0


class FormationLeconUpdate(BaseModel):
    title: Optional[str] = None
    type: Optional[str] = None
    content: Optional[str] = None
    duration_minutes: Optional[int] = None
    is_preview: Optional[bool] = None
    order: Optional[int] = None


class FormationLeconRead(BaseModel):
    id: int
    module_id: int
    title: str
    type: str
    content: Optional[str] = None
    file_path: Optional[str] = None
    duration_minutes: Optional[int] = None
    is_preview: bool
    order: int
    created_at: datetime
    # True : contenu masqué (pas inscrit ou paiement non validé)
    verrouillee: bool = False

    @computed_field
    @property
    def file_url(self) -> Optional[str]:
        if self.file_path:
            return f"{settings.API_BASE_URL}/static/{self.file_path}"
        return None

    class Config:
        from_attributes = True


class FormationModuleCreate(BaseModel):
    title: str
    description: Optional[str] = None
    order: int = 0


class FormationModuleUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    order: Optional[int] = None


class FormationModuleRead(BaseModel):
    id: int
    formation_id: int
    title: str
    description: Optional[str] = None
    order: int
    lecons: List[FormationLeconRead] = []
    created_at: datetime

    class Config:
        from_attributes = True


class FormationReadWithRelations(FormationRead):
    """Formation with CRASC, OSC and Rubrique details"""
    rubrique: Optional[FormationRubriqueRead] = None
    crasc: Optional[CrascSimple] = None
    osc: Optional[OscSimple] = None
