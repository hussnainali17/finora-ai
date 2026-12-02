"""Real (database-backed) tests for workflow orchestration.

These drive the PUBLIC contract only (HTTP API + the orchestrator facades), so they hold for any
orchestration implementation. They use the real extraction pipeline, the real accounting agents
and a real PostgreSQL; only the specific failure/branch conditions are forced by patching a single
agent method.

Covered: accounting end-to-end, the data-quality gate, the CA approval pause/resume, durable state
(recovery from a fresh session), failure handling, tenant isolation on resume, and cross-module
routing in the complete CA workflow.
"""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import Principal
from app.core.errors import ConflictError, NotFoundError
from app.models import DataQualityFinding, ExtractionRun
from app.models.taxation import MultiModuleWorkflowRun
from app.models.workflows import WorkflowRun
from app.workflows.coordination.complete_workflow import CompleteCAWorkflowOrchestrator
from app.workflows.orchestrator import WorkflowOrchestrator
from app.workflows.taxation.orchestrator import TaxWorkflowOrchestrator
from tests import intake_fixtures as fx
from tests.conftest import World
from tests.test_documents import API, Setup
from tests.test_extraction import upload_and_extract


@pytest.fixture
async def s(api: httpx.AsyncClient, world: World) -> Setup:
    return await Setup(api, world).build()


def wf_url(s: Setup, tail: str = "") -> str:
    return f"{API}/clients/{s.client.id}/periods/{s.period_id}/workflows/{tail}"


async def _seed_tb_and_far(s: Setup, sf: Any, store: Any) -> None:
    await upload_and_extract(s, sf, store, fx.messy_trial_balance_xlsx())
    await upload_and_extract(
        s, sf, store, fx.fixed_assets_xlsx(), name="far.xlsx", category="fixed_asset_schedule"
    )


# ------------------------------------------------------------------ accounting: end to end


async def test_accounting_workflow_pauses_for_ca_then_completes_with_durable_state(
    s: Setup, api: httpx.AsyncClient, session_factory: async_sessionmaker[AsyncSession], store: Any
) -> None:
    await _seed_tb_and_far(s, session_factory, store)

    r = await api.post(wf_url(s), headers=s.hdr)
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["status"] == "paused_approval"
    assert run["current_step"] == "ca_approval"
    assert run["checkpoint_id"]
    # The persisted state must agree with the row's own columns (it used to stay at "running").
    st = run["state_data"]
    assert st["status"] == "paused_approval"
    assert st["step"] == "ca_approval"
    assert st["data_quality_passed"] is True
    assert st["review_completed"] is True
    assert st["workflow_id"] == run["id"]

    # Recovery: a brand-new session and orchestrator resume from what is in the database only.
    async with session_factory() as fresh:
        resumed = await WorkflowOrchestrator().resume_after_ca_approval(fresh, uuid.UUID(run["id"]))
        assert resumed.status == "completed"
        assert resumed.current_step == "completed"
        assert resumed.checkpoint_id is None
        assert resumed.state_data["ca_approval_granted"] is True
        assert resumed.state_data["reporting_completed"] is True
        # earlier state survives the resume
        assert resumed.state_data["data_quality_passed"] is True
        assert resumed.state_data["review_completed"] is True

    got = await api.get(wf_url(s, run["id"]), headers=s.hdr)
    assert got.json()["status"] == "completed"


async def test_accounting_workflow_without_adjustments_completes_without_pause(
    s: Setup, api: httpx.AsyncClient, session_factory: async_sessionmaker[AsyncSession], store: Any
) -> None:
    await upload_and_extract(s, session_factory, store, fx.messy_trial_balance_xlsx())
    r = await api.post(wf_url(s), headers=s.hdr)
    run = r.json()
    assert run["status"] == "completed" and run["current_step"] == "completed"
    assert run["state_data"]["ca_approval_granted"] is True
    assert run["state_data"]["reporting_completed"] is True


async def test_cannot_resume_a_run_that_is_not_paused(
    s: Setup, api: httpx.AsyncClient, session_factory: async_sessionmaker[AsyncSession], store: Any
) -> None:
    await upload_and_extract(s, session_factory, store, fx.messy_trial_balance_xlsx())
    run = (await api.post(wf_url(s), headers=s.hdr)).json()
    assert run["status"] == "completed"
    with pytest.raises(ConflictError, match="cannot be resumed"):
        async with session_factory() as fresh:
            await WorkflowOrchestrator().resume_after_ca_approval(fresh, uuid.UUID(run["id"]))


