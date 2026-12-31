# models/osc_historique.py | Historique des bonnes pratiques d'une OSC
"""
Historique daté des éléments du barème de notation sur 20 points.

Le barème (app/services/osc_autoevaluation.py) ne dit que l'état du jour :
une pièce fournie, un siège déclaré, un plan d'action en vigueur. On ne
savait donc ni depuis quand un élément est acquis, ni quand il a été mis à
jour pour la dernière fois, ni lequel manque. Chaque changement constaté sur
la fiche ajoute ici une ligne datée, ce qui donne l'historique demandé et
permet de signaler un document manquant ou non mis à jour.
"""
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy import Column, DateTime, TEXT, func
from sqlmodel import Field, SQLModel


class OscBonnePratique(SQLModel, table=True):
    __tablename__ = "osc_bonne_pratique"

    id: Optional[int] = Field(default=None, primary_key=True)
    osc_id: int = Field(foreign_key="osc.id", ondelete="CASCADE", index=True)
    # Code du critère du barème : document_formalisation, existence_siege,
    # manuel_procedures, plan_action, rapports_annuels, adhesion_crasc
    critere: str = Field(max_length=50, index=True)
    # acquis | manquant
    etat: str = Field(max_length=20)
    # Précision lisible : type de document fourni, par exemple
    detail: Optional[str] = Field(default=None, max_length=255)
    commentaire: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    # Qui a constaté le changement (vide = enregistrement automatique)
    auteur_id: Optional[UUID] = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    auteur_nom: Optional[str] = Field(default=None, max_length=200)

    constate_le: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), index=True),
    )

    def __repr__(self) -> str:
        return f"<BonnePratique OSC {self.osc_id} — {self.critere} : {self.etat}>"


class OscEvaluationOcd(SQLModel, table=True):
    """
    Diagnostic des capacités organisationnelles (OCD) d'une OSC.

    Les réponses sont conservées en JSON, par code de question : le
    référentiel (app/services/osc_ocd.py) peut évoluer sans migration et sans
    invalider les évaluations déjà enregistrées.
    """

    __tablename__ = "osc_evaluation_ocd"

    id: Optional[int] = Field(default=None, primary_key=True)
    osc_id: int = Field(foreign_key="osc.id", ondelete="CASCADE", index=True)
    # brouillon : saisie en cours | validee : diagnostic arrêté
    statut: str = Field(default="brouillon", max_length=20)
    date_evaluation: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    reponses: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    # Score et pourcentage figés à l'enregistrement, pour l'historique
    score: int = Field(default=0)
    pourcentage: float = Field(default=0.0)
    commentaire: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    recommandations: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))

    evaluateur_id: Optional[UUID] = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    evaluateur_nom: Optional[str] = Field(default=None, max_length=200)

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), index=True),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    )

    def __repr__(self) -> str:
        return f"<OCD OSC {self.osc_id} — {self.score} pts>"
