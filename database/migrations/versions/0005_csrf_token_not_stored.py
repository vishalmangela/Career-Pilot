"""the CSRF token of a session is no longer stored

Revision ID: 0005
Revises: 0004

The token was a random value kept beside the session, in clear text, while the session token itself was stored
only as a hash. It is now derived from the session token with a key only the server holds
(``cp_api.security.csrf_token``), so the column is not needed and a copy of the database holds nothing a browser
would send. Sessions stay valid; a page that is open fetches the new token with its next ``/auth/me``.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("sessions", "csrf_token")


def downgrade() -> None:
    # the older code compares against a stored token that no longer exists: browser sessions must sign in again
    op.execute(sa.text("DELETE FROM sessions WHERE kind = 'web'"))
    op.add_column("sessions", sa.Column("csrf_token", sa.String(length=64), nullable=False, server_default=""))
    op.alter_column("sessions", "csrf_token", server_default=None)
