"""Task force des PTF : zone et pôle de rattachement

Harmonise les champs des deux volets « task force » : celle des PTF
(annuaire des partenaires) porte désormais les mêmes descripteurs que celle
des OSC (espace collaboratif) — zone couverte et pôle de rattachement.

Revision ID: e5f6a7b8c9d1
Revises: d4f1a7c93b28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5f6a7b8c9d1"
down_revision: Union[str, None] = "d4f1a7c93b28"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("task_force", sa.Column("zone", sa.String(length=50), nullable=True))
    op.add_column("task_force", sa.Column("pole_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_task_force_zone"), "task_force", ["zone"])
    op.create_foreign_key(
        "fk_task_force_pole_id", "task_force", "pole_concertation",
        ["pole_id"], ["id"], ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_task_force_pole_id", "task_force", type_="foreignkey")
    op.drop_index(op.f("ix_task_force_zone"), table_name="task_force")
    op.drop_column("task_force", "pole_id")
    op.drop_column("task_force", "zone")
