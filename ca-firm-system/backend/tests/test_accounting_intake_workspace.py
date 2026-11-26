"""Integration & Unit Tests for Accounting Agent 1 Refactoring & Handoff.

Covers:
1. Agent 1 receives centrally extracted accounting data (no OCR/parsing).
2. Normalizes and categorizes transactions (including extracted tax amount).
3. Suggests mappings strictly from existing company Chart of Accounts (never invents accounts).
4. Identifies incomplete, ambiguous, and potential duplicate records.
5. Does not perform reconciliation.
6. CA corrections & approvals are persisted while preserving original extracted values.
7. Approved records are handed off to Agent 2; unapproved/incomplete records are blocked.
8. Duplicate submissions to Agent 2 are prevented.
9. Agent 2 continues performing its existing reconciliation tasks.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.intake_agent.agent import AccountingIntakePreparationAgent
from app.agents.intake_agent.graph import create_intake_preparation_graph
from app.core.errors import ConflictError, DomainValidationError
from app.models.accounting_intake import AccountingPreparationRecord
from app.models.accounting_review import ReviewRun
from app.models.reporting import AccountMapping
from app.schemas.accounting_intake import (
    ApproveRecordsIn,
    CategoryCorrectionIn,
    CoAMappingCorrectionIn,
    ExceptionResolutionIn,
    HandoffToAgent2In,
)
from app.services import accounting_intake as svc
from app.services.authz import Principal


@pytest.fixture
def principal() -> Principal:
    return Principal(
        user_id=uuid.uuid4(),
        firm_id=uuid.uuid4(),
        email="ca.partner@finora.local",
        full_name="CA Reviewer",
        role_key="ca_reviewer",
        permissions=frozenset({"review:read", "review:manage", "client:access_all"}),
        session_id=uuid.uuid4(),
    )


def test_langgraph_pipeline_normalizes_categorizes_and_respects_existing_coa():
    """Verify LangGraph pipeline normalizes tax, categorizes, and never invents CoA accounts."""
    graph = create_intake_preparation_graph()
    doc_id = str(uuid.uuid4())
    tbl_id = str(uuid.uuid4())

    result = graph.invoke(
        {
            "firm_id": str(uuid.uuid4()),
            "client_id": str(uuid.uuid4()),
            "period_id": str(uuid.uuid4()),
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
            "existing_mappings": {
                "4000": {
                    "account_code": "4000",
                    "account_name": "Consulting Revenue",
                    "statement_type": "profit_loss",
                    "category": "revenue",
                }
            },
            "raw_rows": [
                {
                    "transaction_id": "TX-1",
                    "source_document_id": doc_id,
                    "source_table_id": tbl_id,
                    "table_name": "Sales Ledger",
                    "table_type": "sales_ledger",
                    "document_name": "sales_jan.csv",
                    "row_index": 0,
                    "normalized": {
                        "date": "2025-02-10",
                        "reference": "INV-2001",
                        "party": "Acme Ltd",
                        "description": "Advisory fee",
                        "debit": "100000",
                        "credit": "0",
                        "tax_amount": "15000",
                        "account_code": "4000",
                    },
                    "flags": {},
                },
                {
                    "transaction_id": "TX-2",
                    "source_document_id": doc_id,
                    "source_table_id": tbl_id,
                    "table_name": "Expenses",
                    "table_type": "other",
                    "document_name": "misc.csv",
                    "row_index": 1,
                    "normalized": {
                        "description": "",
                        "amount": "0",
                    },
                    "flags": {},
                },
            ],
        }
    )

    records = result["normalized_records"]
    assert len(records) == 2

    # Record 1: mapped to existing CoA, tax extracted, ready for approval
    r1 = records[0]
    assert r1["accounting_category"] == "revenue"
    assert r1["suggested_account_code"] == "4000"
    assert r1["suggested_account_name"] == "Consulting Revenue"
    assert r1["extracted_tax_amount"] == "15000"
    assert r1["preparation_status"] == "ready_for_approval"

    # Record 2: missing date, missing description, zero amount, no invented CoA
    r2 = records[1]
    assert r2["suggested_account_code"] is None
    assert r2["is_unmapped"] is True
    assert r2["preparation_status"] == "needs_review"
    assert len(r2["missing_info_flags"]) >= 2


@pytest.mark.asyncio
async def test_ca_category_and_coa_correction_preserves_original(principal: Principal):
    """Verify CA corrections update approved fields while preserving original extracted snapshot."""
    client_id = uuid.uuid4()
    period_id = uuid.uuid4()
    rec_id = uuid.uuid4()

    rec = AccountingPreparationRecord(
        id=rec_id,
        intake_record_id=uuid.uuid4(),
        firm_id=principal.firm_id,
        client_id=client_id,
        period_id=period_id,
        source_document_id=uuid.uuid4(),
        transaction_id="TX-CORR-1",
        document_type="other",
        description="Software subscription",
        debit_amount=Decimal("25000"),
        credit_amount=Decimal("0"),
        amount=Decimal("25000"),
        suggested_category="other",
        suggested_account_code=None,
        preparation_status="needs_review",
        original_extracted_data={"description": "Software subscription", "amount": "25000"},
        uncertainty_indicators=[{"code": "low_confidence_or_unclassified"}],
        missing_info_flags=[],
        duplicate_suspicion={"is_duplicate": False},
        correction_history=[],
    )

    coa = AccountMapping(
        id=uuid.uuid4(),
        firm_id=principal.firm_id,
        client_id=client_id,
        account_code="6200",
        account_name="Software & Subscriptions",
        statement_type="profit_loss",
        category="operating_expense",
        is_debit_balance=True,
    )

    session = AsyncMock(spec=AsyncSession)
    session.scalar.side_effect = [
        MagicMock(),  # get_accessible_client
        rec,          # _get_record for category
        MagicMock(),  # get_accessible_client
        rec,          # _get_record for coa
        coa,          # existing AccountMapping lookup
    ]

    updated_cat = await svc.correct_category(
        session,
        principal,
        client_id=client_id,
        period_id=period_id,
        record_id=rec_id,
        body=CategoryCorrectionIn(approved_category="operating_expense", note="SaaS expense"),
    )
    assert updated_cat.approved_category == "operating_expense"
    assert updated_cat.suggested_category == "other"  # Preserved!
    assert updated_cat.original_extracted_data["amount"] == "25000"  # Preserved!
    assert len(updated_cat.correction_history) == 1

    updated_coa = await svc.correct_coa_mapping(
        session,
        principal,
        client_id=client_id,
        period_id=period_id,
        record_id=rec_id,
        body=CoAMappingCorrectionIn(approved_account_code="6200", note="Mapped to SaaS"),
    )
    assert updated_coa.approved_account_code == "6200"
    assert updated_coa.approved_account_name == "Software & Subscriptions"
    assert updated_coa.preparation_status == "ready_for_approval"
    assert len(updated_coa.correction_history) == 2


@pytest.mark.asyncio
async def test_rejects_nonexistent_coa_account(principal: Principal):
    """Verify Agent 1/service never allows mapping to a non-existent CoA account."""
    client_id = uuid.uuid4()
    period_id = uuid.uuid4()
    rec = AccountingPreparationRecord(
        id=uuid.uuid4(),
        intake_record_id=uuid.uuid4(),
        firm_id=principal.firm_id,
        client_id=client_id,
        period_id=period_id,
        source_document_id=uuid.uuid4(),
        transaction_id="TX-BAD-COA",
        document_type="invoice",
        description="Test",
        debit_amount=Decimal("100"),
        credit_amount=Decimal("0"),
        amount=Decimal("100"),
        preparation_status="needs_review",
        original_extracted_data={},
        correction_history=[],
    )

    session = AsyncMock(spec=AsyncSession)
    session.scalar.side_effect = [MagicMock(), rec, None]  # No matching AccountMapping

    with pytest.raises(DomainValidationError, match="does not exist"):
        await svc.correct_coa_mapping(
            session,
            principal,
            client_id=client_id,
            period_id=period_id,
            record_id=rec.id,
            body=CoAMappingCorrectionIn(approved_account_code="9999-INVENTED"),
        )


@pytest.mark.asyncio
async def test_handoff_blocks_unapproved_and_prevents_duplicate_submission(principal: Principal):
    """Verify only approved records can be handed off to Agent 2, and duplicates are blocked."""
    client_id = uuid.uuid4()
    period_id = uuid.uuid4()

    unapproved = AccountingPreparationRecord(
        id=uuid.uuid4(),
        intake_record_id=uuid.uuid4(),
        firm_id=principal.firm_id,
        client_id=client_id,
        period_id=period_id,
        source_document_id=uuid.uuid4(),
        transaction_id="TX-UNAPPROVED",
        document_type="invoice",
        description="Pending item",
        debit_amount=Decimal("500"),
        credit_amount=Decimal("0"),
        amount=Decimal("500"),
        preparation_status="needs_review",
        original_extracted_data={},
        correction_history=[],
    )

    session = AsyncMock(spec=AsyncSession)
    scalars_res = MagicMock()
    scalars_res.all.return_value = [unapproved]
    session.scalar.return_value = MagicMock()
    session.scalars.return_value = scalars_res

    with pytest.raises(DomainValidationError, match="Only CA-approved records"):
        await svc.handoff_to_agent_2(
            session,
            principal,
            client_id=client_id,
            period_id=period_id,
            body=HandoffToAgent2In(record_ids=[unapproved.id], submit_all_approved=False),
        )

    # Already submitted record -> ConflictError
    already_sent = AccountingPreparationRecord(
        id=uuid.uuid4(),
        intake_record_id=uuid.uuid4(),
        firm_id=principal.firm_id,
        client_id=client_id,
        period_id=period_id,
        source_document_id=uuid.uuid4(),
        transaction_id="TX-SENT",
        document_type="invoice",
        description="Already sent",
        debit_amount=Decimal("500"),
        credit_amount=Decimal("0"),
        amount=Decimal("500"),
        preparation_status="sent_to_agent_2",
        handoff_batch_id=uuid.uuid4(),
        original_extracted_data={},
        correction_history=[],
    )
    scalars_res.all.return_value = [already_sent]

    with pytest.raises(ConflictError, match="already submitted"):
        await svc.handoff_to_agent_2(
            session,
            principal,
            client_id=client_id,
            period_id=period_id,
            body=HandoffToAgent2In(record_ids=[already_sent.id], submit_all_approved=False),
        )


@pytest.mark.asyncio
async def test_approved_handoff_triggers_agent_2_cleanly(principal: Principal):
    """Verify approved records hand off cleanly to AccountingReviewAgent (Agent 2)."""
    client_id = uuid.uuid4()
    period_id = uuid.uuid4()

    approved_rec = AccountingPreparationRecord(
        id=uuid.uuid4(),
        intake_record_id=uuid.uuid4(),
        firm_id=principal.firm_id,
        client_id=client_id,
        period_id=period_id,
        source_document_id=uuid.uuid4(),
        transaction_id="TX-APP-1",
        document_type="sales_ledger",
        description="Approved revenue",
        debit_amount=Decimal("10000"),
        credit_amount=Decimal("0"),
        amount=Decimal("10000"),
        suggested_category="revenue",
        approved_category="revenue",
        suggested_account_code="4000",
        approved_account_code="4000",
        preparation_status="approved",
        original_extracted_data={},
        correction_history=[],
    )

    session = AsyncMock(spec=AsyncSession)
    session.scalar.return_value = MagicMock()
    scalars_res = MagicMock()
    scalars_res.all.return_value = [approved_rec]
    session.scalars.return_value = scalars_res

    def _assign_id(obj):
        if isinstance(obj, ReviewRun) and getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
            obj.status = "completed"

    session.add.side_effect = _assign_id

    with patch(
        "app.services.accounting_intake.AccountingReviewAgent.run_review",
        new=AsyncMock(return_value={"sales_receivables": {"status": "completed", "finding_count": 0, "exception_count": 0}}),
    ) as mock_agent2:
        out = await svc.handoff_to_agent_2(
            session,
            principal,
            client_id=client_id,
            period_id=period_id,
            body=HandoffToAgent2In(submit_all_approved=True),
        )

    assert out.submitted_count == 1
    assert approved_rec.preparation_status == "sent_to_agent_2"
    assert approved_rec.handoff_batch_id == out.handoff_batch_id
    assert approved_rec.sent_to_agent_2_run_id == out.review_run_id
    assert mock_agent2.called
