# app/models/fiche_actualite.py | Fiche de collecte d'une actualité (ANNEXE 1)
from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import TEXT, Column, DateTime
from sqlalchemy.sql import func
from sqlmodel import Field, SQLModel


class FicheActualite(SQLModel, table=True):
  """
    « Outil de collecte des données pour les actualités de la PDOC » (ANNEXE 1).

    Une fiche par actualité, remplie par l'OSC au moment de la publication :
    identification de l'activité (section A), données chiffrées (B),
    propositions éditoriales (C), fiche de consentement (D) et déclaration de
    l'agent collecteur (E). Les photos sont dans NewsPhoto.

    Pas de Relationship SQLModel ici : la fiche est toujours lue explicitement
    à partir de news_id, ce qui évite d'alourdir le mapper de News.
  """
  id: Optional[int] = Field(default=None, primary_key=True)
  news_id: int = Field(foreign_key="news.id", unique=True, index=True, ondelete="CASCADE")

  # ——— En-tête de la fiche ———
  zone_crasc: Optional[str] = Field(default=None, nullable=True, max_length=200)
  osc_nom: Optional[str] = Field(default=None, nullable=True, max_length=255)
  date_fiche: Optional[date] = Field(default=None, nullable=True)

  # ——— A1. QUOI ? ———
  intitule_activite: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
  objectif_activite: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))

  # ——— A2. QUI ? Les acteurs de l'activité ———
  structure_organisatrice: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
  partenaires: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
  beneficiaires: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
  autorites_presentes: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))

  # ——— A3. QUAND ? La temporalité ———
  date_activite: Optional[date] = Field(default=None, nullable=True)
  heure_debut: Optional[str] = Field(default=None, nullable=True, max_length=5, description="HH:MM")
  heure_fin: Optional[str] = Field(default=None, nullable=True, max_length=5, description="HH:MM")
  duree_totale: Optional[str] = Field(default=None, nullable=True, max_length=50)

  # ——— A4. OÙ ? La localité ———
  region: Optional[str] = Field(default=None, nullable=True, max_length=200)
  departement: Optional[str] = Field(default=None, nullable=True, max_length=200)
  sous_prefecture: Optional[str] = Field(default=None, nullable=True, max_length=200)
  ville: Optional[str] = Field(default=None, nullable=True, max_length=200)
  lieu_precis: Optional[str] = Field(default=None, nullable=True, max_length=255)

  # ——— A5/A6/A7. Pourquoi, comment, quels résultats ———
  problemes_besoins: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
  deroulement: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
  resultats: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))

  # ——— Section B. Données quantitatives ———
  nb_participants: Optional[int] = Field(default=None, nullable=True)
  nb_femmes: Optional[int] = Field(default=None, nullable=True)
  nb_hommes: Optional[int] = Field(default=None, nullable=True)
  nb_moins_35_ans: Optional[int] = Field(default=None, nullable=True)
  nb_personnes_handicap: Optional[int] = Field(default=None, nullable=True)
  nb_osc_representees: Optional[int] = Field(default=None, nullable=True)

  # ——— Section C. Propositions éditoriales ———
  titre_article: Optional[str] = Field(default=None, nullable=True, max_length=255)
  mots_cles: Optional[str] = Field(default=None, nullable=True, max_length=500, description="3 à 5, séparés par des virgules")
  resume: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))

  # ——— Section D. Fiche de consentement signée ———
  fiche_consentement_path: Optional[str] = Field(default=None, nullable=True, max_length=2048)

  # ——— Section E. Déclaration de l'agent collecteur ———
  agent_nom: Optional[str] = Field(default=None, nullable=True, max_length=200)
  agent_fonction: Optional[str] = Field(default=None, nullable=True, max_length=200)
  agent_zone_crasc: Optional[str] = Field(default=None, nullable=True, max_length=200)
  agent_date_collecte: Optional[date] = Field(default=None, nullable=True)
  agent_email: Optional[str] = Field(default=None, nullable=True, max_length=255)
  agent_telephone: Optional[str] = Field(default=None, nullable=True, max_length=50)
  source_verification: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
  # Case d'attestation cochée à l'envoi : tient lieu de signature
  attestation: bool = Field(default=False)
  attestation_le: Optional[datetime] = Field(
    default=None,
    sa_column=Column(DateTime(timezone=True), nullable=True),
  )

  created_at: datetime = Field(
    default_factory=lambda: datetime.now(timezone.utc),
    sa_column=Column(DateTime(timezone=True), server_default=func.now()),
  )

  def __repr__(self) -> str:
    return f"<Fiche actualité #{self.news_id}: {self.intitule_activite}>"


class NewsPhoto(SQLModel, table=True):
  """
    Photo jointe à une actualité (section D de l'ANNEXE 1) : 5 minimum, format
    paysage, renommées [Nom OSC]_[Date]_[Numéro] à l'enregistrement.
  """
  id: Optional[int] = Field(default=None, primary_key=True)
  news_id: int = Field(foreign_key="news.id", index=True, ondelete="CASCADE")
  chemin: str = Field(max_length=2048, description="Chemin relatif dans UPLOAD_DIR")
  nom_fichier: Optional[str] = Field(default=None, nullable=True, max_length=255, description="Nom lisible [Nom OSC]_[Date]_[N°]")
  description: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
  ordre: int = Field(default=0)

  def __repr__(self) -> str:
    return f"<Photo actualité #{self.news_id}: {self.nom_fichier}>"
