"""taskforce : archivage des preuves

Cahier des charges PdoC : les preuves des actions menées sont renseignées
depuis le site par les membres et consultées depuis le back-office. Chaque
preuve porte un titre, une date, une thématique, l'objectif de l'action, sa
nature, le groupe thématique, un document, des photos, des observations et
des perspectives.

Revision ID: 7a92fb6220ab
Revises: 571958705961
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "7a92fb6220ab"
down_revision: Union[str, None] = "571958705961"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "task_force_preuve",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("task_force_id", sa.Integer(), nullable=True),
        sa.Column("titre", sa.String(length=300), nullable=False),
        sa.Column("date_action", sa.Date(), nullable=True),
        sa.Column("thematique", sa.String(length=200), nullable=True),
        sa.Column("objectif", sa.TEXT(), nullable=True),
        sa.Column("nature", sa.String(length=200), nullable=True),
        sa.Column("groupe_thematique", sa.String(length=200), nullable=True),
        sa.Column("document_path", sa.String(length=2048), nullable=True),
        sa.Column("document_nom", sa.String(length=300), nullable=True),
        sa.Column("photos", sa.TEXT(), nullable=True),
        sa.Column("observations", sa.TEXT(), nullable=True),
        sa.Column("perspectives", sa.TEXT(), nullable=True),
        sa.Column("auteur_id", sa.Uuid(), nullable=True),
        sa.Column("auteur_nom", sa.String(length=255), nullable=True),
        sa.Column("auteur_osc", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(["task_force_id"], ["task_force_osc.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["auteur_id"], ["user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_task_force_preuve_task_force_id"), "task_force_preuve", ["task_force_id"])
    op.create_index(op.f("ix_task_force_preuve_thematique"), "task_force_preuve", ["thematique"])
    op.create_index(op.f("ix_task_force_preuve_groupe_thematique"), "task_force_preuve", ["groupe_thematique"])
    op.create_index(op.f("ix_task_force_preuve_created_at"), "task_force_preuve", ["created_at"])


def downgrade() -> None:
    for index in ("created_at", "groupe_thematique", "thematique", "task_force_id"):
        op.drop_index(op.f(f"ix_task_force_preuve_{index}"), table_name="task_force_preuve")
    op.drop_table("task_force_preuve")
