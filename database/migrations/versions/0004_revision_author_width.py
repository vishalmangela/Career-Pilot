"""widen the author column of document revisions

Revision ID: 0004
Revises: 0003

``created_by`` on resume and cover-letter revisions holds an actor reference such as ``user:<uuid>`` (41
characters) or ``agent:<capability>``. The column was 40 characters wide, so an edit made by the candidate could
not be stored. It is now as wide as the other actor columns.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TABLES = ("resume_revisions", "cover_letter_revisions")


def upgrade() -> None:
    for table in TABLES:
        op.alter_column(table, "created_by", existing_type=sa.String(length=40), type_=sa.String(length=80), existing_nullable=False)


def downgrade() -> None:
    for table in TABLES:
        # an actor reference longer than the old width cannot be narrowed without losing who made the revision
        op.execute(sa.text(f"UPDATE {table} SET created_by = 'user' WHERE length(created_by) > 40"))  # noqa: S608 - fixed table names
        op.alter_column(table, "created_by", existing_type=sa.String(length=80), type_=sa.String(length=40), existing_nullable=False)
