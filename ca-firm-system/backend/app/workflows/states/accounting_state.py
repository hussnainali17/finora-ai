"""State of the Accounting module graph (Agents 1-4).

This TypedDict is the LangGraph state *and* the JSON persisted in ``workflow_runs.state_data``.
``step`` always names the step that runs next, which is what makes a stored state resumable.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict


class AccountingModuleState(TypedDict, total=False):
    workflow_id: str
    firm_id: str
    client_id: str
    period_id: str
    initiated_by: str | None
    step: str
    status: Literal["running", "paused_approval", "completed", "failed"]
    gate_checkpoint: str | None
    error: str | None

    # Agent 1: intake & preparation
    data_quality_passed: bool
    intake_preparation_completed: bool
    intake_record_id: str | None
    transactions_count: int
    intake_summary: dict[str, Any]

    # Agent 2: review & reconciliation
    review_completed: bool
    review_run_id: str | None

    # Agent 3: period-end adjustments, and the CA approval they need
    adjustments_count: int
    ca_approval_granted: bool

    # Agent 4: reporting & validation, then publication to the shared data layer
    reporting_completed: bool
    validation_passed: bool
    published_output_id: str | None
