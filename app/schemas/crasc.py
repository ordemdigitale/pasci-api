from pydantic import BaseModel, computed_field, field_validator
from app.services import osc_etiquettes
from typing import Any, Dict, Optional, List, Generic, TypeVar, Literal
from datetime import date, datetime
from math import isnan
from sqlmodel import Field
from app.core.config import settings
from app.services.osc_autoevaluation import COULEUR_HEX, calculer_score_autoevaluation, couleur_pour_score

T = TypeVar("T")
NiveauRegroupement = Literal["Simple", "Réseau", "Fédération", "Plateforme", "Confédération"]
AdhesionCrascStatut = Literal["oui", "non", "en_cours"]
EvenementStatut = Literal["realise", "en_cours", "non_realise"]

class PaginatedResponse(BaseModel, Generic[T]):
  items: List[T]
  total: int
  page: int
  size: int
  pages: int


# CRASC Schemas
class CrascBase(BaseModel):
  name: str
  description: Optional[str] = None
  osc_count: Optional[int] = 0
  email_pca: Optional[str] = None

class CrascCreate(CrascBase):
  pass

class CrascRead(CrascBase):
  id: int
  slug: Optional[str] = None
  class Config:
    from_attributes = True

class CrascListRead(CrascRead):
  """
  CRASC de la liste publique, avec ses régions : un CRASC se définit par les
  régions qu'il couvre (carte, filtres, création d'un nouveau CRASC).
  Schéma distinct de `CrascRead` car ce dernier est imbriqué dans les fiches
  OSC, où les régions ne sont pas chargées.
  """
  regions: List["RegionRead"] = []

class CrascReadDetail(CrascBase):
  id: int
  slug: Optional[str] = None
  oscs: Optional[List["OscRead"]] = []
  regions: Optional[List["RegionRead"]] = []
  news: Optional[List["NewsRead"]] = []
  evenements: Optional[List["EvenementRead"]] = []
  videos: Optional[List["CrascVideoRead"]] = []
  class Config:
    from_attributes = True

class CrascContactCreate(BaseModel):
  nom: str
  email: str
  telephone: Optional[str] = None
  objet: str
  message: str

class CrascUpdate(BaseModel):
  name: Optional[str] = None
  description: Optional[str] = None
  osc_count: Optional[int] = None
  email_pca: Optional[str] = None
  # Rattachement des régions : liste complète, les régions absentes sont détachées.
  region_ids: Optional[List[int]] = None


#Region Schemas
class RegionBase(BaseModel):
  name: str
  crasc_id: Optional[int] = Field(default=None, foreign_key="crasc.id")

class RegionCreate(RegionBase):
  pass

class RegionRead(RegionBase):
  id: int
  slug: Optional[str] = None
  class Config:
    from_attributes = True

class RegionReadDetail(RegionBase):
  id: int
  slug: Optional[str] = None
  crasc: Optional["CrascRead"]
  class Config:
    from_attributes = True

class RegionUpdate(BaseModel):
  name: Optional[str] = None
  crasc_id: Optional[int] = None


#OscType Schemas
class OscTypeBase(BaseModel):
  name: str
  description: Optional[str] = None

class OscTypeCreate(OscTypeBase):
  pass

class OscTypeRead(OscTypeBase):
  id: int
  slug: Optional[str] = None
  class Config:
    from_attributes = True

class OscTypeReadDetail(OscTypeBase):
  id: int
  slug: Optional[str] = None
  oscs: Optional[list["OscRead"]] = []
  class Config:
    from_attributes = True

class OscTypeUpdate(BaseModel):
  name: Optional[str] = None
  description: Optional[str] = None


