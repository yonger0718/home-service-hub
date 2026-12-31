import {
  BrokerCsvImportResult, CASH_FLOW_TYPE_LABELS, FirstradeImportCheck, FirstradeOutcome, ImportResult, ImportRow, ImportRowStatus, RecalcStatus, RecalcStepStatus,
  UnresolvedName,
} from '../../../models/portfolio.model';
export { CASH_FLOW_TYPE_LABELS };
import { slashDate } from '../../accounting/dates';
import type { TagVariant } from '../../ui/tag/tag';

export type ImportType = 'transactions' | 'dividends' | 'broker';

/** Per-row preview result; read from `row.status` when the API sends it (Task 1b). */
export type RowResult = ImportRowStatus;

export const ROW_RESULT_LABEL: Record<RowResult, string> = {
  new: '新增',
  duplicate: '重複 · 略過',
  covered: '對帳單已涵蓋',
  rehash: '更新',
  unresolved: '代號待確認',
  error: '錯誤',
  held: '扣住',
  flagged: '需要檢查',
  unsupported: '不支援',
};

export interface ImportAttempt {
  at: string;
  file: string;
  type: ImportType;
  ok: boolean;
  created?: number;
  errors?: number;
  reason?: string | null;
}

export interface ImportCounts {
  parsed: number;
  duplicates: number;
  errors: number;
  /** Cathay rows re-fingerprinted in place (`rehash`); the 更新 tag shows only when > 0. */
  updated: number;
  /** Rows already booked by a 對帳單 import (`covered`); counted apart from 重複, the 對帳單已涵蓋 tag shows only when > 0. */
  covered: number;
}

type AnyResult = ImportResult | BrokerCsvImportResult;

const ROW_RESULTS: ReadonlySet<string> = new Set(Object.keys(ROW_RESULT_LABEL));

/** Title / screen-reader hint on a 更新 row tag. */
export const REHASH_HINT = '既有交易原地更新：指紋、多空、當沖標記與現金腳';

/** Same keys the preview grid's 股票 column reads (`import.html`), plus `stock_name`. */
const NAME_KEYS = ['name', '名稱', '股票', 'stock_name'];

const MANUAL_WARNING = '將以通用手動 CSV 解析';

/** `row.status` when it is a known value; tolerant of models without the field. */
function statusOf(row: unknown): RowResult | null {
  const status = (row as { status?: unknown } | null)?.status;
  return typeof status === 'string' && ROW_RESULTS.has(status) ? (status as RowResult) : null;
}

function tableRows(type: ImportType, r: AnyResult): ImportRow[] {
  if (type === 'broker') {
    const b = r as BrokerCsvImportResult;
    return [...(b.transactions ?? []), ...(b.cash_flows ?? [])];
  }
  return (r as ImportResult).rows ?? [];
}

function countStatus(list: ImportRow[], status: RowResult): number {
  return list.filter(row => statusOf(row) === status).length;
}

function hasStatuses(list: ImportRow[]): boolean {
  return list.some(row => statusOf(row) !== null);
}

/** The serializer's `would_*` numbers are only live on a Cathay dry-run (`imports.py`, `broker_cathay_service.py`). */
function cathayDryRun(r: ImportResult, csvFormat: string | null): boolean {
  return csvFormat === 'cathay' && r.dry_run === true;
}

/**
 * 解析 / 重複 / 錯誤 (+ 更新) count tags (Decision 4 wire rule). Row statuses win; without them
 * 更新 is `would_rehash` on a Cathay dry run, `rehashed` on a commit, else 0.
 */
