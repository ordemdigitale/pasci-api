"""Suppression d'une OSC : ses demandes de modification partent avec elle

La clé étrangère sans ON DELETE bloquait la suppression (erreur 500) dès
qu'une OSC avait envoyé une demande de modification, même déjà traitée.

Revision ID: c81d5e0f7a24
Revises: 2154234fff06
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c81d5e0f7a24"
down_revision: Union[str, None] = "2154234fff06"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CONTRAINTE = "osc_modification_request_osc_id_fkey"
TABLE = "osc_modification_request"


def upgrade() -> None:
    op.drop_constraint(CONTRAINTE, TABLE, type_="foreignkey")
    op.create_foreign_key(CONTRAINTE, TABLE, "osc", ["osc_id"], ["id"], ondelete="CASCADE")


def downgrade() -> None:
    op.drop_constraint(CONTRAINTE, TABLE, type_="foreignkey")
    op.create_foreign_key(CONTRAINTE, TABLE, "osc", ["osc_id"], ["id"])