#Osc Schemas
class OscBase(BaseModel):
  name: str
  sigle: Optional[str] = None
  description: Optional[str] = None
  thumbnail_path: Optional[str] = None
  type_id: Optional[int] = Field(default=None, foreign_key="osctype.id")
  crasc_id: Optional[int] = Field(default=None, foreign_key="crasc.id")
  latitude: Optional[float] = None
  longitude: Optional[float] = None
  address: Optional[str] = None
  # Informations de contact pour l'annuaire
  email: Optional[str] = None
  phone: Optional[str] = None
  contact_president: Optional[str] = None
  contact_osc: Optional[str] = None
  contact_1: Optional[str] = None
  contact_2: Optional[str] = None
  region_nom: Optional[str] = None
  departement: Optional[str] = None
  sous_prefecture: Optional[str] = None
  ville: Optional[str] = None
  origine_organisation: Optional[str] = None
  # Champs complémentaires
  website: Optional[str] = None
  reseaux_sociaux: Optional[str] = None
  date_creation: Optional[str] = None
  numero_recepisse: Optional[str] = None
  type_document_formalisation: Optional[str] = None
  document_formalisation_path: Optional[str] = None
  existence_siege: Optional[bool] = None
  manuel_procedures: Optional[bool] = None
  plan_action: Optional[bool] = None
  plan_action_document_path: Optional[str] = None
  rapports_annuels: Optional[bool] = None
  rapports_annuels_document_path: Optional[str] = None
  niveau_couverture: Optional[str] = None
  zone_couverture: Optional[str] = None
  categorie: Optional[str] = None
  domaine_prioritaire: Optional[str] = None
  domaine_prioritaire_2: Optional[str] = None
  domaine_prioritaire_3: Optional[str] = None
  domaine_prioritaire_4: Optional[str] = None
  domaine_prioritaire_5: Optional[str] = None
  nb_membres: Optional[int] = None
  nb_femmes_membres: Optional[int] = None
  nb_hommes_membres: Optional[int] = None
  nb_membres_jeunes: Optional[int] = None
  nb_membres_handicap: Optional[int] = None
  nb_membres_be: Optional[int] = None
  nombre_mandats_be: Optional[int] = None
  nb_personnes_engagees: Optional[int] = None
  nb_cdi: Optional[int] = None
  nb_cdd: Optional[int] = None
  nb_beneficiaires: Optional[int] = None
  nb_femmes_beneficiaires: Optional[int] = None
  nb_jeunes_beneficiaires: Optional[int] = None
  nb_beneficiaires_handicap: Optional[int] = None
  nb_activites: Optional[int] = None
  date_derniere_activite: Optional[str] = None
  budget_annuel: Optional[int] = None
  type_financement: Optional[str] = None
  etat_cotisations: Optional[str] = None
  montant_cotisation: Optional[int] = None
  nom_president: Optional[str] = None
  sexe_president: Optional[str] = None
  mode_designation_president: Optional[str] = None
  date_designation_responsable: Optional[str] = None
  date_prochaine_designation: Optional[str] = None
  duree_mandat_be: Optional[str] = None
  adhesion_crasc: Optional[bool] = None
  adhesion_crasc_statut: Optional[AdhesionCrascStatut] = None
  adhesion_crasc_document_path: Optional[str] = None
  niveau_regroupement: Optional[NiveauRegroupement] = None
  reseau_appartenance: Optional[str] = None
  organes_gouvernance: Optional[str] = None
  pays_couverture: Optional[str] = None
  secteurs_activites: Optional[str] = None
  populations_cibles: Optional[str] = None
  savoir_faire: Optional[str] = None
  axe: Optional[str] = None
  specialites: Optional[str] = None
  plan_action_annee_cours: Optional[bool] = None
  plan_action_annee_cours_details: Optional[str] = None
  difficultes: Optional[str] = None
  recommandations: Optional[str] = None
  recommandations_2: Optional[str] = None
  financement_cotisation: Optional[bool] = None
  financement_dons: Optional[bool] = None
  financement_legs: Optional[bool] = None
  financement_collectivites: Optional[bool] = None
  financement_fonds_propres: Optional[bool] = None
  financement_ong_intl: Optional[bool] = None
  financement_multilateral: Optional[bool] = None
  is_visible: bool = True
  statut_publication: str = "en_attente"

  @computed_field
  @property
  def score_autoevaluation(self) -> int:
    return calculer_score_autoevaluation(
      self.type_document_formalisation,
      self.existence_siege,
      self.manuel_procedures,
      self.plan_action,
      self.rapports_annuels,
      self.adhesion_crasc,
      self.adhesion_crasc_statut,
    )

  @computed_field
  @property
  def etiquettes(self) -> List[str]:
    """OdF, OdJ, OPSH (catégorie) et Faîtière (niveau de regroupement)."""
    return osc_etiquettes.etiquettes(self.categorie, self.niveau_regroupement)

  @computed_field
  @property
  def est_faitiere(self) -> bool:
    return osc_etiquettes.est_faitiere(self.niveau_regroupement)

  @computed_field
  @property
  def couleur_autoevaluation(self) -> str:
    return couleur_pour_score(self.score_autoevaluation)

  @computed_field
  @property
  def couleur_autoevaluation_hex(self) -> str:
    return COULEUR_HEX[self.couleur_autoevaluation]
  
  @field_validator("latitude", "longitude", mode="before")
  @classmethod
  def sanitize_float(cls, v):
    if v is None:
      return None
    try:
      if isnan(float(v)):
        return None
    except (TypeError, ValueError):
      return None
    return v

  @computed_field
  @property
  def thumbnail_url(self) -> Optional[str]:
    """Constructs the full URL path for the thumbnail"""
    if self.thumbnail_path and self.thumbnail_path != "default.png":
      return f"{settings.API_BASE_URL}/static/{self.thumbnail_path}"
    return None

  @computed_field
  @property
  def document_formalisation_url(self) -> Optional[str]:
    if self.document_formalisation_path:
      return f"{settings.API_BASE_URL}/static/{self.document_formalisation_path}"
    return None

  @computed_field
  @property
  def plan_action_document_url(self) -> Optional[str]:
    if self.plan_action_document_path:
      return f"{settings.API_BASE_URL}/static/{self.plan_action_document_path}"
    return None

  @computed_field
  @property
  def rapports_annuels_document_url(self) -> Optional[str]:
    if self.rapports_annuels_document_path:
      return f"{settings.API_BASE_URL}/static/{self.rapports_annuels_document_path}"
    return None

  @computed_field
  @property
  def adhesion_crasc_document_url(self) -> Optional[str]:
    if self.adhesion_crasc_document_path:
      return f"{settings.API_BASE_URL}/static/{self.adhesion_crasc_document_path}"
    return None

