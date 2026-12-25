"""speech engines

Revision ID: 0003
Revises: 0002

Configured speech-to-text engines per tenant. No audio or transcript is stored anywhere; this table only
records which engines exist, where they are, and whether their destination was approved.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "speech_engines",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column("endpoint", sa.String(length=500), nullable=True),
        sa.Column("secret_ref_id", sa.Uuid(), nullable=True),
        sa.Column("region", sa.String(length=40), nullable=True),
        sa.Column("model", sa.String(length=160), nullable=True),
        sa.Column("timeout_s", sa.Float(), nullable=False),
        sa.Column("privacy", sa.String(length=20), nullable=False),
        sa.Column("data_destination_approved", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("diarize", sa.Boolean(), nullable=False),
        sa.Column("extra", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("last_health", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["secret_ref_id"], ["secret_references.id"], name=op.f("fk_speech_engines_secret_ref_id_secret_references"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["accounts.id"], name=op.f("fk_speech_engines_tenant_id_accounts"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_speech_engines")),
        sa.UniqueConstraint("tenant_id", "name", name=op.f("uq_speech_engines_tenant_id_name")),
    )
    op.create_index(op.f("ix_speech_engines_tenant_id"), "speech_engines", ["tenant_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_speech_engines_tenant_id"), table_name="speech_engines")
    op.drop_table("speech_engines")
