"""Schemas and Contracts for Accounting Agent 1 (Accounting Intake & Preparation Agent).

Defines formal Input and Output contracts:
- Agent 1 Inputs: Centrally extracted document metadata, tables, rows, company info, existing Chart of Accounts.
- Agent 1 Outputs: Structured AccountingPreparationRecord items (not final journal entries or reconciled records).
- API schemas for overview dashboard, categorization, CoA mapping, exception resolution, and Agent 2 handoff.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

PreparationStatus = Literal[
    "awaiting_preparation",
    "in_preparation",
    "needs_review",
    "ready_for_approval",
    "approved",
    "sent_to_agent_2",
    "processing",
    "failed",
]

ACCOUNTING_CATEGORIES = (
    "revenue",
    "cost_of_sales",
    "operating_expense",
    "payroll",
    "cash_and_bank",
    "fixed_assets",
    "inventory",
    "assets",
    "liabilities",
    "equity",
    "tax",
    "other",
)


# ---------------------------------------------------------------------------
# Formal Agent 1 Input & Output Contracts
# ---------------------------------------------------------------------------


class ChartOfAccountEntry(BaseModel):
    account_code: str
    account_name: str
    statement_type: str
    category: str
    sub_category: str | None = None
    is_debit_balance: bool = True


class AccountingIntakeInputContract(BaseModel):
    """Formal Input Contract for Accounting Agent 1.

    Consumes outputs from Central Document Intelligence and existing company CoA context.
    Does NOT accept raw files or trigger OCR.
    """

    firm_id: uuid.UUID
    client_id: uuid.UUID
    period_id: uuid.UUID
    document_ids: list[uuid.UUID] = Field(default_factory=list)
    accounting_categories: list[str] = Field(default_factory=lambda: list(ACCOUNTING_CATEGORIES))
    chart_of_accounts: list[ChartOfAccountEntry] = Field(default_factory=list)
    prepared_by: uuid.UUID | None = None
    notes: str | None = None


class AccountingPreparationRecordOut(BaseModel):
    """Formal Output Contract for a single structured accounting preparation record."""

    id: uuid.UUID
    intake_record_id: uuid.UUID
    firm_id: uuid.UUID
    client_id: uuid.UUID
    period_id: uuid.UUID

    source_document_id: uuid.UUID
    source_table_id: uuid.UUID | None = None
    source_row_index: int | None = None
    transaction_id: str
    document_type: str
    document_name: str | None = None

    transaction_date: str | None = None
    reference: str | None = None
    party: str | None = None
    description: str

    debit_amount: Decimal
    credit_amount: Decimal
    extracted_tax_amount: Decimal | None = None
    amount: Decimal

    suggested_category: str | None = None
    approved_category: str | None = None

    suggested_account_code: str | None = None
    suggested_account_name: str | None = None
    approved_account_code: str | None = None
    approved_account_name: str | None = None

    confidence_score: float
    uncertainty_indicators: list[dict[str, Any]] = Field(default_factory=list)
    missing_info_flags: list[dict[str, Any]] = Field(default_factory=list)
    duplicate_suspicion: dict[str, Any] = Field(default_factory=dict)

    preparation_status: str
    original_extracted_data: dict[str, Any] = Field(default_factory=dict)
    correction_history: list[dict[str, Any]] = Field(default_factory=list)
    resolution_notes: str | None = None

    approved_by: uuid.UUID | None = None
    approved_at: datetime | None = None
    handoff_batch_id: uuid.UUID | None = None
    handoff_at: datetime | None = None
    sent_to_agent_2_run_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AccountingPreparationRecordListOut(BaseModel):
    items: list[AccountingPreparationRecordOut]
    total: int


# ---------------------------------------------------------------------------
# Dashboard & Run Schemas
# ---------------------------------------------------------------------------


class AccountingIntakeDashboardOut(BaseModel):
    """Overview metrics for the Accounting Intake & Preparation Workspace."""

    firm_id: uuid.UUID
    client_id: uuid.UUID
    period_id: uuid.UUID
    latest_intake_id: uuid.UUID | None = None
    latest_intake_status: str | None = None
    latest_prepared_at: datetime | None = None

    total_source_documents: int = 0
    total_extracted_transactions: int = 0
    awaiting_preparation_count: int = 0
    awaiting_categorization_count: int = 0
    awaiting_account_mapping_count: int = 0
    missing_info_count: int = 0
    potential_duplicates_count: int = 0
    needs_review_count: int = 0
    ready_for_approval_count: int = 0
    approved_count: int = 0
    sent_to_agent_2_count: int = 0
    processing_count: int = 0
    failed_count: int = 0


class TriggerIntakePreparationIn(BaseModel):
    notes: str | None = None


class IntakePreparationRunOut(BaseModel):
    intake_record_id: uuid.UUID
    status: str
    transactions_count: int
    duplicates_count: int
    unmapped_count: int
    exceptions_count: int
    categorized_summary: dict[str, Any] = Field(default_factory=dict)
    ready_for_approval_count: int = 0
    needs_review_count: int = 0


# ---------------------------------------------------------------------------
# CA Review, Correction & Handoff Schemas
# ---------------------------------------------------------------------------


class CategoryCorrectionIn(BaseModel):
    approved_category: str = Field(..., min_length=1, max_length=64)
    note: str | None = None


class CoAMappingCorrectionIn(BaseModel):
    approved_account_code: str = Field(..., min_length=1, max_length=64)
    note: str | None = None


class ExceptionResolutionIn(BaseModel):
    transaction_date: str | None = None
    reference: str | None = None
    party: str | None = None
    description: str | None = None
    debit_amount: Decimal | None = None
    credit_amount: Decimal | None = None
    extracted_tax_amount: Decimal | None = None
    approved_category: str | None = None
    approved_account_code: str | None = None
    dismiss_duplicate: bool = False
    resolution_notes: str | None = None
    mark_ready_for_approval: bool = True


class ApproveRecordsIn(BaseModel):
    record_ids: list[uuid.UUID] = Field(default_factory=list)
    approve_all_ready: bool = False
    notes: str | None = None


class HandoffToAgent2In(BaseModel):
    record_ids: list[uuid.UUID] = Field(default_factory=list)
    submit_all_approved: bool = True
    notes: str | None = None


class HandoffToAgent2Out(BaseModel):
    handoff_batch_id: uuid.UUID
    submitted_count: int
    review_run_id: uuid.UUID
    status: str
    message: str


class SourceDocumentContextOut(BaseModel):
    document_id: uuid.UUID
    original_filename: str
    category: str
    detected_category: str | None = None
    status: str
    table_id: uuid.UUID | None = None
    table_name: str | None = None
    table_type: str | None = None
    row_index: int | None = None
    raw_row: dict[str, Any] = Field(default_factory=dict)
    normalized_row: dict[str, Any] = Field(default_factory=dict)
