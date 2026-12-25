import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { beforeEach, describe, expect, it } from 'vitest';

import { holdingKey, PortfolioSummary, StockHolding } from '../models/portfolio.model';
import { PortfolioService } from './portfolio.service';

describe('PortfolioService', () => {
  let service: PortfolioService;
  let httpMock: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting(), PortfolioService],
    });
    service = TestBed.inject(PortfolioService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  it('sends the confirmation value as a form field only when there is one', () => {
    const file = new File(['x'], 'ft.csv');
    service.uploadBrokerCsv(file, true).subscribe();
    const dry = httpMock.expectOne('/api/portfolio/imports/csv?dry_run=true');
    expect((dry.request.body as FormData).has('confirmation')).toBe(false);
    service.uploadBrokerCsv(file, false, 'value-1').subscribe();
    const real = httpMock.expectOne('/api/portfolio/imports/csv?dry_run=false');
    expect((real.request.body as FormData).get('confirmation')).toBe('value-1');
    service.uploadCsv('transactions', file, false, true, {}, [], 'value-2').subscribe();
    const csv = httpMock.expectOne('/api/portfolio/imports/transactions?dry_run=false&has_header=true');
    expect((csv.request.body as FormData).get('confirmation')).toBe('value-2');
  });

  it('reads the 國泰 pending days and latest runs', () => {
    service.getCathayPending().subscribe();
    const pending = httpMock.expectOne('/api/portfolio/imports/cathay-statement/pending');
    expect(pending.request.method).toBe('GET');
    pending.flush({ items: [], total: 0, truncated: false });
    service.getCathayRuns().subscribe();
    const runs = httpMock.expectOne('/api/portfolio/imports/cathay-statement/runs/latest');
    expect(runs.request.method).toBe('GET');
    runs.flush({ latest: null, latest_ok: null });
  });

  it('reads the 永豐期貨 pending items and latest runs', () => {
    service.getFuturesPending().subscribe();
    const pending = httpMock.expectOne('/api/portfolio/imports/sinopac-futures-statement/pending');
    expect(pending.request.method).toBe('GET');
    pending.flush({ items: [], total: 0, truncated: false });
    service.getFuturesRuns().subscribe();
    const runs = httpMock.expectOne('/api/portfolio/imports/sinopac-futures-statement/runs/latest');
    expect(runs.request.method).toBe('GET');
    runs.flush({ latest: null, latest_ok: null });
  });

  it('acks one futures incident with ?status= and reads the undo token (#426)', () => {
    let done = 0;
    let value: unknown = 'unset';
    service.ackFuturesItem('2026-03', 'findings').subscribe({ next: v => (value = v), complete: () => done++ });
    const req = httpMock.expectOne(r => r.url === '/api/portfolio/imports/sinopac-futures-statement/days/2026-03/ack');
    expect(req.request.method).toBe('POST');
    expect(req.request.params.get('status')).toBe('findings');
    req.flush({ undo_token: 'fictional.token' });
    expect(value).toEqual({ undo_token: 'fictional.token' });
    expect(done).toBe(1);
  });

  it('復原 posts the undo token to …/ack/undo (futures: with the status; 國泰: by date)', () => {
    let done = 0;
    service.undoFuturesAck('2026-03', 'findings', 'fictional.token').subscribe({ complete: () => done++ });
    const f = httpMock.expectOne(r => r.url === '/api/portfolio/imports/sinopac-futures-statement/days/2026-03/ack/undo');
    expect(f.request.method).toBe('POST');
    expect(f.request.params.get('status')).toBe('findings');
    expect(f.request.body).toEqual({ undo_token: 'fictional.token' });
    f.flush({});
    service.undoCathayAck('2026-10-28', 'fictional.token').subscribe({ complete: () => done++ });
    const c = httpMock.expectOne('/api/portfolio/imports/cathay-statement/days/2026-10-28/ack/undo');
    expect(c.request.method).toBe('POST');
    expect(c.request.body).toEqual({ undo_token: 'fictional.token' });
    c.flush({});
    expect(done).toBe(2);
  });

  it('reads the futures summary, sending as_of only when given', () => {
    service.getFuturesSummary().subscribe();
    const plain = httpMock.expectOne(r => r.url === '/api/portfolio/futures/summary');
    expect(plain.request.params.has('as_of')).toBe(false);
    plain.flush({ as_of: '2026-11-23', value: null, latest_daily: null, month: null });
    service.getFuturesSummary('2026-10-31').subscribe();
    const dated = httpMock.expectOne(r => r.url === '/api/portfolio/futures/summary');
    expect(dated.request.params.get('as_of')).toBe('2026-10-31');
    dated.flush({ as_of: '2026-10-31', value: null, latest_daily: null, month: null });
  });

  it('reads the futures cumulative series with a plain GET', () => {
    let body: unknown;
    service.getFuturesCumulative().subscribe(v => (body = v));
    const req = httpMock.expectOne('/api/portfolio/futures/cumulative');
    expect(req.request.method).toBe('GET');
    expect(req.request.params.keys()).toEqual([]);
    const response = {
      start: '2024-08',
      points: [{ date: '2024-08-31', pnl: '0.0000' }, { date: '2026-11-25', pnl: '2000.0000' }],
      latest: { date: '2026-11-25', pnl: '2000.0000' },
      ends_early: null,
    };
    req.flush(response);
    expect(body).toEqual(response);
  });

  it('acks a 國泰 day with a body-less POST', () => {
    service.ackCathayDay('2026-10-28').subscribe();
    const req = httpMock.expectOne('/api/portfolio/imports/cathay-statement/days/2026-10-28/ack');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toBeNull();
    req.flush({ trade_date: '2026-10-28', ack_status: 'acked', undo_token: 'fictional.token' });
  });

  it('caches same-symbol holdings by composite key', () => {
    const tw = buildHolding({ symbol: 'AAPL', market: 'TW' });
    const us = buildHolding({ symbol: 'AAPL', market: 'US' });

    service.getSummary().subscribe();
    const req = httpMock.expectOne('/api/portfolio/summary');
    req.flush(buildSummary([tw, us]));

    expect(service.getCachedHolding(holdingKey(tw))).toEqual(tw);
    expect(service.getCachedHolding(holdingKey(us))).toEqual(us);
    expect(service.getCachedHoldings()).toHaveLength(2);
    expect(service.getCachedHolding('AAPL' as any)).toBeUndefined();
  });
});

