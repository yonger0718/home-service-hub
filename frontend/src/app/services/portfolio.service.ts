import { Injectable } from '@angular/core';
import { HttpParams } from '@angular/common/http';
import { Observable, Subject, map, tap } from 'rxjs';
import { BaseApiService } from './base-api.service';
import {
  FuturesPending,
  FuturesPendingStatus,
  FuturesRuns,
  FuturesCumulative,
  FuturesDetail,
  FuturesMonths,
  FuturesSummary,
  HoldingIdentity,
  HoldingKey,
  PortfolioSummary,
  Transaction,
  Dividend,
  ExDividendRecord,
  ImportKind,
  ImportResult,
  Broker,
  BrokerCashBalance,
  BrokerCashFlow,
  BrokerCsvImportResult,
  NetworthPoint,
  RecalcStatus,
  RecalcTriggerResponse,
  CorporateAction,
  UpcomingEvent,
  Paged,
  PagedDividends,
  TransactionQuery,
  DividendQuery,
  RealizedPnlPaged,
  RealizedPnlQuery,
  AccountsList,
  BalanceHistory,
  CashTransaction,
  CashTransactionPaged,
  CashTransactionQuery,
  CreateBrokerAccount,
  CreateCashTransaction,
  BrokerAccount,
  FxFetchResult,
  PatchBrokerAccount,
  StockHolding,
  CathayPending,
  CathayRuns,
  holdingKey,
} from '../models/portfolio.model';

function buildParams(query: Record<string, unknown>): HttpParams {
  let params = new HttpParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === null || value === undefined || value === '') continue;
    params = params.set(key, String(value));
  }
  return params;
}

@Injectable({
  providedIn: 'root'
})
export class PortfolioService extends BaseApiService<Transaction> {
  protected override baseUrl = '/api/portfolio/transactions';

  private readonly cashLedgerChangedSubject = new Subject<void>();
  private readonly holdingsCache = new Map<HoldingKey, StockHolding>();
  readonly cashLedgerChanged$ = this.cashLedgerChangedSubject.asObservable();

  notifyCashLedgerChanged(): void {
    this.cashLedgerChangedSubject.next();
  }

  getSummary(): Observable<PortfolioSummary> {
    return this.http.get<PortfolioSummary>('/api/portfolio/summary').pipe(
      tap(summary => this.cacheHoldings(summary.holdings)),
    );
  }

  getFuturesSummary(asOf?: string): Observable<FuturesSummary> {
    const params = asOf ? new HttpParams().set('as_of', asOf) : undefined;
    return this.http.get<FuturesSummary>('/api/portfolio/futures/summary', { params });
  }

  /** The 累計損益 series (one point per connectable statement); the SPA cuts the ranges itself. */
  getFuturesCumulative(): Observable<FuturesCumulative> {
    return this.http.get<FuturesCumulative>('/api/portfolio/futures/cumulative');
  }

  getFuturesMonths(): Observable<FuturesMonths> {
    return this.http.get<FuturesMonths>('/api/portfolio/futures/months');
  }

  getFuturesDetail(month: string): Observable<FuturesDetail> {
    return this.http.get<FuturesDetail>('/api/portfolio/futures/detail', { params: new HttpParams().set('month', month) });
  }

  getCachedHolding(key: HoldingKey | HoldingIdentity): StockHolding | undefined {
    const resolved = this.resolveHoldingKey(key);
    return resolved ? this.holdingsCache.get(resolved) : undefined;
  }

  getCachedHoldings(): StockHolding[] {
    return [...this.holdingsCache.values()];
  }

  refreshQuotes(): Observable<{
    refresh_scheduled: boolean;
    date: string;
    touched_symbols: string[];
  } | null> {
    return this.http.post<{
      refresh_scheduled: boolean;
      date: string;
      touched_symbols: string[];
    } | null>('/api/portfolio/imports/refresh-quotes', null);
  }

  getTransactions(query: TransactionQuery = {}): Observable<Paged<Transaction>> {
    return this.http.get<Paged<Transaction>>('/api/portfolio/transactions', {
      params: buildParams(query as Record<string, unknown>),
    });
  }

