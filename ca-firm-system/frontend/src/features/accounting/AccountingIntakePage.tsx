import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Checkbox,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  Drawer,
  FormControl,
  FormControlLabel,
  Grid,
  IconButton,
  InputLabel,
  MenuItem,
  Paper,
  Select,
  Stack,
  Tab,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Tabs,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import {
  AutoAwesome as PrepareIcon,
  CheckCircle as ApproveIcon,
  Close as CloseIcon,
  DeleteOutline as ResetIcon,
  FactCheck as FactCheckIcon,
  History as HistoryIcon,
  PlayArrow as HandoffIcon,
  Refresh as RefreshIcon,
  Visibility as InspectIcon,
  WarningAmber as WarningIcon,
} from '@mui/icons-material';
import { useNavigate, useParams } from 'react-router-dom';
import {
  approvePreparationRecords,
  correctCategory,
  correctCoAMapping,
  getIntakeDashboard,
  getSourceDocumentContext,
  handoffToAgent2,
  listClientChartOfAccounts,
  listPreparationRecords,
  resetIntakePreparation,
  resolveException,
  triggerIntakePreparation,
} from '../../services/accountingIntakeApi';
import type {
  AccountingIntakeDashboard,
  AccountingPreparationRecord,
  ChartOfAccountItem,
  PreparationStatus,
  SourceDocumentContext,
} from '../../types/accounting_intake';
import {
  ACCOUNTING_CATEGORIES,
  PREPARATION_STATUS_LABELS,
} from '../../types/accounting_intake';
import { useWorkspace } from '../workspace/WorkspaceContext';

const STATUS_CHIP_COLOR: Record<
  PreparationStatus,
  'default' | 'info' | 'warning' | 'success' | 'primary' | 'secondary' | 'error'
> = {
  awaiting_preparation: 'default',
  in_preparation: 'info',
  needs_review: 'warning',
  ready_for_approval: 'primary',
  approved: 'success',
  sent_to_agent_2: 'secondary',
  processing: 'info',
  failed: 'error',
};