function buildSummary(holdings: StockHolding[]): PortfolioSummary {
  return {
    total_market_value: 1000,
    total_cash_twd: '0',
    total_assets_twd: '1000',
    total_cost: 900,
    total_unrealized_pnl: 100,
    total_unrealized_pnl_percent: 11.11,
    total_day_pnl: 10,
    total_dividends: 20,
    total_realized_pnl: 0,
    portfolio_xirr: 0.5,
    portfolio_xirr_1m: 0.01,
    portfolio_xirr_3m: 0.0321,
    portfolio_xirr_1y: 0.1234,
    portfolio_xirr_ytd: 0.04,
    holdings,
  };
}

function buildHolding(overrides: Partial<StockHolding> = {}): StockHolding {
  return {
    symbol: '2330',
    market: 'TW',
    name: '台積電',
    total_quantity: 10,
    avg_cost: 500,
    current_price: 650,
    market_value: 6500,
    unrealized_pnl: 1500,
    unrealized_pnl_percent: 30,
    day_change_amount: 5,
    day_change_percent: 0.77,
    day_pnl: 50,
    total_dividends: 100,
    total_pnl_with_dividend: 1600,
    native_close: 650,
    native_currency: 'TWD',
    live_fx_rate_to_twd: null,
    avg_cost_native: null,
    market_value_native: null,
    unrealized_pnl_native: null,
    unrealized_pnl_percent_native: null,
    total_dividends_native: null,
    total_pnl_with_dividend_native: null,
    xirr: 0.5,
    xirr_1m: 0.01,
    xirr_3m: 0.0321,
    xirr_1y: 0.1234,
    xirr_ytd: 0.04,
    ...overrides,
  };
}
