"""retrait de Ferkessédougou de la liste des régions

Ferkessédougou est un département du Tchologo, pas une région : elle avait été
ajoutée à la demande, puis retirée après vérification. Aucune OSC ni demande
d'adhésion ne s'y rattachait comme région — les 17 fiches qui la mentionnent le
font au titre du département, ce qui reste correct.

Revision ID: ae53650234e5
Revises: 7a92fb6220ab
Create Date: 2026-12-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "ae53650234e5"
down_revision: Union[str, None] = "7a92fb6220ab"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Sécurité : ne rien supprimer si une fiche s'y rattache entre-temps
    op.execute(
        """
        DELETE FROM region
        WHERE name ILIKE 'Ferkessédougou'
          AND NOT EXISTS (SELECT 1 FROM osc WHERE osc.region_id = region.id)
        """
    )


def downgrade() -> None:
    op.execute(
        """
        INSERT INTO region (name, slug, crasc_id, created_at, updated_at)
        SELECT 'Ferkessédougou', 'ferkessedougou',
               (SELECT crasc_id FROM region WHERE name ILIKE 'Tchologo' LIMIT 1),
               now(), now()
        WHERE NOT EXISTS (SELECT 1 FROM region WHERE name ILIKE 'Ferkessédougou')
        """
    )
