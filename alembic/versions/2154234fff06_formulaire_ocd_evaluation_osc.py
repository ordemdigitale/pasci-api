"""Formulaire OCD : diagnostic des capacités organisationnelles d'une OSC

Trente questions en six domaines, cotées de 0 à 3. Les réponses sont
conservées en JSON par code de question : le référentiel
(app/services/osc_ocd.py) peut évoluer sans migration.

Revision ID: 2154234fff06
Revises: 9f8f320d422f
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "2154234fff06"
down_revision: Union[str, None] = "9f8f320d422f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "osc_evaluation_ocd",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("osc_id", sa.Integer(), nullable=False),
        sa.Column("statut", sa.String(length=20), nullable=False, server_default="brouillon"),
        sa.Column("date_evaluation", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reponses", sa.TEXT(), nullable=True),
        sa.Column("score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("pourcentage", sa.Float(), nullable=False, server_default="0"),
        sa.Column("commentaire", sa.TEXT(), nullable=True),
        sa.Column("recommandations", sa.TEXT(), nullable=True),
        sa.Column("evaluateur_id", sa.Uuid(), nullable=True),
        sa.Column("evaluateur_nom", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["osc_id"], ["osc.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["evaluateur_id"], ["user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_osc_evaluation_ocd_osc_id"), "osc_evaluation_ocd", ["osc_id"])
    op.create_index(op.f("ix_osc_evaluation_ocd_created_at"), "osc_evaluation_ocd", ["created_at"])


def downgrade() -> None:
    op.drop_index(op.f("ix_osc_evaluation_ocd_created_at"), table_name="osc_evaluation_ocd")
    op.drop_index(op.f("ix_osc_evaluation_ocd_osc_id"), table_name="osc_evaluation_ocd")
    op.drop_table("osc_evaluation_ocd")
