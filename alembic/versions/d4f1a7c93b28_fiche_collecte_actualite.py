"""fiche de collecte des actualités (ANNEXE 1) + photos

« Publier mon actualité » devient l'outil de collecte des données de la PDOC :
- ficheactualite : une fiche par actualité (sections A à E de l'ANNEXE 1) ;
- newsphoto : les photos de l'activité (5 minimum, format paysage).

Revision ID: d4f1a7c93b28
Revises: ae53650234e5
Create Date: 2026-12-17
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4f1a7c93b28"
down_revision: Union[str, None] = "ae53650234e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ficheactualite",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("news_id", sa.Integer(), sa.ForeignKey("news.id", ondelete="CASCADE"), nullable=False),
        # En-tête
        sa.Column("zone_crasc", sa.String(length=200), nullable=True),
        sa.Column("osc_nom", sa.String(length=255), nullable=True),
        sa.Column("date_fiche", sa.Date(), nullable=True),
        # A1 — QUOI
        sa.Column("intitule_activite", sa.TEXT(), nullable=True),
        sa.Column("objectif_activite", sa.TEXT(), nullable=True),
        # A2 — QUI
        sa.Column("structure_organisatrice", sa.TEXT(), nullable=True),
        sa.Column("partenaires", sa.TEXT(), nullable=True),
        sa.Column("beneficiaires", sa.TEXT(), nullable=True),
        sa.Column("autorites_presentes", sa.TEXT(), nullable=True),
        # A3 — QUAND
        sa.Column("date_activite", sa.Date(), nullable=True),
        sa.Column("heure_debut", sa.String(length=5), nullable=True),
        sa.Column("heure_fin", sa.String(length=5), nullable=True),
        sa.Column("duree_totale", sa.String(length=50), nullable=True),
        # A4 — OÙ
        sa.Column("region", sa.String(length=200), nullable=True),
        sa.Column("departement", sa.String(length=200), nullable=True),
        sa.Column("sous_prefecture", sa.String(length=200), nullable=True),
        sa.Column("ville", sa.String(length=200), nullable=True),
        sa.Column("lieu_precis", sa.String(length=255), nullable=True),
        # A5/A6/A7
        sa.Column("problemes_besoins", sa.TEXT(), nullable=True),
        sa.Column("deroulement", sa.TEXT(), nullable=True),
        sa.Column("resultats", sa.TEXT(), nullable=True),
        # B — données quantitatives
        sa.Column("nb_participants", sa.Integer(), nullable=True),
        sa.Column("nb_femmes", sa.Integer(), nullable=True),
        sa.Column("nb_hommes", sa.Integer(), nullable=True),
        sa.Column("nb_moins_35_ans", sa.Integer(), nullable=True),
        sa.Column("nb_personnes_handicap", sa.Integer(), nullable=True),
        sa.Column("nb_osc_representees", sa.Integer(), nullable=True),
        # C — propositions éditoriales
        sa.Column("titre_article", sa.String(length=255), nullable=True),
        sa.Column("mots_cles", sa.String(length=500), nullable=True),
        sa.Column("resume", sa.TEXT(), nullable=True),
        # D — fiche de consentement signée
        sa.Column("fiche_consentement_path", sa.String(length=2048), nullable=True),
        # E — déclaration de l'agent collecteur
        sa.Column("agent_nom", sa.String(length=200), nullable=True),
        sa.Column("agent_fonction", sa.String(length=200), nullable=True),
        sa.Column("agent_zone_crasc", sa.String(length=200), nullable=True),
        sa.Column("agent_date_collecte", sa.Date(), nullable=True),
        sa.Column("agent_email", sa.String(length=255), nullable=True),
        sa.Column("agent_telephone", sa.String(length=50), nullable=True),
        sa.Column("source_verification", sa.TEXT(), nullable=True),
        sa.Column("attestation", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("attestation_le", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_ficheactualite_news_id", "ficheactualite", ["news_id"], unique=True)

    op.create_table(
        "newsphoto",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("news_id", sa.Integer(), sa.ForeignKey("news.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chemin", sa.String(length=2048), nullable=False),
        sa.Column("nom_fichier", sa.String(length=255), nullable=True),
        sa.Column("description", sa.TEXT(), nullable=True),
        sa.Column("ordre", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_newsphoto_news_id", "newsphoto", ["news_id"])


def downgrade() -> None:
    op.drop_index("ix_newsphoto_news_id", table_name="newsphoto")
    op.drop_table("newsphoto")
    op.drop_index("ix_ficheactualite_news_id", table_name="ficheactualite")
    op.drop_table("ficheactualite")
