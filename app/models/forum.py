# app/models/forum.py | Forum models: PoleConcertation, ForumSujet, ForumCommentaire
from datetime import date, datetime, timezone
from sqlmodel import SQLModel, Field, Relationship
from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Integer, Table, TEXT, UniqueConstraint, func
from typing import Optional, List, TYPE_CHECKING
from uuid import UUID
import slugify as slugify_lib

if TYPE_CHECKING:
    from app.models.crasc import Osc


# ─── Table de liaison OSC ↔ Task force (espace collaboratif) ───
task_force_osc_membre = Table(
    "task_force_osc_membre",
    SQLModel.metadata,
    Column("task_force_id", Integer, ForeignKey("task_force_osc.id", ondelete="CASCADE"), primary_key=True),
    Column("osc_id", Integer, ForeignKey("osc.id", ondelete="CASCADE"), primary_key=True),
    Column("chef_de_file", Boolean, nullable=False, server_default="false"),
)


class PoleConcertation(SQLModel, table=True):
    __tablename__ = "pole_concertation"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(nullable=False, max_length=150, unique=True)
    slug: Optional[str] = Field(default=None, nullable=True, max_length=150, unique=True)
    category: Optional[str] = Field(default=None, max_length=150)
    description: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    image_path: Optional[str] = Field(default=None, max_length=500)
    objectifs: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))  # JSON list
    objectifs_annuels: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))  # JSON list
    nb_osc_membres: Optional[int] = Field(default=None, nullable=True)
    regions_influence: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))  # JSON list
    realisations: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))  # JSON list
    projets_en_cours: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))  # JSON list
    agenda: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))  # JSON list of {date, titre, description}
    is_active: bool = Field(default=True)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    )

    sujets: List["ForumSujet"] = Relationship(
        back_populates="pole",
        sa_relationship_kwargs={"passive_deletes": True},
    )
    sondages: List["PoleSondage"] = Relationship(
        back_populates="pole",
        sa_relationship_kwargs={"passive_deletes": True},
    )
    oscs: List["Osc"] = Relationship(
        back_populates="poles",
        sa_relationship_kwargs={"secondary": "osc_pole", "lazy": "selectin"},
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if self.name and not self.slug:
            self.slug = slugify_lib.slugify(self.name)

    def __repr__(self) -> str:
        return f"<PoleConcertation: {self.name}>"



class TaskForceOsc(SQLModel, table=True):
    """Task force de l'espace collaboratif : groupe d'OSC réunies sur une thématique.

    À ne pas confondre avec `TaskForce` (app/models/task_force.py), qui regroupe
    des PTF et alimente l'annuaire des partenaires. Ici les membres sont des OSC
    de l'annuaire, et le groupe vit dans le forum.
    """

    __tablename__ = "task_force_osc"

    id: Optional[int] = Field(default=None, primary_key=True)
    nom: str = Field(nullable=False, max_length=200, unique=True)
    slug: Optional[str] = Field(default=None, nullable=True, max_length=200, unique=True, index=True)
    thematique: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    # Zone couverte : Nord, Sud, Est, Ouest, Centre (vide pour une task force
    # qui ne suit pas le découpage régional)
    zone: Optional[str] = Field(default=None, max_length=50, index=True)
    # Pôle de rattachement éventuel : une task force naît souvent d'un pôle
    pole_id: Optional[int] = Field(default=None, foreign_key="pole_concertation.id", ondelete="SET NULL")
    ordre: int = Field(default=0)
    actif: bool = Field(default=True)

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if self.nom and not self.slug:
            self.slug = slugify_lib.slugify(self.nom)[:195]

    def __repr__(self) -> str:
        return f"<TaskForceOsc: {self.nom}>"



class TaskForceMembre(SQLModel, table=True):
    """Personne siégeant dans une task force, au nom d'une OSC.

    Le membre est une personne physique (titre, fonction, contact) rattachée à
    une OSC de l'annuaire : la zone CRASC est celle de l'OSC. Les coordonnateurs
    des task forces régionales composent la task force nationale.
    """

    __tablename__ = "task_force_membre"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_force_id: int = Field(foreign_key="task_force_osc.id", ondelete="CASCADE", index=True)
    osc_id: Optional[int] = Field(default=None, foreign_key="osc.id", ondelete="SET NULL", index=True)

    titre: Optional[str] = Field(default=None, max_length=100)
    nom: str = Field(max_length=200, nullable=False)
    fonction: Optional[str] = Field(default=None, max_length=200)
    contact: Optional[str] = Field(default=None, max_length=100)
    email: Optional[str] = Field(default=None, max_length=255)
    # Zone CRASC : reprise de l'OSC, modifiable pour un membre sans OSC
    zone_crasc: Optional[str] = Field(default=None, max_length=100)
    # Groupes thématiques (GT), séparés par des virgules
    groupes_thematiques: Optional[str] = Field(default=None, max_length=500)
    # Rôle saisi librement (1, 2, 3, « rapporteur »…)
    role: Optional[str] = Field(default=None, max_length=100)
    # Coordonnateur : siège d'office à la task force nationale
    est_coordonnateur: bool = Field(default=False, index=True)
    ordre: int = Field(default=0)

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )

    def __repr__(self) -> str:
        return f"<TaskForceMembre: {self.nom}>"


