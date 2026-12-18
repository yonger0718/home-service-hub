import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, TestRequest, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Counterparty, DebtReviewItem, LedgerAccount, LedgerEntry, ScheduleDefinition, ScheduleInstance } from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { ToastService } from '../../../services/toast.service';
import { makeAccount, makeDefinition, makeEntry, makeInstance } from '../testing/fixtures';
import { BillState } from '../billing/billing.service';
import { StatementSummary } from '../statements/statement.model';
import { InboxItem, InboxOut } from '../inbox/inbox.model';
import { AccountingRemindersComponent, cardReminders, withImportedStatement } from './reminders';

const credit = (overrides: Partial<LedgerAccount>) => makeAccount({ is_credit: true, icon: '💳', ...overrides });

// Today is 2026-10-03.
const SOON = credit({ id: 9, name: '玉山 UNI', closing_day: 15, due_rule: 'days_after_closing', due_value: 20 }); // 09/15 → 10/05
const TOMORROW = credit({ id: 11, name: '富邦 J卡', closing_day: 25, due_rule: 'fixed_day', due_value: 4 }); // 09/25 → 10/04
const LATE = credit({ id: 12, name: '台新 FlyGo', closing_day: 28, due_rule: 'days_after_closing', due_value: 3 }); // 09/28 → 10/01
const TODAY = credit({ id: 13, name: '國泰 CUBE', closing_day: 2, due_rule: 'days_after_closing', due_value: 1 }); // 10/02 → 10/03
const FAR = credit({ id: 14, name: '遠期卡', closing_day: 30, due_rule: 'days_after_closing', due_value: 60 }); // 09/30 → 11/29
const WALLET = makeAccount({ id: 1, name: '錢包' });

function importedStatement(overrides: Partial<StatementSummary> = {}): StatementSummary {
  return {
    id: 1,
    account_id: 9,
    kind: 'card',
    currency: 'TWD',
    period_start: '2026-08-16',
    period_end: '2026-09-15',
    closing_date: '2026-09-15',
    due_date: '2026-10-05',
    opening_balance: null,
    statement_total: '100.0000',
    minimum_payment: null,
    origin: 'import',
    mode: 'live',
    status: 'open',
    conflict_open: false,
    needs_recheck: false,
    current_revision_id: 1,
    matched_count: 1,
    explained_count: 0,
    open_case_count: 0,
    incoming_deferrals_pending: 0,
    ...overrides,
  };
}

const CLOSINGS: Record<number, { end: string; due: string }> = {
  9: { end: '2026-09-15', due: '2026-10-05' },
  11: { end: '2026-09-25', due: '2026-10-04' },
  12: { end: '2026-09-28', due: '2026-10-01' },
  13: { end: '2026-10-02', due: '2026-10-03' },
};

const ALAN: Counterparty = { id: 1, name: 'Alan', open_amounts: [{ currency: 'TWD', amount: '220.0000' }] };
const BEA: Counterparty = { id: 2, name: 'Bea', open_amounts: [{ currency: 'TWD', amount: '-300.0000' }, { currency: 'JPY', amount: '5000.0000' }] };
const SETTLED: Counterparty = { id: 3, name: 'Cy', open_amounts: [] };

// `open_amount` is what is left on each original (74 had 250 collected, 71 had 200 repaid).
const OPEN_ENTRIES = [
  makeEntry({ id: 71, kind: 'payable', amount: '300.0000', open_amount: '100.0000', counterparty_id: 2, counterparty: 'Bea', entry_date: '2026-09-25' }),
  makeEntry({ id: 72, kind: 'receivable', amount: '-50.0000', open_amount: '50.0000', counterparty_id: 1, counterparty: 'Alan', entry_date: '2026-09-20' }),
  makeEntry({ id: 73, kind: 'receivable', amount: '-5000.0000', open_amount: '5000.0000', currency: 'JPY', counterparty_id: 2, counterparty: 'Bea', entry_date: '2026-09-10' }),
  makeEntry({ id: 74, kind: 'receivable', amount: '-420.0000', open_amount: '170.0000', counterparty_id: 1, counterparty: 'Alan', entry_date: '2026-09-01' }),
];

const ALAN_OPEN = OPEN_ENTRIES.filter(entry => entry.counterparty_id === 1);

const INBOX_URL = '/api/accounting/reconciliation/inbox';

function inboxOut(items: InboxItem[] = []): InboxOut {
  return {
    generated_at: '2026-10-03T00:00:00Z',
    counts: { ask: items.length, ask_items: items.length, proposed: 0, balance_gap: 0, settlement: 0, dividend: 0, other: 0 },
    accounts: items.length > 0 ? [{ id: 1, name: '玉山', currency: 'TWD', is_credit: false, items }] : [],
  };
}

/** One unfolded 銀行有、你沒記 card per case id. */
function bankOnly(caseId: number): InboxItem {
  return {
    case_id: caseId,
    case_version: 1,
    kind: 'line_unmatched',
    status: 'open',
    question: 'bank_only',
    folded: false,
    group_key: null,
    statement: { id: 10, period_end: '2026-09-30' },
    line: { id: caseId, date: '2026-09-03', merchant: `店 ${caseId}`, amount: '-120.0000', line_kind: 'purchase' },
    entry: null,
    candidates: [],
    proposal: null,
    actions: ['record', 'dismiss'],
    rule_hint: null,
  };
}

describe('cardReminders logo', () => {
  it('cardReminders carries the account logo', () => {
    const bill = {
      accountId: 10, name: '國泰卡', period: { start: '2026-09-01', end: '2026-09-30' }, due: '2026-10-15', payDate: '2026-10-15',
      currency: 'TWD', statement: 100, paid: 0, remaining: 100,
    } as unknown as BillState;
    const rows = cardReminders([bill], [{ id: 10, icon: '🏔', logo: 'cathay-united', logo_hash: 'abc' }], '2026-10-03');
    expect(rows[0].logo).toBe('cathay-united');
    expect(rows[0].logoHash).toBe('abc');
    expect(cardReminders([bill], [{ id: 10, icon: null, logo: null, logo_hash: null }], '2026-10-03')[0].logo).toBeNull();
  });
});

describe('withImportedStatement', () => {
  const row = {
    accountId: 9,
    name: '玉山 UNI',
    icon: '💳',
    logo: null,
    logoHash: null,
    currency: 'TWD',
    periodEnd: '2026-09-15',
    due: '2026-10-05',
    dueText: '10/05 截止',
    estimated: true,
    figures: [
      { label: '應繳', text: '$100' },
      { label: '已繳', text: '$0' },
      { label: '剩餘', text: '$100' },
    ],
    countdown: '還有 2 天',
    overdue: false,
    soon: false,
    recon: null,
  };

  it('keeps the ledger figures when no statement closes on that day', () => {
    expect(withImportedStatement(row, [importedStatement({ period_end: '2026-08-15' })])).toBe(row);
  });

  it('puts the statement total beside a ledger estimate, labelled 帳單 / 帳本', () => {
    const out = withImportedStatement(row, [importedStatement({ statement_total: '130.0000' })]);
    expect(out.figures.map(figure => `${figure.label} ${figure.text}`)).toEqual(['帳單 $130', '帳本 $100', '已繳 $0', '剩餘 $100']);
    expect(out.recon).toEqual({ statementId: 1, k: expect.any(Number), n: expect.any(Number) });
  });

  it('only relabels 應繳 to 帳單 when the bill already is the bank total', () => {
    const out = withImportedStatement({ ...row, estimated: false }, [importedStatement({ statement_total: '100.0000' })]);
    expect(out.figures.map(figure => `${figure.label} ${figure.text}`)).toEqual(['帳單 $100', '已繳 $0', '剩餘 $100']);
    expect(out.recon?.statementId).toBe(1);
  });
});

const REVIEWS_URL = '/api/accounting/debt-events/to-review';