  getTransactionBrokers(): Observable<Broker[]> {
    return this.http.get<Broker[]>('/api/portfolio/transactions/brokers');
  }

  createTransaction(transaction: Partial<Transaction>): Observable<Transaction> {
    return this.create(transaction);
  }

  updateTransaction(id: number, transaction: Partial<Transaction>): Observable<Transaction> {
    return this.update(id, transaction);
  }

  deleteTransaction(id: number): Observable<void> {
    return this.remove(id);
  }

  getDividends(query: DividendQuery = {}): Observable<PagedDividends> {
    return this.http.get<PagedDividends>('/api/portfolio/dividends', {
      params: buildParams(query as Record<string, unknown>),
    });
  }

  getRealizedPnl(query: RealizedPnlQuery = {}): Observable<RealizedPnlPaged> {
    return this.http.get<RealizedPnlPaged>('/api/portfolio/realized-pnl', {
      params: buildParams(query as Record<string, unknown>),
    });
  }

  createDividend(dividend: Partial<Dividend>): Observable<Dividend> {
    return this.http.post<Dividend>('/api/portfolio/dividends', dividend);
  }

  confirmDividendReceipt(id: number, body: { receipt_date: string; account_id: number; revision: number }): Observable<Dividend> {
    return this.http.post<Dividend>(`/api/portfolio/dividends/${id}/confirm-receipt`, body);
  }

  /** 匯費 / 補充保費 of a TW/TWD dividend; the server recomputes the net (and a confirmed row's cash leg). */
  updateDividendDeductions(id: number, body: { fee: number; tax: number; revision: number }): Observable<Dividend> {
    return this.http.patch<Dividend>(`/api/portfolio/dividends/${id}/deductions`, body);
  }

  updateDividend(id: number, dividend: Partial<Dividend>): Observable<Dividend> {
    return this.http.put<Dividend>(`/api/portfolio/dividends/${id}`, dividend);
  }

  deleteDividend(id: number): Observable<void> {
    return this.http.delete<void>(`/api/portfolio/dividends/${id}`);
  }

  getUpcomingExDividends(): Observable<ExDividendRecord[]> {
    return this.http.get<ExDividendRecord[]>('/api/portfolio/ex-dividends/upcoming');
  }

  verifyOverrideSymbol(
    name: string,
    code: string,
    tradeDate: string,
  ): Observable<{
    name: string;
    code: string;
    status: 'verified' | 'name_mismatch' | 'not_traded_on_date' | 'fetch_failed' | 'user_overridden';
    expected_name: string | null;
    fetched_name: string | null;
  }> {
    return this.http.post<{
      name: string;
      code: string;
      status:
        | 'verified'
        | 'name_mismatch'
        | 'not_traded_on_date'
        | 'fetch_failed'
        | 'user_overridden';
      expected_name: string | null;
      fetched_name: string | null;
    }>('/api/portfolio/imports/verify-symbol', {
      name,
      code,
      trade_date: tradeDate,
    });
  }

  uploadCsv(
    kind: ImportKind,
    file: File,
    dryRun: boolean,
    hasHeader: boolean = true,
    nameOverrides?: Record<string, string>,
    confirmedOverrides?: string[],
    confirmation?: string,
  ): Observable<ImportResult> {
    const form = new FormData();
    form.append('file', file, file.name);
    if (nameOverrides && Object.keys(nameOverrides).length > 0) {
      form.append('name_overrides', JSON.stringify(nameOverrides));
    }
    if (confirmedOverrides && confirmedOverrides.length > 0) {
      form.append('confirmed_overrides', JSON.stringify(confirmedOverrides));
    }
    if (confirmation) {
      form.append('confirmation', confirmation);
    }
    const url =
      `/api/portfolio/imports/${kind}` +
      `?dry_run=${dryRun ? 'true' : 'false'}` +
      `&has_header=${hasHeader ? 'true' : 'false'}`;
    return this.http.post<ImportResult>(url, form);
  }