# ------------------------------------------------------------------ accounting: quality gate


async def test_quality_gate_fails_when_nothing_was_extracted(
    s: Setup, api: httpx.AsyncClient
) -> None:
    run = (await api.post(wf_url(s), headers=s.hdr)).json()
    assert run["status"] == "failed"
    assert "No extracted documents" in run["error_message"]
    assert run["state_data"]["status"] == "failed"
    assert "No extracted documents" in run["state_data"]["error"]


async def test_quality_gate_blocks_until_findings_are_resolved_then_runs_every_step(
    s: Setup, api: httpx.AsyncClient, session_factory: async_sessionmaker[AsyncSession], store: Any
) -> None:
    await upload_and_extract(s, session_factory, store, fx.messy_trial_balance_xlsx())
    async with session_factory() as db:
        er = (await db.scalars(select(ExtractionRun).where(ExtractionRun.client_id == s.client.id))).first()
        assert er is not None
        finding = DataQualityFinding(
            run_id=er.id,
            firm_id=er.firm_id,
            client_id=er.client_id,
            period_id=er.period_id,
            document_id=er.document_id,
            code="test_blocking_error",
            severity="error",
            message="blocking",
        )
        db.add(finding)
        await db.commit()
        finding_id = finding.id

    run = (await api.post(wf_url(s), headers=s.hdr)).json()
    assert run["status"] == "paused_approval"
    assert run["current_step"] == "data_quality_gate"
    assert run["state_data"]["status"] == "paused_approval"

    # Resuming while the error is still open must NOT let the run skip ahead.
    again = (await api.post(wf_url(s, f"{run['id']}/resume"), headers=s.hdr)).json()
    assert again["status"] == "paused_approval"
    assert again["current_step"] == "data_quality_gate"

    async with session_factory() as db:
        f = await db.get(DataQualityFinding, finding_id)
        assert f is not None
        f.status = "resolved"
        await db.commit()

    done = (await api.post(wf_url(s, f"{run['id']}/resume"), headers=s.hdr)).json()
    assert done["status"] == "completed"
    # the steps the old resume skipped really ran
    assert done["state_data"]["intake_preparation_completed"] is True
    assert done["state_data"]["review_completed"] is True
    assert done["state_data"]["reporting_completed"] is True


# ------------------------------------------------------------------ accounting: failures


async def test_agent_exception_fails_the_run_and_persists_the_error(
    s: Setup, api: httpx.AsyncClient, session_factory: async_sessionmaker[AsyncSession], store: Any
) -> None:
    await upload_and_extract(s, session_factory, store, fx.messy_trial_balance_xlsx())
    boom = AsyncMock(side_effect=RuntimeError("review exploded"))
    with patch("app.agents.accounting_review_agent.agent.AccountingReviewAgent.run_review", boom):
        run = (await api.post(wf_url(s), headers=s.hdr)).json()
    assert run["status"] == "failed"
    assert "review exploded" in run["error_message"]
    assert run["state_data"]["status"] == "failed"
    assert "review exploded" in run["state_data"]["error"]
    async with session_factory() as db:  # and it is really in the database
        row = await db.get(WorkflowRun, uuid.UUID(run["id"]))
        assert row is not None and row.status == "failed"


# ------------------------------------------------------------------ tenant isolation


async def test_other_firms_cannot_resume_or_read_a_workflow(
    s: Setup, api: httpx.AsyncClient, world: World,
    session_factory: async_sessionmaker[AsyncSession], store: Any,
) -> None:  # fmt: skip
    from tests.conftest import FIRM_ADMIN, login

    await _seed_tb_and_far(s, session_factory, store)
    run = (await api.post(wf_url(s), headers=s.hdr)).json()
    assert run["status"] == "paused_approval"

    other = await Setup(api, world).build()  # a different firm, its own client
    hdr = await login(api, await world.user(other.firm, FIRM_ADMIN, label="x"))
    r = await api.post(wf_url(other, f"{run['id']}/resume"), headers=hdr)
    assert r.status_code == 404, r.text
    r = await api.get(wf_url(other, run["id"]), headers=hdr)
    assert r.status_code == 404

    async with session_factory() as db:  # still paused: nothing happened to it
        row = await db.get(WorkflowRun, uuid.UUID(run["id"]))
        assert row is not None and row.status == "paused_approval"


