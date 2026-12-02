"""LangGraph workflow for the Taxation module (Pakistan tax pipeline).

    START ─(entry)─▶ tax_intake ─▶ tax_data ─▶ tax_computation ─▶ tax_review ─▶ ca_signoff_gate
                      (Agent 1)    (Agent 2)      (Agent 3)        (Agent 4)           │
                                                                     ┌─ not approved ──┴─ approved ─┐
                                                                     ▼ (paused)                     ▼
                                                                    END                        ca_signoff ─▶ END

Only what the module already did is expressed here: four agents in order, a CA approval gate, and
the sign-off that publishes to the shared data layer. No new tax behaviour: tax rules and
calculations stay in the agents / ``app.taxation`` services. Missing-information handling,
sales-tax and return-schedule workflows are NOT part of the graph because they are not
implemented yet (see docs/architecture.md, "Taxation: incomplete").
"""

from __future__ import annotations

import logging
import uuid
from functools import cache
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from sqlalchemy import desc, select

from app.agents.tax_computation_agent.agent import TaxComputationAgent
from app.agents.tax_data_agent.agent import TaxDataAgent
from app.agents.tax_intake_agent.agent import TaxIntakeAgent
from app.agents.tax_review_agent.agent import TaxReviewAgent
from app.core.errors import NotFoundError
from app.models.taxation import TaxReturnDraft
from app.workflows.engine import runtime_of
from app.workflows.states.taxation_state import TaxationModuleState

logger = logging.getLogger("app.workflows.taxation")

# Persisted ``step`` -> node that must run next.
ENTRY_NODES: dict[str, str] = {
    "intake_profile": "tax_intake",
    "data_reconciliation": "tax_data",
    "computation_compliance": "tax_computation",
    "review_filing_pack": "tax_review",
    "paused_approval": "ca_signoff_gate",
}


def _engagement(state: TaxationModuleState) -> uuid.UUID:
    return uuid.UUID(state["engagement_id"])


async def tax_intake(state: TaxationModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Agent 1: taxpayer profile, obligations, missing information."""
    result = await TaxIntakeAgent().execute_intake(
        runtime_of(config).session, engagement_id=_engagement(state)
    )
    return {
        "taxpayer_profile": result["taxpayer_profile"],
        "obligations": result["obligations"],
        "missing_information": result["missing_information"],
        "step": "data_reconciliation",
    }


async def tax_data(state: TaxationModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Agent 2: tax data mapping and reconciliation (approved accounting or client records)."""
    runtime = runtime_of(config)
    result = await TaxDataAgent().execute_data_and_reconciliation(
        runtime.session,
        engagement_id=_engagement(state),
        principal=runtime.principal,
        source_origin_preference=state.get("source_data_origin", "approved_accounting"),
        version=state.get("accounting_output_version"),
    )
    return {
        "source_data_origin": result["source_origin"],
        "accounting_output_version": result["accounting_version"],
        "tax_mapping": result["mapping"],
        "reconciliations": result["reconciliations"],
        "reconciliation_exceptions": result["exceptions"],
        "step": "computation_compliance",
    }


async def tax_computation(state: TaxationModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Agent 3: deterministic tax computation (rules engine)."""
    result = await TaxComputationAgent().execute_computation(
        runtime_of(config).session, engagement_id=_engagement(state)
    )
    return {
        "tax_rule_version": result["rule_set_version"],
        "tax_computation": result["income_tax"],
        "calculation_trace": result["income_tax"].get("calculation_trace", []),
        "step": "review_filing_pack",
    }


async def tax_review(state: TaxationModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Agent 4: cross-checks and the IRIS return draft."""
    result = await TaxReviewAgent().generate_review_and_draft(
        runtime_of(config).session, engagement_id=_engagement(state)
    )
    return {
        "validation_results": result["review_report"],
        "risk_findings": result["review_report"].get("findings", []),
        "filing_pack": result["iris_mapping"],
        "step": "paused_approval",
    }


async def ca_signoff_gate(state: TaxationModuleState, config: RunnableConfig) -> dict[str, Any]:
    """Human-in-the-loop gate: the filing pack waits here for the CA's sign-off."""
    if state.get("ca_approval_granted"):
        return {}  # approved: nothing to record until the sign-off itself succeeds
    return {
        "status": "paused_approval",
        "step": "paused_approval",
        "gate_checkpoint": f"tax_ca_approval_{state['workflow_id']}",
    }


async def ca_signoff(state: TaxationModuleState, config: RunnableConfig) -> dict[str, Any]:
    """CA sign-off on the latest draft; publishes the approved tax output (done by Agent 4)."""
    runtime = runtime_of(config)
    draft = await latest_draft(runtime.session, _engagement(state))
    if draft is None:
        raise NotFoundError("Draft return not found to sign off.")
    signed = await TaxReviewAgent().sign_off_tax_pack(
        runtime.session,
        runtime.principal,
        draft_id=draft.id,
        notes=runtime.notes or "Approved and finalized in Tax Workflow",
    )
    return {
        "status": "completed",
        "step": "completed",
        "gate_checkpoint": None,
        "error": None,
        "ca_approval_granted": True,
        "published_output_id": str(signed.id),
    }


async def latest_draft(session: Any, engagement_id: uuid.UUID) -> TaxReturnDraft | None:
    result = await session.scalars(
        select(TaxReturnDraft)
        .where(TaxReturnDraft.engagement_id == engagement_id)
        .order_by(desc(TaxReturnDraft.version))
    )
    return result.first()


def route_entry(state: TaxationModuleState) -> str:
    """START: a new run begins at Agent 1; a stored run resumes at its persisted step."""
    return ENTRY_NODES.get(state.get("step", "intake_profile"), "tax_intake")


def route_after_gate(state: TaxationModuleState) -> Literal["ca_signoff", "__end__"]:
    return "ca_signoff" if state.get("ca_approval_granted") else END


def build_taxation_graph() -> Any:
    builder = StateGraph(TaxationModuleState)
    builder.add_node("tax_intake", tax_intake)
    builder.add_node("tax_data", tax_data)
    builder.add_node("tax_computation", tax_computation)
    builder.add_node("tax_review", tax_review)
    builder.add_node("ca_signoff_gate", ca_signoff_gate)
    builder.add_node("ca_signoff", ca_signoff)

    builder.add_conditional_edges(START, route_entry, list(ENTRY_NODES.values()))
    builder.add_edge("tax_intake", "tax_data")
    builder.add_edge("tax_data", "tax_computation")
    builder.add_edge("tax_computation", "tax_review")
    builder.add_edge("tax_review", "ca_signoff_gate")
    builder.add_conditional_edges("ca_signoff_gate", route_after_gate, ["ca_signoff", END])
    builder.add_edge("ca_signoff", END)
    return builder.compile()


@cache
def get_taxation_graph() -> Any:
    return build_taxation_graph()