export function importCounts(type: ImportType, r: AnyResult | null, csvFormat: string | null): ImportCounts {
  if (!r) return { parsed: 0, duplicates: 0, errors: 0, updated: 0, covered: 0 };
  const list = tableRows(type, r);
  const errors = r.errors?.length ?? 0;
  const withStatus = hasStatuses(list);
  const statusDuplicates = withStatus ? countStatus(list, 'duplicate') : null;
  const statusUpdated = withStatus ? countStatus(list, 'rehash') : null;
  const statusCovered = withStatus ? countStatus(list, 'covered') : null;
  if (type === 'broker') {
    const b = r as BrokerCsvImportResult;
    return { parsed: list.length, duplicates: statusDuplicates ?? b.counts?.skipped ?? 0, errors, updated: statusUpdated ?? 0, covered: statusCovered ?? 0 };
  }
  const t = r as ImportResult;
  const cathay = cathayDryRun(t, csvFormat);
  const wireDuplicates = cathay ? (t.would_skip_duplicate ?? 0) : (t.skipped_duplicates ?? 0);
  const wireUpdated = cathay ? (t.would_rehash ?? 0) : t.dry_run ? 0 : (t.rehashed ?? 0);
  return { parsed: t.parsed ?? 0, duplicates: statusDuplicates ?? wireDuplicates, errors, updated: statusUpdated ?? wireUpdated, covered: statusCovered ?? t.covered ?? 0 };
}

/** N in 確認匯入 N 筆 (Decision 7); never negative, errors never subtracted for 交易/股利; 更新 rows insert nothing. */
export function confirmCount(type: ImportType, r: AnyResult | null, csvFormat: string | null): number {
  if (!r) return 0;
  const list = tableRows(type, r);
  if (hasStatuses(list)) return countStatus(list, 'new');
  if (type === 'broker') {
    const b = r as BrokerCsvImportResult;
    const rendered = new Set(list.map(row => row.row_index));
    const tableErrors = new Set((b.errors ?? []).map(e => e.row_index).filter(index => rendered.has(index))).size;
    return Math.max(0, list.length - (b.counts?.skipped ?? 0) - tableErrors);
  }
  const t = r as ImportResult;
  if (cathayDryRun(t, csvFormat)) return Math.max(0, t.would_insert ?? 0);
  const counts = importCounts(type, r, csvFormat);
  return Math.max(0, (t.parsed ?? 0) - counts.duplicates - counts.updated - counts.covered);
}

/** A Firstrade file is imported only with the value of its preview. */
export function isFirstrade(r: AnyResult | null): boolean {
  const format = (r as BrokerCsvImportResult | null)?.detected_broker ?? (r as ImportResult | null)?.csv_format ?? '';
  return format.toUpperCase() === 'FIRSTRADE';
}

/** The value to send with the import: only a preview's, never the one in the answer of a finished import. */
export function confirmationOf(r: AnyResult | null): string | null {
  return (r?.dry_run && r.import_check?.confirmation) || null;
}

const OUTCOMES: readonly { outcome: FirstradeOutcome; label: string; variant: TagVariant }[] = [
  { outcome: 'new', label: '新增', variant: 'primary' },
  { outcome: 'duplicate', label: '重複', variant: 'neutral' },
  { outcome: 'held', label: '扣住', variant: 'neutral' },
  { outcome: 'flagged', label: '需要檢查', variant: 'warning' },
  { outcome: 'unsupported', label: '不支援', variant: 'warning' },
  { outcome: 'error', label: '無法讀取', variant: 'danger' },
];

/** One count per outcome that has rows; 新增 is always there, since it is what the import writes. */
export function outcomeCounts(check: FirstradeImportCheck): { outcome: FirstradeOutcome; label: string; variant: TagVariant; count: number }[] {
  return OUTCOMES.map(o => ({ ...o, count: check.counts[o.outcome] })).filter(o => o.count > 0 || o.outcome === 'new');
}

const TAIPEI_PARTS = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Taipei',
  month: 'numeric',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
});

/** `M/D HH:MM` in Asia/Taipei, whatever the machine time zone; null when the value does not parse. */
export function taipeiDeadline(iso: string): string | null {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  const parts: Record<string, string> = {};
  for (const part of TAIPEI_PARTS.formatToParts(date)) parts[part.type] = part.value;
  return `${Number(parts['month'])}/${Number(parts['day'])} ${parts['hour'].padStart(2, '0')}:${parts['minute'].padStart(2, '0')}`;
}

