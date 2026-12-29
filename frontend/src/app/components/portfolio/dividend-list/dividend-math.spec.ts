import { describe, expect, it } from 'vitest';

import { Dividend, DividendMatchLine } from '../../../models/portfolio.model';
import {
  dividendStatus,
  dividendTotals,
  dividendTwdAmount,
  hasMatchLines,
  matchLineBrokerCurrency,
  matchLineDisplay,
  matchReasonLabel,
  matchStateTag,
  netAmountLines,
  payLine,
  statusTag,
} from './dividend-math';

let nextId = 1;
function dv(overrides: Partial<Dividend>): Dividend {
  return { id: nextId++, symbol: '00878', amount: 0, ex_dividend_date: '2026-10-17', receipt_status: 'pending', ...overrides };
}

describe('dividend-math', () => {
  describe('dividendStatus', () => {
    it('maps pending, confirmed and unresolved to themselves', () => {
      expect(dividendStatus(dv({ receipt_status: 'pending' }))).toBe('pending');
      expect(dividendStatus(dv({ receipt_status: 'confirmed' }))).toBe('confirmed');
      expect(dividendStatus(dv({ receipt_status: 'unresolved' }))).toBe('unresolved');
    });

    it('maps legacy_unknown and a missing status to legacy', () => {
      expect(dividendStatus(dv({ receipt_status: 'legacy_unknown' }))).toBe('legacy');
      expect(dividendStatus(dv({ receipt_status: undefined }))).toBe('legacy');
    });

    it('returns null for a row that carries match_lines (no longer legacy)', () => {
      const line: DividendMatchLine = {
        state: 'matched',
        counted: true,
        rate_source: 'broker',
        currency: 'USD',
        day: '2026-04-15',
        amount: '7.00',
      };
      expect(dividendStatus(dv({ receipt_status: 'legacy_unknown', match_lines: [line] }))).toBeNull();
      expect(dividendStatus(dv({ receipt_status: undefined, match_lines: [line] }))).toBeNull();
      expect(dividendStatus(dv({ receipt_status: 'legacy_unknown', match_lines: [] }))).toBe('legacy');
    });
  });

  describe('statusTag', () => {
    it('uses the CONTEXT.md tags', () => {
      expect(statusTag('pending')).toBe('待收');
      expect(statusTag('confirmed')).toBe('已收款');
      expect(statusTag('legacy')).toBe('舊資料 · 未核實');
      expect(statusTag('unresolved')).toBe('待人工釐清');
    });
  });

  describe('dividendTwdAmount', () => {
    it('values a GBp (pence) amount in pounds: value / 100 × the per-pound fx', () => {
      expect(dividendTwdAmount('1234.5000', '40.5', 'GBp')).toBeCloseTo(499.9725, 10);
      expect(dividendTwdAmount(1234.5, 40.5, 'GBp')).toBeCloseTo(499.9725, 10);
    });

    it('does not divide GBP pounds or any other foreign currency (exact GBp match only)', () => {
      expect(dividendTwdAmount('1234.5', '40.5', 'GBP')).toBeCloseTo(49997.25, 8);
      expect(dividendTwdAmount('1234.5', '40.5', 'gbp')).toBeCloseTo(49997.25, 8);
      expect(dividendTwdAmount(7.8, 30.8, 'USD')).toBeCloseTo(240.24, 10);
    });

    it('returns a TWD or currency-less amount as is', () => {
      expect(dividendTwdAmount(9600, null, 'TWD')).toBe(9600);
      expect(dividendTwdAmount('9600', undefined, null)).toBe(9600);
    });

    it('returns null for a non-numeric amount or a GBp amount without a usable fx', () => {
      expect(dividendTwdAmount(null, '40.5', 'GBp')).toBeNull();
      expect(dividendTwdAmount('', '40.5', 'GBp')).toBeNull();
      expect(dividendTwdAmount('abc', '40.5', 'GBp')).toBeNull();
      expect(dividendTwdAmount('1234.5', null, 'GBp')).toBeNull();
      expect(dividendTwdAmount('1234.5', 0, 'GBp')).toBeNull();
      expect(dividendTwdAmount('1234.5', -1, 'GBp')).toBeNull();
    });
  });

  describe('dividendTotals', () => {
    it('values a GBp row in pounds and a GBP row as is', () => {
      const totals = dividendTotals([
        dv({ symbol: 'VOD', market: 'LSE', amount: '1234.5000' as unknown as number, currency: 'GBp', fx_rate_to_twd: '40.5', receipt_status: 'confirmed' }),
        dv({ symbol: 'VOD', market: 'LSE', amount: 12.34, currency: 'GBP', fx_rate_to_twd: '40.5', receipt_status: 'pending' }),
      ]);
      expect(totals.confirmed).toBeCloseTo(499.9725, 10);
      expect(totals.confirmedCount).toBe(1);
      expect(totals.pending).toBeCloseTo(499.77, 10);
      expect(totals.recorded).toBeCloseTo(499.9725, 10);
      expect(totals.foreignWithoutFx).toBe(0);
    });

    it('records confirmed + legacy and leaves pending out (spec scenario)', () => {
      const totals = dividendTotals([
        dv({ amount: 37578, receipt_status: 'confirmed' }),
        dv({ amount: 21342, receipt_status: 'legacy_unknown' }),
        dv({ amount: 14600, receipt_status: 'pending' }),
      ]);
      expect(totals).toEqual({
        confirmed: 37578, confirmedCount: 1,
        pending: 14600, pendingCount: 1,
        legacy: 21342, legacyCount: 1,
        recorded: 58920,
        foreignWithoutFx: 0,
      });
    });

    it('converts foreign rows by fx_rate_to_twd and counts rows without fx once, outside every bucket', () => {
      const totals = dividendTotals([
        dv({ amount: 9600, currency: 'TWD', receipt_status: 'confirmed' }),
        dv({ amount: 7.8, currency: 'USD', market: 'US', fx_rate_to_twd: '30.80', receipt_status: 'confirmed' }),
        dv({ amount: 5, currency: 'USD', market: 'US', fx_rate_to_twd: null, receipt_status: 'pending' }),
      ]);
      expect(totals.confirmed).toBeCloseTo(9840.24, 10);
      expect(totals.confirmedCount).toBe(2);
      expect(totals.pending).toBe(0);
      expect(totals.pendingCount).toBe(0);
      expect(totals.recorded).toBeCloseTo(9840.24, 10);
      expect(totals.foreignWithoutFx).toBe(1);
    });

    it('counts a missing status as legacy and an unresolved row nowhere', () => {
      const totals = dividendTotals([
        dv({ amount: 100, receipt_status: undefined }),
        dv({ amount: 400, receipt_status: 'unresolved' }),
        dv({ amount: 50, currency: 'USD', receipt_status: 'unresolved' }),
      ]);
      expect(totals).toEqual({
        confirmed: 0, confirmedCount: 0,
        pending: 0, pendingCount: 0,
        legacy: 100, legacyCount: 1,
        recorded: 100,
        foreignWithoutFx: 0,
      });
    });

    it('skips a TWD row whose amount does not parse without counting it as foreign', () => {
      const totals = dividendTotals([
        dv({ amount: 'n/a' as unknown as number, receipt_status: 'confirmed' }),
        dv({ amount: 'n/a' as unknown as number, currency: 'TWD', receipt_status: 'pending' }),
        dv({ amount: 300, receipt_status: 'confirmed' }),
      ]);
      expect(totals).toMatchObject({ confirmed: 300, confirmedCount: 1, pending: 0, pendingCount: 0, foreignWithoutFx: 0 });
    });

    it('excludes rows with match_lines from legacy totals and foreignWithoutFx, counting only rows without match lines', () => {
      const matchedLine: DividendMatchLine = {
        state: 'matched', counted: true, rate_source: 'broker', currency: 'USD', day: '2026-04-15', amount: '7.00',
      };
      const estimatedLine: DividendMatchLine = {
        state: 'estimated', counted: true, rate_source: 'estimate', currency: 'USD', day: '2026-04-15', amount: '10.00',
      };
      const totals = dividendTotals([
        dv({ symbol: 'ZZA', market: 'US', currency: 'USD', amount: 10, fx_rate_to_twd: '32', receipt_status: 'legacy_unknown', match_lines: [matchedLine] }),
        dv({ symbol: 'ZZB', market: 'US', currency: 'USD', amount: 12, fx_rate_to_twd: null, receipt_status: 'legacy_unknown', match_lines: [estimatedLine] }),
        dv({ symbol: 'ZZC', market: 'US', currency: 'USD', amount: 5, fx_rate_to_twd: '30', receipt_status: 'legacy_unknown' }),
        dv({ symbol: '0000T1', market: 'TW', currency: 'TWD', amount: 9600, receipt_status: 'confirmed' }),
      ]);
      expect(totals).toEqual({
        confirmed: 9600, confirmedCount: 1,
        pending: 0, pendingCount: 0,
        legacy: 150, legacyCount: 1,
        recorded: 9750,
        foreignWithoutFx: 0,
      });
    });
  });

  describe('payLine', () => {
    const accounts = (id: number) => (id === 7 ? '元大交割戶' : null);

    it('shows the scheduled payment date with its source on a pending row', () => {
      expect(payLine(dv({ payment_date: '2026-11-18', payment_date_source: 'TWSE 公告' }), accounts))
        .toEqual({ main: '預定 11/18', sub: 'TWSE 公告' });
      expect(payLine(dv({ payment_date: '2026-11-18', payment_date_source: null }), accounts))
        .toEqual({ main: '預定 11/18', sub: null });
    });

    it('shows the receipt date with the receiving account on a confirmed row', () => {
      expect(payLine(dv({ receipt_status: 'confirmed', payment_date: '2026-08-10', receipt_date: '2026-08-14', receipt_account_id: 7 }), accounts))
        .toEqual({ main: '收款 08/14', sub: '元大交割戶' });
      expect(payLine(dv({ receipt_status: 'confirmed', receipt_date: '2026-08-14', receipt_account_id: 99 }), accounts))
        .toEqual({ main: '收款 08/14', sub: null });
    });

    it('shows — without a usable date', () => {
      expect(payLine(dv({ payment_date: null }), accounts)).toEqual({ main: '—', sub: null });
      expect(payLine(dv({ receipt_status: 'confirmed', receipt_date: null, payment_date: '2026-08-10' }), accounts)).toEqual({ main: '—', sub: null });
    });

    it('renders the full date when its year differs from the ex-date year', () => {
      expect(payLine(dv({ ex_dividend_date: '2026-12-17', payment_date: '2027-01-08' }), accounts).main).toBe('預定 2027/01/08');
    });

    it('reads the dates from their string parts and an ex-date Date by its local year', () => {
      expect(payLine(dv({ ex_dividend_date: new Date(2026, 11, 31, 23, 30), payment_date: '2026-01-08T00:00:00+08:00' }), accounts).main)
        .toBe('預定 01/08');
      expect(payLine(dv({ ex_dividend_date: new Date(2026, 0, 1, 0, 30), payment_date: '2027-01-08' }), accounts).main)
        .toBe('預定 2027/01/08');
    });
  });

  describe('netAmountLines', () => {
    it('renders a TWD row as one grouped main line', () => {
      expect(netAmountLines(dv({ amount: 9600, currency: 'TWD' }))).toEqual({ main: '+9,600', sub: null, twd: 9600 });
      expect(netAmountLines(dv({ amount: 37578 }))).toEqual({ main: '+37,578', sub: null, twd: 37578 });
    });

    it('renders a foreign row with fx as the TWD figure over the native amount and rate', () => {
      const lines = netAmountLines(dv({ amount: 7.8, currency: 'USD', fx_rate_to_twd: '30.80' }));
      expect(lines.main).toBe('+240');
      expect(lines.sub).toBe('7.80 USD · 匯率 30.80');
      expect(lines.twd).toBeCloseTo(240.24, 10);
    });

    it('renders a GBp row from its pound value, the native amount in pence and the stored per-pound rate', () => {
      const lines = netAmountLines(dv({ symbol: 'VOD', market: 'LSE', amount: '1234.5000' as unknown as number, currency: 'GBp', fx_rate_to_twd: '40.5' }));
      expect(lines.main).toBe('+500');
      expect(lines.sub).toBe('1,234.5000 GBp · 匯率 40.50');
      expect(lines.twd).toBeCloseTo(499.9725, 10);
    });

    it('renders a GBP row without dividing', () => {
      const lines = netAmountLines(dv({ symbol: 'VOD', market: 'LSE', amount: 12.34, currency: 'GBP', fx_rate_to_twd: '40.5' }));
      expect(lines.main).toBe('+500');
      expect(lines.sub).toBe('12.34 GBP · 匯率 40.50');
      expect(lines.twd).toBeCloseTo(499.77, 10);
    });

    it('renders a foreign row without fx as the native amount over —', () => {
      expect(netAmountLines(dv({ amount: 7.8, currency: 'USD', fx_rate_to_twd: null }))).toEqual({ main: '+7.80 USD', sub: '—', twd: null });
    });
  });

  describe('match state mapping', () => {
    function ml(overrides: Partial<DividendMatchLine>): DividendMatchLine {
      return {
        state: 'matched',
        counted: true,
        rate_source: 'broker',
        broker: 'FIRSTRADE',
        symbol: 'ZZA',
        market: 'US',
        currency: 'USD',
        day: '2026-04-15',
        amount: '7.01',
        ...overrides,
      };
    }

    it('maps all seven match states to Chinese labels', () => {
      expect(matchStateTag('matched')).toBe('已對上');
      expect(matchStateTag('estimated')).toBe('估算中');
      expect(matchStateTag('overdue')).toBe('逾期');
      expect(matchStateTag('received_no_estimate')).toBe('有入帳無估算');
      expect(matchStateTag('ambiguous')).toBe('待確認');
      expect(matchStateTag('no_symbol')).toBe('無代號');
      expect(matchStateTag('tax_without_dividend')).toBe('只有扣稅');
    });

    it('maps every schema reason code to plain Chinese for ambiguous and tax_without_dividend only', () => {
      expect(matchReasonLabel('ambiguous', 'several_candidates')).toBe('有多筆符合條件的入帳');
      expect(matchReasonLabel('ambiguous', 'amount_mismatch')).toBe('入帳金額與估算差距過大');
      expect(matchReasonLabel('ambiguous', 'currency_mismatch')).toBe('入帳幣別與估算不同');
      expect(matchReasonLabel('ambiguous', 'payment_may_be_among_later_rows')).toBe('入帳可能落在較晚除息日');
      expect(matchReasonLabel('ambiguous', 'holder_unknown')).toBe('除息日前查無持股券商');
      expect(matchReasonLabel('tax_without_dividend', 'no_dividend_row')).toBe('同日查無對應股利入帳');
      expect(matchReasonLabel('tax_without_dividend', 'several_dividend_rows')).toBe('同日有多筆股利，無法指定歸屬');
      expect(matchReasonLabel('matched', 'amount_mismatch')).toBeNull();
      expect(matchReasonLabel('ambiguous', null)).toBeNull();
    });

    it('identifies rows with match_lines as losing the legacy label', () => {
      expect(hasMatchLines(dv({ symbol: 'ZZA', market: 'US', currency: 'USD', match_lines: [ml({})] }))).toBe(true);
      expect(hasMatchLines(dv({ symbol: 'ZZA', market: 'US', currency: 'USD', match_lines: [] }))).toBe(false);
      expect(hasMatchLines(dv({ symbol: '0000T1', market: 'TW', currency: 'TWD' }))).toBe(false);
    });

    it('prefers broker_currency when present and falls back to GBp -> GBP only when absent', () => {
      expect(matchLineBrokerCurrency(ml({ state: 'matched', currency: 'GBp', broker_currency: 'GBP' }))).toBe('GBP');
      expect(matchLineBrokerCurrency(ml({ state: 'matched', currency: 'GBp', broker_currency: null }))).toBe('GBP');
      expect(matchLineBrokerCurrency(ml({ state: 'matched', currency: 'GBp' }))).toBe('GBP');
      expect(matchLineBrokerCurrency(ml({ state: 'estimated', currency: 'GBp', broker_currency: null }))).toBe('GBp');
      expect(matchLineBrokerCurrency(ml({ state: 'matched', currency: 'USD', broker_currency: 'EUR' }))).toBe('EUR');
    });

    it('formats a foreign matched line with amount_twd as TWD main figure over native, rate, tax and gross', () => {
      expect(matchLineDisplay(ml({
        state: 'matched',
        gross: '100.00',
        tax: '30.00',
        net: '70.00',
        amount: '70.00',
        currency: 'USD',
        broker_currency: 'USD',
        fx_rate_to_twd: '32',
        amount_twd: '2240.00',
      }))).toEqual({
        main: '+2,240',
        nativeText: '70.00 USD · 匯率 32.00',
        taxText: '扣稅 30.00',
        grossText: '稅前 100.00 USD',
        noteText: null,
        detailParts: ['70.00 USD', '匯率 32.00', '扣稅 30.00', '稅前 100.00 USD'],
      });
    });

    it('formats a matched GBp estimate with broker_currency GBP and amount_twd', () => {
      expect(matchLineDisplay(ml({
        state: 'matched',
        gross: '12.50',
        tax: '1.88',
        net: '10.62',
        amount: '1062.00',
        currency: 'GBp',
        broker_currency: 'GBP',
        fx_rate_to_twd: '41',
        amount_twd: '435.42',
      }))).toEqual({
        main: '+435',
        nativeText: '10.62 GBP · 匯率 41.00',
        taxText: '扣稅 1.88',
        grossText: '稅前 12.50 GBP',
        noteText: null,
        detailParts: ['10.62 GBP', '匯率 41.00', '扣稅 1.88', '稅前 12.50 GBP'],
      });
    });

    it('falls back to native main figure when amount_twd is null or absent without multiplying in the browser', () => {
      expect(matchLineDisplay(ml({
        state: 'matched',
        gross: '10.01',
        tax: '3.00',
        net: '7.01',
        currency: 'USD',
        fx_rate_to_twd: '32',
        amount_twd: null,
      }))).toEqual({
        main: '+7.01 USD',
        nativeText: null,
        taxText: '扣稅 3.00',
        grossText: '稅前 10.01 USD',
        noteText: null,
        detailParts: ['扣稅 3.00', '稅前 10.01 USD'],
      });
    });

    it('formats matched GBp line broker amounts in GBP and omits zero tax and duplicate gross', () => {
      expect(matchLineDisplay(ml({ state: 'matched', gross: '12.50', tax: '0.00', net: '12.50', currency: 'GBp' }))).toEqual({
        main: '+12.50 GBP',
        nativeText: null,
        taxText: null,
        grossText: null,
        noteText: null,
        detailParts: [],
      });
    });

    it('prints no tax text when tax is zero (numeric or string) and shows the amount once', () => {
      expect(matchLineDisplay(ml({ state: 'matched', gross: '10.00', tax: '0.00', net: '10.00', currency: 'USD' }))).toEqual({
        main: '+10.00 USD',
        nativeText: null,
        taxText: null,
        grossText: null,
        noteText: null,
        detailParts: [],
      });
      expect(matchLineDisplay(ml({ state: 'matched', gross: 10, tax: 0, net: 10, currency: 'USD' }))).toEqual({
        main: '+10.00 USD',
        nativeText: null,
        taxText: null,
        grossText: null,
        noteText: null,
        detailParts: [],
      });
    });

    it('marks an uncounted matched line as 未計入 without a plus sign', () => {
      expect(matchLineDisplay(ml({ state: 'matched', counted: false, gross: '10.00', tax: '1.23', net: '8.77', currency: 'USD' }))).toEqual({
        main: '8.77 USD',
        nativeText: null,
        taxText: '扣稅 1.23',
        grossText: '稅前 10.00 USD',
        noteText: '未計入',
        detailParts: ['扣稅 1.23', '稅前 10.00 USD', '未計入'],
      });
      expect(matchLineDisplay(ml({ state: 'matched', counted: false, gross: '10.00', tax: '0.00', net: '10.00', currency: 'USD' }))).toEqual({
        main: '10.00 USD',
        nativeText: null,
        taxText: null,
        grossText: null,
        noteText: '未計入',
        detailParts: ['未計入'],
      });
    });

    it('applies one sign rule across all seven states: + when counted, no sign when not counted', () => {
      const states: DividendMatchLine['state'][] = [
        'matched',
        'estimated',
        'overdue',
        'received_no_estimate',
        'ambiguous',
        'no_symbol',
        'tax_without_dividend',
      ];
      for (const state of states) {
        const base: Partial<DividendMatchLine> =
          state === 'estimated' || state === 'overdue' || state === 'ambiguous'
            ? { state, estimate: '10.00', amount: '10.00', gross: null, tax: null, net: null }
            : { state, gross: '10.00', tax: '0.00', net: '10.00', amount: '10.00' };
        const counted = matchLineDisplay(ml({ ...base, counted: true }));
        const uncounted = matchLineDisplay(ml({ ...base, counted: false }));
        expect(counted.main, `${state} counted`).toBe('+10.00 USD');
        expect(uncounted.main, `${state} uncounted`).toBe('10.00 USD');
        expect(uncounted.noteText, `${state} uncounted note`).toContain('未計入');

        const countedTwd = matchLineDisplay(ml({ ...base, counted: true, amount_twd: '320.00', fx_rate_to_twd: '32' }));
        const uncountedTwd = matchLineDisplay(ml({ ...base, counted: false, amount_twd: '320.00', fx_rate_to_twd: '32' }));
        expect(countedTwd.main, `${state} counted TWD`).toBe('+320');
        expect(uncountedTwd.main, `${state} uncounted TWD`).toBe('320');
      }
    });

    it('formats estimated and overdue lines with TWD main and pre-tax caption (and native fallback without amount_twd)', () => {
      expect(matchLineDisplay(ml({
        state: 'estimated', estimate: '14.50', amount: '14.50', gross: null, tax: null, net: null,
        fx_rate_to_twd: '32', amount_twd: '464.00',
      }))).toEqual({
        main: '+464',
        nativeText: '14.50 USD · 匯率 32.00',
        taxText: null,
        grossText: null,
        noteText: '稅前估算',
        detailParts: ['14.50 USD', '匯率 32.00', '稅前估算'],
      });
      expect(matchLineDisplay(ml({
        state: 'overdue', estimate: '8.20', amount: '8.20', gross: null, tax: null, net: null,
        fx_rate_to_twd: '30', amount_twd: '246.00',
      }))).toEqual({
        main: '+246',
        nativeText: '8.20 USD · 匯率 30.00',
        taxText: null,
        grossText: null,
        noteText: '稅前估算',
        detailParts: ['8.20 USD', '匯率 30.00', '稅前估算'],
      });
      expect(matchLineDisplay(ml({
        state: 'estimated', estimate: '14.50', amount: '14.50', gross: null, tax: null, net: null,
      }))).toEqual({
        main: '+14.50 USD',
        nativeText: null,
        taxText: null,
        grossText: null,
        noteText: '稅前估算',
        detailParts: ['稅前估算'],
      });
    });

    it('formats an uncounted ambiguous share line as pre-tax estimate not counted', () => {
      expect(matchLineDisplay(ml({ state: 'ambiguous', reason: 'amount_mismatch', counted: false, estimate: '20.00', amount: '20.00' }))).toEqual({
        main: '20.00 USD',
        nativeText: null,
        taxText: null,
        grossText: null,
        noteText: '稅前估算 · 未計入',
        detailParts: ['稅前估算', '未計入'],
      });
    });
  });
});
