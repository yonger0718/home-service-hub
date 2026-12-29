import { describe, expect, it } from 'vitest';

import { Dividend, DividendMatchLine } from '../../../models/portfolio.model';
import { stockSquare } from '../square';
import { brokerOnlyLineView, deductionLine, dividendRow, exDateLabel, matchStateTagVariant, matchesStatus, perShareLine, statusTagVariant } from './dividend-rows';

let nextId = 1;
function dv(overrides: Partial<Dividend>): Dividend {
  return { id: nextId++, symbol: '00878', amount: 9600, ex_dividend_date: '2026-10-17', receipt_status: 'pending', ...overrides };
}

const noAccounts = () => null;

describe('dividend rows', () => {
  describe('exDateLabel', () => {
    it('reads a string from its own parts and a Date from its local parts', () => {
      expect(exDateLabel('2026-10-17')).toBe('2026/10/17');
      expect(exDateLabel('2026-10-17T23:30:00Z')).toBe('2026/10/17');
      expect(exDateLabel(new Date(2025, 2, 16))).toBe('2025/03/16');
    });
  });

  describe('perShareLine', () => {
    it('keeps 2–4 fraction digits and groups the quantity', () => {
      expect(perShareLine(dv({ cash_dividend_per_share: 0.48, quantity_at_record_date: 20000 }))).toBe('0.48 × 20,000');
      expect(perShareLine(dv({ cash_dividend_per_share: 0.042, quantity_at_record_date: 1000 }))).toBe('0.042 × 1,000');
      expect(perShareLine(dv({ cash_dividend_per_share: 0.0421, quantity_at_record_date: 1000 }))).toBe('0.0421 × 1,000');
      expect(perShareLine(dv({ cash_dividend_per_share: 3.1, quantity_at_record_date: 1000 }))).toBe('3.10 × 1,000');
    });

    it('drops the quantity when it is missing and falls back to 現金股利 without a per-share figure', () => {
      expect(perShareLine(dv({ cash_dividend_per_share: 0.0001, quantity_at_record_date: undefined }))).toBe('0.0001');
      expect(perShareLine(dv({ cash_dividend_per_share: undefined, quantity_at_record_date: 1000 }))).toBe('現金股利');
    });

    it('suffixes the currency on a foreign row', () => {
      expect(perShareLine(dv({ currency: 'USD', cash_dividend_per_share: 0.26, quantity_at_record_date: 30 }))).toBe('0.26 USD × 30');
    });
  });

  describe('deductionLine', () => {
    it('lists only the deductions above zero', () => {
      expect(deductionLine(dv({ fee: 10, tax: 202 }))).toBe('匯費 10 · 補充保費 202');
      expect(deductionLine(dv({ fee: 0, tax: 1202 }))).toBe('補充保費 1,202');
      expect(deductionLine(dv({ fee: 10 }))).toBe('匯費 10');
      expect(deductionLine(dv({ fee: 0, tax: 0 }))).toBeNull();
      expect(deductionLine(dv({}))).toBeNull();
    });

    it('formats a foreign row in its own currency', () => {
      expect(deductionLine(dv({ currency: 'USD', tax: 2.34 }))).toBe('補充保費 2.34 USD');
    });
  });

  describe('statusTagVariant', () => {
    it('maps each status to an existing tag variant', () => {
      expect(statusTagVariant('pending')).toBe('primary');
      expect(statusTagVariant('confirmed')).toBe('dividend');
      expect(statusTagVariant('legacy')).toBe('neutral');
      expect(statusTagVariant('unresolved')).toBe('warning');
    });
  });

  describe('matchesStatus', () => {
    it('keeps unresolved rows and rows with match_lines only under 全部 and counts a missing status without match lines as 舊資料', () => {
      const unresolved = dv({ receipt_status: 'unresolved' });
      expect(matchesStatus(unresolved, 'all')).toBe(true);
      for (const filter of ['pending', 'confirmed', 'legacy'] as const) expect(matchesStatus(unresolved, filter)).toBe(false);
      const withMatch = dv({
        symbol: 'ZZA',
        market: 'US',
        currency: 'USD',
        receipt_status: 'legacy_unknown',
        match_lines: [{ state: 'matched', counted: true, rate_source: 'broker', currency: 'USD', day: '2026-04-20', amount: '7.00' }],
      });
      expect(matchesStatus(withMatch, 'all')).toBe(true);
      for (const filter of ['pending', 'confirmed', 'legacy'] as const) expect(matchesStatus(withMatch, filter)).toBe(false);
      expect(matchesStatus(dv({ receipt_status: undefined }), 'legacy')).toBe(true);
      expect(matchesStatus(dv({ receipt_status: 'legacy_unknown' }), 'legacy')).toBe(true);
      expect(matchesStatus(dv({ receipt_status: 'pending' }), 'pending')).toBe(true);
      expect(matchesStatus(dv({ receipt_status: 'pending' }), 'confirmed')).toBe(false);
    });
  });

  describe('dividendRow', () => {
    it('builds a pending row: square, name + code, ex-date, schedule, per-share, deductions, primary amount', () => {
      const d = dv({ id: 5, cash_dividend_per_share: 0.48, quantity_at_record_date: 20000, tax: 202,
        payment_date: '2026-11-18', payment_date_source: 'TWSE 公告' });
      expect(dividendRow(d, '國泰永續高股息', noAccounts)).toEqual({
        id: 5,
        status: 'pending',
        square: stockSquare('00878', '國泰永續高股息'),
        primary: '國泰永續高股息 00878',
        exDate: '2026/10/17',
        dateLine: '除息 2026/10/17 · 預定 11/18',
        pay: { main: '預定 11/18', sub: 'TWSE 公告' },
        perShare: '0.48 × 20,000',
        deductions: '補充保費 202',
        net: { main: '+9,600', sub: null },
        netClass: 'primary',
        tag: { text: '待收', variant: 'primary' },
        matchLines: [],
        reviewReason: null,
        sourceCorrected: false,
      });
    });

    it('uses the dividend colour for confirmed and legacy rows and the account name under the receipt date', () => {
      const confirmed = dividendRow(dv({ receipt_status: 'confirmed', receipt_date: '2026-11-20', receipt_account_id: 7 }), null, (id: number) => (id === 7 ? '元大交割戶' : null));
      expect(confirmed).toMatchObject({ primary: '00878', netClass: 'dividend', pay: { main: '收款 11/20', sub: '元大交割戶' }, tag: { text: '已收款' } });
      expect(confirmed.dateLine).toBe('除息 2026/10/17 · 收款 11/20');
      expect(dividendRow(dv({ receipt_status: 'legacy_unknown' }), null, noAccounts))
        .toMatchObject({ netClass: 'dividend', tag: { text: '舊資料 · 未核實', variant: 'neutral' }, dateLine: '除息 2026/10/17' });
    });

    it('keeps the review reason and flags a source correction', () => {
      const row = dividendRow(dv({ receipt_status: 'unresolved', review_reason: 'Synthetic review', source_correction: { amount: 1 } }), null, noAccounts);
      expect(row).toMatchObject({ reviewReason: 'Synthetic review', sourceCorrected: true, tag: { text: '待人工釐清', variant: 'warning' } });
    });

    it('shows a foreign row in TWD over its native amount, or native over — without fx', () => {
      expect(dividendRow(dv({ currency: 'USD', amount: 7.8, fx_rate_to_twd: '30.80' }), null, noAccounts).net).toEqual({ main: '+240', sub: '7.80 USD · 匯率 30.80' });
      expect(dividendRow(dv({ currency: 'USD', amount: 7.8, fx_rate_to_twd: null }), null, noAccounts).net).toEqual({ main: '+7.80 USD', sub: '—' });
    });

    it('drops the legacy tag and builds per-broker match line views with TWD main and native caption when amount_twd is present', () => {
      const matchedLine: DividendMatchLine = {
        state: 'matched',
        counted: true,
        rate_source: 'broker',
        broker: 'FIRSTRADE',
        symbol: 'ZZA',
        market: 'US',
        currency: 'USD',
        broker_currency: 'USD',
        fx_rate_to_twd: '32',
        amount_twd: '2240.00',
        day: '2026-04-20',
        paid_date: '2026-04-20',
        ex_date: '2026-04-10',
        amount: '70.00',
        estimate: '100.00',
        gross: '100.00',
        tax: '30.00',
        net: '70.00',
      };
      const estimatedLine: DividendMatchLine = {
        state: 'estimated',
        counted: true,
        rate_source: 'estimate',
        broker: 'IB',
        symbol: 'ZZA',
        market: 'US',
        currency: 'USD',
        fx_rate_to_twd: '30',
        amount_twd: '150.00',
        day: '2026-04-10',
        ex_date: '2026-04-10',
        amount: '5.00',
        estimate: '5.00',
      };
      const row = dividendRow(
        dv({
          symbol: 'ZZA',
          market: 'US',
          currency: 'USD',
          amount: 105,
          ex_dividend_date: '2026-04-10',
          receipt_status: 'legacy_unknown',
          match_lines: [matchedLine, estimatedLine],
        }),
        null,
        noAccounts,
      );
      expect(row.status).toBeNull();
      expect(row.tag).toBeNull();
      expect(row.matchLines).toEqual([
        {
          state: 'matched',
          broker: 'Firstrade',
          paidLabel: '入帳 04/20',
          amount: '+2,240',
          amountClass: 'dividend',
          nativeText: '70.00 USD · 匯率 32.00',
          taxText: '扣稅 30.00',
          grossText: '稅前 100.00 USD',
          noteText: null,
          detailParts: ['70.00 USD', '匯率 32.00', '扣稅 30.00', '稅前 100.00 USD'],
          detailCaption: '70.00 USD · 匯率 32.00 · 扣稅 30.00 · 稅前 100.00 USD',
          phoneCaption: '70.00 USD · 匯率 32.00 · 扣稅 30.00 · 稅前 100.00 USD',
          tag: { text: '已對上', variant: 'success' },
          reasonText: null,
          counted: true,
        },
        {
          state: 'estimated',
          broker: 'IB',
          paidLabel: null,
          amount: '+150',
          amountClass: 'primary',
          nativeText: '5.00 USD · 匯率 30.00',
          taxText: null,
          grossText: null,
          noteText: '稅前估算',
          detailParts: ['5.00 USD', '匯率 30.00', '稅前估算'],
          detailCaption: '5.00 USD · 匯率 30.00 · 稅前估算',
          phoneCaption: '5.00 USD · 匯率 30.00 · 稅前估算',
          tag: { text: '估算中', variant: 'primary' },
          reasonText: null,
          counted: true,
        },
      ]);
    });

    it('marks an uncounted matched line muted with 未計入 and no plus sign', () => {
      const row = dividendRow(
        dv({
          symbol: 'ZZK',
          market: 'US',
          currency: 'USD',
          amount: 10,
          ex_dividend_date: '2026-04-10',
          receipt_status: 'legacy_unknown',
          match_lines: [{
            state: 'matched',
            counted: false,
            rate_source: 'broker',
            broker: 'FIRSTRADE',
            symbol: 'ZZK',
            market: 'US',
            currency: 'USD',
            day: '2026-04-20',
            paid_date: '2026-04-20',
            amount: '10.00',
            estimate: '10.00',
            gross: '10.00',
            tax: '0.00',
            net: '10.00',
          }],
        }),
        null,
        noAccounts,
      );
      expect(row.matchLines[0]).toMatchObject({
        amount: '10.00 USD',
        amountClass: 'muted',
        taxText: null,
        grossText: null,
        noteText: '未計入',
        detailCaption: '未計入',
        phoneCaption: '未計入',
        tag: { text: '已對上', variant: 'success' },
        counted: false,
      });
    });

    it('maps every match state to an existing semantic tag variant', () => {
      expect(matchStateTagVariant('matched')).toBe('success');
      expect(matchStateTagVariant('estimated')).toBe('primary');
      expect(matchStateTagVariant('overdue')).toBe('danger');
      expect(matchStateTagVariant('received_no_estimate')).toBe('accent');
      expect(matchStateTagVariant('ambiguous')).toBe('warning');
      expect(matchStateTagVariant('no_symbol')).toBe('warning');
      expect(matchStateTagVariant('tax_without_dividend')).toBe('warning');
    });
  });

  describe('brokerOnlyLineView', () => {
    it('maps received_no_estimate, no_symbol, and counted/uncounted tax_without_dividend lines', () => {
      expect(brokerOnlyLineView({
        state: 'received_no_estimate',
        counted: true,
        rate_source: 'broker',
        broker: 'FIRSTRADE',
        symbol: 'ZZB',
        market: 'US',
        currency: 'USD',
        broker_currency: 'USD',
        fx_rate_to_twd: '31',
        amount_twd: '217.00',
        day: '2026-05-12',
        amount: '7.00',
        gross: '10.00',
        tax: '3.00',
        net: '7.00',
      })).toEqual({
        day: '2026/05/12',
        symbol: 'ZZB',
        broker: 'Firstrade',
        gross: '10.00 USD',
        tax: '3.00 USD',
        net: '+217',
        netSub: '7.00 USD · 匯率 31.00',
        tag: { text: '有入帳無估算', variant: 'accent' },
        reasonText: null,
        counted: true,
        countedText: '計入合計',
      });

      // Older API fallback without amount_twd: native net stays main.
      expect(brokerOnlyLineView({
        state: 'received_no_estimate',
        counted: true,
        rate_source: 'broker',
        broker: 'FIRSTRADE',
        symbol: 'ZZB',
        market: 'US',
        currency: 'USD',
        day: '2026-05-12',
        amount: '7.00',
        gross: '10.00',
        tax: '3.00',
        net: '7.00',
      })).toMatchObject({
        net: '+7.00 USD',
        netSub: null,
      });

      expect(brokerOnlyLineView({
        state: 'no_symbol',
        counted: false,
        rate_source: 'broker',
        broker: 'IB',
        symbol: null,
        currency: 'USD',
        day: '2026-05-14',
        amount: '4.50',
        gross: '4.50',
        tax: '0.00',
        net: '4.50',
      })).toMatchObject({
        day: '2026/05/14',
        symbol: '無代號',
        broker: 'IB',
        gross: '4.50 USD',
        tax: '—',
        net: '4.50 USD',
        netSub: null,
        tag: { text: '無代號', variant: 'warning' },
        countedText: '未計入',
      });

      // Uncounted tax_without_dividend keeps — even when amount_twd is present.
      expect(brokerOnlyLineView({
        state: 'tax_without_dividend',
        reason: 'no_dividend_row',
        counted: false,
        rate_source: 'broker',
        broker: 'FIRSTRADE',
        symbol: 'ZZC',
        currency: 'USD',
        broker_currency: 'USD',
        fx_rate_to_twd: '31',
        amount_twd: '-46.50',
        day: '2026-05-16',
        amount: '-1.50',
        gross: null,
        tax: '1.50',
        net: null,
      })).toMatchObject({
        day: '2026/05/16',
        symbol: 'ZZC',
        broker: 'Firstrade',
        gross: '—',
        tax: '1.50 USD',
        net: '—',
        netSub: null,
        tag: { text: '只有扣稅', variant: 'warning' },
        reasonText: '同日查無對應股利入帳',
        countedText: '未計入',
      });

      // Counted tax_without_dividend shows negative TWD over negative native figure + rate.
      expect(brokerOnlyLineView({
        state: 'tax_without_dividend',
        reason: 'several_dividend_rows',
        counted: true,
        rate_source: 'broker',
        broker: 'FIRSTRADE',
        symbol: 'ZZD',
        currency: 'USD',
        broker_currency: 'USD',
        fx_rate_to_twd: '31',
        amount_twd: '-93.00',
        day: '2026-05-18',
        amount: '-3.00',
        gross: null,
        tax: '3.00',
        net: null,
      })).toEqual({
        day: '2026/05/18',
        symbol: 'ZZD',
        broker: 'Firstrade',
        gross: '—',
        tax: '3.00 USD',
        net: '−93',
        netSub: '−3.00 USD · 匯率 31.00',
        tag: { text: '只有扣稅', variant: 'warning' },
        reasonText: '同日有多筆股利，無法指定歸屬',
        counted: true,
        countedText: '計入合計',
      });
    });
  });
});
