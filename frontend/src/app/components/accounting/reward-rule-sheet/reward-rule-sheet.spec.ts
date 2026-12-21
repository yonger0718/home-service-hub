import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { CategoryNode, LedgerAccount, Project, RewardRule } from '../../../models/accounting.model';
import { makeCategory } from '../testing/fixtures';
import { pullGrab } from '../sheet-pull.testing';
import { RewardRuleSheetComponent } from './reward-rule-sheet';

const BASE = '/api/accounting/accounts/11/reward-rules';

function rule(fields: Partial<RewardRule>): RewardRule {
  return {
    id: 0, account_id: 11, name: '', method: 'percent', rate: null, fixed_amount: null, unit_spend: null, unit_reward: null, window: 'statement_cycle',
    posting: 'after_window', delay_days: 0, post_month_offset: 0, post_day: 1, spend_rounding: 'keep', txn_rounding: 'keep',
    total_rounding: 'keep', total_cap: null, shared_cap_id: null, is_basic: false, excluded_category_ids: [], reward_account_id: null,
    reward_project_id: null, starts_on: null, ends_on: null, is_enabled: true, description: null, sort_order: 0,
    moze_id: null, ...fields,
  };
}

const ACCOUNTS = [
  { id: 11, name: '華航卡', is_archived: false, is_credit: true },
  { id: 20, name: '華航哩程', is_archived: false, is_credit: false },
  { id: 21, name: '舊點數', is_archived: true, is_credit: false },
] as unknown as LedgerAccount[];

const PROJECTS = [{ id: 5, name: '旅行', is_archived: false, sort_order: 0, moze_id: null }] as Project[];

const BASIC = rule({
  id: 1, name: '一般', rate: '1.0000', posting: 'after_window', post_month_offset: 1, post_day: 15,
  txn_rounding: 'floor', total_cap: '300.0000', shared_cap_id: 'cap-a', is_basic: true, starts_on: '2026-01-01',
});
const DINING = rule({ id: 2, name: '餐飲', rate: '5.2000', shared_cap_id: 'cap-a', sort_order: 1 });
const OVERSEAS = rule({ id: 3, name: '海外', method: 'fixed', fixed_amount: '50.0000', sort_order: 2 });

