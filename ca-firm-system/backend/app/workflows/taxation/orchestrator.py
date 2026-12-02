"""Taxation workflow runner.

Owns the durable run (``TaxWorkflowRun``): creating it, driving the taxation graph
(``app.workflows.taxation.graph``) and writing the state back after every node. The graph decides
what happens next.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Principal
from app.core.errors import ConflictError, NotFoundError
from app.models.taxation import TaxEngagement, TaxWorkflowRun
from app.workflows.engine import (
    WorkflowRuntime,
    emit_status,
    mark_failed,
    reportable,
    run_graph,
    save_run,
)
from app.workflows.states.taxation_state import TaxationModuleState
from app.workflows.taxation.graph import get_taxation_graph

logger = logging.getLogger("app.workflows.taxation")

_STEP = {"step_column": "current_step", "step_key": "step"}


class TaxWorkflowOrchestrator:
    """Starts, resumes and records Taxation workflow runs."""

    async def initiate_workflow(
        self,
        session: AsyncSession,
        *,
        firm_id: uuid.UUID,
        client_id: uuid.UUID,
        period_id: uuid.UUID,
        engagement_id: uuid.UUID,
        principal: Principal,
        source_origin: str = "approved_accounting",
        accounting_version: int | None = None,
    ) -> TaxWorkflowRun:
        """Starts a new taxation run and executes it up to the CA approval gate."""
        engagement = await session.get(TaxEngagement, engagement_id)
        if (
            not engagement
            or engagement.firm_id != firm_id
            or engagement.client_id != client_id
        ):
            raise NotFoundError(f"TaxEngagement {engagement_id} not found.")

        run = TaxWorkflowRun(
            firm_id=firm_id,
            client_id=client_id,
            period_id=period_id,
            engagement_id=engagement_id,
            status="running",
            current_step="intake_profile",
            initiated_by=principal.user_id,
            state_data={},
        )
        session.add(run)
        await session.commit()
        await session.refresh(run)

        state: TaxationModuleState = {
            "workflow_id": str(run.id),
            "firm_id": str(firm_id),
            "client_id": str(client_id),
            "period_id": str(period_id),
            "engagement_id": str(engagement_id),
            "tax_year": engagement.tax_year,
            "step": "intake_profile",
            "status": "running",
            "gate_checkpoint": None,
            "taxpayer_profile": {},
            "obligations": [],
            "missing_information": [],
            "source_data_origin": source_origin,  # type: ignore[typeddict-item]
            "accounting_output_version": accounting_version,
            "tax_mapping": {},
            "reconciliations": {},
            "reconciliation_exceptions": [],
            "tax_rule_version": "",
            "tax_computation": {},
            "calculation_trace": [],
            "return_schedules": {},
            "validation_results": {},
            "risk_findings": [],
            "filing_pack": {},
            "ca_approval_granted": False,
            "published_output_id": None,
            "is_outdated": False,
            "stale_reason": None,
            "error": None,
        }
        return await self._execute(
            session, run.id, state, WorkflowRuntime(session=session, principal=principal),
            fail_run_on_error=True,
        )  # fmt: skip

    async def resume_after_ca_approval(
        self,
        session: AsyncSession,
        workflow_id: uuid.UUID,
        principal: Principal,
        notes: str | None = None,
    ) -> TaxWorkflowRun:
        """CA sign-off on a paused run. The lookup is scoped to the principal's firm."""
        run = await session.get(TaxWorkflowRun, workflow_id)
        if run is None or run.firm_id != principal.firm_id:
            raise NotFoundError("TaxWorkflowRun not found")
        if run.status != "paused_approval":
            raise ConflictError(f"TaxWorkflowRun cannot be resumed from status '{run.status}'")

        state: TaxationModuleState = dict(run.state_data)  # type: ignore[assignment]
        state["ca_approval_granted"] = True
        # A failed sign-off (e.g. missing permission) leaves the run paused so it can be retried.
        return await self._execute(
            session, workflow_id, state,
            WorkflowRuntime(session=session, principal=principal, notes=notes),
            fail_run_on_error=False,
        )  # fmt: skip

    async def _execute(
        self,
        session: AsyncSession,
        run_id: uuid.UUID,
        state: TaxationModuleState,
        runtime: WorkflowRuntime,
        *,
        fail_run_on_error: bool,
    ) -> TaxWorkflowRun:
        async def persist(current: dict[str, Any]) -> None:
            await save_run(session, TaxWorkflowRun, run_id, current, **_STEP)

        try:
            final = await run_graph(
                get_taxation_graph(), state, runtime=runtime, thread_id=str(run_id), persist=persist
            )
        except Exception as exc:
            if not fail_run_on_error:
                await session.rollback()
                raise
            logger.exception("taxation workflow error", extra={"run_id": str(run_id)})
            run = await mark_failed(session, TaxWorkflowRun, run_id, exc, **_STEP)
            await self._announce(run)
            return run

        run = await session.get(TaxWorkflowRun, run_id, populate_existing=True)
        assert run is not None
        if reportable(final):
            await self._announce(run)
        return run

    @staticmethod
    async def _announce(run: TaxWorkflowRun) -> None:
        await emit_status(
            run,
            {
                "workflow_type": "taxation",
                "engagement_id": str(run.engagement_id),
                "status": run.status,
                "step": run.current_step,
                "error_message": run.error_message or "",
            },
        )
