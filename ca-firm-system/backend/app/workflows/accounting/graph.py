"""LangGraph workflow for the Accounting module.

    START ─(entry)─▶ quality_gate ─┬─ failed / blocked ─▶ END
                                   └─ passed ─▶ intake_preparation   (Agent 1)
                                                 ▼
                                             accounting_review       (Agent 2)
                                                 ▼
                                             period_adjustments      (Agent 3)
                                    ┌── adjustments proposed ──┴── none ──┐
                                    ▼                                      │
                              ca_approval_gate ─┬─ not yet approved ─▶ END │ (paused)
                                                └─ approved ─────────┐     │
                                                                     ▼     ▼
                                                              financial_reporting (Agent 4)
                                                                     ▼
                                                               publish_output ─▶ END

The conditional edges make the routing decisions (fail, pause for staff, pause for the CA, skip the
CA gate when nothing needs approving). Every agent keeps its own work; the deterministic accounting
calculations live in the agents/services they call, never in the graph. Nodes return partial state
updates; ``step`` always names the step that runs next, so a persisted state is a resumable
checkpoint.
"""

from __future__ import annotations

import logging
import uuid
from functools import cache
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.accounting_review_agent.agent import AccountingReviewAgent
from app.agents.adjustments_agent.agent import AdjustmentsAgent
from app.agents.intake_agent.agent import AccountingIntakePreparationAgent
from app.agents.reporting_agent.agent import ReportingAgent
from app.api.deps import Principal
from app.models import DataQualityFinding, ExtractedTable
from app.models.accounting_review import ReviewRun
from app.workflows.engine import runtime_of
from app.workflows.states.accounting_state import AccountingModuleState

logger = logging.getLogger("app.workflows.accounting")

NO_DOCUMENTS = "No extracted documents found for this period."
BLOCKED_BY_FINDINGS = "Data quality gate: open error findings require staff resolution."

# Persisted ``step`` -> node that must run next. This is how a stored run re-enters the graph.
ENTRY_NODES: dict[str, str] = {
    "data_quality_gate": "quality_gate",
    "accounting_review": "accounting_review",
    "period_adjustments": "period_adjustments",
    "ca_approval": "ca_approval_gate",
    "financial_reporting": "financial_reporting",
}


def _ids(state: AccountingModuleState) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    return (
        uuid.UUID(state["firm_id"]),
        uuid.UUID(state["client_id"]),
        uuid.UUID(state["period_id"]),
    )


# ----------------------------------------------------------------------------- data access


async def has_extracted_tables(
    session: AsyncSession, firm_id: uuid.UUID, client_id: uuid.UUID, period_id: uuid.UUID
) -> bool:
    count = await session.scalar(
        select(func.count())
        .select_from(ExtractedTable)
        .where(
            ExtractedTable.firm_id == firm_id,
            ExtractedTable.client_id == client_id,
            ExtractedTable.period_id == period_id,
        )
    )
    return bool(count)


async def has_open_error_findings(
    session: AsyncSession, firm_id: uuid.UUID, client_id: uuid.UUID, period_id: uuid.UUID
) -> bool:
    count = await session.scalar(
        select(func.count())
        .select_from(DataQualityFinding)
        .where(
            DataQualityFinding.firm_id == firm_id,
            DataQualityFinding.client_id == client_id,
            DataQualityFinding.period_id == period_id,
            DataQualityFinding.severity == "error",
            DataQualityFinding.status == "open",
        )
    )
    return bool(count)


# ----------------------------------------------------------------------------- nodes


