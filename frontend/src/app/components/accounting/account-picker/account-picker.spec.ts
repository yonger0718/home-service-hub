// frontend/src/app/components/accounting/account-picker/account-picker.spec.ts
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { LedgerAccount } from '../../../models/accounting.model';
import { LayoutMode, LayoutModeService } from '../../../services/layout-mode.service';
import { ACCOUNT_LOGOS } from '../../../theme/account-logos';
import { makeAccount } from '../testing/fixtures';
import { pullGrab } from '../sheet-pull.testing';
import { AccountPickerComponent } from './account-picker';
import { RECENT_ACCOUNTS_KEY } from './recent-accounts';

const WALLET = makeAccount({ id: 1, name: '錢包', icon: '👛', balance: '3070', group_name: '現金' });
const CARD = makeAccount({ id: 2, name: '玉山 UNI', icon: '💳', balance: '-27218', is_credit: true, available_credit: '251678', group_name: '信用卡' });
const BANK = makeAccount({ id: 3, name: 'Line Bank', icon: '🏦', balance: '100000', group_name: '銀行' });
const YEN = makeAccount({ id: 4, name: '日幣現金', currency: 'JPY', balance: '53635', group_name: '現金' });
const OLD = makeAccount({ id: 9, name: '舊卡', is_archived: true, group_name: '信用卡' });

function many(count: number): LedgerAccount[] {
  return Array.from({ length: count }, (_, index) => makeAccount({ id: 100 + index, name: `帳戶${index}`, group_name: '銀行' }));
}

interface Setup {
  accounts?: LedgerAccount[];
  value?: number | null;
  mode?: LayoutMode;
  allowArchived?: boolean;
  exclude?: number[];
  compact?: boolean;
}

function render(setup: Setup = {}): { fixture: ComponentFixture<AccountPickerComponent>; el: HTMLElement; picker: AccountPickerComponent } {
  TestBed.configureTestingModule({ imports: [AccountPickerComponent] });
  TestBed.inject(LayoutModeService).set(setup.mode ?? 'panes');
  const fixture = TestBed.createComponent(AccountPickerComponent);
  const ref = fixture.componentRef;
  ref.setInput('accounts', setup.accounts ?? [WALLET, CARD, BANK, YEN, OLD]);
  ref.setInput('label', '帳戶');
  ref.setInput('value', setup.value ?? null);
  ref.setInput('allowArchived', setup.allowArchived ?? false);
  ref.setInput('exclude', setup.exclude ?? []);
  ref.setInput('compact', setup.compact ?? false);
  fixture.detectChanges();
  return { fixture, el: fixture.nativeElement as HTMLElement, picker: fixture.componentInstance };
}

function text(node: Element | null | undefined): string {
  return node?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
}

