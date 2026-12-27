import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { AccountInput, ImportRun, LedgerAccount } from '../../../models/accounting.model';
import { ACCOUNT_LOGOS } from '../../../theme/account-logos';
import { AccountingService } from '../../../services/accounting.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { AccountsOverviewService } from './accounts-overview.service';
import { AccountingAccountsComponent, buildAccountGroups } from './accounts';

function account(fields: Record<string, unknown>): LedgerAccount {
  return {
    id: 0, name: '', currency: 'TWD', opening_balance: '0', balance: '0', balance_main: '0', balance_kind: 'ledger',
    stale: false, valuation: null, entry_count: 1,
    group_id: 1, group_name: '現金', icon: '👛', color: null, is_archived: false, include_in_total: true,
    is_credit: false, closing_day: null, due_rule: null, due_value: null, credit_limit: null,
    combined_account_id: null, credit_sharing_id: null, auto_pay_account_id: null, fx_fee_pct: null,
    sort_order: 0, moze_id: null, available_credit: null, rule_summaries: [], settings_locally_edited: false, logo_hash: null,
    ...fields,
  } as unknown as LedgerAccount;
}

const CARD = { group_id: 3, group_name: '信用卡', icon: '💳', is_credit: true };
const ACCOUNTS = [
  account({ id: 1, name: '錢包', balance: '3070', balance_main: '3070' }),
  account({ id: 2, name: '日幣現金', currency: 'JPY', icon: '💴', balance: '53635', balance_main: '11156' }),
  account({ ...CARD, id: 10, name: '玉山信用卡', icon: '🏔', closing_day: 15, due_rule: 'days_after_closing', due_value: 20, credit_limit: '300000', available_credit: '251678', balance: '-5513', balance_main: '-5513' }),
  account({ ...CARD, id: 11, name: '玉山 Only', combined_account_id: 10, balance: '-4905', balance_main: '-4905', rule_summaries: ['一般 3.2%', '餐飲/國外 5.2%'] }),
  account({ ...CARD, id: 12, name: '玉山 UNI', combined_account_id: 10, balance: '-27218', balance_main: '-27218' }),
  account({ ...CARD, id: 13, name: '玉山 U Bear', combined_account_id: 10, balance: '-6726', balance_main: '-6726' }),
  account({ id: 20, name: 'Pi 拍錢包 P幣', group_id: 6, group_name: '紅利點數', icon: '⭐', include_in_total: false, balance: '2500', balance_main: '2500' }),
];

const LATEST = {
  id: 1, status: 'succeeded', started_at: '2026-10-02T03:33:00+08:00', finished_at: '2026-10-02T03:34:00+08:00',
  file_name: 'MOZE_4.0.zip', file_sha256: 'a'.repeat(64), row_count: 7553,
  summary: { kind: 'moze_backup', needs_review: { count: 2, reasons: {} } },
} as unknown as ImportRun;

