"""Compte bailleur rattaché à des pôles de concertation

Même mécanique que le compte expert : un indicateur et la liste des pôles
suivis, sérialisée en JSON. Le bailleur consulte ses pôles, il ne les anime
pas.

Revision ID: b9cf77c771f4
Revises: 7f4da2d3bda2
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b9cf77c771f4"
down_revision: Union[str, None] = "7f4da2d3bda2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("user", sa.Column("is_bailleur", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("user", sa.Column("bailleur_poles", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("user", "bailleur_poles")
    op.drop_column("user", "is_bailleur")