const WITHHOLDING_WHY = '有預扣稅的股息會分成股息與扣稅兩筆，所以筆數會比檔案列數多';

/** Why the counts add up to more than the file has lines; null without tax rows. */
function withholdingLine(check: FirstradeImportCheck): string | null {
  const w = check.withholding;
  if (!w || !(w.rows > 0)) return null;
  const added = w.new > 0 ? `本次新增 ${w.new} 筆，合計 US$${w.new_amount}` : '本次沒有新增';
  return `其中扣稅 ${w.rows} 筆（${added}）：${WITHHOLDING_WHY}`;
}

export interface CheckView {
  counts: ReturnType<typeof outcomeCounts>;
  coverage: string;
  /** Why rows are held back; null when none is. */
  held: string | null;
  /** Both days of a gap to what was imported before; null when there is none. */
  gap: string | null;
  /** The tax rows among the counts; null when the file has none. */
  withholding: string | null;
  /** Until when the preview can be imported (#567); null on a finished import and on older APIs. */
  deadline: string | null;
}

/** What the 預覽 card shows of a Firstrade file; null for every other file. */
export function checkView(r: AnyResult | null): CheckView | null {
  const check = r?.import_check;
  if (!check) return null;
  const { coverage_start: start, coverage_end: end } = check;
  const gap = check.warnings.find(w => w.code === 'coverage_gap');
  const until = r?.dry_run && check.valid_until ? taipeiDeadline(check.valid_until) : null;
  return {
    counts: outcomeCounts(check),
    coverage: !start || !end ? '沒有（所有資料都先扣住）' : start === end ? slashDate(start) : `${slashDate(start)} – ${slashDate(end)}`,
    held: check.counts.held > 0
      ? `扣住 ${check.counts.held} 筆（${slashDate(check.held_from)} 起）：最近兩個交易日的資料先扣住，等下次檔案再匯入`
      : null,
    gap: gap ? `之前匯入到 ${slashDate(gap.previous_end)}，這個檔案從 ${slashDate(gap.first_day)} 開始，中間可能缺資料` : null,
    withholding: withholdingLine(check),
    deadline: until ? `最晚到台北 ${until} 前匯入有效；期間帳本有變動也會失效` : null,
  };
}

function rowName(row: ImportRow): string | null {
  const payload = row.payload ?? {};
  for (const key of NAME_KEYS) {
    const value = payload[key];
    if (value !== undefined && value !== null && value !== '') return value;
  }
  return null;
}

/** Row status first; otherwise error → unresolved → new. Never invents `duplicate`, `covered` or `rehash`. */
export function rowResult(row: ImportRow, r: AnyResult): RowResult {
  const status = statusOf(row);
  if (status) return status;
  if ((r.errors ?? []).some(e => e.row_index === row.row_index)) return 'error';
  const unresolved = (r as ImportResult).unresolved_names ?? [];
  const name = rowName(row);
  if (name !== null && unresolved.some(u => u.name === name)) return 'unresolved';
  return 'new';
}

/** 偵測格式 label (+ the manual-CSV warning for an unrecognised broker file). */
export function detectedFormat(
  type: ImportType,
  r: AnyResult | null,
  fallback: string | null,
): { label: string; warning: string | null } {
  if (!r) return { label: fallback ?? '通用 CSV', warning: null };
  if (type === 'broker') {
    const broker = ((r as BrokerCsvImportResult).detected_broker ?? '').trim();
    if (!broker || broker.toLowerCase() === 'manual') return { label: 'manual', warning: MANUAL_WARNING };
    return { label: broker.toUpperCase(), warning: null };
  }
  return { label: (r as ImportResult).csv_format === 'cathay' ? '國泰證券' : '通用 CSV', warning: null };
}

