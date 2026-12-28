import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Location } from '@angular/common';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { provideLocationMocks } from '@angular/common/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { ActivatedRoute, ParamMap, Router, RouterLink, convertToParamMap, provideRouter } from '@angular/router';
import { By } from '@angular/platform-browser';
import { BehaviorSubject, Subject, startWith } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { EntryDetail, LedgerAccount, LedgerEntry } from '../../../models/accounting.model';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { CalendarCommands, CalendarPaneService } from '../calendar-month/calendar-pane.service';
import { AccountingOverviewService } from '../month-overview/overview.service';
import { EntryDetailComponent, settledValue } from './entry-detail';

function entry(fields: Record<string, unknown>): LedgerEntry {
  return {
    id: 1, kind: 'expense', amount: '-100.0000', currency: 'TWD', original_amount: null, original_currency: null,
    fx_rate: null, fx_source: null, entry_date: '2026-10-01', entry_time: null, posted_date: '2026-10-01',
    account_id: 3, account_name: '玉山 UNI', category: null, category_id: null, category_icon: null, category_color: null,
    project: null, name: null, merchant: null, counterparty: null, counterparty_id: null, description: null, tags: [],
    parent_entry_id: null, transfer_group_id: null, group: null, rule_names: [], invoice_number: null,
    needs_review: false, source: 'manual', moze_id: null, locked: false, running_balance: '0',
    ...fields,
  } as unknown as LedgerEntry;
}

function detail(fields: Record<string, unknown>): EntryDetail {
  return {
    ...entry({}),
    children: [], group_members: [], transfer_counterpart: null, settles: null, settled_by: [], refunds: null,
    refunded_by: [], rules: [], rewards: [], accruals: [], open_amount: null, is_settled: null, refunded_amount: '0',
    ...fields,
  } as unknown as EntryDetail;
}

const ACCOUNTS = [
  { id: 3, name: '玉山 UNI', currency: 'TWD', is_archived: false, is_credit: true },
  { id: 7, name: '錢包', currency: 'TWD', is_archived: false },
  { id: 9, name: '日幣現金', currency: 'JPY', is_archived: false },
] as unknown as LedgerAccount[];

const RECEIVABLE = detail({
  id: 42, kind: 'receivable', amount: '-420.0000', name: '代付 晚餐', counterparty: 'Alan', counterparty_id: 5,
  category: '應收款項/代付', category_icon: '🤝', category_color: '#84dccf', open_amount: '220.0000', is_settled: false,
  settled_by: [entry({ id: 50, kind: 'receivable', amount: '200.0000', name: '收款', account_name: '錢包' })],
});

