"""LangGraph Workflow for Accounting Agent 1 (Accounting Intake & Preparation Agent).

Flow:
START
  -> normalize_records (consumes Central Document Intelligence rows)
  -> categorize_and_map_coa (categorizes & suggests existing company CoA mappings)
  -> check_completeness_and_duplicates (flags missing fields, uncertainty, duplicate suspicion)
  -> END
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

logger = logging.getLogger("app.agents.accounting_intake.graph")


class IntakePreparationGraphState(TypedDict, total=False):
    firm_id: str
    client_id: str
    period_id: str
    period_start: str | None
    period_end: str | None
    raw_rows: list[dict[str, Any]]
    existing_mappings: dict[str, dict[str, Any]]
    normalized_records: list[dict[str, Any]]
    categorized_summary: dict[str, list[dict[str, Any]]]
    coa_mappings: dict[str, Any]
    completeness_issues: list[dict[str, Any]]
    duplicate_candidates: list[dict[str, Any]]
    exceptions: list[dict[str, Any]]


def _to_decimal(val: Any) -> Decimal:
    if val is None or val == "":
        return Decimal(0)
    try:
        cleaned = str(val).replace(",", "").replace("$", "").replace("PKR", "").strip()
        if not cleaned:
            return Decimal(0)
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return Decimal(0)


def _to_optional_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        cleaned = str(val).replace(",", "").replace("$", "").replace("PKR", "").strip()
        if not cleaned:
            return None
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _categorize_transaction(
    *,
    table_type: str,
    description: str,
    party: str | None,
    debit: Decimal,
    credit: Decimal,
    account_code: str | None,
) -> tuple[str, float]:
    """Returns (category, confidence_score)."""
    tt = (table_type or "").lower()
    desc = (description or "").lower()

    if "bank" in tt or "cash" in tt:
        return "cash_and_bank", 0.95
    if "sales" in tt or "receivable" in tt or "invoice" in tt:
        return "revenue", 0.90
    if "purchase" in tt or "payable" in tt:
        cat = "cost_of_sales" if ("goods" in desc or "raw" in desc) else "operating_expense"
        return cat, 0.85
    if "payroll" in tt or "salary" in desc or "wage" in desc:
        return "payroll", 0.92
    if "asset" in tt or "ppe" in tt or "depreciation" in desc:
        return "fixed_assets", 0.90
    if "inventory" in tt or "stock" in tt:
        return "inventory", 0.90

    if any(w in desc for w in ("sales", "revenue", "consulting fee", "subscription")):
        return "revenue", 0.80
    if any(w in desc for w in ("rent", "utility", "electricity", "software", "travel", "legal")):
        return "operating_expense", 0.80
    if any(w in desc for w in ("salary", "payroll", "allowance", "provident fund")):
        return "payroll", 0.85
    if any(w in desc for w in ("tax", "vat", "gst", "withholding")):
        return "tax", 0.80

    if account_code:
        first_digit = str(account_code).strip()[:1]
        code_map = {
            "1": "assets",
            "2": "liabilities",
            "3": "equity",
            "4": "revenue",
            "5": "operating_expense",
            "6": "operating_expense",
        }
        if first_digit in code_map:
            return code_map[first_digit], 0.75

    return "other", 0.45


def normalize_records_node(state: IntakePreparationGraphState) -> dict[str, Any]:
    """Step 1: Normalize centrally extracted rows into a consistent accounting structure."""
    raw_rows = state.get("raw_rows", [])
    normalized_records: list[dict[str, Any]] = []

    for item in raw_rows:
        norm = item.get("normalized") or {}
        flags = item.get("flags") or {}
        tx_id = item["transaction_id"]

        date_val = norm.get("date") or norm.get("value_date")
        amount_val = norm.get("amount")
        debit_val = norm.get("debit")
        credit_val = norm.get("credit")
        withdrawal_val = norm.get("withdrawal")
        deposit_val = norm.get("deposit")
        tax_val = (
            norm.get("tax_amount")
            or norm.get("tax")
            or norm.get("vat")
            or norm.get("gst")
            or norm.get("sales_tax")
        )
        ref_val = norm.get("reference") or norm.get("invoice_number") or norm.get("cheque_number")
        party_val = norm.get("party") or norm.get("vendor") or norm.get("customer")
        desc_val = str(norm.get("description") or norm.get("narration") or "").strip()
        account_code = norm.get("account_code")
        account_name = norm.get("account_name")

        debit = _to_decimal(debit_val or withdrawal_val)
        credit = _to_decimal(credit_val or deposit_val)
        amount = _to_decimal(amount_val)
        extracted_tax = _to_optional_decimal(tax_val)

        if amount == Decimal(0):
            if debit > Decimal(0):
                amount = debit
            elif credit > Decimal(0):
                amount = credit

        normalized_records.append(
            {
                "transaction_id": tx_id,
                "source_document_id": item["source_document_id"],
                "source_table_id": item["source_table_id"],
                "source_row_index": item["row_index"],
                "table_name": item.get("table_name", ""),
                "table_type": item.get("table_type", "unknown"),
                "document_name": item.get("document_name"),
                "date": str(date_val) if date_val is not None else None,
                "reference": str(ref_val) if ref_val is not None else None,
                "party": str(party_val) if party_val is not None else None,
                "description": desc_val,
                "debit": str(debit),
                "credit": str(credit),
                "extracted_tax_amount": str(extracted_tax) if extracted_tax is not None else None,
                "amount": str(amount),
                "raw_account_code": str(account_code) if account_code else None,
                "raw_account_name": str(account_name) if account_name else None,
                "raw_flags": flags,
                "original_extracted_data": norm,
            }
        )

    return {"normalized_records": normalized_records}


def categorize_and_map_coa_node(state: IntakePreparationGraphState) -> dict[str, Any]:
    """Step 2: Categorize transactions and suggest mappings ONLY from existing company Chart of Accounts."""
    records = state.get("normalized_records", [])
    existing_mappings = state.get("existing_mappings", {})
    categorized_summary: dict[str, list[dict[str, Any]]] = defaultdict(list)
    coa_mappings: dict[str, Any] = {}

    updated_records: list[dict[str, Any]] = []

    for rec in records:
        debit = _to_decimal(rec["debit"])
        credit = _to_decimal(rec["credit"])
        raw_code = rec.get("raw_account_code")
        raw_name = rec.get("raw_account_name")

        category, cat_confidence = _categorize_transaction(
            table_type=rec.get("table_type", "unknown"),
            description=rec.get("description", ""),
            party=rec.get("party"),
            debit=debit,
            credit=credit,
            account_code=raw_code,
        )

        # Strict CoA rule: only suggest from existing company AccountMapping records
        suggested_code: str | None = None
        suggested_name: str | None = None
        is_unmapped = True

        if raw_code and raw_code in existing_mappings:
            m = existing_mappings[raw_code]
            suggested_code = m["account_code"]
            suggested_name = m["account_name"]
            is_unmapped = False
        else:
            # Try matching by category or account_name within existing company CoA
            for m in existing_mappings.values():
                m_cat = (m.get("category") or "").lower().replace(" ", "_")
                m_name = (m.get("account_name") or "").lower()
                if raw_name and raw_name.lower() in m_name:
                    suggested_code = m["account_code"]
                    suggested_name = m["account_name"]
                    is_unmapped = False
                    break
                if category != "other" and category in m_cat:
                    suggested_code = m["account_code"]
                    suggested_name = m["account_name"]
                    is_unmapped = False
                    break

        if raw_code and not is_unmapped:
            coa_mappings[raw_code] = {
                "account_code": suggested_code,
                "account_name": suggested_name,
                "is_unmapped": False,
            }

        rec_copy = dict(rec)
        rec_copy["accounting_category"] = category
        rec_copy["category_confidence"] = cat_confidence
        rec_copy["suggested_account_code"] = suggested_code
        rec_copy["suggested_account_name"] = suggested_name
        rec_copy["is_unmapped"] = is_unmapped
        # Backward-compat keys for AccountingIntakeRecord.standardized_records
        rec_copy["account_code"] = suggested_code or raw_code or ""
        rec_copy["account_name"] = suggested_name or raw_name or ""

        updated_records.append(rec_copy)
        categorized_summary[category].append(
            {"transaction_id": rec["transaction_id"], "amount": rec["amount"], "ref": rec.get("reference")}
        )

    return {
        "normalized_records": updated_records,
        "categorized_summary": dict(categorized_summary),
        "coa_mappings": coa_mappings,
    }


def check_completeness_and_duplicates_node(state: IntakePreparationGraphState) -> dict[str, Any]:
    """Step 3: Identify missing fields, uncertainty indicators, and potential duplicate source records."""
    records = state.get("normalized_records", [])
    period_start_str = state.get("period_start")
    period_end_str = state.get("period_end")
    period_start = date.fromisoformat(period_start_str) if period_start_str else None
    period_end = date.fromisoformat(period_end_str) if period_end_str else None

    completeness_issues: list[dict[str, Any]] = []
    duplicate_candidates: list[dict[str, Any]] = []
    exceptions: list[dict[str, Any]] = []

    seen_refs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen_date_amount_party: dict[tuple[str, str, str], list[str]] = defaultdict(list)

    for rec in records:
        tx_id = rec["transaction_id"]
        date_val = rec.get("date")
        amount = _to_decimal(rec["amount"])
        debit = _to_decimal(rec["debit"])
        credit = _to_decimal(rec["credit"])
        ref_val = rec.get("reference")
        party_val = rec.get("party")
        desc_val = rec.get("description", "")
        tbl_type = rec.get("table_type", "unknown")
        tbl_name = rec.get("table_name", "")

        missing_flags: list[dict[str, Any]] = []
        uncertainty_flags: list[dict[str, Any]] = []

        if not date_val:
            issue = {
                "transaction_id": tx_id,
                "issue": "missing_transaction_date",
                "severity": "warning",
                "details": f"Row {rec.get('source_row_index')} in {tbl_name} has no valid transaction date.",
            }
            completeness_issues.append(issue)
            missing_flags.append(issue)
        elif period_start and period_end:
            try:
                parsed_d = date.fromisoformat(str(date_val))
                if not (period_start <= parsed_d <= period_end):
                    exc_item = {
                        "transaction_id": tx_id,
                        "code": "out_of_period_transaction",
                        "severity": "warning",
                        "message": f"Transaction date {date_val} is outside period {period_start} to {period_end}.",
                    }
                    exceptions.append(exc_item)
                    uncertainty_flags.append(exc_item)
            except ValueError:
                exc_item = {
                    "transaction_id": tx_id,
                    "code": "invalid_date_format",
                    "severity": "warning",
                    "message": f"Unrecognized date format '{date_val}'.",
                }
                exceptions.append(exc_item)
                uncertainty_flags.append(exc_item)

        if amount == Decimal(0) and debit == Decimal(0) and credit == Decimal(0):
            issue = {
                "transaction_id": tx_id,
                "issue": "missing_or_zero_amount",
                "severity": "info",
                "details": f"Row {rec.get('source_row_index')} in {tbl_name} has zero or missing monetary values.",
            }
            completeness_issues.append(issue)
            missing_flags.append(issue)

        if not desc_val:
            issue = {
                "transaction_id": tx_id,
                "issue": "missing_description",
                "severity": "info",
                "details": f"Row {rec.get('source_row_index')} in {tbl_name} has no description/narration.",
            }
            completeness_issues.append(issue)
            missing_flags.append(issue)

        if amount > Decimal(10000) and not ref_val and tbl_type in ("sales_ledger", "purchase_ledger", "invoices"):
            issue = {
                "transaction_id": tx_id,
                "issue": "missing_supporting_reference",
                "severity": "warning",
                "details": f"Transaction for {amount} in {tbl_name} lacks invoice/voucher reference.",
            }
            completeness_issues.append(issue)
            missing_flags.append(issue)

        if amount < Decimal(0) or debit < Decimal(0) or credit < Decimal(0):
            exc_item = {
                "transaction_id": tx_id,
                "code": "negative_transaction_amount",
                "severity": "warning",
                "message": f"Negative amount detected: {amount}. May indicate inverted debit/credit signs.",
            }
            exceptions.append(exc_item)
            uncertainty_flags.append(exc_item)

        if rec.get("accounting_category") == "other" or rec.get("category_confidence", 1.0) < 0.6:
            exc_item = {
                "transaction_id": tx_id,
                "code": "low_confidence_or_unclassified",
                "severity": "warning",
                "message": "Transaction category is ambiguous or unclassified.",
            }
            exceptions.append(exc_item)
            uncertainty_flags.append(exc_item)

        if rec.get("is_unmapped"):
            exc_item = {
                "transaction_id": tx_id,
                "code": "unmapped_account_code",
                "severity": "info",
                "message": f"Account '{rec.get('raw_account_code') or rec.get('raw_account_name') or 'Unspecified'}' requires COA mapping confirmation.",
            }
            exceptions.append(exc_item)
            uncertainty_flags.append(exc_item)

        # Track duplicate candidates
        if ref_val and len(str(ref_val).strip()) >= 3:
            ref_key = str(ref_val).strip().lower()
            seen_refs[ref_key].append(
                {"transaction_id": tx_id, "amount": str(amount), "party": party_val, "table": tbl_name}
            )

        if date_val and amount > Decimal(0) and party_val:
            triplet_key = (str(date_val), str(amount), str(party_val).strip().lower())
            seen_date_amount_party[triplet_key].append(tx_id)

        rec["missing_info_flags"] = missing_flags
        rec["uncertainty_indicators"] = uncertainty_flags
        rec["duplicate_suspicion"] = {"is_duplicate": False}

    # Mark duplicate suspicions on records
    tx_to_dup: dict[str, dict[str, Any]] = {}
    for ref_key, matches in seen_refs.items():
        if len(matches) > 1:
            tx_ids = [m["transaction_id"] for m in matches]
            dup_entry = {
                "type": "duplicate_reference",
                "reference": ref_key,
                "count": len(matches),
                "transactions": tx_ids,
                "details": f"Reference '{ref_key}' appears in {len(matches)} separate records.",
            }
            duplicate_candidates.append(dup_entry)
            for tid in tx_ids:
                tx_to_dup[tid] = {
                    "is_duplicate": True,
                    "type": "duplicate_reference",
                    "matched_transaction_ids": [t for t in tx_ids if t != tid],
                    "details": dup_entry["details"],
                }

    for (d_val, a_val, p_val), tx_list in seen_date_amount_party.items():
        if len(tx_list) > 1:
            dup_entry = {
                "type": "identical_date_amount_party",
                "date": d_val,
                "amount": a_val,
                "party": p_val,
                "count": len(tx_list),
                "transactions": tx_list,
                "details": f"Identical date ({d_val}), amount ({a_val}), and party ({p_val}) repeated {len(tx_list)} times.",
            }
            duplicate_candidates.append(dup_entry)
            for tid in tx_list:
                if tid not in tx_to_dup:
                    tx_to_dup[tid] = {
                        "is_duplicate": True,
                        "type": "identical_date_amount_party",
                        "matched_transaction_ids": [t for t in tx_list if t != tid],
                        "details": dup_entry["details"],
                    }

    for rec in records:
        tid = rec["transaction_id"]
        if tid in tx_to_dup:
            rec["duplicate_suspicion"] = tx_to_dup[tid]

        has_issues = bool(
            rec["missing_info_flags"]
            or rec["uncertainty_indicators"]
            or rec["duplicate_suspicion"].get("is_duplicate")
            or rec.get("is_unmapped")
        )
        rec["preparation_status"] = "needs_review" if has_issues else "ready_for_approval"

    return {
        "normalized_records": records,
        "completeness_issues": completeness_issues,
        "duplicate_candidates": duplicate_candidates,
        "exceptions": exceptions,
    }


def create_intake_preparation_graph() -> Any:
    """Builds and compiles the LangGraph workflow for Accounting Agent 1."""
    builder = StateGraph(IntakePreparationGraphState)
    builder.add_node("normalize_records", normalize_records_node)
    builder.add_node("categorize_and_map_coa", categorize_and_map_coa_node)
    builder.add_node("check_completeness_and_duplicates", check_completeness_and_duplicates_node)

    builder.add_edge(START, "normalize_records")
    builder.add_edge("normalize_records", "categorize_and_map_coa")
    builder.add_edge("categorize_and_map_coa", "check_completeness_and_duplicates")
    builder.add_edge("check_completeness_and_duplicates", END)

    return builder.compile()