# ------------------------------------------------------------------ complete CA workflow


def _principal(s: Setup) -> Principal:
    return Principal(
        user_id=s.admin.id,
        firm_id=s.firm.id,
        email=s.admin.email,
        full_name="Admin",
        role_key="firm_admin",
        permissions=frozenset({"workflow:execute", "workflow:read", "shared:publish", "client:read"}),
        session_id=uuid.uuid4(),
    )


async def test_complete_workflow_stops_when_accounting_fails(
    s: Setup, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    failed = WorkflowRun(
        id=uuid.uuid4(), firm_id=s.firm.id, client_id=s.client.id,
        period_id=uuid.UUID(s.period_id), status="failed", current_step="data_quality_gate",
        error_message="No extracted documents found for this period.",
    )  # fmt: skip
    tax_start = AsyncMock()
    with (
        patch.object(WorkflowOrchestrator, "initiate_workflow", AsyncMock(return_value=failed)),
        patch.object(TaxWorkflowOrchestrator, "initiate_workflow", tax_start),
    ):
        async with session_factory() as db:
            run = await CompleteCAWorkflowOrchestrator().initiate_complete_workflow(
                db, firm_id=s.firm.id, client_id=s.client.id,
                period_id=uuid.UUID(s.period_id), principal=_principal(s),
            )  # fmt: skip
    assert run.status == "failed"
    assert "No extracted documents" in (run.error_message or "")
    assert run.state_data["status"] == "failed"
    tax_start.assert_not_called()  # taxation must never start from a failed accounting run


async def test_complete_workflow_stops_when_taxation_fails(
    s: Setup, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from app.models.taxation import TaxWorkflowRun

    acct = WorkflowRun(
        id=uuid.uuid4(), firm_id=s.firm.id, client_id=s.client.id,
        period_id=uuid.UUID(s.period_id), status="completed", current_step="completed",
    )  # fmt: skip
    pub = type("Out", (), {"id": uuid.uuid4(), "version": 1, "summary": {"net_profit": 1}})()
    tax = TaxWorkflowRun(
        id=uuid.uuid4(), firm_id=s.firm.id, client_id=s.client.id,
        period_id=uuid.UUID(s.period_id), engagement_id=uuid.uuid4(),
        status="failed", current_step="data_reconciliation", error_message="tax data missing",
    )  # fmt: skip
    with (
        patch.object(WorkflowOrchestrator, "initiate_workflow", AsyncMock(return_value=acct)),
        patch(
            "app.workflows.coordination.graph.get_latest_approved_accounting_output",
            AsyncMock(return_value=pub),
        ),
        patch.object(TaxWorkflowOrchestrator, "initiate_workflow", AsyncMock(return_value=tax)),
    ):
        async with session_factory() as db:
            run = await CompleteCAWorkflowOrchestrator().initiate_complete_workflow(
                db, firm_id=s.firm.id, client_id=s.client.id,
                period_id=uuid.UUID(s.period_id), principal=_principal(s),
            )  # fmt: skip
    assert run.status == "failed"
    assert "tax data missing" in (run.error_message or "")
    assert "consolidated_report" not in run.state_data or not run.state_data["consolidated_report"]


async def test_complete_workflow_resume_is_scoped_to_the_callers_firm(
    s: Setup, world: World, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    other = await Setup(s.api, world).build()
    async with session_factory() as db:
        run = MultiModuleWorkflowRun(
            firm_id=s.firm.id, client_id=s.client.id, period_id=uuid.UUID(s.period_id),
            status="paused_final_signoff", current_module="final_ca_review",
            state_data={"status": "paused_final_signoff"},
        )  # fmt: skip
        db.add(run)
        await db.commit()
        run_id = run.id
    intruder = Principal(
        user_id=other.admin.id, firm_id=other.firm.id, email="x@y.z", full_name="X",
        role_key="firm_admin", permissions=frozenset({"workflow:execute"}), session_id=uuid.uuid4(),
    )  # fmt: skip
    async with session_factory() as db:
        with pytest.raises(NotFoundError):
            await CompleteCAWorkflowOrchestrator().resume_complete_workflow(
                db, workflow_id=run_id, principal=intruder
            )
    async with session_factory() as db:
        row = await db.get(MultiModuleWorkflowRun, run_id)
        assert row is not None and row.status == "paused_final_signoff"
