"""Fix the revision immutability trigger.

The first version tested the table name and the table-specific columns in one expression. PL/pgSQL
plans the whole expression, so an UPDATE on resume_revisions failed with
``record "new" has no field "raw_text"``. Each table now has its own nested block, which is only
planned when that table fires the trigger.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION cp_immutable_revision() RETURNS trigger AS $$
        BEGIN
            IF TG_TABLE_NAME = 'jd_revisions' THEN
                IF NEW.raw_text IS DISTINCT FROM OLD.raw_text OR NEW.text_hash IS DISTINCT FROM OLD.text_hash THEN
                    RAISE EXCEPTION 'jd revisions are immutable' USING ERRCODE = 'restrict_violation';
                END IF;
            ELSIF TG_TABLE_NAME IN ('resume_revisions', 'cover_letter_revisions') THEN
                IF NEW.content IS DISTINCT FROM OLD.content OR NEW.content_hash IS DISTINCT FROM OLD.content_hash THEN
                    RAISE EXCEPTION 'document revisions are immutable' USING ERRCODE = 'restrict_violation';
                END IF;
            ELSIF TG_TABLE_NAME = 'policy_revisions' THEN
                IF NEW.definition IS DISTINCT FROM OLD.definition OR NEW.definition_hash IS DISTINCT FROM OLD.definition_hash THEN
                    RAISE EXCEPTION 'policy revisions are immutable' USING ERRCODE = 'restrict_violation';
                END IF;
            ELSIF TG_TABLE_NAME = 'questionnaire_revisions' THEN
                IF NEW.answers_enc IS DISTINCT FROM OLD.answers_enc THEN
                    RAISE EXCEPTION 'questionnaire revisions are immutable' USING ERRCODE = 'restrict_violation';
                END IF;
            END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql
    """)


def downgrade() -> None:
    # The previous function body was defective (see above); the corrected body is kept on downgrade.
    pass
