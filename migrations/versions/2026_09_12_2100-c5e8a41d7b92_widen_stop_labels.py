"""widen stop labels

Revision ID: c5e8a41d7b92
Revises: a1c47f2b9e30
Create Date: 2026-09-12 21:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c5e8a41d7b92'
down_revision: str | None = 'a1c47f2b9e30'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# A stop label is a city and a point joined together, while the column width was taken from
# one name alone. Two longest-but-legal halves came to 403 characters and broke the insert on
# the column: the dispatcher got a 500 for a request that had passed every check.
_LABEL_COLUMNS = (
    ('trip_stop', 'name'),
    ('route_stop', 'name'),
    ('booking', 'origin_name'),
    ('booking', 'destination_name'),
)

_WAS = 200
_NOW = 403


def upgrade() -> None:
    for table, column in _LABEL_COLUMNS:
        op.alter_column(table, column, type_=sa.String(length=_NOW), existing_nullable=False)


def downgrade() -> None:
    # Only what fits can be narrowed again: labels longer than the old width would have to be
    # cut, and the label is what a passenger reads on their ticket.
    for table, column in _LABEL_COLUMNS:
        op.alter_column(table, column, type_=sa.String(length=_WAS), existing_nullable=False)