describe('AccountingRemindersComponent', () => {
  let http: HttpTestingController;

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 9, 3, 12, 0, 0));
    TestBed.configureTestingModule({
      imports: [AccountingRemindersComponent],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
    });
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    // The 對帳 chip reads statements for cards already in the due window. Tests that don't care flush nothing.
    for (const request of http.match(r => /\/accounts\/\d+\/statements$/.test(r.url))) {
      request.flush([]);
    }
    // The business-day calendar is read once per session and never gates the page; tests that do not care leave it.
    for (const request of http.match(r => r.url === '/api/accounting/calendar/business-days')) {
      request.flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
    }
    // The closes that wait for the owner (#401) are read beside the page and never gate it.
    for (const request of http.match(r => r.url === REVIEWS_URL)) {
      request.flush({ items: [], total: 0 });
    }
    http.verify();
    vi.useRealTimers();
  });

  function text(node: Element | null | undefined): string {
    return node?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
  }

  function flushLoad(
    accounts: LedgerAccount[],
    counterparties: Counterparty[],
    open: LedgerEntry[],
    queue: ScheduleInstance[] = [],
    definitions: ScheduleDefinition[] = [],
    inbox: InboxOut = inboxOut(),
  ): void {
    http.expectOne(r => r.url === '/api/accounting/accounts').flush(accounts);
    http.expectOne('/api/accounting/counterparties').flush(counterparties);
    const req = http.expectOne(r => r.url === '/api/accounting/entries' && !r.params.has('counterparty_id'));
    expect(req.request.params.get('open')).toBe('true');
    req.flush({ items: open, total: open.length, limit: 500, offset: 0 });
    const queueReq = http.expectOne(r => r.url === '/api/accounting/schedules/instances');
    expect(queueReq.request.params.get('queue')).toBe('true');
    queueReq.flush(queue);
    http.expectOne(r => r.url === '/api/accounting/schedules/definitions').flush(definitions);
    http.expectOne(r => r.url === INBOX_URL).flush(inbox);
  }

  function flushBill(accountId: number, spend: string, payments: string[] = [], paidTo = '2026-10-03', statementTotal: string | null = null): void {
    const { end } = CLOSINGS[accountId];
    http
      .expectOne(r => r.url === `/api/accounting/accounts/${accountId}/summary` && r.params.get('date_to') === end)
      .flush({
        account_id: accountId, currency: 'TWD', date_from: '', date_to: end, spend, income: '0', rewards: '0', net: spend,
        end_balance: spend, count: 1, charges: spend, statement_total: statementTotal,
      });
    const paymentsReq = http.expectOne(
      r => r.url === `/api/accounting/accounts/${accountId}/entries` && r.params.get('date_from') === end,
    );
    // Payments count up to today (before every card's next closing here), past the due date too.
    expect(paymentsReq.request.params.get('date_to')).toBe(paidTo);
    paymentsReq.flush({
      items: payments.map((amount, index) => makeEntry({ id: 90 + index, kind: 'transfer_in', amount })),
      total: payments.length,
      limit: 100,
      offset: 0,
    });
  }

  function render(
    accounts: LedgerAccount[] = [],
    counterparties: Counterparty[] = [],
    open: LedgerEntry[] = [],
    queue: ScheduleInstance[] = [],
    definitions: ScheduleDefinition[] = [],
    inbox: InboxOut = inboxOut(),
  ) {
    const fixture = TestBed.createComponent(AccountingRemindersComponent);
    fixture.detectChanges();
    flushLoad(accounts, counterparties, open, queue, definitions, inbox);
    fixture.detectChanges();
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }

  function tab(el: HTMLElement, label: string): HTMLButtonElement {
    return Array.from(el.querySelectorAll<HTMLButtonElement>('.tabs [role="radio"]')).find(button => text(button) === label)!;
  }

  it('lists cards with something left to pay, soonest due first, with the countdown wording', () => {
    TestBed.inject(LayoutModeService).set('phone');
    const { fixture, el } = render([WALLET, SOON, TOMORROW, LATE, TODAY, FAR]);
    expect(el.querySelector('.back-link')?.getAttribute('aria-label')).toBe('返回記錄');
    // FAR falls due 57 days away: never asked for.
    http.expectNone(r => r.url.startsWith('/api/accounting/accounts/14/'));
    flushBill(9, '-12345.0000', ['5000.0000']);
    flushBill(11, '-800.0000');
    flushBill(12, '-300.0000');
    flushBill(13, '-100.0000', ['100.0000']);
    fixture.detectChanges();

    const rows = Array.from(el.querySelectorAll('.card-row'));
    expect(rows.map(row => text(row.querySelector('.name')))).toEqual(['台新 FlyGo', '富邦 J卡', '玉山 UNI']);
    // 富邦 J卡 falls due Sun 10-04: the bank debits Mon 10-05, so the countdown counts to the debit day (#197).
    expect(rows.map(row => text(row.querySelector('.countdown')))).toEqual(['已逾期 2 天', '還有 2 天', '還有 2 天']);
    expect(rows.map(row => text(row.querySelector('.due-date')))).toEqual(['10/01 截止', '10/04 截止 · 10/05 扣款', '10/05 截止']);
    expect(rows[0].querySelector('.countdown')!.classList).toContain('overdue');
    expect(rows[1].querySelector('.countdown')!.classList).not.toContain('soon');
    expect(rows[2].querySelector('.countdown')!.classList).not.toContain('soon');
    expect(Array.from(rows[2].querySelectorAll('.figs .fig')).map(text)).toEqual(['應繳 $12,345（估算）', '已繳 $5,000', '剩餘 $7,345']);
    expect(text(rows[2].querySelector('.due-date'))).toBe('10/05 截止');
  });

  it('places an imported statement that did not supply the bill beside the ledger estimate, with a sibling 對帳 chip', () => {
    const { fixture, el } = render([SOON]);
    flushBill(9, '-12345.0000', ['5000.0000']);
    http.expectOne('/api/accounting/accounts/9/statements').flush([
      importedStatement({ period_end: '2026-09-15', statement_total: '13000.0000', matched_count: 37, open_case_count: 14 }),
    ]);
    fixture.detectChanges();

    const row = el.querySelector('.card-row')!;
    const chip = el.querySelector('a.recon-chip')!;
    expect(Array.from(row.querySelectorAll('.figs .fig')).map(text)).toEqual([
      '帳單 $13,000', '帳本 $12,345（估算）', '已繳 $5,000', '剩餘 $7,345',
    ]);
    expect(text(chip)).toBe('對帳 37/51');
    expect(chip.getAttribute('href')).toBe('/accounting/accounts/9/statements/1');
    expect(row.contains(chip)).toBe(false);
  });

  it('leaves the ledger 應繳 when the imported statement is a different cycle', () => {
    const { fixture, el } = render([SOON]);
    flushBill(9, '-100.0000');
    http.expectOne('/api/accounting/accounts/9/statements').flush([importedStatement({ period_end: '2026-08-15' })]);
    fixture.detectChanges();

    expect(text(el.querySelector('.card-row .fig'))).toBe('應繳 $100（估算）');
    expect(el.querySelector('.recon-chip')).toBeNull();
  });

  it('labels the bill 帳單, once and unmarked, when the imported statement supplies it', () => {
    const { fixture, el } = render([SOON]);
    flushBill(9, '-12345.0000', ['5000.0000'], '2026-10-03', '13000.0000');
    http.expectOne('/api/accounting/accounts/9/statements').flush([
      importedStatement({ period_end: '2026-09-15', statement_total: '13000.0000', matched_count: 37, open_case_count: 14 }),
    ]);
    fixture.detectChanges();

    expect(Array.from(el.querySelectorAll('.card-row .figs .fig')).map(text)).toEqual(['帳單 $13,000', '已繳 $5,000', '剩餘 $8,000']);
    expect(text(el.querySelector('a.recon-chip')!)).toBe('對帳 37/51');
  });

  it('keeps an unmarked 應繳 when the bank statement supplying the bill closes on another day', () => {
    const { fixture, el } = render([SOON]);
    flushBill(9, '-12345.0000', [], '2026-10-03', '13000.0000');
    http.expectOne('/api/accounting/accounts/9/statements').flush([importedStatement({ period_end: '2026-09-17' })]);
    fixture.detectChanges();

    expect(text(el.querySelector('.card-row .fig'))).toBe('應繳 $13,000');
    expect(el.querySelector('.recon-chip')).toBeNull();
  });

  it('clears an overdue bill paid late, before the next closing', () => {
    vi.setSystemTime(new Date(2026, 9, 9, 12, 0, 0));
    const { fixture, el } = render([SOON]);
    // 10/05 was the due date; the payment window runs to today (10/09), the next closing being 10/15.
    flushBill(9, '-100.0000', ['100.0000'], '2026-10-09');
    fixture.detectChanges();
    expect(el.querySelector('.card-row')).toBeNull();
    expect(text(el.querySelector('.empty'))).toBe('目前沒有待處理項目');
  });

  it('keeps an unpaid bill overdue until the next closing', () => {
    vi.setSystemTime(new Date(2026, 9, 14, 12, 0, 0));
    const { fixture, el } = render([SOON]);
    flushBill(9, '-100.0000', [], '2026-10-14');
    fixture.detectChanges();
    expect(text(el.querySelector('.card-row .countdown'))).toBe('已逾期 9 天');
  });

  it('lists a card whose statement is the calendar month', () => {
    const monthly = credit({ id: 15, name: '月結卡', closing_day: null, due_rule: 'fixed_day', due_value: 5 });
    const { fixture, el } = render([monthly]);
    const summary = http.expectOne(r => r.url === '/api/accounting/accounts/15/summary');
    expect([summary.request.params.get('date_from'), summary.request.params.get('date_to')]).toEqual(['2026-09-01', '2026-09-30']);
    summary.flush({
      account_id: 15, currency: 'TWD', date_from: '', date_to: '', spend: '-900.0000', income: '0', rewards: '0', net: '0',
      end_balance: '0', count: 1,
    });
    const payments = http.expectOne(r => r.url === '/api/accounting/accounts/15/entries');
    expect([payments.request.params.get('date_from'), payments.request.params.get('date_to')]).toEqual(['2026-09-30', '2026-10-03']);
    payments.flush({ items: [], total: 0, limit: 100, offset: 0 });
    fixture.detectChanges();

    expect(text(el.querySelector('.card-row .name'))).toBe('月結卡');
    expect(text(el.querySelector('.card-row .countdown'))).toBe('還有 2 天');
  });

  it("lists a master card once, with its combined card's spend, and never the combined card", () => {
    const child = credit({ id: 16, name: '玉山 UNI 副卡', closing_day: 15, due_rule: 'days_after_closing', due_value: 20, combined_account_id: 9 });
    const { fixture, el } = render([SOON, child]);
    http
      .expectOne(r => r.url === '/api/accounting/accounts/16/summary')
      .flush({
        account_id: 16, currency: 'TWD', date_from: '', date_to: '', spend: '-345.0000', income: '0', rewards: '0',
        net: '0', end_balance: '0', count: 1,
      });
    // The 副卡's payments count toward the master (#196): a 345 paid on the 副卡 leaves the master's 1,000.
    const childPayments = http.expectOne(r => r.url === '/api/accounting/accounts/16/entries');
    expect([childPayments.request.params.get('kind'), childPayments.request.params.get('date_from')]).toEqual(['transfer_in', '2026-09-15']);
    childPayments.flush({ items: [makeEntry({ id: 95, kind: 'transfer_in', amount: '345.0000' })], total: 1, limit: 100, offset: 0 });
    flushBill(9, '-1000.0000');
    fixture.detectChanges();

    const rows = Array.from(el.querySelectorAll('.card-row'));
    expect(rows.map(row => text(row.querySelector('.name')))).toEqual(['玉山 UNI']);
    expect(Array.from(rows[0].querySelectorAll('.fig')).map(text)).toEqual(['應繳 $1,345（估算）', '已繳 $345', '剩餘 $1,000']);
  });

  it('shows 帳單讀取失敗 with 重試 instead of the empty state when a statement cannot be read', () => {
    const { fixture, el } = render([SOON]);
    http
      .expectOne(r => r.url === '/api/accounting/accounts/9/summary')
      .flush({
        account_id: 9, currency: 'TWD', date_from: '', date_to: '', spend: '-100.0000', income: '0', rewards: '0',
        net: '0', end_balance: '0', count: 1,
      });
    http.expectOne(r => r.url === '/api/accounting/accounts/9/entries').flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();

    expect(el.querySelector('.empty')).toBeNull();
    expect(el.querySelector('.card-row')).toBeNull();
    expect(text(el.querySelector('.bill-error .banner-title'))).toBe('帳單讀取失敗');
    expect(el.querySelector('.bill-error .banner-detail')).toBeNull();
    tab(el, '信用卡帳單').click();
    fixture.detectChanges();
    expect(el.querySelector('.bill-error')).not.toBeNull();
    tab(el, '借還款追蹤').click();
    fixture.detectChanges();
    expect(el.querySelector('.bill-error')).toBeNull();
    expect(text(el.querySelector('.empty'))).toBe('目前沒有待處理項目');

    tab(el, '全部').click();
    fixture.detectChanges();
    el.querySelector<HTMLButtonElement>('.bill-error .banner-action')!.click();
    fixture.detectChanges();
    flushBill(9, '-100.0000');
    fixture.detectChanges();
    expect(el.querySelector('.bill-error')).toBeNull();
    expect(text(el.querySelector('.card-row .name'))).toBe('玉山 UNI');
  });

  it("shows the reason when a combined card's currency differs from the master's", () => {
    const child = credit({ id: 16, name: '美金副卡', currency: 'USD', closing_day: 15, due_rule: 'days_after_closing', due_value: 20, combined_account_id: 9 });
    const { fixture, el } = render([SOON, child]);
    http
      .expectOne(r => r.url === '/api/accounting/accounts/16/summary')
      .flush({
        account_id: 16, currency: 'USD', date_from: '', date_to: '', spend: '-30.0000', income: '0', rewards: '0',
        net: '0', end_balance: '0', count: 1,
      });
    http.expectOne(r => r.url === '/api/accounting/accounts/16/entries').flush({ items: [], total: 0, limit: 100, offset: 0 });
    flushBill(9, '-1000.0000');
    fixture.detectChanges();

    expect(el.querySelector('.card-row')).toBeNull();
    expect(el.querySelector('.empty')).toBeNull();
    expect(text(el.querySelector('.bill-error .banner-title'))).toBe('帳單讀取失敗');
    expect(text(el.querySelector('.bill-error .banner-detail'))).toBe('幣別不同');
  });

  it('counts a Saturday due date to the Monday debit, not 今天 (#197)', () => {
    // Due Sat 2026-10-03 (today): the bank debits Mon 10-05, so the card is not overdue and not due today.
    const { fixture, el } = render([TODAY]);
    flushBill(13, '-100.0000');
    fixture.detectChanges();
    expect(text(el.querySelector('.card-row .countdown'))).toBe('還有 2 天');
    expect(text(el.querySelector('.card-row .due-date'))).toBe('10/03 截止 · 10/05 扣款');
    expect(el.querySelector('.card-row .countdown')!.classList).not.toContain('overdue');
  });

  it("opens the card's passbook on tap", () => {
    const { fixture, el } = render([SOON]);
    flushBill(9, '-100.0000');
    fixture.detectChanges();
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);

    el.querySelector<HTMLButtonElement>('.card-row')!.click();

    expect(navigate).toHaveBeenCalledWith(['/accounting/accounts', 9]);
  });

  it('lists counterparties with open rows, by name, with 應收 and 應付 totals and counts but no last date', () => {
    const { el } = render([], [ALAN, SETTLED, BEA], OPEN_ENTRIES);

    const rows = Array.from(el.querySelectorAll('.debt-row'));
    expect(rows.map(row => text(row.querySelector('.name')))).toEqual(['Alan', 'Bea']);
    expect(el.querySelector('.debt-row .last')).toBeNull();
    const beaSides = Array.from(rows[1].querySelectorAll('.side'));
    expect(beaSides.map(side => text(side.querySelector('.side-total')))).toEqual(['應收 +¥5,000', '應付 −$100']);
    expect(beaSides.map(side => text(side.querySelector('.side-count')))).toEqual(['1 筆應收款項', '1 筆應付款項']);
    expect(beaSides[0].querySelector('.side-total')!.classList).toContain('pos');
    expect(beaSides[1].querySelector('.side-total')!.classList).toContain('neg');
    // Remaining amounts, not the originals: 50 + (420 − 250).
    const alanSides = Array.from(rows[0].querySelectorAll('.side'));
    expect(alanSides.map(side => [text(side.querySelector('.side-total')), text(side.querySelector('.side-count'))])).toEqual([
      ['應收 +$220', '2 筆應收款項'],
    ]);
  });

  it('keeps both sides of a counterparty whose receivables and payables net to zero', () => {
    const dee: Counterparty = { id: 4, name: 'Dee', open_amounts: [] };
    const { el } = render([], [dee], [
      makeEntry({ id: 81, kind: 'receivable', amount: '-100.0000', open_amount: '100.0000', counterparty_id: 4, entry_date: '2026-09-02' }),
      makeEntry({ id: 82, kind: 'payable', amount: '100.0000', open_amount: '100.0000', counterparty_id: 4, entry_date: '2026-09-03' }),
    ]);
    expect(Array.from(el.querySelectorAll('.debt-row .side-total')).map(text)).toEqual(['應收 +$100', '應付 −$100']);
  });

  it("expands a counterparty's open entries as timeline rows that open the detail", () => {
    const { fixture, el } = render([], [ALAN], ALAN_OPEN);
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    const toggle = el.querySelector<HTMLButtonElement>('.debt-row')!;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');

    toggle.click();
    fixture.detectChanges();
    const req = http.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('counterparty_id') === '1');
    expect(req.request.params.get('open')).toBe('true');
    req.flush({ items: OPEN_ENTRIES.filter(entry => entry.counterparty_id === 1), total: 2, limit: 500, offset: 0 });
    fixture.detectChanges();

    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const rows = Array.from(el.querySelectorAll<HTMLButtonElement>('.debt-entries .entry-row'));
    expect(rows.map(row => row.dataset['entryId'])).toEqual(['72', '74']);
    // The signed remaining under the row's own date, with the original and what came back once something was collected.
    expect(text(rows[0].querySelector('.amt'))).toBe('+$50 2026/09/20');
    expect(rows[0].querySelector('.amt')!.classList).toContain('pos');
    expect(text(rows[0].querySelector('.amt .remaining-detail'))).toBe('2026/09/20');
    expect(text(rows[1].querySelector('.amt'))).toBe('+$170 2026/09/01 · 原始 $420 · 已收 $250');
    expect(text(rows[1].querySelector('.amt .remaining-detail'))).toBe('2026/09/01 · 原始 $420 · 已收 $250');
    rows[1].click();
    // ✕ on the detail comes back here.
    expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 74], { state: { closeTo: 'reminders' } });

    toggle.click();
    fixture.detectChanges();
    expect(el.querySelector('.debt-entries')).toBeNull();
  });

  it('shows a payable as −remaining with what was repaid, and a closed original as 已結清', () => {
    const { fixture, el } = render([], [BEA], OPEN_ENTRIES.filter(entry => entry.counterparty_id === 2));
    el.querySelector<HTMLButtonElement>('.debt-row')!.click();
    fixture.detectChanges();
    const closed = makeEntry({
      id: 75, kind: 'payable', amount: '80.0000', open_amount: '0.0000', is_closed: true, counterparty_id: 2, entry_date: '2026-09-05',
    });
    http
      .expectOne(r => r.params.get('counterparty_id') === '2')
      .flush({ items: [OPEN_ENTRIES[0], closed], total: 2, limit: 500, offset: 0 });
    fixture.detectChanges();

    const rows = Array.from(el.querySelectorAll<HTMLElement>('.debt-entries .entry-row'));
    expect(text(rows[0].querySelector('.amt'))).toBe('−$100 2026/09/25 · 原始 $300 · 已還 $200');
    expect(rows[0].querySelector('.amt')!.classList).toContain('neg');
    expect(text(rows[1].querySelector('.amt'))).toBe('已結清 2026/09/05');
    expect(rows[1].querySelector('.amt')!.classList).toContain('muted');
    expect(rows[1].querySelector('.amt')!.classList).not.toContain('neg');
    expect(rows[1].dataset['entryId']).toBe('75');
  });

  it('switches between 全部, 信用卡帳單 and 借還款追蹤, cards first in 全部', () => {
    const { fixture, el } = render([SOON], [ALAN], ALAN_OPEN);
    flushBill(9, '-100.0000');
    fixture.detectChanges();

    expect(tab(el, '全部').getAttribute('aria-checked')).toBe('true');
    const card = el.querySelector('.card-row')!;
    const debt = el.querySelector('.debt-row')!;
    expect(card.compareDocumentPosition(debt) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    tab(el, '信用卡帳單').click();
    fixture.detectChanges();
    expect(tab(el, '信用卡帳單').getAttribute('aria-checked')).toBe('true');
    expect(el.querySelectorAll('.card-row').length).toBe(1);
    expect(el.querySelector('.debt-row')).toBeNull();

    tab(el, '借還款追蹤').click();
    fixture.detectChanges();
    expect(el.querySelector('.card-row')).toBeNull();
    expect(el.querySelectorAll('.debt-row').length).toBe(1);
  });

  describe('借還款追蹤 filters', () => {
    function select(el: HTMLElement, label: string): HTMLSelectElement {
      return el.querySelector<HTMLSelectElement>(`.debt-filters select[aria-label="${label}"]`)!;
    }

    function choose(fixture: { detectChanges(): void }, control: HTMLSelectElement, value: string): void {
      control.value = value;
      control.dispatchEvent(new Event('change'));
      fixture.detectChanges();
    }

    function renderDebts() {
      const view = render([], [ALAN, SETTLED, BEA], OPEN_ENTRIES);
      tab(view.el, '借還款追蹤').click();
      view.fixture.detectChanges();
      return view;
    }

    const names = (el: HTMLElement) => Array.from(el.querySelectorAll('.debt-row .name')).map(text);

    it('shows only on 借還款追蹤, with every 對象 that has open rows and 全部 / 應收 / 應付', () => {
      const { fixture, el } = render([], [ALAN, SETTLED, BEA], OPEN_ENTRIES);
      expect(el.querySelector('.debt-filters')).toBeNull();
      tab(el, '借還款追蹤').click();
      fixture.detectChanges();

      const filters = el.querySelector('.debt-filters')!;
      expect(filters.classList).toContain('filters');
      expect(Array.from(filters.querySelectorAll('select')).map(control => control.getAttribute('aria-label'))).toEqual(['對象', '借／還']);
      expect(filters.querySelector('input')).toBeNull();
      expect(Array.from(select(el, '對象').options).map(text)).toEqual(['全部對象', 'Alan', 'Bea']);
      expect(Array.from(select(el, '借／還').options).map(text)).toEqual(['全部', '應收', '應付']);
    });

    it('借／還 = 應付 hides receivable-only 對象 and keeps only the payable side', () => {
      const { fixture, el } = renderDebts();
      choose(fixture, select(el, '借／還'), 'payable');

      expect(names(el)).toEqual(['Bea']);
      expect(Array.from(el.querySelectorAll('.debt-row .side-total')).map(text)).toEqual(['應付 −$100']);
      expect(Array.from(el.querySelectorAll('.debt-row .side-count')).map(text)).toEqual(['1 筆應付款項']);
      // The 對象 select still offers every 對象 with open rows.
      expect(Array.from(select(el, '對象').options).map(text)).toEqual(['全部對象', 'Alan', 'Bea']);

      choose(fixture, select(el, '借／還'), 'receivable');
      expect(names(el)).toEqual(['Alan', 'Bea']);
      expect(Array.from(el.querySelectorAll('.debt-row .side-total')).map(text)).toEqual(['應收 +$220', '應收 +¥5,000']);
    });

    it('對象 narrows the list to one, and a mismatch says so instead of the empty state', () => {
      const { fixture, el } = renderDebts();
      choose(fixture, select(el, '對象'), '2');
      expect(names(el)).toEqual(['Bea']);

      choose(fixture, select(el, '借／還'), 'receivable');
      expect(names(el)).toEqual(['Bea']);
      choose(fixture, select(el, '對象'), '1');
      choose(fixture, select(el, '借／還'), 'payable');
      expect(names(el)).toEqual([]);
      expect(el.querySelector('.empty')).toBeNull();
      expect(text(el.querySelector('.filtered-out'))).toBe('沒有符合篩選的項目');

      choose(fixture, select(el, '對象'), '');
      expect(names(el)).toEqual(['Bea']);
    });

    it('shows only matching rows under an expanded 對象', () => {
      const { fixture, el } = renderDebts();
      el.querySelectorAll<HTMLButtonElement>('.debt-row')[1].click();
      fixture.detectChanges();
      http
        .expectOne(r => r.params.get('counterparty_id') === '2')
        .flush({ items: OPEN_ENTRIES.filter(entry => entry.counterparty_id === 2), total: 2, limit: 500, offset: 0 });
      fixture.detectChanges();
      const ids = () => Array.from(el.querySelectorAll<HTMLElement>('.debt-entries .entry-row')).map(row => row.dataset['entryId']);
      expect(ids()).toEqual(['71', '73']);

      choose(fixture, select(el, '借／還'), 'receivable');
      expect(ids()).toEqual(['73']);
    });

    it('filters client-side, keep their value across tabs, and leave the 全部 tab (and its count source) alone', () => {
      const { fixture, el } = renderDebts();
      choose(fixture, select(el, '借／還'), 'payable');
      // No new read: the bell's open rows are untouched.
      http.expectNone(r => r.url === '/api/accounting/entries');
      expect(fixture.componentInstance.openEntries().length).toBe(4);

      tab(el, '全部').click();
      fixture.detectChanges();
      expect(el.querySelector('.debt-filters')).toBeNull();
      expect(names(el)).toEqual(['Alan', 'Bea']);

      tab(el, '借還款追蹤').click();
      fixture.detectChanges();
      expect(select(el, '借／還').value).toBe('payable');
      expect(names(el)).toEqual(['Bea']);
    });
  });

  it('shows the empty state once nothing is pending, not while a statement is still being read', () => {
    const { fixture, el } = render([SOON], [SETTLED], []);
    expect(el.querySelector('.empty')).toBeNull();

    flushBill(9, '-100.0000', ['100.0000']);
    fixture.detectChanges();

    expect(text(el.querySelector('.empty'))).toBe('目前沒有待處理項目');
    tab(el, '借還款追蹤').click();
    fixture.detectChanges();
    expect(text(el.querySelector('.empty'))).toBe('目前沒有待處理項目');
  });

  it('reloads after an entry write and keeps an expanded counterparty open with fresh rows', () => {
    const { fixture, el } = render([SOON], [ALAN], ALAN_OPEN);
    flushBill(9, '-100.0000');
    el.querySelector<HTMLButtonElement>('.debt-row')!.click();
    fixture.detectChanges();
    http.expectOne(r => r.params.get('counterparty_id') === '1').flush({ items: [], total: 0, limit: 500, offset: 0 });

    TestBed.inject(AccountingService).deleteEntry(72).subscribe();
    http.expectOne(r => r.method === 'DELETE').flush(null);
    fixture.detectChanges();

    flushLoad([SOON], [ALAN], OPEN_ENTRIES.slice(3));
    http.expectOne(r => r.params.get('counterparty_id') === '1').flush({ items: OPEN_ENTRIES.slice(3), total: 1, limit: 500, offset: 0 });
    fixture.detectChanges();
    flushBill(9, '-100.0000', ['100.0000']);
    fixture.detectChanges();

    expect(el.querySelector('.card-row')).toBeNull();
    expect(text(el.querySelector('.debt-row .side-count'))).toBe('1 筆應收款項');
    expect(Array.from(el.querySelectorAll<HTMLElement>('.debt-entries .entry-row')).map(row => row.dataset['entryId'])).toEqual(['74']);
  });

  it('reloads after an account write, re-reading the statement with the new due rule', () => {
    const { fixture, el } = render([SOON]);
    flushBill(9, '-100.0000');
    fixture.detectChanges();
    expect(text(el.querySelector('.card-row .countdown'))).toBe('還有 2 天');

    TestBed.inject(AccountingService).updateAccount(9, {} as never).subscribe();
    http.expectOne(r => r.method === 'PUT').flush({});
    fixture.detectChanges();
    // Due day moved from 10/05 (20 days after closing) to 10/04 (19 days).
    flushLoad([{ ...SOON, due_value: 19 }], [], []);
    fixture.detectChanges();
    // The write starts a new round at once (the old 10/05 statement is re-read) and the reloaded card adds 10/04's.
    const summaries = http.match(r => r.url === '/api/accounting/accounts/9/summary');
    const payments = http.match(r => r.url === '/api/accounting/accounts/9/entries');
    expect(payments.map(req => req.request.params.get('date_from'))).toEqual(['2026-09-15', '2026-09-15']);
    for (const summary of summaries) {
      summary.flush({
        account_id: 9, currency: 'TWD', date_from: '', date_to: '', spend: '-100.0000', income: '0', rewards: '0',
        net: '0', end_balance: '0', count: 1,
      });
    }
    payments.forEach(req => req.flush({ items: [], total: 0, limit: 100, offset: 0 }));
    fixture.detectChanges();

    // The new rule puts the due date on Sun 10-04: the bank debits Mon 10-05 (#197), the same countdown as before.
    expect(text(el.querySelector('.card-row .countdown'))).toBe('還有 2 天');
    expect(text(el.querySelector('.card-row .due-date'))).toBe('10/04 截止 · 10/05 扣款');
  });

  it('drops a superseded load', () => {
    const fixture = TestBed.createComponent(AccountingRemindersComponent);
    fixture.detectChanges();
    const first = {
      accounts: http.expectOne(r => r.url === '/api/accounting/accounts'),
      counterparties: http.expectOne('/api/accounting/counterparties'),
      open: http.expectOne(r => r.url === '/api/accounting/entries'),
      queue: http.expectOne(r => r.url === '/api/accounting/schedules/instances'),
      definitions: http.expectOne(r => r.url === '/api/accounting/schedules/definitions'),
      inbox: http.expectOne(r => r.url === INBOX_URL),
    };
    TestBed.inject(AccountingService).deleteEntry(1).subscribe();
    http.expectOne(r => r.method === 'DELETE').flush(null);
    fixture.detectChanges();
    flushLoad([], [ALAN], ALAN_OPEN);
    first.accounts.flush([]);
    first.counterparties.flush([]);
    first.open.flush({ items: [], total: 0, limit: 500, offset: 0 });
    first.queue.flush([]);
    first.definitions.flush([]);
    first.inbox.flush(inboxOut([bankOnly(1)]));
    fixture.detectChanges();

    expect((fixture.nativeElement as HTMLElement).querySelectorAll('.debt-row').length).toBe(1);
    expect((fixture.nativeElement as HTMLElement).querySelector('app-inbox-panel')).toBeNull();
  });

  it('shows a load error', () => {
    const fixture = TestBed.createComponent(AccountingRemindersComponent);
    fixture.detectChanges();
    http.expectOne('/api/accounting/counterparties').flush([]);
    http.expectOne(r => r.url === '/api/accounting/entries').flush({ items: [], total: 0, limit: 500, offset: 0 });
    http.expectOne(r => r.url === '/api/accounting/schedules/instances').flush([]);
    http.expectOne(r => r.url === '/api/accounting/schedules/definitions').flush([]);
    http.expectOne(r => r.url === INBOX_URL).flush(inboxOut());
    http.expectOne(r => r.url === '/api/accounting/accounts').flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('.page-load-error .banner-title')?.textContent?.trim()).toBe('提醒讀取失敗，請稍後再試。');
    expect(el.querySelector('.page-load-error [role="alert"]')).not.toBeNull();
    expect(el.querySelector('.page-load-error .banner-close')).toBeNull();
  });

  it('重試 keeps the banner through the read (same node, button disabled, a double press reads once); a second failure keeps it; success removes it and focus stays in the page', async () => {
    const fixture = TestBed.createComponent(AccountingRemindersComponent);
    fixture.detectChanges();
    const readAll = () => {
      http.expectOne('/api/accounting/counterparties').flush([]);
      http.expectOne(r => r.url === '/api/accounting/entries').flush({ items: [], total: 0, limit: 500, offset: 0 });
      http.expectOne(r => r.url === '/api/accounting/schedules/instances').flush([]);
      http.expectOne(r => r.url === '/api/accounting/schedules/definitions').flush([]);
      http.expectOne(r => r.url === INBOX_URL).flush(inboxOut());
    };
    const el = fixture.nativeElement as HTMLElement;
    readAll();
    http.expectOne(r => r.url === '/api/accounting/accounts').flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    const banner = el.querySelector('.page-load-error')!;
    const button = banner.querySelector<HTMLButtonElement>('.banner-action')!;
    button.focus();
    button.click();
    button.click();
    fixture.detectChanges();
    expect(button.disabled).toBe(true);
    expect(el.querySelector('.page-load-error')).toBe(banner);
    readAll();
    http.expectOne(r => r.url === '/api/accounting/accounts').flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    expect(el.querySelectorAll('.page-load-error')).toHaveLength(1);
    expect(el.querySelector('.page-load-error')).toBe(banner);
    expect(button.disabled).toBe(false);

    button.focus();
    button.click();
    fixture.detectChanges();
    readAll();
    http.expectOne(r => r.url === '/api/accounting/accounts').flush([]);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(el.querySelector('.page-load-error')).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
    expect(el.contains(document.activeElement)).toBe(true);
  });

  describe('待完成交易', () => {
    const RENT = makeInstance({
      id: 31, definition_id: 7, definition_name: '房租', seq: 4, times: 12, posting_mode: 'confirm',
      due_date: '2026-09-30', overdue_days: 3, amounts: ['18000'],
      lines: [{ kind: 'expense', account_id: 1, account_name: '薪轉', to_account_id: null, to_account_name: null,
        category: '居家/房租', counterparty: null, amount: '-18000.0000', currency: 'TWD' }],
      totals: [{ currency: 'TWD', amount: '-18000.0000' }],
    });

    function item(el: HTMLElement, id: number): HTMLElement {
      return el.querySelector(`.queue-item[data-instance-id="${id}"]`) as HTMLElement;
    }

    function button(scope: HTMLElement, label: string): HTMLButtonElement {
      return Array.from(scope.querySelectorAll<HTMLButtonElement>('button')).find(node => text(node) === label)!;
    }

    function sections(el: HTMLElement): string[] {
      return Array.from(el.querySelectorAll('h3.section')).map(text);
    }

    it('has the five tabs and opens 待完成交易 from ?tab=pending', async () => {
      await TestBed.inject(Router).navigateByUrl('/?tab=pending');
      const { el } = render([], [], [], [RENT]);
      expect(Array.from(el.querySelectorAll('.tabs [role="radio"]')).map(text)).toEqual(['全部', '待處理', '信用卡帳單', '借還款追蹤', '待完成交易']);
      expect(text(el.querySelector('.tabs [aria-checked="true"]'))).toBe('待完成交易');
    });

    it('shows an overdue 提醒入帳 period under 已到期 in the warning tone', () => {
      // Spec "Overdue confirm item".
      const { fixture, el } = render([], [], [], [RENT]);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      expect(sections(el)).toEqual(['已到期']);
      const row = item(el, 31);
      expect(text(row.querySelector('.name'))).toBe('房租 #4/12');
      expect(text(row.querySelector('.due'))).toBe('已逾期 3 天');
      expect(row.querySelector('.due')!.classList).toContain('overdue');
      expect(text(row.querySelector('.total'))).toBe('−$18,000');
      expect(button(row, '入帳')).toBeTruthy();
      expect(button(row, '略過')).toBeTruthy();
    });

    it('asks once before skipping and keeps the remaining', () => {
      // Spec "Skip prompt keeps the remaining".
      const { fixture, el } = render([], [], [], [RENT]);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      button(item(el, 31), '略過').click();
      fixture.detectChanges();
      http.expectNone(r => r.url.endsWith('/skip'));
      expect(text(item(el, 31).querySelector('.skip-confirm'))).toBe('略過這一期？剩餘不變');
      (item(el, 31).querySelector('.skip-yes') as HTMLButtonElement).click();
      http.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/schedules/instances/31/skip').flush(makeInstance({ id: 31, status: 'skipped' }));
      fixture.detectChanges();
      flushLoad([], [], [], []);
    });

    it('shows the error of a failing period with 重試 instead of 入帳, and 重試 posts it again', () => {
      // Spec "待完成交易 tab": the last_error text with 重試 when set.
      const failing = makeInstance({
        id: 32, definition_id: 10, due_date: '2026-10-01', overdue_days: 2, last_error: 'lines[0].account_id: 帳戶已封存',
      });
      const { fixture, el } = render([], [], [], [failing]);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      const row = item(el, 32);
      expect(text(row.querySelector('.queue-error'))).toBe('lines[0].account_id: 帳戶已封存');
      expect(button(row, '入帳')).toBeUndefined();
      button(row, '重試').click();
      http.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/schedules/instances/32/post')
        .flush(makeInstance({ id: 32, status: 'posted' }));
      fixture.detectChanges();
      flushLoad([], [], [], []);
    });

    it('moves focus into the skip prompt, closes it on Esc from there and returns focus to 入帳', async () => {
      // The 略過 button is replaced by the prompt, so focus must move into it or Esc never reaches the component.
      const { fixture, el } = render([], [], [], [RENT]);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      button(item(el, 31), '略過').focus();
      button(item(el, 31), '略過').click();
      fixture.detectChanges();
      await fixture.whenStable();
      const prompt = item(el, 31).querySelector('.queue-actions')!;
      expect(item(el, 31).querySelector('.skip-confirm')).not.toBeNull();
      expect(document.activeElement).toBe(item(el, 31).querySelector('.skip-no'));
      expect(prompt.contains(document.activeElement)).toBe(true);

      const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
      document.activeElement!.dispatchEvent(escape);
      fixture.detectChanges();
      await fixture.whenStable();
      // Marked handled, so the layout's document-level Esc leaves the pane open.
      expect(escape.defaultPrevented).toBe(true);
      expect(item(el, 31)).not.toBeNull();
      expect(item(el, 31).querySelector('.skip-confirm')).toBeNull();
      expect(document.activeElement).toBe(button(item(el, 31), '入帳'));
    });

    it('keeps cards and counterparties when the queue load fails', () => {
      const fixture = TestBed.createComponent(AccountingRemindersComponent);
      fixture.detectChanges();
      http.expectOne(r => r.url === '/api/accounting/accounts').flush([SOON]);
      http.expectOne('/api/accounting/counterparties').flush([ALAN]);
      http
        .expectOne(r => r.url === '/api/accounting/entries' && !r.params.has('counterparty_id'))
        .flush({ items: ALAN_OPEN, total: ALAN_OPEN.length, limit: 500, offset: 0 });
      http
        .expectOne(r => r.url === '/api/accounting/schedules/instances' && r.params.get('queue') === 'true')
        .flush('boom', { status: 500, statusText: 'Server Error' });
      http.expectOne(r => r.url === '/api/accounting/schedules/definitions').flush([]);
      http.expectOne(r => r.url === INBOX_URL).flush(inboxOut());
      fixture.detectChanges();
      flushBill(9, '-12345.0000', ['5000.0000']);
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;
      expect(text(el.querySelector('.queue-load-error'))).toBe('待完成交易讀取失敗，請稍後再試。');
      expect(el.querySelectorAll('.card-row').length).toBe(1);
      expect(el.querySelectorAll('.debt-row').length).toBe(1);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      expect(text(el.querySelector('.queue-load-error'))).toBe('待完成交易讀取失敗，請稍後再試。');
      expect(el.querySelector('.empty')).toBeNull();
    });

    it('posts from the queue and the item leaves the list', () => {
      // Spec "Post from the queue".
      const { fixture, el } = render([], [], [], [RENT]);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      button(item(el, 31), '入帳').click();
      http.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/schedules/instances/31/post').flush(makeInstance({ id: 31, status: 'posted' }));
      fixture.detectChanges();
      flushLoad([], [], [], []);
      fixture.detectChanges();
      expect(item(el, 31)).toBeNull();
    });

    it('keeps a second item busy while the first action finishes', () => {
      const other = makeInstance({ id: 33, definition_id: 11, due_date: '2026-10-02', overdue_days: 1 });
      const { fixture, el } = render([], [], [], [RENT, other]);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      button(item(el, 31), '入帳').click();
      button(item(el, 33), '入帳').click();
      fixture.detectChanges();
      expect(button(item(el, 31), '入帳').disabled).toBe(true);
      expect(button(item(el, 33), '入帳').disabled).toBe(true);
      http.expectOne(r => r.url === '/api/accounting/schedules/instances/31/post').flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(button(item(el, 31), '入帳').disabled).toBe(false);
      expect(button(item(el, 33), '入帳').disabled).toBe(true);
      http.expectOne(r => r.url === '/api/accounting/schedules/instances/33/post').flush(makeInstance({ id: 33, status: 'posted' }));
      fixture.detectChanges();
      flushLoad([], [], [], [RENT]);
      fixture.detectChanges();
      // A reload clears the previous action's error line.
      expect(el.querySelector('.action-error')).toBeNull();
    });

    it('offers 補入帳至今天 for a backlog', () => {
      // Spec "Catch-up offered for a backlog".
      const first = makeInstance({ id: 41, definition_id: 8, due_date: '2026-09-22', overdue_days: 11 });
      const second = makeInstance({ id: 42, definition_id: 8, due_date: '2026-10-01', overdue_days: 2 });
      const { fixture, el } = render([], [], [], [first, second]);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      expect(button(item(el, 41), '補入帳至今天')).toBeTruthy();
      expect(button(item(el, 42), '補入帳至今天')).toBeUndefined();
      button(item(el, 41), '補入帳至今天').click();
      http.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/schedules/definitions/8/catch-up')
        .flush({ posted: [41, 42], failed: null, definition: {} });
      fixture.detectChanges();
      flushLoad([], [], [], []);
    });

    it('lists a partial period under 已到期 with 重新入帳 and 保留部分', () => {
      const partial = makeInstance({ id: 51, status: 'posted', is_partial: true, due_date: '2026-11-09', amounts: ['8333', '620'] });
      const { fixture, el } = render([], [], [], [partial]);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      const row = item(el, 51);
      expect(sections(el)).toEqual(['已到期']);
      expect(text(row.querySelector('.badge.partial'))).toBe('部分入帳');
      expect(button(row, '入帳')).toBeUndefined();
      button(row, '重新入帳').click();
      const repost = http.expectOne(r => r.url === '/api/accounting/schedules/instances/51/repost');
      expect(repost.request.body).toEqual({ amounts: ['8333', '620'] });
      repost.flush(makeInstance({ id: 51, status: 'posted' }));
      fixture.detectChanges();
      flushLoad([], [], [], [partial]);
      fixture.detectChanges();
      button(item(el, 51), '保留部分').click();
      http.expectOne(r => r.url === '/api/accounting/schedules/instances/51/accept-partial').flush(makeInstance({ id: 51, status: 'posted' }));
      fixture.detectChanges();
      flushLoad([], [], [], []);
    });

    it('shows the toast and keeps the item while an import runs', () => {
      // Spec "Posting during an import".
      const { fixture, el } = render([], [], [], [RENT]);
      tab(el, '待完成交易').click();
      fixture.detectChanges();
      button(item(el, 31), '入帳').click();
      http.expectOne(r => r.url.endsWith('/instances/31/post')).flush(
        { detail: 'import_running' }, { status: 409, statusText: 'Conflict' },
      );
      fixture.detectChanges();
      expect(TestBed.inject(ToastService).current()).toMatchObject({ kind: 'error', text: '匯入進行中，請稍後再試' });
      expect(item(el, 31)).not.toBeNull();
      expect(el.querySelector('.action-error')).toBeNull();
    });

    it('全部 shows the due periods as a 待完成交易 section after the counterparties', () => {
      const later = makeInstance({ id: 61, definition_id: 9, due_date: '2026-10-20' });
      const { el } = render([], [ALAN], ALAN_OPEN, [RENT, later]);
      expect(sections(el)).toEqual(['借還款追蹤', '待完成交易']);
      expect(item(el, 31)).not.toBeNull();
      expect(item(el, 61)).toBeNull();
    });
  });

  describe('週期／分期', () => {
    const LOAN = makeDefinition({
      id: 12, kind: 'installment', name: '信貸 每月還款', times: 36, posted_count: 3, next_due_date: '2027-02-09',
      remaining: '275001.0000', repaid: '24999.0000', loan_entry_id: 7,
      template: {
        ...makeDefinition().template,
        lines: [{ ...makeDefinition().template.lines[0], kind: 'repayment', category_id: null, loan_entry_id: 7 }],
      },
    });

    function row(el: HTMLElement, id: number): HTMLElement {
      return el.querySelector(`.schedule-row[data-definition-id="${id}"]`) as HTMLElement;
    }

    it('words the loan row on 借還款追蹤 only', () => {
      // Spec "Loan row".
      const { fixture, el } = render([], [], [], [], [LOAN]);
      expect(row(el, 12)).toBeNull();
      tab(el, '借還款追蹤').click();
      fixture.detectChanges();
      const loan = row(el, 12);
      expect(text(loan.querySelector('.name'))).toBe('信貸 每月還款');
      expect(text(loan.querySelector('.next'))).toBe('下期 02/09');
      expect(text(loan.querySelector('.progress'))).toBe('已入帳 3 / 36');
      expect(text(loan.querySelector('.remaining'))).toBe('欠 $275,001');
      expect(text(loan.querySelector('.badge.mode'))).toBe('自動');
    });

    it('marks an ended loan that is still open under 已結束', () => {
      // Spec "Ended loan still open needs a check".
      const ended = makeDefinition({ id: 13, name: '舊貸款', status: 'ended', needs_check: true, next_due_date: null });
      const { fixture, el } = render([], [], [], [], [LOAN, ended]);
      tab(el, '借還款追蹤').click();
      fixture.detectChanges();
      expect(row(el, 13)?.closest('details.ended-schedules')).not.toBeNull();
      expect(text(row(el, 13).querySelector('.badge.check'))).toBe('需檢查');
    });

    it('retries a failing schedule with catch-up', () => {
      const failing = makeDefinition({ id: 14, failing: { instance_id: 5, due_date: '2026-10-01', last_error: 'lines[0].account_id: 帳戶已封存' } });
      const { fixture, el } = render([], [], [], [], [failing]);
      tab(el, '借還款追蹤').click();
      fixture.detectChanges();
      expect(text(el.querySelector('.schedule-failing .banner-title'))).toBe('這一期入帳失敗');
      expect(text(el.querySelector('.schedule-failing .banner-detail'))).toBe('lines[0].account_id: 帳戶已封存');
      (el.querySelector('.schedule-failing .banner-action') as HTMLButtonElement).click();
      http.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/schedules/definitions/14/catch-up')
        .flush({ posted: [5], failed: null, definition: failing });
      fixture.detectChanges();
      flushLoad([], [], [], [], []);
    });

    it('sends one catch-up for a double click on 重試', () => {
      const failing = makeDefinition({ id: 14, failing: { instance_id: 5, due_date: '2026-10-01', last_error: 'lines[0].account_id: 帳戶已封存' } });
      const { fixture, el } = render([], [], [], [], [failing]);
      tab(el, '借還款追蹤').click();
      fixture.detectChanges();
      const retry = el.querySelector('.schedule-failing .banner-action') as HTMLButtonElement;
      retry.click();
      fixture.detectChanges();
      expect(retry.disabled).toBe(true);
      retry.click();
      const reqs = http.match(r => r.method === 'POST' && r.url === '/api/accounting/schedules/definitions/14/catch-up');
      expect(reqs.length).toBe(1);
      reqs[0].flush({ posted: [5], failed: null, definition: failing });
      fixture.detectChanges();
      flushLoad([], [], [], [], []);
    });

    it('a 重試 that fails with import_running after the page is gone still shows its 失敗 toast', () => {
      const failing = makeDefinition({ id: 14, failing: { instance_id: 5, due_date: '2026-10-01', last_error: 'lines[0].account_id: 帳戶已封存' } });
      const { fixture, el } = render([], [], [], [], [failing]);
      tab(el, '借還款追蹤').click();
      fixture.detectChanges();
      (el.querySelector('.schedule-failing .banner-action') as HTMLButtonElement).click();
      const req = http.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/schedules/definitions/14/catch-up');
      fixture.destroy();
      req.flush({ detail: 'import_running' }, { status: 409, statusText: 'Conflict' });
      expect(TestBed.inject(ToastService).current()).toMatchObject({ kind: 'error', text: '匯入進行中，請稍後再試', action: null });
    });

    it('opens the manage sheet from a row and shows 已暫停 after a pause', () => {
      // Spec "Pause from the sheet".
      const { fixture, el } = render([], [], [], [], [LOAN]);
      tab(el, '借還款追蹤').click();
      fixture.detectChanges();
      row(el, 12).click();
      fixture.detectChanges();
      http.expectOne('/api/accounting/schedules/definitions/12').flush({ ...LOAN, instances: [] });
      fixture.detectChanges();
      (el.querySelector('app-schedule-sheet .sheet-pause') as HTMLButtonElement).click();
      http.expectOne('/api/accounting/schedules/definitions/12/pause').flush({ ...LOAN, status: 'paused' });
      fixture.detectChanges();
      http.expectOne('/api/accounting/schedules/definitions/12').flush({ ...LOAN, status: 'paused', instances: [] });
      flushLoad([], [], [], [], [{ ...LOAN, status: 'paused' }]);
      fixture.detectChanges();
      expect(text(row(el, 12).querySelector('.badge.paused'))).toBe('已暫停');
    });

    it('does not say 目前沒有待處理項目 on 借還款追蹤 while schedules are listed', () => {
      // No open counterparty, one live schedule: the 週期／分期 section is the page's content.
      const { fixture, el } = render([], [], [], [], [LOAN]);
      tab(el, '借還款追蹤').click();
      fixture.detectChanges();
      expect(row(el, 12)).not.toBeNull();
      expect(el.querySelector('.empty')).toBeNull();
    });

    it('opens the sheet from ?schedule= on 借還款追蹤', async () => {
      await TestBed.inject(Router).navigateByUrl('/?tab=debts&schedule=12');
      const { fixture, el } = render([], [], [], [], [LOAN]);
      http.expectOne('/api/accounting/schedules/definitions/12').flush({ ...LOAN, instances: [] });
      fixture.detectChanges();
      expect(text(el.querySelector('.tabs [aria-checked="true"]'))).toBe('借還款追蹤');
      expect(text(el.querySelector('app-schedule-sheet h3'))).toBe('信貸 每月還款');
    });
  });

  describe('待處理', () => {
    function sections(el: HTMLElement): string[] {
      return Array.from(el.querySelectorAll('h3.section')).map(text);
    }

    it('the 待處理 tab is second and deep-links with ?tab=todo', async () => {
      await TestBed.inject(Router).navigateByUrl('/?tab=todo');
      const { fixture, el } = render([], [], [], [], [], inboxOut([bankOnly(1), bankOnly(2), bankOnly(3), bankOnly(4)]));
      expect(Array.from(el.querySelectorAll('.tabs [role="radio"]')).map(text)).toEqual(['全部', '待處理', '信用卡帳單', '借還款追蹤', '待完成交易']);
      expect(text(el.querySelector('.tabs [aria-checked="true"]'))).toBe('待處理');
      // The full list: every card, no 還有 N 張 link, nothing from the other tabs.
      expect(el.querySelectorAll('app-inbox-panel .ask-cards .inbox-card').length).toBe(4);
      expect(el.querySelector('app-inbox-panel a.more')).toBeNull();
      expect(sections(el)).toEqual([]);
      expect(el.querySelector('.empty')).toBeNull();
      // 已處理 below the panel, collapsed; it reads the last 50 actions itself.
      const handled = el.querySelector<HTMLDetailsElement>('details.handled')!;
      expect(text(handled.querySelector('summary'))).toBe('已處理');
      expect(handled.open).toBe(false);
      expect(handled.querySelector('app-inbox-handled-list')).not.toBeNull();
      expect(el.querySelector('app-inbox-panel ~ details.handled')).toBe(handled);
      http.expectOne(r => r.url === '/api/accounting/reconciliation/actions' && r.params.get('limit') === '50').flush([]);

      // Nothing to decide: the page says so.
      TestBed.inject(AccountingService).markEntriesChanged();
      fixture.detectChanges();
      flushLoad([], [], [], [], [], inboxOut());
      fixture.detectChanges();
      expect(text(el.querySelector('.empty'))).toBe('目前沒有待處理項目');

      // Only folded cases: the folds are the tab's content, not 目前沒有待處理項目.
      const folded: InboxItem = { ...bankOnly(9), question: 'other', folded: true, actions: ['dismiss'] };
      TestBed.inject(AccountingService).markEntriesChanged();
      fixture.detectChanges();
      flushLoad([], [], [], [], [], {
        ...inboxOut([folded]),
        counts: { ask: 0, ask_items: 0, proposed: 0, balance_gap: 0, settlement: 0, dividend: 0, other: 1 },
      });
      fixture.detectChanges();
      expect(el.querySelector('app-inbox-panel details.fold')).not.toBeNull();
      expect(el.querySelector('.empty')).toBeNull();

      // Only dividend cases (#264): the 股利入帳 fold counts as content as well.
      const dividend: InboxItem = { ...bankOnly(10), kind: 'dividend', question: 'dividend', folded: true, actions: [] };
      TestBed.inject(AccountingService).markEntriesChanged();
      fixture.detectChanges();
      flushLoad([], [], [], [], [], {
        ...inboxOut([dividend]),
        counts: { ask: 0, ask_items: 0, proposed: 0, balance_gap: 0, settlement: 0, dividend: 1, other: 0 },
      });
      fixture.detectChanges();
      expect(text(el.querySelector('app-inbox-panel details.fold summary'))).toContain('股利入帳 1');
      expect(el.querySelector('.empty')).toBeNull();
    });

    it('e-invoice questions alone do not open 待處理 on 全部 (通知 owns them, 6.6)', () => {
      const { el } = render([], [], [], [], [], { ...inboxOut(), counts: { ...inboxOut().counts, einvoice_ask: 1 } });
      expect(sections(el)).toEqual([]);
    });

    it('on 待處理 e-invoice questions alone leave the tab empty', async () => {
      await TestBed.inject(Router).navigateByUrl('/?tab=todo');
      const { el } = render([], [], [], [], [], { ...inboxOut(), counts: { ...inboxOut().counts, einvoice_ask: 1 } });
      http.expectOne(r => r.url === '/api/accounting/reconciliation/actions').flush([]);
      expect(el.querySelector('.empty')).not.toBeNull();
    });

    it('on 待處理 unmatched e-invoice reminders alone leave the tab empty', async () => {
      await TestBed.inject(Router).navigateByUrl('/?tab=todo');
      const reminder = {
        id: 7, number: 'AB00000001', issue_date: '2026-09-03', seller_name: '範例超商', seller_tax_id: '00000001',
        total_amount: '120.0000', status_raw: '開立', state: 'unmatched', items: [], candidates: [], offer_mute: false,
      } as NonNullable<InboxOut['einvoices']>[number];
      const { el } = render([], [], [], [], [], {
        ...inboxOut(), counts: { ...inboxOut().counts, ask: 0, einvoice_ask: 0 }, einvoices: [reminder],
      });
      http.expectOne(r => r.url === '/api/accounting/reconciliation/actions').flush([]);
      expect(el.querySelector('app-einvoice-section')).toBeNull();
      expect(el.querySelector('.empty')).not.toBeNull();
    });

    it('on 全部 unmatched e-invoice reminders alone do not open 待處理 (they never ring the bell)', () => {
      const reminder = {
        id: 7, number: 'AB00000001', issue_date: '2026-09-03', seller_name: '範例超商', seller_tax_id: '00000001',
        total_amount: '120.0000', status_raw: '開立', state: 'unmatched', items: [], candidates: [], offer_mute: false,
      } as NonNullable<InboxOut['einvoices']>[number];
      const { el } = render([], [], [], [], [], {
        ...inboxOut(), counts: { ...inboxOut().counts, ask: 0, einvoice_ask: 0 }, einvoices: [reminder],
      });
      expect(sections(el)).toEqual([]);
    });

    it('on 待處理 an inbox whose only cards are proposed is not empty', async () => {
      await TestBed.inject(Router).navigateByUrl('/?tab=todo');
      const { el } = render([], [], [], [], [], { ...inboxOut(), counts: { ...inboxOut().counts, proposed: 1 } });
      http.expectOne(r => r.url === '/api/accounting/reconciliation/actions').flush([]);
      expect(el.querySelector('.empty')).toBeNull();
    });

    it('load() requests the inbox and renders the panel on 全部', () => {
      const { fixture, el } = render([], [ALAN], ALAN_OPEN, [], [], inboxOut([bankOnly(1), bankOnly(2), bankOnly(3), bankOnly(4)]));
      expect(sections(el)).toEqual(['待處理', '借還款追蹤']);
      const panel = el.querySelector('app-inbox-panel')!;
      expect(panel.querySelectorAll('.ask-cards .inbox-card').length).toBe(3);
      expect(text(panel.querySelector('a.more'))).toBe('還有 1 張 →');
      // 已處理 is on the 待處理 tab only.
      expect(el.querySelector('details.handled')).toBeNull();

      // An answer reloads the page (and with it the inbox) through entriesChanged.
      const first = panel.querySelector<HTMLElement>('.ask-cards .inbox-card')!;
      Array.from(first.querySelectorAll<HTMLButtonElement>('button')).find(node => text(node) === '忽略')!.click();
      http
        .expectOne(r => r.method === 'POST' && r.url === `${INBOX_URL}/apply`)
        .flush({ results: [{ case_id: 1, status: 'applied', action_id: 9, code: null }], rule_id: null, rule_error: null });
      fixture.detectChanges();
      flushLoad([], [ALAN], ALAN_OPEN, [], [], inboxOut([bankOnly(2), bankOnly(3), bankOnly(4)]));
      fixture.detectChanges();
      expect(panel.querySelectorAll('.ask-cards .inbox-card').length).toBe(3);
      expect(panel.querySelector('a.more')).toBeNull();
    });

    it('還有 N 張 → opens 待處理 even when the URL already says ?tab=todo', async () => {
      await TestBed.inject(Router).navigateByUrl('/?tab=todo');
      const { fixture, el } = render([], [], [], [], [], inboxOut([bankOnly(1), bankOnly(2), bankOnly(3), bankOnly(4)]));
      http.expectOne(r => r.url === '/api/accounting/reconciliation/actions').flush([]);
      Array.from(el.querySelectorAll<HTMLButtonElement>('.tabs [role="radio"]')).find(node => text(node) === '全部')!.click();
      fixture.detectChanges();
      expect(text(el.querySelector('.tabs [aria-checked="true"]'))).toBe('全部');
      // The link keeps its href (middle-click / new tab); the router would see the same URL and do nothing.
      const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
      const link = el.querySelector<HTMLAnchorElement>('app-inbox-panel a.more')!;
      expect(link.getAttribute('href')).toBe('/accounting/reminders?tab=todo');
      link.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 }));
      fixture.detectChanges();
      expect(text(el.querySelector('.tabs [aria-checked="true"]'))).toBe('待處理');
      expect(el.querySelectorAll('app-inbox-panel .ask-cards .inbox-card').length).toBe(4);
      http.expectOne(r => r.url === '/api/accounting/reconciliation/actions').flush([]);
      navigate.mockRestore();
    });
  });

  describe('closes that wait for the owner (#401)', () => {
    function review(fields: Partial<DebtReviewItem> = {}): DebtReviewItem {
      return {
        event_id: 7, entry_id: 74, deleted: false, kind: 'receivable', name: '晚餐代墊', counterparty: 'Alan',
        entry_date: '2026-09-10', amount: '-420.0000', currency: 'TWD', open_amount: '220.0000', actor: 'hermes',
        event_date: '2026-10-02', ...fields,
      };
    }

    function renderWith(items: DebtReviewItem[], total = items.length) {
      const view = render([], [ALAN], ALAN_OPEN);
      const request = http.expectOne(r => r.url === REVIEWS_URL);
      expect(request.request.params.get('limit')).toBe('50');
      request.flush({ items, total });
      view.fixture.detectChanges();
      return view;
    }

    /** Each row as [name, remainder, date and actor, button]. */
    function rows(el: HTMLElement): string[][] {
      return Array.from(el.querySelectorAll('.debt-reviews .review-row')).map(row =>
        ['.name', '.amt', '.sub', '.review-done'].map(part => text(row.querySelector(part))),
      );
    }

    it('shows nothing when no close waits', () => {
      const { el } = renderWith([]);
      expect(el.querySelector('.debt-reviews')).toBeNull();
    });

    it('lists a waiting close with who, when and how much, on 全部 and 借還款追蹤 only', () => {
      const { fixture, el } = renderWith([review()]);

      expect(text(el.querySelector('.debt-reviews .section'))).toBe('待確認的結清');
      expect(rows(el)).toEqual([['Alan · 晚餐代墊', '當時剩餘 $220', '2026/10/02 · Hermes', '已確認']]);
      for (const [label, shown] of [['借還款追蹤', 1], ['待處理', 0], ['信用卡帳單', 0], ['待完成交易', 0], ['全部', 1]] as const) {
        tab(el, label).click();
        fixture.detectChanges();
        expect(el.querySelectorAll('.debt-reviews .review-row').length, label).toBe(shown);
      }
      for (const request of http.match(r => r.url === '/api/accounting/reconciliation/actions')) {
        request.flush([]);
      }
    });

    it('opens the entry of a live row and offers no link for a deleted debt', () => {
      const { fixture, el } = renderWith([review(), review({ event_id: 8, entry_id: 75, deleted: true, name: '車票', counterparty: null })]);
      const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
      const [live, gone] = Array.from(el.querySelectorAll('.debt-reviews .review-row'));

      live.querySelector<HTMLButtonElement>('.review-open')!.click();
      fixture.detectChanges();

      expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 74], { state: { closeTo: 'reminders' } });
      expect(gone.querySelector('.review-open')).toBeNull();
      expect(gone.classList).toContain('deleted');
      expect(rows(el)[1]).toEqual(['車票 已刪除', '當時剩餘 $220', '2026/10/02 · Hermes', '已確認']);
      expect(text(gone.querySelector('.badge'))).toBe('已刪除');
    });

    it('posts 已確認 and reads the list again', () => {
      const { fixture, el } = renderWith([review(), review({ event_id: 8, entry_id: 75, name: '車票' })]);

      el.querySelector<HTMLButtonElement>('.debt-reviews .review-done')!.click();
      const post = http.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/debt-events/7/review');
      expect(post.request.body).toEqual({});
      post.flush(null, { status: 204, statusText: 'No Content' });
      http.expectOne(r => r.url === REVIEWS_URL).flush({ items: [review({ event_id: 8, entry_id: 75, name: '車票' })], total: 1 });
      fixture.detectChanges();

      expect(rows(el)).toEqual([['Alan · 車票', '當時剩餘 $220', '2026/10/02 · Hermes', '已確認']]);
      expect(el.querySelector('.debt-reviews .load-error')).toBeNull();
    });

    it('keeps the row and says so when 已確認 is refused', () => {
      const { fixture, el } = renderWith([review()]);

      el.querySelector<HTMLButtonElement>('.debt-reviews .review-done')!.click();
      http
        .expectOne(r => r.url === '/api/accounting/debt-events/7/review')
        .flush({ detail: 'scope' }, { status: 403, statusText: 'Forbidden' });
      fixture.detectChanges();

      expect(rows(el).length).toBe(1);
      expect(text(el.querySelector('.debt-reviews .load-error'))).toBe('確認失敗，請稍後再試。');
      expect(el.querySelector<HTMLButtonElement>('.debt-reviews .review-done')!.disabled).toBe(false);

      // A reload of the page reads the list again: the old failure line goes with it.
      TestBed.inject(AccountingService).deleteEntry(1).subscribe();
      http.expectOne(r => r.method === 'DELETE').flush(null);
      fixture.detectChanges();
      flushLoad([], [ALAN], ALAN_OPEN);
      http.expectOne(r => r.url === REVIEWS_URL).flush({ items: [review()], total: 1 });
      fixture.detectChanges();
      expect(rows(el).length).toBe(1);
      expect(el.querySelector('.debt-reviews .load-error')).toBeNull();
    });

    it('names each 已確認 button after its row and locks them while one is in flight', () => {
      const { fixture, el } = renderWith([review(), review({ event_id: 8, entry_id: 75, name: '車票' })]);
      const buttons = () => Array.from(el.querySelectorAll<HTMLButtonElement>('.debt-reviews .review-done'));

      expect(buttons().map(button => button.getAttribute('aria-label'))).toEqual(['已確認 Alan · 晚餐代墊', '已確認 Alan · 車票']);
      buttons()[0].click();
      fixture.detectChanges();
      expect(buttons().map(button => button.disabled)).toEqual([true, true]);
      buttons()[1].click();
      http.expectOne(r => r.url === '/api/accounting/debt-events/7/review').flush(null, { status: 204, statusText: 'No Content' });
      http.expectNone(r => r.url === '/api/accounting/debt-events/8/review');
      http.expectOne(r => r.url === REVIEWS_URL).flush({ items: [], total: 0 });
    });

    it('shows the remainder as it is now when it changed after the close (#403)', () => {
      const { el } = renderWith([
        review({ current_open_amount: '420.0000' }),
        review({ event_id: 8, entry_id: 75, name: '車票', current_open_amount: '220.0000' }),
        review({ event_id: 9, entry_id: 76, name: '門票', current_open_amount: '0.0000' }),
        review({ event_id: 10, entry_id: 77, name: '舊資料' }),
        review({ event_id: 11, entry_id: 78, name: '已刪', deleted: true, current_open_amount: null }),
      ]);

      const now = Array.from(el.querySelectorAll('.debt-reviews .review-row')).map(row => text(row.querySelector('.review-now')));
      expect(now).toEqual(['目前剩餘 $420', '', '目前剩餘 $0', '', '']);
      expect(rows(el)[0].slice(0, 2)).toEqual(['Alan · 晚餐代墊', '當時剩餘 $220']);
    });

    it('shows no remainder now when it differs only in trailing zeros', () => {
      const { el } = renderWith([review({ open_amount: '220.0000', current_open_amount: '220' })]);
      expect(el.querySelector('.debt-reviews .review-now')).toBeNull();
    });

    it('lists the closes in the order the API answered', () => {
      const { el } = renderWith([
        review({ event_id: 9, entry_id: 76, name: '門票', event_date: '2026-10-01' }),
        review({ event_id: 7, entry_id: 74, name: '晚餐代墊', event_date: '2026-10-03' }),
        review({ event_id: 8, entry_id: 75, name: '車票', event_date: '2026-09-28' }),
      ]);
      expect(rows(el).map(row => row[0])).toEqual(['Alan · 門票', 'Alan · 晚餐代墊', 'Alan · 車票']);
    });

    it('drops a superseded read of the list', () => {
      const { fixture, el } = render([], [ALAN], ALAN_OPEN);
      TestBed.inject(AccountingService).deleteEntry(1).subscribe();
      http.expectOne(r => r.method === 'DELETE').flush(null);
      fixture.detectChanges();
      flushLoad([], [ALAN], ALAN_OPEN);
      const [older, newer] = http.match(r => r.url === REVIEWS_URL);

      newer.flush({ items: [review({ event_id: 8, entry_id: 75, name: '車票' })], total: 1 });
      older.flush({ items: [review(), review({ event_id: 9, entry_id: 76, name: '門票' })], total: 2 });
      fixture.detectChanges();

      expect(rows(el).map(row => row[0])).toEqual(['Alan · 車票']);
    });

    describe('focus after 已確認', () => {
      const buttons = (el: HTMLElement) => Array.from(el.querySelectorAll<HTMLButtonElement>('.debt-reviews .review-done'));

      async function confirm(fixture: ComponentFixture<AccountingRemindersComponent>, index: number, eventId: number, after: DebtReviewItem[]) {
        const el = fixture.nativeElement as HTMLElement;
        buttons(el)[index].focus();
        buttons(el)[index].click();
        fixture.detectChanges();
        http.expectOne(r => r.url === `/api/accounting/debt-events/${eventId}/review`).flush(null, { status: 204, statusText: 'No Content' });
        http.expectOne(r => r.url === REVIEWS_URL).flush({ items: after, total: after.length });
        fixture.detectChanges();
        await fixture.whenStable();
      }

      it('moves to the 已確認 of the row now at the confirmed row\'s place', async () => {
        const second = review({ event_id: 8, entry_id: 75, name: '車票' });
        const third = review({ event_id: 9, entry_id: 76, name: '門票' });
        const { fixture, el } = renderWith([review(), second, third]);

        await confirm(fixture, 1, 8, [review(), third]);

        expect(document.activeElement).toBe(buttons(el)[1]);
        expect(document.activeElement?.getAttribute('aria-label')).toBe('已確認 Alan · 門票');
      });

      it('moves to the last row\'s 已確認 when the confirmed row was the last', async () => {
        const { fixture, el } = renderWith([review(), review({ event_id: 8, entry_id: 75, name: '車票' })]);

        await confirm(fixture, 1, 8, [review()]);

        expect(document.activeElement).toBe(buttons(el)[0]);
      });

      it('moves to the checked tab when no close is left', async () => {
        const { fixture, el } = renderWith([review()]);

        await confirm(fixture, 0, 7, []);

        expect(el.querySelector('.debt-reviews')).toBeNull();
        expect(document.activeElement).toBe(el.querySelector('.tabs [aria-checked="true"]'));
      });

      it('stays on 已確認 when it is refused', async () => {
        const { fixture, el } = renderWith([review(), review({ event_id: 8, entry_id: 75, name: '車票' })]);
        buttons(el)[1].focus();
        buttons(el)[1].click();
        fixture.detectChanges();
        http.expectOne(r => r.url === '/api/accounting/debt-events/8/review').flush({ detail: 'scope' }, { status: 403, statusText: 'Forbidden' });
        fixture.detectChanges();
        await fixture.whenStable();

        expect(document.activeElement).toBe(buttons(el)[1]);
      });

      it('stays where the user moved it while the list was read again', async () => {
        const { fixture, el } = renderWith([review(), review({ event_id: 8, entry_id: 75, name: '車票' })]);
        const other = tab(el, '待處理');
        buttons(el)[1].focus();
        buttons(el)[1].click();
        fixture.detectChanges();
        http.expectOne(r => r.url === '/api/accounting/debt-events/8/review').flush(null, { status: 204, statusText: 'No Content' });
        other.focus();
        http.expectOne(r => r.url === REVIEWS_URL).flush({ items: [review()], total: 1 });
        fixture.detectChanges();
        await fixture.whenStable();

        expect(document.activeElement).toBe(other);
      });

      it('stays on the document through a reload that does not follow a 已確認', async () => {
        const { fixture, el } = renderWith([review(), review({ event_id: 8, entry_id: 75, name: '車票' })]);
        (document.activeElement as HTMLElement | null)?.blur();
        expect(document.activeElement).toBe(document.body);

        TestBed.inject(AccountingService).deleteEntry(1).subscribe();
        http.expectOne(r => r.method === 'DELETE').flush(null);
        fixture.detectChanges();
        flushLoad([], [ALAN], ALAN_OPEN);
        http.expectOne(r => r.url === REVIEWS_URL).flush({ items: [review()], total: 1 });
        fixture.detectChanges();
        await fixture.whenStable();

        expect(el.querySelectorAll('.debt-reviews .review-done').length).toBe(1);
        expect(document.activeElement).toBe(document.body);
      });

      it('is left alone by a reload that does not follow a 已確認', async () => {
        const { fixture, el } = renderWith([review(), review({ event_id: 8, entry_id: 75, name: '車票' })]);
        const other = tab(el, '待處理');
        other.focus();

        TestBed.inject(AccountingService).deleteEntry(1).subscribe();
        http.expectOne(r => r.method === 'DELETE').flush(null);
        fixture.detectChanges();
        flushLoad([], [ALAN], ALAN_OPEN);
        http.expectOne(r => r.url === REVIEWS_URL).flush({ items: [review()], total: 1 });
        fixture.detectChanges();
        await fixture.whenStable();

        expect(document.activeElement).toBe(other);
      });
    });

    it('shows the remainder now when it differs past what a Number can tell apart', () => {
      const { el } = renderWith([review({ open_amount: '9007199254740992.0000', current_open_amount: '9007199254740993.0000' })]);
      expect(el.querySelectorAll('.debt-reviews .review-now').length).toBe(1);
      expect(text(el.querySelector('.debt-reviews .review-now'))).toMatch(/^目前剩餘 \$9,007,199,254,740,99\d$/);
    });

    it('says when only the newest 50 are shown', () => {
      const { el } = renderWith([review()], 51);
      expect(text(el.querySelector('.debt-reviews .muted'))).toBe('僅顯示最近 50 筆');
    });

    it('says the read failed and leaves the rest of the page alone', () => {
      const { fixture, el } = render([], [ALAN], ALAN_OPEN);
      http.expectOne(r => r.url === REVIEWS_URL).flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();

      expect(text(el.querySelector('.debt-reviews .load-error'))).toBe('結清記錄讀取失敗，請稍後再試。');
      expect(el.querySelectorAll('.debt-row').length).toBe(1);
    });

    it('is not "nothing pending" when a close waits and no debt is open', () => {
      const fixture = TestBed.createComponent(AccountingRemindersComponent);
      fixture.detectChanges();
      flushLoad([], [], []);
      http.expectOne(r => r.url === REVIEWS_URL).flush({ items: [review({ deleted: true })], total: 1 });
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('.empty')).toBeNull();
      expect(rows(el).length).toBe(1);
    });
  });

  it('shows the notification bell in the header on phone only', () => {
    const layoutMode = TestBed.inject(LayoutModeService);
    layoutMode.set('phone');
    const fixture = TestBed.createComponent(AccountingRemindersComponent);
    fixture.detectChanges();
    flushLoad([], [], []);
    http.expectOne(r => r.url === REVIEWS_URL).flush({ items: [], total: 0 });
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('header a.header-bell')).not.toBeNull();
    layoutMode.set('panes');
    fixture.detectChanges();
    expect(el.querySelector('header a.header-bell')).toBeNull();
  });
});