class OscCreate(OscBase):
  pass

class PoleMinimal(BaseModel):
  id: int
  name: str
  slug: Optional[str] = None
  class Config:
    from_attributes = True

class OscRead(OscBase):
  id: int
  slug: Optional[str] = None
  poles: Optional[List[PoleMinimal]] = []
  class Config:
    from_attributes = True

class OscReadDetail(OscBase):
  id: int
  slug: Optional[str] = None
  type: Optional[OscTypeRead] = None
  crasc: Optional[CrascRead] = None
  news_items: Optional[List["NewsRead"]] = []

  @field_validator("news_items", mode="before")
  @classmethod
  def _actualites_publiees(cls, valeur):
    """Fiche publique : seulement les actualités validées (pas en attente ni refusées)."""
    if not valeur:
      return valeur
    return [n for n in valeur if getattr(n, "statut_publication", "publie") == "publie"]
  poles: Optional[List[PoleMinimal]] = []
  class Config:
    from_attributes = True

class OscModificationRequestRead(BaseModel):
  id: int
  osc_id: int
  osc_name: Optional[str] = None
  osc_slug: Optional[str] = None
  crasc_id: Optional[int] = None
  status: str
  changes: Dict[str, Any]
  pole_ids: Optional[List[int]] = None
  created_at: datetime
  updated_at: datetime
  reviewed_at: Optional[datetime] = None
  review_comment: Optional[str] = None
    
