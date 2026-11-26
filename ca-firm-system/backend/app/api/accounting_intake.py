"""Accounting Intake & Preparation API (Accounting Agent 1).

Routes are nested under /clients/{client_id}/periods/{period_id}/accounting/intake.
Consumes centrally extracted documents from Central Document Intelligence
and prepares structured accounting records for CA review and handoff to Agent 2.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query

from app.api.deps import Principal, SessionDep, requires
from app.schemas.accounting_intake import (
    AccountingIntakeDashboardOut,
    AccountingPreparationRecordListOut,
    AccountingPreparationRecordOut,
    ApproveRecordsIn,
    CategoryCorrectionIn,
    CoAMappingCorrectionIn,
    ExceptionResolutionIn,
    HandoffToAgent2In,
    HandoffToAgent2Out,
    IntakePreparationRunOut,
    SourceDocumentContextOut,
    TriggerIntakePreparationIn,
)
from app.services import accounting_intake as svc

router = APIRouter(
    prefix="/clients/{client_id}/periods/{period_id}/accounting/intake",
    tags=["accounting-intake"],
)


@router.get(
    "/dashboard",
    response_model=AccountingIntakeDashboardOut,
    summary="Get Accounting Agent 1 Overview Dashboard metrics",
)
async def get_dashboard(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    session: SessionDep,
    principal: Principal = Depends(requires("review:read")),
) -> AccountingIntakeDashboardOut:
    return await svc.get_intake_dashboard(
        session, principal, client_id=client_id, period_id=period_id
    )


@router.post(
    "/prepare",
    response_model=IntakePreparationRunOut,
    status_code=201,
    summary="Run Accounting Agent 1 (Intake & Preparation) on centrally extracted documents",
)
async def trigger_preparation(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    body: TriggerIntakePreparationIn,
    session: SessionDep,
    principal: Principal = Depends(requires("review:manage")),
) -> IntakePreparationRunOut:
    return await svc.run_intake_preparation(
        session, principal, client_id=client_id, period_id=period_id, notes=body.notes
    )


@router.get(
    "/records",
    response_model=AccountingPreparationRecordListOut,
    summary="List transaction-level preparation records",
)
async def list_records(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    session: SessionDep,
    principal: Principal = Depends(requires("review:read")),
    status: str | None = Query(default=None),
    category: str | None = Query(default=None),
    exceptions_only: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> AccountingPreparationRecordListOut:
    rows, total = await svc.list_preparation_records(
        session,
        principal,
        client_id=client_id,
        period_id=period_id,
        status=status,
        category=category,
        exceptions_only=exceptions_only,
        limit=limit,
        offset=offset,
    )
    return AccountingPreparationRecordListOut(
        items=[AccountingPreparationRecordOut.model_validate(r) for r in rows],
        total=total,
    )


@router.get(
    "/records/{record_id}/source-context",
    response_model=SourceDocumentContextOut,
    summary="Inspect original source document and extracted row for a preparation record",
)
async def get_source_context(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    record_id: uuid.UUID,
    session: SessionDep,
    principal: Principal = Depends(requires("review:read")),
) -> SourceDocumentContextOut:
    return await svc.get_source_document_context(
        session, principal, client_id=client_id, period_id=period_id, record_id=record_id
    )


@router.get(
    "/chart-of-accounts",
    summary="List existing company Chart of Accounts mappings (read-only)",
)
async def list_chart_of_accounts(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    session: SessionDep,
    principal: Principal = Depends(requires("review:read")),
) -> list[dict[str, Any]]:
    rows = await svc.list_client_chart_of_accounts(session, principal, client_id=client_id)
    return [
        {
            "id": str(m.id),
            "account_code": m.account_code,
            "account_name": m.account_name,
            "statement_type": m.statement_type,
            "category": m.category,
            "sub_category": m.sub_category,
            "is_debit_balance": m.is_debit_balance,
        }
        for m in rows
    ]


@router.patch(
    "/records/{record_id}/category",
    response_model=AccountingPreparationRecordOut,
    summary="CA review & correction of suggested accounting category",
)
async def correct_category(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    record_id: uuid.UUID,
    body: CategoryCorrectionIn,
    session: SessionDep,
    principal: Principal = Depends(requires("review:manage")),
) -> AccountingPreparationRecordOut:
    rec = await svc.correct_category(
        session, principal, client_id=client_id, period_id=period_id, record_id=record_id, body=body
    )
    return AccountingPreparationRecordOut.model_validate(rec)


@router.patch(
    "/records/{record_id}/coa-mapping",
    response_model=AccountingPreparationRecordOut,
    summary="CA review & correction of Chart of Accounts mapping (existing CoA only)",
)
async def correct_coa_mapping(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    record_id: uuid.UUID,
    body: CoAMappingCorrectionIn,
    session: SessionDep,
    principal: Principal = Depends(requires("review:manage")),
) -> AccountingPreparationRecordOut:
    rec = await svc.correct_coa_mapping(
        session, principal, client_id=client_id, period_id=period_id, record_id=record_id, body=body
    )
    return AccountingPreparationRecordOut.model_validate(rec)


@router.patch(
    "/records/{record_id}/resolve",
    response_model=AccountingPreparationRecordOut,
    summary="Resolve missing info, duplicate suspicion, or exception on a preparation record",
)
async def resolve_exception(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    record_id: uuid.UUID,
    body: ExceptionResolutionIn,
    session: SessionDep,
    principal: Principal = Depends(requires("review:manage")),
) -> AccountingPreparationRecordOut:
    rec = await svc.resolve_exception(
        session, principal, client_id=client_id, period_id=period_id, record_id=record_id, body=body
    )
    return AccountingPreparationRecordOut.model_validate(rec)


@router.post(
    "/approve",
    response_model=list[AccountingPreparationRecordOut],
    summary="Approve eligible prepared records for handoff",
)
async def approve_records(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    body: ApproveRecordsIn,
    session: SessionDep,
    principal: Principal = Depends(requires("review:manage")),
) -> list[AccountingPreparationRecordOut]:
    rows = await svc.approve_records(
        session, principal, client_id=client_id, period_id=period_id, body=body
    )
    return [AccountingPreparationRecordOut.model_validate(r) for r in rows]


@router.post(
    "/handoff",
    response_model=HandoffToAgent2Out,
    summary="Submit CA-approved preparation records to Accounting Agent 2 (Reconciliation)",
)
async def handoff_to_agent_2(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    body: HandoffToAgent2In,
    session: SessionDep,
    principal: Principal = Depends(requires("review:manage")),
) -> HandoffToAgent2Out:
    return await svc.handoff_to_agent_2(
        session, principal, client_id=client_id, period_id=period_id, body=body
    )


@router.delete(
    "/reset",
    summary="Reset (delete) all Agent 1 intake & preparation work for this client period",
)
async def reset_preparation(
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    session: SessionDep,
    principal: Principal = Depends(requires("review:manage")),
) -> dict[str, Any]:
    return await svc.reset_intake_preparation(
        session, principal, client_id=client_id, period_id=period_id
    )
