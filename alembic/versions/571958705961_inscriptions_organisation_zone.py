"""inscriptions aux formations : organisation, zone CRASC et résidence

Retour PdoC : ajouter au formulaire d'inscription « nom de l'OSC/institution
ou structure », la zone CRASC (Centre, Est, Nord, Ouest, Sud) et le choix
résident / non-résident selon que le participant habite ou non la ville où se
tient la formation.

Revision ID: 571958705961
Revises: 2ab02ef74094
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "571958705961"
down_revision: Union[str, None] = "2ab02ef74094"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("formation_inscription", sa.Column("organisation", sa.String(length=300), nullable=True))
    op.add_column("formation_inscription", sa.Column("zone_crasc", sa.String(length=50), nullable=True))
    op.add_column("formation_inscription", sa.Column("residence", sa.String(length=20), nullable=True))


def downgrade() -> None:
    op.drop_column("formation_inscription", "residence")
    op.drop_column("formation_inscription", "zone_crasc")
    op.drop_column("formation_inscription", "organisation")
