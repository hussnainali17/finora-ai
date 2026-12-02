"""LangGraph workflow for the Complete CA workflow (Accounting -> Taxation, with CA gates).

    START ─(entry)─┬─▶ run_accounting ─┐
                   └─▶ resume_accounting ─┤
                                          ├─ failed ───────────────▶ END
                                          ├─ paused ─▶ accounting_gate ─▶ END
                                          └─ completed ─▶ publish_accounting
                                                              ▼
                   ┌─▶ run_taxation ◀─────────────────────────┘
        (entry) ───┼─▶ resume_taxation ─┬─ failed ─────────────────▶ END
                   │                    ├─ paused ─▶ taxation_gate ─▶ END
                   │                    └─ completed ─▶ cross_validation ─▶ final_signoff_gate
                   └─▶ final_signoff_gate ◀───────────────────────────────┘     │
                                                       not signed off ─▶ END (paused)
                                                       signed off ─────▶ END (completed)

Each module keeps its own graph and its own durable run (``WorkflowRun`` / ``TaxWorkflowRun``).
The module nodes below start or resume those runs through their runners and route on the
outcome. An Audit module would be one more module slot here (its own runner + two nodes + routing
edges) without touching the Accounting or Taxation graphs; it does not exist yet and nothing for it
is created.
"""

from __future__ import annotations

import logging
import uuid
from functools import cache
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.api.deps import Principal
from app.models.identity import AccountingPeriod, Client
from app.services.shared_data import (
    get_latest_approved_accounting_output,
    publish_approved_accounting_output,
)
from app.workflows.coordination.cross_module import consolidate, tie_out
from app.workflows.engine import runtime_of
from app.workflows.orchestrator import WorkflowOrchestrator
from app.workflows.states.orchestrator_state import CompleteCAWorkflowState
from app.workflows.taxation.graph import latest_draft
from app.workflows.taxation.orchestrator import TaxWorkflowOrchestrator

logger = logging.getLogger("app.workflows.complete_ca")

State = CompleteCAWorkflowState

# Persisted ``status`` of a paused run -> node that continues it. Anything else starts at the top.
ENTRY_NODES: dict[str, str] = {
    "paused_accounting_approval": "resume_accounting",
    "paused_taxation_approval": "resume_taxation",
    "paused_final_signoff": "final_signoff_gate",
}
START_NODE = "run_accounting"


def _principal(config: RunnableConfig) -> Principal:
    principal = runtime_of(config).principal
    assert principal is not None, "the complete workflow always runs on behalf of a principal"
    return principal


def _outcome(prefix: str, run: Any) -> dict[str, Any]:
    """State update shared by every module node: the sub-run's status, or the failure."""
    update: dict[str, Any] = {f"{prefix}_run_status": run.status}
    if run.status == "failed":
        update.update({"status": "failed", "error": run.error_message or f"{prefix} workflow failed"})
    return update


# ----------------------------------------------------------------------------- accounting


async def run_accounting(state: State, config: RunnableConfig) -> dict[str, Any]:
    principal = _principal(config)
    run = await WorkflowOrchestrator().initiate_workflow(
        runtime_of(config).session,
        firm_id=uuid.UUID(state["firm_id"]),
        client_id=uuid.UUID(state["client_id"]),
        period_id=uuid.UUID(state["period_id"]),
        user_id=principal.user_id,
    )
    return {"accounting_workflow_id": str(run.id), "current_module": "accounting", **_outcome("accounting", run)}


async def resume_accounting(state: State, config: RunnableConfig) -> dict[str, Any]:
    principal = _principal(config)
    run = await WorkflowOrchestrator().resume_after_ca_approval(
        runtime_of(config).session,
        uuid.UUID(state["accounting_workflow_id"]),  # type: ignore[arg-type]
        firm_id=principal.firm_id,
    )
    return {"status": "running", "current_module": "accounting", **_outcome("accounting", run)}


async def accounting_gate(state: State, config: RunnableConfig) -> dict[str, Any]:
    return {
        "status": "paused_accounting_approval",
        "current_module": "accounting_gate",
        "gate_checkpoint": f"complete_acct_gate_{state['workflow_id']}",
    }


async def publish_accounting(state: State, config: RunnableConfig) -> dict[str, Any]:
    """Verifies (or creates) the approved accounting output in the central shared data layer."""
    runtime, principal = runtime_of(config), _principal(config)
    client_id, period_id = uuid.UUID(state["client_id"]), uuid.UUID(state["period_id"])
    output = await get_latest_approved_accounting_output(
        runtime.session, principal, client_id=client_id, period_id=period_id
    )
    if not output:
        output = await publish_approved_accounting_output(
            runtime.session,
            principal,
            client_id=client_id,
            period_id=period_id,
            notes="Auto-published from Complete CA Workflow",
        )
    return {
        "status": "running",
        "current_module": "publish_accounting",
        "gate_checkpoint": None,
        "accounting_approved": True,
        "accounting_output_id": str(output.id),
        "accounting_output_version": output.version,
    }


# ----------------------------------------------------------------------------- taxation