export function stepFor(hasResult: boolean, committing: boolean, committed: boolean): 1 | 2 | 3 {
  if (committing || committed) return 3;
  return hasResult ? 2 : 1;
}

export function typeFromQuery(q: string | null): ImportType {
  return q === 'broker' || q === 'dividends' ? q : 'transactions';
}

function pad(n: number): string {
  return String(n).padStart(2, '0');
}

/** `MM/DD HH:mm` in local time; the raw value when it does not parse. */
function stamp(at: string): string {
  const d = new Date(at);
  if (Number.isNaN(d.getTime())) return at;
  return `${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** `10/01 21:42 · 成功 · 新增 18 筆` / `10/21 22:10 · 失敗 · 1 列錯誤` / `… · 失敗 · {reason}`. */
export function attemptLine(a: ImportAttempt): string {
  const head = `${stamp(a.at)} · ${a.ok ? '成功' : '失敗'}`;
  if (a.ok) return `${head} · 新增 ${a.created ?? 0} 筆`;
  if ((a.errors ?? 0) > 0) return `${head} · ${a.errors} 列錯誤`;
  return `${head} · ${a.reason || '未知錯誤'}`;
}

/**
 * Banner (a) (Decision 9): only for a failed attempt that wrote nothing (`created 0`), so the
 * 沒有寫入任何資料 sentence is always true. Row errors → `{file} 有 {n} 列錯誤`; else `{file}，{reason}`.
 */
export function failureBanner(a: ImportAttempt | undefined): { heading: string; detail: string } | null {
  if (!a || a.ok || (a.created ?? 0) > 0) return null;
  const reason = (a.errors ?? 0) > 0 ? `有 ${a.errors} 列錯誤` : a.reason || '未知錯誤';
  return { heading: '最近一次匯入失敗', detail: `${stamp(a.at)} · ${a.file} · ${reason}，沒有寫入任何資料。` };
}

/** Recalc state labels (#111); keys are `RecalcStatus.state`. */
export const RECALC_STATE_LABEL: Record<string, string> = {
  idle: '閒置', running: '執行中', completed: '完成', partial: '部分完成', failed: '失敗',
};

/** Recalc step labels (#111): the post-import orchestrator's real step names plus its `awaiting_lock` current_step. */
export const RECALC_STEP_LABEL: Record<string, string> = {
  symbol_map_backfill: '代號對照補齊', dividend_auto_record: '歷史股利核對', networth_backfill: '淨值回補', awaiting_lock: '等待鎖定',
};

/** Recalc step status labels (#111); keys are `RecalcStepStatus.status`. */
export const STEP_STATUS_LABEL: Record<string, string> = {
  ok: '完成', failed: '失敗', skipped: '略過', partial: '部分完成',
};

/** The label for a raw value; an unknown value renders raw, null / undefined renders nothing. */
export function labelOf(map: Record<string, string>, raw: string | null | undefined): string {
  if (raw == null) return '';
  return Object.prototype.hasOwnProperty.call(map, raw) ? map[raw] : raw;
}

export type RecalcStep = RecalcStepStatus;

/** Steps a re-run can fix: `failed`, or `partial` that is not only deferred dividend events. */
export function retryableSteps(status: RecalcStatus): RecalcStep[] {
  return (status.steps ?? []).filter(
    s => s.status === 'failed' || (s.status === 'partial' && !(s.detail?.deferred_events?.length ?? 0)),
  );
}

/** Banner (b): a failed import recalc (rows may have been written, so no nothing-written sentence). */
export function recalcBanner(status: RecalcStatus): { heading: string; detail: string } | null {
  if (status.kind === 'quotes' || status.state !== 'failed') return null;
  const reason = (status.steps ?? []).find(s => s.error)?.error || labelOf(RECALC_STEP_LABEL, status.current_step) || '未知錯誤';
  return { heading: '最近一次匯入的重算失敗', detail: reason };
}

/** The recalc panel (Decision 12): step 3, a running / failed / partial status, or a quote run. */
export function recalcPanelVisible(status: RecalcStatus, step: 1 | 2 | 3): boolean {
  return step === 3 || status.kind === 'quotes' || status.state === 'running' || status.state === 'failed' || status.state === 'partial';
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null;
}

/** CSV rows in error: only an `errors[]` body counts; a FastAPI 422 `detail` array is request validation, not rows. */
function httpErrorRows(body: unknown): number {
  const b = body as { errors?: unknown } | null | undefined;
  return Array.isArray(b?.errors) ? b.errors.length : 0;
}

/** Why a Firstrade import was refused and what to do next; null for every other failure. */
function refusal(err: unknown): { reason: string; next: string } | null {
  const e = err as { status?: unknown; error?: { detail?: unknown; message?: unknown } | null } | null;
  if (e?.status !== 409) return null;
  switch (e.error?.detail) {
    case 'confirmation_required':
    case 'preview_changed':
      return { reason: '預覽之後帳本或檔案有變動', next: '請重新預覽。' };
    case 'fx_missing':
      return { reason: '找不到需要的匯率', next: '請稍後再試。' };
    case 'write_failed': {
      // The message names the row number and nothing else of the row.
      const row = /\brow (\d+)\b/.exec(String(e.error.message ?? ''))?.[1];
      return { reason: row ? `檔案第 ${row} 列無法寫入` : '檔案有一列無法寫入', next: '' };
    }
    default:
      return null;
  }
}

/** The preview no longer stands: the next import needs a new one. */
export function needsNewPreview(err: unknown): boolean {
  const e = err as { status?: unknown; error?: { detail?: unknown } | null } | null;
  return e?.status === 409 && (e.error?.detail === 'confirmation_required' || e.error?.detail === 'preview_changed');
}

function httpReason(err: unknown): string {
  const e = err as { status?: unknown; message?: unknown } | null;
  return (
    refusal(err)?.reason ??
    bodyReason(err) ??
    (typeof e?.status === 'number' && e.status > 0 ? `HTTP ${e.status}` : null) ??
    nonEmptyString(e?.message) ??
    '未知錯誤'
  );
}

/**
 * History entry for a commit outcome (Decision 8): HTTP error → failed with a reason;
 * 200 with nothing created and row errors → failed; 200 with nothing created and no
 * errors (all duplicates) → success; anything created → success, even with row errors.
 */
export function classifyCommit(
  res: AnyResult | null,
  httpError: unknown | null,
  file: string,
  type: ImportType,
  now: Date,
): ImportAttempt {
  const at = now.toISOString();
  if (httpError != null || !res) {
    const rowsInError = httpErrorRows((httpError as { error?: unknown } | null)?.error);
    const attempt: ImportAttempt = { at, file, type, ok: false, created: 0, reason: httpReason(httpError) };
    if (rowsInError > 0) attempt.errors = rowsInError;
    return attempt;
  }
  const created = type === 'broker' ? ((res as BrokerCsvImportResult).counts?.created ?? 0) : ((res as ImportResult).created ?? 0);
  const errors = res.errors?.length ?? 0;
  return { at, file, type, ok: created > 0 || errors === 0, created, errors, reason: null };
}

export interface ImportRowError {
  /** 0 = not tied to a row (a whole-batch error): the reason renders alone. */
  row_index: number;
  reason: string;
}

function normalizeRowError(error: unknown): ImportRowError {
  const e = error as { row_index?: unknown; reason?: unknown; message?: unknown } | null;
  const index = Number(e?.row_index ?? 0);
  return {
    row_index: Number.isFinite(index) && index > 0 ? index : 0,
    reason: String(e?.reason ?? e?.message ?? '未知錯誤'),
  };
}

/** `第 n 列：reason` for a row error, the reason alone for a whole-batch one (row_index 0/null). */
export function rowErrorText(e: ImportRowError): string {
  return e.row_index > 0 ? `第 ${e.row_index} 列：${e.reason}` : e.reason;
}

/** Row errors from an HTTP error body: `{errors:[{row_index, reason}]}`; `[]` otherwise (a 422 `detail` array is not rows). */
export function extractImportErrors(err: unknown): ImportRowError[] {
  const body = (err as { error?: { errors?: unknown } | null } | null)?.error;
  return Array.isArray(body?.errors) ? body.errors.map(normalizeRowError) : [];
}

/**
 * The human-readable reason of an HTTP error body: the shared `{code, message, trace_id}` body's `message`, then a
 * string `detail`, then a pydantic 422 `detail` array's `msg`s; null otherwise.
 */
function bodyReason(err: unknown): string | null {
  const refused = refusal(err);
  if (refused) return `${refused.reason}，沒有寫入任何資料。${refused.next}`;
  const body = (err as { error?: { message?: unknown; detail?: unknown } | null } | null)?.error;
  const fromArray = Array.isArray(body?.detail)
    ? body.detail
        .map(d => nonEmptyString((d as { msg?: unknown } | null)?.msg))
        .filter((m): m is string => m !== null)
        .join('；')
    : '';
  return nonEmptyString(body?.message) ?? nonEmptyString(body?.detail) ?? nonEmptyString(fromArray);
}

/** The body's reason when it carries no row errors (shown under 需要修正的列 without a row prefix); null otherwise. */
export function importErrorText(err: unknown): string | null {
  if (extractImportErrors(err).length > 0) return null;
  return bodyReason(err);
}

/** Toast detail for a failed request: the row errors when present, else the body's message → detail → generic. */
export function importErrorDetail(err: unknown): string {
  const rows = extractImportErrors(err);
  if (rows.length > 0) return rows.map(rowErrorText).join('；');
  return bodyReason(err) ?? nonEmptyString((err as { message?: unknown } | null)?.message) ?? '未知錯誤';
}

/** Dry-run toast counts (`可新增 N；重複 d；[更新 u；][對帳單已涵蓋 c；]錯誤 e`) from the preview's `importCounts` / `confirmCount`. */
export function previewCountSummary(type: ImportType, r: AnyResult, csvFormat: string | null): string {
  if (r.import_check) {
    return outcomeCounts(r.import_check).map(c => `${c.label} ${c.count}`).join('；');
  }
  const counts = importCounts(type, r, csvFormat);
  const parts = [`可新增 ${confirmCount(type, r, csvFormat)}`, `重複 ${counts.duplicates}`];
  if (counts.updated > 0) parts.push(`更新 ${counts.updated}`);
  if (counts.covered > 0) parts.push(`對帳單已涵蓋 ${counts.covered}`);
  parts.push(`錯誤 ${counts.errors}`);
  return parts.join('；');
}

/** Broker toast: a dry run reads the preview counts; a commit reads the wire `counts`. */
export function brokerCountSummary(r: BrokerCsvImportResult): string {
  if (r.dry_run) return previewCountSummary('broker', r, null);
  const held = r.import_check?.counts.held ?? 0;
  return `已新增 ${r.counts.created}；重複 ${r.counts.skipped}；錯誤 ${r.counts.rejected}${held > 0 ? `；扣住 ${held}` : ''}`;
}

/** A cell from a preview row: the nested `payload` first (real API), then the flat row (legacy fixtures); empty → null. */
export function cell(row: unknown, keys: string[]): string | null {
  const r = row as { payload?: Record<string, unknown> | null } & Record<string, unknown> | null | undefined;
  for (const key of keys) {
    const value = r?.payload?.[key] ?? r?.[key];
    if (value !== undefined && value !== null && value !== '') return String(value);
  }
  return null;
}

const RESULT_VARIANT: Record<RowResult, TagVariant> = {
  new: 'neutral',
  duplicate: 'neutral',
  covered: 'neutral',
  rehash: 'neutral',
  unresolved: 'warning',
  error: 'danger',
  held: 'neutral',
  flagged: 'warning',
  unsupported: 'warning',
};

const DIMMED: ReadonlySet<RowResult> = new Set<RowResult>(['duplicate', 'covered', 'held']);

export interface PreviewRowView {
  rowIndex: number;
  date: string;
  name: string;
  symbol: string | null;
  side: 'buy' | 'sell';
  sideLabel: string;
  quantity: string;
  price: string;
  amount: string;
  received: string;
  result: RowResult;
  label: string;
  variant: TagVariant;
  /** Title / screen-reader hint on the result tag (`rehash` only). */
  hint: string | null;
  /** `duplicate`, `covered` and `held` rows are dimmed (a `rehash` row is updated, not skipped). */
  dimmed: boolean;
}

/** One 預覽 grid row (交易 / 股利 / 券商 transactions); cells via `cell`, result via `rowResult`. */
export function previewRow(row: ImportRow | Record<string, unknown>, r: AnyResult): PreviewRowView {
  const name = cell(row, ['name', '名稱', '股票', 'stock_name']);
  const symbol = cell(row, ['symbol', '代號']);
  const sideText = (cell(row, ['type', 'side', '買賣', '類別', '交易類型']) ?? '').toUpperCase();
  const side = sideText.includes('SELL') || sideText.includes('賣') ? 'sell' : 'buy';
  const result = rowResult(row as ImportRow, r);
  return {
    rowIndex: Number((row as { row_index?: unknown }).row_index ?? 0),
    date: cell(row, ['trade_date', 'ex_dividend_date', 'date', '日期']) ?? '-',
    name: name ?? symbol ?? '-',
    symbol: name ? symbol : null,
    side,
    sideLabel: side === 'sell' ? '賣出' : '買進',
    quantity: cell(row, ['quantity', 'qty', '股數', '交易量']) ?? '-',
    price: cell(row, ['price', '價格']) ?? '-',
    amount: cell(row, ['amount', '金額']) ?? '-',
    received: cell(row, ['received_date', '入帳日']) ?? '-',
    result,
    label: ROW_RESULT_LABEL[result],
    variant: RESULT_VARIANT[result],
    hint: result === 'rehash' ? REHASH_HINT : null,
    dimmed: DIMMED.has(result),
  };
}

export interface CashFlowRowView {
  rowIndex: number;
  date: string;
  kind: string;
  amount: string;
  currency: string;
  dimmed: boolean;
}

/** One 現金流 row (日期 / 類型 / 金額 / 幣別); the tax row of a dividend (`withholding`: `'True'` on the wire) reads 預扣稅, not 費用. */
export function cashFlowRow(row: Record<string, unknown>, r: BrokerCsvImportResult): CashFlowRowView {
  const withholding = cell(row, ['withholding']);
  const rawKind = cell(row, ['cash_flow_type', 'type']);
  return {
    rowIndex: Number(row['row_index'] ?? 0),
    date: cell(row, ['date', 'trade_date']) ?? '-',
    kind: withholding === 'True' || withholding === 'true' ? '預扣稅' : rawKind ? labelOf(CASH_FLOW_TYPE_LABELS, rawKind) : '-',
    amount: cell(row, ['amount']) ?? '-',
    currency: cell(row, ['currency']) ?? '-',
    dimmed: DIMMED.has(rowResult(row as unknown as ImportRow, r)),
  };
}

/** 需要修正的列: row errors from an HTTP error body win, else the 200 body's `errors` (`message` or `reason`). */
export function fixLines(r: AnyResult | null, uploadErrors: ImportRowError[]): ImportRowError[] {
  if (uploadErrors.length > 0) return uploadErrors;
  return (r?.errors ?? []).map(normalizeRowError);
}

/** `{occurrences} 筆 · {dates joined by 、}`. */
export function overrideMeta(u: UnresolvedName): string {
  const dates = u.sample_dates ?? [];
  return dates.length > 0 ? `${u.occurrences} 筆 · ${dates.join('、')}` : `${u.occurrences} 筆`;
}
