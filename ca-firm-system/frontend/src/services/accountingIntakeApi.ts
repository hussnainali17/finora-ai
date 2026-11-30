/**
 * Accounting Intake & Preparation API service (Accounting Agent 1).
 * Consumes centrally extracted data prepared by Agent 1 and manages
 * CA review, corrections, approvals, and handoff to Agent 2.
 */

import { http } from './http';
import type {
  AccountingIntakeDashboard,
  AccountingPreparationRecord,
  AccountingPreparationRecordListOut,
  ChartOfAccountItem,
  HandoffToAgent2Out,
  IntakePreparationRunOut,
  SourceDocumentContext,
} from '../types/accounting_intake';

function intakeBase(clientId: string, periodId: string): string {
  return `/clients/${clientId}/periods/${periodId}/accounting/intake`;
}

export async function getIntakeDashboard(
  clientId: string,
  periodId: string,
): Promise<AccountingIntakeDashboard> {
  return http.get<AccountingIntakeDashboard>(`${intakeBase(clientId, periodId)}/dashboard`);
}

export async function triggerIntakePreparation(
  clientId: string,
  periodId: string,
  notes?: string,
): Promise<IntakePreparationRunOut> {
  return http.post<IntakePreparationRunOut>(`${intakeBase(clientId, periodId)}/prepare`, {
    notes: notes ?? null,
  });
}

export async function listPreparationRecords(
  clientId: string,
  periodId: string,
  params: {
    status?: string;
    category?: string;
    exceptions_only?: boolean;
    limit?: number;
    offset?: number;
  } = {},
): Promise<AccountingPreparationRecordListOut> {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== '') qs.set(k, String(v));
  });
  const query = qs.toString() ? `?${qs}` : '';
  return http.get<AccountingPreparationRecordListOut>(
    `${intakeBase(clientId, periodId)}/records${query}`,
  );
}

export async function getSourceDocumentContext(
  clientId: string,
  periodId: string,
  recordId: string,
): Promise<SourceDocumentContext> {
  return http.get<SourceDocumentContext>(
    `${intakeBase(clientId, periodId)}/records/${recordId}/source-context`,
  );
}

export async function listClientChartOfAccounts(
  clientId: string,
  periodId: string,
): Promise<ChartOfAccountItem[]> {
  return http.get<ChartOfAccountItem[]>(
    `${intakeBase(clientId, periodId)}/chart-of-accounts`,
  );
}

export async function correctCategory(
  clientId: string,
  periodId: string,
  recordId: string,
  approved_category: string,
  note?: string,
): Promise<AccountingPreparationRecord> {
  return http.patch<AccountingPreparationRecord>(
    `${intakeBase(clientId, periodId)}/records/${recordId}/category`,
    { approved_category, note: note ?? null },
  );
}

export async function correctCoAMapping(
  clientId: string,
  periodId: string,
  recordId: string,
  approved_account_code: string,
  note?: string,
): Promise<AccountingPreparationRecord> {
  return http.patch<AccountingPreparationRecord>(
    `${intakeBase(clientId, periodId)}/records/${recordId}/coa-mapping`,
    { approved_account_code, note: note ?? null },
  );
}

export async function resolveException(
  clientId: string,
  periodId: string,
  recordId: string,
  payload: {
    transaction_date?: string | null;
    reference?: string | null;
    party?: string | null;
    description?: string | null;
    debit_amount?: string | number | null;
    credit_amount?: string | number | null;
    extracted_tax_amount?: string | number | null;
    approved_category?: string | null;
    approved_account_code?: string | null;
    dismiss_duplicate?: boolean;
    resolution_notes?: string | null;
    mark_ready_for_approval?: boolean;
  },
): Promise<AccountingPreparationRecord> {
  return http.patch<AccountingPreparationRecord>(
    `${intakeBase(clientId, periodId)}/records/${recordId}/resolve`,
    payload,
  );
}

export async function approvePreparationRecords(
  clientId: string,
  periodId: string,
  payload: {
    record_ids?: string[];
    approve_all_ready?: boolean;
    notes?: string;
  },
): Promise<AccountingPreparationRecord[]> {
  return http.post<AccountingPreparationRecord[]>(
    `${intakeBase(clientId, periodId)}/approve`,
    payload,
  );
}

export async function handoffToAgent2(
  clientId: string,
  periodId: string,
  payload: {
    record_ids?: string[];
    submit_all_approved?: boolean;
    notes?: string;
  } = { submit_all_approved: true },
): Promise<HandoffToAgent2Out> {
  return http.post<HandoffToAgent2Out>(
    `${intakeBase(clientId, periodId)}/handoff`,
    payload,
  );
}

export async function resetIntakePreparation(
  clientId: string,
  periodId: string,
): Promise<{
  deleted_preparation_records: number;
  deleted_intake_batches: number;
  message: string;
}> {
  return http.delete(`${intakeBase(clientId, periodId)}/reset`);
}
