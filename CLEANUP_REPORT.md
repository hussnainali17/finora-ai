# Cleanup, accounting optimisation and LangGraph migration: report

Full detail of the workflow design is in `ca-firm-system/docs/workflows.md`.

## Results
| | Baseline | After |
|---|---|---|
| Backend tests | 379 pass / 5 fail / 2 skip | 405 pass / 0 fail / 2 skip |
| Workers tests | n/a | 15 pass |
| Frontend `npm run build` | n/a | passes |
| Frontend vitest / lint | not run | 19 failing tests / 39 lint problems (pre-existing, frontend untouched) |

Not testable here: Redis, Kafka, MinIO, a live LLM (so `/health/ready` and LLM paths are untested).
Taxation and complete-workflow tests patch the agent methods; accounting runs real agents on real extracted data.

## Defects found (each proven by a test that failed on the original code, except the last)
1. `state_data` went stale (JSONB mutated in place).
2. Resume after a data-quality pause skipped Agents 1-3.
3. Any firm could resume another firm's accounting / complete workflow.
4. A failed accounting run still launched taxation; a failed tax run still reached final sign-off.
5. Upload accepted unknown categories (DB constraint error -> 500).
6. `ca_review:*` permissions seeded by migration but missing from the code catalog.
7. Model/migration drift (3 redundant indexes; worker-owned `worker_jobs`).
8. `NameError` in `api/taxation.py` (500 instead of 404).
9. Tax agent endpoints, draft sign-off and filing evidence had no firm scoping (code inspection).

## Open decisions
- Standalone accounting auto-publish silently fails (preserved).
- Frontend / backend key mismatch on the complete-workflow response (untouched).
- Unfinished/unwired code left alone: Agent 2 LLM helpers, discarded Excel pack, 9 unused locals, incomplete taxation features.

## Dependencies
Removed: `litellm` (never imported; the app calls the LiteLLM proxy over HTTP), `reportlab` (never imported).
Verified by running the full suite with both uninstalled.

## Files
### Added
- `backend/app/workflows/accounting/__init__.py`
- `backend/app/workflows/accounting/graph.py`
- `backend/app/workflows/coordination/cross_module.py`
- `backend/app/workflows/coordination/graph.py`
- `backend/app/workflows/engine.py`
- `backend/app/workflows/taxation/graph.py`
- `backend/tests/test_workflow_graphs.py`
- `backend/tests/test_workflow_orchestration.py`
- `docs/workflows.md`
### Deleted
- `backend/app/document_intelligence/schemas.py`
- `backend/app/document_intelligence/workflow.py`
- `backend/app/integrations/litellm/__init__.py`
- `backend/tests/test_complete_ca_workflow.py`
- `backend/tests/test_tax_workflow.py`
- `backend/tests/test_workflows.py`
### Modified
- `README.md`
- `backend/app/accounting/reconciliation/bank_cash.py`
- `backend/app/accounting/reconciliation/sales_receivables.py`
- `backend/app/agents/accounting_review_agent/agent.py`
- `backend/app/agents/accounting_review_agent/llm.py`
- `backend/app/agents/adjustments_agent/agent.py`
- `backend/app/agents/intake_agent/agent.py`
- `backend/app/agents/intake_agent/graph.py`
- `backend/app/agents/reporting_agent/agent.py`
- `backend/app/agents/tax_data_agent/agent.py`
- `backend/app/agents/tax_intake_agent/agent.py`
- `backend/app/agents/tax_intake_agent/obligations.py`
- `backend/app/agents/tax_intake_agent/profile_builder.py`
- `backend/app/agents/tax_review_agent/agent.py`
- `backend/app/api/ca_review.py`
- `backend/app/api/reporting.py`
- `backend/app/api/taxation.py`
- `backend/app/api/workflows.py`
- `backend/app/core/permissions.py`
- `backend/app/document_intelligence/__init__.py`
- `backend/app/document_intelligence/categories.py`
- `backend/app/document_intelligence/classifier.py`
- `backend/app/document_intelligence/service.py`
- `backend/app/models/accounting_review.py`
- `backend/app/models/ca_review.py`
- `backend/app/schemas/reporting.py`
- `backend/app/services/accounting_review.py`
- `backend/app/services/adjustments.py`
- `backend/app/services/ca_review.py`
- `backend/app/services/documents.py`
- `backend/app/services/reporting.py`
- `backend/app/services/shared_data.py`
- `backend/app/services/taxation.py`
- `backend/app/taxation/services/income_tax.py`
- `backend/app/workflows/ca_review/context.py`
- `backend/app/workflows/ca_review/correction_engine.py`
- `backend/app/workflows/ca_review/graph.py`
- `backend/app/workflows/ca_review/instruction_engine.py`
- `backend/app/workflows/ca_review/qa_engine.py`
- `backend/app/workflows/ca_review/reexecution_engine.py`
- `backend/app/workflows/coordination/complete_workflow.py`
- `backend/app/workflows/orchestrator.py`
- `backend/app/workflows/states/accounting_state.py`
- `backend/app/workflows/states/orchestrator_state.py`
- `backend/app/workflows/states/taxation_state.py`
- `backend/app/workflows/taxation/orchestrator.py`
- `backend/migrations/env.py`
- `backend/pyproject.toml`
- `backend/tests/test_document_intelligence.py`
- `backend/tests/test_domain.py`
- `backend/tests/test_llm.py`
- `docs/api-contracts.md`
- `docs/architecture.md`
