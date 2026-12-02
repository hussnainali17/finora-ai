"""Complete CA workflow runner.

Owns the durable run (``MultiModuleWorkflowRun``): creating it (and the tax engagement it needs),
driving the complete-workflow graph (``app.workflows.coordination.graph``) and writing the state
back after every node. The graph decides what happens next.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Principal
from app.core.errors import ConflictError, NotFoundError
from app.models.identity import AccountingPeriod
from app.models.taxation import MultiModuleWorkflowRun, TaxEngagement
from app.workflows.coordination.graph import get_complete_graph
from app.workflows.engine import (
    WorkflowRuntime,
    emit_status,
    mark_failed,
    reportable,
    run_graph,
    save_run,
)
from app.workflows.states.orchestrator_state import CompleteCAWorkflowState

logger = logging.getLogger("app.workflows.complete_ca")

_STEP = {"step_column": "current_module", "step_key": "current_module"}


class CompleteCAWorkflowOrchestrator:
    """Starts, resumes and records Complete CA workflow runs."""

    async def initiate_complete_workflow(
        self,
        session: AsyncSession,
        *,
        firm_id: uuid.UUID,
        client_id: uuid.UUID,
        period_id: uuid.UUID,
        principal: Principal,
        tax_year: int = 2025,
    ) -> MultiModuleWorkflowRun:
        """Starts a new top-level run and executes it up to the first gate (or the end)."""
        tax_eng = await self._find_or_create_engagement(
            session, firm_id, client_id, period_id, principal, tax_year
        )
        run = MultiModuleWorkflowRun(
            firm_id=firm_id,
            client_id=client_id,
            period_id=period_id,
            status="running",
            current_module="accounting",
            initiated_by=principal.user_id,
            state_data={},
        )
        session.add(run)
        await session.commit()
        await session.refresh(run)

        state: CompleteCAWorkflowState = {
            "workflow_id": str(run.id),
            "firm_id": str(firm_id),
            "client_id": str(client_id),
            "period_id": str(period_id),
            "tax_engagement_id": str(tax_eng.id),
            "current_module": "accounting",
            "status": "running",
            "gate_checkpoint": None,
            "accounting_workflow_id": None,
            "accounting_output_id": None,
            "accounting_output_version": None,
            "accounting_approved": False,
            "taxation_workflow_id": None,
            "taxation_output_id": None,
            "taxation_output_version": None,
            "taxation_approved": False,
            "cross_module_validation": {},
            "consolidated_report": {},
            "ca_final_signoff": False,
            "error": None,
        }
        return await self._execute(
            session, run.id, state, WorkflowRuntime(session=session, principal=principal),
            fail_run_on_error=True,
        )  # fmt: skip

    async def resume_complete_workflow(
        self,
        session: AsyncSession,
        *,
        workflow_id: uuid.UUID,
        principal: Principal,
        notes: str | None = None,
    ) -> MultiModuleWorkflowRun:
        """Resumes after approval at the accounting, taxation or final sign-off gate.

        The run is looked up within the principal's firm. An error while approving (for example a
        missing permission) leaves the run at its gate so the approval can be retried.
        """
        run = await session.get(MultiModuleWorkflowRun, workflow_id)
        if run is None or run.firm_id != principal.firm_id:
            raise NotFoundError("MultiModuleWorkflowRun not found")
        if not run.status.startswith("paused_"):
            raise ConflictError(f"Workflow cannot be resumed from status '{run.status}'")

        state: CompleteCAWorkflowState = dict(run.state_data)  # type: ignore[assignment]
        if run.status == "paused_final_signoff":
            state["ca_final_signoff"] = True
        return await self._execute(
            session, workflow_id, state,
            WorkflowRuntime(session=session, principal=principal, notes=notes),
            fail_run_on_error=False,
        )  # fmt: skip

    @staticmethod
    async def _find_or_create_engagement(
        session: AsyncSession,
        firm_id: uuid.UUID,
        client_id: uuid.UUID,
        period_id: uuid.UUID,
        principal: Principal,
        tax_year: int,
    ) -> TaxEngagement:
        result = await session.scalars(
            select(TaxEngagement).where(
                TaxEngagement.firm_id == firm_id,
                TaxEngagement.client_id == client_id,
                TaxEngagement.period_id == period_id,
            )
        )
        engagement = result.first()
        if engagement:
            return engagement
        period = await session.get(AccountingPeriod, period_id)
        engagement = TaxEngagement(
            firm_id=firm_id,
            client_id=client_id,
            period_id=period_id,
            tax_year=tax_year,
            tax_period_label=period.label if period else f"TY{tax_year}",
            tax_type="composite",
            status="draft",
            assigned_to=principal.user_id,
        )
        session.add(engagement)
        await session.commit()
        await session.refresh(engagement)
        return engagement

    async def _execute(
        self,
        session: AsyncSession,
        run_id: uuid.UUID,
        state: CompleteCAWorkflowState,
        runtime: WorkflowRuntime,
        *,
        fail_run_on_error: bool,
    ) -> MultiModuleWorkflowRun:
        async def persist(current: dict[str, Any]) -> None:
            await save_run(session, MultiModuleWorkflowRun, run_id, current, **_STEP)

        try:
            final = await run_graph(
                get_complete_graph(), state, runtime=runtime, thread_id=str(run_id), persist=persist
            )
        except Exception as exc:
            if not fail_run_on_error:
                await session.rollback()
                raise
            logger.exception("complete CA workflow error", extra={"run_id": str(run_id)})
            run = await mark_failed(session, MultiModuleWorkflowRun, run_id, exc, **_STEP)
            await self._announce(run)
            return run

        run = await session.get(MultiModuleWorkflowRun, run_id, populate_existing=True)
        assert run is not None
        if reportable(final):
            await self._announce(run)
        return run

    @staticmethod
    async def _announce(run: MultiModuleWorkflowRun) -> None:
        await emit_status(
            run,
            {
                "workflow_type": "complete_ca",
                "status": run.status,
                "current_module": run.current_module,
            },
        )
