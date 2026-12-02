"""Accounting workflow runner.

Owns the durable run (``WorkflowRun``): creating it, driving the accounting graph
(``app.workflows.accounting.graph``) and writing the state back after every node, so the row is
always a faithful checkpoint. The graph decides what happens next; this class decides nothing
about the workflow itself.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError
from app.models.workflows import WorkflowRun
from app.workflows.accounting.graph import get_accounting_graph
from app.workflows.engine import (
    WorkflowRuntime,
    emit_status,
    mark_failed,
    reportable,
    run_graph,
    save_run,
)
from app.workflows.states.accounting_state import AccountingModuleState

logger = logging.getLogger("app.workflows.orchestrator")

_STEP = {"step_column": "current_step", "step_key": "step"}


class WorkflowOrchestrator:
    """Starts, resumes and records Accounting workflow runs."""

    async def initiate_workflow(
        self,
        session: AsyncSession,
        *,
        firm_id: uuid.UUID,
        client_id: uuid.UUID,
        period_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
    ) -> WorkflowRun:
        """Starts a new end-to-end workflow run and executes it up to a gate or completion."""
        run = WorkflowRun(
            firm_id=firm_id,
            client_id=client_id,
            period_id=period_id,
            status="running",
            current_step="data_quality_gate",
            initiated_by=user_id,
            state_data={},
        )
        session.add(run)
        await session.commit()
        await session.refresh(run)

        state: AccountingModuleState = {
            "workflow_id": str(run.id),
            "firm_id": str(firm_id),
            "client_id": str(client_id),
            "period_id": str(period_id),
            "initiated_by": str(user_id) if user_id else None,
            "step": "data_quality_gate",
            "status": "running",
            "gate_checkpoint": None,
            "error": None,
            "data_quality_passed": False,
            "review_completed": False,
            "adjustments_count": 0,
            "ca_approval_granted": False,
            "reporting_completed": False,
            "validation_passed": False,
        }
        return await self._execute(session, run.id, state)

    async def resume_after_ca_approval(
        self,
        session: AsyncSession,
        workflow_id: uuid.UUID,
        *,
        firm_id: uuid.UUID | None = None,
        client_id: uuid.UUID | None = None,
    ) -> WorkflowRun:
        """Resumes a paused run after the staff/CA decision. ``firm_id`` scopes the lookup."""
        run = await session.get(WorkflowRun, workflow_id)
        if run is None or (firm_id is not None and run.firm_id != firm_id):
            raise NotFoundError("Workflow run not found")
        if client_id is not None and run.client_id != client_id:
            raise NotFoundError("Workflow run not found")
        if run.status != "paused_approval":
            raise ConflictError(f"Workflow cannot be resumed from status '{run.status}'")

        state: AccountingModuleState = dict(run.state_data)  # type: ignore[assignment]
        state["status"] = "running"
        if run.current_step == "ca_approval":
            state["ca_approval_granted"] = True
        # At the data quality gate the graph re-checks it: resuming never skips an open error.
        return await self._execute(session, workflow_id, state)

    async def _execute(
        self, session: AsyncSession, run_id: uuid.UUID, state: AccountingModuleState
    ) -> WorkflowRun:
        async def persist(current: dict[str, Any]) -> None:
            await save_run(session, WorkflowRun, run_id, current, **_STEP)

        try:
            final = await run_graph(
                get_accounting_graph(),
                state,
                runtime=WorkflowRuntime(session=session),
                thread_id=str(run_id),
                persist=persist,
            )
        except Exception as exc:
            logger.exception("accounting workflow error", extra={"run_id": str(run_id)})
            run = await mark_failed(session, WorkflowRun, run_id, exc, **_STEP)
            await self._announce(run)
            return run

        run = await session.get(WorkflowRun, run_id, populate_existing=True)
        assert run is not None
        if reportable(final):
            await self._announce(run)
        return run

    @staticmethod
    async def _announce(run: WorkflowRun) -> None:
        await emit_status(
            run,
            {"status": run.status, "step": run.current_step, "error_message": run.error_message or ""},
        )
