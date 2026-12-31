"""Formations hybrides : quotas distincts présentiel / en ligne

Un nombre maximum de participants par mode, et le mode retenu par chaque
inscrit. Quand le présentiel est complet, seule l'inscription en ligne reste
proposée ; quand les deux quotas sont atteints, la formation est complète.

Revision ID: a2b3c4d5e6f7
Revises: e5f6a7b8c9d1
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a2b3c4d5e6f7"
down_revision: Union[str, None] = "e5f6a7b8c9d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("formations", sa.Column("max_presentiel", sa.Integer(), nullable=True))
    op.add_column("formations", sa.Column("max_en_ligne", sa.Integer(), nullable=True))
    op.add_column("formation_inscription", sa.Column("mode_participation", sa.String(length=20), nullable=True))


def downgrade() -> None:
    op.drop_column("formation_inscription", "mode_participation")
    op.drop_column("formations", "max_en_ligne")
    op.drop_column("formations", "max_presentiel")
