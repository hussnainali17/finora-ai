"""Deterministic cross-module (accounting <-> taxation) tie-out. Pure functions, no I/O.

The arithmetic is exactly what the complete workflow always did: accounting net profit against the
profit before tax on the IRIS return draft (field ``7005``), tolerance PKR 1.00.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

TIE_OUT_TOLERANCE = 1.0
PBT_FIELD = "7005"
TAXABLE_INCOME_FIELD = "7008"
GROSS_TAX_FIELD = "7013"
NET_TAX_PAYABLE_FIELD = "7017"


def tie_out(
    accounting_summary: dict[str, Any] | None,
    return_fields: dict[str, Any] | None,
    *,
    accounting_version: int | None,
) -> dict[str, Any]:
    """Compares accounting net profit with the tax return's profit before tax."""
    accounting_profit = float((accounting_summary or {}).get("net_profit", 0.0))
    tax_pbt = float((return_fields or {}).get(PBT_FIELD, 0.0))
    difference = round(accounting_profit - tax_pbt, 2)
    return {
        "accounting_net_profit": accounting_profit,
        "taxation_pbt": tax_pbt,
        "difference": difference,
        "statements_tied_to_tax": abs(difference) <= TIE_OUT_TOLERANCE,
        "accounting_version": accounting_version,
        "validation_timestamp": datetime.now(UTC).isoformat(),
    }


def consolidate(
    *,
    client_name: str,
    period_label: str,
    accounting_summary: dict[str, Any] | None,
    return_fields: dict[str, Any] | None,
    tied: bool,
) -> dict[str, Any]:
    """The consolidated multi-module deliverable shown at the final CA sign-off."""
    fields = return_fields or {}
    return {
        "client_name": client_name,
        "period_label": period_label,
        "accounting_summary": accounting_summary or {},
        "taxation_summary": {
            "taxable_income": fields.get(TAXABLE_INCOME_FIELD, 0.0),
            "gross_tax_liability": fields.get(GROSS_TAX_FIELD, 0.0),
            "net_tax_payable": fields.get(NET_TAX_PAYABLE_FIELD, 0.0),
        },
        "cross_module_status": "verified" if tied else "variance_flagged",
        "ready_for_final_signoff": tied,
    }
