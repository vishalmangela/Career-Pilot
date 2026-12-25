"""practice items keep their place in the plan; a topic may be 80 characters

Revision ID: 0006
Revises: 0005

The items of one practice plan are stored in one statement: they share their creation instant and, in groups,
their due date. The list was ordered by due date and creation instant only, so "weakest first" survived by the
accident of physical row order, and was lost outright once the record id was added as a tie-breaker.
``position`` stores the place in the plan. Existing rows get 0 and keep the order they had among equals by id.

``topic`` was 40 characters wide while the code stores up to 80: a longer topic name would have made the
insert, and with it the end of a mock interview, fail.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("practice_items", sa.Column("position", sa.Integer(), nullable=False, server_default=sa.text("0")))
    op.alter_column("practice_items", "topic", existing_type=sa.String(length=40), type_=sa.String(length=80),
                    existing_nullable=False)


def downgrade() -> None:
    op.execute(sa.text("UPDATE practice_items SET topic = left(topic, 40) WHERE length(topic) > 40"))
    op.alter_column("practice_items", "topic", existing_type=sa.String(length=80), type_=sa.String(length=40),
                    existing_nullable=False)
    op.drop_column("practice_items", "position")
