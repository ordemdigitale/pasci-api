from datetime import datetime
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class CriteresDestinataires(BaseModel):
    """Sélection des destinataires d'un message groupé.

    Les critères portant sur les OSC se combinent entre eux (ET) : « CRASC Nord »
    + « Organisation de femmes » vise les OdF du CRASC Nord. À l'intérieur d'un
    critère, les valeurs se cumulent (OU). Les task forces de l'espace
    collaboratif sont des groupes d'OSC et comptent parmi ces critères. La
    sélection de PTF est indépendante et s'ajoute (OU) au résultat.
    """

    crasc_ids: List[int] = []
    type_osc_ids: List[int] = []
    categories: List[str] = []
    regions: List[str] = []
    pole_ids: List[int] = []
    # Task forces de l'espace collaboratif : groupes d'OSC
    task_force_ids: List[int] = []
    # Partenaires techniques et financiers, par catégorie (bailleurs, agences…)
    ptf_categories: List[str] = []
    # OSC choisies une à une : elles s'ajoutent (OU) au résultat des critères,
    # ce qui permet aussi de n'écrire qu'à une poignée d'organisations
    osc_ids: List[int] = []
    # Publics qui ne sont ni des OSC ni des PTF, chacun s'ajoutant (OU) :
    # inscrits à une formation, candidats au bénévolat, personnes ayant écrit
    # au contact pour un motif donné.
    formation_ids: List[int] = []
    volontaire_domaines: List[str] = []
    tous_les_volontaires: bool = False
    contact_motifs: List[str] = []
    # « Emails associés » : adresses hors plateforme (formateurs, PTF, presse…)
    emails_associes: List[str] = []
    # Garde-fou : viser toute la plateforme doit être explicite
    toutes_les_osc: bool = False
    tous_les_ptf: bool = False


class DestinataireApercu(BaseModel):
    nom: str
    email: Optional[str] = None
    # osc | ptf | formation | volontaire | contact | associe
    type: str
    a_un_compte: bool = False


class PieceJointeMessage(BaseModel):
    """Fichier déposé puis proposé en téléchargement dans le message."""

    nom: str = Field(max_length=255)
    chemin: str = Field(max_length=500)
    taille: int = 0
    url: Optional[str] = None


class ApercuDestinataires(BaseModel):
    total: int
    avec_email: int
    avec_compte: int
    sans_email: int
    apercu: List[DestinataireApercu] = []


class MessageGroupeCreate(BaseModel):
    objet: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1)
    lien: Optional[str] = Field(default=None, max_length=500)
    pieces_jointes: List[PieceJointeMessage] = []
    criteres: CriteresDestinataires


class MessageGroupeRead(BaseModel):
    id: int
    objet: str
    message: str
    criteres: Optional[str] = None
    lien: Optional[str] = None
    pieces_jointes: Optional[str] = None
    nb_destinataires: int
    nb_emails: int
    nb_notifications: int
    auteur_id: Optional[UUID] = None
    auteur_nom: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class OptionCritere(BaseModel):
    valeur: str
    libelle: str
    nombre: Optional[int] = None


class OscChoisissable(BaseModel):
    """OSC proposée à la sélection nominative dans l'écran d'envoi."""

    id: int
    nom: str
    crasc: Optional[str] = None
    email: Optional[str] = None


class CriteresDisponibles(BaseModel):
    """Valeurs proposées dans l'écran d'envoi, avec le nombre d'OSC concernées."""

    crasc: List[OptionCritere] = []
    formations: List[OptionCritere] = []
    volontaire_domaines: List[OptionCritere] = []
    contact_motifs: List[OptionCritere] = []
    types_osc: List[OptionCritere] = []
    categories: List[OptionCritere] = []
    regions: List[OptionCritere] = []
    poles: List[OptionCritere] = []
    task_forces: List[OptionCritere] = []
    categories_ptf: List[OptionCritere] = []
