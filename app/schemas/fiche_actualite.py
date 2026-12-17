# app/schemas/fiche_actualite.py | Fiche de collecte d'une actualité (ANNEXE 1)
from datetime import date, datetime
from typing import List, Optional

from pydantic import BaseModel, computed_field

from app.core.config import settings


class NewsPhotoRead(BaseModel):
  id: int
  chemin: str
  nom_fichier: Optional[str] = None
  description: Optional[str] = None
  ordre: int = 0

  @computed_field
  @property
  def url(self) -> str:
    return f"{settings.API_BASE_URL}/static/{self.chemin}"

  class Config:
    from_attributes = True


class FicheActualiteRead(BaseModel):
  """Fiche de collecte telle qu'elle est relue par le point focal CRASC."""
  id: int
  news_id: int

  zone_crasc: Optional[str] = None
  osc_nom: Optional[str] = None
  date_fiche: Optional[date] = None

  intitule_activite: Optional[str] = None
  objectif_activite: Optional[str] = None

  structure_organisatrice: Optional[str] = None
  partenaires: Optional[str] = None
  beneficiaires: Optional[str] = None
  autorites_presentes: Optional[str] = None

  date_activite: Optional[date] = None
  heure_debut: Optional[str] = None
  heure_fin: Optional[str] = None
  duree_totale: Optional[str] = None

  region: Optional[str] = None
  departement: Optional[str] = None
  sous_prefecture: Optional[str] = None
  ville: Optional[str] = None
  lieu_precis: Optional[str] = None

  problemes_besoins: Optional[str] = None
  deroulement: Optional[str] = None
  resultats: Optional[str] = None

  nb_participants: Optional[int] = None
  nb_femmes: Optional[int] = None
  nb_hommes: Optional[int] = None
  nb_moins_35_ans: Optional[int] = None
  nb_personnes_handicap: Optional[int] = None
  nb_osc_representees: Optional[int] = None

  titre_article: Optional[str] = None
  mots_cles: Optional[str] = None
  resume: Optional[str] = None

  fiche_consentement_path: Optional[str] = None

  agent_nom: Optional[str] = None
  agent_fonction: Optional[str] = None
  agent_zone_crasc: Optional[str] = None
  agent_date_collecte: Optional[date] = None
  agent_email: Optional[str] = None
  agent_telephone: Optional[str] = None
  source_verification: Optional[str] = None
  attestation: bool = False
  attestation_le: Optional[datetime] = None

  @computed_field
  @property
  def fiche_consentement_url(self) -> Optional[str]:
    if self.fiche_consentement_path:
      return f"{settings.API_BASE_URL}/static/{self.fiche_consentement_path}"
    return None

  class Config:
    from_attributes = True


class FicheActualiteComplete(BaseModel):
  """Fiche + photos d'une actualité."""
  news_id: int
  titre: Optional[str] = None
  slug: Optional[str] = None
  statut_publication: Optional[str] = None
  fiche: Optional[FicheActualiteRead] = None
  photos: List[NewsPhotoRead] = []