describe('RewardRuleSheetComponent', () => {
  let http: HttpTestingController;

  afterEach(() => {
    http.verify();
    document.body.innerHTML = '';
  });

  function render(
    current: RewardRule | null,
    siblings: RewardRule[] = [],
    startDelete = false,
    currency = 'TWD',
    categories: { expense?: CategoryNode[]; receivable?: CategoryNode[]; fail?: boolean; hold?: boolean } = {},
  ) {
    TestBed.configureTestingModule({
      imports: [RewardRuleSheetComponent],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    http = TestBed.inject(HttpTestingController);
    const fixture = TestBed.createComponent(RewardRuleSheetComponent);
    fixture.componentRef.setInput('accountId', 11);
    fixture.componentRef.setInput('currency', currency);
    fixture.componentRef.setInput('rule', current);
    if (startDelete) {
      fixture.componentRef.setInput('startDelete', true);
    }
    fixture.componentRef.setInput('siblings', siblings);
    fixture.componentRef.setInput('accounts', ACCOUNTS);
    fixture.componentRef.setInput('projects', PROJECTS);
    document.body.appendChild(fixture.nativeElement);
    fixture.detectChanges();
    const expReq = http.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'expense');
    const recReq = http.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'receivable');
    if (categories.fail) {
      // The two reads are one forkJoin: the first failure cancels the other request.
      expReq.flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
      expect(recReq.cancelled).toBe(true);
    } else if (categories.hold) {
      // left unanswered: the test answers them itself
    } else {
      expReq.flush(categories.expense ?? []);
      recReq.flush(categories.receivable ?? []);
    }
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const q = <T extends HTMLElement>(selector: string) => el.querySelector(selector) as T | null;
    const type = (selector: string, text: string) => {
      const input = q<HTMLInputElement>(selector)!;
      input.value = text;
      input.dispatchEvent(new Event('input'));
      fixture.detectChanges();
    };
    const pick = (selector: string, value: string) => {
      const select = q<HTMLSelectElement>(selector)!;
      select.value = value;
      select.dispatchEvent(new Event('change'));
      fixture.detectChanges();
    };
    const click = (selector: string) => {
      q<HTMLButtonElement>(selector)!.click();
      fixture.detectChanges();
    };
    const saved = vi.fn();
    const deleted = vi.fn();
    const closed = vi.fn();
    fixture.componentInstance.saved.subscribe(saved);
    fixture.componentInstance.deleted.subscribe(deleted);
    fixture.componentInstance.closed.subscribe(closed);
    return { expReq, recReq, fixture, el, q, type, pick, click, saved, deleted, closed };
  }

  it('(a) creates a rule without share_cap_with or sort_order and emits saved', () => {
    const { el, q, type, click, saved } = render(null, [DINING]);

    expect(Array.from(el.querySelectorAll('fieldset > legend')).map(l => l.textContent?.trim()))
      .toEqual(['基本', '入帳', '上限', '期間']);
    expect(el.querySelector('.sheet')!.contains(document.activeElement)).toBe(true);
    expect(document.activeElement).toBe(q('.rule-name'));
    const accountOptions = Array.from(q<HTMLSelectElement>('.rule-reward-account')!.options).map(o => o.textContent?.trim());
    expect(accountOptions).toEqual(['華航卡', '華航哩程']);
    expect(q<HTMLSelectElement>('.rule-reward-account')!.value).toBe('11');
    expect(Array.from(q<HTMLSelectElement>('.rule-project')!.options).map(o => o.textContent?.trim())).toEqual(['無', '旅行']);
    expect(q('.rule-delete')).toBeNull();

    type('.rule-name', ' 一般 ');
    type('.rule-rate', '1.5');
    type('.rule-cap', '');
    click('.sheet-confirm');

    const req = http.expectOne(BASE);
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual({
      name: '一般', method: 'percent', rate: '1.5', fixed_amount: null, unit_spend: null, unit_reward: null, window: 'statement_cycle', posting: 'after_window', delay_days: 0,
      post_month_offset: 0, post_day: 1, spend_rounding: 'keep', txn_rounding: 'keep', total_rounding: 'keep', total_cap: null,
      is_basic: false, excluded_category_ids: [], reward_account_id: 11, reward_project_id: null, starts_on: null, ends_on: null,
      is_enabled: true, description: null,
    });
    expect('share_cap_with' in req.request.body).toBe(false);
    expect('sort_order' in req.request.body).toBe(false);
    const created = rule({ id: 9, name: '一般', rate: '1.5000' });
    req.flush(created);
    expect(saved).toHaveBeenCalledWith(created);
  });

  it('(b) preloads an edit and toggles the dependent posting fields', () => {
    const { q, pick, type, click } = render(BASIC, [DINING, OVERSEAS]);

    expect(q<HTMLInputElement>('.rule-name')!.value).toBe('一般');
    expect(q<HTMLSelectElement>('.rule-method')!.value).toBe('percent');
    expect(q<HTMLInputElement>('.rule-rate')!.value).toBe('1');
    expect(q('.rule-fixed')).toBeNull();
    expect(q<HTMLInputElement>('.rule-offset')!.value).toBe('1');
    expect(q<HTMLInputElement>('.rule-day')!.value).toBe('15');
    expect(q('.rule-delay')).toBeNull();
    expect(q<HTMLSelectElement>('.rule-txn-rounding')!.value).toBe('floor');
    expect(q<HTMLInputElement>('.rule-cap')!.value).toBe('300');
    expect(q<HTMLSelectElement>('.rule-share')!.value).toBe('2');
    expect(q('.rule-basic')!.getAttribute('aria-checked')).toBe('true');
    expect(q<HTMLSelectElement>('.rule-reward-account')!.value).toBe('11');
    expect(q<HTMLInputElement>('.rule-starts')!.value).toBe('2026-01-01');
    expect(q('.rule-enabled')!.getAttribute('aria-checked')).toBe('true');

    pick('.rule-posting', 'after_transaction');
    expect(q('.rule-offset')).toBeNull();
    expect(q('.rule-day')).toBeNull();
    type('.rule-delay', '3');
    click('.sheet-confirm');

    const req = http.expectOne(`${BASE}/1`);
    expect(req.request.method).toBe('PUT');
    expect(req.request.body).toMatchObject({
      posting: 'after_transaction', delay_days: 3, post_month_offset: 0, post_day: 1, rate: '1', total_cap: '300',
      is_basic: true, reward_account_id: 11, starts_on: '2026-01-01',
    });
    expect('share_cap_with' in req.request.body).toBe(false);
    req.flush(BASIC);
  });

  it('(c) sends the picked sibling, and none when leaving an existing cap', () => {
    const first = render(OVERSEAS, [BASIC, DINING]);
    expect(first.q<HTMLSelectElement>('.rule-share')!.value).toBe('');
    first.pick('.rule-share', '2');
    first.click('.sheet-confirm');
    const join = http.expectOne(`${BASE}/3`);
    expect(join.request.body.share_cap_with).toBe(2);
    expect(join.request.body).toMatchObject({ method: 'fixed', rate: null, fixed_amount: '50' });
    join.flush(OVERSEAS);
    TestBed.resetTestingModule();
    document.body.innerHTML = '';

    const second = render(BASIC, [DINING, OVERSEAS]);
    second.pick('.rule-share', '');
    second.click('.sheet-confirm');
    const leave = http.expectOne(`${BASE}/1`);
    expect(leave.request.body.share_cap_with).toBe('none');
    leave.flush(BASIC);
  });

  it('(d) renders a 422 under its field and validates locally first', () => {
    const { fixture, el, q, type, click, saved } = render(null);

    click('.sheet-confirm');
    expect(q('small.err[data-field="name"]')?.textContent?.trim()).toBe('請輸入名稱');
    expect(q('small.err[data-field="rate"]')?.textContent?.trim()).toBe('比例須大於 0 且不超過 100');
    type('.rule-name', '一般');
    type('.rule-rate', '120');
    click('.sheet-confirm');
    expect(q('small.err[data-field="name"]')).toBeNull();
    expect(q('small.err[data-field="rate"]')).not.toBeNull();
    type('.rule-rate', '1.5');
    type('.rule-starts', '2026-05-01');
    type('.rule-ends', '2026-04-30');
    click('.sheet-confirm');
    expect(q('small.err[data-field="ends_on"]')?.textContent?.trim()).toBe('迄日不可早於起日');
    http.expectNone(BASE);

    type('.rule-ends', '');
    click('.sheet-confirm');
    http.expectOne(BASE).flush(
      { detail: [{ loc: ['body', 'rate'], msg: '最多 4 位小數', type: 'value_error' }] },
      { status: 422, statusText: 'Unprocessable Entity' },
    );
    fixture.detectChanges();
    expect(el.querySelector('small.err[data-field="rate"]')?.textContent?.trim()).toBe('最多 4 位小數');
    expect(saved).not.toHaveBeenCalled();
  });

  it('(d2) refuses non-integer 月 / 日 / 天 locally, only for the visible fields', () => {
    const { q, type, pick, click } = render(OVERSEAS);

    expect(q('.rule-fixed')?.getAttribute('aria-label')).toBe('固定金額');
    type('.rule-offset', '1.5');
    type('.rule-day', 'abc');
    click('.sheet-confirm');
    expect(q('small.err[data-field="post_month_offset"]')?.textContent?.trim()).toBe('請輸入整數');
    expect(q('small.err[data-field="post_day"]')?.textContent?.trim()).toBe('請輸入整數');
    http.expectNone(`${BASE}/3`);

    pick('.rule-posting', 'after_transaction');
    type('.rule-delay', '');
    click('.sheet-confirm');
    expect(q('small.err[data-field="post_month_offset"]')).toBeNull();
    expect(q('small.err[data-field="post_day"]')).toBeNull();
    expect(q('small.err[data-field="delay_days"]')?.textContent?.trim()).toBe('請輸入整數');
    http.expectNone(`${BASE}/3`);

    type('.rule-delay', ' 7 ');
    click('.sheet-confirm');
    const req = http.expectOne(`${BASE}/3`);
    expect(req.request.body).toMatchObject({ posting: 'after_transaction', delay_days: 7, post_month_offset: 0, post_day: 1 });
    req.flush(OVERSEAS);
  });

  it('(e) names the sibling of a 409 basic_rule_overlap', () => {
    const { fixture, q, click, saved } = render(rule({ id: 4, name: '新基本', rate: '0.5000', is_basic: true }), [BASIC]);

    click('.sheet-confirm');
    http.expectOne(`${BASE}/4`).flush(
      { code: 409, message: 'basic_rule_overlap: rule 1', trace_id: 't' },
      { status: 409, statusText: 'Conflict' },
    );
    fixture.detectChanges();
    expect(q('.rule-message span')?.textContent?.trim()).toBe('與「一般」的基本回饋期間重疊');
    expect(q('.rule-disable')).toBeNull();
    expect(saved).not.toHaveBeenCalled();
  });

  it('words an accrual-only rule_referenced without 0 counts (#294)', () => {
    const { fixture, q, click } = render(BASIC, [DINING]);
    click('.rule-delete');
    click('.rule-delete');
    http.expectOne(`${BASE}/1`).flush(
      { code: 409, message: 'rule_referenced: {"entries": 0, "rewards": 0, "accruals": 4}', trace_id: 't' },
      { status: 409, statusText: 'Conflict' },
    );
    fixture.detectChanges();
    expect(q('.rule-message span')?.textContent?.trim()).toBe('此規則已有 4 筆預估回饋引用，改為停用？');
  });

  it('(f) offers 停用 when delete hits rule_referenced', () => {
    const { fixture, q, click, saved, deleted } = render(BASIC, [DINING]);

    click('.rule-delete');
    expect(q('.rule-delete')?.textContent?.trim()).toBe('確定刪除？');
    http.expectNone(`${BASE}/1`);
    click('.rule-delete');
    const del = http.expectOne(`${BASE}/1`);
    expect(del.request.method).toBe('DELETE');
    del.flush(
      { code: 409, message: 'rule_referenced: {"entries": 3, "rewards": 2}', trace_id: 't' },
      { status: 409, statusText: 'Conflict' },
    );
    fixture.detectChanges();
    expect(q('.rule-message span')?.textContent?.trim()).toBe('此規則已有 3 筆交易 / 2 筆回饋引用，改為停用？');
    expect(q('.rule-disable')?.textContent?.trim()).toBe('停用');
    expect(deleted).not.toHaveBeenCalled();

    click('.rule-disable');
    const put = http.expectOne(`${BASE}/1`);
    expect(put.request.method).toBe('PUT');
    expect(put.request.body).toEqual({
      name: '一般', method: 'percent', rate: '1', fixed_amount: null, unit_spend: null, unit_reward: null, window: 'statement_cycle', posting: 'after_window', delay_days: 0,
      post_month_offset: 1, post_day: 15, spend_rounding: 'keep', txn_rounding: 'floor', total_rounding: 'keep', total_cap: '300',
      is_basic: true, excluded_category_ids: [], reward_account_id: null, reward_project_id: null, starts_on: '2026-01-01', ends_on: null,
      is_enabled: false, description: null,
    });
    const disabled = { ...BASIC, is_enabled: false };
    put.flush(disabled);
    expect(saved).toHaveBeenCalledWith(disabled);
  });

  it('per_unit shows unit_spend, unit_reward and spend_rounding only for per_unit and submits them', () => {
    const { q, pick, type, click, fixture } = render(null);
    expect(q('.rule-unit-spend')).toBeNull();
    expect(q('.rule-unit-reward')).toBeNull();
    expect(q('.rule-spend-rounding')).toBeNull();
    pick('.rule-method', 'per_unit');
    expect(q('.rule-unit-spend')).not.toBeNull();
    expect(q('.rule-unit-reward')).not.toBeNull();
    expect(q('.rule-spend-rounding')).not.toBeNull();
    expect(q('.rule-rate')).toBeNull();
    expect(q('.rule-fixed')).toBeNull();
    type('.rule-name', '測試卡點數');
    type('.rule-unit-spend', '1');
    type('.rule-unit-reward', '3');
    pick('.rule-spend-rounding', 'round');
    click('.sheet-confirm');
    const req = http.expectOne(BASE);
    expect(req.request.body).toMatchObject({
      method: 'per_unit', unit_spend: '1', unit_reward: '3', spend_rounding: 'round', rate: null, fixed_amount: null,
    });
    req.flush(rule({ id: 9, method: 'per_unit', unit_spend: '1.0000', unit_reward: '3.0000', spend_rounding: 'round' }));
    fixture.detectChanges();
  });

  it('per_unit method option and spend row prefix use the card currency symbol', () => {
    const twd = render(null, [], false, 'TWD');
    expect(twd.q<HTMLOptionElement>('.rule-method option[value="per_unit"]')?.textContent?.trim()).toBe('每 NT$X 一單位');
    twd.pick('.rule-method', 'per_unit');
    expect(twd.q('.rule-unit-spend')?.parentElement?.textContent?.trim()).toBe('NT$一單位');
    TestBed.resetTestingModule();
    document.body.innerHTML = '';

    const usdSibling = rule({
      id: 7, name: '美卡點數', method: 'per_unit', unit_spend: '1.0000', unit_reward: '3.0000', spend_rounding: 'round',
    });
    const usd = render(null, [usdSibling], false, 'USD');
    expect(usd.q<HTMLOptionElement>('.rule-method option[value="per_unit"]')?.textContent?.trim()).toBe('每 US$X 一單位');
    usd.pick('.rule-method', 'per_unit');
    expect(usd.q('.rule-unit-spend')?.parentElement?.textContent?.trim()).toBe('US$一單位');
    expect(Array.from(usd.q<HTMLSelectElement>('.rule-share')!.options).map(o => o.textContent?.trim()))
      .toContain('美卡點數 (每 US$1 給 3 單位（消費四捨五入）)');
  });

  it('per_unit preloads unit_reward and spend_rounding and marks the sheet dirty when edited', () => {
    const existing = rule({
      id: 8, name: '點數加倍', method: 'per_unit', unit_spend: '1.0000', unit_reward: '3.0000', spend_rounding: 'round',
    });
    const first = render(existing);
    expect(first.q<HTMLInputElement>('.rule-unit-reward')!.value).toBe('3');
    expect(first.q<HTMLSelectElement>('.rule-spend-rounding')!.value).toBe('round');
    expect(first.fixture.componentInstance.isDirty()).toBe(false);
    first.type('.rule-unit-reward', '5');
    expect(first.fixture.componentInstance.isDirty()).toBe(true);
    TestBed.resetTestingModule();
    document.body.innerHTML = '';

    const second = render(existing);
    expect(second.fixture.componentInstance.isDirty()).toBe(false);
    second.pick('.rule-spend-rounding', 'floor');
    expect(second.fixture.componentInstance.isDirty()).toBe(true);
  });

  it('per_unit validates unit_reward locally, renders 422 on its row, and other methods send null / keep', () => {
    const { fixture, q, pick, type, click } = render(null);
    pick('.rule-method', 'per_unit');
    type('.rule-name', '測試卡點數');
    click('.sheet-confirm');
    expect(q('[data-field="unit_spend"]')).not.toBeNull();

    type('.rule-unit-spend', '1');
    type('.rule-unit-reward', '0');
    click('.sheet-confirm');
    expect(q('small.err[data-field="unit_reward"]')?.textContent?.trim()).toBe('請輸入大於 0 的數字');
    http.expectNone(BASE);

    type('.rule-unit-reward', 'abc');
    click('.sheet-confirm');
    expect(q('small.err[data-field="unit_reward"]')?.textContent?.trim()).toBe('請輸入大於 0 的數字');
    http.expectNone(BASE);

    type('.rule-unit-reward', '3');
    pick('.rule-spend-rounding', 'round');
    click('.sheet-confirm');
    http.expectOne(BASE).flush(
      { detail: [{ loc: ['body', 'unit_reward'], msg: '最多 4 位小數', type: 'value_error' }] },
      { status: 422, statusText: 'Unprocessable Entity' },
    );
    fixture.detectChanges();
    expect(q('small.err[data-field="unit_reward"]')?.textContent?.trim()).toBe('最多 4 位小數');

    pick('.rule-method', 'percent');
    expect(q('.rule-unit-reward')).toBeNull();
    expect(q('.rule-spend-rounding')).toBeNull();
    type('.rule-rate', '2');
    click('.sheet-confirm');
    const body = http.expectOne(BASE).request.body;
    expect(body.unit_spend).toBeNull();
    expect(body.unit_reward).toBeNull();
    expect(body.spend_rounding).toBe('keep');
  });

  it('calendar_month window round-trips', () => {
    const { q, pick, click } = render(rule({ id: 4, name: '月回饋', rate: '2.0000', window: 'calendar_month' }));
    expect(q<HTMLSelectElement>('.rule-window')!.value).toBe('calendar_month');
    expect(Array.from(q<HTMLSelectElement>('.rule-window')!.options).map(o => o.textContent?.trim())).toEqual(['帳單週期', '自然月']);
    click('.sheet-confirm');
    const put = http.expectOne(`${BASE}/4`);
    expect(put.request.body.window).toBe('calendar_month');
    put.flush(rule({ id: 4, window: 'calendar_month' }));
    pick('.rule-window', 'statement_cycle');
  });

  it('(f2) deletes an unreferenced rule', () => {
    const { click, deleted } = render(BASIC);
    click('.rule-delete');
    click('.rule-delete');
    http.expectOne(`${BASE}/1`).flush(null, { status: 204, statusText: 'No Content' });
    expect(deleted).toHaveBeenCalledWith(1);
  });

  it('startDelete opens with the delete confirmation showing and focuses it', () => {
    const { q, click, deleted } = render(BASIC, [DINING], true);

    const del = q<HTMLButtonElement>('.rule-delete')!;
    expect(del.classList).toContain('armed');
    expect(del.textContent?.trim()).toBe('確定刪除？');
    expect(document.activeElement).toBe(del);

    // One more press deletes, as after the 刪除 button's first press.
    click('.rule-delete');
    const req = http.expectOne(`${BASE}/1`);
    expect(req.request.method).toBe('DELETE');
    req.flush(null, { status: 204, statusText: 'No Content' });
    expect(deleted).toHaveBeenCalledWith(1);
  });

  it('startDelete with rule === null is ignored', () => {
    const { q, fixture } = render(null, [DINING], true);

    expect(q('.rule-delete')).toBeNull();
    expect(fixture.componentInstance.confirmingDelete()).toBe(false);
    expect(document.activeElement).toBe(q('.rule-name'));
  });

  it('after a rule_referenced error the delete button is not re-armed', () => {
    const { fixture, q, click } = render(BASIC, [DINING], true);

    click('.rule-delete');
    http.expectOne(`${BASE}/1`).flush(
      { code: 409, message: 'rule_referenced: {"entries": 3, "rewards": 2}', trace_id: 't' },
      { status: 409, statusText: 'Conflict' },
    );
    fixture.detectChanges();

    const del = q<HTMLButtonElement>('.rule-delete')!;
    expect(del.classList).not.toContain('armed');
    expect(del.textContent?.trim()).toBe('刪除');
    expect(q('.rule-message span')?.textContent?.trim()).toBe('此規則已有 3 筆交易 / 2 筆回饋引用，改為停用？');
    expect(q('.rule-disable')?.textContent?.trim()).toBe('停用');
  });

  it('(g) Esc on a dirty form asks first; 放棄 emits closed', () => {
    const { fixture, el, q, type, closed } = render(BASIC, [DINING]);
    const esc = () => {
      const event = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
      q('.rule-name')!.dispatchEvent(event);
      fixture.detectChanges();
      return event;
    };

    expect(esc().defaultPrevented).toBe(true);
    expect(closed).toHaveBeenCalledTimes(1);
    closed.mockClear();

    type('.rule-name', '一般回饋');
    esc();
    expect(closed).not.toHaveBeenCalled();
    expect(q('.discard')?.textContent).toContain('放棄未儲存的內容？');
    (Array.from(el.querySelectorAll<HTMLButtonElement>('.discard button')).find(b => b.textContent?.trim() === '留下'))!.click();
    fixture.detectChanges();
    expect(q('.discard')).toBeNull();
    type('.rule-name', '一般回饋!');
    expect(closed).not.toHaveBeenCalled();
    (el.querySelector('.overlay') as HTMLElement).click();
    fixture.detectChanges();
    expect(q('.discard')).not.toBeNull();
    (Array.from(el.querySelectorAll<HTMLButtonElement>('.discard button')).find(b => b.textContent?.trim() === '放棄'))!.click();
    expect(closed).toHaveBeenCalledTimes(1);
  });

  it('(g2) ignores 取消 / Esc / overlay while a save is in flight; the response still emits saved', () => {
    const { fixture, q, type, click, saved, closed } = render(null);

    type('.rule-name', '一般');
    type('.rule-rate', '1');
    click('.sheet-confirm');
    const req = http.expectOne(BASE);
    expect(q<HTMLButtonElement>('.sheet-cancel')!.disabled).toBe(true);
    q('.rule-name')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    (fixture.nativeElement.querySelector('.overlay') as HTMLElement).click();
    fixture.componentInstance.cancel();
    fixture.detectChanges();
    expect(q('.discard')).toBeNull();
    expect(closed).not.toHaveBeenCalled();

    const created = rule({ id: 9, name: '一般', rate: '1.0000' });
    req.flush(created);
    expect(saved).toHaveBeenCalledWith(created);
    expect(closed).not.toHaveBeenCalled();
  });

  it('a pull on the grab bar closes the clean sheet', () => {
    const { fixture, q, closed } = render(BASIC, [DINING]);
    pullGrab(q('.sheet .grab')!);
    fixture.detectChanges();
    expect(closed).toHaveBeenCalledTimes(1);
  });

  it('a pull while busy does not close', () => {
    const { fixture, q, type, click, closed } = render(null);
    type('.rule-name', '一般');
    type('.rule-rate', '1');
    click('.sheet-confirm');
    const req = http.expectOne(BASE);
    pullGrab(q('.sheet .grab')!);
    fixture.detectChanges();
    expect(q('.discard')).toBeNull();
    expect(closed).not.toHaveBeenCalled();
    req.flush(rule({ id: 9, name: '一般', rate: '1.0000' }));
  });

  it('a pull with unsaved input shows 放棄未儲存的內容？ instead of closing', () => {
    const { fixture, q, type, closed } = render(BASIC, [DINING]);
    type('.rule-name', '一般回饋');
    pullGrab(q('.sheet .grab')!);
    fixture.detectChanges();
    expect(closed).not.toHaveBeenCalled();
    expect(q('.discard')?.textContent).toContain('放棄未儲存的內容？');
  });

  it('keeps Tab inside the sheet', () => {
    const { q } = render(BASIC);
    const dialog = q('.sheet')!;
    const buttons = dialog.querySelectorAll<HTMLButtonElement>('button');
    buttons[buttons.length - 1].focus();
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
    buttons[buttons.length - 1].dispatchEvent(tab);
    expect(tab.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(q('.rule-name'));
  });

  describe('excluded categories', () => {
    const LIFE = makeCategory({ id: 101, parent_id: 100, name: '壽險' });
    const CAR = makeCategory({ id: 102, parent_id: 100, name: '車險' });
    const HIDDEN_SUB = makeCategory({ id: 103, parent_id: 100, name: '隱藏子類', is_hidden: true });
    const INSURANCE = makeCategory({ id: 100, name: '保險', children: [LIFE, CAR, HIDDEN_SUB] });
    const TAX = makeCategory({ id: 200, name: '稅金' });
    const DINING_CAT = makeCategory({ id: 300, name: '餐飲' });
    const TRAVEL = makeCategory({ id: 400, name: '交通' });
    const OTHER = makeCategory({ id: 500, name: '其他' });
    const HIDDEN_MAIN = makeCategory({ id: 600, name: '隱藏主類', is_hidden: true });
    const EXPENSE_TREE = [INSURANCE, TAX, DINING_CAT, TRAVEL, OTHER, HIDDEN_MAIN];
    const RECEIVABLE_TREE = [makeCategory({ id: 700, kind: 'receivable', name: '代墊' })];

    const checkbox = (el: HTMLElement, id: number) =>
      el.querySelector<HTMLInputElement>(`.rule-excluded-panel input[type="checkbox"][value="${id}"]`);

    const toggleBox = (fixture: { detectChanges(): void }, el: HTMLElement, id: number, checked: boolean) => {
      const box = checkbox(el, id)!;
      box.checked = checked;
      box.dispatchEvent(new Event('change'));
      fixture.detectChanges();
    };

    it('hides the row for a non-basic rule and shows it after turning 基本回饋 on', () => {
      const { q, click } = render(null, [], false, 'TWD', { expense: EXPENSE_TREE });
      expect(q('.rule-excluded-row')).toBeNull();
      click('.rule-basic');
      expect(q('.rule-excluded-row')).not.toBeNull();
      expect(q('.rule-excluded-summary')?.textContent?.trim()).toBe('無');
      expect(q('.rule-excluded-edit')?.getAttribute('aria-expanded')).toBe('false');
      expect(q('.rule-excluded-panel')).toBeNull();
    });

    it('formats the summary text for 0, 2, 5 chosen categories and missing ids', () => {
      const zero = render(rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [] }), [], false, 'TWD', {
        expense: EXPENSE_TREE,
      });
      expect(zero.q('.rule-excluded-summary')?.textContent?.trim()).toBe('無');
      TestBed.resetTestingModule();
      document.body.innerHTML = '';

      const two = render(rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [100, 200] }), [], false, 'TWD', {
        expense: EXPENSE_TREE,
      });
      expect(two.q('.rule-excluded-summary')?.textContent?.trim()).toBe('保險、稅金');
      TestBed.resetTestingModule();
      document.body.innerHTML = '';

      const five = render(
        rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [100, 200, 300, 400, 999] }),
        [],
        false,
        'TWD',
        { expense: EXPENSE_TREE },
      );
      expect(five.q('.rule-excluded-summary')?.textContent?.trim()).toBe('保險、稅金、餐飲 等 5 個');
      TestBed.resetTestingModule();
      document.body.innerHTML = '';

      const deleted = render(rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [999] }), [], false, 'TWD', {
        expense: EXPENSE_TREE,
      });
      expect(deleted.q('.rule-excluded-summary')?.textContent?.trim()).toBe('（已刪除的類別）');
    });

    it('ticking a main category disables and checks its sub-categories, drops their ids, and unticking frees them', () => {
      const { fixture, el, q, click } = render(
        rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [101] }),
        [],
        false,
        'TWD',
        { expense: EXPENSE_TREE, receivable: RECEIVABLE_TREE },
      );
      click('.rule-excluded-edit');
      expect(q('.rule-excluded-edit')?.getAttribute('aria-expanded')).toBe('true');
      expect(Array.from(el.querySelectorAll('.rule-excluded-heading')).map(h => h.textContent?.trim())).toEqual(['支出', '代付']);
      // Hidden categories are omitted when not chosen.
      expect(checkbox(el, 600)).toBeNull();
      expect(checkbox(el, 103)).toBeNull();

      expect(checkbox(el, 100)!.checked).toBe(false);
      expect(checkbox(el, 101)!.checked).toBe(true);
      expect(checkbox(el, 101)!.disabled).toBe(false);

      // Ticking main category 保險 drops sub-category 壽險's id and disables/checks both sub-categories.
      toggleBox(fixture, el, 100, true);
      expect(fixture.componentInstance.form().excluded_category_ids).toEqual([100]);
      expect(checkbox(el, 101)!.checked).toBe(true);
      expect(checkbox(el, 101)!.disabled).toBe(true);
      expect(checkbox(el, 102)!.checked).toBe(true);
      expect(checkbox(el, 102)!.disabled).toBe(true);
      expect(fixture.componentInstance.isDirty()).toBe(true);

      // Unticking main category frees sub-categories (unchecked and enabled).
      toggleBox(fixture, el, 100, false);
      expect(fixture.componentInstance.form().excluded_category_ids).toEqual([]);
      expect(checkbox(el, 101)!.checked).toBe(false);
      expect(checkbox(el, 101)!.disabled).toBe(false);
      expect(checkbox(el, 102)!.checked).toBe(false);
      expect(checkbox(el, 102)!.disabled).toBe(false);
    });

    it('ticking and unticking a sub-category adds and removes its own id, keeping the list sorted', () => {
      const { fixture, el, click } = render(
        rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [200] }),
        [],
        false,
        'TWD',
        { expense: EXPENSE_TREE },
      );
      click('.rule-excluded-edit');

      toggleBox(fixture, el, 102, true);
      toggleBox(fixture, el, 101, true);
      expect(fixture.componentInstance.form().excluded_category_ids).toEqual([101, 102, 200]);
      expect(checkbox(el, 100)!.checked).toBe(false);

      toggleBox(fixture, el, 102, false);
      expect(fixture.componentInstance.form().excluded_category_ids).toEqual([101, 200]);
      expect(checkbox(el, 102)!.checked).toBe(false);
      expect(checkbox(el, 101)!.checked).toBe(true);
    });

    it('shows the 代付 heading only when there are receivable categories; turning 基本回饋 off closes the panel', () => {
      const { el, q, click } = render(
        rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [200] }),
        [],
        false,
        'TWD',
        { expense: EXPENSE_TREE },
      );
      click('.rule-excluded-edit');
      expect(Array.from(el.querySelectorAll('.rule-excluded-heading')).map(h => h.textContent?.trim())).toEqual(['支出']);

      click('.rule-basic');
      expect(q('.rule-excluded-row')).toBeNull();
      expect(q('.rule-excluded-panel')).toBeNull();
      click('.rule-basic');
      expect(q('.rule-excluded-row')).not.toBeNull();
      expect(q('.rule-excluded-panel')).toBeNull();
      expect(q('.rule-excluded-edit')?.getAttribute('aria-expanded')).toBe('false');
    });

    it('sends the sorted list for a basic rule and [] for a non-basic one while keeping state while open', () => {
      const { fixture, el, q, type, click } = render(null, [], false, 'TWD', {
        expense: EXPENSE_TREE,
        receivable: RECEIVABLE_TREE,
      });
      type('.rule-name', '基本 1%');
      type('.rule-rate', '1');
      click('.rule-basic');
      click('.rule-excluded-edit');
      toggleBox(fixture, el, 700, true);
      toggleBox(fixture, el, 200, true);
      expect(fixture.componentInstance.form().excluded_category_ids).toEqual([200, 700]);

      // Turning 基本回饋 off hides row and panel, keeps state if turned back on, and sends [] when saved off.
      click('.rule-basic');
      expect(q('.rule-excluded-row')).toBeNull();
      expect(q('.rule-excluded-panel')).toBeNull();
      click('.rule-basic');
      expect(q('.rule-excluded-summary')?.textContent?.trim()).toBe('稅金、代墊');

      click('.sheet-confirm');
      const basicReq = http.expectOne(BASE);
      expect(basicReq.request.body.excluded_category_ids).toEqual([200, 700]);
      basicReq.flush(rule({ id: 9, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [200, 700] }));

      // Saving as non-basic sends [].
      click('.rule-basic');
      click('.sheet-confirm');
      const nonBasicReq = http.expectOne(BASE);
      expect(nonBasicReq.request.body.excluded_category_ids).toEqual([]);
      nonBasicReq.flush(rule({ id: 10, name: '基本 1%', rate: '1', is_basic: false, excluded_category_ids: [] }));
    });

    it('renders a 422 message on excluded_category_ids under the row', () => {
      const { fixture, q, click } = render(
        rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [200] }),
        [],
        false,
        'TWD',
        { expense: EXPENSE_TREE },
      );
      click('.sheet-confirm');
      http.expectOne(`${BASE}/1`).flush(
        { detail: [{ loc: ['body', 'excluded_category_ids'], msg: '只允許支出或代付類別', type: 'value_error' }] },
        { status: 422, statusText: 'Unprocessable Entity' },
      );
      fixture.detectChanges();
      expect(q('small.err[data-field="excluded_category_ids"]')?.textContent?.trim()).toBe('只允許支出或代付類別');
      // shown once, under its row: not repeated in the sheet's general message line
      expect(q('.rule-message')).toBeNull();
    });

    it('summarises the stored list as a count until the category names have arrived', () => {
      const { fixture, q, expReq, recReq } = render(
        rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [200, 999] }),
        [],
        false,
        'TWD',
        { hold: true },
      );
      expect(q('.rule-excluded-summary')?.textContent?.trim()).toBe('2 個類別');

      expReq.flush(EXPENSE_TREE);
      recReq.flush([]);
      fixture.detectChanges();
      expect(q('.rule-excluded-summary')?.textContent?.trim()).toBe('稅金、（已刪除的類別）');
    });

    it('shows 類別載入失敗 on failed category load and still sends the stored list', () => {
      const { q, click } = render(
        rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [100, 200] }),
        [],
        false,
        'TWD',
        { fail: true },
      );
      // No name could be read: a neutral count, never 已刪除的類別.
      expect(q('.rule-excluded-summary')?.textContent?.trim()).toBe('2 個類別');
      click('.rule-excluded-edit');
      expect(q('.rule-excluded-error')?.textContent?.trim()).toBe('類別載入失敗');
      click('.sheet-confirm');
      const req = http.expectOne(`${BASE}/1`);
      expect(req.request.body.excluded_category_ids).toEqual([100, 200]);
      req.flush(rule({ id: 1, name: '基本 1%', rate: '1', is_basic: true, excluded_category_ids: [100, 200] }));
    });
  });
});