function openPanel(fixture: ComponentFixture<AccountPickerComponent>): HTMLElement {
  (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('.acct-trigger')!.click();
  fixture.detectChanges();
  return (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('.acct-panel')!;
}

describe('AccountPickerComponent', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.removeItem(RECENT_ACCOUNTS_KEY);
  });

  it('shows icon, name and balance on the trigger, 可用 for a card, and 選擇帳戶 when empty', () => {
    const { fixture, el } = render({ value: 1 });
    const trigger = el.querySelector('.acct-trigger')!;
    expect(text(trigger.querySelector('.acct-ico'))).toBe('👛');
    expect(text(trigger.querySelector('.acct-name'))).toBe('錢包');
    expect(text(trigger.querySelector('.acct-trigger-balance'))).toBe('· $3,070');
    expect(trigger.getAttribute('aria-haspopup')).toBe('dialog');
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    expect(trigger.getAttribute('aria-label')).toBe('帳戶：錢包');
    expect(trigger.getAttribute('data-value')).toBe('1');

    fixture.componentRef.setInput('value', 2);
    fixture.detectChanges();
    expect(text(trigger.querySelector('.acct-name'))).toBe('玉山 UNI');
    expect(text(trigger.querySelector('.acct-trigger-balance'))).toBe('· 可用 $251,678');

    fixture.componentRef.setInput('value', null);
    fixture.detectChanges();
    expect(text(trigger)).toContain('選擇帳戶');
  });

  it('a card with a limit and no available credit reads 可用額度 — on the trigger and in the list, never its own balance', () => {
    const unknown = { ...CARD, credit_limit: '100000', available_credit: null };
    const debt = { ...BANK, balance: '-500' };
    const { fixture, el } = render({ accounts: [unknown, debt], value: 2 });
    expect(text(el.querySelector('.acct-trigger-balance'))).toBe('· 可用額度 —');
    const panel = openPanel(fixture);
    const balance = (id: number) => panel.querySelector(`.acct-option[data-account-id="${id}"] .acct-balance`)!;
    expect(text(balance(2))).toBe('可用額度 —');
    expect(balance(2).classList).not.toContain('neg');
    expect(text(balance(3))).toBe('−$500'); // a non-credit account keeps its balance, in red
    expect(balance(3).classList).toContain('neg');
  });

  it('a card without a credit limit shows its own balance, red when negative, in a combined family too', () => {
    const single = { ...CARD, balance: '-1200', available_credit: null };
    const child = { ...single, id: 5, name: '無額度子卡', balance: '-800', combined_account_id: 6 };
    const master = { ...single, id: 6, name: '無額度主卡', balance: '900', combined_child_ids: [5] };
    const { fixture, el } = render({ accounts: [single, child, master], value: 2 });
    expect(text(el.querySelector('.acct-trigger-balance'))).toBe('· −$1,200');
    const panel = openPanel(fixture);
    const balance = (id: number) => panel.querySelector(`.acct-option[data-account-id="${id}"] .acct-balance`)!;
    expect([2, 5, 6].map(id => text(balance(id)))).toEqual(['−$1,200', '−$800', '$900']);
    expect([2, 5, 6].map(id => balance(id).classList.contains('neg'))).toEqual([true, true, false]);
  });

  it('renders the logo in the trigger, the recent chip and the option row', () => {
    const logoAccount = makeAccount({ id: 7, name: '標誌銀行', icon: '🏦', logo: ACCOUNT_LOGOS[0].slug, group_name: '銀行' });
    localStorage.setItem(RECENT_ACCOUNTS_KEY, JSON.stringify([7]));
    const { fixture, el } = render({ accounts: [WALLET, logoAccount], value: 7 });
    const panel = openPanel(fixture);
    const icons = [
      el.querySelector('.acct-trigger app-account-icon'),
      panel.querySelector('.acct-recent-chip app-account-icon'),
      panel.querySelector('.acct-option[data-account-id="7"] app-account-icon'),
    ];
    expect(icons.every(icon => icon !== null && icon.classList.contains('acct-ico'))).toBe(true);
    const srcs = Array.from(el.querySelectorAll('img')).map(img => img.getAttribute('src'));
    expect(srcs.length).toBe(3);
    expect(new Set(srcs).size).toBe(1);
    expect(srcs[0]).toContain(ACCOUNT_LOGOS[0].file);
  });

  it('shows the name only when compact', () => {
    const { el } = render({ value: 1, compact: true });
    expect(text(el.querySelector('.acct-trigger'))).not.toContain('$3,070');
  });

  it('shows 市值暫不可得 (not red) for a valuation account without a value, on the trigger and in the list (R7 §5)', () => {
    const position = makeAccount({ id: 7, name: '國泰高雄', icon: '📈', balance: null, balance_main: null, balance_kind: 'valuation', stale: true, group_name: '投資' });
    const { fixture, el } = render({ value: 7, accounts: [WALLET, position] });
    expect(text(el.querySelector('.acct-trigger-balance'))).toBe('· 市值暫不可得');
    expect(el.querySelector('.acct-trigger-balance .kind-hint')).toBeNull();
    const panel = openPanel(fixture);
    const option = panel.querySelector('.acct-option[data-account-id="7"]')!;
    expect(text(option.querySelector('.acct-balance'))).toBe('市值暫不可得');
    expect(option.querySelector('.acct-balance')!.classList.contains('neg')).toBe(false);
  });

  it('labels a valued valuation account 市值 (市值（資料較舊） when stale) on the trigger and in the list (R7 §5)', () => {
    const fresh = makeAccount({ id: 8, name: '國泰高雄', icon: '📈', balance: '514200', balance_main: '514200', balance_kind: 'valuation', group_name: '投資' });
    const stale = makeAccount({ id: 9, name: '美股', icon: '📈', balance: '1000', balance_main: '1000', balance_kind: 'valuation', stale: true, group_name: '投資' });
    const { fixture, el } = render({ value: 8, accounts: [WALLET, fresh, stale] });
    expect(text(el.querySelector('.acct-trigger-balance'))).toBe('· $514,200市值');
    const panel = openPanel(fixture);
    expect(text(panel.querySelector('.acct-option[data-account-id="8"] .acct-balance'))).toBe('$514,200市值');
    expect(text(panel.querySelector('.acct-option[data-account-id="9"] .acct-balance'))).toBe('$1,000市值（資料較舊）');
    expect(text(panel.querySelector('.acct-option[data-account-id="1"] .acct-balance'))).toBe('$3,070');
  });

  it('lists groups with currency badges and balances, marks the selected row, archived only when allowed', () => {
    const { fixture, el } = render({ value: 4 });
    const panel = openPanel(fixture);
    expect(el.querySelector('.acct-trigger')!.getAttribute('aria-expanded')).toBe('true');
    expect(Array.from(panel.querySelectorAll('.acct-group-name')).map(text)).toEqual(['現金', '信用卡', '銀行']);
    const yen = panel.querySelector('.acct-option[data-account-id="4"]')!;
    expect(yen.getAttribute('aria-selected')).toBe('true');
    expect(text(yen.querySelector('.acct-currency'))).toBe('JPY');
    expect(text(yen.querySelector('.acct-balance'))).toBe('¥53,635');
    expect(yen.querySelector('.acct-check')).not.toBeNull();
    expect(panel.querySelector('[role="listbox"]')!.getAttribute('aria-label')).toBe('帳戶');
    expect(panel.querySelector('.acct-option[data-account-id="9"]')).toBeNull();
  });

  it('puts archived accounts in a trailing 已封存 group when allowed', () => {
    const { fixture } = render({ allowArchived: true });
    const panel = openPanel(fixture);
    const groups = Array.from(panel.querySelectorAll('.acct-group-name')).map(text);
    expect(groups[groups.length - 1]).toBe('已封存');
  });

  it('shows the search box from 8 visible accounts and narrows by name or group', () => {
    const seven = render({ accounts: many(7) });
    expect(openPanel(seven.fixture).querySelector('.acct-search')).toBeNull();
    TestBed.resetTestingModule();

    const { fixture } = render({ accounts: [...many(7), BANK] });
    const panel = openPanel(fixture);
    const search = panel.querySelector<HTMLInputElement>('.acct-search')!;
    expect(search.getAttribute('placeholder')).toBe('搜尋帳戶');
    search.value = 'line';
    search.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    expect(Array.from(panel.querySelectorAll('.acct-option')).map(row => row.getAttribute('data-account-id'))).toEqual(['3']);
  });

  it('hides excluded accounts', () => {
    const { fixture } = render({ exclude: [1, 2] });
    const panel = openPanel(fixture);
    expect(Array.from(panel.querySelectorAll('.acct-option')).map(row => row.getAttribute('data-account-id'))).toEqual(['4', '3']);
  });

  it('emits once on selection, closes and returns focus to the trigger; the current value emits nothing', () => {
    const { fixture, el, picker } = render({ value: 1 });
    const emitted = vi.fn();
    picker.value.subscribe(emitted);
    openPanel(fixture).querySelector<HTMLElement>('.acct-option[data-account-id="3"]')!.click();
    fixture.detectChanges();
    expect(emitted).toHaveBeenCalledTimes(1);
    expect(emitted).toHaveBeenCalledWith(3);
    expect(el.querySelector('.acct-panel')).toBeNull();
    expect(document.activeElement).toBe(el.querySelector('.acct-trigger'));

    openPanel(fixture).querySelector<HTMLElement>('.acct-option[data-account-id="3"]')!.click();
    fixture.detectChanges();
    expect(emitted).toHaveBeenCalledTimes(1);
  });

  it('offers up to four 最近使用 chips, hidden while searching', () => {
    localStorage.setItem(RECENT_ACCOUNTS_KEY, JSON.stringify([3, 999, 2, 1, 4, 100]));
    const { fixture, picker } = render({ accounts: [...many(7), WALLET, CARD, BANK, YEN] });
    const panel = openPanel(fixture);
    const chips = Array.from(panel.querySelectorAll('.acct-recent-chip'));
    expect(chips.map(chip => chip.getAttribute('data-account-id'))).toEqual(['3', '2', '1', '4']);
    (chips[1] as HTMLButtonElement).click();
    fixture.detectChanges();
    expect(picker.value()).toBe(2);

    const again = openPanel(fixture);
    const search = again.querySelector<HTMLInputElement>('.acct-search')!;
    search.value = '錢';
    search.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    expect(again.querySelector('.acct-recent')).toBeNull();
  });

  it('works without a 最近使用 row when storage is blocked', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    const { fixture, picker } = render();
    const panel = openPanel(fixture);
    expect(panel.querySelector('.acct-recent')).toBeNull();
    panel.querySelector<HTMLElement>('.acct-option[data-account-id="1"]')!.click();
    expect(picker.value()).toBe(1);
  });

  it('uses a bottom sheet on a phone and a popover elsewhere, both marked as overlays', () => {
    const phone = render({ mode: 'phone' });
    openPanel(phone.fixture);
    expect(phone.el.querySelector('.overlay[data-overlay] .sheet.acct-panel')).not.toBeNull();
    phone.el.querySelector<HTMLElement>('.overlay')!.click();
    phone.fixture.detectChanges();
    expect(phone.el.querySelector('.acct-panel')).toBeNull();
    TestBed.resetTestingModule();

    const desk = render({ mode: 'sheet' });
    openPanel(desk.fixture);
    expect(desk.el.querySelector('.acct-popover.acct-panel[data-overlay]')).not.toBeNull();
  });

  it('phone: a pull on the grab bar closes the sheet and keeps the value', () => {
    const { fixture, el, picker } = render({ mode: 'phone', value: 1 });
    openPanel(fixture);
    pullGrab(el.querySelector<HTMLElement>('.sheet.acct-panel .grab')!);
    fixture.detectChanges();
    expect(el.querySelector('.acct-panel')).toBeNull();
    expect(picker.value()).toBe(1);
  });

  function key(target: Element, name: string, init: KeyboardEventInit = {}): KeyboardEvent {
    const event = new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true, ...init });
    target.dispatchEvent(event);
    return event;
  }

  it('focuses the search box on desktop, the selected row without one, and never the search box on a phone', () => {
    const desk = render({ accounts: [...many(7), BANK], value: 3 });
    openPanel(desk.fixture);
    expect(document.activeElement).toBe(desk.el.querySelector('.acct-search'));
    TestBed.resetTestingModule();

    const small = render({ value: 3 });
    openPanel(small.fixture);
    expect(document.activeElement).toBe(small.el.querySelector('.acct-option[data-account-id="3"]'));
    TestBed.resetTestingModule();

    const phone = render({ accounts: [...many(7), BANK], value: 3, mode: 'phone' });
    openPanel(phone.fixture);
    expect(document.activeElement).toBe(phone.el.querySelector('.acct-option[data-account-id="3"]'));
  });

  it('focuses the panel itself when nothing can be offered', () => {
    const { fixture, el } = render({ exclude: [1, 2, 3, 4] });
    const panel = openPanel(fixture);
    expect(text(panel.querySelector('.acct-empty'))).toBe('沒有符合的帳戶');
    expect(document.activeElement).toBe(el.querySelector('.acct-panel'));
  });

  it('moves with ↑ / ↓ and selects with ⏎ as handled keys', () => {
    const { fixture, el, picker } = render({ value: 1 });
    const panel = openPanel(fixture);
    const down = key(document.activeElement!, 'ArrowDown');
    fixture.detectChanges();
    expect(down.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(panel.querySelector('.acct-option[data-account-id="4"]'));
    key(document.activeElement!, 'ArrowUp');
    fixture.detectChanges();
    key(document.activeElement!, 'ArrowUp');
    fixture.detectChanges();
    expect(document.activeElement).toBe(panel.querySelector('.acct-option[data-account-id="3"]')); // wraps to the last row

    const enter = key(document.activeElement!, 'Enter');
    fixture.detectChanges();
    expect(enter.defaultPrevented).toBe(true);
    expect(picker.value()).toBe(3);
    expect(el.querySelector('.acct-panel')).toBeNull();
    expect(document.activeElement).toBe(el.querySelector('.acct-trigger'));
  });

  it('closes on Esc without a change, as a handled key, focus back on the trigger', () => {
    const { fixture, el, picker } = render({ value: 1 });
    openPanel(fixture);
    key(document.activeElement!, 'ArrowDown');
    fixture.detectChanges();
    const escape = key(document.activeElement!, 'Escape');
    fixture.detectChanges();
    expect(escape.defaultPrevented).toBe(true);
    expect(picker.value()).toBe(1);
    expect(el.querySelector('.acct-panel')).toBeNull();
    expect(document.activeElement).toBe(el.querySelector('.acct-trigger'));
  });

  it('keeps Tab inside the panel', () => {
    localStorage.setItem(RECENT_ACCOUNTS_KEY, JSON.stringify([2]));
    const { fixture, el } = render({ accounts: [...many(7), WALLET, CARD], value: 1 });
    const panel = openPanel(fixture);
    const row = panel.querySelector<HTMLElement>('.acct-option[data-account-id="1"]')!;
    row.focus();
    const tab = key(row, 'Tab');
    expect(tab.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(el.querySelector('.acct-search'));
    const back = key(document.activeElement!, 'Tab', { shiftKey: true });
    expect(back.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(row);
  });

  it('synchronizes the active row on focusin and Enter uses its event-target account', () => {
    const { fixture, picker } = render({ value: 1 });
    const panel = openPanel(fixture);
    const row = panel.querySelector<HTMLElement>('.acct-option[data-account-id="2"]')!;
    row.focus();
    fixture.detectChanges();
    expect(picker.activeId()).toBe(2);
    expect(row.tabIndex).toBe(0);
    // A stale active signal must not override the row actually receiving Enter.
    picker.activeId.set(3);
    const enter = key(row, 'Enter');
    fixture.detectChanges();
    expect(enter.defaultPrevented).toBe(true);
    expect(picker.value()).toBe(2);
  });

  it('Enter in search chooses the active result; chips keep their native Enter click', () => {
    localStorage.setItem(RECENT_ACCOUNTS_KEY, '[2]');
    const { fixture, picker } = render({ accounts: [...many(7), WALLET, CARD] });
    const panel = openPanel(fixture);
    const chip = panel.querySelector<HTMLElement>('.acct-recent-chip')!;
    expect(key(chip, 'Enter').defaultPrevented).toBe(false);
    chip.click();
    fixture.detectChanges();
    expect(picker.value()).toBe(2);
    openPanel(fixture);
    const search = fixture.nativeElement.querySelector('.acct-search') as HTMLInputElement;
    search.value = '帳戶3';
    search.dispatchEvent(new Event('input', { bubbles: true }));
    fixture.detectChanges();
    expect(picker.activeId()).toBe(103);
    expect(key(search, 'Enter').defaultPrevented).toBe(true);
    fixture.detectChanges();
    expect(picker.value()).toBe(103);
  });

  it('places a tall fixed popover below a mid-height 820px trigger before clamping its height, and flips near the bottom', () => {
    vi.stubGlobal('innerHeight', 820);
    vi.stubGlobal('innerWidth', 760);
    // jsdom has no layout; supply only the panel's content measurement.
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(600);
    const { fixture, el } = render({ mode: 'sheet', accounts: many(10) });
    const trigger = el.querySelector('.acct-trigger')!;
    const rect = (top: number) => ({ top, bottom: top + 40, left: 40, right: 240,
      width: 200, height: 40, x: 40, y: top, toJSON: () => ({}) }) as DOMRect;
    const bounds = vi.spyOn(trigger, 'getBoundingClientRect').mockReturnValue(rect(500));
    let panel = openPanel(fixture);
    fixture.detectChanges();
    expect(panel.style.position).toBe('fixed');
    expect(panel.style.top).toBe('544px');
    expect(panel.style.bottom).toBe('');
    expect(panel.style.left).toBe('40px');
    expect(panel.style.width).toBe('260px');
    const css = getComputedStyle(panel);
    const extras = [css.paddingTop, css.paddingBottom, css.borderTopWidth, css.borderBottomWidth]
      .reduce((sum, value) => sum + (parseFloat(value) || 0), 0);
    expect(parseFloat(panel.style.top) + parseFloat(panel.style.maxHeight) + extras).toBeLessThanOrEqual(812);
    fixture.componentInstance.close();
    fixture.detectChanges();
    bounds.mockReturnValue(rect(760));
    panel = openPanel(fixture);
    fixture.detectChanges();
    expect(panel.style.top).toBe('');
    expect(panel.style.bottom).toBe('64px');
    expect(parseFloat(panel.style.maxHeight) + extras).toBeLessThanOrEqual(748);
    vi.unstubAllGlobals();
  });

  it('repositions on resize and closes on ancestor-pane scroll, while panel scrolling stays open', () => {
    vi.stubGlobal('innerHeight', 820);
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(600);
    const { fixture, el } = render({ mode: 'sheet', accounts: many(10) });
    const trigger = el.querySelector('.acct-trigger')!;
    vi.spyOn(trigger, 'getBoundingClientRect').mockReturnValue({ top: 500, bottom: 540,
      left: 40, right: 240, width: 200, height: 40 } as DOMRect);
    const panel = openPanel(fixture);
    fixture.detectChanges();
    expect(panel.style.top).toBe('544px');
    vi.stubGlobal('innerHeight', 620);
    window.dispatchEvent(new Event('resize'));
    fixture.detectChanges();
    expect(panel.style.top).toBe('');
    expect(panel.style.bottom).toBe('124px');
    panel.dispatchEvent(new Event('scroll'));
    expect(fixture.componentInstance.open()).toBe(true);
    el.parentElement!.dispatchEvent(new Event('scroll'));
    fixture.detectChanges();
    expect(el.querySelector('.acct-panel')).toBeNull();
    vi.unstubAllGlobals();
  });

  it('focuses the current filtered result on first Down from search, then advances from the row', () => {
    const { fixture, picker } = render({ accounts: many(10) });
    const panel = openPanel(fixture);
    const search = panel.querySelector<HTMLInputElement>('.acct-search')!;
    search.value = '帳戶';
    search.dispatchEvent(new Event('input', { bubbles: true }));
    fixture.detectChanges();
    expect(picker.options().length).toBe(10);
    expect(picker.activeId()).toBe(100);
    expect(key(search, 'ArrowDown', { isComposing: true }).defaultPrevented).toBe(false);
    expect(key(search, 'Enter', { keyCode: 229 }).defaultPrevented).toBe(false);
    expect(document.activeElement).toBe(search);
    expect(picker.value()).toBeNull();
    expect(key(search, 'ArrowDown').defaultPrevented).toBe(true);
    fixture.detectChanges();
    expect(document.activeElement).toBe(panel.querySelector('.acct-option[data-account-id="100"]'));
    expect(picker.activeId()).toBe(100);
    key(document.activeElement!, 'ArrowDown'); fixture.detectChanges();
    expect(document.activeElement).toBe(panel.querySelector('.acct-option[data-account-id="101"]'));
    expect(picker.activeId()).toBe(101);
  });


  // 釘選 (add-pinned-accounts-categories): invented accounts only.
  describe('釘選', () => {
    const P_BANK = makeAccount({ id: 51, name: '測試銀行甲', icon: '🏦', balance: '1200', group_name: '測試群組甲' });
    const P_CARD = makeAccount({ id: 52, name: '測試卡乙', icon: '💳', balance: '-300', group_name: '測試群組乙', is_pinned: true });
    const P_YEN = makeAccount({ id: 53, name: '測試外幣丙', currency: 'JPY', balance: '5000', group_name: '測試群組甲', is_pinned: true });
    const P_CASH = makeAccount({ id: 54, name: '測試現金丁', balance: '80', group_name: '測試群組甲' });
    const P_ALL = [P_BANK, P_CARD, P_YEN, P_CASH];
    const rows = (panel: HTMLElement) =>
      Array.from(panel.querySelectorAll('.acct-option')).map(row => row.getAttribute('data-account-id'));

    it('shows no 釘選 section without a pin', () => {
      const { fixture } = render({ accounts: P_ALL.map(account => ({ ...account, is_pinned: false })) });
      const panel = openPanel(fixture);
      expect(Array.from(panel.querySelectorAll('.acct-group-name')).map(text)).toEqual(['測試群組甲', '測試群組乙']);
      expect(panel.querySelector('[data-group="pinned"]')).toBeNull();
      expect(rows(panel)).toEqual(['51', '53', '54', '52']);
    });

    it('lists pinned accounts once, in a leading 釘選 section, with their currency and balance', () => {
      const { fixture } = render({ accounts: P_ALL });
      const panel = openPanel(fixture);
      expect(Array.from(panel.querySelectorAll('.acct-group-name')).map(text)).toEqual(['釘選', '測試群組甲']);
      const pinned = panel.querySelector('.acct-group[data-group="pinned"]')!;
      expect(pinned.getAttribute('aria-label')).toBe('釘選');
      expect(pinned.querySelector('.acct-group-name .pi-thumbtack')?.getAttribute('aria-hidden')).toBe('true');
      expect(Array.from(pinned.querySelectorAll('.acct-option')).map(row => row.getAttribute('data-account-id'))).toEqual(['52', '53']);
      expect(rows(panel)).toEqual(['52', '53', '51', '54']); // 測試群組乙 is left empty and not shown
      const yen = pinned.querySelector('.acct-option[data-account-id="53"]')!;
      expect(text(yen.querySelector('.acct-currency'))).toBe('JPY');
      expect(text(yen.querySelector('.acct-balance'))).toBe('¥5,000');
    });

    it('↓ / ↑ follow the order on screen through 釘選, and ⏎ chooses the pinned row', () => {
      const { fixture, picker } = render({ accounts: P_ALL });
      const panel = openPanel(fixture);
      const at = () => (document.activeElement as HTMLElement).getAttribute('data-account-id');
      expect(at()).toBe('52'); // the first row on screen is the first pinned account
      const order: (string | null)[] = [];
      for (let step = 0; step < 4; step++) {
        key(document.activeElement!, 'ArrowDown');
        fixture.detectChanges();
        order.push(at());
      }
      expect(order).toEqual(['53', '51', '54', '52']);
      key(document.activeElement!, 'ArrowUp');
      fixture.detectChanges();
      expect(at()).toBe('54');
      key(document.activeElement!, 'ArrowDown');
      fixture.detectChanges();
      key(document.activeElement!, 'Enter');
      fixture.detectChanges();
      expect(picker.value()).toBe(52);
      expect(panel.isConnected).toBe(false);
    });

    it('marks a selected pinned account in 釘選 and opens on it', () => {
      const { fixture } = render({ accounts: P_ALL, value: 53 });
      const panel = openPanel(fixture);
      const row = panel.querySelector('.acct-group[data-group="pinned"] .acct-option[data-account-id="53"]')!;
      expect(row.getAttribute('aria-selected')).toBe('true');
      expect(document.activeElement).toBe(row);
    });

    it('最近使用 skips pinned accounts, so none shows twice', () => {
      localStorage.setItem(RECENT_ACCOUNTS_KEY, JSON.stringify([52, 51, 53, 54]));
      const { fixture } = render({ accounts: P_ALL });
      const panel = openPanel(fixture);
      const chips = Array.from(panel.querySelectorAll('.acct-recent-chip')).map(chip => chip.getAttribute('data-account-id'));
      expect(chips).toEqual(['51', '54']);
      expect(panel.querySelectorAll('[data-account-id="52"]').length).toBe(1);
    });

    it('has no 最近使用 row when every recent account is pinned', () => {
      localStorage.setItem(RECENT_ACCOUNTS_KEY, JSON.stringify([52, 53]));
      const { fixture } = render({ accounts: P_ALL });
      expect(openPanel(fixture).querySelector('.acct-recent')).toBeNull();
    });

    it('search narrows 釘選 too, and ⏎ in the search box chooses its first result', () => {
      const { fixture, picker } = render({ accounts: [...many(7), ...P_ALL] });
      const panel = openPanel(fixture);
      const search = panel.querySelector<HTMLInputElement>('.acct-search')!;
      search.value = '外幣';
      search.dispatchEvent(new Event('input'));
      fixture.detectChanges();
      expect(Array.from(panel.querySelectorAll('.acct-group-name')).map(text)).toEqual(['釘選']);
      expect(rows(panel)).toEqual(['53']);
      search.value = '銀行甲';
      search.dispatchEvent(new Event('input'));
      fixture.detectChanges();
      expect(panel.querySelector('[data-group="pinned"]')).toBeNull();
      expect(rows(panel)).toEqual(['51']);
      key(search, 'Enter');
      fixture.detectChanges();
      expect(picker.value()).toBe(51);
    });

    it('leaves a pinned archived or excluded account out of 釘選', () => {
      const archived = { ...P_CARD, is_archived: true };
      const hidden = render({ accounts: [P_BANK, archived, P_YEN, P_CASH], exclude: [53] });
      const panel = openPanel(hidden.fixture);
      expect(panel.querySelector('[data-group="pinned"]')).toBeNull();
      expect(rows(panel)).toEqual(['51', '54']);
      TestBed.resetTestingModule();

      const allowed = render({ accounts: [P_BANK, archived, P_YEN, P_CASH], allowArchived: true });
      const again = openPanel(allowed.fixture);
      expect(Array.from(again.querySelectorAll('.acct-group-name')).map(text)).toEqual(['釘選', '測試群組甲', '已封存']);
      expect(rows(again)).toEqual(['53', '51', '54', '52']);
    });
  });
});
