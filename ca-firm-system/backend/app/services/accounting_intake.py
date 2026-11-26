"""Service layer for Accounting Agent 1 (Accounting Intake & Preparation Agent).

Handles:
- Overview dashboard metrics
- Triggering Agent 1 intake & preparation over Central Document Intelligence outputs
- Listing & inspecting transaction-level preparation records and original source documents
- CA review & correction of categories, Chart of Accounts mappings (strictly from existing CoA),
  and exceptions/incomplete records (always preserving original extracted values)
- CA approval and duplicate-safe handoff to Accounting Agent 2 (Reconciliation Agent)
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.agents.accounting_review_agent.agent import AccountingReviewAgent
from app.agents.intake_agent.agent import (
    LOCKED_PREPARATION_STATUSES,
    AccountingIntakePreparationAgent,
)
from app.core.errors import ConflictError, DomainValidationError, NotFoundError
from app.models import (
    Document,
    ExtractedRow,
    ExtractedTable,
    ExtractionRun,
)
from app.models.accounting_intake import AccountingIntakeRecord, AccountingPreparationRecord
from app.models.accounting_review import ReviewRun
from app.models.reporting import AccountMapping
from app.schemas.accounting_intake import (
    AccountingIntakeDashboardOut,
    ApproveRecordsIn,
    CategoryCorrectionIn,
    CoAMappingCorrectionIn,
    ExceptionResolutionIn,
    HandoffToAgent2In,
    HandoffToAgent2Out,
    IntakePreparationRunOut,
    SourceDocumentContextOut,
)
from app.services.audit import record_audit
from app.services.authz import Principal, get_accessible_client, require_permission

logger = logging.getLogger("app.services.accounting_intake")


def _recompute_status(rec: AccountingPreparationRecord) -> str:
    """Determines whether a record is ready_for_approval or still needs_review."""
    if rec.preparation_status in LOCKED_PREPARATION_STATUSES:
        return rec.preparation_status

    has_missing = bool(rec.missing_info_flags)
    has_dup = bool((rec.duplicate_suspicion or {}).get("is_duplicate"))
    has_uncert = bool(rec.uncertainty_indicators)
    effective_cat = rec.approved_category or rec.suggested_category
    effective_coa = rec.approved_account_code or rec.suggested_account_code

    if has_missing or has_dup or has_uncert or not effective_cat or effective_cat == "other" or not effective_coa:
        return "needs_review"
    return "ready_for_approval"


async def _get_record(
    session: AsyncSession,
    principal: Principal,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    record_id: uuid.UUID,
) -> AccountingPreparationRecord:
    rec = await session.scalar(
        select(AccountingPreparationRecord).where(
            AccountingPreparationRecord.id == record_id,
            AccountingPreparationRecord.firm_id == principal.firm_id,
            AccountingPreparationRecord.client_id == client_id,
            AccountingPreparationRecord.period_id == period_id,
        )
    )
    if rec is None:
        raise NotFoundError("Preparation record not found")
    return rec


async def get_intake_dashboard(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
) -> AccountingIntakeDashboardOut:
    require_permission(principal, "review:read")
    await get_accessible_client(session, principal, client_id)

    # Total processed source documents in Central Document Intelligence for this period
    total_docs = (
        await session.scalar(
            select(func.count(Document.id)).where(
                Document.firm_id == principal.firm_id,
                Document.client_id == client_id,
                Document.period_id == period_id,
                Document.deleted_at.is_(None),
                Document.status == "processed",
            )
        )
        or 0
    )

    # Latest intake batch
    latest_intake = await session.scalar(
        select(AccountingIntakeRecord)
        .where(
            AccountingIntakeRecord.firm_id == principal.firm_id,
            AccountingIntakeRecord.client_id == client_id,
            AccountingIntakeRecord.period_id == period_id,
        )
        .order_by(AccountingIntakeRecord.created_at.desc())
        .limit(1)
    )

    # Preparation records
    prep_records = (
        await session.scalars(
            select(AccountingPreparationRecord).where(
                AccountingPreparationRecord.firm_id == principal.firm_id,
                AccountingPreparationRecord.client_id == client_id,
                AccountingPreparationRecord.period_id == period_id,
            )
        )
    ).all()

    # Count extracted rows from LIVE (non-deleted) documents if preparation hasn't run yet
    extracted_rows_count = (
        await session.scalar(
            select(func.count(ExtractedRow.id))
            .join(ExtractedTable, ExtractedRow.table_id == ExtractedTable.id)
            .join(ExtractionRun, ExtractedTable.run_id == ExtractionRun.id)
            .join(Document, ExtractedTable.document_id == Document.id)
            .where(
                ExtractedTable.firm_id == principal.firm_id,
                ExtractedTable.client_id == client_id,
                ExtractedTable.period_id == period_id,
                ExtractionRun.is_current.is_(True),
                Document.deleted_at.is_(None),
                Document.status == "processed",
            )
        )
        or 0
    )

    total_tx = len(prep_records) if prep_records else extracted_rows_count
    awaiting_prep = (
        extracted_rows_count if not prep_records else sum(1 for r in prep_records if r.preparation_status in ("awaiting_preparation", "in_preparation"))
    )
    awaiting_cat = sum(
        1
        for r in prep_records
        if not r.approved_category and (not r.suggested_category or r.suggested_category == "other")
    )
    awaiting_coa = sum(
        1 for r in prep_records if not r.approved_account_code and not r.suggested_account_code
    )
    missing_info = sum(1 for r in prep_records if bool(r.missing_info_flags))
    potential_dups = sum(1 for r in prep_records if bool((r.duplicate_suspicion or {}).get("is_duplicate")))
    needs_review = sum(1 for r in prep_records if r.preparation_status == "needs_review")
    ready_for_approval = sum(1 for r in prep_records if r.preparation_status == "ready_for_approval")
    approved = sum(1 for r in prep_records if r.preparation_status == "approved")
    sent_to_agent_2 = sum(1 for r in prep_records if r.preparation_status == "sent_to_agent_2")
    processing = sum(1 for r in prep_records if r.preparation_status == "processing")
    failed = sum(1 for r in prep_records if r.preparation_status == "failed")

    return AccountingIntakeDashboardOut(
        firm_id=principal.firm_id,
        client_id=client_id,
        period_id=period_id,
        latest_intake_id=latest_intake.id if latest_intake else None,
        latest_intake_status=latest_intake.status if latest_intake else None,
        latest_prepared_at=latest_intake.created_at if latest_intake else None,
        total_source_documents=total_docs,
        total_extracted_transactions=total_tx,
        awaiting_preparation_count=awaiting_prep,
        awaiting_categorization_count=awaiting_cat,
        awaiting_account_mapping_count=awaiting_coa,
        missing_info_count=missing_info,
        potential_duplicates_count=potential_dups,
        needs_review_count=needs_review,
        ready_for_approval_count=ready_for_approval,
        approved_count=approved,
        sent_to_agent_2_count=sent_to_agent_2,
        processing_count=processing,
        failed_count=failed,
    )


async def run_intake_preparation(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    notes: str | None = None,
) -> IntakePreparationRunOut:
    require_permission(principal, "review:manage")
    await get_accessible_client(session, principal, client_id)

    agent = AccountingIntakePreparationAgent()
    result = await agent.execute_intake_preparation(
        session,
        firm_id=principal.firm_id,
        client_id=client_id,
        period_id=period_id,
        prepared_by=principal.user_id,
        notes=notes,
    )

    record_audit(
        session,
        action="accounting.intake_prepared",
        actor=principal,
        target_type="accounting_intake_record",
        target_id=uuid.UUID(result["intake_record_id"]),
        client_id=client_id,
        metadata={
            "period_id": str(period_id),
            "transactions_count": result["transactions_count"],
            "ready_for_approval_count": result.get("ready_for_approval_count", 0),
            "needs_review_count": result.get("needs_review_count", 0),
        },
    )
    await session.commit()

    return IntakePreparationRunOut(
        intake_record_id=uuid.UUID(result["intake_record_id"]),
        status=result["status"],
        transactions_count=result["transactions_count"],
        duplicates_count=result["duplicates_count"],
        unmapped_count=result["unmapped_count"],
        exceptions_count=result["exceptions_count"],
        categorized_summary=result["categorized_summary"],
        ready_for_approval_count=result.get("ready_for_approval_count", 0),
        needs_review_count=result.get("needs_review_count", 0),
    )


async def list_preparation_records(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    status: str | None = None,
    category: str | None = None,
    exceptions_only: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> tuple[list[AccountingPreparationRecord], int]:
    require_permission(principal, "review:read")
    await get_accessible_client(session, principal, client_id)

    stmt = select(AccountingPreparationRecord).where(
        AccountingPreparationRecord.firm_id == principal.firm_id,
        AccountingPreparationRecord.client_id == client_id,
        AccountingPreparationRecord.period_id == period_id,
    )
    if status:
        stmt = stmt.where(AccountingPreparationRecord.preparation_status == status)
    if category:
        stmt = stmt.where(
            (AccountingPreparationRecord.approved_category == category)
            | (
                AccountingPreparationRecord.approved_category.is_(None)
                & (AccountingPreparationRecord.suggested_category == category)
            )
        )

    stmt = stmt.order_by(AccountingPreparationRecord.created_at.asc(), AccountingPreparationRecord.source_row_index.asc())
    all_rows = list((await session.scalars(stmt)).all())

    if exceptions_only:
        all_rows = [
            r
            for r in all_rows
            if r.preparation_status == "needs_review"
            or bool(r.missing_info_flags)
            or bool(r.uncertainty_indicators)
            or bool((r.duplicate_suspicion or {}).get("is_duplicate"))
            or (not r.approved_account_code and not r.suggested_account_code)
        ]

    total = len(all_rows)
    return all_rows[offset : offset + limit], total


async def get_source_document_context(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    record_id: uuid.UUID,
) -> SourceDocumentContextOut:
    require_permission(principal, "review:read")
    await get_accessible_client(session, principal, client_id)
    rec = await _get_record(session, principal, client_id, period_id, record_id)

    doc = await session.get(Document, rec.source_document_id)
    if doc is None:
        raise NotFoundError("Source document not found")

    tbl = await session.get(ExtractedTable, rec.source_table_id) if rec.source_table_id else None
    raw_row: dict[str, Any] = {}
    norm_row: dict[str, Any] = rec.original_extracted_data or {}

    if tbl and rec.source_row_index is not None:
        row = await session.scalar(
            select(ExtractedRow).where(
                ExtractedRow.table_id == tbl.id,
                ExtractedRow.row_index == rec.source_row_index,
            )
        )
        if row:
            raw_row = row.raw or {}
            norm_row = row.normalized or norm_row

    return SourceDocumentContextOut(
        document_id=doc.id,
        original_filename=doc.original_filename,
        category=doc.category,
        detected_category=doc.detected_category,
        status=doc.status,
        table_id=tbl.id if tbl else None,
        table_name=tbl.name if tbl else None,
        table_type=(tbl.confirmed_type or tbl.detected_type) if tbl else rec.document_type,
        row_index=rec.source_row_index,
        raw_row=raw_row,
        normalized_row=norm_row,
    )


async def list_client_chart_of_accounts(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
) -> list[AccountMapping]:
    require_permission(principal, "review:read")
    await get_accessible_client(session, principal, client_id)
    res = await session.scalars(
        select(AccountMapping)
        .where(
            AccountMapping.firm_id == principal.firm_id,
            AccountMapping.client_id == client_id,
        )
        .order_by(AccountMapping.account_code.asc())
    )
    return list(res.all())


async def correct_category(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    record_id: uuid.UUID,
    body: CategoryCorrectionIn,
) -> AccountingPreparationRecord:
    require_permission(principal, "review:manage")
    await get_accessible_client(session, principal, client_id)
    rec = await _get_record(session, principal, client_id, period_id, record_id)

    if rec.preparation_status in ("sent_to_agent_2", "processing"):
        raise ConflictError("Cannot modify a record already submitted to Agent 2")

    prev = rec.approved_category or rec.suggested_category
    rec.approved_category = body.approved_category
    # Remove low_confidence_or_unclassified uncertainty if resolved
    rec.uncertainty_indicators = [
        u for u in (rec.uncertainty_indicators or []) if u.get("code") != "low_confidence_or_unclassified"
    ]
    history = list(rec.correction_history or [])
    history.append(
        {
            "action": "category_corrected",
            "from": prev,
            "to": body.approved_category,
            "actor_id": str(principal.user_id),
            "actor_email": principal.email,
            "timestamp": datetime.now(UTC).isoformat(),
            "note": body.note,
        }
    )
    rec.correction_history = history
    if rec.preparation_status == "approved":
        # Re-open approval if CA changed category
        rec.preparation_status = _recompute_status(rec)
        rec.approved_by = None
        rec.approved_at = None
    else:
        rec.preparation_status = _recompute_status(rec)

    flag_modified(rec, "correction_history")
    flag_modified(rec, "uncertainty_indicators")
    await session.commit()
    await session.refresh(rec)
    return rec


async def correct_coa_mapping(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    record_id: uuid.UUID,
    body: CoAMappingCorrectionIn,
) -> AccountingPreparationRecord:
    require_permission(principal, "review:manage")
    await get_accessible_client(session, principal, client_id)
    rec = await _get_record(session, principal, client_id, period_id, record_id)

    if rec.preparation_status in ("sent_to_agent_2", "processing"):
        raise ConflictError("Cannot modify a record already submitted to Agent 2")

    # Enforce existing Chart of Accounts rule: never invent accounts
    coa = await session.scalar(
        select(AccountMapping).where(
            AccountMapping.firm_id == principal.firm_id,
            AccountMapping.client_id == client_id,
            AccountMapping.account_code == body.approved_account_code,
        )
    )
    if coa is None:
        raise DomainValidationError(
            f"Account code '{body.approved_account_code}' does not exist in this client's Chart of Accounts."
        )

    prev = rec.approved_account_code or rec.suggested_account_code
    rec.approved_account_code = coa.account_code
    rec.approved_account_name = coa.account_name
    rec.uncertainty_indicators = [
        u for u in (rec.uncertainty_indicators or []) if u.get("code") != "unmapped_account_code"
    ]

    history = list(rec.correction_history or [])
    history.append(
        {
            "action": "coa_mapping_corrected",
            "from": prev,
            "to": coa.account_code,
            "to_name": coa.account_name,
            "actor_id": str(principal.user_id),
            "actor_email": principal.email,
            "timestamp": datetime.now(UTC).isoformat(),
            "note": body.note,
        }
    )
    rec.correction_history = history
    if rec.preparation_status == "approved":
        rec.preparation_status = _recompute_status(rec)
        rec.approved_by = None
        rec.approved_at = None
    else:
        rec.preparation_status = _recompute_status(rec)

    flag_modified(rec, "correction_history")
    flag_modified(rec, "uncertainty_indicators")
    await session.commit()
    await session.refresh(rec)
    return rec


async def resolve_exception(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    record_id: uuid.UUID,
    body: ExceptionResolutionIn,
) -> AccountingPreparationRecord:
    require_permission(principal, "review:manage")
    await get_accessible_client(session, principal, client_id)
    rec = await _get_record(session, principal, client_id, period_id, record_id)

    if rec.preparation_status in ("sent_to_agent_2", "processing"):
        raise ConflictError("Cannot modify a record already submitted to Agent 2")

    changes: dict[str, Any] = {}
    if body.transaction_date is not None:
        rec.transaction_date = body.transaction_date
        changes["transaction_date"] = body.transaction_date
        rec.missing_info_flags = [
            f for f in (rec.missing_info_flags or []) if f.get("issue") != "missing_transaction_date"
        ]
    if body.reference is not None:
        rec.reference = body.reference
        changes["reference"] = body.reference
        rec.missing_info_flags = [
            f for f in (rec.missing_info_flags or []) if f.get("issue") != "missing_supporting_reference"
        ]
    if body.party is not None:
        rec.party = body.party
        changes["party"] = body.party
    if body.description is not None:
        rec.description = body.description
        changes["description"] = body.description
        rec.missing_info_flags = [
            f for f in (rec.missing_info_flags or []) if f.get("issue") != "missing_description"
        ]
    if body.debit_amount is not None:
        rec.debit_amount = body.debit_amount
        changes["debit_amount"] = str(body.debit_amount)
    if body.credit_amount is not None:
        rec.credit_amount = body.credit_amount
        changes["credit_amount"] = str(body.credit_amount)
    if body.debit_amount is not None or body.credit_amount is not None:
        rec.amount = max(rec.debit_amount, rec.credit_amount)
        if rec.amount > Decimal(0):
            rec.missing_info_flags = [
                f for f in (rec.missing_info_flags or []) if f.get("issue") != "missing_or_zero_amount"
            ]
    if body.extracted_tax_amount is not None:
        rec.extracted_tax_amount = body.extracted_tax_amount
        changes["extracted_tax_amount"] = str(body.extracted_tax_amount)
    if body.approved_category is not None:
        rec.approved_category = body.approved_category
        changes["approved_category"] = body.approved_category
    if body.approved_account_code is not None:
        coa = await session.scalar(
            select(AccountMapping).where(
                AccountMapping.firm_id == principal.firm_id,
                AccountMapping.client_id == client_id,
                AccountMapping.account_code == body.approved_account_code,
            )
        )
        if coa is None:
            raise DomainValidationError(
                f"Account code '{body.approved_account_code}' does not exist in this client's Chart of Accounts."
            )
        rec.approved_account_code = coa.account_code
        rec.approved_account_name = coa.account_name
        changes["approved_account_code"] = coa.account_code
    if body.dismiss_duplicate:
        rec.duplicate_suspicion = {"is_duplicate": False, "dismissed_by": str(principal.user_id)}
        changes["dismiss_duplicate"] = True

    if body.resolution_notes is not None:
        rec.resolution_notes = body.resolution_notes

    if body.mark_ready_for_approval:
        # Clear remaining non-blocking uncertainty indicators when CA explicitly resolves
        rec.uncertainty_indicators = []
        rec.missing_info_flags = []

    history = list(rec.correction_history or [])
    history.append(
        {
            "action": "exception_resolved",
            "changes": changes,
            "actor_id": str(principal.user_id),
            "actor_email": principal.email,
            "timestamp": datetime.now(UTC).isoformat(),
            "note": body.resolution_notes,
        }
    )
    rec.correction_history = history
    rec.preparation_status = "ready_for_approval" if body.mark_ready_for_approval else _recompute_status(rec)

    flag_modified(rec, "correction_history")
    flag_modified(rec, "missing_info_flags")
    flag_modified(rec, "uncertainty_indicators")
    flag_modified(rec, "duplicate_suspicion")
    await session.commit()
    await session.refresh(rec)
    return rec


async def approve_records(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    body: ApproveRecordsIn,
) -> list[AccountingPreparationRecord]:
    require_permission(principal, "review:manage")
    await get_accessible_client(session, principal, client_id)

    stmt = select(AccountingPreparationRecord).where(
        AccountingPreparationRecord.firm_id == principal.firm_id,
        AccountingPreparationRecord.client_id == client_id,
        AccountingPreparationRecord.period_id == period_id,
    )
    if body.record_ids:
        stmt = stmt.where(AccountingPreparationRecord.id.in_(body.record_ids))
    elif body.approve_all_ready:
        stmt = stmt.where(AccountingPreparationRecord.preparation_status == "ready_for_approval")
    else:
        raise DomainValidationError("Provide record_ids or set approve_all_ready=true")

    records = list((await session.scalars(stmt)).all())
    if not records:
        raise NotFoundError("No eligible preparation records found to approve")

    now = datetime.now(UTC)
    approved_list: list[AccountingPreparationRecord] = []
    for rec in records:
        if rec.preparation_status in ("sent_to_agent_2", "processing"):
            continue
        if rec.preparation_status == "needs_review" or rec.preparation_status == "failed":
            raise DomainValidationError(
                f"Record {rec.transaction_id} has status '{rec.preparation_status}' and must be resolved before approval."
            )
        rec.preparation_status = "approved"
        rec.approved_by = principal.user_id
        rec.approved_at = now
        history = list(rec.correction_history or [])
        history.append(
            {
                "action": "approved",
                "actor_id": str(principal.user_id),
                "actor_email": principal.email,
                "timestamp": now.isoformat(),
                "note": body.notes,
            }
        )
        rec.correction_history = history
        flag_modified(rec, "correction_history")
        approved_list.append(rec)

    record_audit(
        session,
        action="accounting.intake_records_approved",
        actor=principal,
        target_type="accounting_preparation_record",
        client_id=client_id,
        metadata={"period_id": str(period_id), "count": len(approved_list)},
    )
    await session.commit()
    for r in approved_list:
        await session.refresh(r)
    return approved_list


async def handoff_to_agent_2(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    body: HandoffToAgent2In,
) -> HandoffToAgent2Out:
    """Hands off CA-approved preparation records to Accounting Agent 2 (Reconciliation Agent).

    Prevents duplicate submissions and blocks unapproved/incomplete records.
    Preserves Agent 2's reconciliation logic untouched.
    """
    require_permission(principal, "review:manage")
    await get_accessible_client(session, principal, client_id)

    stmt = select(AccountingPreparationRecord).where(
        AccountingPreparationRecord.firm_id == principal.firm_id,
        AccountingPreparationRecord.client_id == client_id,
        AccountingPreparationRecord.period_id == period_id,
    )
    if body.record_ids:
        stmt = stmt.where(AccountingPreparationRecord.id.in_(body.record_ids))
    elif body.submit_all_approved:
        stmt = stmt.where(AccountingPreparationRecord.preparation_status == "approved")
    else:
        raise DomainValidationError("Provide record_ids or set submit_all_approved=true")

    records = list((await session.scalars(stmt)).all())
    if not records:
        raise DomainValidationError("No CA-approved preparation records available for submission to Agent 2.")

    for rec in records:
        if rec.preparation_status in ("sent_to_agent_2", "processing"):
            raise ConflictError(
                f"Record {rec.transaction_id} was already submitted to Agent 2 (batch {rec.handoff_batch_id})."
            )
        if rec.preparation_status != "approved":
            raise DomainValidationError(
                f"Record {rec.transaction_id} is '{rec.preparation_status}'. Only CA-approved records may be submitted to Agent 2."
            )

    batch_id = uuid.uuid4()
    now = datetime.now(UTC)

    # Create ReviewRun for Agent 2 (Reconciliation Agent)
    review_run = ReviewRun(
        firm_id=principal.firm_id,
        client_id=client_id,
        period_id=period_id,
        status="running",
        trigger="manual",
        triggered_by=principal.user_id,
        started_at=now,
    )
    session.add(review_run)
    await session.flush()

    for rec in records:
        rec.preparation_status = "sent_to_agent_2"
        rec.handoff_batch_id = batch_id
        rec.handoff_at = now
        rec.sent_to_agent_2_run_id = review_run.id
        history = list(rec.correction_history or [])
        history.append(
            {
                "action": "sent_to_agent_2",
                "handoff_batch_id": str(batch_id),
                "review_run_id": str(review_run.id),
                "actor_id": str(principal.user_id),
                "timestamp": now.isoformat(),
                "note": body.notes,
            }
        )
        rec.correction_history = history
        flag_modified(rec, "correction_history")

    record_audit(
        session,
        action="accounting.intake_handoff_agent_2",
        actor=principal,
        target_type="review_run",
        target_id=review_run.id,
        client_id=client_id,
        metadata={
            "period_id": str(period_id),
            "handoff_batch_id": str(batch_id),
            "submitted_count": len(records),
        },
    )
    await session.commit()

    # Trigger Agent 2 (Accounting Review & Reconciliation Agent) without altering Agent 2 logic
    agent2 = AccountingReviewAgent()
    await agent2.run_review(
        session,
        review_run_id=review_run.id,
        client_id=client_id,
        period_id=period_id,
        firm_id=principal.firm_id,
    )
    await session.commit()
    await session.refresh(review_run)

    return HandoffToAgent2Out(
        handoff_batch_id=batch_id,
        submitted_count=len(records),
        review_run_id=review_run.id,
        status=review_run.status,
        message=f"Submitted {len(records)} approved records to Accounting Agent 2 (ReviewRun {review_run.id}).",
    )


async def reset_intake_preparation(
    session: AsyncSession,
    principal: Principal,
    *,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
) -> dict[str, Any]:
    """Deletes all Agent 1 intake & preparation records for the given client and period.

    Does NOT touch Central Document Intelligence files/extractions or other clients' data.
    """
    require_permission(principal, "review:manage")
    await get_accessible_client(session, principal, client_id)

    prep_del = await session.execute(
        delete(AccountingPreparationRecord).where(
            AccountingPreparationRecord.firm_id == principal.firm_id,
            AccountingPreparationRecord.client_id == client_id,
            AccountingPreparationRecord.period_id == period_id,
        )
    )
    intake_del = await session.execute(
        delete(AccountingIntakeRecord).where(
            AccountingIntakeRecord.firm_id == principal.firm_id,
            AccountingIntakeRecord.client_id == client_id,
            AccountingIntakeRecord.period_id == period_id,
        )
    )

    deleted_prep = prep_del.rowcount or 0
    deleted_intake = intake_del.rowcount or 0

    record_audit(
        session,
        action="accounting.intake_reset",
        actor=principal,
        target_type="accounting_intake_record",
        client_id=client_id,
        metadata={
            "period_id": str(period_id),
            "deleted_preparation_records": deleted_prep,
            "deleted_intake_batches": deleted_intake,
        },
    )
    await session.commit()

    return {
        "deleted_preparation_records": deleted_prep,
        "deleted_intake_batches": deleted_intake,
        "message": f"Reset Agent 1 work: deleted {deleted_prep} preparation record(s) and {deleted_intake} intake batch(es) for this client period.",
    }
