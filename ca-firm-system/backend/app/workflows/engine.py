"""Shared runtime for the module workflow graphs.

The graphs themselves (``accounting/graph.py``, ``taxation/graph.py``,
``coordination/graph.py``) own *what happens next*: nodes, edges, conditional routing, the human
approval gates. This module owns only the mechanics every run needs:

* ``run_graph``       streams a compiled graph and calls ``persist`` after every node that changed
                      the state, so the durable row (``workflow_runs`` & co.) is always a faithful
                      checkpoint of the run. A crashed or restarted process resumes from the row.
* ``WorkflowRuntime`` the non-serialisable things nodes need (DB session, acting principal, the
                      reviewer's notes). They travel in LangGraph's ``configurable`` mapping, never
                      in the state, so the state stays plain JSON.

A pause is not a special mechanism: a gate node reports ``paused_*`` and the conditional edge after
it routes to ``END``. A resume re-enters the graph at the node matching the persisted step.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Principal
from app.core.errors import NotFoundError
from app.integrations.kafka import WORKFLOW_STATUS, get_event_publisher
from app.integrations.kafka.publisher import EventEnvelope

logger = logging.getLogger("app.workflows.engine")

State = dict[str, Any]
Persist = Callable[[State], Awaitable[None]]


@dataclass(frozen=True)
class WorkflowRuntime:
    """Per-invocation context handed to every node through ``config["configurable"]``."""

    session: AsyncSession
    principal: Principal | None = None
    notes: str | None = None


def runtime_of(config: RunnableConfig) -> WorkflowRuntime:
    """Returns the ``WorkflowRuntime`` a node was invoked with."""
    return config["configurable"]["runtime"]  # type: ignore[no-any-return]


def graph_config(runtime: WorkflowRuntime, *, thread_id: str) -> RunnableConfig:
    return {"configurable": {"runtime": runtime, "thread_id": thread_id}}


async def run_graph(
    graph: Any,
    state: Mapping[str, Any],
    *,
    runtime: WorkflowRuntime,
    thread_id: str,
    persist: Persist,
) -> State:
    """Runs ``graph`` from ``state`` until it reaches ``END`` and returns the final state.

    ``persist`` is awaited with the full, merged state after every node whose update is not empty.
    An exception raised by a node propagates unchanged: the caller owns the failure policy, and
    everything persisted before the failing node is already durable.
    """
    current: State = dict(state)
    config = graph_config(runtime, thread_id=thread_id)
    async for update in graph.astream(current, config, stream_mode="updates"):
        changed = False
        for delta in update.values():
            if delta:
                current.update(delta)
                changed = True
        if changed:
            await persist(current)
    return current


def paused(state: Mapping[str, Any]) -> bool:
    return str(state.get("status", "")).startswith("paused")


async def save_run(
    session: AsyncSession,
    model: type[Any],
    run_id: uuid.UUID,
    state: Mapping[str, Any],
    *,
    step_column: str,
    step_key: str,
) -> Any:
    """Writes the graph state to the durable run row and commits.

    ``state_data`` is replaced with a new dict (never mutated in place) so the JSONB change is
    always detected; the row's own columns mirror the state for querying. The row is re-read
    first, so this is also safe right after a rollback.
    """
    run = await session.get(model, run_id, populate_existing=True)
    if run is None:
        raise NotFoundError("Workflow run not found")
    run.state_data = dict(state)
    run.status = state.get("status", run.status)
    setattr(run, step_column, state.get(step_key, getattr(run, step_column)))
    run.checkpoint_id = state.get("gate_checkpoint")
    run.error_message = state.get("error")
    await session.commit()
    return run


async def mark_failed(
    session: AsyncSession,
    model: type[Any],
    run_id: uuid.UUID,
    exc: BaseException,
    *,
    step_column: str,
    step_key: str,
) -> Any:
    """Rolls back the broken transaction and records the failure on top of the persisted state."""
    await session.rollback()
    stored = await session.get(model, run_id, populate_existing=True)
    if stored is None:
        raise NotFoundError("Workflow run not found")
    return await save_run(
        session,
        model,
        run_id,
        {**stored.state_data, "status": "failed", "error": str(exc)},
        step_column=step_column,
        step_key=step_key,
    )


async def emit_status(run: Any, payload: Mapping[str, Any]) -> None:
    """Publishes the ``workflow.status`` event. Best effort: a broker outage never fails a run."""
    try:
        envelope = EventEnvelope(
            event_type="workflow.status",
            schema_version=1,
            tenant_id=run.firm_id,
            client_id=run.client_id,
            accounting_period_id=run.period_id,
            correlation_id=str(run.id),
            payload={"workflow_id": str(run.id), **payload},
        )
        await get_event_publisher().publish(WORKFLOW_STATUS, str(run.id), envelope)
    except Exception:
        logger.warning("failed to publish workflow-status kafka event")


def reportable(state: Mapping[str, Any]) -> bool:
    """True when the run just reached a state worth announcing: a pause, completion or failure."""
    return paused(state) or state.get("status") in ("completed", "failed")