class TaskForceDocument(SQLModel, table=True):
    """Document de l'espace documentaire d'une task force.

    Rangé dans l'arborescence PdoC (catégorie + sous-catégorie). Le fichier est
    hébergé sur la plateforme ; `task_force_id` vide désigne un document commun
    à toutes les task forces (niveau national).
    """

    __tablename__ = "task_force_document"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_force_id: Optional[int] = Field(
        default=None, foreign_key="task_force_osc.id", ondelete="CASCADE", index=True
    )
    categorie: str = Field(max_length=100, nullable=False, index=True)
    sous_categorie: Optional[str] = Field(default=None, max_length=150, index=True)

    titre: str = Field(max_length=300, nullable=False)
    description: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    fichier_path: Optional[str] = Field(default=None, max_length=2048)
    fichier_nom: Optional[str] = Field(default=None, max_length=300)
    taille_octets: Optional[int] = Field(default=None)

    auteur_id: Optional[UUID] = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    auteur_nom: Optional[str] = Field(default=None, max_length=255)

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), index=True),
    )

    def __repr__(self) -> str:
        return f"<TaskForceDocument: {self.titre}>"



class TaskForcePreuve(SQLModel, table=True):
    """Preuve d'une action menée par une task force (archivage).

    Déposée depuis le site par un membre, consultée depuis le back-office :
    document justificatif, photos, objectif poursuivi, observations et
    perspectives.
    """

    __tablename__ = "task_force_preuve"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_force_id: Optional[int] = Field(
        default=None, foreign_key="task_force_osc.id", ondelete="SET NULL", index=True
    )

    titre: str = Field(max_length=300, nullable=False)
    date_action: Optional[date] = Field(default=None, sa_column=Column(Date, nullable=True))
    thematique: Optional[str] = Field(default=None, max_length=200, index=True)
    objectif: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    # Nature de l'action, saisie librement (atelier, plaidoyer, campagne…)
    nature: Optional[str] = Field(default=None, max_length=200)
    groupe_thematique: Optional[str] = Field(default=None, max_length=200, index=True)

    document_path: Optional[str] = Field(default=None, max_length=2048)
    document_nom: Optional[str] = Field(default=None, max_length=300)
    # Photos : chemins relatifs sérialisés en JSON
    photos: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))

    observations: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    perspectives: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))

    auteur_id: Optional[UUID] = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    auteur_nom: Optional[str] = Field(default=None, max_length=255)
    auteur_osc: Optional[str] = Field(default=None, max_length=300)

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), index=True),
    )

    def __repr__(self) -> str:
        return f"<TaskForcePreuve: {self.titre}>"


class PoleSondage(SQLModel, table=True):
    __tablename__ = "pole_sondage"

    id: Optional[int] = Field(default=None, primary_key=True)
    pole_id: int = Field(foreign_key="pole_concertation.id", nullable=False, ondelete="CASCADE")
    question: str = Field(nullable=False, max_length=300)
    description: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    status: str = Field(default="ouvert", max_length=20, nullable=False)
    results_visibility: str = Field(default="after_vote", max_length=20, nullable=False)
    closes_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    created_by: Optional[UUID] = Field(default=None, foreign_key="user.id", nullable=True, ondelete="SET NULL")
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    )

    pole: Optional[PoleConcertation] = Relationship(back_populates="sondages")
    options: List["PoleSondageOption"] = Relationship(
        back_populates="sondage",
        sa_relationship_kwargs={"passive_deletes": True},
    )
    votes: List["PoleSondageVote"] = Relationship(
        back_populates="sondage",
        sa_relationship_kwargs={"passive_deletes": True},
    )

    def __repr__(self) -> str:
        return f"<PoleSondage: {self.question[:60]}>"