  /** `confirmation`: the value of the preview, for the import of a Firstrade file. */
  uploadBrokerCsv(file: File, dryRun: boolean, confirmation?: string): Observable<BrokerCsvImportResult> {
    const form = new FormData();
    form.append('file', file, file.name);
    if (confirmation) {
      form.append('confirmation', confirmation);
    }
    return this.http.post<BrokerCsvImportResult>(
      `/api/portfolio/imports/csv?dry_run=${dryRun ? 'true' : 'false'}`,
      form,
    );
  }

  getBrokerCashFlows(): Observable<BrokerCashBalance[]> {
    return this.http.get<BrokerCashBalance[]>('/api/portfolio/broker-cash-flows');
  }

  createBrokerCashFlow(payload: BrokerCashFlow): Observable<BrokerCashBalance> {
    return this.http.post<BrokerCashBalance>('/api/portfolio/broker-cash-flows', payload);
  }

  getFxRate(currency: string, on: string): Observable<{ currency: string; date: string; rate_to_twd: string | number | null }> {
    return this.http.get<{ currency: string; date: string; rate_to_twd: string | number | null }>(
      '/api/portfolio/fx/rate',
      { params: new HttpParams().set('currency', currency).set('on', on) },
    );
  }

  getCathayPending(): Observable<CathayPending> {
    return this.http.get<CathayPending>('/api/portfolio/imports/cathay-statement/pending');
  }

  getCathayRuns(): Observable<CathayRuns> {
    return this.http.get<CathayRuns>('/api/portfolio/imports/cathay-statement/runs/latest');
  }

  /** 已處理 for one 國泰 date; the answer carries the opaque token its 復原 sends back (#426). */
  ackCathayDay(tradeDate: string): Observable<{ trade_date: string; ack_status: string; undo_token: string }> {
    return this.http.post<{ trade_date: string; ack_status: string; undo_token: string }>(
      `/api/portfolio/imports/cathay-statement/days/${tradeDate}/ack`,
      null,
    );
  }

  /** 復原 of that ack; 409 when the date changed since (「這筆已經變動，沒有復原」). */
  undoCathayAck(tradeDate: string, undoToken: string): Observable<void> {
    return this.http
      .post(`/api/portfolio/imports/cathay-statement/days/${tradeDate}/ack/undo`, { undo_token: undoToken })
      .pipe(map(() => undefined));
  }

  getFuturesPending(): Observable<FuturesPending> {
    return this.http.get<FuturesPending>('/api/portfolio/imports/sinopac-futures-statement/pending');
  }

  getFuturesRuns(): Observable<FuturesRuns> {
    return this.http.get<FuturesRuns>('/api/portfolio/imports/sinopac-futures-statement/runs/latest');
  }

  /** Acknowledges one pending incident (`key` a date or `YYYY-MM`); the answer carries its 復原 token (#426). */
  ackFuturesItem(key: string, status: FuturesPendingStatus): Observable<{ undo_token: string }> {
    return this.http.post<{ undo_token: string }>(`/api/portfolio/imports/sinopac-futures-statement/days/${key}/ack`, null, {
      params: new HttpParams().set('status', status),
    });
  }

  /** 復原 of that ack; 409 when the incident changed since. */
  undoFuturesAck(key: string, status: FuturesPendingStatus, undoToken: string): Observable<void> {
    return this.http
      .post(`/api/portfolio/imports/sinopac-futures-statement/days/${key}/ack/undo`, { undo_token: undoToken }, {
        params: new HttpParams().set('status', status),
      })
      .pipe(map(() => undefined));
  }

  getRecalcStatus(): Observable<RecalcStatus> {
    return this.http.get<RecalcStatus>('/api/portfolio/imports/recalc/status');
  }

  triggerRecalc(range?: { start_date?: string; end_date?: string }): Observable<RecalcTriggerResponse> {
    return this.http.post<RecalcTriggerResponse>('/api/portfolio/imports/recalc', range ?? {});
  }

  getNetworthHistory(from?: string, to?: string, interval: 'day' | 'week' | 'month' = 'day'): Observable<NetworthPoint[]> {
    let params: HttpParams | undefined;

    if (from) {
      params = (params ?? new HttpParams()).set('from', from);
    }

    if (to) {
      params = (params ?? new HttpParams()).set('to', to);
    }

    if (interval !== 'day') {
      params = (params ?? new HttpParams()).set('interval', interval);
    }

    return this.http.get<NetworthPoint[]>('/api/portfolio/history', params ? { params } : {});
  }

