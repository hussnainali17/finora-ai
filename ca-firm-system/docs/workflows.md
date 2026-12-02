# Workflow orchestration (LangGraph)

This documents what the code does today. The diagrams below are generated from the compiled graphs
(`graph.get_graph().draw_mermaid()`), so they cannot drift from the implementation.

## Design

| Concern | Where it lives |
|---|---|
| What happens next (nodes, edges, conditional routing, human gates) | `app/workflows/<module>/graph.py` (LangGraph `StateGraph`) |
| The work itself | The agents (`app/agents/*`), unchanged |
| Deterministic financial / tax calculations | Agents and services; the cross-module tie-out is `workflows/coordination/cross_module.py` (pure functions) |
| Creating the run row, driving the graph, persisting, events | The runner facades: `workflows/orchestrator.py`, `workflows/taxation/orchestrator.py`, `workflows/coordination/complete_workflow.py` |
| Shared mechanics (stream + persist after each node, save/fail/emit) | `workflows/engine.py` |
| State schemas | `workflows/states/*.py` (TypedDict; also the JSON stored in `state_data`) |

The public facade classes and API contracts are unchanged: `WorkflowOrchestrator`,
`TaxWorkflowOrchestrator`, `CompleteCAWorkflowOrchestrator`.

### State and recovery
The durable run row (`workflow_runs`, `tax_workflow_runs`, `multi_module_workflow_runs`) is the
checkpoint. After every node that changes state, the runner writes the full state to `state_data`
(a new dict each time, so the JSONB change is always detected) and mirrors `status`, the step column,
`checkpoint_id` and `error_message` into the row's columns. A run is therefore resumable from a new
process or session using only the database.

LangGraph's own checkpointer is deliberately not used: the row is already the system of record the
API and frontend read, and a second store would have to be kept in sync. `compile()` accepts a
checkpointer if that decision is revisited. Note `checkpoint_id` is a reserved LangGraph channel
name, so the state field is `gate_checkpoint`; the DB column keeps its name.

### Pauses and resumes
A pause is a gate node reporting `paused_*`, followed by a conditional edge to `END`. A resume
re-enters the graph through a conditional edge from `START` that maps the persisted `step`
(or, for the complete workflow, the persisted `status`) to the node to run.

Error policy: an exception in a forward step marks the run `failed` (with the error and all earlier
progress kept). An exception while *approving* (for example a missing `tax:approve`) is raised to the
caller and leaves the run paused, so the approval can be retried.

Non-LangGraph note: the CA-review chat graph (`workflows/ca_review/graph.py`) and the intake agent's
internal graph (`agents/intake_agent/graph.py`) are separate, per-request graphs and are unchanged
except that the CA-review graph no longer attaches a throwaway in-memory checkpointer.

## Accounting (Agents 1-4)

```mermaid
graph TD;
	__start__([<p>__start__</p>]):::first
	quality_gate(quality_gate)
	intake_preparation(intake_preparation)
	accounting_review(accounting_review)
	period_adjustments(period_adjustments)
	ca_approval_gate(ca_approval_gate)
	financial_reporting(financial_reporting)
	publish_output(publish_output)
	__end__([<p>__end__</p>]):::last
	__start__ -.-> accounting_review;
	__start__ -.-> ca_approval_gate;
	__start__ -.-> financial_reporting;
	__start__ -.-> period_adjustments;
	__start__ -.-> quality_gate;
	accounting_review --> period_adjustments;
	ca_approval_gate -.-> __end__;
	ca_approval_gate -.-> financial_reporting;
	financial_reporting --> publish_output;
	intake_preparation --> accounting_review;
	period_adjustments -.-> ca_approval_gate;
	period_adjustments -.-> financial_reporting;
	quality_gate -.-> __end__;
	quality_gate -.-> intake_preparation;
	publish_output --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

| Node | Responsibility |
|---|---|
| `quality_gate` | Fails if nothing is extracted; pauses if open `error` findings exist; otherwise passes |
| `intake_preparation` | Agent 1 |
| `accounting_review` | Agent 2 |
| `period_adjustments` | Agent 3; routes to the CA gate only if adjustments were proposed |
| `ca_approval_gate` | Pauses until the CA approves (`POST .../resume`) |
| `financial_reporting` | Agent 4 |
| `publish_output` | Best-effort publish to the shared data layer, then `completed` |

Resuming a quality-gate pause re-runs the gate; it no longer skips ahead.

## Taxation (partially implemented)

```mermaid
graph TD;
	__start__([<p>__start__</p>]):::first
	tax_intake(tax_intake)
	tax_data(tax_data)
	tax_computation(tax_computation)
	tax_review(tax_review)
	ca_signoff_gate(ca_signoff_gate)
	ca_signoff(ca_signoff)
	__end__([<p>__end__</p>]):::last
	__start__ -.-> ca_signoff_gate;
	__start__ -.-> tax_computation;
	__start__ -.-> tax_data;
	__start__ -.-> tax_intake;
	__start__ -.-> tax_review;
	ca_signoff_gate -.-> __end__;
	ca_signoff_gate -.-> ca_signoff;
	tax_computation --> tax_review;
	tax_data --> tax_computation;
	tax_intake --> tax_data;
	tax_review --> ca_signoff_gate;
	ca_signoff --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