async def quality_gate(state: AccountingModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Deterministic gate: documents must exist and carry no open error findings."""
    session = runtime_of(config).session
    firm_id, client_id, period_id = _ids(state)
    logger.info("accounting: quality gate", extra={"run_id": state["workflow_id"]})

    if not await has_extracted_tables(session, firm_id, client_id, period_id):
        return {"status": "failed", "error": NO_DOCUMENTS}
    if await has_open_error_findings(session, firm_id, client_id, period_id):
        return {
            "status": "paused_approval",
            "step": "data_quality_gate",
            "gate_checkpoint": f"quality_gate_{state['workflow_id']}",
            "error": BLOCKED_BY_FINDINGS,
        }
    return {
        "status": "running",
        "step": "data_quality_gate",
        "gate_checkpoint": None,
        "error": None,
        "data_quality_passed": True,
    }


async def intake_preparation(state: AccountingModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Agent 1: normalise, categorise and map the extracted records."""
    firm_id, client_id, period_id = _ids(state)
    result = await AccountingIntakePreparationAgent().execute_intake_preparation(
        runtime_of(config).session, firm_id=firm_id, client_id=client_id, period_id=period_id
    )
    return {
        "intake_record_id": result.get("intake_record_id"),
        "transactions_count": result.get("transactions_count", 0),
        "intake_preparation_completed": True,
        "intake_summary": {
            "transactions_count": result.get("transactions_count", 0),
            "ready_for_approval_count": result.get("ready_for_approval_count", 0),
            "needs_review_count": result.get("needs_review_count", 0),
            "duplicates_count": result.get("duplicates_count", 0),
        },
        "step": "accounting_review",
    }


async def accounting_review(state: AccountingModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Agent 2: accounting review and reconciliation."""
    session = runtime_of(config).session
    firm_id, client_id, period_id = _ids(state)
    review_run = ReviewRun(
        firm_id=firm_id, client_id=client_id, period_id=period_id, status="running", trigger="auto"
    )
    session.add(review_run)
    await session.commit()
    await session.refresh(review_run)
    await AccountingReviewAgent().run_review(
        session,
        review_run_id=review_run.id,
        client_id=client_id,
        period_id=period_id,
        firm_id=firm_id,
    )
    return {"review_completed": True, "review_run_id": str(review_run.id), "step": "period_adjustments"}


async def period_adjustments(state: AccountingModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Agent 3: propose period-end adjustments. They need CA approval; none means nothing to approve."""
    firm_id, client_id, period_id = _ids(state)
    adjustments = await AdjustmentsAgent().generate_adjustments_for_period(
        runtime_of(config).session, client_id=client_id, period_id=period_id, firm_id=firm_id
    )
    if adjustments:
        return {"adjustments_count": len(adjustments), "step": "ca_approval"}
    return {"adjustments_count": 0, "ca_approval_granted": True, "step": "financial_reporting"}


async def ca_approval_gate(state: AccountingModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Human-in-the-loop gate. Pauses until the CA has approved (``ca_approval_granted``)."""
    if state.get("ca_approval_granted"):
        return {"status": "running", "step": "financial_reporting", "gate_checkpoint": None, "error": None}
    return {
        "status": "paused_approval",
        "step": "ca_approval",
        "gate_checkpoint": f"ca_approval_{state['workflow_id']}",
    }


async def financial_reporting(state: AccountingModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Agent 4: financial statements, validation and the reporting pack."""
    firm_id, client_id, period_id = _ids(state)
    result = await ReportingAgent().generate_reporting_pack(
        runtime_of(config).session, client_id=client_id, period_id=period_id, firm_id=firm_id
    )
    return {"reporting_completed": True, "validation_passed": result["validation"]["is_valid"]}


async def publish_output(state: AccountingModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Best-effort publication to the central shared data layer, then the run is complete.

    A failure to publish never fails the accounting run (it is logged), exactly as before.
    """
    from app.services.shared_data import publish_approved_accounting_output

    runtime = runtime_of(config)
    firm_id, client_id, period_id = _ids(state)
    update: dict[str, Any] = {"status": "completed", "step": "completed", "gate_checkpoint": None}
    try:
        initiator = state.get("initiated_by")
        system_principal = Principal(
            user_id=uuid.UUID(initiator) if initiator else uuid.uuid4(),
            firm_id=firm_id,
            email="system@orchestrator.internal",
            full_name="Workflow System",
            role_key="ca_reviewer",
            permissions=frozenset({"shared:publish", "client:read"}),
            session_id=uuid.uuid4(),
        )
        output = await publish_approved_accounting_output(
            runtime.session,
            system_principal,
            client_id=client_id,
            period_id=period_id,
            notes="Auto-published from completed Accounting Workflow",
        )
        update["published_output_id"] = str(output.id)
    except Exception as exc:  # best effort by design
        await runtime.session.rollback()
        logger.warning("Could not auto-publish accounting output to shared data layer: %s", exc)
    return update


# ----------------------------------------------------------------------------- routing


def route_entry(state: AccountingModuleState) -> str:
    """START: a new run begins at the gate; a stored run resumes at its persisted step."""
    return ENTRY_NODES.get(state.get("step", "data_quality_gate"), "quality_gate")


def route_after_quality_gate(
    state: AccountingModuleState,
) -> Literal["intake_preparation", "__end__"]:
    if state.get("status") in ("failed", "paused_approval"):
        return END
    return "intake_preparation"


def route_after_adjustments(
    state: AccountingModuleState,
) -> Literal["ca_approval_gate", "financial_reporting"]:
    return "ca_approval_gate" if state.get("adjustments_count", 0) > 0 else "financial_reporting"


def route_after_ca_gate(state: AccountingModuleState) -> Literal["financial_reporting", "__end__"]:
    return END if state.get("status") == "paused_approval" else "financial_reporting"


# ----------------------------------------------------------------------------- graph


def build_accounting_graph() -> Any:
    builder = StateGraph(AccountingModuleState)
    builder.add_node("quality_gate", quality_gate)
    builder.add_node("intake_preparation", intake_preparation)
    builder.add_node("accounting_review", accounting_review)
    builder.add_node("period_adjustments", period_adjustments)
    builder.add_node("ca_approval_gate", ca_approval_gate)
    builder.add_node("financial_reporting", financial_reporting)
    builder.add_node("publish_output", publish_output)

    builder.add_conditional_edges(START, route_entry, list(dict.fromkeys(ENTRY_NODES.values())))
    builder.add_conditional_edges(
        "quality_gate", route_after_quality_gate, ["intake_preparation", END]
    )
    builder.add_edge("intake_preparation", "accounting_review")
    builder.add_edge("accounting_review", "period_adjustments")
    builder.add_conditional_edges(
        "period_adjustments", route_after_adjustments, ["ca_approval_gate", "financial_reporting"]
    )
    builder.add_conditional_edges(
        "ca_approval_gate", route_after_ca_gate, ["financial_reporting", END]
    )
    builder.add_edge("financial_reporting", "publish_output")
    builder.add_edge("publish_output", END)
    return builder.compile()


@cache
def get_accounting_graph() -> Any:
    """The compiled graph is stateless (state and session arrive per run), so one is shared."""
    return build_accounting_graph()
