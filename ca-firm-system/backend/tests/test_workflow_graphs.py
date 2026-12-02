"""Taxation and complete-workflow orchestration (real database) and graph structure.

The agents are patched at their own methods (their internals are covered by their own tests); the
graphs, runners, persistence, gates and routing are the real thing.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import Principal
from app.core.errors import NotFoundError, PermissionDeniedError
from app.models.taxation import (
    MultiModuleWorkflowRun,
    TaxEngagement,
    TaxReturnDraft,
    TaxWorkflowRun,
)
from app.models.workflows import WorkflowRun
from app.workflows.accounting.graph import get_accounting_graph
from app.workflows.coordination.complete_workflow import CompleteCAWorkflowOrchestrator
from app.workflows.coordination.cross_module import consolidate, tie_out
from app.workflows.coordination.graph import get_complete_graph
from app.workflows.orchestrator import WorkflowOrchestrator
from app.workflows.taxation.graph import get_taxation_graph
from app.workflows.taxation.orchestrator import TaxWorkflowOrchestrator
from tests.conftest import World
from tests.test_documents import Setup

pytestmark = pytest.mark.asyncio

PERMS = frozenset(
    {"tax:read", "tax:manage", "tax:approve", "shared:read", "shared:publish",
     "workflow:execute", "workflow:read", "client:read"}
)  # fmt: skip

INTAKE = {"taxpayer_profile": {"ntn": "1234567-8"}, "obligations": ["Federal Income Tax"],
          "missing_information": []}  # fmt: skip
DATA = {"source_origin": "approved_accounting", "accounting_version": 1,
        "mapping": {"category_totals": {"turnover_sales": 10_000_000}},
        "reconciliations": {}, "exceptions": []}  # fmt: skip
COMPUTE = {"rule_set_version": "ITO2001_TY2025",
           "income_tax": {"taxable_income": 2_000_000, "net_tax_payable": 580_000,
                          "calculation_trace": []}}  # fmt: skip
REVIEW = {"draft_id": "d", "review_report": {"is_compliant": True, "findings": []},
          "iris_mapping": {"fields": {"7017": 580_000}}}  # fmt: skip


@pytest.fixture
async def s(api: Any, world: World) -> Setup:
    return await Setup(api, world).build()


def principal(s: Setup, perms: frozenset[str] = PERMS) -> Principal:
    return Principal(
        user_id=s.admin.id, firm_id=s.firm.id, email=s.admin.email, full_name="CA",
        role_key="ca_reviewer", permissions=perms, session_id=uuid.uuid4(),
    )  # fmt: skip


async def make_engagement(sf: async_sessionmaker[AsyncSession], s: Setup) -> uuid.UUID:
    async with sf() as db:
        eng = TaxEngagement(
            firm_id=s.firm.id, client_id=s.client.id, period_id=uuid.UUID(s.period_id),
            tax_year=2025, tax_period_label="TY2025", status="draft",
        )  # fmt: skip
        db.add(eng)
        await db.commit()
        return eng.id


async def make_draft(
    sf: async_sessionmaker[AsyncSession], s: Setup, engagement_id: uuid.UUID, fields: dict[str, Any]
) -> TaxReturnDraft:
    async with sf() as db:
        draft = TaxReturnDraft(
            firm_id=s.firm.id, client_id=s.client.id, engagement_id=engagement_id, version=1,
            return_fields=fields, review_report={}, risk_findings=[], status="draft",
            filing_evidence={},
        )  # fmt: skip
        db.add(draft)
        await db.commit()
        return draft


def tax_agents(**over: Any) -> list[Any]:
    base = {
        "TaxIntakeAgent.execute_intake": INTAKE,
        "TaxDataAgent.execute_data_and_reconciliation": DATA,
        "TaxComputationAgent.execute_computation": COMPUTE,
        "TaxReviewAgent.generate_review_and_draft": REVIEW,
    }
    paths = {
        "TaxIntakeAgent": "tax_intake_agent", "TaxDataAgent": "tax_data_agent",
        "TaxComputationAgent": "tax_computation_agent", "TaxReviewAgent": "tax_review_agent",
    }  # fmt: skip
    patches = []
    for name, value in {**base, **over}.items():
        cls = name.split(".")[0]
        patches.append(
            patch(f"app.agents.{paths[cls]}.agent.{name}", AsyncMock(return_value=value))
        )
    return patches


class patched:  # noqa: N801 - tiny context-manager helper
    def __init__(self, patches: list[Any]) -> None:
        self.patches = patches

    def __enter__(self) -> None:
        for p in self.patches:
            p.start()

    def __exit__(self, *exc: Any) -> None:
        for p in self.patches:
            p.stop()


# ------------------------------------------------------------------ taxation graph


async def test_tax_workflow_runs_four_agents_pauses_for_ca_then_signs_off(
    s: Setup, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    eng_id = await make_engagement(session_factory, s)
    draft = await make_draft(session_factory, s, eng_id, {"7017": 580_000})
    signed = SimpleNamespace(id=draft.id)
    sign_off = AsyncMock(return_value=signed)

    with patched(tax_agents()), patch(
        "app.agents.tax_review_agent.agent.TaxReviewAgent.sign_off_tax_pack", sign_off
    ):
        async with session_factory() as db:
            run = await TaxWorkflowOrchestrator().initiate_workflow(
                db, firm_id=s.firm.id, client_id=s.client.id, period_id=uuid.UUID(s.period_id),
                engagement_id=eng_id, principal=principal(s),
            )  # fmt: skip
            assert run.status == "paused_approval" and run.current_step == "paused_approval"
            assert run.checkpoint_id and run.checkpoint_id.startswith("tax_ca_approval_")
            assert run.state_data["taxpayer_profile"]["ntn"] == "1234567-8"
            assert run.state_data["tax_computation"]["net_tax_payable"] == 580_000
            run_id = run.id

        # recovery: a brand-new session resumes from the stored row alone
        async with session_factory() as fresh:
            done = await TaxWorkflowOrchestrator().resume_after_ca_approval(
                fresh, run_id, principal(s), notes="approved"
            )
            assert done.status == "completed" and done.current_step == "completed"
            assert done.checkpoint_id is None
            assert done.state_data["published_output_id"] == str(draft.id)
            assert done.state_data["taxpayer_profile"]["ntn"] == "1234567-8"  # earlier state kept
    assert sign_off.await_args.kwargs["notes"] == "approved"


async def test_tax_signoff_failure_leaves_the_run_paused_and_retryable(
    s: Setup, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    eng_id = await make_engagement(session_factory, s)
    draft = await make_draft(session_factory, s, eng_id, {})
    denied = AsyncMock(side_effect=PermissionDeniedError("no tax:approve"))
    with patched(tax_agents()):
        async with session_factory() as db:
            run = await TaxWorkflowOrchestrator().initiate_workflow(
                db, firm_id=s.firm.id, client_id=s.client.id, period_id=uuid.UUID(s.period_id),
                engagement_id=eng_id, principal=principal(s),
            )  # fmt: skip
        with patch("app.agents.tax_review_agent.agent.TaxReviewAgent.sign_off_tax_pack", denied):
            async with session_factory() as db:
                with pytest.raises(PermissionDeniedError):
                    await TaxWorkflowOrchestrator().resume_after_ca_approval(
                        db, run.id, principal(s)
                    )
        async with session_factory() as db:
            row = await db.get(TaxWorkflowRun, run.id)
            assert row is not None and row.status == "paused_approval"
            assert row.state_data.get("ca_approval_granted") is False
        ok = AsyncMock(return_value=SimpleNamespace(id=draft.id))
        with patch("app.agents.tax_review_agent.agent.TaxReviewAgent.sign_off_tax_pack", ok):
            async with session_factory() as db:
                again = await TaxWorkflowOrchestrator().resume_after_ca_approval(
                    db, run.id, principal(s)
                )
        assert again.status == "completed"


async def test_tax_agent_failure_fails_the_run_with_its_progress_kept(
    s: Setup, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    eng_id = await make_engagement(session_factory, s)
    boom = AsyncMock(side_effect=RuntimeError("reconciliation exploded"))
    with patched(tax_agents()), patch(
        "app.agents.tax_data_agent.agent.TaxDataAgent.execute_data_and_reconciliation", boom
    ):
        async with session_factory() as db:
            run = await TaxWorkflowOrchestrator().initiate_workflow(
                db, firm_id=s.firm.id, client_id=s.client.id, period_id=uuid.UUID(s.period_id),
                engagement_id=eng_id, principal=principal(s),
            )  # fmt: skip
    assert run.status == "failed" and "reconciliation exploded" in (run.error_message or "")
    assert run.state_data["taxpayer_profile"]["ntn"] == "1234567-8"  # Agent 1's work is kept
    assert run.state_data["step"] == "data_reconciliation"  # and says where it stopped


async def test_tax_workflow_is_scoped_to_the_callers_firm(
    s: Setup, world: World, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    eng_id = await make_engagement(session_factory, s)
    other = await Setup(s.api, world).build()
    with patched(tax_agents()):
        async with session_factory() as db:
            with pytest.raises(NotFoundError):  # someone else's engagement cannot be started
                await TaxWorkflowOrchestrator().initiate_workflow(
                    db, firm_id=other.firm.id, client_id=other.client.id,
                    period_id=uuid.UUID(other.period_id), engagement_id=eng_id,
                    principal=principal(other),
                )  # fmt: skip
            run = await TaxWorkflowOrchestrator().initiate_workflow(
                db, firm_id=s.firm.id, client_id=s.client.id, period_id=uuid.UUID(s.period_id),
                engagement_id=eng_id, principal=principal(s),
            )  # fmt: skip
        async with session_factory() as db:
            with pytest.raises(NotFoundError):
                await TaxWorkflowOrchestrator().resume_after_ca_approval(
                    db, run.id, principal(other)
                )


# ------------------------------------------------------------------ complete workflow


async def test_complete_workflow_full_lifecycle_through_every_gate(
    s: Setup, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    pid = uuid.UUID(s.period_id)
    acct_paused = WorkflowRun(
        id=uuid.uuid4(), firm_id=s.firm.id, client_id=s.client.id, period_id=pid,
        status="paused_approval", current_step="ca_approval",
    )  # fmt: skip
    acct_done = WorkflowRun(
        id=acct_paused.id, firm_id=s.firm.id, client_id=s.client.id, period_id=pid,
        status="completed", current_step="completed",
    )  # fmt: skip
    output = SimpleNamespace(
        id=uuid.uuid4(), version=1, summary={"net_profit": 5_000_000, "total_revenue": 25_000_000}
    )
    tax_id = uuid.uuid4()

    def tax_run(status: str) -> TaxWorkflowRun:
        return TaxWorkflowRun(
            id=tax_id, firm_id=s.firm.id, client_id=s.client.id, period_id=pid,
            engagement_id=uuid.uuid4(), status=status, current_step=status,
        )  # fmt: skip

    orch = CompleteCAWorkflowOrchestrator()
    p = principal(s)
    with (
        patch.object(WorkflowOrchestrator, "initiate_workflow", AsyncMock(return_value=acct_paused)),
        patch.object(WorkflowOrchestrator, "resume_after_ca_approval", AsyncMock(return_value=acct_done)),
        patch("app.workflows.coordination.graph.get_latest_approved_accounting_output", AsyncMock(return_value=output)),
        patch.object(TaxWorkflowOrchestrator, "initiate_workflow", AsyncMock(return_value=tax_run("paused_approval"))),
        patch.object(TaxWorkflowOrchestrator, "resume_after_ca_approval", AsyncMock(return_value=tax_run("completed"))),
    ):  # fmt: skip
        async with session_factory() as db:
            run = await orch.initiate_complete_workflow(
                db, firm_id=s.firm.id, client_id=s.client.id, period_id=pid, principal=p
            )
            assert run.status == "paused_accounting_approval"
            assert run.current_module == "accounting_gate"
            assert run.checkpoint_id and "complete_acct_gate_" in run.checkpoint_id
            wf_id = run.id
            eng_id = uuid.UUID(run.state_data["tax_engagement_id"])
        await make_draft(
            session_factory, s, eng_id,
            {"7005": 5_000_000, "7008": 5_000_000, "7013": 1_450_000, "7017": 1_450_000},
        )  # fmt: skip

        # gate 1 -> accounting completes -> publish -> taxation starts and pauses at its gate
        async with session_factory() as db:
            run = await orch.resume_complete_workflow(db, workflow_id=wf_id, principal=p)
            assert run.status == "paused_taxation_approval"
            assert run.current_module == "taxation_gate"
            assert run.state_data["accounting_approved"] is True
            assert run.state_data["accounting_output_version"] == 1

        # gate 2 -> taxation completes -> tie-out -> final sign-off gate
        async with session_factory() as db:
            run = await orch.resume_complete_workflow(db, workflow_id=wf_id, principal=p)
            assert run.status == "paused_final_signoff"
            assert run.current_module == "final_ca_review"
            cross = run.state_data["cross_module_validation"]
            assert cross["statements_tied_to_tax"] is True and cross["difference"] == 0.0
            assert run.state_data["consolidated_report"]["cross_module_status"] == "verified"

        # gate 3 -> done
        async with session_factory() as db:
            run = await orch.resume_complete_workflow(db, workflow_id=wf_id, principal=p)
            assert run.status == "completed" and run.current_module == "completed"
            assert run.state_data["ca_final_signoff"] is True
            assert run.checkpoint_id is None


async def test_complete_workflow_stays_at_accounting_gate_while_accounting_is_still_paused(
    s: Setup, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    pid = uuid.UUID(s.period_id)
    still_paused = WorkflowRun(
        id=uuid.uuid4(), firm_id=s.firm.id, client_id=s.client.id, period_id=pid,
        status="paused_approval", current_step="data_quality_gate",
    )  # fmt: skip
    tax_start = AsyncMock()
    with (
        patch.object(WorkflowOrchestrator, "initiate_workflow", AsyncMock(return_value=still_paused)),
        patch.object(WorkflowOrchestrator, "resume_after_ca_approval", AsyncMock(return_value=still_paused)),
        patch.object(TaxWorkflowOrchestrator, "initiate_workflow", tax_start),
    ):  # fmt: skip
        async with session_factory() as db:
            run = await CompleteCAWorkflowOrchestrator().initiate_complete_workflow(
                db, firm_id=s.firm.id, client_id=s.client.id, period_id=pid, principal=principal(s)
            )
        async with session_factory() as db:
            run = await CompleteCAWorkflowOrchestrator().resume_complete_workflow(
                db, workflow_id=run.id, principal=principal(s)
            )
    assert run.status == "paused_accounting_approval"
    tax_start.assert_not_called()


# ------------------------------------------------------------------ pure tie-out maths


def test_tie_out_tolerance_and_consolidation() -> None:
    ok = tie_out({"net_profit": 1000.0}, {"7005": 1000.5}, accounting_version=2)
    assert ok["statements_tied_to_tax"] is True and ok["difference"] == -0.5
    bad = tie_out({"net_profit": 1000.0}, {"7005": 900.0}, accounting_version=2)
    assert bad["statements_tied_to_tax"] is False and bad["difference"] == 100.0
    assert tie_out(None, None, accounting_version=None)["difference"] == 0.0
    rep = consolidate(
        client_name="C", period_label="P", accounting_summary={"net_profit": 1},
        return_fields={"7008": 5, "7013": 6, "7017": 7}, tied=False,
    )  # fmt: skip
    assert rep["cross_module_status"] == "variance_flagged"
    assert rep["ready_for_final_signoff"] is False
    assert rep["taxation_summary"] == {
        "taxable_income": 5, "gross_tax_liability": 6, "net_tax_payable": 7,
    }  # fmt: skip


# ------------------------------------------------------------------ graph structure


def _edges(graph: Any) -> set[tuple[str, str, bool]]:
    return {(e.source, e.target, e.conditional) for e in graph.get_graph().edges}


def test_accounting_graph_is_a_real_stategraph_with_conditional_routing() -> None:
    g = get_accounting_graph()
    nodes = set(g.get_graph().nodes)
    assert {
        "quality_gate", "intake_preparation", "accounting_review", "period_adjustments",
        "ca_approval_gate", "financial_reporting", "publish_output",
    } <= nodes  # fmt: skip
    edges = _edges(g)
    assert ("quality_gate", "intake_preparation", True) in edges
    assert ("quality_gate", "__end__", True) in edges  # fail / pause are routed, not raised
    assert ("period_adjustments", "ca_approval_gate", True) in edges
    assert ("period_adjustments", "financial_reporting", True) in edges  # skip the gate
    assert ("ca_approval_gate", "financial_reporting", True) in edges
    assert ("ca_approval_gate", "__end__", True) in edges
    assert ("intake_preparation", "accounting_review", False) in edges
    assert not any(n.startswith("audit") for n in nodes)  # nothing for the unbuilt Audit module


def test_taxation_and_complete_graphs_route_on_outcomes() -> None:
    tax = _edges(get_taxation_graph())
    assert ("ca_signoff_gate", "ca_signoff", True) in tax
    assert ("ca_signoff_gate", "__end__", True) in tax
    complete = _edges(get_complete_graph())
    for src in ("run_accounting", "resume_accounting"):
        assert {(src, "accounting_gate", True), (src, "publish_accounting", True),
                (src, "__end__", True)} <= complete  # fmt: skip
    for src in ("run_taxation", "resume_taxation"):
        assert {(src, "taxation_gate", True), (src, "cross_validation", True),
                (src, "__end__", True)} <= complete  # fmt: skip
    assert ("cross_validation", "final_signoff_gate", False) in complete


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("running", "run_accounting"),
        ("paused_accounting_approval", "resume_accounting"),
        ("paused_taxation_approval", "resume_taxation"),
        ("paused_final_signoff", "final_signoff_gate"),
    ],
)
def test_complete_graph_entry_routing(status: str, expected: str) -> None:
    from app.workflows.coordination.graph import route_entry

    assert route_entry({"status": status}) == expected  # type: ignore[typeddict-item]


def test_accounting_entry_routing_resumes_at_the_persisted_step() -> None:
    from app.workflows.accounting.graph import route_entry

    for step, node in {
        "data_quality_gate": "quality_gate", "ca_approval": "ca_approval_gate",
        "financial_reporting": "financial_reporting", "accounting_review": "accounting_review",
    }.items():  # fmt: skip
        assert route_entry({"step": step}) == node  # type: ignore[typeddict-item]


# ------------------------------------------------------------------ taxation API tenant isolation


async def test_tax_endpoints_do_not_reach_other_firms_engagements_or_drafts(
    s: Setup, api: Any, world: World, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from tests.conftest import FIRM_ADMIN, login

    eng_id = await make_engagement(session_factory, s)
    draft = await make_draft(session_factory, s, eng_id, {})
    other = await Setup(api, world).build()
    hdr = await login(api, await world.user(other.firm, FIRM_ADMIN, label="tax"))

    def url(setup: Setup, tail: str) -> str:
        return f"/api/v1/clients/{setup.client.id}/periods/{setup.period_id}/taxation{tail}"

    boom = AsyncMock(side_effect=AssertionError("agent must not run for another firm"))
    with patch("app.agents.tax_intake_agent.agent.TaxIntakeAgent.execute_intake", boom):
        for caller in (other, s):  # own client path, and the owner's client path
            r = await api.post(url(caller, f"/engagements/{eng_id}/intake"), headers=hdr)
            assert r.status_code == 404, (caller is s, r.text)
    for tail in (f"/engagements/{eng_id}/compute", f"/engagements/{eng_id}/review"):
        assert (await api.post(url(other, tail), headers=hdr)).status_code == 404
    r = await api.post(
        url(other, "/workflows/start"), headers=hdr,
        json={"engagement_id": str(eng_id), "source_origin": "approved_accounting"},
    )  # fmt: skip
    assert r.status_code == 404
    r = await api.post(url(other, f"/drafts/{draft.id}/sign-off"), json={}, headers=hdr)
    assert r.status_code == 404
    boom.assert_not_called()

    # a path whose client does not own the engagement is not a way in either (same firm)
    mine = await login(api, s.admin)
    other_client = await world.client(s.firm)
    wrong = f"/api/v1/clients/{other_client.id}/periods/{s.period_id}/taxation"
    r = await api.post(f"{wrong}/engagements/{eng_id}/compute", headers=mine)
    assert r.status_code == 404


async def test_unknown_tax_workflow_is_a_404_not_a_500(s: Setup, api: Any) -> None:
    base = f"/api/v1/clients/{s.client.id}/periods/{s.period_id}/taxation/workflows"
    r = await api.get(f"{base}/{uuid.uuid4()}", headers=s.hdr)
    assert r.status_code == 404
    r = await api.post(f"{base}/{uuid.uuid4()}/resume", json={}, headers=s.hdr)
    assert r.status_code == 404