describe('AccountingAccountsComponent', () => {
  let http: HttpTestingController;

  beforeEach(async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 9, 2, 10, 0));
    await TestBed.configureTestingModule({
      imports: [AccountingAccountsComponent],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    TestBed.inject(LayoutModeService).set(null);
    // Tests that do not care about the open-payables read leave it unanswered (it never gates the page).
    for (const req of http.match('/api/accounting/accounts/debts')) {
      req.flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
    }
    // 自動扣繳 (switch + rows) never gates the page either; tests that do not care leave it (switch off, no row).
    for (const req of http.match('/api/accounting/settings/reconciliation')) {
      req.flush({ auto_pay: { enabled: false, enabled_from: null } });
    }
    for (const req of http.match(r => r.url === '/api/accounting/reconciliation/auto-pay')) {
      req.flush([]);
    }
    // The business-day calendar is read once per session and never gates the page; tests that do not care leave it.
    for (const req of http.match(r => r.url === '/api/accounting/calendar/business-days')) {
      req.flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
    }
    http.verify();
    vi.useRealTimers();
  });

  /**
   * Answers every open statement read (`BillingService`): summary spend per card id (default 0, i.e. nothing to pay)
   * and the payments made in its payment window (closing → day before the next closing, capped at today).
   * `statementTotal` is the imported bank statement's total; without it the bill is the ledger's estimate.
   */
  function flushBills(bills: Record<number, { spend: string; payments?: string[]; statementTotal?: string }> = {}): void {
    for (const req of http.match(r => /^\/api\/accounting\/accounts\/\d+\/summary$/.test(r.url))) {
      const id = Number(req.request.url.split('/')[4]);
      const spend = bills[id]?.spend ?? '0';
      req.flush({
        account_id: id, currency: 'TWD', date_from: req.request.params.get('date_from'), date_to: req.request.params.get('date_to'),
        spend, income: '0', rewards: '0', net: spend, end_balance: spend, count: 1,
        charges: spend, statement_total: bills[id]?.statementTotal ?? null,
      });
    }
    for (const req of http.match(r => /^\/api\/accounting\/accounts\/\d+\/entries$/.test(r.url))) {
      const id = Number(req.request.url.split('/')[4]);
      expect(req.request.params.get('kind')).toBe('transfer_in');
      const payments = bills[id]?.payments ?? [];
      req.flush({
        items: payments.map((amount, index) => ({ id: 500 + index, kind: 'transfer_in', amount, account_id: id })),
        total: payments.length, limit: 100, offset: 0,
      });
    }
  }

  /** Answers the open-payables read: a summary body, or null for a failed read (the page falls back to today's totals). */
  function flushDebts(body: object | null = null): void {
    const req = http.expectOne('/api/accounting/accounts/debts');
    if (body === null) {
      req.flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
    } else {
      req.flush(body);
    }
  }

  function debtsBody(open: string, count: number, unconverted: { currency: string; amount: string }[] = []) {
    return {
      main_currency: 'TWD',
      payables: { open_main: open, count, unconverted },
      receivables: { open_main: '0', count: 0, unconverted: [] },
    };
  }

  function render(
    accounts: LedgerAccount[],
    latest: ImportRun | null,
    bills: Record<number, { spend: string; payments?: string[]; statementTotal?: string }> = {},
    debts: object | null = null,
  ): ComponentFixture<AccountingAccountsComponent> {
    const fixture = TestBed.createComponent(AccountingAccountsComponent);
    fixture.detectChanges();
    http.expectOne(r => r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true')).flush(accounts);
    const latestReq = http.expectOne('/api/accounting/imports/latest');
    if (latest) {
      latestReq.flush(latest);
    } else {
      latestReq.flush({ detail: 'no import has run yet' }, { status: 404, statusText: 'Not Found' });
    }
    http.expectOne('/api/accounting/preference').flush({
      expense_income_colors: 'red_green', keypad_layout: 'calculator', week_start: 0, main_currency: 'TWD',
      hide_rewards_on_timeline: false, abbreviate_totals: true,
    });
    flushDebts(debts);
    fixture.detectChanges();
    flushBills(bills);
    fixture.detectChanges();
    return fixture;
  }

  function rows(el: HTMLElement): HTMLElement[] {
    return Array.from(el.querySelectorAll<HTMLElement>('.acc-row'));
  }

  it('shows the brand logo instead of the emoji when the account has one', () => {
    const el = render([
      account({ id: 1, name: '錢包' }),
      account({ id: 3, name: '玉山銀行', icon: '🏦', logo: ACCOUNT_LOGOS[0].slug }),
    ], null).nativeElement as HTMLElement;
    const row = (id: number) => el.querySelector(`a.acc-row[href="/accounting/accounts/${id}"]`)!;
    expect(row(3).querySelector('app-account-icon.ico img')?.getAttribute('src')).toContain(ACCOUNT_LOGOS[0].file);
    expect(row(3).querySelector('app-account-icon.ico')?.textContent).not.toContain('🏦');
    expect(row(1).querySelector('app-account-icon.ico img')).toBeNull();
    expect(row(1).querySelector('app-account-icon.ico')?.textContent?.trim()).toBe('👛');
  });

  it('omits its page header when embedded', () => {
    const fixture = render([], null);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('app-page-header')).not.toBeNull();
    fixture.componentRef.setInput('embedded', true);
    fixture.detectChanges();
    expect(el.querySelector('app-page-header')).toBeNull();
  });

  it('groups accounts in API order with main-currency subtotals', () => {
    const el = render(ACCOUNTS, LATEST).nativeElement as HTMLElement;

    const headers = Array.from(el.querySelectorAll('.grp:not(.archived-toggle)')).map(
      h => `${h.querySelector('span')?.textContent?.trim()} ${h.querySelector('b')?.textContent?.trim()}`,
    );
    expect(headers).toEqual(['現金 +$14,226', '信用卡 −$44,362', '紅利點數 +$2,500']);
    expect(el.querySelector('.partial-hint')).toBeNull();
    expect(rows(el)[1].querySelector('.meta')?.textContent?.trim()).toBe('JPY · 約 $11,156');
    expect(rows(el)[1].querySelector('.bal')?.textContent?.trim()).toBe('¥53,635');
    expect(rows(el)[0].getAttribute('href')).toBe('/accounting/accounts/1');
  });

  it('nests cards under their 主帳戶 with a badge and the family total', () => {
    const el = render(ACCOUNTS, LATEST).nativeElement as HTMLElement;
    const all = rows(el);
    const masterIndex = all.findIndex(r => r.querySelector('.name')?.textContent?.includes('玉山信用卡'));
    const master = all[masterIndex];

    expect(master.querySelector('.badge')?.textContent?.trim()).toBe('主帳戶 3');
    expect(master.querySelector('.bal')?.textContent?.trim()).toBe('−$44,362');
    expect(master.classList).not.toContain('sub');
    const children = all.slice(masterIndex + 1, masterIndex + 4);
    expect(children.map(r => r.querySelector('.name')?.textContent?.trim())).toEqual(['玉山 Only', '玉山 UNI', '玉山 U Bear']);
    expect(children.every(r => r.classList.contains('sub'))).toBe(true);
  });

  it('shows credit details and a due pill computed from the closing day', () => {
    const el = render(ACCOUNTS, LATEST).nativeElement as HTMLElement;
    const all = rows(el);
    const master = all.find(r => r.querySelector('.name')?.textContent?.includes('玉山信用卡'))!;
    const only = all.find(r => r.querySelector('.name')?.textContent?.trim() === '玉山 Only')!;

    expect(master.querySelector('.meta')?.textContent?.trim()).toBe('可用額度 $251,678');
    expect(master.querySelector('.due .pill')?.textContent?.trim()).toBe('結帳 10/15 · 繳款 11/04');
    expect(only.querySelector('.meta')?.textContent?.trim()).toBe('一般 3.2% · 餐飲/國外 5.2%');
    // The currency appears only when it is not the main currency.
    expect(all.find(r => r.textContent?.includes('Pi 拍錢包'))!.querySelector('.meta')?.textContent?.trim()).toBe('不納入總餘額');
    expect(rows(el)[0].querySelector('.meta')?.textContent?.trim()).toBe('');
  });

  it('a card with a limit and no available credit shows 可用額度 — · 先設定共用額度; a card without a limit shows neither', () => {
    const limit = { ...CARD, credit_limit: '100000', available_credit: null };
    const el = render([
      account({ ...limit, id: 40, name: '家族主卡', combined_child_ids: [41, 42] }),
      account({ ...limit, id: 41, name: '家族子卡', combined_account_id: 40, balance: '-3000', rule_summaries: ['一般 1%'] }),
      account({ ...CARD, id: 42, name: '無額度子卡', combined_account_id: 40, rule_summaries: ['一般 2%'] }),
      account({ ...CARD, id: 43, name: '無額度單卡' }),
      account({ ...limit, id: 44, name: '共用主卡', combined_child_ids: [45], available_credit: '88000' }),
      account({ id: 46, name: '一般帳戶' }),
    ], null).nativeElement as HTMLElement;
    const meta = (id: number) =>
      el.querySelector(`a.acc-row[href="/accounting/accounts/${id}"] .meta`)?.textContent?.trim();
    expect(meta(40)).toBe('可用額度 — · 先設定共用額度');
    expect(meta(41)).toBe('可用額度 — · 先設定共用額度 · 一般 1%');
    expect(meta(42)).toBe('一般 2%');
    expect(meta(43)).toBe('');
    expect(meta(44)).toBe('可用額度 $88,000');
    expect(meta(46)).toBe('');
  });

  describe('card due pills', () => {
    const master = (el: HTMLElement) => rows(el).find(r => r.querySelector('.name')?.textContent?.includes('玉山信用卡'))!;
    const UNPAID = { 10: { spend: '-12345.0000', payments: ['5000.0000'] } };

    it('shows 待繳帳款 and the due date of a statement with something left to pay', () => {
      const el = render(ACCOUNTS, LATEST, UNPAID).nativeElement as HTMLElement;
      expect(master(el).querySelector('.owed')?.textContent?.trim()).toBe('待繳帳款 $7,345（估算）');
      expect(master(el).querySelector('.due .pill')?.textContent?.trim()).toBe('10/05 繳費截止');
      expect(master(el).querySelector('.due .pill')?.classList).toContain('warn');
      // 可用額度 keeps its line.
      expect(master(el).querySelector('.meta')?.textContent?.trim()).toBe('可用額度 $251,678');
      // The 主帳戶's children (calendar-month statements here) have nothing left to pay: no 待繳帳款.
      expect(rows(el).find(r => r.querySelector('.name')?.textContent?.trim() === '玉山 Only')!.querySelector('.owed')).toBeNull();
    });

    it('says 明天 / 今天 繳費截止 and 已逾期 around the due date', () => {
      vi.setSystemTime(new Date(2026, 9, 4, 10, 0));
      let el = render(ACCOUNTS, LATEST, UNPAID).nativeElement as HTMLElement;
      expect(master(el).querySelector('.due .pill')?.textContent?.trim()).toBe('明天繳費截止');
      TestBed.resetTestingModule();
      TestBed.configureTestingModule({
        imports: [AccountingAccountsComponent],
        providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
      });
      http = TestBed.inject(HttpTestingController);

      vi.setSystemTime(new Date(2026, 9, 5, 10, 0));
      el = render(ACCOUNTS, LATEST, UNPAID).nativeElement as HTMLElement;
      expect(master(el).querySelector('.due .pill')?.textContent?.trim()).toBe('今天繳費截止');
      TestBed.resetTestingModule();
      TestBed.configureTestingModule({
        imports: [AccountingAccountsComponent],
        providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
      });
      http = TestBed.inject(HttpTestingController);

      vi.setSystemTime(new Date(2026, 9, 6, 10, 0));
      el = render(ACCOUNTS, LATEST, UNPAID).nativeElement as HTMLElement;
      const pill = master(el).querySelector('.due .pill')!;
      expect(pill.textContent?.trim()).toBe('已逾期');
      expect(pill.classList).toContain('overdue');
    });

    it('shows 待繳帳款 and the pills of a card whose statement is the calendar month', () => {
      const monthly = account({ ...CARD, id: 30, name: '月結卡', closing_day: null, due_rule: 'fixed_day', due_value: 5, balance: '-900' });
      const wallet = account({ id: 31, name: '現金袋', closing_day: null, due_rule: 'fixed_day', due_value: 5 });
      const el = render([wallet, monthly], LATEST, { 30: { spend: '-900.0000' } }).nativeElement as HTMLElement;
      const row = rows(el).find(r => r.querySelector('.name')?.textContent?.trim() === '月結卡')!;
      expect(row.querySelector('.owed')?.textContent?.trim()).toBe('待繳帳款 $900（估算）');
      expect(row.querySelector('.due .pill')?.textContent?.trim()).toBe('10/05 繳費截止');
      expect(rows(el).find(r => r.querySelector('.name')?.textContent?.trim() === '現金袋')!.querySelector('.due')).toBeNull();
    });

    it('shows the cycle pill of a paid card whose statement is the calendar month', () => {
      const monthly = account({ ...CARD, id: 30, name: '月結卡', closing_day: null, due_rule: 'fixed_day', due_value: 5 });
      const el = render([monthly], LATEST).nativeElement as HTMLElement;
      expect(rows(el)[0].querySelector('.due .pill')?.textContent?.trim()).toBe('結帳 10/31 · 繳款 11/05');
    });

    it('drops the 估算 mark once the bank statement supplies the bill', () => {
      const el = render(ACCOUNTS, LATEST, { 10: { spend: '-12345.0000', payments: ['5000.0000'], statementTotal: '12000.0000' } })
        .nativeElement as HTMLElement;
      expect(master(el).querySelector('.owed')?.textContent?.trim()).toBe('待繳帳款 $7,000');
    });

    it("adds the combined cards' spend to the master's 待繳帳款 and gives them no due pill", () => {
      const el = render(ACCOUNTS, LATEST, { 10: { spend: '-12345.0000', payments: ['5000.0000'] }, 12: { spend: '-1000.0000' } })
        .nativeElement as HTMLElement;
      expect(master(el).querySelector('.owed')?.textContent?.trim()).toBe('待繳帳款 $8,345（估算）');
      const uni = rows(el).find(r => r.querySelector('.name')?.textContent?.trim() === '玉山 UNI')!;
      expect(uni.querySelector('.owed')).toBeNull();
      expect(uni.querySelector('.due .pill')?.textContent).not.toContain('繳費截止');
      // Payments are read on the master card only.
      http.expectNone(r => /\/accounts\/1[123]\/entries$/.test(r.url));
    });

    it("adds the purchases of an archived combined card the master names to its 待繳帳款 (#484)", () => {
      // Card 19 was archived during the cycle: the account list leaves it out, yet the master still names it.
      const named = ACCOUNTS.map(a => (a.id === 10 ? { ...a, combined_child_ids: [11, 12, 13, 19] } : a));
      const el = render(named, LATEST, { 10: { spend: '-12345.0000', payments: ['5000.0000'] }, 19: { spend: '-900.0000' } })
        .nativeElement as HTMLElement;
      expect(master(el).querySelector('.owed')?.textContent?.trim()).toBe('待繳帳款 $8,245（估算）');
    });

    describe('自動扣繳 (E3b)', () => {
      const linked = () => ACCOUNTS.map(a => (a.id === 10 ? { ...a, auto_pay_account_id: 1 } : a));
      function answerAutoPay(enabled_from: string | null, rows: unknown[] = [], enabled = true, max_amount = '200000'): void {
        http.expectOne('/api/accounting/settings/reconciliation').flush({ auto_pay: { enabled, enabled_from, max_amount } });
        const req = http.expectOne(r => r.url === '/api/accounting/reconciliation/auto-pay');
        expect(req.request.params.get('since')).toBe('2026-08-18');
        req.flush(rows);
      }
      const booked = (pay_date: string) => ({
        statement_id: 5, card_account_id: 10, pay_account_id: 1, amount: '7345.0000', due_date: pay_date, pay_date,
        status: 'booked', reason: null, updated_at: `${pay_date}T01:00:00Z`,
      });

      it('a linked card with auto-pay on: 自動扣繳 MM/DD (the debit day), not a warning', () => {
        const fixture = render(linked(), LATEST, UNPAID);
        answerAutoPay('2026-10-01');
        fixture.detectChanges();
        const pill = master(fixture.nativeElement).querySelector('.due .pill')!;
        expect(pill.textContent?.trim()).toBe('自動扣繳 10/05');
        expect(pill.classList).not.toContain('warn');
        expect(master(fixture.nativeElement).querySelector('.owed')?.textContent?.trim()).toBe('待繳帳款 $7,345（估算）');
      });

      it.each([
        ['switch off', true, '2026-10-01', false, false],
        ['a debit day before 起始日', true, '2026-10-06', true, false],
        ['an unlinked card', false, '2026-10-01', true, false],
        ['a skipped row', true, '2026-10-01', true, true],
      ] as const)('the plain due pill: %s', (_name, isLinked, from, enabled, skippedRow) => {
        const fixture = render(isLinked ? linked() : ACCOUNTS, LATEST, UNPAID);
        answerAutoPay(from, skippedRow ? [{ ...booked('2026-10-05'), status: 'skipped', reason: 'over_cap' }] : [], enabled);
        fixture.detectChanges();
        expect(master(fixture.nativeElement).querySelector('.due .pill')?.textContent?.trim()).toBe('10/05 繳費截止');
      });

      it('a bill over 單筆上限 keeps the plain due pill (auto-pay would skip it)', () => {
        const fixture = render(linked(), LATEST, UNPAID);
        answerAutoPay('2026-10-01', [], true, '7000');
        fixture.detectChanges();
        expect(master(fixture.nativeElement).querySelector('.due .pill')?.textContent?.trim()).toBe('10/05 繳費截止');
      });

      it('paid by auto-pay in the open cycle: 已自動扣繳 instead of the cycle pill', () => {
        const fixture = render(linked(), LATEST);
        answerAutoPay('2026-09-01', [booked('2026-09-16')]);
        fixture.detectChanges();
        expect(master(fixture.nativeElement).querySelector('.due .pill')?.textContent?.trim()).toBe('已自動扣繳');
      });

      it('a booking before the open cycle (16 Sep–15 Oct) is the previous bill: the cycle pill', () => {
        const fixture = render(linked(), LATEST);
        answerAutoPay('2026-09-01', [booked('2026-09-15')]);
        fixture.detectChanges();
        expect(master(fixture.nativeElement).querySelector('.due .pill')?.textContent?.trim()).toBe('結帳 10/15 · 繳款 11/04');
      });

      it('a failed auto-pay read keeps the plain pills', () => {
        const fixture = render(linked(), LATEST, UNPAID);
        http.expectOne('/api/accounting/settings/reconciliation').flush('boom', { status: 500, statusText: 'Server Error' });
        for (const req of http.match(r => r.url === '/api/accounting/reconciliation/auto-pay')) {
          if (!req.cancelled) req.flush([]);
        }
        fixture.detectChanges();
        expect(master(fixture.nativeElement).querySelector('.due .pill')?.textContent?.trim()).toBe('10/05 繳費截止');
      });
    });

    it('falls back to the cycle pill when the statement cannot be read', () => {
      const fixture = TestBed.createComponent(AccountingAccountsComponent);
      fixture.detectChanges();
      http.expectOne(r => r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true')).flush(ACCOUNTS);
      http.expectOne('/api/accounting/imports/latest').flush(LATEST);
      http.expectOne('/api/accounting/preference').flush({
        expense_income_colors: 'red_green', keypad_layout: 'calculator', week_start: 0, main_currency: 'TWD',
        hide_rewards_on_timeline: false, abbreviate_totals: true,
      });
      fixture.detectChanges();
      for (const req of http.match(r => r.url.endsWith('/summary'))) {
        req.flush('boom', { status: 500, statusText: 'Server Error' });
      }
      for (const req of http.match(r => r.url.endsWith('/entries'))) {
        req.flush({ items: [], total: 0, limit: 100, offset: 0 });
      }
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;
      expect(master(el).querySelector('.owed')).toBeNull();
      expect(master(el).querySelector('.due .pill')?.textContent?.trim()).toBe('結帳 10/15 · 繳款 11/04');
    });

    it('keeps the cycle pill and no 待繳帳款 for a paid statement', () => {
      const el = render(ACCOUNTS, LATEST, { 10: { spend: '-800.0000', payments: ['800.0000'] } }).nativeElement as HTMLElement;
      expect(master(el).querySelector('.owed')).toBeNull();
      expect(master(el).querySelector('.due .pill')?.textContent?.trim()).toBe('結帳 10/15 · 繳款 11/04');
    });

    it('re-reads the statement after an entry write', () => {
      const fixture = render(ACCOUNTS, LATEST, UNPAID);
      const el = fixture.nativeElement as HTMLElement;
      expect(master(el).querySelector('.owed')).not.toBeNull();
      TestBed.inject(AccountingService).deleteEntry(99).subscribe();
      http.expectOne(r => r.method === 'DELETE').flush(null);
      fixture.detectChanges();
      http.expectOne(r => r.method === 'GET' && r.url === '/api/accounting/accounts').flush(ACCOUNTS);
      http.expectOne('/api/accounting/imports/latest').flush(LATEST);
      fixture.detectChanges();
      flushBills({ 10: { spend: '-12345.0000', payments: ['12345.0000'] } });
      fixture.detectChanges();

      expect(master(el).querySelector('.owed')).toBeNull();
    });
  });

  it('shows the total, assets and liabilities of accounts included in the total', () => {
    const el = render(ACCOUNTS, LATEST).nativeElement as HTMLElement;

    expect(el.querySelector('.nw small')?.textContent?.trim()).toBe('總額 TWD');
    expect(el.querySelector('.total-amount')?.textContent?.trim()).toBe('−$30,136');
    expect(el.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $14,226 · 總負債 $44,362');
  });

  it('liabilities include open payables and the hero becomes 淨值', () => {
    const el = render(ACCOUNTS, LATEST, {}, debtsBody('20000.0000', 2)).nativeElement as HTMLElement;

    expect(el.querySelector('.nw small')?.textContent?.trim()).toBe('淨值 TWD');
    expect(el.querySelector('.total-amount.net-worth')?.textContent?.trim()).toBe('−$50,136');
    expect(el.querySelector('.total-amount')?.classList.contains('neg')).toBe(true);
    expect(el.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $14,226 · 總負債 $64,362（含借貸 2 筆）');
    expect(el.querySelector('.unconverted-hint')).toBeNull();
  });

  it('shows the unconverted note', () => {
    const el = render(ACCOUNTS, LATEST, {}, debtsBody('0', 0, [{ currency: 'JPY', amount: '1000' }, { currency: 'USD', amount: '5' }]))
      .nativeElement as HTMLElement;

    expect(el.querySelector('.unconverted-hint')?.textContent?.trim()).toBe('另有 2 種幣別未換算');
    expect(el.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $14,226 · 總負債 $44,362');
    // The read answered, so the hero is 淨值; no payable is counted, so no （含借貸 N 筆）.
    expect(el.querySelector('.nw small')?.textContent?.trim()).toBe('淨值 TWD');
    expect(el.querySelector('.total-amount.net-worth')?.textContent?.trim()).toBe('−$30,136');
    expect(el.querySelector('.totals-line')?.textContent).not.toContain('（含借貸');
  });

  it('applies only the latest debts answer', () => {
    const fixture = TestBed.createComponent(AccountingAccountsComponent);
    fixture.detectChanges();
    const listed = (r: { url: string; urlWithParams: string; method: string }) =>
      r.method === 'GET' && r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true');
    const firstDebts = http.expectOne('/api/accounting/accounts/debts');
    http.expectOne(listed).flush(ACCOUNTS);
    http.expectOne('/api/accounting/imports/latest').flush(LATEST);
    http.expectOne('/api/accounting/preference').flush({
      expense_income_colors: 'red_green', keypad_layout: 'calculator', week_start: 0, main_currency: 'TWD',
      hide_rewards_on_timeline: false, abbreviate_totals: true,
    });
    fixture.detectChanges();

    // A second load (accountsChanged) starts before the first debts read answers.
    const service = TestBed.inject(AccountingService);
    service.updateAccount(1, { name: '零錢包' } as AccountInput).subscribe();
    http.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/accounts/1').flush({});
    fixture.detectChanges();
    const secondDebts = http.expectOne('/api/accounting/accounts/debts');
    http.expectOne(listed).flush(ACCOUNTS);
    http.expectOne('/api/accounting/imports/latest').flush(LATEST);
    secondDebts.flush(debtsBody('20000.0000', 2));
    firstDebts.flush(debtsBody('5000.0000', 1));
    fixture.detectChanges();
    flushBills();
    fixture.detectChanges();

    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $14,226 · 總負債 $64,362（含借貸 2 筆）');
    expect(el.querySelector('.total-amount.net-worth')?.textContent?.trim()).toBe('−$50,136');
  });

  it('falls back to the old line when the debts read fails', () => {
    const el = render(ACCOUNTS, LATEST).nativeElement as HTMLElement;

    expect(el.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $14,226 · 總負債 $44,362');
    expect(el.querySelector('.net-worth')).toBeNull();
    expect(el.querySelector('.unconverted-hint')).toBeNull();
  });

  it('offers 新增帳戶 as a soft text button in the header that opens the new-account page', () => {
    const el = render(ACCOUNTS, LATEST).nativeElement as HTMLElement;
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);

    const add = el.querySelector('app-page-header .page-actions app-btn.add-account button')!;
    expect(add.classList.contains('btn-soft')).toBe(true);
    expect(add.querySelector('i.pi.pi-plus')).not.toBeNull();
    expect(add.textContent?.trim()).toBe('新增帳戶');
    expect(el.querySelector('app-page-header a[aria-label="新增帳戶"]')).toBeNull();

    (add as HTMLButtonElement).click();
    expect(navigate).toHaveBeenCalledWith('/accounting/accounts/new');
  });

  it('collapses a group from its header', () => {
    const fixture = render(ACCOUNTS, LATEST);
    const el = fixture.nativeElement as HTMLElement;
    el.querySelector<HTMLButtonElement>('.grp')!.click();
    fixture.detectChanges();

    expect(rows(el).map(r => r.querySelector('.name')?.textContent?.trim())).not.toContain('錢包');
    expect(el.querySelector('.grp')?.getAttribute('aria-expanded')).toBe('false');
  });

  it('lists archived accounts in the collapsed 封存 section from the same read, never as group rows', () => {
    const fixture = render([...ACCOUNTS, account({ id: 30, name: '舊帳戶', is_archived: true, group_name: null })], LATEST);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('.archived-toggle')?.textContent).toContain('封存 (1)');
    expect(rows(el).map(r => r.querySelector('.name')?.textContent?.trim())).not.toContain('舊帳戶');

    el.querySelector<HTMLButtonElement>('.archived-toggle')!.click();
    fixture.detectChanges();

    const archived = Array.from(el.querySelectorAll('.archived .acc-row')).map(r => r.querySelector('.name')?.textContent?.trim());
    expect(archived).toEqual(['舊帳戶']);
  });

  it('says so when no account is archived', () => {
    const fixture = render(ACCOUNTS, LATEST);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('.archived-toggle')?.textContent).toContain('封存 (0)');
    el.querySelector<HTMLButtonElement>('.archived-toggle')!.click();
    fixture.detectChanges();
    expect(el.querySelector('.archived .muted')?.textContent?.trim()).toBe('沒有封存的帳戶');
  });

  describe('import status line', () => {
    it('shows the latest import only when it failed, without the stored review count', () => {
      const failed = { ...LATEST, status: 'failed' } as unknown as ImportRun;
      const el = render(ACCOUNTS, failed).nativeElement as HTMLElement;
      const status = el.querySelector('.import-status')!;
      expect(status.classList.contains('import-status--failed')).toBe(true);
      expect(status.textContent).toContain('失敗');
      expect(status.textContent).not.toContain('待確認');
    });

    for (const mode of ['phone', 'sheet', 'panes'] as const) {
      it(`shows nothing after a successful import (${mode})`, () => {
        TestBed.inject(LayoutModeService).set(mode);
        const el = render(ACCOUNTS, LATEST).nativeElement as HTMLElement;
        expect(el.querySelector('.import-status')).toBeNull();
        expect(el.textContent).not.toContain('待確認 2 筆');
      });
    }
  });

  describe('accounts overview service', () => {
    it('fills AccountsOverviewService after load and clears it on destroy', () => {
      const overview = TestBed.inject(AccountsOverviewService);
      expect(overview.data()).toBeNull();

      const fixture = render(ACCOUNTS, LATEST);
      expect(overview.data()).toEqual({
        currency: 'TWD',
        groups: [
          { name: '現金', subtotal: 14226, partial: false },
          { name: '信用卡', subtotal: -44362, partial: false },
          { name: '紅利點數', subtotal: 2500, partial: false },
        ],
        importFailed: false,
        excludedCount: 0,
      });

      fixture.destroy();
      expect(overview.data()).toBeNull();
    });

    it('publishes a failed latest import', () => {
      const overview = TestBed.inject(AccountsOverviewService);
      render(ACCOUNTS, { ...LATEST, status: 'failed' } as unknown as ImportRun);
      expect(overview.data()?.importFailed).toBe(true);
    });

    it('clears AccountsOverviewService on load error', () => {
      const overview = TestBed.inject(AccountsOverviewService);
      const fixture = TestBed.createComponent(AccountingAccountsComponent);
      fixture.detectChanges();
      http.expectOne(r => r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true'))
        .flush('boom', { status: 500, statusText: 'Server Error' });
      for (const req of http.match('/api/accounting/imports/latest')) if (!req.cancelled) req.flush(LATEST);
      for (const req of http.match('/api/accounting/preference')) if (!req.cancelled) req.flush(PREFERENCE_BODY);
      fixture.detectChanges();
      expect(overview.data()).toBeNull();
    });
  });

  it('offers 新增帳戶 and 前往記帳設定 when there are no accounts', () => {
    const el = render([], null).nativeElement as HTMLElement;
    const empty = el.querySelector('.empty-state')!;
    expect(empty.querySelector('h4')?.textContent?.trim()).toBe('還沒有帳戶');
    expect(empty.querySelector('p')?.textContent?.trim()).toBe('新增帳戶開始記帳，或上傳 MOZE 備份匯入。');
    const links = Array.from(empty.querySelectorAll('a'));
    expect(links.map(a => [a.textContent?.trim(), a.getAttribute('href')])).toEqual([
      ['新增帳戶', '/accounting/accounts/new'],
      ['前往記帳設定', '/accounting/settings'],
    ]);
  });

  it('reloads the account list when accountsChanged bumps', () => {
    const fixture = render(ACCOUNTS, LATEST);
    const el = fixture.nativeElement as HTMLElement;
    const service = TestBed.inject(AccountingService);
    const before = service.accountsChanged();

    // Any successful account write bumps the signal (Task 18); here a rename from another pane.
    service.updateAccount(1, { name: '零錢包' } as AccountInput).subscribe();
    http.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/accounts/1').flush({});
    expect(service.accountsChanged()).toBe(before + 1);
    fixture.detectChanges();

    // getPreference() is cached per session, so only the list and the latest import are fetched again.
    http
      .expectOne(r => r.method === 'GET' && r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true'))
      .flush([account({ id: 1, name: '零錢包', balance: '3070', balance_main: '3070' }), ...ACCOUNTS.slice(1)]);
    http.expectOne('/api/accounting/imports/latest').flush(LATEST);
    fixture.detectChanges();
    flushBills();

    expect(rows(el)[0].querySelector('.name')?.textContent?.trim()).toBe('零錢包');
  });

  it('reloads the balances after an entry write elsewhere (entriesChanged)', () => {
    const fixture = render(ACCOUNTS, LATEST);
    const el = fixture.nativeElement as HTMLElement;
    const service = TestBed.inject(AccountingService);

    service.deleteEntry(99).subscribe();
    http.expectOne(r => r.method === 'DELETE' && r.url === '/api/accounting/entries/99').flush(null);
    fixture.detectChanges();

    http
      .expectOne(r => r.method === 'GET' && r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true'))
      .flush([account({ id: 1, name: '錢包', balance: '9999', balance_main: '9999' }), ...ACCOUNTS.slice(1)]);
    http.expectOne('/api/accounting/imports/latest').flush(LATEST);
    fixture.detectChanges();
    flushBills();

    expect(rows(el)[0].querySelector('.bal')?.textContent?.trim()).toBe('$9,999');
  });

  it('shows — for a foreign account without a main-currency rate and leaves it out of the sums', () => {
    const el = render([
      account({ id: 1, name: '錢包', balance: '3070', balance_main: '3070' }),
      account({ id: 5, name: '美金', currency: 'USD', icon: '💵', balance: '100', balance_main: null }),
    ], LATEST).nativeElement as HTMLElement;

    expect(rows(el)[1].querySelector('.meta')?.textContent?.trim()).toBe('USD · 約 —');
    expect(rows(el)[1].querySelector('.bal')?.textContent?.trim()).toBe('US$100.00');
    expect(el.querySelector('.total-amount')?.textContent?.trim()).toBe('$3,070');
    expect(el.querySelector('.grp b')?.textContent?.trim()).toBe('+$3,070');
    // 總額 / 總資產 / 總負債 say that one account was left out.
    expect(el.querySelector('.nw .excluded-hint')?.textContent?.trim()).toBe('另有 1 個帳戶未換算，未計入');
  });

  it('labels valuation balances 市值 (資料較舊 when stale) and shows 市值暫不可得 for one without a value (R7 §5)', () => {
    const valuation = { value: '514200', currency: 'TWD', as_of: '2026-10-02', priced_through: '2026-10-01', complete: true, missing: [] };
    const el = render([
      account({ id: 1, name: '錢包', balance: '3070', balance_main: '3070' }),
      account({ id: 117, name: '國泰高雄', group_id: 2, group_name: '投資', icon: '📈', balance: '514200', balance_main: '514200', balance_kind: 'valuation', valuation }),
      account({ id: 118, name: '美股', group_id: 2, group_name: '投資', icon: '📈', balance: '-10', balance_main: '-10', balance_kind: 'valuation', stale: true, valuation: { ...valuation, value: '-10' } }),
      account({ id: 119, name: '港股', group_id: 2, group_name: '投資', icon: '📈', balance: null, balance_main: null, balance_kind: 'valuation', stale: true, valuation: null }),
    ], LATEST).nativeElement as HTMLElement;

    const [, fresh, stale, missing] = rows(el).map(row => row.querySelector('.bal')!);
    expect(fresh.textContent?.replace(/\s+/g, '')).toBe('$514,200市值');
    expect(fresh.classList.contains('neg')).toBe(false);
    expect(stale.textContent?.replace(/\s+/g, '')).toBe('−$10市值（資料較舊）');
    expect(stale.classList.contains('neg')).toBe(true);
    // No value: the words instead of a number, muted (never red), and left out of every sum.
    expect(missing.textContent?.trim()).toBe('市值暫不可得');
    expect(missing.querySelector('.kind-hint')).toBeNull();
    expect(missing.classList.contains('unavailable')).toBe(true);
    expect(missing.classList.contains('neg')).toBe(false);
    expect(el.querySelector('.total-amount')?.textContent?.trim()).toBe('$517,260');
    expect(el.querySelector('.nw .excluded-hint')?.textContent?.trim()).toBe('另有 1 個帳戶未換算，未計入');
    // A ledger balance keeps its plain number.
    expect(rows(el)[0].querySelector('.bal')?.textContent?.trim()).toBe('$3,070');
  });

  it('buildAccountGroups: a family with a member whose valuation is unavailable has no total (never a silent 0)', () => {
    const master = account({ id: 20, name: '主', combined_account_id: null, balance: '100', balance_main: '100' });
    const child = account({ id: 21, name: '子', combined_account_id: 20, balance: null, balance_main: null, balance_kind: 'valuation' });
    const [group] = buildAccountGroups([master, child], 'TWD');
    expect(group.nodes[0].total).toBeNull();
    expect(group.subtotal).toBe(100);
    expect(group.partial).toBe(true);
  });

  describe('archived cards of a listed family (#480)', () => {
    const master = account({ ...CARD, id: 40, name: 'Bank Y Card', balance: '2000', balance_main: '2000' });
    const active = account({ ...CARD, id: 41, name: 'Card B', combined_account_id: 40, balance: '-1200', balance_main: '-1200' });
    const retired = account({ ...CARD, id: 42, name: 'Card C', combined_account_id: 40, is_archived: true, balance: '-1100', balance_main: '-1100' });

    it('buildAccountGroups: an archived card of a listed master joins the family total and the group subtotal', () => {
      const [group] = buildAccountGroups([master, active], 'TWD', [retired]);
      const [node] = group.nodes;
      expect(node.children.map(child => child.id)).toEqual([41]);
      expect(node.archivedChildren.map(child => child.id)).toEqual([42]);
      expect(node.total).toBe(-300);
      expect(node.archivedTotal).toBe(-1100);
      expect(group.subtotal).toBe(-300);
      expect(group.nodes).toHaveLength(1);
    });

    it('buildAccountGroups: without archived accounts the family is the listed members only', () => {
      const [group] = buildAccountGroups([master, active], 'TWD');
      expect(group.nodes[0].archivedChildren).toEqual([]);
      expect(group.nodes[0].archivedTotal).toBe(0);
      expect(group.nodes[0].total).toBe(800);
      expect(group.subtotal).toBe(800);
    });

    it('buildAccountGroups: an archived card counts nowhere when its master is not listed or is itself a combined card', () => {
      const orphan = account({ ...CARD, id: 43, combined_account_id: 77, is_archived: true, balance: '-500', balance_main: '-500' });
      const underChild = account({ ...CARD, id: 44, combined_account_id: 41, is_archived: true, balance: '-900', balance_main: '-900' });
      const standalone = account({ ...CARD, id: 45, is_archived: true, balance: '-70', balance_main: '-70' });
      const [group] = buildAccountGroups([master, active], 'TWD', [orphan, underChild, standalone]);
      expect(group.nodes).toHaveLength(1);
      expect(group.nodes[0].archivedChildren).toEqual([]);
      expect(group.nodes[0].total).toBe(800);
      expect(group.subtotal).toBe(800);
    });

    it('buildAccountGroups: an archived member of another currency without a rate leaves the family without a total', () => {
      const foreign = account({ ...CARD, id: 46, currency: 'USD', combined_account_id: 40, is_archived: true, balance: '-10', balance_main: null });
      const [group] = buildAccountGroups([master, active], 'TWD', [foreign]);
      expect(group.nodes[0].total).toBeNull();
      expect(group.nodes[0].archivedTotal).toBeNull();
      expect(group.subtotal).toBe(800);
      expect(group.partial).toBe(true);
    });

    it('counts the archived card in the master row, the group subtotal and 淨值, on one muted line under the family', () => {
      const bank = account({ id: 39, name: 'Bank Y', balance: '50000', balance_main: '50000' });
      const fixture = render([bank, master, active, retired], LATEST, {}, debtsBody('0', 0));
      const el = fixture.nativeElement as HTMLElement;

      const masterRow = rows(el).find(row => row.querySelector('.name')?.textContent?.includes('Bank Y Card'))!;
      expect(masterRow.querySelector('.bal')?.textContent?.trim()).toBe('−$300');
      expect(masterRow.querySelector('.badge')?.textContent?.trim()).toBe('主帳戶 1');
      const line = el.querySelector('.acc-row.archived-members')!;
      expect(line.tagName).toBe('DIV');
      expect(line.querySelector('.name')?.textContent?.trim()).toBe('已封存附卡 1 張');
      expect(line.querySelector('.bal')?.textContent?.trim()).toBe('−$1,100');
      // Already inside the master's total: muted like the rest of the line, not a red balance of its own.
      expect(line.querySelector('.bal')?.classList.contains('neg')).toBe(false);
      expect(el.querySelectorAll('a.acc-row[href="/accounting/accounts/42"]')).toHaveLength(0);
      const cards = Array.from(el.querySelectorAll<HTMLElement>('.grp:not(.archived-toggle)')).find(g => g.textContent?.includes('信用卡'))!;
      expect(cards.querySelector('b')?.textContent?.trim()).toBe('−$300');
      expect(el.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $50,000 · 總負債 $300');
      expect(el.querySelector('.total-amount.net-worth')?.textContent?.trim()).toBe('$49,700');

      el.querySelector<HTMLButtonElement>('.archived-toggle')!.click();
      fixture.detectChanges();
      expect(el.querySelectorAll('.archived a.acc-row[href="/accounting/accounts/42"]')).toHaveLength(1);
    });

    it('prints the family total on a master whose only combined card is archived, without a 主帳戶 badge', () => {
      const el = render([master, retired], LATEST, {}, debtsBody('0', 0)).nativeElement as HTMLElement;
      const masterRow = rows(el).find(row => row.querySelector('.name')?.textContent?.includes('Bank Y Card'))!;
      expect(masterRow.querySelector('.bal')?.textContent?.trim()).toBe('$900');
      expect(masterRow.querySelector('.badge')).toBeNull();
      expect(el.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $900 · 總負債 $0');
    });

    it('leaves an archived card out of the totals when it is not counted in the total, and out of everything when its master is archived too', () => {
      const uncounted = { ...retired, include_in_total: false };
      const el = render([master, active, uncounted], LATEST, {}, debtsBody('0', 0)).nativeElement as HTMLElement;
      expect(el.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $800 · 總負債 $0');

      TestBed.resetTestingModule();
      TestBed.configureTestingModule({
        imports: [AccountingAccountsComponent],
        providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
      });
      http = TestBed.inject(HttpTestingController);
      const goneMaster = { ...master, is_archived: true };
      const bank = account({ id: 39, name: 'Bank Y', balance: '50000', balance_main: '50000' });
      const elGone = render([bank, goneMaster, retired], LATEST, {}, debtsBody('0', 0)).nativeElement as HTMLElement;
      expect(elGone.querySelector('.acc-row.archived-members')).toBeNull();
      expect(elGone.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $50,000 · 總負債 $0');
      expect(elGone.querySelector('.archived-toggle')?.textContent).toContain('封存 (2)');
    });

    it('counts the archived card in 總額 when the open-payables read fails', () => {
      const el = render([master, active, retired], LATEST).nativeElement as HTMLElement;
      expect(el.querySelector('.total-amount')?.textContent?.trim()).toBe('−$300');
    });
  });

  it('shows no excluded hint when every counted account has a rate (an excluded-from-total one does not count)', () => {
    const el = render([
      account({ id: 1, name: '錢包', balance: '3070', balance_main: '3070' }),
      account({ id: 5, name: '美金', currency: 'USD', balance: '100', balance_main: null, include_in_total: false }),
    ], LATEST).nativeElement as HTMLElement;
    expect(el.querySelector('.nw .excluded-hint')).toBeNull();
  });

  it('shows — and a hint for a mixed-currency family with an unconverted member, never counting it as 0', () => {
    const el = render([
      account({ id: 20, name: '複幣主帳戶', balance: '1000', balance_main: '1000' }),
      account({ id: 21, name: '美金子帳戶', currency: 'USD', combined_account_id: 20, balance: '100', balance_main: null }),
      account({ id: 30, name: '同幣主帳戶', balance: '500', balance_main: '500' }),
      account({ id: 31, name: '同幣子帳戶', combined_account_id: 30, balance: '200', balance_main: '200' }),
    ], LATEST).nativeElement as HTMLElement;

    const mixed = rows(el).find(row => row.textContent?.includes('複幣主帳戶'))!;
    expect(mixed.querySelector('.bal')?.textContent?.replace(/\s+/g, '')).toBe('—部分帳戶未換算');
    expect(mixed.querySelector('.bal')?.classList.contains('neg')).toBe(false);
    const same = rows(el).find(row => row.textContent?.includes('同幣主帳戶'))!;
    expect(same.querySelector('.bal')?.textContent?.trim()).toBe('$700');
    expect(same.querySelector('.family-hint')).toBeNull();
  });

  it('reloads the list with the new main currency after a preference save', () => {
    const fixture = render(ACCOUNTS, LATEST);
    const el = fixture.nativeElement as HTMLElement;
    const service = TestBed.inject(AccountingService);
    const saved = {
      expense_income_colors: 'red_green', keypad_layout: 'calculator', week_start: 0, main_currency: 'JPY',
      hide_rewards_on_timeline: false, abbreviate_totals: true,
    } as never;
    service.updatePreference(saved).subscribe();
    http.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/preference').flush(saved);
    fixture.detectChanges();

    http.expectOne(r => r.method === 'GET' && r.url === '/api/accounting/accounts').flush([
      account({ id: 1, name: '錢包', balance: '3070', balance_main: '14000' }),
    ]);
    http.expectOne('/api/accounting/imports/latest').flush(LATEST);
    fixture.detectChanges();
    flushBills();

    expect(el.querySelector('.nw small')?.textContent?.trim()).toBe('總額 JPY');
    expect(el.querySelector('.total-amount')?.textContent?.trim()).toBe('¥14,000');
  });

  it('shows — for a group without any converted balance and flags groups with unconverted accounts', () => {
    const el = render([
      account({ id: 1, name: '錢包', balance: '3070', balance_main: '3070' }),
      account({ id: 5, name: '美金', currency: 'USD', balance: '100', balance_main: null }),
      account({ id: 6, name: 'USDT', currency: 'USDT', group_id: 9, group_name: '加密貨幣', balance: '50', balance_main: null }),
    ], LATEST).nativeElement as HTMLElement;

    const headers = Array.from(el.querySelectorAll<HTMLElement>('.grp:not(.archived-toggle)'));
    expect(headers.map(h => h.querySelector('b')?.textContent?.trim())).toEqual(['+$3,070', '—']);
    expect(headers.map(h => h.querySelector('.partial-hint')?.textContent?.trim() ?? null)).toEqual(['部分帳戶未換算', '部分帳戶未換算']);
  });
  const PREFERENCE_BODY = {
    expense_income_colors: 'red_green', keypad_layout: 'calculator', week_start: 0, main_currency: 'TWD',
    hide_rewards_on_timeline: false, abbreviate_totals: true,
  };
  const ACCOUNTS_GET = (r: { url: string; urlWithParams: string; method: string }) =>
    r.method === 'GET' && r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true');

  it('shows the skeleton until the first load answers', () => {
    const fixture = TestBed.createComponent(AccountingAccountsComponent);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('app-skeleton')).not.toBeNull();
    http.expectOne(ACCOUNTS_GET).flush(ACCOUNTS);
    http.expectOne('/api/accounting/imports/latest').flush(LATEST);
    http.expectOne('/api/accounting/preference').flush(PREFERENCE_BODY);
    fixture.detectChanges();
    flushBills();
    fixture.detectChanges();
    expect(el.querySelector('app-skeleton')).toBeNull();
    expect(rows(el).length).toBeGreaterThan(0);
  });

  it('shows nothing for a 404 and 匯入狀態無法取得 with 重試 for a failed lookup, keeping the list', () => {
    const fixture = TestBed.createComponent(AccountingAccountsComponent);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    http.expectOne(ACCOUNTS_GET).flush(ACCOUNTS);
    http.expectOne('/api/accounting/imports/latest').flush('boom', { status: 500, statusText: 'Server Error' });
    http.expectOne('/api/accounting/preference').flush(PREFERENCE_BODY);
    fixture.detectChanges();
    flushBills();
    fixture.detectChanges();

    expect(el.querySelector('.import-error')?.textContent).toContain('匯入狀態無法取得');
    expect(rows(el).length).toBeGreaterThan(0);

    el.querySelector<HTMLButtonElement>('.import-retry')!.click();
    fixture.detectChanges();
    http.expectOne('/api/accounting/imports/latest').flush({ detail: 'none' }, { status: 404, statusText: 'Not Found' });
    fixture.detectChanges();
    expect(el.querySelector('.import-error')).toBeNull();
    expect(el.querySelector('.import-status')).toBeNull();
  });

  it('keeps an in-flight accounts reload when the import is retried, and drops the older import failure', () => {
    const fixture = TestBed.createComponent(AccountingAccountsComponent);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    http.expectOne(ACCOUNTS_GET).flush(ACCOUNTS);
    http.expectOne('/api/accounting/imports/latest').flush('boom', { status: 500, statusText: 'Server Error' });
    http.expectOne('/api/accounting/preference').flush(PREFERENCE_BODY);
    fixture.detectChanges();
    flushBills();
    fixture.detectChanges();

    // An accounts reload (entry write elsewhere) is in flight…
    const service = TestBed.inject(AccountingService);
    service.deleteEntry(99).subscribe();
    http.expectOne(r => r.method === 'DELETE' && r.url === '/api/accounting/entries/99').flush(null);
    fixture.detectChanges();
    const reload = http.expectOne(ACCOUNTS_GET);

    // …when the owner retries the import lookup.
    el.querySelector<HTMLButtonElement>('.import-retry')!.click();
    fixture.detectChanges();
    const [olderImport, newerImport] = http.match('/api/accounting/imports/latest');
    newerImport.flush(LATEST);
    reload.flush([account({ id: 1, name: '錢包', balance: '9999', balance_main: '9999' }), ...ACCOUNTS.slice(1)]);
    olderImport.flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    flushBills();
    fixture.detectChanges();

    expect(el.querySelector('.import-error')).toBeNull();
    expect(el.querySelector('.import-status')).toBeNull();
    expect(TestBed.inject(AccountsOverviewService).data()?.importFailed).toBe(false);
    expect(rows(el)[0].querySelector('.bal')?.textContent?.trim()).toBe('$9,999');
  });

  it('重試 keeps the banner through the read (same node, button disabled, a double press reads once); a second failure keeps it; success removes it and focus stays in the page', async () => {
    const fixture = TestBed.createComponent(AccountingAccountsComponent);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const answerImportReads = () => {
      for (const pending of http.match('/api/accounting/imports/latest')) if (!pending.cancelled) pending.flush(LATEST);
      for (const pending of http.match('/api/accounting/preference')) if (!pending.cancelled) pending.flush(PREFERENCE_BODY);
    };
    http.expectOne(ACCOUNTS_GET).flush('boom', { status: 500, statusText: 'Server Error' });
    answerImportReads();
    fixture.detectChanges();
    fixture.detectChanges();
    const banner = el.querySelector('.page-load-error')!;
    const button = banner.querySelector<HTMLButtonElement>('.banner-action')!;
    button.focus();
    button.click();
    button.click();
    fixture.detectChanges();
    expect(button.disabled).toBe(true);
    const again = http.expectOne(ACCOUNTS_GET);
    expect(el.querySelector('.page-load-error')).toBe(banner);
    again.flush('boom', { status: 500, statusText: 'Server Error' });
    answerImportReads();
    fixture.detectChanges();
    expect(el.querySelectorAll('.page-load-error')).toHaveLength(1);
    expect(el.querySelector('.page-load-error')).toBe(banner);
    expect(button.disabled).toBe(false);
    button.focus();
    button.click();
    fixture.detectChanges();
    http.expectOne(ACCOUNTS_GET).flush(ACCOUNTS);
    answerImportReads();
    fixture.detectChanges();
    flushBills();
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(el.querySelector('.page-load-error')).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
    expect(el.contains(document.activeElement)).toBe(true);
  });

  it('a 重試 that fails again puts focus back on the button when it was lost while the button was disabled; focus the owner moved elsewhere is left alone', async () => {
    const fixture = TestBed.createComponent(AccountingAccountsComponent);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const answerImportReads = () => {
      for (const pending of http.match('/api/accounting/imports/latest')) if (!pending.cancelled) pending.flush(LATEST);
      for (const pending of http.match('/api/accounting/preference')) if (!pending.cancelled) pending.flush(PREFERENCE_BODY);
    };
    http.expectOne(ACCOUNTS_GET).flush('boom', { status: 500, statusText: 'Server Error' });
    answerImportReads();
    fixture.detectChanges();
    fixture.detectChanges();
    const button = el.querySelector<HTMLButtonElement>('.page-load-error .banner-action')!;
    const other = document.createElement('button');
    document.body.appendChild(other);

    button.focus();
    button.click();
    fixture.detectChanges();
    // A browser may drop focus from a button that became disabled.
    other.focus();
    other.blur();
    expect(document.activeElement).toBe(document.body);
    http.expectOne(ACCOUNTS_GET).flush('boom', { status: 500, statusText: 'Server Error' });
    answerImportReads();
    fixture.detectChanges();
    await fixture.whenStable();
    expect(button.disabled).toBe(false);
    expect(document.activeElement).toBe(button);

    button.click();
    fixture.detectChanges();
    other.focus();
    http.expectOne(ACCOUNTS_GET).flush('boom', { status: 500, statusText: 'Server Error' });
    answerImportReads();
    fixture.detectChanges();
    await fixture.whenStable();
    expect(document.activeElement).toBe(other);
    other.remove();
  });

  it('offers 重試 on a failed account list and reloads it', () => {
    const fixture = TestBed.createComponent(AccountingAccountsComponent);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    http.expectOne(ACCOUNTS_GET).flush('boom', { status: 500, statusText: 'Server Error' });
    for (const pending of http.match('/api/accounting/imports/latest')) {
      if (!pending.cancelled) pending.flush(LATEST);
    }
    for (const pending of http.match('/api/accounting/preference')) {
      if (!pending.cancelled) pending.flush(PREFERENCE_BODY);
    }
    fixture.detectChanges();
    expect(el.querySelector('.page-load-error .banner-title')?.textContent?.trim()).toBe('帳戶讀取失敗，請稍後再試。');
    expect(el.querySelector('.page-load-error [role="alert"]')).not.toBeNull();
    expect(el.querySelector('.page-load-error .banner-close')).toBeNull();

    el.querySelector<HTMLButtonElement>('.page-load-error .banner-action')!.click();
    fixture.detectChanges();
    // The banner stays through the read (no skeleton behind it) until the read succeeds.
    expect(el.querySelector('.page-load-error')).not.toBeNull();
    http.expectOne(ACCOUNTS_GET).flush(ACCOUNTS);
    http.expectOne('/api/accounting/imports/latest').flush(LATEST);
    for (const pending of http.match('/api/accounting/preference')) {
      pending.flush(PREFERENCE_BODY);
    }
    fixture.detectChanges();
    flushBills();
    fixture.detectChanges();
    expect(el.querySelector('.page-load-error')).toBeNull();
    expect(rows(el).length).toBeGreaterThan(0);
  });

  describe('selected account', () => {
    async function renderAt(url: string): Promise<HTMLElement> {
      const router = TestBed.inject(Router);
      router.resetConfig([{ path: '**', children: [] }]);
      await router.navigateByUrl(url);
      return render([account({ id: 7, name: '七號' }), account({ id: 8, name: '八號' })], null).nativeElement as HTMLElement;
    }

    function rowFor(el: HTMLElement, id: number): HTMLElement {
      return el.querySelector(`a.acc-row[href="/accounting/accounts/${id}"]`) as HTMLElement;
    }

    it('marks the routed account with .sel and aria-current', async () => {
      const el = await renderAt('/accounting/accounts/7');
      expect(rowFor(el, 7).classList.contains('sel')).toBe(true);
      expect(rowFor(el, 7).getAttribute('aria-current')).toBe('true');
      expect(rowFor(el, 8).classList.contains('sel')).toBe(false);
      expect(rowFor(el, 8).getAttribute('aria-current')).toBeNull();
    });

    it('follows navigation: the ring moves to the newly routed account', async () => {
      const router = TestBed.inject(Router);
      router.resetConfig([{ path: '**', children: [] }]);
      await router.navigateByUrl('/accounting/accounts/7');
      const fixture = render([account({ id: 7, name: '七號' }), account({ id: 8, name: '八號' })], null);
      const el = fixture.nativeElement as HTMLElement;
      expect(rowFor(el, 7).classList.contains('sel')).toBe(true);
      await router.navigateByUrl('/accounting/accounts/8');
      fixture.detectChanges();
      expect(el.querySelectorAll('.acc-row.sel[aria-current="true"]').length).toBe(1);
      expect(rowFor(el, 8).classList.contains('sel')).toBe(true);
      expect(rowFor(el, 7).classList.contains('sel')).toBe(false);
    });

    it('marks nothing on the list URL or /new', async () => {
      for (const url of ['/accounting/accounts', '/accounting/accounts/new']) {
        TestBed.resetTestingModule();
        await TestBed.configureTestingModule({
          imports: [AccountingAccountsComponent],
          providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
        }).compileComponents();
        http = TestBed.inject(HttpTestingController);
        const el = await renderAt(url);
        expect(el.querySelector('.acc-row.sel')).toBeNull();
        expect(el.querySelector('.acc-row[aria-current]')).toBeNull();
        for (const req of http.match('/api/accounting/accounts/debts')) {
          req.flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
        }
        http.match('/api/accounting/settings/reconciliation').forEach(req => req.flush({ auto_pay: { enabled: false, enabled_from: null } }));
        http.match(r => r.url === '/api/accounting/reconciliation/auto-pay').forEach(req => req.flush([]));
        for (const req of http.match(r => r.url === '/api/accounting/calendar/business-days')) {
          req.flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
        }
        http.verify();
      }
    });

    it('styles the selected row with the indigo ring and soft fill', () => {
      const scss = readFileSync(join(process.cwd(), 'src/app/components/accounting/accounts/accounts.scss'), 'utf8');
      const block = scss.slice(scss.indexOf('.acc-row.sel {'));
      expect(block).toContain('box-shadow: inset 0 0 0 2px var(--app-primary)');
      expect(block).toContain('background: var(--app-primary-soft)');
    });
  });

  describe('combined child cycle spend', () => {
    const PREFERENCE_BODY = {
      expense_income_colors: 'red_green', keypad_layout: 'calculator', week_start: 0, main_currency: 'TWD',
      hide_rewards_on_timeline: false, abbreviate_totals: true,
    };

    function mountAccounts(list: LedgerAccount[]): ComponentFixture<AccountingAccountsComponent> {
      const fixture = TestBed.createComponent(AccountingAccountsComponent);
      fixture.detectChanges();
      http.expectOne(r => r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true')).flush(list);
      http.expectOne('/api/accounting/imports/latest').flush({ detail: 'none' }, { status: 404, statusText: 'Not Found' });
      http.expectOne('/api/accounting/preference').flush(PREFERENCE_BODY);
      flushDebts(null);
      fixture.detectChanges();
      return fixture;
    }

    function rowFor(el: HTMLElement, id: number): HTMLElement {
      return el.querySelector(`a.acc-row[href="/accounting/accounts/${id}"]`) as HTMLElement;
    }

    it('prints 本期 <spend> over the master statement period on child rows while master and standalone rows stay unchanged', () => {
      const master = account({ ...CARD, id: 100, name: 'Bank X Card', closing_day: 15, balance: '4000', balance_main: '4000' });
      const child = account({ ...CARD, id: 101, name: 'Card A', combined_account_id: 100, closing_day: 25, balance: '-4500', balance_main: '-4500' });
      const solo = account({ ...CARD, id: 102, name: 'Solo Card', closing_day: 10, balance: '-1200', balance_main: '-1200' });

      const fixture = mountAccounts([master, child, solo]);
      const el = fixture.nativeElement as HTMLElement;

      // While loading, child shows 本期 —
      expect(rowFor(el, 101).querySelector('.bal')?.textContent?.trim()).toBe('本期 —');
      expect(rowFor(el, 100).querySelector('.bal')?.textContent?.trim()).toBe('−$500');
      expect(rowFor(el, 102).querySelector('.bal')?.textContent?.trim()).toBe('−$1,200');

      const summaryReq = http.expectOne('/api/accounting/accounts/101/summary?date_from=2026-09-16&date_to=2026-10-15');
      http.expectNone(r => r.url === '/api/accounting/accounts/102/summary');
      summaryReq.flush({
        account_id: 101, currency: 'TWD', date_from: '2026-09-16', date_to: '2026-10-15',
        spend: '-2345.0000', income: '0', rewards: '0', net: '-2345.0000', end_balance: '-4500.0000', count: 3,
      });
      fixture.detectChanges();

      const childBal = rowFor(el, 101).querySelector('.bal')!;
      expect(childBal.textContent?.trim()).toBe('本期 −$2,345');
      expect(childBal.classList.contains('neg')).toBe(true);
      expect(rowFor(el, 100).querySelector('.bal')?.textContent?.trim()).toBe('−$500');
      expect(rowFor(el, 102).querySelector('.bal')?.textContent?.trim()).toBe('−$1,200');
    });

    it('prints 本期 — when a child summary fails without breaking the page or sibling rows', () => {
      const master = account({ ...CARD, id: 100, name: 'Bank X Card', closing_day: 15, balance: '3000', balance_main: '3000' });
      const childA = account({ ...CARD, id: 101, name: 'Card A', combined_account_id: 100, balance: '-2000', balance_main: '-2000' });
      const childB = account({ ...CARD, id: 102, name: 'Card B', combined_account_id: 100, balance: '-1500', balance_main: '-1500' });

      const fixture = mountAccounts([master, childA, childB]);
      const el = fixture.nativeElement as HTMLElement;

      http.expectOne('/api/accounting/accounts/101/summary?date_from=2026-09-16&date_to=2026-10-15')
        .flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
      http.expectOne('/api/accounting/accounts/102/summary?date_from=2026-09-16&date_to=2026-10-15')
        .flush({
          account_id: 102, currency: 'TWD', date_from: '2026-09-16', date_to: '2026-10-15',
          spend: '-800.0000', income: '0', rewards: '0', net: '-800.0000', end_balance: '-1500.0000', count: 1,
        });
      fixture.detectChanges();

      expect(el.querySelector('.page-load-error')).toBeNull();
      expect(rowFor(el, 101).querySelector('.bal')?.textContent?.trim()).toBe('本期 —');
      expect(rowFor(el, 102).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$800');
    });

    it('drops a stale child summary response after a reload', () => {
      const master = account({ ...CARD, id: 100, name: 'Bank X Card', closing_day: 15, balance: '4000', balance_main: '4000' });
      const child = account({ ...CARD, id: 101, name: 'Card A', combined_account_id: 100, balance: '-4500', balance_main: '-4500' });

      const fixture = mountAccounts([master, child]);
      const el = fixture.nativeElement as HTMLElement;
      const staleReq = http.expectOne('/api/accounting/accounts/101/summary?date_from=2026-09-16&date_to=2026-10-15');

      TestBed.inject(AccountingService).refreshAccounts();
      fixture.detectChanges();
      http.expectOne(r => r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true')).flush([master, child]);
      http.expectOne('/api/accounting/imports/latest').flush({ detail: 'none' }, { status: 404, statusText: 'Not Found' });
      for (const req of http.match('/api/accounting/preference')) {
        req.flush(PREFERENCE_BODY);
      }
      flushDebts(null);
      fixture.detectChanges();

      const freshReq = http.expectOne('/api/accounting/accounts/101/summary?date_from=2026-09-16&date_to=2026-10-15');
      staleReq.flush({
        account_id: 101, currency: 'TWD', date_from: '2026-09-16', date_to: '2026-10-15',
        spend: '-9999.0000', income: '0', rewards: '0', net: '-9999.0000', end_balance: '-4500.0000', count: 1,
      });
      fixture.detectChanges();
      expect(rowFor(el, 101).querySelector('.bal')?.textContent?.trim()).toBe('本期 —');

      freshReq.flush({
        account_id: 101, currency: 'TWD', date_from: '2026-09-16', date_to: '2026-10-15',
        spend: '-350.0000', income: '0', rewards: '0', net: '-350.0000', end_balance: '-4500.0000', count: 1,
      });
      fixture.detectChanges();
      expect(rowFor(el, 101).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$350');
    });

    it('shows only the master closing date pill on nested child rows while master and standalone cards keep their pills', () => {
      const master = account({
        ...CARD, id: 100, name: 'Bank X Card', closing_day: 26, due_rule: 'days_after_closing', due_value: 20,
        balance: '0', balance_main: '0',
      });
      const childWithDay = account({
        ...CARD, id: 101, name: 'Card A', combined_account_id: 100, closing_day: 5, due_rule: 'days_after_closing', due_value: 15,
        balance: '-500', balance_main: '-500',
      });
      const childNoDay = account({
        ...CARD, id: 102, name: 'Card B', combined_account_id: 100, closing_day: null,
        balance: '-300', balance_main: '-300',
      });
      const solo = account({
        ...CARD, id: 103, name: 'Solo Card', closing_day: 10, due_rule: 'days_after_closing', due_value: 15,
        balance: '-200', balance_main: '-200',
      });

      const fixture = mountAccounts([master, childWithDay, childNoDay, solo]);
      flushBills();
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;

      expect(rowFor(el, 101).querySelector('.due .pill')?.textContent?.trim()).toBe('結帳 10/26');
      expect(rowFor(el, 102).querySelector('.due .pill')?.textContent?.trim()).toBe('結帳 10/26');
      expect(rowFor(el, 100).querySelector('.due .pill')?.textContent?.trim()).toBe('結帳 10/26 · 繳款 11/15');
      expect(rowFor(el, 103).querySelector('.due .pill')?.textContent?.trim()).toBe('結帳 10/10 · 繳款 10/25');
    });

    it('keeps previous child spend values during a reload, updates on answer, and clears only a failed child', () => {
      const master = account({ ...CARD, id: 100, name: 'Bank X Card', closing_day: 15, balance: '4000', balance_main: '4000' });
      const childA = account({ ...CARD, id: 101, name: 'Card A', combined_account_id: 100, balance: '-500', balance_main: '-500' });
      const childB = account({ ...CARD, id: 102, name: 'Card B', combined_account_id: 100, balance: '-200', balance_main: '-200' });
      const list = [master, childA, childB];

      const fixture = mountAccounts(list);
      const el = fixture.nativeElement as HTMLElement;
      http.expectOne('/api/accounting/accounts/101/summary?date_from=2026-09-16&date_to=2026-10-15').flush({
        account_id: 101, currency: 'TWD', date_from: '2026-09-16', date_to: '2026-10-15',
        spend: '-500.0000', income: '0', rewards: '0', net: '-500.0000', end_balance: '-500.0000', count: 1,
      });
      http.expectOne('/api/accounting/accounts/102/summary?date_from=2026-09-16&date_to=2026-10-15').flush({
        account_id: 102, currency: 'TWD', date_from: '2026-09-16', date_to: '2026-10-15',
        spend: '-200.0000', income: '0', rewards: '0', net: '-200.0000', end_balance: '-200.0000', count: 1,
      });
      fixture.detectChanges();
      expect(rowFor(el, 101).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$500');
      expect(rowFor(el, 102).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$200');

      const triggerReload = () => {
        TestBed.inject(AccountingService).refreshAccounts();
        fixture.detectChanges();
        http.expectOne(r => r.url === '/api/accounting/accounts' && r.urlWithParams.includes('include_archived=true')).flush(list);
        http.expectOne('/api/accounting/imports/latest').flush({ detail: 'none' }, { status: 404, statusText: 'Not Found' });
        for (const req of http.match('/api/accounting/preference')) {
          req.flush(PREFERENCE_BODY);
        }
        flushDebts(null);
        fixture.detectChanges();
      };

      // Reload 1: values stay while requests are in flight, then update on answer.
      triggerReload();
      expect(rowFor(el, 101).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$500');
      expect(rowFor(el, 102).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$200');
      http.expectOne('/api/accounting/accounts/101/summary?date_from=2026-09-16&date_to=2026-10-15').flush({
        account_id: 101, currency: 'TWD', date_from: '2026-09-16', date_to: '2026-10-15',
        spend: '-750.0000', income: '0', rewards: '0', net: '-750.0000', end_balance: '-750.0000', count: 2,
      });
      http.expectOne('/api/accounting/accounts/102/summary?date_from=2026-09-16&date_to=2026-10-15').flush({
        account_id: 102, currency: 'TWD', date_from: '2026-09-16', date_to: '2026-10-15',
        spend: '-300.0000', income: '0', rewards: '0', net: '-300.0000', end_balance: '-300.0000', count: 2,
      });
      fixture.detectChanges();
      expect(rowFor(el, 101).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$750');
      expect(rowFor(el, 102).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$300');

      // Reload 2: a failed child resets to 本期 — while its sibling keeps its value.
      triggerReload();
      http.expectOne('/api/accounting/accounts/101/summary?date_from=2026-09-16&date_to=2026-10-15')
        .flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
      const siblingReq = http.expectOne('/api/accounting/accounts/102/summary?date_from=2026-09-16&date_to=2026-10-15');
      fixture.detectChanges();
      expect(rowFor(el, 101).querySelector('.bal')?.textContent?.trim()).toBe('本期 —');
      expect(rowFor(el, 102).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$300');
      siblingReq.flush({
        account_id: 102, currency: 'TWD', date_from: '2026-09-16', date_to: '2026-10-15',
        spend: '-350.0000', income: '0', rewards: '0', net: '-350.0000', end_balance: '-350.0000', count: 3,
      });
      fixture.detectChanges();
      expect(rowFor(el, 101).querySelector('.bal')?.textContent?.trim()).toBe('本期 —');
      expect(rowFor(el, 102).querySelector('.bal')?.textContent?.trim()).toBe('本期 −$350');
    });

    it('nets a card family before splitting assets and liabilities and skips excluded children', () => {
      const bank = account({ id: 99, name: 'Bank X', balance: '88000', balance_main: '88000' });
      const master = account({ ...CARD, id: 100, name: 'Bank X Card', closing_day: 15, balance: '4000', balance_main: '4000' });
      const child = account({ ...CARD, id: 101, name: 'Card A', combined_account_id: 100, balance: '-4500', balance_main: '-4500' });
      const solo = account({ ...CARD, id: 102, name: 'Solo Card', closing_day: 10, balance: '-1200', balance_main: '-1200' });

      const el = render([bank, master, child, solo], LATEST, {}, debtsBody('0', 0)).nativeElement as HTMLElement;
      expect(el.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $88,000 · 總負債 $1,700');
      expect(el.querySelector('.total-amount.net-worth')?.textContent?.trim()).toBe('$86,300');

      TestBed.resetTestingModule();
      TestBed.configureTestingModule({
        imports: [AccountingAccountsComponent],
        providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
      });
      http = TestBed.inject(HttpTestingController);

      const excludedChild = { ...child, include_in_total: false };
      const elExcluded = render([bank, master, excludedChild, solo], LATEST, {}, debtsBody('0', 0)).nativeElement as HTMLElement;
      expect(elExcluded.querySelector('.totals-line')?.textContent?.trim()).toBe('總資產 $92,000 · 總負債 $1,200');
      expect(elExcluded.querySelector('.total-amount.net-worth')?.textContent?.trim()).toBe('$90,800');
    });
  });

});
