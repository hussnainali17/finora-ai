"""Accounting Intake & Preparation Models (Accounting Agent 1).

Persists structured intake and preparation outputs derived from centrally extracted documents:
- Period-level AccountingIntakeRecord summary & metadata
- Transaction-level AccountingPreparationRecord with traceability, original extracted snapshot,
  suggested vs. CA-approved categorization & Chart of Accounts mapping, missing info flags,
  duplicate suspicion indicators, correction history, and Agent 2 handoff tracking.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at_col, updated_at_col, uuid_pk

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


class AccountingIntakeRecord(Base):
    """Batch/period-level output of Accounting Agent 1 (Accounting Intake & Preparation Agent).

    Captures standardized accounting records and preparation assessments
    before handoff to Accounting Agent 2 (Reconciliation Agent).
    """

    __tablename__ = "accounting_intake_records"
    __table_args__ = (
        CheckConstraint(f"status IN ({_in(INTAKE_RECORD_STATUSES)})", name="intake_status_valid"),
        Index("ix_accounting_intake_period", "firm_id", "client_id", "period_id"),
        Index("ix_accounting_intake_doc", "document_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    firm_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    period_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))

    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="prepared", server_default="prepared"
    )

    # Metrics
    transactions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    duplicates_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    unmapped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    exceptions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    # Structured data payloads
    standardized_records: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    categorized_summary: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    chart_of_accounts_mappings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    completeness_report: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    duplicate_candidates: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    exceptions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )

    notes: Mapped[str | None] = mapped_column(Text)
    prepared_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class AccountingPreparationRecord(Base):
    """Transaction-level preparation record produced by Accounting Agent 1.

    Maintains:
    - Full source document/table/row traceability
    - Immutable original extracted data snapshot
    - Suggested vs. CA-approved accounting category & Chart of Accounts mapping
    - Missing info flags, uncertainty indicators, and duplicate suspicion flags
    - Correction history, CA approval metadata, and Agent 2 handoff state
    """

    __tablename__ = "accounting_preparation_records"
    __table_args__ = (
        CheckConstraint(
            f"preparation_status IN ({_in(PREPARATION_STATUSES)})",
            name="prep_record_status_valid",
        ),
        UniqueConstraint(
            "firm_id",
            "client_id",
            "period_id",
            "transaction_id",
            name="uq_prep_record_period_tx",
        ),
        Index("ix_prep_records_period_status", "firm_id", "client_id", "period_id", "preparation_status"),
        Index("ix_prep_records_source_doc", "source_document_id"),
        Index("ix_prep_records_intake_id", "intake_record_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    intake_record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accounting_intake_records.id", ondelete="CASCADE"), nullable=False
    )
    firm_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    period_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)

    # Source Traceability
    source_document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_table_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    source_row_index: Mapped[int | None] = mapped_column(Integer)
    transaction_id: Mapped[str] = mapped_column(String(64), nullable=False)
    document_type: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    document_name: Mapped[str | None] = mapped_column(String(255))

    # Normalized Transaction Fields
    transaction_date: Mapped[str | None] = mapped_column(String(32))
    reference: Mapped[str | None] = mapped_column(String(128))
    party: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")

    debit_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    credit_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    extracted_tax_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0"), server_default="0"
    )

    # Categorization (Agent suggestion vs CA approved)
    suggested_category: Mapped[str | None] = mapped_column(String(64))
    approved_category: Mapped[str | None] = mapped_column(String(64))

    # Chart of Accounts Mapping (from existing company CoA only)
    suggested_account_code: Mapped[str | None] = mapped_column(String(64))
    suggested_account_name: Mapped[str | None] = mapped_column(String(200))
    approved_account_code: Mapped[str | None] = mapped_column(String(64))
    approved_account_name: Mapped[str | None] = mapped_column(String(200))

    # Confidence & Quality Indicators
    confidence_score: Mapped[float] = mapped_column(Float, nullable=False, default=1.0, server_default="1.0")
    uncertainty_indicators: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    missing_info_flags: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    duplicate_suspicion: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    # Lifecycle Status
    preparation_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="awaiting_preparation", server_default="awaiting_preparation"
    )

    # Immutable Original Extracted Snapshot & Audit Trail
    original_extracted_data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    correction_history: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    resolution_notes: Mapped[str | None] = mapped_column(Text)

    # Approval & Handoff to Agent 2
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handoff_batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    handoff_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_to_agent_2_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))

    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