class OscUpdate(BaseModel):
  name: Optional[str] = None
  sigle: Optional[str] = None
  description: Optional[str] = None
  type_id: Optional[int] = None
  crasc_id: Optional[int] = None
  address: Optional[str] = None
  latitude: Optional[float] = None
  longitude: Optional[float] = None
  email: Optional[str] = None
  phone: Optional[str] = None
  contact_president: Optional[str] = None
  contact_osc: Optional[str] = None
  contact_1: Optional[str] = None
  contact_2: Optional[str] = None
  region_nom: Optional[str] = None
  departement: Optional[str] = None
  sous_prefecture: Optional[str] = None
  ville: Optional[str] = None
  origine_organisation: Optional[str] = None
  website: Optional[str] = None
  reseaux_sociaux: Optional[str] = None
  date_creation: Optional[str] = None
  numero_recepisse: Optional[str] = None
  type_document_formalisation: Optional[str] = None
  document_formalisation_path: Optional[str] = None
  existence_siege: Optional[bool] = None
  manuel_procedures: Optional[bool] = None
  plan_action: Optional[bool] = None
  plan_action_document_path: Optional[str] = None
  rapports_annuels: Optional[bool] = None
  rapports_annuels_document_path: Optional[str] = None
  niveau_couverture: Optional[str] = None
  zone_couverture: Optional[str] = None
  categorie: Optional[str] = None
  domaine_prioritaire: Optional[str] = None
  domaine_prioritaire_2: Optional[str] = None
  domaine_prioritaire_3: Optional[str] = None
  domaine_prioritaire_4: Optional[str] = None
  domaine_prioritaire_5: Optional[str] = None
  nb_membres: Optional[int] = None
  nb_femmes_membres: Optional[int] = None
  nb_hommes_membres: Optional[int] = None
  nb_membres_jeunes: Optional[int] = None
  nb_membres_handicap: Optional[int] = None
  nb_membres_be: Optional[int] = None
  nombre_mandats_be: Optional[int] = None
  nb_personnes_engagees: Optional[int] = None
  nb_cdi: Optional[int] = None
  nb_cdd: Optional[int] = None
  nb_beneficiaires: Optional[int] = None
  nb_femmes_beneficiaires: Optional[int] = None
  nb_jeunes_beneficiaires: Optional[int] = None
  nb_beneficiaires_handicap: Optional[int] = None
  nb_activites: Optional[int] = None
  date_derniere_activite: Optional[str] = None
  budget_annuel: Optional[int] = None
  type_financement: Optional[str] = None
  etat_cotisations: Optional[str] = None
  montant_cotisation: Optional[int] = None
  nom_president: Optional[str] = None
  sexe_president: Optional[str] = None
  mode_designation_president: Optional[str] = None
  date_designation_responsable: Optional[str] = None
  date_prochaine_designation: Optional[str] = None
  duree_mandat_be: Optional[str] = None
  adhesion_crasc: Optional[bool] = None
  adhesion_crasc_statut: Optional[AdhesionCrascStatut] = None
  adhesion_crasc_document_path: Optional[str] = None
  niveau_regroupement: Optional[NiveauRegroupement] = None
  reseau_appartenance: Optional[str] = None
  organes_gouvernance: Optional[str] = None
  pays_couverture: Optional[str] = None
  secteurs_activites: Optional[str] = None
  populations_cibles: Optional[str] = None
  savoir_faire: Optional[str] = None
  axe: Optional[str] = None
  specialites: Optional[str] = None
  plan_action_annee_cours: Optional[bool] = None
  plan_action_annee_cours_details: Optional[str] = None
  difficultes: Optional[str] = None
  recommandations: Optional[str] = None
  recommandations_2: Optional[str] = None


