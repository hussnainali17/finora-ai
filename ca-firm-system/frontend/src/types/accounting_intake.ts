export type PreparationStatus =
  | 'awaiting_preparation'
  | 'in_preparation'
  | 'needs_review'
  | 'ready_for_approval'
  | 'approved'
  | 'sent_to_agent_2'
  | 'processing'
  | 'failed';

export const ACCOUNTING_CATEGORIES = [
  'revenue',
  'cost_of_sales',
  'operating_expense',
  'payroll',
  'cash_and_bank',
  'fixed_assets',
  'inventory',
  'assets',
  'liabilities',
  'equity',
  'tax',
  'other',
] as const;

export const PREPARATION_STATUS_LABELS: Record<PreparationStatus, string> = {
  awaiting_preparation: 'Awaiting Preparation',
  in_preparation: 'In Preparation',
  needs_review: 'Needs Review',
  ready_for_approval: 'Ready for Approval',
  approved: 'Approved',
  sent_to_agent_2: 'Sent to Agent 2',
  processing: 'Processing (Agent 2)',
  failed: 'Failed',
};

export interface AccountingPreparationRecord {
  id: string;
  intake_record_id: string;
  firm_id: string;
  client_id: string;
  period_id: string;
  source_document_id: string;
  source_table_id?: string | null;
  source_row_index?: number | null;
  transaction_id: string;
  document_type: string;
  document_name?: string | null;
  transaction_date?: string | null;
  reference?: string | null;
  party?: string | null;
  description: string;
  debit_amount: string;
  credit_amount: string;
  extracted_tax_amount?: string | null;
  amount: string;
  suggested_category?: string | null;
  approved_category?: string | null;
  suggested_account_code?: string | null;
  suggested_account_name?: string | null;
  approved_account_code?: string | null;
  approved_account_name?: string | null;
  confidence_score: number;
  uncertainty_indicators: Array<Record<string, unknown>>;
  missing_info_flags: Array<Record<string, unknown>>;
  duplicate_suspicion: {
    is_duplicate?: boolean;
    type?: string;
    matched_transaction_ids?: string[];
    details?: string;
    dismissed_by?: string;
  };
  preparation_status: PreparationStatus;
  original_extracted_data: Record<string, unknown>;
  correction_history: Array<{
    action: string;
    from?: string | null;
    to?: string | null;
    to_name?: string | null;
    actor_id?: string;
    actor_email?: string;
    timestamp: string;
    note?: string | null;
    changes?: Record<string, unknown>;
  }>;
  resolution_notes?: string | null;
  approved_by?: string | null;
  approved_at?: string | null;
  handoff_batch_id?: string | null;
  handoff_at?: string | null;
  sent_to_agent_2_run_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AccountingPreparationRecordListOut {
  items: AccountingPreparationRecord[];
  total: number;
}

export interface AccountingIntakeDashboard {
  firm_id: string;
  client_id: string;
  period_id: string;
  latest_intake_id?: string | null;
  latest_intake_status?: string | null;
  latest_prepared_at?: string | null;
  total_source_documents: number;
  total_extracted_transactions: number;
  awaiting_preparation_count: number;
  awaiting_categorization_count: number;
  awaiting_account_mapping_count: number;
  missing_info_count: number;
  potential_duplicates_count: number;
  needs_review_count: number;
  ready_for_approval_count: number;
  approved_count: number;
  sent_to_agent_2_count: number;
  processing_count: number;
  failed_count: number;
}

export interface IntakePreparationRunOut {
  intake_record_id: string;
  status: string;
  transactions_count: number;
  duplicates_count: number;
  unmapped_count: number;
  exceptions_count: number;
  categorized_summary: Record<string, { count: number; total_amount: string }>;
  ready_for_approval_count: number;
  needs_review_count: number;
}

export interface ChartOfAccountItem {
  id: string;
  account_code: string;
  account_name: string;
  statement_type: string;
  category: string;
  sub_category?: string | null;
  is_debit_balance: boolean;
}

export interface SourceDocumentContext {
  document_id: string;
  original_filename: string;
  category: string;
  detected_category?: string | null;
  status: string;
  table_id?: string | null;
  table_name?: string | null;
  table_type?: string | null;
  row_index?: number | null;
  raw_row: Record<string, unknown>;
  normalized_row: Record<string, unknown>;
}

export interface HandoffToAgent2Out {
  handoff_batch_id: string;
  submitted_count: number;
  review_run_id: string;
  status: string;
  message: string;
}