Exactly the four existing agents in order, the CA gate, and the sign-off. No tax behaviour was added.

## Complete CA workflow (Accounting then Taxation)

```mermaid
graph TD;
	__start__([<p>__start__</p>]):::first
	run_accounting(run_accounting)
	resume_accounting(resume_accounting)
	accounting_gate(accounting_gate)
	publish_accounting(publish_accounting)
	run_taxation(run_taxation)
	resume_taxation(resume_taxation)
	taxation_gate(taxation_gate)
	cross_validation(cross_validation)
	final_signoff_gate(final_signoff_gate)
	__end__([<p>__end__</p>]):::last
	__start__ -.-> final_signoff_gate;
	__start__ -.-> resume_accounting;
	__start__ -.-> resume_taxation;
	__start__ -.-> run_accounting;
	cross_validation --> final_signoff_gate;
	publish_accounting --> run_taxation;
	resume_accounting -. &nbsp;failed&nbsp; .-> __end__;
	resume_accounting -. &nbsp;paused&nbsp; .-> accounting_gate;
	resume_accounting -. &nbsp;completed&nbsp; .-> publish_accounting;
	resume_taxation -. &nbsp;failed&nbsp; .-> __end__;
	resume_taxation -. &nbsp;completed&nbsp; .-> cross_validation;
	resume_taxation -. &nbsp;paused&nbsp; .-> taxation_gate;
	run_accounting -. &nbsp;failed&nbsp; .-> __end__;
	run_accounting -. &nbsp;paused&nbsp; .-> accounting_gate;
	run_accounting -. &nbsp;completed&nbsp; .-> publish_accounting;
	run_taxation -. &nbsp;failed&nbsp; .-> __end__;
	run_taxation -. &nbsp;completed&nbsp; .-> cross_validation;
	run_taxation -. &nbsp;paused&nbsp; .-> taxation_gate;
	accounting_gate --> __end__;
	final_signoff_gate --> __end__;
	taxation_gate --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

Each module keeps its own graph and run row; the module nodes start or resume them through their
runners and route on the outcome (failed ends the run, paused pauses it at that module's gate,
completed continues). An Audit module would be one more module slot here; nothing for it exists.

## Authorization
Resume and read paths are scoped to the caller's firm (and client) and return 404 for anything else;
resuming a run that is not paused returns 409. The tax agent endpoints, draft sign-off and filing
evidence are firm-scoped too.

## Incomplete / not implemented (reported, not built)
- Taxation: missing-information handling does not block the workflow; no sales-tax workflow or
  return-schedule workflow is wired into the graph.
- Audit module: not implemented, no placeholders.
- Agent 2 LLM explanations (`accounting_review_agent/llm.py`) are written but never called.
- The reporting agent builds an Excel pack and discards it.
- Standalone accounting auto-publish fails silently (the synthetic principal has no client access);
  behaviour preserved pending a decision.
- Frontend expects complete-workflow keys the backend does not emit (`accounting_pbt`,
  `tax_workpaper_pbt`, `tie_out_valid`, `accounting_run_id`, `tax_run_id`).

## Tests
`tests/test_workflow_orchestration.py` (accounting end to end on real extracted data, gates,
recovery from a fresh session, failure, tenant isolation, complete-workflow routing) and
`tests/test_workflow_graphs.py` (taxation, complete lifecycle, tax API isolation, tie-out maths,
graph structure and entry routing). Real PostgreSQL; agents patched only where a branch must be forced.