  getCorporateActions(symbol?: string, from?: string, to?: string): Observable<CorporateAction[]> {
    let params: HttpParams | undefined;

    if (symbol) {
      params = (params ?? new HttpParams()).set('symbol', symbol);
    }
    if (from) {
      params = (params ?? new HttpParams()).set('from', from);
    }
    if (to) {
      params = (params ?? new HttpParams()).set('to', to);
    }

    return this.http.get<CorporateAction[]>(
      '/api/portfolio/corporate-actions',
      params ? { params } : {},
    );
  }

  getUpcomingEvents(from?: string): Observable<UpcomingEvent[]> {
    const params = from ? new HttpParams().set('from', from) : undefined;
    return this.http.get<UpcomingEvent[]>(
      '/api/portfolio/upcoming-events',
      params ? { params } : {},
    );
  }

  getSymbolNames(): Observable<Record<string, string>> {
    return this.http.get<Record<string, string>>('/api/portfolio/symbol-map/names');
  }

  triggerDividendBackfill(): Observable<{
    symbols_scanned: number;
    events_seen: number;
    cash_inserted: number;
    stock_inserted: number;
    skipped_no_holding: number;
  }> {
    return this.http.post<{
      symbols_scanned: number;
      events_seen: number;
      cash_inserted: number;
      stock_inserted: number;
      skipped_no_holding: number;
    }>('/api/portfolio/dividends/backfill', {});
  }

  getAccounts(opts: { in_currency?: string; include_inactive?: boolean } = {}): Observable<AccountsList> {
    return this.http.get<AccountsList>('/api/portfolio/accounts/', {
      params: buildParams(opts as Record<string, unknown>),
    });
  }

  createAccount(body: CreateBrokerAccount): Observable<BrokerAccount> {
    return this.http.post<BrokerAccount>('/api/portfolio/accounts/', body);
  }

  patchAccount(id: number, patch: PatchBrokerAccount): Observable<BrokerAccount> {
    return this.http.patch<BrokerAccount>(`/api/portfolio/accounts/${id}`, patch);
  }

  getCashTransactions(
    id: number,
    query: CashTransactionQuery & { merge_related?: boolean } = {},
  ): Observable<CashTransactionPaged> {
    return this.http.get<CashTransactionPaged>(`/api/portfolio/accounts/${id}/cash-transactions`, {
      params: buildParams(query as Record<string, unknown>),
    });
  }

  createCashTransaction(id: number, body: CreateCashTransaction): Observable<CashTransaction> {
    return this.http.post<CashTransaction>(`/api/portfolio/accounts/${id}/cash-transactions`, body);
  }

  deleteCashTransaction(accountId: number, txnId: number): Observable<{ deleted_id: number }> {
    return this.http.delete<{ deleted_id: number }>(`/api/portfolio/accounts/${accountId}/cash-transactions/${txnId}`);
  }

  getBalanceHistory(id: number, range: { date_from: string; date_to: string }): Observable<BalanceHistory> {
    return this.http.get<BalanceHistory>(`/api/portfolio/accounts/${id}/balance-history`, {
      params: buildParams(range),
    });
  }

  refreshFxRates(opts: {
    base_currencies?: string[];
    quote_currencies?: string[];
    asof?: string;
  } = {}): Observable<FxFetchResult> {
    return this.http.post<FxFetchResult>('/api/portfolio/fx/refresh', opts);
  }

  private cacheHoldings(holdings: StockHolding[]): void {
    this.holdingsCache.clear();
    for (const holding of holdings) {
      this.holdingsCache.set(holdingKey(holding), holding);
    }
  }

  private resolveHoldingKey(key: HoldingKey | HoldingIdentity): HoldingKey | undefined {
    if (typeof key === 'string') {
      return key.includes('|') ? key as HoldingKey : undefined;
    }
    return holdingKey(key);
  }
}
