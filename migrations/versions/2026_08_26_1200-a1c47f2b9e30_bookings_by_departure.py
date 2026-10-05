"""bookings by departure

Revision ID: a1c47f2b9e30
Revises: 2713f2415c70
Create Date: 2026-08-26 12:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a1c47f2b9e30'
down_revision: str | None = '2713f2415c70'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The passenger's own page asks for "my trips, the next one first" rather than "the ones
    # bought last", and the previous index over created_at did not serve that order.
    op.drop_index('ix_bookings_customer_created', table_name='booking')
    op.create_index('ix_bookings_customer_departure', 'booking', ['customer_id', 'departure_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_bookings_customer_departure', table_name='booking')
    op.create_index('ix_bookings_customer_created', 'booking', ['customer_id', 'created_at'], unique=False)