export const AccountingIntakePage: React.FC = () => {
  const { clientId: paramClientId, periodId: paramPeriodId } = useParams<{
    clientId: string;
    periodId: string;
  }>();
  const navigate = useNavigate();
  const { activeClient, activePeriod, syncFromParams } = useWorkspace();

  const clientId = paramClientId || activeClient?.id || '';
  const periodId = paramPeriodId || activePeriod?.id || '';

  const [tabIndex, setTabIndex] = useState<number>(0);
  const [dashboard, setDashboard] = useState<AccountingIntakeDashboard | null>(null);
  const [records, setRecords] = useState<AccountingPreparationRecord[]>([]);
  const [coaList, setCoaList] = useState<ChartOfAccountItem[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [runningPrep, setRunningPrep] = useState<boolean>(false);
  const [resetting, setResetting] = useState<boolean>(false);
  const [resetConfirmOpen, setResetConfirmOpen] = useState<boolean>(false);
  const [submittingHandoff, setSubmittingHandoff] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Filters
  const [statusFilter, setStatusFilter] = useState<string>('');
  const [selectedIds, setSelectedIds] = useState<string[]>([]);

  // Source Document Inspector Drawer
  const [inspectOpen, setInspectOpen] = useState<boolean>(false);
  const [inspectRecord, setInspectRecord] = useState<AccountingPreparationRecord | null>(null);
  const [sourceCtx, setSourceCtx] = useState<SourceDocumentContext | null>(null);
  const [loadingCtx, setLoadingCtx] = useState<boolean>(false);

  // Exception Resolution Dialog
  const [resolveOpen, setResolveOpen] = useState<boolean>(false);
  const [resolveTarget, setResolveTarget] = useState<AccountingPreparationRecord | null>(null);
  const [resDate, setResDate] = useState<string>('');
  const [resRef, setResRef] = useState<string>('');
  const [resParty, setResParty] = useState<string>('');
  const [resDesc, setResDesc] = useState<string>('');
  const [resCategory, setResCategory] = useState<string>('');
  const [resCoa, setResCoa] = useState<string>('');
  const [resDismissDup, setResDismissDup] = useState<boolean>(false);
  const [resNotes, setResNotes] = useState<string>('');

  const loadAll = useCallback(async () => {
    if (!clientId || !periodId) return;
    setLoading(true);
    setError(null);
    try {
      const [dash, recs, coas] = await Promise.all([
        getIntakeDashboard(clientId, periodId),
        listPreparationRecords(clientId, periodId, { limit: 500 }),
        listClientChartOfAccounts(clientId, periodId),
      ]);
      setDashboard(dash);
      setRecords(recs.items);
      setCoaList(coas);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to load intake & preparation workspace.');
    } finally {
      setLoading(false);
    }
  }, [clientId, periodId]);

  useEffect(() => {
    if (paramClientId) {
      void syncFromParams(paramClientId, paramPeriodId);
    }
  }, [paramClientId, paramPeriodId, syncFromParams]);

  useEffect(() => {
    setRecords([]);
    setDashboard(null);
    setSelectedIds([]);
    void loadAll();
  }, [loadAll]);

  const handleRunPreparation = async () => {
    if (!clientId || !periodId) return;
    setRunningPrep(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const res = await triggerIntakePreparation(clientId, periodId);
      setSuccessMsg(
        `Agent 1 prepared ${res.transactions_count} transactions (${res.ready_for_approval_count} ready for approval, ${res.needs_review_count} needing review).`,
      );
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to run Agent 1 intake & preparation.');
    } finally {
      setRunningPrep(false);
    }
  };

  const handleResetPreparation = async () => {
    if (!clientId || !periodId) return;
    setResetting(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const res = await resetIntakePreparation(clientId, periodId);
      setResetConfirmOpen(false);
      setSelectedIds([]);
      setSuccessMsg(res.message);
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to reset Agent 1 work.');
    } finally {
      setResetting(false);
    }
  };

  const handleInspectSource = async (rec: AccountingPreparationRecord) => {
    setInspectRecord(rec);
    setInspectOpen(true);
    setLoadingCtx(true);
    setSourceCtx(null);
    try {
      const ctx = await getSourceDocumentContext(clientId, periodId, rec.id);
      setSourceCtx(ctx);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Could not load source document context.');
    } finally {
      setLoadingCtx(false);
    }
  };

  const handleCategoryChange = async (recordId: string, newCategory: string) => {
    try {
      setError(null);
      const updated = await correctCategory(clientId, periodId, recordId, newCategory);
      setRecords((prev) => prev.map((r) => (r.id === recordId ? updated : r)));
      setSuccessMsg(`Updated category to "${newCategory}". Original suggestion preserved.`);
      const dash = await getIntakeDashboard(clientId, periodId);
      setDashboard(dash);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to update category.');
    }
  };

  const handleCoaChange = async (recordId: string, accountCode: string) => {
    try {
      setError(null);
      const updated = await correctCoAMapping(clientId, periodId, recordId, accountCode);
      setRecords((prev) => prev.map((r) => (r.id === recordId ? updated : r)));
      setSuccessMsg(`Mapped to existing Chart of Accounts code ${accountCode}.`);
      const dash = await getIntakeDashboard(clientId, periodId);
      setDashboard(dash);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to update Chart of Accounts mapping.');
    }
  };

  const openResolveDialog = (rec: AccountingPreparationRecord) => {
    setResolveTarget(rec);
    setResDate(rec.transaction_date || '');
    setResRef(rec.reference || '');
    setResParty(rec.party || '');
    setResDesc(rec.description || '');
    setResCategory(rec.approved_category || rec.suggested_category || '');
    setResCoa(rec.approved_account_code || rec.suggested_account_code || '');
    setResDismissDup(false);
    setResNotes(rec.resolution_notes || '');
    setResolveOpen(true);
  };

  const handleSaveResolution = async () => {
    if (!resolveTarget) return;
    try {
      setError(null);
      const updated = await resolveException(clientId, periodId, resolveTarget.id, {
        transaction_date: resDate || null,
        reference: resRef || null,
        party: resParty || null,
        description: resDesc || null,
        approved_category: resCategory || null,
        approved_account_code: resCoa || null,
        dismiss_duplicate: resDismissDup,
        resolution_notes: resNotes || null,
        mark_ready_for_approval: true,
      });
      setRecords((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setResolveOpen(false);
      setSuccessMsg(`Resolved exception for ${updated.transaction_id}.`);
      const dash = await getIntakeDashboard(clientId, periodId);
      setDashboard(dash);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to resolve exception.');
    }
  };

  const handleApproveSelected = async (approveAllReady: boolean) => {
    try {
      setError(null);
      const updatedList = await approvePreparationRecords(clientId, periodId, {
        record_ids: approveAllReady ? [] : selectedIds,
        approve_all_ready: approveAllReady,
      });
      setSelectedIds([]);
      setSuccessMsg(`Approved ${updatedList.length} preparation record(s) for Agent 2 handoff.`);
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to approve preparation records.');
    }
  };

  const handleHandoffToAgent2 = async () => {
    try {
      setSubmittingHandoff(true);
      setError(null);
      const res = await handoffToAgent2(clientId, periodId, { submit_all_approved: true });
      setSuccessMsg(res.message);
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to submit approved records to Agent 2.');
    } finally {
      setSubmittingHandoff(false);
    }
  };

  const exceptionRecords = useMemo(
    () =>
      records.filter(
        (r) =>
          r.preparation_status === 'needs_review' ||
          r.missing_info_flags.length > 0 ||
          r.uncertainty_indicators.length > 0 ||
          Boolean(r.duplicate_suspicion?.is_duplicate) ||
          (!r.approved_account_code && !r.suggested_account_code),
      ),
    [records],
  );

  const preparedRecords = useMemo(
    () =>
      records.filter((r) =>
        ['ready_for_approval', 'approved', 'sent_to_agent_2', 'processing'].includes(
          r.preparation_status,
        ),
      ),
    [records],
  );

  const filteredRecords = useMemo(() => {
    if (!statusFilter) return records;
    return records.filter((r) => r.preparation_status === statusFilter);
  }, [records, statusFilter]);

  if (!clientId || !periodId) {
    return (
      <Box sx={{ p: 3 }}>
        <Alert severity="warning">
          Please select an active client company and accounting period to open Accounting Intake &amp; Preparation.
        </Alert>
      </Box>
    );
  }

  return (
    <Box sx={{ p: 3, maxWidth: 1500, mx: 'auto' }}>
      {/* Header */}
      <Stack
        direction={{ xs: 'column', md: 'row' }}
        justifyContent="space-between"
        alignItems={{ md: 'center' }}
        spacing={2}
        sx={{ mb: 3 }}
      >
        <Box>
          <Stack direction="row" spacing={1.5} alignItems="center">
            <Typography variant="h5" fontWeight={700} sx={{ color: '#0f172a' }}>
              Accounting Intake &amp; Preparation Workspace
            </Typography>
            <Chip label="Accounting Agent 1" color="primary" size="small" />
            {activeClient && (
              <Chip
                label={`${activeClient.name}${activePeriod ? ` • ${activePeriod.label}` : ''}`}
                color="info"
                variant="outlined"
                size="small"
              />
            )}
          </Stack>
          <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
            Consumes centrally extracted documents from Central Document Intelligence • Normalizes, categorizes, maps to existing Chart of Accounts, and prepares CA-approved inputs for Agent 2 (Reconciliation).
          </Typography>
        </Box>

        <Stack direction="row" spacing={1.5}>
          <Button
            variant="outlined"
            startIcon={<RefreshIcon />}
            onClick={() => void loadAll()}
            disabled={loading}
          >
            Refresh
          </Button>
          <Button
            variant="outlined"
            color="error"
            startIcon={<ResetIcon />}
            onClick={() => setResetConfirmOpen(true)}
            disabled={resetting || records.length === 0}
          >
            Reset Agent 1 Work
          </Button>
          <Button
            variant="contained"
            startIcon={runningPrep ? <CircularProgress size={16} color="inherit" /> : <PrepareIcon />}
            onClick={() => void handleRunPreparation()}
            disabled={runningPrep}
          >
            {runningPrep ? 'Preparing...' : 'Run Agent 1 Preparation'}
          </Button>
        </Stack>
      </Stack>

      {error && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}
      {successMsg && (
        <Alert severity="success" sx={{ mb: 2 }} onClose={() => setSuccessMsg(null)}>
          {successMsg}
        </Alert>
      )}

      {/* A. Overview Dashboard */}
      <Grid container spacing={2} sx={{ mb: 3 }}>
        {[
          { label: 'Processed Source Docs', value: dashboard?.total_source_documents ?? 0, color: '#0284c7' },
          { label: 'Extracted Transactions', value: dashboard?.total_extracted_transactions ?? 0, color: '#4f46e5' },
          { label: 'Awaiting Preparation', value: dashboard?.awaiting_preparation_count ?? 0, color: '#64748b' },
          { label: 'Awaiting Categorization', value: dashboard?.awaiting_categorization_count ?? 0, color: '#d97706' },
          { label: 'Awaiting CoA Mapping', value: dashboard?.awaiting_account_mapping_count ?? 0, color: '#d97706' },
          { label: 'Missing Info Flags', value: dashboard?.missing_info_count ?? 0, color: '#dc2626' },
          { label: 'Potential Duplicates', value: dashboard?.potential_duplicates_count ?? 0, color: '#dc2626' },
          {
            label: 'Ready / Approved for Agent 2',
            value: `${dashboard?.ready_for_approval_count ?? 0} / ${dashboard?.approved_count ?? 0}`,
            color: '#059669',
          },
        ].map((kpi) => (
          <Grid item xs={6} sm={4} md={3} lg={1.5} key={kpi.label}>
            <Card variant="outlined" sx={{ height: '100%', borderRadius: 2 }}>
              <CardContent sx={{ p: 1.75, '&:last-child': { pb: 1.75 } }}>
                <Typography variant="caption" color="text.secondary" fontWeight={600}>
                  {kpi.label}
                </Typography>
                <Typography variant="h5" fontWeight={700} sx={{ color: kpi.color, mt: 0.5 }}>
                  {kpi.value}
                </Typography>
              </CardContent>
            </Card>
          </Grid>
        ))}
      </Grid>

      {/* Navigation Tabs for Sections B-F */}
      <Paper variant="outlined" sx={{ borderRadius: 2 }}>
        <Tabs
          value={tabIndex}
          onChange={(_, v: number) => setTabIndex(v)}
          variant="scrollable"
          scrollButtons="auto"
          sx={{ borderBottom: 1, borderColor: 'divider', px: 2 }}
        >
          <Tab label={`Transaction Preparation (${records.length})`} />
          <Tab label="Accounting Categorization" />
          <Tab label="Chart of Accounts Mapping" />
          <Tab
            label={`Exceptions & Incomplete (${exceptionRecords.length})`}
            icon={exceptionRecords.length > 0 ? <WarningIcon color="warning" fontSize="small" /> : undefined}
            iconPosition="end"
          />
          <Tab label={`Prepared Records & Handoff (${preparedRecords.length})`} />
        </Tabs>

        {loading ? (
          <Box sx={{ p: 5, display: 'flex', justifyContent: 'center' }}>
            <CircularProgress />
          </Box>
        ) : (
          <Box sx={{ p: 2 }}>
            {/* B. Transaction Preparation */}
            {tabIndex === 0 && (
              <Box>
                <Stack direction="row" justifyContent="space-between" alignItems="center" sx={{ mb: 2 }}>
                  <Typography variant="subtitle1" fontWeight={700}>
                    Prepared Transaction Records
                  </Typography>
                  <FormControl size="small" sx={{ minWidth: 220 }}>
                    <InputLabel>Filter by Status</InputLabel>
                    <Select
                      label="Filter by Status"
                      value={statusFilter}
                      onChange={(e) => setStatusFilter(e.target.value)}
                    >
                      <MenuItem value="">All Statuses</MenuItem>
                      {(Object.keys(PREPARATION_STATUS_LABELS) as PreparationStatus[]).map((st) => (
                        <MenuItem key={st} value={st}>
                          {PREPARATION_STATUS_LABELS[st]}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                </Stack>

                <TableContainer>
                  <Table size="small">
                    <TableHead>
                      <TableRow sx={{ bgcolor: '#f8fafc' }}>
                        <TableCell>Date</TableCell>
                        <TableCell>Source Document</TableCell>
                        <TableCell>Doc Type</TableCell>
                        <TableCell>Description</TableCell>
                        <TableCell align="right">Debit</TableCell>
                        <TableCell align="right">Credit</TableCell>
                        <TableCell align="right">Tax</TableCell>
                        <TableCell>Category</TableCell>
                        <TableCell>CoA Mapping</TableCell>
                        <TableCell>Status</TableCell>
                        <TableCell align="center">Source</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {filteredRecords.length === 0 ? (
                        <TableRow>
                          <TableCell colSpan={11} align="center" sx={{ py: 4 }}>
                            <Typography variant="body2" color="text.secondary">
                              No preparation records found. Run Agent 1 Preparation to process centrally extracted documents.
                            </Typography>
                          </TableCell>
                        </TableRow>
                      ) : (
                        filteredRecords.map((rec) => {
                          const effCat = rec.approved_category || rec.suggested_category || 'other';
                          const effCode = rec.approved_account_code || rec.suggested_account_code;
                          const effName = rec.approved_account_name || rec.suggested_account_name;
                          return (
                            <TableRow key={rec.id} hover>
                              <TableCell>{rec.transaction_date || <Chip label="Missing" size="small" color="warning" />}</TableCell>
                              <TableCell>
                                <Typography variant="body2" fontWeight={600} noWrap sx={{ maxWidth: 160 }}>
                                  {rec.document_name || rec.source_document_id.slice(0, 8)}
                                </Typography>
                              </TableCell>
                              <TableCell>
                                <Chip label={rec.document_type} size="small" variant="outlined" />
                              </TableCell>
                              <TableCell sx={{ maxWidth: 240 }}>
                                <Typography variant="body2" noWrap title={rec.description}>
                                  {rec.description || '—'}
                                </Typography>
                              </TableCell>
                              <TableCell align="right">{rec.debit_amount}</TableCell>
                              <TableCell align="right">{rec.credit_amount}</TableCell>
                              <TableCell align="right">{rec.extracted_tax_amount ?? '—'}</TableCell>
                              <TableCell>
                                <Chip
                                  label={effCat}
                                  size="small"
                                  color={rec.approved_category ? 'primary' : 'default'}
                                  variant={rec.approved_category ? 'filled' : 'outlined'}
                                />
                              </TableCell>
                              <TableCell>
                                {effCode ? (
                                  <Typography variant="caption" fontWeight={600}>
                                    {effCode} — {effName}
                                  </Typography>
                                ) : (
                                  <Chip label="Unmapped" size="small" color="warning" variant="outlined" />
                                )}
                              </TableCell>
                              <TableCell>
                                <Chip
                                  label={PREPARATION_STATUS_LABELS[rec.preparation_status] || rec.preparation_status}
                                  size="small"
                                  color={STATUS_CHIP_COLOR[rec.preparation_status] || 'default'}
                                />
                              </TableCell>
                              <TableCell align="center">
                                <Tooltip title="Inspect Original Source Document & Extracted Data">
                                  <IconButton size="small" onClick={() => void handleInspectSource(rec)}>
                                    <InspectIcon fontSize="small" />
                                  </IconButton>
                                </Tooltip>
                              </TableCell>
                            </TableRow>
                          );
                        })
                      )}
                    </TableBody>
                  </Table>
                </TableContainer>
              </Box>
            )}

            {/* C. Accounting Categorization */}
            {tabIndex === 1 && (
              <Box>
                <Typography variant="subtitle1" fontWeight={700} sx={{ mb: 1 }}>
                  Accounting Categorization Review
                </Typography>
                <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                  Review and correct Agent 1&apos;s suggested transaction categories. Original extracted values and suggestions are always preserved with full correction history.
                </Typography>
                <TableContainer>
                  <Table size="small">
                    <TableHead>
                      <TableRow sx={{ bgcolor: '#f8fafc' }}>
                        <TableCell>TX ID</TableCell>
                        <TableCell>Description</TableCell>
                        <TableCell>Amount</TableCell>
                        <TableCell>Agent 1 Suggestion</TableCell>
                        <TableCell>Confidence</TableCell>
                        <TableCell>CA Approved Category</TableCell>
                        <TableCell>Corrections</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {records.map((rec) => {
                        const locked = rec.preparation_status === 'sent_to_agent_2' || rec.preparation_status === 'processing';
                        return (
                          <TableRow key={rec.id} hover>
                            <TableCell>{rec.transaction_id}</TableCell>
                            <TableCell sx={{ maxWidth: 260 }}>
                              <Typography variant="body2" noWrap>{rec.description || '—'}</Typography>
                            </TableCell>
                            <TableCell>{rec.amount}</TableCell>
                            <TableCell>
                              <Chip label={rec.suggested_category || 'other'} size="small" variant="outlined" />
                            </TableCell>
                            <TableCell>{Math.round((rec.confidence_score ?? 1) * 100)}%</TableCell>
                            <TableCell>
                              <FormControl size="small" sx={{ minWidth: 180 }} disabled={locked}>
                                <Select
                                  value={rec.approved_category || rec.suggested_category || 'other'}
                                  onChange={(e) => void handleCategoryChange(rec.id, e.target.value)}
                                >
                                  {ACCOUNTING_CATEGORIES.map((cat) => (
                                    <MenuItem key={cat} value={cat}>
                                      {cat}
                                    </MenuItem>
                                  ))}
                                </Select>
                              </FormControl>
                            </TableCell>
                            <TableCell>
                              <Chip
                                icon={<HistoryIcon />}
                                label={rec.correction_history.length}
                                size="small"
                                variant="outlined"
                              />
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </Table>
                </TableContainer>
              </Box>
            )}

            {/* D. Chart of Accounts Mapping */}
            {tabIndex === 2 && (
              <Box>
                <Typography variant="subtitle1" fontWeight={700} sx={{ mb: 1 }}>
                  Chart of Accounts Mapping
                </Typography>
                <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                  Mappings are strictly restricted to this client&apos;s existing Chart of Accounts. Agent 1 never invents or auto-creates accounts.
                </Typography>
                {coaList.length === 0 && (
                  <Alert severity="info" sx={{ mb: 2 }}>
                    No Chart of Accounts entries found for this client yet. Configure client Account Mappings in Reporting settings to map transactions.
                  </Alert>
                )}
                <TableContainer>
                  <Table size="small">
                    <TableHead>
                      <TableRow sx={{ bgcolor: '#f8fafc' }}>
                        <TableCell>TX ID</TableCell>
                        <TableCell>Description</TableCell>
                        <TableCell>Category</TableCell>
                        <TableCell>Suggested Account</TableCell>
                        <TableCell>CA Approved Account (Existing CoA)</TableCell>
                        <TableCell>Status</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {records.map((rec) => {
                        const locked = rec.preparation_status === 'sent_to_agent_2' || rec.preparation_status === 'processing';
                        const currentCode = rec.approved_account_code || rec.suggested_account_code || '';
                        return (
                          <TableRow key={rec.id} hover>
                            <TableCell>{rec.transaction_id}</TableCell>
                            <TableCell sx={{ maxWidth: 260 }}>
                              <Typography variant="body2" noWrap>{rec.description || '—'}</Typography>
                            </TableCell>
                            <TableCell>{rec.approved_category || rec.suggested_category || 'other'}</TableCell>
                            <TableCell>
                              {rec.suggested_account_code ? (
                                `${rec.suggested_account_code} — ${rec.suggested_account_name}`
                              ) : (
                                <Chip label="Unmapped" size="small" color="warning" variant="outlined" />
                              )}
                            </TableCell>
                            <TableCell>
                              <FormControl size="small" sx={{ minWidth: 260 }} disabled={locked || coaList.length === 0}>
                                <Select
                                  displayEmpty
                                  value={currentCode}
                                  onChange={(e) => void handleCoaChange(rec.id, e.target.value)}
                                >
                                  <MenuItem value="" disabled>
                                    Select existing account...
                                  </MenuItem>
                                  {coaList.map((coa) => (
                                    <MenuItem key={coa.id} value={coa.account_code}>
                                      {coa.account_code} — {coa.account_name} ({coa.category})
                                    </MenuItem>
                                  ))}
                                </Select>
                              </FormControl>
                            </TableCell>
                            <TableCell>
                              <Chip
                                label={PREPARATION_STATUS_LABELS[rec.preparation_status] || rec.preparation_status}
                                size="small"
                                color={STATUS_CHIP_COLOR[rec.preparation_status] || 'default'}
                              />
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </Table>
                </TableContainer>
              </Box>
            )}

            {/* E. Exceptions and Incomplete Records */}
            {tabIndex === 3 && (
              <Box>
                <Typography variant="subtitle1" fontWeight={700} sx={{ mb: 1 }}>
                  Exceptions, Missing Information &amp; Potential Duplicates
                </Typography>
                <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                  Records flagged for missing fields, low-confidence categorization, unmapped accounts, or duplicate source suspicion. Resolve before approval.
                </Typography>
                <TableContainer>
                  <Table size="small">
                    <TableHead>
                      <TableRow sx={{ bgcolor: '#f8fafc' }}>
                        <TableCell>TX ID</TableCell>
                        <TableCell>Source Document</TableCell>
                        <TableCell>Description</TableCell>
                        <TableCell>Missing Info</TableCell>
                        <TableCell>Uncertainty / Exceptions</TableCell>
                        <TableCell>Duplicate Suspicion</TableCell>
                        <TableCell align="right">Action</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {exceptionRecords.length === 0 ? (
                        <TableRow>
                          <TableCell colSpan={7} align="center" sx={{ py: 4 }}>
                            <Typography variant="body2" color="text.secondary">
                              No unresolved exceptions or incomplete records.
                            </Typography>
                          </TableCell>
                        </TableRow>
                      ) : (
                        exceptionRecords.map((rec) => (
                          <TableRow key={rec.id} hover>
                            <TableCell>{rec.transaction_id}</TableCell>
                            <TableCell>{rec.document_name || rec.source_document_id.slice(0, 8)}</TableCell>
                            <TableCell sx={{ maxWidth: 220 }}>
                              <Typography variant="body2" noWrap>{rec.description || '—'}</Typography>
                            </TableCell>
                            <TableCell>
                              {rec.missing_info_flags.map((f, i) => (
                                <Chip
                                  key={i}
                                  label={String(f.issue || 'missing_field')}
                                  size="small"
                                  color="error"
                                  variant="outlined"
                                  sx={{ mr: 0.5, mb: 0.5 }}
                                />
                              ))}
                            </TableCell>
                            <TableCell>
                              {rec.uncertainty_indicators.map((u, i) => (
                                <Chip
                                  key={i}
                                  label={String(u.code || 'exception')}
                                  size="small"
                                  color="warning"
                                  variant="outlined"
                                  sx={{ mr: 0.5, mb: 0.5 }}
                                />
                              ))}
                            </TableCell>
                            <TableCell>
                              {rec.duplicate_suspicion?.is_duplicate ? (
                                <Chip
                                  label={rec.duplicate_suspicion.type || 'Duplicate'}
                                  size="small"
                                  color="error"
                                />
                              ) : (
                                '—'
                              )}
                            </TableCell>
                            <TableCell align="right">
                              <Button
                                size="small"
                                variant="outlined"
                                onClick={() => openResolveDialog(rec)}
                                disabled={
                                  rec.preparation_status === 'sent_to_agent_2' ||
                                  rec.preparation_status === 'processing'
                                }
                              >
                                Resolve
                              </Button>
                            </TableCell>
                          </TableRow>
                        ))
                      )}
                    </TableBody>
                  </Table>
                </TableContainer>
              </Box>
            )}

            {/* F. Prepared Records & Handoff to Agent 2 */}
            {tabIndex === 4 && (
              <Box>
                <Stack
                  direction={{ xs: 'column', sm: 'row' }}
                  justifyContent="space-between"
                  alignItems={{ sm: 'center' }}
                  spacing={2}
                  sx={{ mb: 2 }}
                >
                  <Box>
                    <Typography variant="subtitle1" fontWeight={700}>
                      Prepared Records &amp; Agent 2 Handoff
                    </Typography>
                    <Typography variant="body2" color="text.secondary">
                      Only CA-approved records can be submitted to Accounting Agent 2 (Reconciliation). Duplicate submissions are blocked.
                    </Typography>
                  </Box>
                  <Stack direction="row" spacing={1.5}>
                    <Button
                      variant="outlined"
                      color="success"
                      startIcon={<ApproveIcon />}
                      disabled={selectedIds.length === 0}
                      onClick={() => void handleApproveSelected(false)}
                    >
                      Approve Selected ({selectedIds.length})
                    </Button>
                    <Button
                      variant="contained"
                      color="success"
                      startIcon={<FactCheckIcon />}
                      disabled={(dashboard?.ready_for_approval_count ?? 0) === 0}
                      onClick={() => void handleApproveSelected(true)}
                    >
                      Approve All Ready
                    </Button>
                    <Button
                      variant="contained"
                      color="secondary"
                      startIcon={
                        submittingHandoff ? <CircularProgress size={16} color="inherit" /> : <HandoffIcon />
                      }
                      disabled={submittingHandoff || (dashboard?.approved_count ?? 0) === 0}
                      onClick={() => void handleHandoffToAgent2()}
                    >
                      {submittingHandoff ? 'Submitting...' : 'Submit Approved to Agent 2'}
                    </Button>
                  </Stack>
                </Stack>

                <TableContainer>
                  <Table size="small">
                    <TableHead>
                      <TableRow sx={{ bgcolor: '#f8fafc' }}>
                        <TableCell padding="checkbox" />
                        <TableCell>TX ID</TableCell>
                        <TableCell>Date</TableCell>
                        <TableCell>Description</TableCell>
                        <TableCell align="right">Amount</TableCell>
                        <TableCell>Final Category</TableCell>
                        <TableCell>Final CoA</TableCell>
                        <TableCell>Agent 1 Status</TableCell>
                        <TableCell>Agent 2 Handoff</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {preparedRecords.length === 0 ? (
                        <TableRow>
                          <TableCell colSpan={9} align="center" sx={{ py: 4 }}>
                            <Typography variant="body2" color="text.secondary">
                              No prepared records ready for approval yet.
                            </Typography>
                          </TableCell>
                        </TableRow>
                      ) : (
                        preparedRecords.map((rec) => {
                          const canSelect = rec.preparation_status === 'ready_for_approval';
                          const checked = selectedIds.includes(rec.id);
                          return (
                            <TableRow key={rec.id} hover>
                              <TableCell padding="checkbox">
                                <Checkbox
                                  size="small"
                                  disabled={!canSelect}
                                  checked={checked}
                                  onChange={(e) => {
                                    setSelectedIds((prev) =>
                                      e.target.checked
                                        ? [...prev, rec.id]
                                        : prev.filter((id) => id !== rec.id),
                                    );
                                  }}
                                />
                              </TableCell>
                              <TableCell>{rec.transaction_id}</TableCell>
                              <TableCell>{rec.transaction_date}</TableCell>
                              <TableCell sx={{ maxWidth: 220 }}>
                                <Typography variant="body2" noWrap>{rec.description}</Typography>
                              </TableCell>
                              <TableCell align="right">{rec.amount}</TableCell>
                              <TableCell>{rec.approved_category || rec.suggested_category}</TableCell>
                              <TableCell>
                                {rec.approved_account_code || rec.suggested_account_code} —{' '}
                                {rec.approved_account_name || rec.suggested_account_name}
                              </TableCell>
                              <TableCell>
                                <Chip
                                  label={PREPARATION_STATUS_LABELS[rec.preparation_status] || rec.preparation_status}
                                  size="small"
                                  color={STATUS_CHIP_COLOR[rec.preparation_status] || 'default'}
                                />
                              </TableCell>
                              <TableCell>
                                {rec.sent_to_agent_2_run_id ? (
                                  <Button
                                    size="small"
                                    variant="text"
                                    onClick={() =>
                                      navigate(`/clients/${clientId}/periods/${periodId}/accounting/review`)
                                    }
                                  >
                                    View in Agent 2
                                  </Button>
                                ) : (
                                  <Typography variant="caption" color="text.secondary">
                                    Not Submitted
                                  </Typography>
                                )}
                              </TableCell>
                            </TableRow>
                          );
                        })
                      )}
                    </TableBody>
                  </Table>
                </TableContainer>
              </Box>
            )}
          </Box>
        )}
      </Paper>

      {/* Source Document Inspection Drawer */}
      <Drawer
        anchor="right"
        open={inspectOpen}
        onClose={() => setInspectOpen(false)}
        PaperProps={{ sx: { width: { xs: '100%', sm: 480 }, p: 3 } }}
      >
        <Stack direction="row" justifyContent="space-between" alignItems="center" sx={{ mb: 2 }}>
          <Typography variant="h6" fontWeight={700}>
            Source Document &amp; Extraction Traceability
          </Typography>
          <IconButton onClick={() => setInspectOpen(false)}>
            <CloseIcon />
          </IconButton>
        </Stack>
        <Divider sx={{ mb: 2 }} />
        {loadingCtx ? (
          <CircularProgress />
        ) : sourceCtx ? (
          <Stack spacing={2}>
            <Box>
              <Typography variant="caption" color="text.secondary">Source Document</Typography>
              <Typography variant="body1" fontWeight={700}>{sourceCtx.original_filename}</Typography>
              <Typography variant="caption" color="text.secondary">
                Document ID: {sourceCtx.document_id}
              </Typography>
            </Box>
            <Stack direction="row" spacing={1}>
              <Chip label={`Category: ${sourceCtx.category}`} size="small" />
              <Chip label={`Table: ${sourceCtx.table_type || 'unknown'}`} size="small" variant="outlined" />
              {sourceCtx.row_index !== null && sourceCtx.row_index !== undefined && (
                <Chip label={`Row #${sourceCtx.row_index}`} size="small" variant="outlined" />
              )}
            </Stack>
            <Box>
              <Typography variant="subtitle2" fontWeight={700} gutterBottom>
                Original Extracted Values (Immutable)
              </Typography>
              <Paper variant="outlined" sx={{ p: 1.5, bgcolor: '#f8fafc', fontFamily: 'monospace', fontSize: 12, overflowX: 'auto' }}>
                <pre style={{ margin: 0 }}>{JSON.stringify(sourceCtx.normalized_row, null, 2)}</pre>
              </Paper>
            </Box>
            {inspectRecord && inspectRecord.correction_history.length > 0 && (
              <Box>
                <Typography variant="subtitle2" fontWeight={700} gutterBottom>
                  CA Correction &amp; Approval History
                </Typography>
                <Stack spacing={1}>
                  {inspectRecord.correction_history.map((h, idx) => (
                    <Paper key={idx} variant="outlined" sx={{ p: 1 }}>
                      <Typography variant="caption" fontWeight={700}>{h.action}</Typography>
                      <Typography variant="caption" display="block" color="text.secondary">
                        {h.actor_email || h.actor_id} • {new Date(h.timestamp).toLocaleString()}
                      </Typography>
                      {h.note && <Typography variant="caption">{h.note}</Typography>}
                    </Paper>
                  ))}
                </Stack>
              </Box>
            )}
          </Stack>
        ) : (
          <Typography variant="body2" color="text.secondary">No source context available.</Typography>
        )}
      </Drawer>

      {/* Exception Resolution Dialog */}
      <Dialog open={resolveOpen} onClose={() => setResolveOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Resolve Exception — {resolveTarget?.transaction_id}</DialogTitle>
        <DialogContent dividers>
          <Stack spacing={2} sx={{ mt: 0.5 }}>
            <TextField
              label="Transaction Date (YYYY-MM-DD)"
              size="small"
              value={resDate}
              onChange={(e) => setResDate(e.target.value)}
              fullWidth
            />
            <TextField
              label="Reference / Invoice #"
              size="small"
              value={resRef}
              onChange={(e) => setResRef(e.target.value)}
              fullWidth
            />
            <TextField
              label="Party / Counterparty"
              size="small"
              value={resParty}
              onChange={(e) => setResParty(e.target.value)}
              fullWidth
            />
            <TextField
              label="Description"
              size="small"
              value={resDesc}
              onChange={(e) => setResDesc(e.target.value)}
              fullWidth
            />
            <FormControl size="small" fullWidth>
              <InputLabel>Accounting Category</InputLabel>
              <Select
                label="Accounting Category"
                value={resCategory}
                onChange={(e) => setResCategory(e.target.value)}
              >
                {ACCOUNTING_CATEGORIES.map((c) => (
                  <MenuItem key={c} value={c}>{c}</MenuItem>
                ))}
              </Select>
            </FormControl>
            <FormControl size="small" fullWidth disabled={coaList.length === 0}>
              <InputLabel>Chart of Accounts Mapping</InputLabel>
              <Select
                label="Chart of Accounts Mapping"
                value={resCoa}
                onChange={(e) => setResCoa(e.target.value)}
              >
                {coaList.map((coa) => (
                  <MenuItem key={coa.id} value={coa.account_code}>
                    {coa.account_code} — {coa.account_name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
            {resolveTarget?.duplicate_suspicion?.is_duplicate && (
              <FormControlLabel
                control={
                  <Checkbox
                    checked={resDismissDup}
                    onChange={(e) => setResDismissDup(e.target.checked)}
                  />
                }
                label="Confirm this is NOT a duplicate (dismiss duplicate suspicion)"
              />
            )}
            <TextField
              label="Resolution Notes"
              size="small"
              multiline
              rows={2}
              value={resNotes}
              onChange={(e) => setResNotes(e.target.value)}
              fullWidth
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setResolveOpen(false)}>Cancel</Button>
          <Button variant="contained" onClick={() => void handleSaveResolution()}>
            Save &amp; Mark Ready for Approval
          </Button>
        </DialogActions>
      </Dialog>

      {/* Reset Agent 1 Work Confirmation Dialog */}
      <Dialog open={resetConfirmOpen} onClose={() => setResetConfirmOpen(false)} maxWidth="xs" fullWidth>
        <DialogTitle>Reset Agent 1 Work?</DialogTitle>
        <DialogContent>
          <Typography variant="body2" color="text.secondary">
            This will delete all Agent 1 intake &amp; preparation records for{' '}
            <strong>{activeClient?.name || 'this client'}</strong>
            {activePeriod ? ` (${activePeriod.label})` : ''}. Original uploaded files and Central Document Intelligence extractions will not be deleted.
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setResetConfirmOpen(false)} disabled={resetting}>
            Cancel
          </Button>
          <Button
            variant="contained"
            color="error"
            onClick={() => void handleResetPreparation()}
            disabled={resetting}
          >
            {resetting ? 'Resetting...' : 'Delete Agent 1 Work'}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
};
