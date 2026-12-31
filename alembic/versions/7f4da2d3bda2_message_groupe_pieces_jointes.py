"""Messages groupés : pièces jointes

Les fichiers joints (PDF, Word, audio, vidéo) sont déposés sur le serveur et
le message porte un lien de téléchargement : une pièce lourde expédiée en
nombre dégraderait la réputation d'expédition de toute la plateforme.

Revision ID: 7f4da2d3bda2
Revises: a2b3c4d5e6f7
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "7f4da2d3bda2"
down_revision: Union[str, None] = "a2b3c4d5e6f7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("message_groupe", sa.Column("pieces_jointes", sa.TEXT(), nullable=True))


def downgrade() -> None:
    op.drop_column("message_groupe", "pieces_jointes")
