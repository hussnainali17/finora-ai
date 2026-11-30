"""Accounting Agent 1: Accounting Intake & Preparation Agent.

Refactored from the legacy file parser/OCR agent into a dedicated domain agent.
Generic OCR, document classification, and file extraction now belong to
Central Document Intelligence.

Responsibilities:
1. Consume OCR-extracted and classified information from Central Document Intelligence.
2. Identify accounting-relevant transactions.
3. Normalize extracted transaction fields into a consistent structure.
4. Categorize transactions according to their accounting nature.
5. Suggest appropriate mappings using the company's existing Chart of Accounts.
6. Prepare structured accounting records.
7. Identify missing transaction fields.
8. Flag ambiguous or unclassified records.
9. Identify potential duplicate source records without performing reconciliation.
10. Maintain source document references and extraction traceability.
11. Prepare records for downstream accounting processing.

IMPORTANT:
- Does NOT perform OCR or generic document classification/extraction.
- Does NOT perform reconciliation (which is Agent 2's exclusive responsibility).
- Does NOT post entries, generate GL/TB, or generate final financial statements.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.intake_agent.graph import (
    _categorize_transaction as graph_categorize,
    create_intake_preparation_graph,
)
from app.models import (
    AccountingPeriod,
    Document,
    ExtractedRow,
    ExtractedTable,
    ExtractionRun,
)
from app.models.accounting_intake import AccountingIntakeRecord, AccountingPreparationRecord
from app.models.reporting import AccountMapping

logger = logging.getLogger("app.agents.accounting_intake")

LOCKED_PREPARATION_STATUSES = frozenset({"approved", "sent_to_agent_2", "processing"})


class AccountingIntakePreparationAgent:
    """Accounting Agent 1: Accounting Intake & Preparation Agent."""

    def __init__(self, session: AsyncSession | None = None) -> None:
        self.session = session

    async def execute_intake_preparation(
        self,
        session: AsyncSession,
        *,
        firm_id: uuid.UUID,
        client_id: uuid.UUID,
        period_id: uuid.UUID,
        prepared_by: uuid.UUID | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Processes all centrally extracted documents for this client & period,
        preparing structured accounting inputs for Agent 2 via LangGraph.
        """
        logger.info(
            "accounting_agent_1: starting intake & preparation for client=%s period=%s",
            client_id,
            period_id,
        )

        period = await session.get(AccountingPeriod, period_id)
        period_start = period.start_date.isoformat() if period and period.start_date else None
        period_end = period.end_date.isoformat() if period and period.end_date else None

        # 1. Fetch centrally extracted tables from current runs of LIVE (non-deleted) documents
        tbl_stmt = (
            select(ExtractedTable)
            .join(ExtractionRun, ExtractedTable.run_id == ExtractionRun.id)
            .join(Document, ExtractedTable.document_id == Document.id)
            .where(
                ExtractedTable.firm_id == firm_id,
                ExtractedTable.client_id == client_id,
                ExtractedTable.period_id == period_id,
                ExtractionRun.is_current.is_(True),
                Document.deleted_at.is_(None),
                Document.status == "processed",
            )
            .order_by(ExtractedTable.ordinal)
        )
        tables = (await session.scalars(tbl_stmt)).all()

        # 2. Load existing AccountMappings for Chart of Accounts (never invent accounts)
        mapping_stmt = select(AccountMapping).where(
            AccountMapping.firm_id == firm_id,
            AccountMapping.client_id == client_id,
        )
        existing_mappings_list = (await session.scalars(mapping_stmt)).all()
        existing_mappings = {
            m.account_code: {
                "account_code": m.account_code,
                "account_name": m.account_name,
                "statement_type": m.statement_type,
                "category": m.category,
                "sub_category": m.sub_category,
            }
            for m in existing_mappings_list
        }

        # 3. Collect document filenames for traceability
        doc_ids = list({tbl.document_id for tbl in tables if tbl.document_id})
        doc_names: dict[uuid.UUID, str] = {}
        if doc_ids:
            docs_res = await session.scalars(
                select(Document).where(Document.id.in_(doc_ids))
            )
            for d in docs_res.all():
                doc_names[d.id] = d.original_filename

        # 4. Collect raw rows from Central Document Intelligence
        raw_rows: list[dict[str, Any]] = []
        for tbl in tables:
            rows = (
                await session.scalars(
                    select(ExtractedRow)
                    .where(ExtractedRow.table_id == tbl.id)
                    .order_by(ExtractedRow.row_index)
                )
            ).all()
            tbl_type = tbl.confirmed_type or tbl.detected_type or "unknown"
            doc_name = doc_names.get(tbl.document_id)

            for row in rows:
                raw_rows.append(
                    {
                        "transaction_id": f"TX-{tbl.id.hex[:8]}-{row.row_index}",
                        "source_document_id": str(tbl.document_id),
                        "source_table_id": str(tbl.id),
                        "table_name": tbl.name,
                        "table_type": tbl_type,
                        "document_name": doc_name,
                        "row_index": row.row_index,
                        "normalized": row.normalized or {},
                        "flags": row.flags or {},
                    }
                )

        # 5. Execute LangGraph Intake & Preparation pipeline
        graph = create_intake_preparation_graph()
        final_state = graph.invoke(
            {
                "firm_id": str(firm_id),
                "client_id": str(client_id),
                "period_id": str(period_id),
                "period_start": period_start,
                "period_end": period_end,
                "raw_rows": raw_rows,
                "existing_mappings": existing_mappings,
            }
        )

        standardized_records: list[dict[str, Any]] = final_state.get("normalized_records", [])
        categorized_summary: dict[str, list[dict[str, Any]]] = final_state.get("categorized_summary", {})
        coa_mappings: dict[str, Any] = final_state.get("coa_mappings", {})
        completeness_issues: list[dict[str, Any]] = final_state.get("completeness_issues", [])
        duplicate_candidates: list[dict[str, Any]] = final_state.get("duplicate_candidates", [])
        exceptions: list[dict[str, Any]] = final_state.get("exceptions", [])

        tx_counter = len(standardized_records)
        unmapped_count = sum(1 for r in standardized_records if r.get("is_unmapped"))
        needs_review_count = sum(1 for r in standardized_records if r.get("preparation_status") == "needs_review")
        ready_count = sum(1 for r in standardized_records if r.get("preparation_status") == "ready_for_approval")

        status = "needs_review" if (duplicate_candidates or needs_review_count > 0 or len(exceptions) > 5) else "prepared"

        summary_totals = {
            cat: {
                "count": len(tx_list),
                "total_amount": str(sum(self._to_decimal(tx["amount"]) for tx in tx_list)),
            }
            for cat, tx_list in categorized_summary.items()
        }

        # 6. Persist batch-level AccountingIntakeRecord
        intake_record = AccountingIntakeRecord(
            id=uuid.uuid4(),
            firm_id=firm_id,
            client_id=client_id,
            period_id=period_id,
            status=status,
            transactions_count=tx_counter,
            duplicates_count=len(duplicate_candidates),
            unmapped_count=unmapped_count,
            exceptions_count=len(exceptions),
            standardized_records=standardized_records[:5000],
            categorized_summary=summary_totals,
            chart_of_accounts_mappings=coa_mappings,
            completeness_report={
                "total_issues": len(completeness_issues),
                "issues": completeness_issues[:100],
            },
            duplicate_candidates=duplicate_candidates[:50],
            exceptions=exceptions[:100],
            notes=notes or "Prepared by Accounting Agent 1 (Accounting Intake & Preparation Agent).",
            prepared_by=prepared_by,
        )
        session.add(intake_record)

        # 7. Persist transaction-level AccountingPreparationRecord rows
        # Load existing preparation records for this period to avoid overwriting CA-approved/submitted work
        existing_prep_res = await session.scalars(
            select(AccountingPreparationRecord).where(
                AccountingPreparationRecord.firm_id == firm_id,
                AccountingPreparationRecord.client_id == client_id,
                AccountingPreparationRecord.period_id == period_id,
            )
        )
        existing_prep_map = {r.transaction_id: r for r in existing_prep_res.all()}

        for rec in standardized_records:
            tx_id = rec["transaction_id"]
            existing = existing_prep_map.get(tx_id)
            if existing and existing.preparation_status in LOCKED_PREPARATION_STATUSES:
                # Never overwrite CA-approved or handed-off records
                continue

            debit_dec = self._to_decimal(rec.get("debit"))
            credit_dec = self._to_decimal(rec.get("credit"))
            amount_dec = self._to_decimal(rec.get("amount"))
            tax_dec = (
                self._to_decimal(rec["extracted_tax_amount"])
                if rec.get("extracted_tax_amount") is not None
                else None
            )

            if existing:
                existing.intake_record_id = intake_record.id
                existing.document_type = rec.get("table_type", "unknown")
                existing.document_name = rec.get("document_name")
                existing.transaction_date = rec.get("date")
                existing.reference = rec.get("reference")
                existing.party = rec.get("party")
                existing.description = rec.get("description", "")
                existing.debit_amount = debit_dec
                existing.credit_amount = credit_dec
                existing.extracted_tax_amount = tax_dec
                existing.amount = amount_dec
                existing.suggested_category = rec.get("accounting_category")
                existing.suggested_account_code = rec.get("suggested_account_code")
                existing.suggested_account_name = rec.get("suggested_account_name")
                existing.confidence_score = float(rec.get("category_confidence", 1.0))
                existing.uncertainty_indicators = rec.get("uncertainty_indicators", [])
                existing.missing_info_flags = rec.get("missing_info_flags", [])
                existing.duplicate_suspicion = rec.get("duplicate_suspicion", {})
                existing.preparation_status = rec.get("preparation_status", "needs_review")
                existing.original_extracted_data = rec.get("original_extracted_data", {})
            else:
                prep_rec = AccountingPreparationRecord(
                    id=uuid.uuid4(),
                    intake_record_id=intake_record.id,
                    firm_id=firm_id,
                    client_id=client_id,
                    period_id=period_id,
                    source_document_id=uuid.UUID(rec["source_document_id"]),
                    source_table_id=uuid.UUID(rec["source_table_id"]) if rec.get("source_table_id") else None,
                    source_row_index=rec.get("source_row_index"),
                    transaction_id=tx_id,
                    document_type=rec.get("table_type", "unknown"),
                    document_name=rec.get("document_name"),
                    transaction_date=rec.get("date"),
                    reference=rec.get("reference"),
                    party=rec.get("party"),
                    description=rec.get("description", ""),
                    debit_amount=debit_dec,
                    credit_amount=credit_dec,
                    extracted_tax_amount=tax_dec,
                    amount=amount_dec,
                    suggested_category=rec.get("accounting_category"),
                    suggested_account_code=rec.get("suggested_account_code"),
                    suggested_account_name=rec.get("suggested_account_name"),
                    confidence_score=float(rec.get("category_confidence", 1.0)),
                    uncertainty_indicators=rec.get("uncertainty_indicators", []),
                    missing_info_flags=rec.get("missing_info_flags", []),
                    duplicate_suspicion=rec.get("duplicate_suspicion", {}),
                    preparation_status=rec.get("preparation_status", "needs_review"),
                    original_extracted_data=rec.get("original_extracted_data", {}),
                    correction_history=[],
                )
                session.add(prep_rec)

        await session.commit()
        await session.refresh(intake_record)

        logger.info(
            "accounting_agent_1: prepared %d transactions (%d ready, %d needs_review), %d duplicates, %d exceptions (record_id=%s)",
            tx_counter,
            ready_count,
            needs_review_count,
            len(duplicate_candidates),
            len(exceptions),
            intake_record.id,
        )

        return {
            "intake_record_id": str(intake_record.id),
            "status": status,
            "transactions_count": tx_counter,
            "ready_for_approval_count": ready_count,
            "needs_review_count": needs_review_count,
            "duplicates_count": len(duplicate_candidates),
            "unmapped_count": unmapped_count,
            "exceptions_count": len(exceptions),
            "categorized_summary": summary_totals,
            "duplicate_candidates": duplicate_candidates,
            "completeness_issues": completeness_issues,
            "exceptions": exceptions,
            "ready_for_reconciliation": True,
        }

    # -------------------------------------------------------------------------
    # Helper methods (preserved for direct unit testing & compatibility)
    # -------------------------------------------------------------------------

    def _to_decimal(self, val: Any) -> Decimal:
        if val is None or val == "":
            return Decimal(0)
        try:
            cleaned = str(val).replace(",", "").replace("$", "").replace("PKR", "").strip()
            return Decimal(cleaned) if cleaned else Decimal(0)
        except (InvalidOperation, ValueError):
            return Decimal(0)

    def _categorize_transaction(
        self,
        *,
        table_type: str,
        description: str,
        party: str | None,
        debit: Decimal,
        credit: Decimal,
        account_code: str | None,
    ) -> str:
        cat, _ = graph_categorize(
            table_type=table_type,
            description=description,
            party=party,
            debit=debit,
            credit=credit,
            account_code=account_code,
        )
        return cat

    def _map_to_chart_of_accounts(
        self,
        *,
        account_code: str | None,
        account_name: str | None,
        category: str,
        description: str,
        existing_mappings: dict[str, AccountMapping],
    ) -> dict[str, Any]:
        """Maps transaction into company chart of accounts."""
        if account_code and str(account_code) in existing_mappings:
            m = existing_mappings[str(account_code)]
            return {
                "account_code": m.account_code,
                "account_name": m.account_name,
                "account_category": m.category,
                "is_unmapped": False,
            }

        default_codes = {
            "revenue": ("4000", "Sales Revenue", "Revenue"),
            "cost_of_sales": ("5000", "Cost of Goods Sold", "Cost of Sales"),
            "operating_expense": ("6000", "Operating Expenses", "Operating Expenses"),
            "payroll": ("6100", "Salaries & Wages Expense", "Operating Expenses"),
            "cash_and_bank": ("1010", "Cash & Bank Balances", "Current Assets"),
            "fixed_assets": ("1500", "Property, Plant & Equipment", "Non-Current Assets"),
            "inventory": ("1200", "Merchandise Inventory", "Current Assets"),
            "assets": ("1000", "General Assets", "Current Assets"),
            "liabilities": ("2000", "General Liabilities", "Current Liabilities"),
            "equity": ("3000", "Share Capital / Equity", "Equity"),
            "other": ("9999", "Suspense / Clearing Account", "Unclassified"),
        }

        code, name, cat_name = default_codes.get(category, ("9999", "Suspense Account", "Unclassified"))

        return {
            "account_code": str(account_code) if account_code else code,
            "account_name": str(account_name) if account_name else name,
            "account_category": cat_name,
            "is_unmapped": not bool(account_code),
        }


# Backward compatibility alias
AccountingIntakeAgent = AccountingIntakePreparationAgent