#News Schemas
class NewsBase(BaseModel):
  title: str
  content: Optional[str] = None
  thumbnail_path: Optional[str] = None
  created_at: Optional[datetime] = None
  updated_at: Optional[datetime] = None
  # IDs are optional in the base so they can be omitted in Create/Read if needed
  osc_id: Optional[int] = Field(default=None, foreign_key="osc.id")
  crasc_id: Optional[int] = Field(default=None, foreign_key="crascregion.id")
  date_expiration: Optional[date] = None
  @computed_field
  @property
  def est_archivee(self) -> bool:
    """Date d'expiration passée : l'actualité est dans les archives de l'OSC."""
    return bool(self.date_expiration and self.date_expiration < date.today())
  @computed_field
  @property
  def thumbnail_url(self) -> str:
    """Constructs the full URL path for the frontend"""
    return f"{settings.API_BASE_URL}/static/{self.thumbnail_path}"

class NewsCreate(NewsBase):
    pass

class NewsRead(NewsBase):
  id: int
  slug: Optional[str] = None
  class Config:
    from_attributes = True

class NewsReadDetail(NewsBase):
  id: int
  slug: Optional[str] = None
  crasc: Optional[CrascRead] = None
  osc: Optional[OscRead] = None
  class Config:
    from_attributes = True


class MaNewsRead(NewsReadDetail):
  """Actualité d'une OSC vue par l'OSC elle-même : avec son état de validation."""
  statut_publication: str
  # Motifs cochés lors d'un rejet, pour que l'OSC sache quoi corriger
  motifs_rejet: Optional[str] = None
  motif_rejet_detail: Optional[str] = None


class NewsAdminRead(NewsReadDetail):
  """Actualité dans la liste du back-office : avec son état de validation."""
  statut_publication: str
  motifs_rejet: Optional[str] = None
  motif_rejet_detail: Optional[str] = None


class NewsAdminListe(PaginatedResponse[NewsAdminRead]):
  """Page de la liste du back-office + compteurs sur toutes les actualités (pas seulement la page)."""
  compteurs: Dict[str, int]

class NewsUpdate(BaseModel):
  title: Optional[str] = None
  content: Optional[str] = None
  osc_id: Optional[int] = None
  crasc_id: Optional[int] = None
  date_expiration: Optional[date] = None


# CrascVideo Schemas
class CrascVideoCreate(BaseModel):
  crasc_id: int
  titre: str
  url: str
  description: Optional[str] = None
  ordre: int = 0
  # OSC dont la vidéo rend compte de l'activité (compte pour son dynamisme)
  osc_id: Optional[int] = None

class CrascVideoUpdate(BaseModel):
  titre: Optional[str] = None
  url: Optional[str] = None
  description: Optional[str] = None
  ordre: Optional[int] = None
  osc_id: Optional[int] = None

class CrascVideoRead(BaseModel):
  id: int
  crasc_id: int
  titre: str
  url: str
  description: Optional[str] = None
  ordre: int = 0
  statut_publication: str = "publie"
  osc_id: Optional[int] = None
  created_at: Optional[datetime] = None
  class Config:
    from_attributes = True


# Evenement Schemas
class EvenementBase(BaseModel):
  title: str
  description: Optional[str] = None
  date_debut: datetime
  date_fin: Optional[datetime] = None
  lieu: Optional[str] = None
  statut: EvenementStatut = "en_cours"
  crasc_id: Optional[int] = None
  # OSC dont l'événement annonce l'activité (compte pour son dynamisme)
  osc_id: Optional[int] = None

class EvenementCreate(EvenementBase):
  pass

class EvenementRead(EvenementBase):
  id: int
  created_at: Optional[datetime] = None
  class Config:
    from_attributes = True

class EvenementUpdate(BaseModel):
  title: Optional[str] = None
  description: Optional[str] = None
  date_debut: Optional[datetime] = None
  date_fin: Optional[datetime] = None
  lieu: Optional[str] = None
  statut: Optional[EvenementStatut] = None
  crasc_id: Optional[int] = None
  osc_id: Optional[int] = None