class PoleSondageOption(SQLModel, table=True):
    __tablename__ = "pole_sondage_option"

    id: Optional[int] = Field(default=None, primary_key=True)
    sondage_id: int = Field(foreign_key="pole_sondage.id", nullable=False, ondelete="CASCADE")
    label: str = Field(nullable=False, max_length=200)
    ordre: int = Field(default=0, nullable=False)

    sondage: Optional[PoleSondage] = Relationship(back_populates="options")
    votes: List["PoleSondageVote"] = Relationship(
        back_populates="option",
        sa_relationship_kwargs={"passive_deletes": True},
    )

    def __repr__(self) -> str:
        return f"<PoleSondageOption: {self.label}>"


class PoleSondageVote(SQLModel, table=True):
    __tablename__ = "pole_sondage_vote"
    __table_args__ = (
        UniqueConstraint("sondage_id", "user_id", name="uq_pole_sondage_vote_user"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    sondage_id: int = Field(foreign_key="pole_sondage.id", nullable=False, ondelete="CASCADE")
    option_id: int = Field(foreign_key="pole_sondage_option.id", nullable=False, ondelete="CASCADE")
    user_id: UUID = Field(foreign_key="user.id", nullable=False, index=True, ondelete="CASCADE")
    osc_id: Optional[int] = Field(default=None, foreign_key="osc.id", nullable=True, ondelete="SET NULL")
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    )

    sondage: Optional[PoleSondage] = Relationship(back_populates="votes")
    option: Optional[PoleSondageOption] = Relationship(back_populates="votes")

    def __repr__(self) -> str:
        return f"<PoleSondageVote sondage={self.sondage_id} user={self.user_id}>"


class ForumSujet(SQLModel, table=True):
    __tablename__ = "forum_sujet"

    id: Optional[int] = Field(default=None, primary_key=True)
    title: str = Field(nullable=False, max_length=255)
    slug: Optional[str] = Field(default=None, nullable=True, max_length=255, unique=True)
    content: str = Field(sa_column=Column(TEXT, nullable=False))
    pole_id: int = Field(foreign_key="pole_concertation.id", ondelete="CASCADE")
    author_id: Optional[UUID] = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    author_name: Optional[str] = Field(default=None, max_length=200)  # denormalized for display
    is_pinned: bool = Field(default=False)
    views_count: int = Field(default=0)
    comments_count: int = Field(default=0)
    # Synthèse : une fois la discussion close, l'administrateur publie la
    # synthèse des idées échangées (rédigée à partir du brouillon automatique).
    est_clos: bool = Field(default=False)
    synthese: Optional[str] = Field(default=None, sa_column=Column(TEXT, nullable=True))
    synthese_par: Optional[str] = Field(default=None, max_length=200)
    synthese_le: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    )

    pole: Optional[PoleConcertation] = Relationship(back_populates="sujets")
    commentaires: List["ForumCommentaire"] = Relationship(
        back_populates="sujet",
        sa_relationship_kwargs={"passive_deletes": True},
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if self.title and not self.slug:
            import time
            base = slugify_lib.slugify(self.title)
            self.slug = f"{base}-{int(time.time())}"

    def __repr__(self) -> str:
        return f"<ForumSujet: {self.title}>"


class ForumCommentaire(SQLModel, table=True):
    __tablename__ = "forum_commentaire"

    id: Optional[int] = Field(default=None, primary_key=True)
    content: str = Field(sa_column=Column(TEXT, nullable=False))
    sujet_id: int = Field(foreign_key="forum_sujet.id", ondelete="CASCADE")
    author_id: Optional[UUID] = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    author_name: Optional[str] = Field(default=None, max_length=200)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    )

    sujet: Optional[ForumSujet] = Relationship(back_populates="commentaires")

    def __repr__(self) -> str:
        return f"<ForumCommentaire id={self.id}>"


class ForumPieceJointe(SQLModel, table=True):
    """Photo, audio ou vidéo jointe à un sujet ou à un message d'un pôle."""
    __tablename__ = "forum_piece_jointe"

    id: Optional[int] = Field(default=None, primary_key=True)
    sujet_id: Optional[int] = Field(default=None, foreign_key="forum_sujet.id", nullable=True, ondelete="CASCADE", index=True)
    commentaire_id: Optional[int] = Field(
        default=None, foreign_key="forum_commentaire.id", nullable=True, ondelete="CASCADE", index=True
    )
    type: str = Field(max_length=10, nullable=False)  # image | audio | video
    chemin: str = Field(max_length=500, nullable=False)  # relatif à UPLOAD_DIR
    nom_original: Optional[str] = Field(default=None, max_length=255)
    mime: Optional[str] = Field(default=None, max_length=100)
    taille: int = Field(default=0, nullable=False)  # octets
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), server_default=func.now()),
    )

    def __repr__(self) -> str:
        return f"<ForumPieceJointe {self.type} {self.chemin}>"