describe('EntryDetailComponent', () => {
  let http: HttpTestingController;
  let params: BehaviorSubject<ParamMap>;
  let query: ParamMap;
  /** A later query of the same route (the grid picking another day while the detail stays open). */
  let queryChanges: Subject<ParamMap>;

  beforeEach(async () => {
    params = new BehaviorSubject(convertToParamMap({ id: '42' }));
    query = convertToParamMap({});
    queryChanges = new Subject();
    await TestBed.configureTestingModule({
      imports: [EntryDetailComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        provideLocationMocks(),
        {
          provide: ActivatedRoute,
          useValue: {
            paramMap: params,
            get queryParamMap() { return queryChanges.pipe(startWith(query)); },
            snapshot: { get queryParamMap() { return query; } },
          },
        },
      ],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  function render(body: EntryDetail, accounts: LedgerAccount[] = ACCOUNTS): ComponentFixture<EntryDetailComponent> {
    const fixture = TestBed.createComponent(EntryDetailComponent);
    fixture.detectChanges();
    http.expectOne('/api/accounting/entries/42').flush(body);
    http.expectOne(r => r.url === '/api/accounting/accounts' && r.params.get('include_archived') === 'true').flush(accounts);
    fixture.detectChanges();
    return fixture;
  }

  function el(fixture: ComponentFixture<EntryDetailComponent>): HTMLElement {
    return fixture.nativeElement as HTMLElement;
  }

  it('uses line icons on the actions', () => {
    const icons: Record<string, string> = { edit: 'pencil', copy: 'copy', refund: 'undo', settle: 'check-circle', delete: 'trash' };
    // A receivable offers 結算 but no 退款; a plain expense offers 退款: check each action on the entry that shows it.
    const cases: [typeof RECEIVABLE, string[]][] = [
      [RECEIVABLE, ['edit', 'copy', 'settle', 'delete']],
      [detail({ id: 42, amount: '-500.0000', name: '外套' }), ['edit', 'copy', 'refund', 'delete']],
    ];
    for (const [d, actions] of cases) {
      const fixture = render(d);
      const root = el(fixture);
      for (const action of actions) {
        const i = root.querySelector(`.action-${action} i.pi-${icons[action]}`);
        expect(i, action).not.toBeNull();
        expect(i!.getAttribute('aria-hidden')).toBe('true');
      }
      const t = root.querySelector('nav.actions')!.textContent ?? '';
      expect(/[\u{1F300}-\u{1FAFF}]/u.test(t)).toBe(false);
      expect(/[✎⧉↺]/.test(t)).toBe(false);
    }
  });

  const accrual = (fields: Record<string, unknown>) => ({
    id: 1, rule_id: 101, rule_name: '測試規則', estimate: '10.0000', amount: '10.0000', state: 'estimated', post_on: null,
    ledger_entry_id: null, ledger_amount: null, reward_account_id: 3, reward_account_name: '玉山 UNI', ...fields,
  });
  const text = (node: Element | null | undefined) => node?.textContent?.replace(/\s+/g, ' ').trim();
  const pointsAccount = (extra: Record<string, unknown> = {}) =>
    [...ACCOUNTS, { id: 11, name: '亞洲萬里通', currency: 'TWD', is_archived: false, is_credit: false, ...extra } as unknown as LedgerAccount];
  const pointsDetail = () => detail({
    id: 42, amount: '-500.0000', name: '外套',
    rewards: [entry({ id: 60, kind: 'reward', amount: '120.0000', name: '點數回饋', account_id: 11, account_name: '亞洲萬里通' })],
    accruals: [accrual({
      estimate: '120.0000', amount: '120.0000', state: 'posted', post_on: '2026-11-24', ledger_entry_id: 60,
      ledger_amount: '120.0000', reward_account_id: 11, reward_account_name: '亞洲萬里通',
    })],
  });

  it('shows one 回饋 section with a tagged card per accrual', () => {
    const fixture = render(detail({
      id: 42, amount: '-500.0000', name: '外套',
      accruals: [
        accrual({ id: 1, rule_name: '全聯回饋', estimate: '13.0000', amount: '13.0000', post_on: '2026-12-15', reward_account_name: '玉山 Pi 卡' }),
        accrual({ id: 2, rule_name: '上限規則', estimate: '64.0000', amount: '20.0000' }),
      ],
    }));
    const root = el(fixture);
    const section = root.querySelector('app-entry-reward-section')!;
    expect(Array.from(section.querySelectorAll('.dsec')).map(h => text(h))).toEqual(['回饋']);
    const cards = Array.from(section.querySelectorAll('.reward-card'));
    expect(cards.length).toBe(2);
    for (const card of cards) {
      expect(text(card.querySelector('app-reward-state-tag'))).toBe('預估');
    }
    expect(text(cards[0])).toContain('+$13');
    expect(text(cards[0])).toContain('預計 12/15 入帳到 玉山 Pi 卡');
    expect(text(cards[1])).toContain('+$20');
    expect(text(cards[1].querySelector('.reward-was'))).toBe('$64');
    expect(text(cards[1])).toContain('算出 $64，本期上限只剩 $20');
    expect(root.textContent).not.toContain('紅利回饋');
    expect(root.textContent).not.toContain('預估回饋');
  });

  it('links posted cards to their reward rows without a second list', () => {
    const fixture = render(detail({
      id: 42, amount: '-500.0000', name: '外套',
      rewards: [
        entry({ id: 501, kind: 'reward', amount: '10.0000', name: '回饋甲' }),
        entry({ id: 502, kind: 'reward', amount: '20.0000', name: '回饋乙' }),
      ],
      accruals: [
        accrual({ id: 1, state: 'posted', ledger_entry_id: 501, ledger_amount: '10.0000' }),
        accrual({ id: 2, estimate: '20.0000', amount: '20.0000', state: 'posted', ledger_entry_id: 502, ledger_amount: '20.0000' }),
      ],
    }));
    const root = el(fixture);
    expect(root.querySelectorAll('.reward-card').length).toBe(2);
    const links = Array.from(root.querySelectorAll<HTMLAnchorElement>('.reward-link'));
    expect(links.length).toBe(2);
    expect(links[0].getAttribute('href')).toMatch(/\/accounting\/entries\/501$/);
    expect(links[1].getAttribute('href')).toMatch(/\/accounting\/entries\/502$/);
    expect(root.textContent).not.toContain('紅利回饋');
  });

  it('links a bank_confirmed card to its reward row', () => {
    const fixture = render(detail({
      id: 42, amount: '-500.0000', name: '外套',
      rewards: [entry({ id: 501, kind: 'reward', amount: '10.0000', name: '回饋甲' })],
      accruals: [accrual({ id: 1, state: 'bank_confirmed', ledger_entry_id: 501, ledger_amount: '10.0000' })],
    }));
    const link = el(fixture).querySelector<HTMLAnchorElement>('.reward-card .reward-link')!;
    expect(link.getAttribute('href')).toMatch(/\/accounting\/entries\/501$/);
  });

  it('prints points with the reward account name, never $', () => {
    const fixture = render(pointsDetail(), pointsAccount());
    const card = text(el(fixture).querySelector('.reward-card'))!;
    expect(card).toContain('120 亞洲萬里通');
    expect(card).not.toContain('$120');
  });

  it('prints a cash-equivalent points reward as money', () => {
    const fixture = render(pointsDetail(), pointsAccount({ cash_equivalent: true }));
    const card = text(el(fixture).querySelector('.reward-card'))!;
    expect(card).toContain('+$120');
    expect(card).not.toContain('120 亞洲萬里通');
  });

  it('keeps points when the API sends no cash_equivalent', () => {
    const fixture = render(pointsDetail(), pointsAccount());
    expect(text(el(fixture).querySelector('.reward-amount'))).toBe('+120 亞洲萬里通');
  });

  it('prints points for an archived ordinary points account, never $', () => {
    const archived = pointsAccount({ name: '舊點數帳戶', is_archived: true, is_credit: false });
    const fixture = render(detail({
      id: 42, amount: '-500.0000', name: '外套',
      rewards: [entry({ id: 60, kind: 'reward', amount: '120.0000', name: '點數回饋', account_id: 11, account_name: '舊點數帳戶' })],
      accruals: [accrual({
        estimate: '120.0000', amount: '120.0000', state: 'posted', post_on: '2026-11-24', ledger_entry_id: 60,
        ledger_amount: '120.0000', reward_account_id: 11, reward_account_name: '舊點數帳戶',
      })],
    }), archived);
    const card = text(el(fixture).querySelector('.reward-card'))!;
    expect(card).toContain('+120 舊點數帳戶');
    expect(card).not.toContain('$120');
  });

  it('prints an archived cash-equivalent reward account as money', () => {
    const archivedCash = pointsAccount({ name: '舊現金點數', is_archived: true, is_credit: false, cash_equivalent: true });
    const fixture = render(detail({
      id: 42, amount: '-500.0000', name: '外套',
      rewards: [entry({ id: 60, kind: 'reward', amount: '120.0000', name: '點數回饋', account_id: 11, account_name: '舊現金點數' })],
      accruals: [accrual({
        estimate: '120.0000', amount: '120.0000', state: 'posted', post_on: '2026-11-24', ledger_entry_id: 60,
        ledger_amount: '120.0000', reward_account_id: 11, reward_account_name: '舊現金點數',
      })],
    }), archivedCash);
    const card = text(el(fixture).querySelector('.reward-card'))!;
    expect(card).toContain('+$120');
    expect(card).not.toContain('120 舊現金點數');
  });

  it('leaves archived accounts out of the refund and settle account pickers', () => {
    const withArchived = pointsAccount({ name: '舊點數帳戶', is_archived: true, is_credit: false });

    const refundFixture = render(detail({ id: 42, amount: '-500.0000', name: '外套' }), withArchived);
    refundFixture.componentInstance.openPanel('refund');
    refundFixture.detectChanges();
    const refundOptions = Array.from(el(refundFixture).querySelectorAll<HTMLOptionElement>('.form-account option')).map(o => o.textContent);
    expect(refundOptions).not.toContain('舊點數帳戶');

    const settleFixture = render(RECEIVABLE, withArchived);
    settleFixture.componentInstance.openPanel('settle');
    settleFixture.detectChanges();
    const settleOptions = Array.from(el(settleFixture).querySelectorAll<HTMLOptionElement>('.form-account option')).map(o => o.textContent);
    expect(settleOptions).not.toContain('舊點數帳戶');
  });

  it('shows an imported reward row as a posted card', () => {
    const fixture = render(detail({
      id: 42, amount: '-500.0000', name: '外套',
      rewards: [entry({ id: 60, kind: 'reward', amount: '35.0000', name: '匯入回饋', posted_date: '2020-01-05' })],
    }));
    const cards = el(fixture).querySelectorAll('.reward-card');
    expect(cards.length).toBe(1);
    expect(text(cards[0].querySelector('app-reward-state-tag'))).toBe('已入帳');
    expect(text(cards[0])).toContain('+$35');
    expect(text(cards[0])).toContain('01/05');
  });

  it('keeps the reprice card as the section\'s last item and reloads after 重算 (#306)', () => {
    const fixture = render(detail({
      id: 42, amount: '-2000.0000', name: '外套', needs_review: true, review_reason: 'reward_posted',
      accruals: [accrual({ state: 'posted', post_on: '2026-11-24', ledger_entry_id: 60, ledger_amount: '10.0000', reward_account_id: 11, reward_account_name: '測試點數' })],
    }), [...ACCOUNTS, { id: 11, name: '測試點數', currency: 'TWD', is_archived: false, is_credit: false } as unknown as LedgerAccount]);
    http.expectOne('/api/accounting/entries/42/reward-reprice').flush({
      entry_id: 42, flagged: true, applied: [],
      items: [{ accrual_id: 1, rule_id: 101, rule_name: '測試規則', reward_entry_id: 60, booked: '10.0000', new: '20.0000', status: 'reprice' }],
    });
    fixture.detectChanges();
    const section = el(fixture).querySelector('app-entry-reward-section')!;
    const last = section.lastElementChild!;
    expect(last.matches('app-entry-reward-reprice-card') || last.querySelector('app-entry-reward-reprice-card') !== null).toBe(true);
    const card = el(fixture).querySelector('app-entry-reward-reprice-card')!;
    expect(card.textContent?.replace(/\s+/g, ' ')).toContain('已入帳 10 測試點數 → 新算 20 測試點數');
    (card.querySelector('.reprice-apply') as HTMLButtonElement).click();
    http.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries/42/reward-reprice')
      .flush({ entry_id: 42, flagged: false, applied: [1], items: [] });
    http.expectOne('/api/accounting/entries/42').flush(detail({ id: 42, amount: '-2000.0000', name: '外套', review_reason: null }));
    fixture.detectChanges();
    expect(el(fixture).querySelector('.reprice-card')).toBeNull();
  });

  it('keeps the reprice card for a reward_posted entry without accruals or rows', () => {
    const fixture = render(detail({ id: 42, amount: '-2000.0000', name: '外套', needs_review: true, review_reason: 'reward_posted' }));
    http.expectOne('/api/accounting/entries/42/reward-reprice').flush({
      entry_id: 42, flagged: true, applied: [],
      items: [{ accrual_id: 1, rule_id: 101, rule_name: '測試規則', reward_entry_id: 60, booked: '10.0000', new: '20.0000', status: 'reprice' }],
    });
    fixture.detectChanges();
    const section = el(fixture).querySelector('app-entry-reward-section')!;
    expect(section.querySelector('app-entry-reward-reprice-card')).not.toBeNull();
    expect(section.querySelectorAll('.reward-card').length).toBe(0);
  });

  it('strikes the expected figure on a forfeited card', () => {
    const fixture = render(detail({
      id: 42, amount: '-500.0000', name: '外套',
      accruals: [accrual({ state: 'forfeited', estimate: '13.0000', amount: '13.0000' })],
    }));
    const amount = el(fixture).querySelector('.reward-card .reward-amount')!;
    expect(amount.tagName).toBe('S');
    expect(text(amount)).toBe('$13');
    expect(text(el(fixture).querySelector('.reward-card'))).toContain('回饋記錄已刪除，不會入帳');
  });

  it('has no 回饋 section without accruals, reward rows or a reward_posted review', () => {
    const fixture = render(detail({ id: 42, amount: '-500.0000', name: '外套' }));
    const section = el(fixture).querySelector('app-entry-reward-section')!;
    expect(section.querySelector('.dsec')).toBeNull();
    expect(section.querySelector('.reward-card')).toBeNull();
  });

  it('places the section after the debt state and before the e-invoice card', () => {
    const fixture = render(detail({
      ...RECEIVABLE, accruals: [accrual({})],
      einvoice: { id: 1, number: 'AB12345678', issue_date: '2026-10-01', seller_name: '測試商店', total_amount: '500', linked_by: 'owner', linked_to: 'entry', items: [] },
    }));
    const root = el(fixture);
    const debt = root.querySelector('.open-state')!;
    const section = root.querySelector('app-entry-reward-section')!;
    const invoice = root.querySelector('app-entry-einvoice-card')!;
    expect(debt.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(section.compareDocumentPosition(invoice) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('shows the open amount, the collection and an enabled 新增收款 on a receivable', () => {
    const fixture = render(RECEIVABLE);

    expect(el(fixture).querySelector('.open-amount')?.textContent?.trim()).toBe('剩餘 $220');
    expect(el(fixture).querySelector('.related')?.textContent).toContain('收款');
    const settle = el(fixture).querySelector<HTMLButtonElement>('.action-settle')!;
    expect(settle.textContent).toContain('新增收款');
    expect(settle.disabled).toBe(false);
    expect(el(fixture).querySelector('.dhead')?.getAttribute('style')).toContain('background');
    expect(el(fixture).querySelector('.dgrid')?.textContent).toContain('Alan');
  });

  it('breaks a partly collected receivable down into 原始 · 已收 · 剩餘', () => {
    const fixture = render(RECEIVABLE);
    expect(el(fixture).querySelector('.breakdown')?.textContent?.trim()).toBe('原始 $420 · 已收 $200 · 剩餘 $220');
    // Above the settlements list.
    const related = el(fixture).querySelector('.related')!;
    expect(el(fixture).querySelector('.breakdown')!.compareDocumentPosition(related) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('breaks a partly repaid payable down into 原始 · 已還 · 剩餘', () => {
    const payable = render({
      ...RECEIVABLE, kind: 'payable', amount: '300.0000', open_amount: '100.0000',
      settled_by: [entry({ id: 51, kind: 'payable', amount: '-200.0000', name: '還款' })],
    });
    expect(el(payable).querySelector('.breakdown')?.textContent?.trim()).toBe('原始 $300 · 已還 $200 · 剩餘 $100');
  });

  it('sums a cross-currency collection as its original amount in the debt currency (#382)', () => {
    const fixture = render(detail({
      ...RECEIVABLE, currency: 'USD', amount: '-20.0000', open_amount: '0.0000', is_settled: true,
      settled_by: [entry({
        id: 60, kind: 'receivable', amount: '640.0000', currency: 'TWD', original_amount: '20.0000',
        original_currency: 'USD', name: '收款', account_name: '錢包',
      })],
    }));
    expect(el(fixture).querySelector('.breakdown')?.textContent?.trim()).toBe('原始 US$20.00 · 已收 US$20.00 · 剩餘 US$0.00');
    expect(el(fixture).querySelector('.settled')?.textContent?.trim()).toBe('已結清');
  });

  it('does not count a legacy other-currency settlement without an original amount (#382)', () => {
    const fixture = render(detail({
      ...RECEIVABLE, amount: '-100.0000', is_closed: true, open_amount: '100.0000', is_settled: false,
      settled_by: [entry({ id: 61, kind: 'receivable', amount: '100.0000', currency: 'JPY', name: '收款' })],
    }));
    expect(el(fixture).querySelector('.breakdown')?.textContent?.trim()).toBe('原始 $100 · 已收 $0 · 已結清');
  });

  it('shows no breakdown before anything was collected', () => {
    const fixture = render({ ...RECEIVABLE, open_amount: '420.0000', settled_by: [] });
    expect(el(fixture).querySelector('.breakdown')).toBeNull();
    expect(el(fixture).querySelector('.open-amount')?.textContent?.trim()).toBe('剩餘 $420');
  });

  it('shows 已結清 and no 新增收款 on a debt MOZE closed with a partial settlement', () => {
    const fixture = render({ ...RECEIVABLE, is_closed: true, open_amount: '220.0000', is_settled: false });

    expect(el(fixture).querySelector('.settled')?.textContent?.trim()).toBe('已結清');
    expect(el(fixture).querySelector('.open-amount')).toBeNull();
    expect(el(fixture).querySelector('.action-settle')).toBeNull();
    // What was actually collected (the settlements), then 已結清 for the rest MOZE wrote off.
    expect(el(fixture).querySelector('.breakdown')?.textContent?.trim()).toBe('原始 $420 · 已收 $200 · 已結清');
    // The collection already made stays listed.
    expect(el(fixture).querySelector('.related')?.textContent).toContain('收款');
  });

  it('settles from the detail and then shows 已結清', () => {
    const fixture = render(RECEIVABLE);
    el(fixture).querySelector<HTMLButtonElement>('.action-settle')!.click();
    fixture.detectChanges();

    const options = Array.from(el(fixture).querySelectorAll('.form-account option')).map(o => o.textContent?.trim());
    expect(options).toEqual(['玉山 UNI', '錢包', '日幣現金 (JPY)']);
    const account = el(fixture).querySelector<HTMLSelectElement>('.form-account')!;
    account.value = '7';
    account.dispatchEvent(new Event('change'));
    const amount = el(fixture).querySelector<HTMLInputElement>('.form-amount')!;
    amount.value = '220';
    amount.dispatchEvent(new Event('input'));
    el(fixture).querySelector<HTMLButtonElement>('.form-submit')!.click();

    const req = http.expectOne('/api/accounting/entries/42/settle');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toMatchObject({ account_id: 7, amount: '220', entry_time: null, description: null });
    req.flush({});
    http.expectOne('/api/accounting/entries/42').flush({ ...RECEIVABLE, open_amount: '0.0000', is_settled: true });
    fixture.detectChanges();

    expect(el(fixture).querySelector('.settled')?.textContent?.trim()).toBe('已結清');
    expect(el(fixture).querySelector<HTMLButtonElement>('.action-settle')!.disabled).toBe(true);
  });

  it('refuses a settlement above the open amount without calling the API', () => {
    const fixture = render(RECEIVABLE);
    el(fixture).querySelector<HTMLButtonElement>('.action-settle')!.click();
    fixture.detectChanges();
    const amount = el(fixture).querySelector<HTMLInputElement>('.form-amount')!;
    amount.value = '300';
    amount.dispatchEvent(new Event('input'));
    el(fixture).querySelector<HTMLButtonElement>('.form-submit')!.click();
    fixture.detectChanges();

    expect(el(fixture).querySelector('.form-error')?.textContent).toContain('$220');
  });

  it('lists the other transfer leg in the delete confirmation and deletes', () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(detail({
      id: 42, kind: 'transfer_out', amount: '-10000.0000', transfer_group_id: 'g-1', account_name: '國泰主帳戶',
      transfer_counterpart: entry({ id: 43, kind: 'transfer_in', amount: '46200.0000', currency: 'JPY', account_name: '日幣現金' }),
    }));
    el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
    fixture.detectChanges();

    const confirm = el(fixture).querySelector('.delete-confirm')!;
    expect(confirm.textContent).toContain('將一併刪除');
    expect(confirm.textContent).toContain('日幣現金');
    expect(confirm.textContent).toContain('¥46,200');

    confirm.querySelector<HTMLButtonElement>('.delete-entry')!.click();
    const req = http.expectOne('/api/accounting/entries/42');
    expect(req.request.method).toBe('DELETE');
    req.flush(null, { status: 204, statusText: 'No Content' });
    // Opened directly (no in-app history): back to the timeline.
    expect(navigate).toHaveBeenCalledWith('/accounting');
  });

  // #509: a MOZE-era reward row is deleted only after the server's preview was shown and confirmed.
  describe('MOZE-era reward delete (#509)', () => {
    const POINTS = [...ACCOUNTS, { id: 8, name: '測試點數', currency: 'TWD', is_archived: false, is_credit: false }] as unknown as LedgerAccount[];
    const REWARD = detail({
      id: 42, kind: 'reward', amount: '200.0000', name: '測試回饋', account_id: 8, account_name: '測試點數',
      source: 'moze_backup', moze_reward: true,
    });
    const PREVIEW = {
      count: 1,
      rows: [{
        id: 42, role: 'entry', kind: 'reward', name: '測試回饋', amount: '200.0000', currency: 'TWD', account_id: 8,
        account_name: '測試點數', entry_date: '2026-04-01',
      }],
      purchase: { id: 30, name: '測試消費', merchant: null, amount: '-3000.0000', currency: 'TWD', entry_date: '2026-03-05' },
      rule: { id: 101, name: '規則甲' },
      unlink: true, linked: true, others_remaining: 0, group: null, cascade: false,
    };
    const DELETE = (r: { method: string; url: string }) => r.method === 'DELETE' && r.url === '/api/accounting/entries/42';
    /** The read-only preview route: the only call the dialog makes before the owner confirms. */
    const READ = (r: { method: string; url: string }) =>
      r.method === 'GET' && r.url === '/api/accounting/entries/42/moze-reward-delete-preview';
    const conflict = (message: string) => [{ code: 409, message, trace_id: 't-1' }, { status: 409, statusText: 'Conflict' }] as const;
    const dialog = (fixture: ComponentFixture<EntryDetailComponent>) => el(fixture).querySelector<HTMLElement>('.moze-delete')!;
    const lines = (fixture: ComponentFixture<EntryDetailComponent>) =>
      Array.from(dialog(fixture).querySelectorAll('p, li')).map(node => node.textContent?.trim());

    function open(body: unknown = PREVIEW): ComponentFixture<EntryDetailComponent> {
      const fixture = render(REWARD, POINTS);
      el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
      fixture.detectChanges();
      // while the preview is read: nothing to confirm
      expect(dialog(fixture).querySelector('.moze-delete-loading')).not.toBeNull();
      expect(dialog(fixture).querySelector('.delete-entry')).toBeNull();
      http.expectNone(r => r.method === 'DELETE');   // asking for the preview never sends a DELETE
      if (body !== null) {   // null: the caller answers the pending preview call itself
        http.expectOne(READ).flush(body as object);
        fixture.detectChanges();
      }
      return fixture;
    }

    it('lists the count and the amount the server read, the purchase and the rule that goes with it', () => {
      const fixture = open();
      expect(lines(fixture)).toEqual([
        '確定刪除這筆 MOZE 匯入的回饋？',
        '將刪除 1 筆，共 200 測試點數：',
        '測試回饋 · 2026/04/01 · 200 測試點數',
        '來源消費：測試消費 · 2026/03/05 · −$3,000',
        '這筆消費也會解除 「規則甲」。',
        '刪除後無法復原。',
      ]);
      expect(dialog(fixture).querySelector('.delete-entry')).not.toBeNull();
      expect(dialog(fixture).querySelector('.moze-delete-loading')).toBeNull();
    });

    it('shows the figures of the preview, not the ones the page loaded', () => {
      const fixture = open({ ...PREVIEW, rows: [{ ...PREVIEW.rows[0], amount: '180.0000' }] });
      expect(dialog(fixture).querySelector('.moze-delete-total')!.textContent).toContain('1 筆，共 180 測試點數');
      expect(dialog(fixture).textContent).not.toContain('200');
    });

    it('confirms with moze_reward=true and leaves the page once deleted', () => {
      const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
      const fixture = open();
      dialog(fixture).querySelector<HTMLButtonElement>('.delete-entry')!.click();
      const req = http.expectOne(DELETE);
      expect(req.request.params.keys()).toEqual(['moze_reward']);
      expect(req.request.params.get('moze_reward')).toBe('true');
      req.flush({ deleted: [], unlinked: { entry_id: 30, rule_id: 101 } });
      expect(navigate).toHaveBeenCalledWith('/accounting');
    });

    it('lists a child the delete takes along and confirms its cascade when the preview says so', () => {
      vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
      const fixture = open({
        ...PREVIEW, count: 2, cascade: true,
        rows: [...PREVIEW.rows, { ...PREVIEW.rows[0], id: 43, role: 'child', kind: 'fee', name: null, amount: '-5.0000', account_id: 3, account_name: '玉山 UNI' }],
      });
      expect(dialog(fixture).querySelector('.moze-delete-total')!.textContent).toContain('將刪除 1 筆，共 200 測試點數');
      expect(Array.from(dialog(fixture).querySelectorAll('li')).map(li => li.textContent?.trim())).toEqual([
        '測試回饋 · 2026/04/01 · 200 測試點數',
        '手續費 · 2026/04/01 · −$5（玉山 UNI）',
      ]);
      dialog(fixture).querySelector<HTMLButtonElement>('.delete-entry')!.click();
      const req = http.expectOne(DELETE);
      expect(req.request.params.keys().sort()).toEqual(['cascade', 'moze_reward']);
      req.flush({ deleted: [] });
    });

    it('says when the rule stays, and what happens to the reward group', () => {
      const kept = open({ ...PREVIEW, unlink: false, others_remaining: 1, group: { id: 5, kind: 'reward_claim', members_left: 2 } });
      expect(dialog(kept).querySelector('.moze-delete-rule')!.textContent)
        .toBe('這筆消費在 「規則甲」 還有 1 筆 MOZE 回饋；規則會保留到最後一筆刪除為止。');
      expect(dialog(kept).querySelector('.moze-delete-group')!.textContent).toBe('所屬的回饋入帳群組會少一筆（還剩 2 筆）。');
    });

    it('says the rule does not change for a purchase that is not linked, and that the last member takes the group', () => {
      const fixture = open({ ...PREVIEW, unlink: false, linked: false, group: { id: 5, kind: 'reward_claim', members_left: 0 } });
      expect(dialog(fixture).querySelector('.moze-delete-rule')!.textContent).toBe('這筆消費目前沒有連到 「規則甲」，規則不會變動。');
      expect(dialog(fixture).querySelector('.moze-delete-group')!.textContent).toBe('這是所屬回饋入帳群組的最後一筆，群組會一併移除。');
    });

    const UNREAD = '讀不到這筆回饋的刪除內容，現在不能刪除。請稍後再試。';
    const ok = (body: unknown) => [body, { status: 200, statusText: 'OK' }] as const;

    it.each([
      ['a refusal the app has no words for', () => conflict('unknown_code: something else'), UNREAD],
      ['a preview whose count and rows disagree', () => ok({ ...PREVIEW, count: 4 }), UNREAD],
      ['a preview whose first row is no reward', () => ok({ ...PREVIEW, rows: [{ ...PREVIEW.rows[0], kind: 'expense', amount: '7.12345' }] }), UNREAD],
      ['a preview that lists another top-level row', () => ok({
        ...PREVIEW, count: 2, rows: [...PREVIEW.rows, { ...PREVIEW.rows[0], id: 43, role: 'transfer_leg' }],
      }), UNREAD],
      ['a server error', () => [null, { status: 500, statusText: 'Server Error' }] as const, UNREAD],
      ['a row that changed meanwhile', () => conflict('retry: entry 42 changed'), '記錄剛被更新，請重新載入後再試'],
      ['a row that cannot be deleted', () => conflict('reward_not_deletable: a statement line is matched to reward 42'),
        '這筆回饋記錄不能刪除（沒有對應的消費或規則，或帳單已對到它；已對帳的請先在對帳取消對應）'],
      ['a row tied to another row', () => conflict('reward_not_alone: reward entry 42 has no accrual and shares a transfer with entry 43'),
        '這筆記錄和一筆回饋記錄綁在一起（同一組轉帳，或是它的子項），一起刪除會跳過回饋的檢查，所以不能刪除'],
      ['a row that is no MOZE reward after all', () => conflict('not_moze_reward: entry 42 is not a reward entry without an accrual'),
        '這筆不是 MOZE 匯入的回饋記錄；請重新載入這一頁再試'],
    ])('offers no 刪除 after %s', (_name, answer, text) => {
      const fixture = open(null);
      const [body, options] = answer();
      http.expectOne(READ).flush(body as object | null, options);
      fixture.detectChanges();

      expect(dialog(fixture).querySelector('.moze-delete-failed')!.textContent).toBe(text);
      expect(dialog(fixture).querySelector('.delete-entry')).toBeNull();
      expect(dialog(fixture).querySelector('.moze-delete-total')).toBeNull();
      expect(dialog(fixture).querySelector('.delete-cancel')).not.toBeNull();
      // a confirm that reaches the component anyway sends nothing
      fixture.componentInstance.confirmDelete('entry');
      http.expectNone(r => r.method === 'DELETE');
    });

    it('重試 reads the preview again', () => {
      const fixture = open(null);
      http.expectOne(READ).flush(null, { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      dialog(fixture).querySelector<HTMLButtonElement>('.moze-delete-retry')!.click();
      fixture.detectChanges();
      expect(dialog(fixture).querySelector('.moze-delete-failed')).toBeNull();
      http.expectOne(READ).flush(PREVIEW);
      fixture.detectChanges();
      expect(dialog(fixture).querySelector('.delete-entry')).not.toBeNull();
      expect(dialog(fixture).querySelector('.moze-delete-retry')).toBeNull();
    });

    it('取消 drops the preview: a late answer opens nothing, and reopening reads it again', () => {
      const fixture = open(null);
      const late = http.expectOne(READ);
      dialog(fixture).querySelector<HTMLButtonElement>('.delete-cancel')!.click();
      fixture.detectChanges();
      late.flush(PREVIEW);
      fixture.detectChanges();
      expect(el(fixture).querySelector('.moze-delete')).toBeNull();
      expect(fixture.componentInstance.mozeDelete()).toBeNull();

      el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
      fixture.detectChanges();
      http.expectOne(READ).flush(PREVIEW);
      fixture.detectChanges();
      expect(dialog(fixture).querySelector('.delete-entry')).not.toBeNull();
    });

    it('keeps the dialog open and says why when the confirmed delete is refused', () => {
      const fixture = open();
      dialog(fixture).querySelector<HTMLButtonElement>('.delete-entry')!.click();
      http.expectOne(DELETE).flush({ code: 403, message: 'admin scope required', trace_id: 't-1' }, { status: 403, statusText: 'Forbidden' });
      fixture.detectChanges();
      expect(dialog(fixture)).not.toBeNull();
      expect(dialog(fixture).querySelector('.form-error:not(.moze-delete-failed)')).not.toBeNull();
    });

    it('an engine reward row (no moze_reward) keeps the plain delete dialog and sends no preview call', () => {
      const fixture = render(detail({ id: 42, kind: 'reward', amount: '200.0000', name: '測試回饋', account_id: 8, account_name: '測試點數' }), POINTS);
      el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
      fixture.detectChanges();
      http.expectNone(READ);
      http.expectNone(DELETE);
      expect(el(fixture).querySelector('.moze-delete')).toBeNull();
      expect(el(fixture).querySelector('.delete-confirm .delete-entry')).not.toBeNull();
    });
  });

  it('names the account of a child on another account and confirms its cascade (#390)', () => {
    vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(detail({
      id: 42, kind: 'income', amount: '600.0000', account_id: 7, account_name: '錢包',
      children: [entry({ id: 43, kind: 'fee', amount: '-30.0000', parent_entry_id: 42 })],
    }));
    el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
    fixture.detectChanges();

    const confirm = el(fixture).querySelector('.delete-confirm')!;
    expect(Array.from(confirm.querySelectorAll('li')).map(li => li.textContent?.trim())).toEqual(['手續費 −$30（在 玉山 UNI）']);

    confirm.querySelector<HTMLButtonElement>('.delete-entry')!.click();
    const req = http.expectOne(r => r.method === 'DELETE' && r.url === '/api/accounting/entries/42');
    expect(req.request.params.get('cascade')).toBe('true');
    req.flush({ deleted: [] });
  });

  it('a child on the entry\'s own account is listed without an account and deleted without cascade (#390)', () => {
    vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(detail({
      id: 42, children: [entry({ id: 43, kind: 'fee', amount: '-30.0000', parent_entry_id: 42 })],
    }));
    el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
    fixture.detectChanges();

    const confirm = el(fixture).querySelector('.delete-confirm')!;
    expect(Array.from(confirm.querySelectorAll('li')).map(li => li.textContent?.trim())).toEqual(['手續費 −$30']);

    confirm.querySelector<HTMLButtonElement>('.delete-entry')!.click();
    const req = http.expectOne('/api/accounting/entries/42');
    expect(req.request.method).toBe('DELETE');
    req.flush({ deleted: [] });
  });

  it('keeps the delete dialog open and says why when the API finds a child the dialog did not list (#390)', () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(detail({ id: 42 }));
    el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
    fixture.detectChanges();

    el(fixture).querySelector<HTMLButtonElement>('.delete-confirm .delete-entry')!.click();
    const req = http.expectOne(r => r.method === 'DELETE' && r.url === '/api/accounting/entries/42');
    expect(req.request.params.has('cascade')).toBe(false);
    req.flush(
      { code: 'conflict', message: 'cascade_unconfirmed: child 44 is on another account', trace_id: 't-1' },
      { status: 409, statusText: 'Conflict' },
    );
    fixture.detectChanges();

    const confirm = el(fixture).querySelector('.delete-confirm')!;
    expect(confirm).not.toBeNull();
    expect(confirm.querySelector('.form-error')?.textContent?.trim()).toBe('附帶的手續費或折扣記在別的帳戶；請重新載入後再刪，或先刪那筆附帶記錄');
    expect(confirm.querySelector<HTMLButtonElement>('.delete-entry')!.disabled).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
  });

  it('shows the FX line and the fee inside the total', () => {
    const fixture = render(detail({
      id: 42, amount: '-1166.0000', original_amount: '-5390.0000', original_currency: 'JPY', fx_rate: '0.2163000000',
      fx_source: 'fx_api', name: 'Uniqlo 外套', category: '購物/衣物',
      children: [entry({ id: 44, kind: 'fee', amount: '-17.0000', name: '國外交易手續費' })],
    }));

    expect(el(fixture).querySelector('.detail-total')?.textContent?.trim()).toBe('−$1,183');
    expect(el(fixture).querySelector('.fee-note')?.textContent?.trim()).toBe('內含手續費 $17');
    expect(el(fixture).querySelector('.fx-line')?.textContent?.trim()).toBe('¥5,390 × 0.2163 = $1,166（線上匯率）');
    expect(el(fixture).querySelector('.dhead .cat')?.textContent?.trim()).toBe('購物 › 衣物');
    expect(el(fixture).querySelector('.related')?.textContent).toContain('手續費 · 國外交易手續費');
  });

  it('disables the write actions on a locked entry but keeps 複製', () => {
    const fixture = render(detail({ id: 42, source: 'moze_backup', moze_id: 'R-1', locked: true }));

    expect(el(fixture).querySelector('app-lock-banner')).not.toBeNull();
    expect(el(fixture).querySelector<HTMLButtonElement>('.action-edit')!.disabled).toBe(true);
    expect(el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.disabled).toBe(true);
    expect(el(fixture).querySelector<HTMLButtonElement>('.action-refund')!.disabled).toBe(true);
    expect(el(fixture).querySelector<HTMLButtonElement>('.action-copy')!.disabled).toBe(false);
  });

  it('treats a 收款 row as a settlement: no 新增收款, 編輯 disabled, 對象 shown', () => {
    const fixture = render(detail({
      id: 42, kind: 'receivable', amount: '200.0000', is_settlement: true, counterparty: 'Alan', open_amount: null,
    }));

    expect(el(fixture).querySelector('.action-settle')).toBeNull();
    expect(el(fixture).querySelector('.open-state')).toBeNull();
    expect(el(fixture).querySelector<HTMLButtonElement>('.action-edit')!.disabled).toBe(true);
    expect(el(fixture).querySelector('.dgrid')?.textContent).toContain('Alan');
  });

  it('drops a stale load when a newer one has started', () => {
    const fixture = render(RECEIVABLE);
    fixture.componentInstance.load(43);
    fixture.componentInstance.load(44);
    http.expectOne('/api/accounting/entries/44').flush(detail({ id: 44, name: '新的' }));
    http.expectOne('/api/accounting/entries/43').flush(detail({ id: 43, name: '舊的' }));
    fixture.detectChanges();

    expect(el(fixture).querySelector('.detail-name')?.textContent?.trim()).toBe('新的');
  });
  function openForm(fixture: ComponentFixture<EntryDetailComponent>, action: string, amount: string): void {
    el(fixture).querySelector<HTMLButtonElement>(action)!.click();
    fixture.detectChanges();
    const input = el(fixture).querySelector<HTMLInputElement>('.form-amount')!;
    input.value = amount;
    input.dispatchEvent(new Event('input'));
  }

  it('drops a late settle response once another entry is shown', () => {
    const fixture = render(RECEIVABLE);
    openForm(fixture, '.action-settle', '220');
    el(fixture).querySelector<HTMLButtonElement>('.form-submit')!.click();
    const settle = http.expectOne('/api/accounting/entries/42/settle');

    params.next(convertToParamMap({ id: '43' }));
    http.expectOne('/api/accounting/entries/43').flush(detail({ id: 43, name: '午餐' }));
    settle.flush({});
    fixture.detectChanges();

    http.expectNone('/api/accounting/entries/42');
    expect(el(fixture).querySelector('.detail-name')?.textContent?.trim()).toBe('午餐');
    expect(el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.disabled).toBe(false);
  });

  it('does not navigate after a delete when the owner has moved to another entry', () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(RECEIVABLE);
    el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
    fixture.detectChanges();
    el(fixture).querySelector<HTMLButtonElement>('.delete-entry')!.click();
    const remove = http.expectOne(r => r.method === 'DELETE' && r.url === '/api/accounting/entries/42');

    params.next(convertToParamMap({ id: '43' }));
    http.expectOne('/api/accounting/entries/43').flush(detail({ id: 43 }));
    remove.flush(null, { status: 204, statusText: 'No Content' });

    expect(navigate).not.toHaveBeenCalled();
  });

  it('clears the previous entry while the next one loads, so no write targets it', () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(RECEIVABLE);
    const component = fixture.componentInstance;

    params.next(convertToParamMap({ id: '43' }));
    const next = http.expectOne('/api/accounting/entries/43');
    fixture.detectChanges();
    expect(el(fixture).querySelector('.detail-name')).toBeNull();
    expect(el(fixture).querySelector('.action-delete')).toBeNull();
    component.openPanel('delete');
    component.confirmDelete('entry');
    component.submitForm();
    http.expectNone(r => r.method !== 'GET');

    next.flush(detail({ id: 43, name: '午餐' }));
    fixture.detectChanges();
    expect(el(fixture).querySelector('.detail-name')?.textContent?.trim()).toBe('午餐');
    component.confirmDelete('entry');
    http.expectOne(r => r.method === 'DELETE' && r.url === '/api/accounting/entries/43')
      .flush(null, { status: 204, statusText: 'No Content' });
    expect(navigate).toHaveBeenCalledWith('/accounting');
  });

  it('keeps the shown record when a reload of the same entry fails', () => {
    const fixture = render(RECEIVABLE);
    params.next(convertToParamMap({ id: '42' }));
    http.expectOne('/api/accounting/entries/42').flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();

    expect(el(fixture).querySelector('.page-load-error')).not.toBeNull();
    expect(el(fixture).querySelector('.detail-name')?.textContent?.trim()).toBe('代付 晚餐');
  });

  it('returns to the passbook after a delete opened from it, and goes back when there is history', () => {
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    const back = vi.spyOn(TestBed.inject(Location), 'back').mockImplementation(() => undefined);
    params.next(convertToParamMap({ id: '5', eid: '42' }));
    const fixture = render(RECEIVABLE);
    el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
    fixture.detectChanges();
    el(fixture).querySelector<HTMLButtonElement>('.delete-entry')!.click();
    http.expectOne(r => r.method === 'DELETE').flush(null, { status: 204, statusText: 'No Content' });
    expect(navigate).toHaveBeenCalledWith('/accounting/accounts/5');
    expect(back).not.toHaveBeenCalled();

    // In-app history: the router has a previous navigation.
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    el(fixture).querySelector<HTMLButtonElement>('.close')!.click();
    expect(back).toHaveBeenCalledTimes(1);
  });

  it('a failed read shows an 錯誤 banner with 記錄讀取失敗，請稍後再試。; 重試 reads the same entry again and the banner leaves on success', () => {
    const fixture = TestBed.createComponent(EntryDetailComponent);
    fixture.detectChanges();
    http.expectOne('/api/accounting/entries/42').flush('boom', { status: 500, statusText: 'Server Error' });
    http.expectOne(r => r.url === '/api/accounting/accounts').flush(ACCOUNTS);
    fixture.detectChanges();
    const root = el(fixture);
    expect(root.querySelector('.page-load-error .banner-title')?.textContent?.trim()).toBe('記錄讀取失敗，請稍後再試。');
    expect(root.querySelector('.page-load-error [role="alert"]')).not.toBeNull();
    expect(root.querySelector('.page-load-error .banner-close')).toBeNull();
    root.querySelector<HTMLButtonElement>('.page-load-error .banner-action')!.click();
    http.expectOne('/api/accounting/entries/42').flush(RECEIVABLE);
    fixture.detectChanges();
    expect(root.querySelector('.page-load-error')).toBeNull();
    expect(root.querySelector('.detail-name')?.textContent?.trim()).toBe('代付 晚餐');
  });


  it('重試 keeps the banner through the read (same node, button disabled, a double press reads once); a second failure keeps it; success removes it and focus stays in the page', async () => {
    const fixture = TestBed.createComponent(EntryDetailComponent);
    fixture.detectChanges();
    http.expectOne('/api/accounting/entries/42').flush('boom', { status: 500, statusText: 'Server Error' });
    http.expectOne(r => r.url === '/api/accounting/accounts').flush(ACCOUNTS);
    fixture.detectChanges();
    const root = el(fixture);
    const banner = root.querySelector('.page-load-error')!;
    const button = banner.querySelector<HTMLButtonElement>('.banner-action')!;
    button.focus();
    button.click();
    button.click();
    fixture.detectChanges();
    expect(button.disabled).toBe(true);
    const second = http.expectOne('/api/accounting/entries/42');
    expect(root.querySelector('.page-load-error')).toBe(banner);
    second.flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    expect(root.querySelectorAll('.page-load-error')).toHaveLength(1);
    expect(root.querySelector('.page-load-error')).toBe(banner);
    expect(button.disabled).toBe(false);
    button.focus();
    button.click();
    fixture.detectChanges();
    http.expectOne('/api/accounting/entries/42').flush(RECEIVABLE);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(root.querySelector('.page-load-error')).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
    expect(root.contains(document.activeElement)).toBe(true);
  });

  it('重試 reads the entry the route asked for last: id A failed, the route moved to id B which failed too', () => {
    const fixture = TestBed.createComponent(EntryDetailComponent);
    fixture.detectChanges();
    http.expectOne('/api/accounting/entries/42').flush('boom', { status: 500, statusText: 'Server Error' });
    http.expectOne(r => r.url === '/api/accounting/accounts').flush(ACCOUNTS);
    fixture.detectChanges();
    params.next(convertToParamMap({ id: '43' }));
    fixture.detectChanges();
    http.expectOne('/api/accounting/entries/43').flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    el(fixture).querySelector<HTMLButtonElement>('.page-load-error .banner-action')!.click();
    http.expectOne('/api/accounting/entries/43').flush({ ...RECEIVABLE, id: 43 });
    fixture.detectChanges();
    expect(el(fixture).querySelector('.page-load-error')).toBeNull();
  });

  it('shows ✕ on the load-error page and leaves it for the parent list', () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
    const fixture = TestBed.createComponent(EntryDetailComponent);
    fixture.detectChanges();
    http.expectOne('/api/accounting/entries/42').flush({ detail: 'gone' }, { status: 404, statusText: 'Not Found' });
    http.expectOne(r => r.url === '/api/accounting/accounts').flush(ACCOUNTS);
    fixture.detectChanges();

    expect(el(fixture).querySelector('.page-load-error')).not.toBeNull();
    el(fixture).querySelector<HTMLButtonElement>('.close')!.click();
    expect(navigate).toHaveBeenCalledWith('/accounting');
  });

  it('closes to the parent list (not back) when opened with closeTo: list, after ✕ and after a delete', () => {
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    const back = vi.spyOn(TestBed.inject(Location), 'back').mockImplementation(() => undefined);
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    TestBed.inject(Location).go('/accounting/entries/42', '', { closeTo: 'list' });
    const fixture = render(RECEIVABLE);

    el(fixture).querySelector<HTMLButtonElement>('.close')!.click();
    expect(navigate).toHaveBeenLastCalledWith('/accounting');

    el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
    fixture.detectChanges();
    el(fixture).querySelector<HTMLButtonElement>('.delete-entry')!.click();
    http.expectOne(r => r.method === 'DELETE').flush(null, { status: 204, statusText: 'No Content' });
    expect(navigate).toHaveBeenCalledTimes(2);
    expect(navigate).toHaveBeenLastCalledWith('/accounting');
    expect(back).not.toHaveBeenCalled();
  });

  it('closes to the selected calendar day with no history', () => {
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    query = convertToParamMap({ month: '2026-10', day: '2026-10-21' });
    TestBed.inject(Location).go('/accounting/entries/42', '', { closeTo: 'list' });
    const fixture = render(RECEIVABLE);
    el(fixture).querySelector<HTMLButtonElement>('.close')!.click();
    expect(navigate).toHaveBeenLastCalledWith('/accounting?month=2026-10&day=2026-10-21');
  });

  it('keeps the query on 編輯', () => {
    query = convertToParamMap({ month: '2026-10', day: '2026-10-21' });
    const fixture = render(RECEIVABLE);
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    fixture.componentInstance.editOne();
    expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 42, 'edit'], { queryParamsHandling: 'preserve' });
  });

  it('✕ on the calendar goes back (history not grown), then the list it lands on shows the day in the URL', async () => {
    const router = TestBed.inject(Router);
    router.resetConfig([{ path: '**', children: [] }]);
    const back = vi.spyOn(TestBed.inject(Location), 'back').mockImplementation(() => undefined);
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    // The grid moved the day while the detail was open: the route's query is the day now shown.
    query = convertToParamMap({ month: '2026-10', day: '2026-10-22' });
    const fixture = render(RECEIVABLE);
    const navigate = vi.spyOn(router, 'navigateByUrl');
    el(fixture).querySelector<HTMLButtonElement>('.close')!.click();
    expect(back).toHaveBeenCalledTimes(1);
    expect(navigate).not.toHaveBeenCalled();

    // The browser lands on the day the detail was opened from; the day shown now replaces it in place.
    await router.navigateByUrl('/accounting?month=2026-10&day=2026-10-21');
    await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-22'));
  });

  it('✕ on a detail reached from 清單 with only ?month goes back as before', () => {
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    const back = vi.spyOn(TestBed.inject(Location), 'back').mockImplementation(() => undefined);
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    query = convertToParamMap({ month: '2026-10' });
    const fixture = render(RECEIVABLE);
    el(fixture).querySelector<HTMLButtonElement>('.close')!.click();
    expect(back).toHaveBeenCalledTimes(1);
    expect(navigate).not.toHaveBeenCalled();
  });

  it('✕ off the calendar still goes back in history', () => {
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    const back = vi.spyOn(TestBed.inject(Location), 'back').mockImplementation(() => undefined);
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    query = convertToParamMap({ q: '晚餐' });
    const fixture = render(RECEIVABLE);
    el(fixture).querySelector<HTMLButtonElement>('.close')!.click();
    expect(back).toHaveBeenCalledTimes(1);
    expect(navigate).not.toHaveBeenCalled();
  });

  it('複製 keeps the calendar month and day', () => {
    query = convertToParamMap({ month: '2026-10', day: '2026-10-21' });
    const fixture = render(RECEIVABLE);
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    el(fixture).querySelector<HTMLButtonElement>('.action-copy')!.click();
    expect(navigate).toHaveBeenCalledWith(['/accounting/entry'], { queryParams: { copy: 42, month: '2026-10', day: '2026-10-21' } });
  });

  it('複製 off the calendar opens the form with the copy only', () => {
    const fixture = render(RECEIVABLE);
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    el(fixture).querySelector<HTMLButtonElement>('.action-copy')!.click();
    expect(navigate).toHaveBeenCalledWith(['/accounting/entry'], { queryParams: { copy: 42 } });
  });

  it('closes to the passbook when opened from it with closeTo: list', () => {
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    TestBed.inject(Location).go('/accounting/accounts/5/entries/42', '', { closeTo: 'list' });
    params.next(convertToParamMap({ id: '5', eid: '42' }));
    const fixture = render(RECEIVABLE);

    el(fixture).querySelector<HTMLButtonElement>('.close')!.click();
    expect(navigate).toHaveBeenCalledWith('/accounting/accounts/5');
  });

  it('closes to the reminder centre when opened from it, after ✕ and after a delete', () => {
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    const back = vi.spyOn(TestBed.inject(Location), 'back').mockImplementation(() => undefined);
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    TestBed.inject(Location).go('/accounting/entries/42', '', { closeTo: 'reminders' });
    const fixture = render(RECEIVABLE);

    el(fixture).querySelector<HTMLButtonElement>('.close')!.click();
    expect(navigate).toHaveBeenLastCalledWith('/accounting/reminders');

    el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
    fixture.detectChanges();
    el(fixture).querySelector<HTMLButtonElement>('.delete-entry')!.click();
    http.expectOne(r => r.method === 'DELETE').flush(null, { status: 204, statusText: 'No Content' });
    expect(navigate).toHaveBeenLastCalledWith('/accounting/reminders');
    expect(back).not.toHaveBeenCalled();
  });

  it('clears the record when the reload after a successful write fails', () => {
    const fixture = render(RECEIVABLE);
    openForm(fixture, '.action-settle', '220');
    el(fixture).querySelector<HTMLButtonElement>('.form-submit')!.click();
    http.expectOne('/api/accounting/entries/42/settle').flush({});
    http.expectOne('/api/accounting/entries/42').flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();

    expect(el(fixture).querySelector('.page-load-error')).not.toBeNull();
    expect(el(fixture).querySelector('.detail-name')).toBeNull();
  });

  it('refunds an expense into a same-currency account', () => {
    const fixture = render(detail({ id: 42, amount: '-500.0000', name: '外套', refunded_amount: '100.0000' }));
    openForm(fixture, '.action-refund', '300');
    expect(el(fixture).querySelector('.inline-form small')?.textContent).toContain('$400');
    el(fixture).querySelector<HTMLButtonElement>('.form-submit')!.click();

    const req = http.expectOne('/api/accounting/entries/42/refund');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toMatchObject({ account_id: 3, amount: '300' });
    req.flush({});
    http.expectOne('/api/accounting/entries/42').flush(detail({ id: 42, amount: '-500.0000', refunded_amount: '400.0000' }));
    fixture.detectChanges();
    expect(el(fixture).querySelector('.inline-form')).toBeNull();
  });

  it('records a 還款 on a payable', () => {
    const fixture = render(detail({
      id: 42, kind: 'payable', amount: '300.0000', counterparty: 'Ben', open_amount: '300.0000', is_settled: false,
    }));
    expect(el(fixture).querySelector('.action-settle')?.textContent).toContain('新增還款');
    openForm(fixture, '.action-settle', '300');
    el(fixture).querySelector<HTMLButtonElement>('.form-submit')!.click();

    const req = http.expectOne('/api/accounting/entries/42/settle');
    expect(req.request.body).toMatchObject({ account_id: 3, amount: '300' });
    req.flush({});
    http.expectOne('/api/accounting/entries/42').flush(detail({ id: 42, kind: 'payable', amount: '300.0000', open_amount: '0', is_settled: true }));
    fixture.detectChanges();
    expect(el(fixture).querySelector('.settled')?.textContent?.trim()).toBe('已結清');
  });

  it('deletes a whole split group', () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(detail({
      id: 42,
      group: { id: 4, kind: 'split', name: '聚餐', merchant: null, description: null, count: 2, total: '-300.0000', currency: 'TWD' },
      group_members: [entry({ id: 42 }), entry({ id: 43, name: '代墊', amount: '-100.0000' })],
    }));
    el(fixture).querySelector<HTMLButtonElement>('.action-delete')!.click();
    fixture.detectChanges();
    expect(el(fixture).querySelector('.delete-confirm')?.textContent).toContain('整組「聚餐」共 2 筆');

    el(fixture).querySelector<HTMLButtonElement>('.delete-group')!.click();
    const req = http.expectOne('/api/accounting/splits/4');
    expect(req.request.method).toBe('DELETE');
    req.flush(null, { status: 204, statusText: 'No Content' });
    expect(navigate).toHaveBeenCalledWith('/accounting');
  });
  function key(target: Element, init: KeyboardEventInit): KeyboardEvent {
    const event = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init });
    target.dispatchEvent(event);
    return event;
  }

  it('closes an open inline form on Esc before anything else, and submits it on ⏎ (not on an IME commit)', () => {
    const fixture = render(RECEIVABLE);
    openForm(fixture, '.action-settle', '220');
    fixture.detectChanges();

    const esc = key(el(fixture).querySelector('.form-amount')!, { key: 'Escape' });
    fixture.detectChanges();
    expect(esc.defaultPrevented).toBe(true);
    expect(el(fixture).querySelector('.inline-form')).toBeNull();

    openForm(fixture, '.action-settle', '220');
    fixture.detectChanges();
    key(el(fixture).querySelector('.form-amount')!, { key: 'Enter', keyCode: 229 });
    http.expectNone('/api/accounting/entries/42/settle');
    const enter = key(el(fixture).querySelector('.form-amount')!, { key: 'Enter' });
    expect(enter.defaultPrevented).toBe(true);
    http.expectOne('/api/accounting/entries/42/settle').flush({});
    http.expectOne('/api/accounting/entries/42').flush(RECEIVABLE);
  });

  it('leaves Esc to the layout when no inline form is open', () => {
    const fixture = render(RECEIVABLE);
    const esc = key(el(fixture).querySelector('.entry-detail')!, { key: 'Escape' });
    expect(esc.defaultPrevented).toBe(false);
  });

  it("hides its own ✕ inside the layout's sheet", () => {
    TestBed.inject(LayoutModeService).set('sheet');
    const fixture = render(RECEIVABLE);
    expect(el(fixture).querySelector('.close')).toBeNull();
  });
  it('splits 類型 into 交易類型 and 事件類型 and colours the header text for contrast', () => {
    const fixture = render(RECEIVABLE);
    const cells = Array.from(el(fixture).querySelectorAll('.dgrid > div')).map(cell => [
      cell.querySelector('small')?.textContent?.trim(),
      cell.querySelector('b')?.textContent?.trim(),
    ]);
    expect(cells).toContainEqual(['交易類型', '應收款項']);
    expect(cells).toContainEqual(['事件類型', '單次']);
    expect(cells.some(([label]) => label === '類型')).toBe(false);
    const head = el(fixture).querySelector<HTMLElement>('.dhead')!;
    expect(['rgb(29, 28, 26)', '#1d1c1a']).toContain(head.style.color);

    const component = fixture.componentInstance;
    expect(component.eventKindLabel({ ...RECEIVABLE, schedule: { kind: 'recurring' } } as unknown as EntryDetail)).toBe('週期');
    expect(component.eventKindLabel({ ...RECEIVABLE, schedule: { kind: 'installment' } } as unknown as EntryDetail)).toBe('分期');
  });


  const SPLIT = { id: 4, kind: 'split', name: '旅遊', merchant: '商家', description: '備註', count: 2, total: '-60', currency: 'TWD' };

  /** A child of a two-member split (7 and 42); 42 is the opened one. */
  function splitChild(fields: Record<string, unknown> = {}): EntryDetail {
    return detail({
      id: 42, amount: '40', group: SPLIT,
      group_members: [
        { ...entry({ id: 7, amount: '-100', group: SPLIT }), protected: false, protected_reason: null },
        { ...entry({ id: 42, amount: '40', group: SPLIT }), protected: false, protected_reason: null },
      ],
      ...fields,
    });
  }

  /** The navigation state the detail was opened with (as `router.currentNavigation()` would report it). */
  function openedWith(state: Record<string, unknown>): void {
    vi.spyOn(TestBed.inject(Router), 'currentNavigation').mockReturnValue({ extras: { state } } as never);
  }

  function links(fixture: ComponentFixture<EntryDetailComponent>): RouterLink[] {
    return fixture.debugElement.queryAll(By.directive(RouterLink)).map(debug => debug.injector.get(RouterLink));
  }

  it('has no 多類別 parent card on a split child; a protected child still edits its metadata with itself selected', () => {
    const fixture = render(splitChild({
      kind: 'receivable', is_settlement: true,
      group_members: [
        { ...entry({ id: 7, amount: '-100', group: SPLIT }), protected: false, protected_reason: null },
        { ...entry({ id: 42, kind: 'receivable', is_settlement: true, amount: '40', group: SPLIT }), protected: true, protected_reason: 'settlement' },
      ],
    }));
    expect(el(fixture).querySelector('.split-parent-card')).toBeNull();
    expect(el(fixture).querySelector('app-split-folder')).toBeNull();
    expect(el(fixture).querySelectorAll('.split-child')).toHaveLength(0);
    expect(el(fixture).querySelector('.related')?.textContent ?? '').not.toContain('拆帳');
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    fixture.componentInstance.edit();
    expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 42, 'edit'], { queryParamsHandling: 'preserve' });
  });

  it('draws a slim 「← 多類別 $合計」 link that replaces the child with its group view, carrying the group state', () => {
    openedWith({ groupDepth: 2, viaGroup: true });
    const fixture = render(splitChild());
    const back = el(fixture).querySelector<HTMLAnchorElement>('.group-back')!;
    expect(back.textContent?.replace(/\s+/g, ' ').trim()).toBe('← 多類別 −$60');
    expect(back.getAttribute('href')).toBe('/accounting/entries/42/group');
    const link = links(fixture).find(item => item.href === '/accounting/entries/42/group')!;
    expect(link.replaceUrl).toBe(true);
    expect(link.state).toEqual({ groupDepth: 2, viaGroup: true });
    // Above the coloured head.
    expect(back.compareDocumentPosition(el(fixture).querySelector('.dhead')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('keeps the calendar month and day on the 「← 多類別」 link and the related lines, and follows a day picked later', () => {
    openedWith({ groupDepth: 2, viaGroup: true });
    query = convertToParamMap({ month: '2026-10', day: '2026-10-21' });
    const fixture = render(splitChild({
      kind: 'expense', amount: '-60', refunded_amount: '0',
      refunded_by: [entry({ id: 7, kind: 'income', amount: '-100', group: SPLIT })],
      settled_by: [],
      children: [entry({ id: 90, kind: 'fee', amount: '-5' })],
    }));
    const hrefs = () => [
      el(fixture).querySelector('.group-back')?.getAttribute('href'),
      ...Array.from(el(fixture).querySelectorAll('.related a.dline')).map(line => line.getAttribute('href')),
    ];
    expect(hrefs()).toEqual([
      '/accounting/entries/42/group?month=2026-10&day=2026-10-21',
      '/accounting/entries/90?month=2026-10&day=2026-10-21',
      '/accounting/entries/7?month=2026-10&day=2026-10-21',
    ]);

    // The grid moves the day while the detail stays open (the route's query changes, the page is reused).
    query = convertToParamMap({ month: '2026-10', day: '2026-10-23' });
    queryChanges.next(query);
    fixture.detectChanges();
    expect(hrefs()).toEqual([
      '/accounting/entries/42/group?month=2026-10&day=2026-10-23',
      '/accounting/entries/90?month=2026-10&day=2026-10-23',
      '/accounting/entries/7?month=2026-10&day=2026-10-23',
    ]);
  });

  it('leaves the 「← 多類別」 link and the related lines without a query off the calendar', () => {
    openedWith({ groupDepth: 2, viaGroup: true });
    const fixture = render(splitChild({
      kind: 'expense', amount: '-60', refunded_amount: '0',
      refunded_by: [entry({ id: 7, kind: 'income', amount: '-100', group: SPLIT })],
      settled_by: [],
    }));
    expect(el(fixture).querySelector('.group-back')?.getAttribute('href')).toBe('/accounting/entries/42/group');
    expect(Array.from(el(fixture).querySelectorAll('.related a.dline')).map(line => line.getAttribute('href'))).toEqual(['/accounting/entries/7']);
  });

  it('keeps the passbook in the 「← 多類別」 link of a child opened from a passbook', () => {
    params.next(convertToParamMap({ id: '5', eid: '42' }));
    const fixture = render(splitChild());
    expect(el(fixture).querySelector('.group-back')?.getAttribute('href')).toBe('/accounting/accounts/5/entries/42/group');
  });

  it('has no 「← 多類別」 link on an entry outside a split', () => {
    const fixture = render(RECEIVABLE);
    expect(el(fixture).querySelector('.group-back')).toBeNull();
  });

  it('replaces the child in history when a related line leads to a sibling; other related lines push', () => {
    openedWith({ groupDepth: 2, viaGroup: true });
    const fixture = render(splitChild({
      kind: 'expense', amount: '-60', refunded_amount: '0',
      refunded_by: [entry({ id: 7, kind: 'income', amount: '-100', group: SPLIT })],
      settled_by: [],
      children: [entry({ id: 90, kind: 'fee', amount: '-5' })],
    }));
    const sibling = links(fixture).find(item => item.href === '/accounting/entries/7')!;
    expect(sibling.replaceUrl).toBe(true);
    expect(sibling.state).toEqual({ groupDepth: 2, viaGroup: true });
    const fee = links(fixture).find(item => item.href === '/accounting/entries/90')!;
    expect(fee.replaceUrl).toBe(false);
    expect(fee.state).toBeUndefined();
  });

  it('✕ on a child opened from a list-opened group view goes back past the group view (history not grown)', () => {
    openedWith({ groupDepth: 2, viaGroup: true });
    const router = TestBed.inject(Router);
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    const location = TestBed.inject(Location);
    const go = vi.spyOn(location, 'historyGo');
    const back = vi.spyOn(location, 'back');
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(splitChild());
    el(fixture).querySelector<HTMLButtonElement>('.dhead .close')!.click();
    expect(go).toHaveBeenCalledWith(-2);
    expect(back).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it('✕ on a child of a deep-linked group view goes to the parent list, never to the group view', () => {
    openedWith({ viaGroup: true });
    const router = TestBed.inject(Router);
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    const location = TestBed.inject(Location);
    const back = vi.spyOn(location, 'back');
    const go = vi.spyOn(location, 'historyGo');
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(splitChild());
    el(fixture).querySelector<HTMLButtonElement>('.dhead .close')!.click();
    expect(navigate).toHaveBeenCalledWith('/accounting');
    expect(back).not.toHaveBeenCalled();
    expect(go).not.toHaveBeenCalled();
  });

  it('✕ on a child on the calendar goes back past the group view (history not grown), not to the day by a new entry', () => {
    openedWith({ groupDepth: 2, viaGroup: true });
    const router = TestBed.inject(Router);
    Object.defineProperty(router, 'lastSuccessfulNavigation', { configurable: true, value: () => ({ previousNavigation: {} }) });
    const location = TestBed.inject(Location);
    const go = vi.spyOn(location, 'historyGo').mockImplementation(() => undefined);
    const back = vi.spyOn(location, 'back');
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    query = convertToParamMap({ month: '2026-10', day: '2026-10-22' });
    const fixture = render(splitChild());
    el(fixture).querySelector<HTMLButtonElement>('.dhead .close')!.click();
    expect(go).toHaveBeenCalledExactlyOnceWith(-2);
    expect(navigate).not.toHaveBeenCalled();
    expect(back).not.toHaveBeenCalled();
  });

  it('✕ on a child of a group view opened from the reminder centre returns there', () => {
    openedWith({ closeTo: 'reminders', groupDepth: 2, viaGroup: true });
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigateByUrl').mockResolvedValue(true);
    const fixture = render(splitChild());
    el(fixture).querySelector<HTMLButtonElement>('.dhead .close')!.click();
    expect(navigate).toHaveBeenCalledWith('/accounting/reminders');
  });

  it('keeps a locked split member uneditable', () => {
    const fixture = render(splitChild({ locked: true }));
    expect(fixture.componentInstance.canEdit()).toBe(false);
    expect(el(fixture).querySelector('.group-back')).not.toBeNull();
  });

  it('mounts the einvoice card and reloads on changed', () => {
    const fixture = render(detail({ id: 42, einvoice: {
      id: 7, number: 'AB-12345678', issue_date: '2026-10-03', seller_name: '範例超市', total_amount: '230',
      linked_by: 'auto', linked_to: 'entry', items: [],
    } }));
    expect(el(fixture).querySelector('app-entry-einvoice-card')).not.toBeNull();
    (el(fixture).querySelector('app-entry-einvoice-card .einv-more') as HTMLButtonElement).click();
    fixture.detectChanges();
    const unlink = [...el(fixture).querySelectorAll('app-entry-einvoice-card .einv-menu button')].find((b) => b.textContent?.includes('解除連結')) as HTMLButtonElement;
    unlink.click();
    http.expectOne('/api/accounting/einvoices/7/unlink').flush({ id: 7, state: 'unmatched' });
    http.expectOne((r) => r.url === '/api/accounting/entries/42').flush(detail({ id: 42 }));
  });

  describe('settling across currencies', () => {
    const ACCOUNTS_X = [
      { id: 3, name: '玉山 UNI', currency: 'TWD', is_archived: false },
      { id: 21, name: 'Wise 美元', currency: 'USD', is_archived: false },
      { id: 7, name: '錢包', currency: 'TWD', is_archived: false },
      { id: 22, name: '舊美元', currency: 'USD', is_archived: true },
    ] as unknown as LedgerAccount[];
    const USD_DEBT = detail({
      id: 42, kind: 'receivable', amount: '-20.0000', currency: 'USD', name: '代墊 機票', counterparty: 'Alan',
      open_amount: '20.0000', is_settled: false, account_id: 21,
    });
    const TWD_DEBT = detail({
      id: 42, kind: 'receivable', amount: '-640.0000', currency: 'TWD', name: '代墊 晚餐', counterparty: 'Alan',
      open_amount: '640.0000', is_settled: false,
    });

    function field(fixture: ComponentFixture<EntryDetailComponent>, selector: string, value: string): void {
      const input = el(fixture).querySelector<HTMLInputElement>(selector)!;
      input.value = value;
      input.dispatchEvent(new Event('input'));
      fixture.detectChanges();
    }

    function pick(fixture: ComponentFixture<EntryDetailComponent>, id: number): void {
      const select = el(fixture).querySelector<HTMLSelectElement>('.form-account')!;
      select.value = String(id);
      select.dispatchEvent(new Event('change'));
      fixture.detectChanges();
    }

    function open(body: EntryDetail, accountId?: number): ComponentFixture<EntryDetailComponent> {
      const fixture = render(body, ACCOUNTS_X);
      el(fixture).querySelector<HTMLButtonElement>('.action-settle')!.click();
      fixture.detectChanges();
      if (accountId !== undefined) {
        pick(fixture, accountId);
      }
      return fixture;
    }

    function submit(fixture: ComponentFixture<EntryDetailComponent>): void {
      el(fixture).querySelector<HTMLButtonElement>('.form-submit')!.click();
      fixture.detectChanges();
    }

    function posted(): Record<string, unknown> {
      const req = http.expectOne('/api/accounting/entries/42/settle');
      const body = req.request.body as Record<string, unknown>;
      req.flush({});
      http.expectOne('/api/accounting/entries/42').flush({});
      return body;
    }

    function error(fixture: ComponentFixture<EntryDetailComponent>): string | undefined {
      return el(fixture).querySelector('.form-error')?.textContent?.trim();
    }

    function value(fixture: ComponentFixture<EntryDetailComponent>, selector: string): string {
      return el(fixture).querySelector<HTMLInputElement>(selector)!.value;
    }

    it('opens cross-currency when the debt account is archived and only foreign accounts remain', () => {
      const accounts = [
        { id: 21, name: 'Wise 美元', currency: 'USD', is_archived: true },
        { id: 3, name: '玉山 UNI', currency: 'TWD', is_archived: false },
      ] as unknown as LedgerAccount[];
      const fixture = render(USD_DEBT, accounts);
      el(fixture).querySelector<HTMLButtonElement>('.action-settle')!.click();
      fixture.detectChanges();
      expect(value(fixture, '.form-original')).toBe('20');
      expect(value(fixture, '.form-amount')).toBe('');
    });

    it('keeps a typed 金額 when switching between same-currency accounts on settle', () => {
      const fixture = open(TWD_DEBT);
      field(fixture, '.form-amount', '123');
      pick(fixture, 7);
      expect(value(fixture, '.form-amount')).toBe('123');
    });

    it('keeps a typed 金額 when switching accounts on the refund panel', () => {
      const fixture = render(detail({ id: 42, amount: '-500.0000', name: '外套' }), ACCOUNTS_X);
      el(fixture).querySelector<HTMLButtonElement>('.action-refund')!.click();
      fixture.detectChanges();
      field(fixture, '.form-amount', '123');
      pick(fixture, 7);
      expect(value(fixture, '.form-amount')).toBe('123');
    });

    it('keeps 抵銷 but clears 金額 when switching foreign to foreign', () => {
      const accounts = [
        ...ACCOUNTS_X,
        { id: 23, name: '日幣現金', currency: 'JPY', is_archived: false },
      ] as unknown as LedgerAccount[];
      const fixture = render(TWD_DEBT, accounts);
      el(fixture).querySelector<HTMLButtonElement>('.action-settle')!.click();
      fixture.detectChanges();
      pick(fixture, 21);
      field(fixture, '.form-amount', '20');
      field(fixture, '.form-original', '300');
      pick(fixture, 23);
      expect(value(fixture, '.form-amount')).toBe('');
      expect(value(fixture, '.form-original')).toBe('300');
    });

    it('lists the entry currency first, then the other accounts with their code', () => {
      const fixture = open(USD_DEBT);
      const options = Array.from(el(fixture).querySelectorAll('.form-account option')).map(o => o.textContent?.trim());
      expect(options).toEqual(['Wise 美元', '玉山 UNI (TWD)', '錢包 (TWD)']);
    });

    it('lists TWD accounts first for a TWD debt', () => {
      const fixture = open(TWD_DEBT);
      expect(Array.from(el(fixture).querySelectorAll('.form-account option')).map(o => o.textContent?.trim())).toEqual(['玉山 UNI', '錢包', 'Wise 美元 (USD)']);
    });

    it('keeps the refund panel on same-currency accounts, without original_amount', () => {
      const fixture = render(detail({ id: 42, amount: '-500.0000', name: '外套' }), ACCOUNTS_X);
      el(fixture).querySelector<HTMLButtonElement>('.action-refund')!.click();
      fixture.detectChanges();
      expect(Array.from(el(fixture).querySelectorAll('.form-account option')).map(o => o.textContent?.trim())).toEqual(['玉山 UNI', '錢包']);
      field(fixture, '.form-amount', '300');
      submit(fixture);
      const req = http.expectOne('/api/accounting/entries/42/refund');
      expect('original_amount' in (req.request.body as object)).toBe(false);
      req.flush({});
      http.expectOne('/api/accounting/entries/42').flush({});
    });

    it('collects a USD debt into a TWD account: 抵銷 prefilled, conversion line, original_amount sent', () => {
      const fixture = open(USD_DEBT, 3);
      expect(value(fixture, '.form-original')).toBe('20');
      expect(value(fixture, '.form-amount')).toBe('');
      expect(el(fixture).querySelector('.inline-form')!.textContent).toContain('收到金額');
      expect(el(fixture).querySelector('.inline-form')!.textContent).toContain('抵銷 USD');
      field(fixture, '.form-amount', '640');
      expect(el(fixture).querySelector('.form-conversion')?.textContent?.trim()).toBe('US$20.00 × 32 = $640');
      submit(fixture);
      expect(posted()).toMatchObject({ account_id: 3, amount: '640', original_amount: '20' });
    });

    it('labels the first amount 付出金額 on a payable', () => {
      const fixture = open({ ...USD_DEBT, kind: 'payable' } as EntryDetail, 3);
      expect(el(fixture).querySelector('.inline-form')!.textContent).toContain('付出金額');
    });

    it('refuses 抵銷 above the open amount and an empty 金額', () => {
      const fixture = open(USD_DEBT, 3);
      field(fixture, '.form-amount', '640');
      field(fixture, '.form-original', '21');
      submit(fixture);
      expect(error(fixture)).toBe('金額不可超過 US$20');
      field(fixture, '.form-original', '20');
      field(fixture, '.form-amount', '');
      submit(fixture);
      expect(error(fixture)).toBe('請輸入金額');
      http.expectNone('/api/accounting/entries/42/settle');
    });

    it('clears 金額 when switching to a foreign account and restores it (without 抵銷) when switching back', () => {
      const fixture = open(TWD_DEBT);
      expect(value(fixture, '.form-amount')).toBe('640');
      expect(el(fixture).querySelector('.form-original')).toBeNull();
      pick(fixture, 21);
      expect(value(fixture, '.form-amount')).toBe('');
      expect(value(fixture, '.form-original')).toBe('640');
      field(fixture, '.form-original', '300');
      pick(fixture, 7);
      expect(el(fixture).querySelector('.form-original')).toBeNull();
      expect(value(fixture, '.form-amount')).toBe('640');
      submit(fixture);
      const body = posted();
      expect(body).toMatchObject({ account_id: 7, amount: '640' });
      expect('original_amount' in body).toBe(false);
    });

    it('serializes 金額 in the account currency (USD keeps cents) for a TWD debt', () => {
      const fixture = open(TWD_DEBT, 21);
      field(fixture, '.form-amount', '20.5');
      submit(fixture);
      expect(posted()).toMatchObject({ account_id: 21, amount: '20.5', original_amount: '640' });
    });

    it('keeps the ledger precision of 抵銷', () => {
      const body = { ...USD_DEBT, amount: '-20.0001', open_amount: '20.0001' } as EntryDetail;
      const fixture = open(body, 3);
      expect(value(fixture, '.form-original')).toBe('20.0001');
      field(fixture, '.form-amount', '640');
      field(fixture, '.form-original', '20.0002');
      submit(fixture);
      expect(error(fixture)).toContain('金額不可超過');
      http.expectNone('/api/accounting/entries/42/settle');
      field(fixture, '.form-original', '20.0001');
      submit(fixture);
      expect(posted()).toMatchObject({ amount: '640', original_amount: '20.0001' });
    });

    it('sends a partial 抵銷 as typed', () => {
      const fixture = open({ ...USD_DEBT, amount: '-20.0001', open_amount: '20.0001' } as EntryDetail, 3);
      field(fixture, '.form-amount', '320');
      field(fixture, '.form-original', '10');
      submit(fixture);
      expect(posted()).toMatchObject({ amount: '320', original_amount: '10' });
    });

    it('handles a remainder below one display unit and bad 抵銷 input', () => {
      const fixture = open({ ...USD_DEBT, amount: '-0.0001', open_amount: '0.0001' } as EntryDetail, 3);
      expect(value(fixture, '.form-original')).toBe('0.0001');
      field(fixture, '.form-amount', '1');
      field(fixture, '.form-original', '');
      submit(fixture);
      expect(error(fixture)).toBe('請輸入金額');
      field(fixture, '.form-original', 'abc');
      submit(fixture);
      expect(error(fixture)).toBe('請輸入金額');
      http.expectNone('/api/accounting/entries/42/settle');
      field(fixture, '.form-original', '0.0001');
      submit(fixture);
      expect(posted()).toMatchObject({ amount: '1', original_amount: '0.0001' });
    });

    it('settles a 4-decimal debt above float precision exactly by default, and caps exactly', () => {
      const big = (open_amount: string) => ({ ...USD_DEBT, amount: `-${open_amount}`, open_amount }) as EntryDetail;
      let fixture = open(big('100000000000.0001'), 3);
      expect(value(fixture, '.form-original')).toBe('100000000000.0001');
      field(fixture, '.form-amount', '100000000000');
      submit(fixture);
      expect(posted()).toMatchObject({ original_amount: '100000000000.0001' });
      fixture.destroy();
      fixture = open(big('100000000000.0006'), 3);
      field(fixture, '.form-amount', '100000000000');
      submit(fixture);
      expect(posted()).toMatchObject({ original_amount: '100000000000.0006' });
      fixture.destroy();
      fixture = open(big('100000000000.0006'), 3);
      field(fixture, '.form-amount', '100000000000');
      field(fixture, '.form-original', '100000000000.0007');
      submit(fixture);
      expect(error(fixture)).toBe('金額不可超過 US$100000000000.0006');
      http.expectNone('/api/accounting/entries/42/settle');
    });

    it('rounds the previewed rate to the stored 10 decimals', () => {
      const body = { ...USD_DEBT, amount: '-1000', open_amount: '1000' } as EntryDetail;
      const fixture = open(body, 3);
      field(fixture, '.form-amount', '1000');
      field(fixture, '.form-original', '30');
      const line = el(fixture).querySelector('.form-conversion')?.textContent ?? '';
      expect(line).toContain('33.3333333333');
      expect(line).not.toContain('33.333333333333336');
    });

    it('shows a sub-cent remainder in the 抵銷 limit hint and error', () => {
      const fixture = open({ ...USD_DEBT, amount: '-0.0001', open_amount: '0.0001' } as EntryDetail, 3);
      expect(el(fixture).querySelector('.inline-form')!.textContent).toContain('上限 US$0.0001');
      field(fixture, '.form-amount', '1');
      field(fixture, '.form-original', '0.0002');
      submit(fixture);
      expect(error(fixture)).toBe('金額不可超過 US$0.0001');
    });

    it('keeps the 抵銷 limit hint plain for a whole remainder', () => {
      const fixture = open(USD_DEBT, 3);
      expect(el(fixture).querySelector('.inline-form')!.textContent).toContain('上限 US$20');
    });

    it('prefills a TWD remainder below one unit', () => {
      const fixture = open({ ...TWD_DEBT, amount: '-0.1', open_amount: '0.1' } as EntryDetail, 21);
      expect(value(fixture, '.form-original')).toBe('0.1');
      field(fixture, '.form-amount', '1');
      submit(fixture);
      expect(posted()).toMatchObject({ amount: '1', original_amount: '0.1' });
    });

    it('submits on ⏎ from the 抵銷 field', () => {
      const fixture = open(USD_DEBT, 3);
      field(fixture, '.form-amount', '640');
      const enter = key(el(fixture).querySelector('.form-original')!, { key: 'Enter' });
      expect(enter.defaultPrevented).toBe(true);
      expect(posted()).toMatchObject({ original_amount: '20' });
    });

    it('closes only the inline form on Esc from the 抵銷 field', () => {
      const fixture = open(USD_DEBT, 3);
      const esc = key(el(fixture).querySelector('.form-original')!, { key: 'Escape' });
      fixture.detectChanges();
      expect(esc.defaultPrevented).toBe(true);
      expect(el(fixture).querySelector('.inline-form')).toBeNull();
    });
  });

  describe('the record of closing and reopening a debt (#401)', () => {
    const EVENTS = [
      { id: 1, action: 'close', actor: 'hermes', open_amount: '220.0000', currency: 'TWD', event_date: '2026-11-18', needs_review: false },
      { id: 2, action: 'reopen', actor: 'spa', open_amount: '220.0000', currency: 'TWD', event_date: '2026-11-19', needs_review: false },
      { id: 3, action: 'close', actor: 'hermes', open_amount: '220.0000', currency: 'TWD', event_date: '2026-11-20', needs_review: true },
    ];

    function lines(fixture: ComponentFixture<EntryDetailComponent>): (string | undefined)[] {
      return Array.from(el(fixture).querySelectorAll('.debt-events .debt-event')).map(node => node.textContent?.trim());
    }

    it('lists the events of the debt, oldest first, under the state line', () => {
      const fixture = render(detail({ ...RECEIVABLE, is_closed: true, open_amount: '0.0000', is_settled: true, debt_events: EVENTS }));

      expect(lines(fixture)).toEqual([
        '2026/11/18 標記結清 · Hermes · 當時剩餘 $220',
        '2026/11/19 重新開啟 · 網頁 · 回到剩餘 $220',
        '2026/11/20 標記結清 · Hermes · 當時剩餘 $220 · 待確認',
      ]);
      expect(el(fixture).querySelector('.open-state + .debt-events')).not.toBeNull();
    });

    it('keeps the record on a row that is no longer a debt (the reminders list still links to it)', () => {
      const fixture = render(detail({ id: 42, amount: '-420.0000', name: '外套', debt_events: [EVENTS[2]] }));

      expect(el(fixture).querySelector('.open-state')).toBeNull();
      expect(lines(fixture)).toEqual(['2026/11/20 標記結清 · Hermes · 當時剩餘 $220 · 待確認']);
    });

    it('shows no block for a debt without events or an answer without the field', () => {
      expect(el(render(detail({ ...RECEIVABLE, debt_events: [] }))).querySelector('.debt-events')).toBeNull();
      expect(el(render(RECEIVABLE)).querySelector('.debt-events')).toBeNull();
    });
  });

  describe('reopening and closing a debt (#391)', () => {
    const CLOSED = detail({ ...RECEIVABLE, is_closed: true, open_amount: '0.0000', is_settled: true });
    const LOAN = {
      definition_id: 3, name: '信貸 每月還款', status: 'active', posting_mode: 'auto', posted_count: 2, times: 36,
      next_due_date: null, next_amount: [], remaining: '220.0000', repaid: '200.0000', needs_check: false,
    };

    function buttons(fixture: ComponentFixture<EntryDetailComponent>): (string | undefined)[] {
      return Array.from(el(fixture).querySelectorAll('.debt-toggle')).map(b => b.textContent?.trim());
    }

    function openConfirm(fixture: ComponentFixture<EntryDetailComponent>, action: 'reopen' | 'close'): HTMLElement {
      el(fixture).querySelector<HTMLButtonElement>(`.debt-${action}`)!.click();
      fixture.detectChanges();
      return el(fixture).querySelector<HTMLElement>('.debt-confirm')!;
    }

    it('offers 重新開啟 on a closed debt and 標記結清 on an open one', () => {
      expect(buttons(render(CLOSED))).toEqual(['重新開啟']);
      expect(buttons(render(RECEIVABLE))).toEqual(['標記結清']);
    });

    it('offers neither on a debt its settlements cleared, a locked debt, a settlement row or a plain entry', () => {
      const settlement = detail({
        id: 42, kind: 'receivable', amount: '200.0000', is_settlement: true, settles: entry({ id: 40, kind: 'receivable' }),
      });
      const others = [
        detail({ ...RECEIVABLE, open_amount: '0.0000', is_settled: true }),
        detail({ ...CLOSED, locked: true }),
        detail({ ...RECEIVABLE, locked: true }),
        settlement,
        detail({ id: 42, amount: '-500.0000', name: '外套' }),
      ];
      for (const body of others) {
        expect(buttons(render(body)), JSON.stringify(body).slice(0, 80)).toEqual([]);
      }
    });

    it('does not offer 標記結清 while a live schedule repays the loan, and does once it is ended', () => {
      expect(buttons(render(detail({ ...RECEIVABLE, loan_schedule: LOAN })))).toEqual([]);
      expect(buttons(render(detail({ ...RECEIVABLE, loan_schedule: { ...LOAN, status: 'ended' } })))).toEqual(['標記結清']);
      // Reopening is never held back by a schedule.
      expect(buttons(render(detail({ ...CLOSED, loan_schedule: LOAN })))).toEqual(['重新開啟']);
    });

    it('says what reopening brings back, posts it and reloads the entry', () => {
      const fixture = render(CLOSED);
      const confirm = openConfirm(fixture, 'reopen');

      expect(confirm.getAttribute('role')).toBe('alertdialog');
      expect(confirm.textContent).toContain('重新開啟後，這筆會回到未結清：剩餘 $220。');
      confirm.querySelector<HTMLButtonElement>('.debt-confirm-go')!.click();

      const req = http.expectOne('/api/accounting/entries/42/reopen');
      expect(req.request.method).toBe('POST');
      req.flush({});
      http.expectOne('/api/accounting/entries/42').flush(RECEIVABLE);
      fixture.detectChanges();

      expect(el(fixture).querySelector('.debt-confirm')).toBeNull();
      expect(el(fixture).querySelector('.open-amount')?.textContent?.trim()).toBe('剩餘 $220');
      expect(buttons(fixture)).toEqual(['標記結清']);
    });

    it('says a fully collected debt stays settled after reopening', () => {
      const collected = detail({
        ...CLOSED,
        settled_by: [entry({ id: 50, kind: 'receivable', amount: '420.0000', name: '收款', account_name: '錢包' })],
      });

      const confirm = openConfirm(render(collected), 'reopen');

      expect(confirm.textContent).toContain('收款已收滿，重新開啟後仍是已結清；刪除收款後才會出現剩餘金額。');
      expect(confirm.textContent).not.toContain('回到未結清');
    });

    it('counts a closed debt without any collection as wholly open again', () => {
      const confirm = openConfirm(render(detail({ ...CLOSED, settled_by: [] })), 'reopen');

      expect(confirm.textContent).toContain('重新開啟後，這筆會回到未結清：剩餘 $420。');
    });

    it('says what closing takes out, posts it and reloads the entry', () => {
      const fixture = render(RECEIVABLE);
      const confirm = openConfirm(fixture, 'close');

      expect(confirm.textContent).toContain('剩餘 $220 不再列入未結清，會留下結清記錄；之後可以重新開啟。');
      confirm.querySelector<HTMLButtonElement>('.debt-confirm-go')!.click();

      const req = http.expectOne('/api/accounting/entries/42/close');
      expect(req.request.method).toBe('POST');
      req.flush({});
      http.expectOne('/api/accounting/entries/42').flush(CLOSED);
      fixture.detectChanges();

      expect(el(fixture).querySelector('.debt-confirm')).toBeNull();
      expect(el(fixture).querySelector('.settled')?.textContent?.trim()).toBe('已結清');
      expect(buttons(fixture)).toEqual(['重新開啟']);
    });

    it('keeps the confirm open and shows the refusal when the API refuses', () => {
      const fixture = render(RECEIVABLE);
      openConfirm(fixture, 'close').querySelector<HTMLButtonElement>('.debt-confirm-go')!.click();

      http.expectOne('/api/accounting/entries/42/close').flush(
        { detail: [{ loc: ['body', 'loan_schedule'], msg: '排程「信貸」還在還款: end the schedule before closing the debt' }] },
        { status: 422, statusText: 'Unprocessable Entity' },
      );
      fixture.detectChanges();

      const confirm = el(fixture).querySelector('.debt-confirm')!;
      expect(confirm.querySelector('.form-error')?.textContent).toContain('排程「信貸」還在還款');
      expect(confirm.querySelector<HTMLButtonElement>('.debt-confirm-go')!.disabled).toBe(false);
    });

    it('uses 還款 wording on a payable its repayments cleared', () => {
      const payable = detail({
        ...CLOSED, kind: 'payable', amount: '420.0000',
        settled_by: [entry({ id: 50, kind: 'payable', amount: '-420.0000', name: '還款', account_name: '錢包' })],
      });

      const confirm = openConfirm(render(payable), 'reopen');

      expect(confirm.textContent).toContain('還款已還清，重新開啟後仍是已結清；刪除還款後才會出現剩餘金額。');
      expect(confirm.textContent).not.toContain('收款');
    });

    it('moves focus into the confirm, and Esc closes it and returns focus to its button', async () => {
      const fixture = render(CLOSED);
      const opener = el(fixture).querySelector<HTMLButtonElement>('.debt-reopen')!;
      opener.focus();
      const confirm = openConfirm(fixture, 'reopen');
      await fixture.whenStable();

      // The panel sits below the related rows: focus brings it into view and keeps ⏎ off the opener.
      expect(document.activeElement).toBe(confirm.querySelector('.debt-cancel'));

      const esc = key(document.activeElement!, { key: 'Escape' });
      fixture.detectChanges();
      await fixture.whenStable();

      expect(esc.defaultPrevented).toBe(true);
      expect(el(fixture).querySelector('.debt-confirm')).toBeNull();
      expect(document.activeElement).toBe(el(fixture).querySelector('.debt-reopen'));
    });

    it('取消 closes the confirm without a request', () => {
      const fixture = render(CLOSED);
      const confirm = openConfirm(fixture, 'reopen');

      confirm.querySelector<HTMLButtonElement>('.debt-cancel')!.click();
      fixture.detectChanges();

      expect(el(fixture).querySelector('.debt-confirm')).toBeNull();
      http.expectNone('/api/accounting/entries/42/reopen');
    });
  });
  describe('the calendar drawer presentation (owner item 5)', () => {
    const MEAL = () => detail({
      id: 42, amount: '-180.0000', name: '午餐便當', merchant: '範例餐館', category: '餐飲/午餐', category_icon: '🍱',
      category_color: '#84dccf', entry_date: '2026-11-05', entry_time: '12:30:00',
    });
    const cells = (fixture: ComponentFixture<EntryDetailComponent>) =>
      Array.from(el(fixture).querySelectorAll('dl.dtable > div')).map(cell => [
        cell.querySelector('dt')?.textContent?.trim(), cell.querySelector('dd')?.textContent?.trim(),
      ]);

    /** `render`, then answers the invoice hint's picker read (the drawer asks once for an unlinked expense). */
    function renderDrawer(body: EntryDetail): ComponentFixture<EntryDetailComponent> {
      const fixture = render(body);
      http.match(r => r.url === '/api/accounting/einvoices/picker').forEach(req =>
        req.flush({ entry_eligible: true, group_id: null, group_eligible: false, invoices: [] }));
      fixture.detectChanges();
      return fixture;
    }

    function drawerOn(): CalendarPaneService {
      TestBed.inject(LayoutModeService).set('panes');
      TestBed.inject(AccountingOverviewService).calendar.set(true);
      const pane = TestBed.inject(CalendarPaneService);
      pane.commands.set({ stepEntry: vi.fn() } as unknown as CalendarCommands);
      return pane;
    }

    it('replaces the coloured head with a bar: step buttons, the hint and ✕', () => {
      const pane = drawerOn();
      const fixture = renderDrawer(MEAL());
      const root = el(fixture);
      expect(root.querySelector('.dhead')).toBeNull();
      expect(root.classList.contains('entry-detail--drawer')).toBe(true);
      const bar = root.querySelector('.drawer-bar')!;
      expect(bar.textContent).toContain('↑↓ 切換');
      bar.querySelector<HTMLButtonElement>('button[aria-label="上一筆"]')!.click();
      bar.querySelector<HTMLButtonElement>('button[aria-label="下一筆"]')!.click();
      const step = pane.commands()!.stepEntry as ReturnType<typeof vi.fn>;
      expect(step.mock.calls).toEqual([[-1], [1]]);
      const close = vi.spyOn(fixture.componentInstance, 'close').mockImplementation(() => undefined);
      bar.querySelector<HTMLButtonElement>('button[aria-label="關閉（Esc）"]')!.click();
      expect(close).toHaveBeenCalled();
    });

    it('a failed reload of the SAME entry keeps the record and the compact drawer, shows the banner, and the stylesheet gives it the drawer margins', () => {
      drawerOn();
      const fixture = renderDrawer(MEAL());
      const root = el(fixture);
      params.next(convertToParamMap({ id: '42' }));
      http.expectOne('/api/accounting/entries/42').flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(root.classList.contains('entry-detail--drawer')).toBe(true);
      expect(root.querySelector('.drawer-bar')).not.toBeNull();
      expect(root.querySelector('.page-load-error')).not.toBeNull();
      const css = readFileSync(join(process.cwd(), 'src/app/components/accounting/entry-detail/entry-detail.scss'), 'utf8');
      expect(css).toMatch(/:host\(\.entry-detail--drawer\) \.page-load-error \{ margin: 12px 14px 0; \}/);
    });

    it('marks its host compact (entry-detail--drawer) only once the entry has loaded: not while loading, not after a failed read', () => {
      drawerOn();
      const fixture = TestBed.createComponent(EntryDetailComponent);
      fixture.detectChanges();
      const root = el(fixture);
      expect(root.classList.contains('entry-detail--drawer')).toBe(false);
      expect(root.querySelector('.drawer-bar')).toBeNull();
      http.expectOne('/api/accounting/entries/42').flush('boom', { status: 500, statusText: 'Server Error' });
      http.expectOne(r => r.url === '/api/accounting/accounts').flush(ACCOUNTS);
      fixture.detectChanges();
      expect(root.querySelector('.page-load-error')).not.toBeNull();
      expect(root.classList.contains('entry-detail--drawer')).toBe(false);
      expect(root.querySelector('.drawer-bar')).toBeNull();
    });

    it('keeps the bar and its focused step button mounted while the next entry loads; a failed read drops the bar', () => {
      drawerOn();
      const fixture = renderDrawer(MEAL());
      const root = el(fixture);
      const next = root.querySelector<HTMLButtonElement>('.drawer-bar .step-next')!;
      next.focus();
      params.next(convertToParamMap({ id: '43' }));
      fixture.detectChanges();
      // Loading 43: no entry shown, but the same bar (and the same focused button) stays.
      expect(root.querySelector('.dcompact')).toBeNull();
      expect(root.querySelector('.drawer-foot')).toBeNull();
      expect(root.querySelector('.drawer-bar .step-next')).toBe(next);
      expect(document.activeElement).toBe(next);
      expect(root.classList.contains('entry-detail--drawer')).toBe(true);
      // A second step while 43 still loads keeps it too.
      params.next(convertToParamMap({ id: '44' }));
      fixture.detectChanges();
      expect(root.querySelector('.drawer-bar .step-next')).toBe(next);
      const stale = http.expectOne('/api/accounting/entries/43');
      http.expectOne('/api/accounting/entries/44').flush(detail({ ...MEAL(), id: 44 }));
      stale.flush(detail({ ...MEAL(), id: 43 }));
      fixture.detectChanges();
      http.match(r => r.url === '/api/accounting/einvoices/picker').forEach(req =>
        req.flush({ entry_eligible: true, group_id: null, group_eligible: false, invoices: [] }));
      fixture.detectChanges();
      expect(root.querySelector('.dcompact')).not.toBeNull();
      expect(document.activeElement).toBe(next);

      params.next(convertToParamMap({ id: '45' }));
      fixture.detectChanges();
      http.expectOne('/api/accounting/entries/45').flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(root.querySelector('.drawer-bar')).toBeNull();
      expect(root.querySelector('.page-load-error')).not.toBeNull();
      expect(root.classList.contains('entry-detail--drawer')).toBe(false);
    });

    it('brings the 刪除 confirm into view and focuses its 取消 when it opens in the drawer', async () => {
      drawerOn();
      const fixture = renderDrawer(MEAL());
      const scrolled: Element[] = [];
      // jsdom has no scrollIntoView, and specs share one jsdom per worker (the builder runs vitest with isolate: false):
      // put back exactly what was there. Assigning the inherited value back left an own `undefined` on HTMLElement that
      // hid every later Element.prototype stub in that worker (#440).
      const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
      HTMLElement.prototype.scrollIntoView = function (this: HTMLElement) {
        scrolled.push(this);
      };
      try {
        el(fixture).querySelector<HTMLButtonElement>('.drawer-foot .action-delete')!.click();
        fixture.detectChanges();
        await fixture.whenStable();
        const confirm = el(fixture).querySelector<HTMLElement>('.drawer-body .delete-confirm')!;
        expect(confirm).not.toBeNull();
        expect(document.activeElement).toBe(confirm.querySelector('.btnrow button'));
        expect(document.activeElement!.textContent!.trim()).toBe('取消');
        expect(scrolled).toContain(confirm);
      } finally {
        if (original) {
          Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', original);
        } else {
          delete (HTMLElement.prototype as { scrollIntoView?: unknown }).scrollIntoView;
        }
      }
    });

    it('shows one compact row: icon, name, kind · category path, total', () => {
      drawerOn();
      const fixture = renderDrawer(MEAL());
      const row = el(fixture).querySelector('.dcompact')!;
      expect(row.querySelector<HTMLElement>('.ico')!.style.background).not.toBe('');
      expect(text(row.querySelector('.detail-name'))).toBe('午餐便當');
      expect(text(row.querySelector('.dkind'))).toBe('支出 · 餐飲 › 午餐');
      expect(text(row.querySelector('.detail-total'))).toBe('−$180');
    });

    it('shows just the kind label when the entry has no category', () => {
      drawerOn();
      const fixture = renderDrawer(detail({ id: 42, amount: '-5.0000', name: '雜項', category: null }));
      expect(text(el(fixture).querySelector('.dkind'))).toBe('支出');
    });

    it('lists 帳戶, 商家, 日期 (M/D 週X, unpadded), 時間 and hides defaults', () => {
      drawerOn();
      const fixture = renderDrawer(MEAL());
      expect(cells(fixture)).toEqual([['帳戶', '玉山 UNI'], ['商家', '範例餐館'], ['日期', '11/5 週四'], ['時間', '12:30']]);
    });

    it('labels the second cell 對象 for a debt and adds 專案 / 交易類型 / 事件類型 only when set', () => {
      drawerOn();
      const fixture = renderDrawer(detail({ ...RECEIVABLE, id: 42, project: '旅行', entry_date: '2026-11-05' }));
      const rows = cells(fixture);
      expect(rows.map(([label]) => label)).toEqual(['帳戶', '對象', '日期', '時間', '專案', '交易類型']);
      expect(rows).toContainEqual(['專案', '旅行']);
      expect(rows).toContainEqual(['交易類型', '應收款項']);
    });

    it('never shrinks the drawer body\'s children, so long content scrolls instead of clipping the table (scss source)', async () => {
      const { readFileSync } = await import('node:fs');
      const { resolve } = await import('node:path');
      const scss = readFileSync(resolve(process.cwd(), 'src/app/components/accounting/entry-detail/entry-detail.scss'), 'utf8');
      const body = scss.slice(scss.indexOf('.drawer-body {'), scss.indexOf('.dcompact {'));
      expect(body).toMatch(/>\s*\*\s*\{\s*flex-shrink:\s*0;/);
    });

    it('pins .actions in .drawer-foot after the scrolling .drawer-body', () => {
      drawerOn();
      const fixture = renderDrawer(MEAL());
      const foot = el(fixture).querySelector('.drawer-foot')!;
      const body = el(fixture).querySelector('.drawer-body')!;
      expect(foot.querySelector('.actions')).not.toBeNull();
      expect(body.querySelector('.actions')).toBeNull();
      expect(body.nextElementSibling).toBe(foot);
    });

    it('renders every inline panel inside .drawer-body', () => {
      drawerOn();
      const fixture = renderDrawer(detail({ ...RECEIVABLE, id: 42, schedule: { definition_id: 3, instance_id: 1, kind: 'recurring', seq: 2, times: 12, name: '房租', posted_entry_ids: [42], is_partial: false, acted_by: 'auto' } }));
      const selectors: Record<string, string> = {
        settle: '.inline-form', refund: '.inline-form', delete: '.delete-confirm', reopen: '.debt-confirm', close: '.debt-confirm',
        scope: '.scope-choice', repost: '.repost-form',
      };
      for (const [panel, selector] of Object.entries(selectors)) {
        fixture.componentInstance.panel.set(panel as never);
        fixture.detectChanges();
        expect(el(fixture).querySelector(`.drawer-body ${selector}`), panel).not.toBeNull();
        expect(el(fixture).querySelector(`.drawer-foot ${selector}`), panel).toBeNull();
      }
    });

    it('keeps the group-back link, fee note, 入帳日 and 結清記錄 in the body', () => {
      drawerOn();
      const fixture = renderDrawer(splitChild({
        kind: 'expense', amount: '-60', posted_date: '2026-10-09', entry_date: '2026-10-01',
        children: [entry({ id: 44, kind: 'fee', amount: '-5' })],
        debt_events: [{ id: 1, action: 'close', actor: 'hermes', open_amount: '220.0000', currency: 'TWD', event_date: '2026-11-18', needs_review: false }],
      }));
      for (const selector of ['.group-back', '.fee-note', '.posted', '.debt-events']) {
        expect(el(fixture).querySelector(`.drawer-body ${selector}`), selector).not.toBeNull();
      }
    });

    it.each([
      ['sheet', false],
      ['phone', false],
      ['panes', false],
    ])('keeps the full detail in %s mode without the calendar (calendar=%s)', (mode, calendar) => {
      TestBed.inject(LayoutModeService).set(mode as 'sheet' | 'phone' | 'panes');
      TestBed.inject(AccountingOverviewService).calendar.set(calendar);
      const fixture = renderDrawer(MEAL());
      const root = el(fixture);
      expect(root.querySelector('.dhead')).not.toBeNull();
      expect(root.querySelector('.drawer-bar')).toBeNull();
      expect(root.querySelector('.drawer-body')).toBeNull();
      expect(root.classList.contains('entry-detail--drawer')).toBe(false);
      expect(root.querySelectorAll('.dgrid > div')).toHaveLength(7);
    });

    it('does not use the drawer presentation in the calendar below 1024 px', () => {
      TestBed.inject(LayoutModeService).set('sheet');
      TestBed.inject(AccountingOverviewService).calendar.set(true);
      const fixture = renderDrawer(MEAL());
      expect(el(fixture).querySelector('.dhead')).not.toBeNull();
    });
  });

  it('shows the notification bell in the header on phone only', () => {
    const layoutMode = TestBed.inject(LayoutModeService);
    layoutMode.set('phone');
    const fixture = render(RECEIVABLE);
    const root = fixture.nativeElement as HTMLElement;
    expect(root.querySelector('.dhead a.header-bell')).not.toBeNull();
    layoutMode.set('panes');
    fixture.detectChanges();
    expect(root.querySelector('a.header-bell')).toBeNull();
  });

});

describe('settledValue', () => {
  it('counts the amount of a same-currency row even when it carries original_amount', () => {
    expect(settledValue({ amount: '10', currency: 'USD', original_amount: '320', original_currency: 'TWD' }, 'USD')).toBe(10);
  });
});