async def run_taxation(state: State, config: RunnableConfig) -> dict[str, Any]:
    run = await TaxWorkflowOrchestrator().initiate_workflow(
        runtime_of(config).session,
        firm_id=uuid.UUID(state["firm_id"]),
        client_id=uuid.UUID(state["client_id"]),
        period_id=uuid.UUID(state["period_id"]),
        engagement_id=uuid.UUID(state["tax_engagement_id"]),  # type: ignore[arg-type]
        principal=_principal(config),
        source_origin="approved_accounting",
        accounting_version=state.get("accounting_output_version"),
    )
    return {"taxation_workflow_id": str(run.id), "current_module": "taxation", **_outcome("taxation", run)}


async def resume_taxation(state: State, config: RunnableConfig) -> dict[str, Any]:
    runtime = runtime_of(config)
    run = await TaxWorkflowOrchestrator().resume_after_ca_approval(
        runtime.session,
        uuid.UUID(state["taxation_workflow_id"]),  # type: ignore[arg-type]
        _principal(config),
        notes=runtime.notes,
    )
    return {"status": "running", "current_module": "taxation", **_outcome("taxation", run)}


async def taxation_gate(state: State, config: RunnableConfig) -> dict[str, Any]:
    return {
        "status": "paused_taxation_approval",
        "current_module": "taxation_gate",
        "gate_checkpoint": f"complete_tax_gate_{state['workflow_id']}",
    }


# ----------------------------------------------------------------------------- tie-out + sign-off


async def cross_validation(state: State, config: RunnableConfig) -> dict[str, Any]:
    """Loads both modules' approved outputs and ties them out with the pure functions."""
    runtime, principal = runtime_of(config), _principal(config)
    session = runtime.session
    client_id, period_id = uuid.UUID(state["client_id"]), uuid.UUID(state["period_id"])

    accounting = await get_latest_approved_accounting_output(
        session, principal, client_id=client_id, period_id=period_id
    )
    draft = await latest_draft(session, uuid.UUID(state["tax_engagement_id"]))  # type: ignore[arg-type]
    summary = accounting.summary if accounting else None
    fields = draft.return_fields if draft else None

    validation = tie_out(
        summary, fields, accounting_version=accounting.version if accounting else None
    )
    client = await session.get(Client, client_id)
    period = await session.get(AccountingPeriod, period_id)
    report = consolidate(
        client_name=client.name if client else "",
        period_label=period.label if period else "",
        accounting_summary=summary,
        return_fields=fields,
        tied=validation["statements_tied_to_tax"],
    )
    return {
        "status": "running",
        "current_module": "cross_validation",
        "gate_checkpoint": None,
        "cross_module_validation": validation,
        "consolidated_report": report,
        "taxation_approved": True,
    }


async def final_signoff_gate(state: State, config: RunnableConfig) -> dict[str, Any]:
    if state.get("ca_final_signoff"):
        return {"status": "completed", "current_module": "completed", "gate_checkpoint": None, "error": None}
    return {
        "status": "paused_final_signoff",
        "current_module": "final_ca_review",
        "gate_checkpoint": f"complete_final_signoff_{state['workflow_id']}",
    }


# ----------------------------------------------------------------------------- routing


def route_entry(state: State) -> str:
    return ENTRY_NODES.get(state.get("status", "running"), START_NODE)


def _route_module(state: State, prefix: str) -> Literal["failed", "paused", "completed"]:
    if state.get("status") == "failed":
        return "failed"
    return "paused" if state.get(f"{prefix}_run_status") == "paused_approval" else "completed"


def route_after_accounting(state: State) -> Literal["failed", "paused", "completed"]:
    return _route_module(state, "accounting")


def route_after_taxation(state: State) -> Literal["failed", "paused", "completed"]:
    return _route_module(state, "taxation")


def build_complete_graph() -> Any:
    builder = StateGraph(CompleteCAWorkflowState)
    for name, fn in (
        ("run_accounting", run_accounting),
        ("resume_accounting", resume_accounting),
        ("accounting_gate", accounting_gate),
        ("publish_accounting", publish_accounting),
        ("run_taxation", run_taxation),
        ("resume_taxation", resume_taxation),
        ("taxation_gate", taxation_gate),
        ("cross_validation", cross_validation),
        ("final_signoff_gate", final_signoff_gate),
    ):
        builder.add_node(name, fn)

    builder.add_conditional_edges(
        START, route_entry, [START_NODE, *ENTRY_NODES.values()]
    )
    for node in ("run_accounting", "resume_accounting"):
        builder.add_conditional_edges(
            node,
            route_after_accounting,
            {"failed": END, "paused": "accounting_gate", "completed": "publish_accounting"},
        )
    builder.add_edge("accounting_gate", END)
    builder.add_edge("publish_accounting", "run_taxation")
    for node in ("run_taxation", "resume_taxation"):
        builder.add_conditional_edges(
            node,
            route_after_taxation,
            {"failed": END, "paused": "taxation_gate", "completed": "cross_validation"},
        )
    builder.add_edge("taxation_gate", END)
    builder.add_edge("cross_validation", "final_signoff_gate")
    builder.add_edge("final_signoff_gate", END)
    return builder.compile()


@cache
def get_complete_graph() -> Any:
    return build_complete_graph()
