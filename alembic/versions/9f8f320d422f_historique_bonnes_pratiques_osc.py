"""Historique des bonnes pratiques d'une OSC, et rattachement agenda / vidéo

- `osc_bonne_pratique` : une ligne datée par changement d'état d'un élément
  du barème de notation (document fourni, siège, plan d'action…).
- `evenement.osc_id` et `crasc_video.osc_id` : sans ce rattachement, on ne
  peut pas compter les activités annoncées ni les vidéos publiées par une
  OSC, deux composantes du score de dynamisme.

Revision ID: 9f8f320d422f
Revises: b9cf77c771f4
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "9f8f320d422f"
down_revision: Union[str, None] = "b9cf77c771f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "osc_bonne_pratique",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("osc_id", sa.Integer(), nullable=False),
        sa.Column("critere", sa.String(length=50), nullable=False),
        sa.Column("etat", sa.String(length=20), nullable=False),
        sa.Column("detail", sa.String(length=255), nullable=True),
        sa.Column("commentaire", sa.TEXT(), nullable=True),
        sa.Column("auteur_id", sa.Uuid(), nullable=True),
        sa.Column("auteur_nom", sa.String(length=200), nullable=True),
        sa.Column("constate_le", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["osc_id"], ["osc.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["auteur_id"], ["user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_osc_bonne_pratique_osc_id"), "osc_bonne_pratique", ["osc_id"])
    op.create_index(op.f("ix_osc_bonne_pratique_critere"), "osc_bonne_pratique", ["critere"])
    op.create_index(op.f("ix_osc_bonne_pratique_constate_le"), "osc_bonne_pratique", ["constate_le"])

    op.add_column("evenement", sa.Column("osc_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_evenement_osc_id", "evenement", "osc", ["osc_id"], ["id"], ondelete="SET NULL")
    op.add_column("crasc_video", sa.Column("osc_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_crasc_video_osc_id", "crasc_video", "osc", ["osc_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    op.drop_constraint("fk_crasc_video_osc_id", "crasc_video", type_="foreignkey")
    op.drop_column("crasc_video", "osc_id")
    op.drop_constraint("fk_evenement_osc_id", "evenement", type_="foreignkey")
    op.drop_column("evenement", "osc_id")
    op.drop_index(op.f("ix_osc_bonne_pratique_constate_le"), table_name="osc_bonne_pratique")
    op.drop_index(op.f("ix_osc_bonne_pratique_critere"), table_name="osc_bonne_pratique")
    op.drop_index(op.f("ix_osc_bonne_pratique_osc_id"), table_name="osc_bonne_pratique")
    op.drop_table("osc_bonne_pratique")
