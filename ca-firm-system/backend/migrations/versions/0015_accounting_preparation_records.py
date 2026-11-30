"""Add transaction-level accounting_preparation_records table for Agent 1.

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-26 23:12:00.000000
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

INTAKE_RECORD_STATUSES = (
    "draft",
    "awaiting_preparation",
    "in_preparation",
    "prepared",
    "needs_review",
    "ready_for_approval",
    "approved",
    "sent_to_agent_2",
    "processing",
    "failed",
)

PREPARATION_STATUSES = (
    "awaiting_preparation",
    "in_preparation",
    "needs_review",
    "ready_for_approval",
    "approved",
    "sent_to_agent_2",
    "processing",
    "failed",
)


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    # 1. Expand intake_status_valid check constraint on accounting_intake_records
    op.execute("ALTER TABLE accounting_intake_records DROP CONSTRAINT IF EXISTS intake_status_valid;")
    op.execute(
        f"ALTER TABLE accounting_intake_records ADD CONSTRAINT intake_status_valid CHECK (status IN ({_in(INTAKE_RECORD_STATUSES)}));"
    )

    # 2. Create accounting_preparation_records table
    op.create_table(
        "accounting_preparation_records",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "intake_record_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounting_intake_records.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("firm_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("period_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_table_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_row_index", sa.Integer(), nullable=True),
        sa.Column("transaction_id", sa.String(64), nullable=False),
        sa.Column("document_type", sa.String(64), nullable=False, server_default="unknown"),
        sa.Column("document_name", sa.String(255), nullable=True),
        sa.Column("transaction_date", sa.String(32), nullable=True),
        sa.Column("reference", sa.String(128), nullable=True),
        sa.Column("party", sa.String(255), nullable=True),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("debit_amount", sa.Numeric(18, 4), nullable=False, server_default="0"),
        sa.Column("credit_amount", sa.Numeric(18, 4), nullable=False, server_default="0"),
        sa.Column("extracted_tax_amount", sa.Numeric(18, 4), nullable=True),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False, server_default="0"),
        sa.Column("suggested_category", sa.String(64), nullable=True),
        sa.Column("approved_category", sa.String(64), nullable=True),
        sa.Column("suggested_account_code", sa.String(64), nullable=True),
        sa.Column("suggested_account_name", sa.String(200), nullable=True),
        sa.Column("approved_account_code", sa.String(64), nullable=True),
        sa.Column("approved_account_name", sa.String(200), nullable=True),
        sa.Column("confidence_score", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column(
            "uncertainty_indicators",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "missing_info_flags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "duplicate_suspicion",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "preparation_status",
            sa.String(32),
            nullable=False,
            server_default="awaiting_preparation",
        ),
        sa.Column(
            "original_extracted_data",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "correction_history",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("resolution_notes", sa.Text(), nullable=True),
        sa.Column("approved_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("handoff_batch_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("handoff_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_to_agent_2_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            f"preparation_status IN ({_in(PREPARATION_STATUSES)})",
            name="prep_record_status_valid",
        ),
        sa.UniqueConstraint(
            "firm_id",
            "client_id",
            "period_id",
            "transaction_id",
            name="uq_prep_record_period_tx",
        ),
    )

    op.create_index(
        "ix_prep_records_period_status",
        "accounting_preparation_records",
        ["firm_id", "client_id", "period_id", "preparation_status"],
    )
    op.create_index(
        "ix_prep_records_source_doc",
        "accounting_preparation_records",
        ["source_document_id"],
    )
    op.create_index(
        "ix_prep_records_intake_id",
        "accounting_preparation_records",
        ["intake_record_id"],
    )


def downgrade() -> None:
    op.drop_table("accounting_preparation_records")
    op.execute("ALTER TABLE accounting_intake_records DROP CONSTRAINT IF EXISTS intake_status_valid;")
    op.execute(
        "ALTER TABLE accounting_intake_records ADD CONSTRAINT intake_status_valid CHECK (status IN ('draft', 'prepared', 'needs_review', 'approved'));"
    )
