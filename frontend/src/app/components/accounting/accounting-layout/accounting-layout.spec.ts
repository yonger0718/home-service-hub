import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ApplicationRef, DestroyRef, EnvironmentInjector, Provider, createComponent, createEnvironmentInjector } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Location } from '@angular/common';
import { SpyLocation, provideLocationMocks } from '@angular/common/testing';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { Router, provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { routes } from '../../../app.routes';
import { AccountingService } from '../../../services/accounting.service';
import { LayoutMode, LayoutModeService, MATCH_MEDIA } from '../../../services/layout-mode.service';
import { EntryGroupSummary, LedgerEntry } from '../../../models/accounting.model';
import { makeEntry, makeEntryDetail, makeGroupMember, makePreference } from '../testing/fixtures';
import { PaneStateService } from '../../../services/pane-state.service';
import { DirtyFormRegistry } from '../dirty-form.service';
import { AccountingOverviewService } from '../month-overview/overview.service';
import { AccountsOverviewService } from '../accounts/accounts-overview.service';
import { CalendarPaneService } from '../calendar-month/calendar-pane.service';
import { focusables } from '../accounting-ui';
import { ToastService } from '../../../services/toast.service';
import { ToastOutletComponent } from '../../shell/toast-outlet/toast-outlet';
import { formatSigned } from '../format';
import { buildDays } from '../timeline/timeline';
import { AccountingLayoutComponent } from './accounting-layout';

/** Evaluates `(min|max)-width: Npx` conditions against a fixed viewport width. */
function matchMediaAt(width: number) {
  return (query: string) => {
    const conditions = [...query.matchAll(/\((min|max)-width:\s*([\d.]+)px\)/g)];
    const matches = conditions.every(([, bound, px]) => (bound === 'min' ? width >= Number(px) : width <= Number(px)));
    return {
      media: query,
      matches,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    } as unknown as MediaQueryList;
  };
}

async function start(mode: LayoutMode, url: string, width?: number, providers: Provider[] = []): Promise<RouterTestingHarness> {
  TestBed.configureTestingModule({
    providers: [
      provideRouter(routes),
      provideHttpClient(),
      provideHttpClientTesting(),
      ...(width ? [{ provide: MATCH_MEDIA, useValue: matchMediaAt(width) }] : []),
      ...providers,
    ],
  });
  TestBed.inject(LayoutModeService).set(mode);
  const harness = await RouterTestingHarness.create();
  await harness.navigateByUrl(url);
  return harness;
}

/** Polls through lazy loading and NgComponentOutlet, running change detection each time. */
function find(harness: RouterTestingHarness, selector: string): Promise<Element> {
  return vi.waitFor(
    () => {
      harness.detectChanges();
      const found = harness.routeNativeElement?.querySelector(selector);
      if (!found) {
        throw new Error(`no ${selector} yet`);
      }
      return found;
    },
    { timeout: 3000, interval: 10 },
  );
}

const LIST = '.list-pane > *';
const PANE_PAGE = '.detail-pane router-outlet + :not(.pane-empty)';
/** A page in the layout's primary outlet (`:scope >`: jsdom 27 mis-caches a bare `router-outlet + *`). */
const SCREEN = ':scope > router-outlet + *';

describe('AccountingLayoutComponent', () => {
  afterEach(() => localStorage.removeItem('hh.accounting.timelineView'));

  describe('calendar mode', () => {
    it('uses the 2:1 columns and shows the figures in the monthbar between › and the view toggle at 1100px in 日曆', async () => {
      localStorage.setItem('hh.accounting.timelineView', 'calendar');
      const harness = await start('panes', '/accounting?month=2026-10', 1100);
      await find(harness, '.dbody--calendar');
      const bar = await find(harness, '.monthbar');
      const order = Array.from(bar.children).map(el => el.className.split(' ')[0]);
      expect(order.indexOf('monthbar-figures')).toBeGreaterThan(order.indexOf('month-next'));
      expect(order.indexOf('monthbar-figures')).toBeLessThan(order.indexOf('view-toggle'));
      expect(bar.querySelector('.monthbar-figures')!.textContent).toContain('結餘');
      expect(harness.routeNativeElement!.querySelector('.list-pane .sum')).toBeNull();
    });

    describe('search and filter button below 1024 px (Task 5)', () => {
      const toggle = (root: Element) => root.querySelector<HTMLButtonElement>('app-page-header .cal-filters-toggle');

      it('sheet width 820 in 日曆: the layout header has the toggle and it flips overview.calendarFiltersOpen', async () => {
        localStorage.setItem('hh.accounting.timelineView', 'calendar');
        const harness = await start('sheet', '/accounting?month=2026-10', 820);
        await find(harness, '.dwrap--sheet > app-page-header .cal-filters-toggle');
        const root = harness.routeNativeElement!;
        const overview = TestBed.inject(AccountingOverviewService);
        expect(overview.calendarFiltersOpen()).toBe(false);
        expect(toggle(root)!.getAttribute('aria-expanded')).toBe('false');
        toggle(root)!.click();
        harness.detectChanges();
        expect(overview.calendarFiltersOpen()).toBe(true);
        expect(toggle(root)!.getAttribute('aria-expanded')).toBe('true');
        toggle(root)!.click();
        harness.detectChanges();
        expect(overview.calendarFiltersOpen()).toBe(false);
      });

      it('sheet 日曆 with the in-row panel open → panes: the panel is gone and .cal-search holds the search text', async () => {
        localStorage.setItem('hh.accounting.timelineView', 'calendar');
        const harness = await start('sheet', '/accounting?month=2026-10', 820);
        await find(harness, '.dwrap--sheet > app-page-header .cal-filters-toggle');
        const root = harness.routeNativeElement!;
        const http = TestBed.inject(HttpTestingController);
        TestBed.inject(CalendarPaneService).commands()!.setQuery('全聯');
        toggle(root)!.click();
        harness.detectChanges();
        (await find(harness, '.filter-toggle') as HTMLButtonElement).click();
        harness.detectChanges();
        expect(root.querySelector('.filter-panel')).not.toBeNull();
        TestBed.inject(LayoutModeService).set('panes');
        harness.detectChanges();
        await find(harness, '.cal-base .cal-search');
        expect(root.querySelector('.filter-panel')).toBeNull();
        expect(root.querySelector<HTMLInputElement>('.cal-base .cal-search')!.value).toBe('全聯');
        http.match(() => true);
      });

      it('panes mode has no toggle', async () => {
        localStorage.setItem('hh.accounting.timelineView', 'calendar');
        const harness = await start('panes', '/accounting?month=2026-10', 1100);
        await find(harness, '.cal-base .cal-search');
        expect(toggle(harness.routeNativeElement!)).toBeNull();
      });
    });

    it('renders no day rows under the grid in 日曆 at 1100px with a day selected', async () => {
      localStorage.setItem('hh.accounting.timelineView', 'calendar');
      const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
      await find(harness, '.dbody--calendar');
      await find(harness, '.list-pane button.cell[data-date="2026-10-21"]');
      // Answer the day / daily reads so a row, had one been rendered, would be in the DOM before the assertions.
      const http = TestBed.inject(HttpTestingController);
      // The day read waits for the preference and the accounts.
      http.match('/api/accounting/preference').forEach(req => req.flush(makePreference()));
      http.match('/api/accounting/accounts').forEach(req => req.flush([]));
      const day = makeEntry({ id: 77, entry_date: '2026-10-21', posted_date: '2026-10-21' });
      const reads = await vi.waitFor(() => {
        harness.detectChanges();
        const pending = http.match(r => r.url === '/api/accounting/entries');
        if (pending.length === 0) throw new Error('no day read yet');
        return pending;
      });
      reads.forEach(req => req.flush({ items: [day], total: 1, limit: 50, offset: 0 }));
      harness.detectChanges();
      const root = harness.routeNativeElement!;
      expect(root.querySelector('.list-pane .day-entries')).toBeNull();
      expect(root.querySelector('.list-pane [data-entry-id]')).toBeNull();
    });

    it('keeps the 清單 layout: no calendar columns, no monthbar figures, month card in the list', async () => {
      localStorage.setItem('hh.accounting.timelineView', 'list');
      const harness = await start('panes', '/accounting', 1440);
      await find(harness, '.list-pane .sum');
      const root = harness.routeNativeElement!;
      expect(root.querySelector('.dbody--calendar')).toBeNull();
      expect(root.querySelector('.monthbar-figures')).toBeNull();
    });

    describe('right pane', () => {
      const pane = () => TestBed.inject(CalendarPaneService);

      function click(element: Element): void {
        (element as HTMLElement).click();
      }

      it('shows 本月摘要 in calendar mode at 1100px with no day', async () => {
        localStorage.setItem('hh.accounting.timelineView', 'calendar');
        const harness = await start('panes', '/accounting?month=2026-10', 1100);
        await find(harness, '.cal-base app-month-overview');
        const root = harness.routeNativeElement!;
        const search = root.querySelector<HTMLInputElement>('.cal-base .cal-search')!;
        expect(search.placeholder).toBe('搜尋整月');
        expect(root.querySelector('.pane-empty')).toBeNull();
        expect(root.querySelector('app-calendar-day-panel')).toBeNull();
      });

      describe('lifted search box', () => {
        const input = (root: Element) => root.querySelector<HTMLInputElement>('.cal-base .cal-search')!;
        const type = (el: HTMLInputElement, value: string) => {
          el.value = value;
          el.dispatchEvent(new Event('input', { bubbles: true }));
        };

        it('a trailing space (or an IME composition) in the lifted box survives a pause longer than the debounce', async () => {
          vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
          try {
            localStorage.setItem('hh.accounting.timelineView', 'calendar');
            const harness = await start('panes', '/accounting?month=2026-10', 1100);
            await find(harness, '.cal-base .cal-search');
            const el = input(harness.routeNativeElement!);
            document.body.appendChild(harness.routeNativeElement!);
            const setQuery = vi.spyOn(pane().commands()!, 'setQuery');
            el.focus();
            type(el, '全聯 ');
            vi.advanceTimersByTime(400);
            harness.detectChanges();
            expect(setQuery).toHaveBeenLastCalledWith('全聯 ');
            expect(pane().search()).toBe('全聯');
            expect(input(harness.routeNativeElement!).value).toBe('全聯 ');

            setQuery.mockClear();
            el.dispatchEvent(new Event('compositionstart', { bubbles: true }));
            el.value = '全聯 ㄅ';
            el.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true }));
            vi.advanceTimersByTime(400);
            expect(setQuery).not.toHaveBeenCalled();
            el.dispatchEvent(new Event('compositionend', { bubbles: true }));
            vi.advanceTimersByTime(400);
            expect(setQuery).toHaveBeenCalledTimes(1);
            harness.routeNativeElement!.remove();
          } finally {
            vi.useRealTimers();
          }
        });

        it('typing in the lifted search box keeps focus in it while the base switches to results', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          await find(harness, '.cal-base .cal-search');
          const root = harness.routeNativeElement!;
          document.body.appendChild(root);
          try {
            const el = input(root);
            el.focus();
            type(el, '全聯');
            await find(harness, '.cal-base app-calendar-day-panel');
            expect(root.querySelector('app-month-overview')).toBeNull();
            expect(document.activeElement).toBe(input(root));
            expect(input(root).value).toBe('全聯');
          } finally {
            root.remove();
          }
        });

        it('typing in the filter bar shows the text in the lifted box; clearing it returns the summary and empties the box', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          await find(harness, '.cal-base .cal-search');
          const root = harness.routeNativeElement!;
          const bar = root.querySelector<HTMLInputElement>('.list-pane input[type=search]')!;
          type(bar, '全聯');
          await find(harness, '.cal-base app-calendar-day-panel');
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(input(root).value).toBe('全聯');
          });
          type(bar, '');
          await find(harness, '.cal-base app-month-overview');
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(input(root).value).toBe('');
          });
        });

        it('typing in 本月摘要 switches the base to the result list; picking a day shows the day panel; clearing the day returns to the results (Review Focus 2)', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          await find(harness, '.cal-base .cal-search');
          const root = harness.routeNativeElement!;
          const router = TestBed.inject(Router);
          type(root.querySelector<HTMLInputElement>('.list-pane input[type=search]')!, 'x');
          await find(harness, '.cal-base app-calendar-day-panel');
          expect(pane().search()).toBe('x');
          await router.navigateByUrl('/accounting?month=2026-10&day=2026-10-21');
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(root.querySelector('.cal-base .dp-step')).not.toBeNull();
          });
          await router.navigateByUrl('/accounting?month=2026-10');
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(root.querySelector('.cal-base app-calendar-day-panel')).not.toBeNull();
            expect(root.querySelector('.cal-base .dp-step')).toBeNull();
          });
          expect(pane().search()).toBe('x');
          expect(root.querySelector('.cal-base')!.textContent).toContain('「x」');
          expect(root.querySelector<HTMLInputElement>('.list-pane input[type=search]')!.value).toBe('x');
          expect(input(root).value).toBe('x');
        });

        it('leaves an Enter of a WebKit IME commit (keyCode 229, no isComposing) to the composition', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          await find(harness, '.cal-base .cal-search');
          const el = input(harness.routeNativeElement!);
          const setQuery = vi.spyOn(pane().commands()!, 'setQuery');
          el.value = '全聯';
          const enter = new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229, bubbles: true, cancelable: true } as KeyboardEventInit);
          el.dispatchEvent(enter);
          expect(enter.defaultPrevented).toBe(false);
          expect(setQuery).not.toHaveBeenCalled();
        });

        it('Esc in an empty lifted box is left alone; with text it empties and commits', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          await find(harness, '.cal-base .cal-search');
          const el = input(harness.routeNativeElement!);
          const setQuery = vi.spyOn(pane().commands()!, 'setQuery');
          const esc = () => {
            const event = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
            el.dispatchEvent(event);
            return event;
          };
          expect(esc().defaultPrevented).toBe(false);
          expect(setQuery).not.toHaveBeenCalled();
          el.value = '全聯';
          expect(esc().defaultPrevented).toBe(true);
          expect(el.value).toBe('');
          expect(setQuery).toHaveBeenCalledWith('');
        });
      });

      it('shows the day panel when the URL carries a day', async () => {
        const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
        const label = await find(harness, '.cal-base app-calendar-day-panel .dp-label');
        expect(label.textContent!.trim()).toBe('10/21 週三');
        const root = harness.routeNativeElement!;
        expect(root.querySelector('.cal-base .cal-top .cal-search')).not.toBeNull();
        expect(root.querySelector('app-month-overview')).toBeNull();
      });

      describe('top row (.cal-top)', () => {
        const input = (root: Element) => root.querySelector<HTMLInputElement>('.cal-base .cal-search')!;

        it('is there in summary, day and results bases', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          await find(harness, '.cal-base app-month-overview');
          const root = harness.routeNativeElement!;
          expect(root.querySelector('.cal-base > .cal-top .cal-filter')).not.toBeNull();
          await TestBed.inject(Router).navigateByUrl('/accounting?month=2026-10&day=2026-10-21');
          await find(harness, '.cal-base .dp-step');
          expect(root.querySelector('.cal-base > .cal-top .cal-search-box svg')).not.toBeNull();
          await TestBed.inject(Router).navigateByUrl('/accounting?month=2026-10');
          pane().commands()!.setQuery('咖啡');
          await find(harness, '.cal-base app-calendar-day-panel');
          expect(root.querySelector('.cal-base > .cal-top .cal-filter')).not.toBeNull();
        });

        it('篩選 calls toggleFilters with the button; chips show the count, × and 清除全部 call the commands', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          await find(harness, '.cal-base .cal-filter');
          const root = harness.routeNativeElement!;
          const real = pane().commands()!;
          const toggleFilters = vi.fn();
          const removeFilter = vi.fn();
          const clearFilters = vi.fn();
          pane().commands.set({ ...real, toggleFilters, removeFilter, clearFilters });
          const button = root.querySelector<HTMLButtonElement>('.cal-base .cal-filter')!;
          expect(button.getAttribute('aria-haspopup')).toBe('dialog');
          expect(button.textContent!.replace(/\s+/g, '')).toBe('篩選');
          button.click();
          expect(toggleFilters).toHaveBeenCalledWith(button);
          pane().chips.set([{ key: 'kind', label: '類型：支出' }, { key: 'account', label: '帳戶：測試帳戶' }]);
          harness.detectChanges();
          expect(button.textContent!.replace(/\s+/g, '')).toBe('篩選2');
          const chips = root.querySelectorAll('.cal-base app-filter-chips .filter-chip');
          expect(chips.length).toBe(2);
          chips[0].querySelector<HTMLButtonElement>('.chip-remove')!.click();
          expect(removeFilter).toHaveBeenCalledWith('kind');
          root.querySelector<HTMLButtonElement>('.cal-base .clear-all')!.click();
          expect(clearFilters).toHaveBeenCalled();
        });

        it('篩選 exposes the panel state: aria-expanded, and aria-controls naming the open panel', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          const button = (await find(harness, '.cal-base .cal-filter')) as HTMLButtonElement;
          const root = harness.routeNativeElement!;
          expect(button.getAttribute('aria-haspopup')).toBe('dialog');
          expect(button.getAttribute('aria-expanded')).toBe('false');
          expect(button.hasAttribute('aria-controls')).toBe(false);
          button.click();
          const panel = await find(harness, '.list-pane .filter-panel.popover');
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(button.getAttribute('aria-expanded')).toBe('true');
          });
          expect(button.getAttribute('aria-controls')).toBe(panel.id);
          expect(root.querySelector(`#${panel.id}`)).toBe(panel);
          button.click();
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(button.getAttribute('aria-expanded')).toBe('false');
          });
          expect(button.hasAttribute('aria-controls')).toBe(false);
        });

        it('Enter on a text with a day selected clears the day first, then sets the query', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
          await find(harness, '.cal-base .dp-step');
          const router = TestBed.inject(Router);
          const setQuery = vi.spyOn(pane().commands()!, 'setQuery');
          const el = input(harness.routeNativeElement!);
          el.value = '咖啡';
          el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
          await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10'));
          expect(setQuery).toHaveBeenCalledWith('咖啡');
          await find(harness, '.cal-base app-calendar-day-panel');
          expect(harness.routeNativeElement!.querySelector('.cal-base .dp-step')).toBeNull();
        });

        it('the 300 ms debounce commit with a day selected does the same', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
          await find(harness, '.cal-base .dp-step');
          const router = TestBed.inject(Router);
          const setQuery = vi.spyOn(pane().commands()!, 'setQuery');
          const el = input(harness.routeNativeElement!);
          vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
          try {
            el.value = '咖啡';
            el.dispatchEvent(new Event('input', { bubbles: true }));
            vi.advanceTimersByTime(400);
          } finally {
            vi.useRealTimers();
          }
          await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10'));
          expect(setQuery).toHaveBeenCalledWith('咖啡');
        });

        it('an empty commit with a day selected keeps the day', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
          await find(harness, '.cal-base .dp-step');
          const router = TestBed.inject(Router);
          const el = input(harness.routeNativeElement!);
          el.value = '   ';
          el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
          harness.detectChanges();
          expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-21');
          expect(pane().selectedDay()).toBe('2026-10-21');
        });

        it('Esc with a text and no day empties it and the base returns to the summary', async () => {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          await find(harness, '.cal-base .cal-search');
          pane().commands()!.setQuery('咖啡');
          await find(harness, '.cal-base app-calendar-day-panel');
          const el = input(harness.routeNativeElement!);
          el.value = '咖啡';
          el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
          await find(harness, '.cal-base app-month-overview');
          expect(pane().search()).toBe('');
        });
      });

      it('‹ › and 本月摘要 write the URL with replaceUrl', async () => {
        const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
        const router = TestBed.inject(Router);
        const navigate = vi.spyOn(router, 'navigate');
        click(await find(harness, '.dp-head [aria-label=後一天]'));
        await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-22'));
        expect(navigate).toHaveBeenLastCalledWith([], expect.objectContaining({ replaceUrl: true, queryParamsHandling: 'merge' }));
        await vi.waitFor(() => expect(pane().selectedDay()).toBe('2026-10-22'));
        click(await find(harness, '.dp-head .dp-summary'));
        await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10'));
        expect(navigate).toHaveBeenLastCalledWith([], expect.objectContaining({ replaceUrl: true }));
        await find(harness, '.cal-base app-month-overview');
      });

      it('› on the last day of the month moves to the next month', async () => {
        const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-31', 1100);
        const router = TestBed.inject(Router);
        click(await find(harness, '.dp-head [aria-label=後一天]'));
        await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-11&day=2026-11-01'));
      });

      it('a next-month due row in 這個月要處理 writes the next month and its day', async () => {
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(new Date(2026, 9, 28, 12, 0, 0));
        try {
          localStorage.setItem('hh.accounting.timelineView', 'calendar');
          const harness = await start('panes', '/accounting?month=2026-10', 1100);
          await find(harness, '.cal-base app-month-overview');
          expect(pane().today()).toBe('2026-10-28');
          pane().monthDues.set([{ key: 'due-9', accountId: 9, name: '測試卡', date: '2026-11-03', amountText: '$800' }]);
          click(await find(harness, '.todo-bill'));
          const router = TestBed.inject(Router);
          await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-11&day=2026-11-03'));
        } finally {
          vi.useRealTimers();
        }
      });

      it('shows exactly one 本月摘要 and no 近期到期 at 1440px in 日曆 (showOverview stands down)', async () => {
        localStorage.setItem('hh.accounting.timelineView', 'calendar');
        const harness = await start('panes', '/accounting?month=2026-10', 1440);
        await find(harness, '.cal-base app-month-overview');
        const root = harness.routeNativeElement!;
        expect(root.querySelectorAll('app-month-overview').length).toBe(1);
        expect(root.querySelector('.cal-search')).not.toBeNull();
        expect(root.querySelector('.detail-pane')!.textContent).not.toContain('近期到期');
        expect(root.querySelector('.pane-empty')).toBeNull();
      });

      it('＋ 在這天記一筆 opens the form with date, month and day', async () => {
        const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
        const router = TestBed.inject(Router);
        click(await find(harness, '.dp-add'));
        await vi.waitFor(() => expect(router.url).toBe('/accounting/entry?date=2026-10-21&month=2026-10&day=2026-10-21'));
      });

      it('a day-panel row opens the entry with month and day kept', async () => {
        const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
        await find(harness, 'app-calendar-day-panel .dp-label');
        pane().dayRows.set(buildDays([makeEntry({ id: 7, entry_date: '2026-10-21' })], 'TWD', false)[0].rows);
        const router = TestBed.inject(Router);
        click(await find(harness, 'app-calendar-day-panel .dp-row[data-entry-id="7"]'));
        await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/7?month=2026-10&day=2026-10-21'));
      });

      it('wires the day panel: 重試 → retryDay, and 這天沒有符合條件的記錄 while a filter is active', async () => {
        const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
        await find(harness, 'app-calendar-day-panel .dp-label');
        const retryDay = vi.fn();
        pane().commands.set({ ...pane().commands()!, retryDay });
        pane().dayState.set('error');
        click(await find(harness, '.cal-base .dp-retry'));
        expect(retryDay).toHaveBeenCalledTimes(1);

        pane().dayState.set('ready');
        pane().filtered.set(true);
        await vi.waitFor(() => {
          harness.detectChanges();
          expect(harness.routeNativeElement!.querySelector('.cal-base .dp-empty')?.textContent?.trim()).toBe('這天沒有符合條件的記錄');
        });
      });

      it('wires the month search results: 重試 → retrySearch, 載入更多 → loadMore (offset 50), day nets in the main currency', async () => {
        localStorage.setItem('hh.accounting.timelineView', 'calendar');
        const harness = await start('panes', '/accounting?month=2026-10', 1100);
        await find(harness, '.cal-base .cal-search');
        const http = TestBed.inject(HttpTestingController);
        http.match('/api/accounting/preference').forEach(req => req.flush(makePreference({ main_currency: 'USD' })));
        http.match('/api/accounting/accounts').forEach(req => req.flush([]));
        await vi.waitFor(() => expect(pane().mainCurrency()).toBe('USD'));
        const real = pane().commands()!;
        const retrySearch = vi.fn(() => real.retrySearch());
        const loadMore = vi.fn(() => real.loadMore());
        pane().commands.set({ ...real, retrySearch, loadMore });
        const searchRead = (offset: string) =>
          vi.waitFor(() => {
            harness.detectChanges();
            const [req] = http.match(r => r.url === '/api/accounting/entries' && r.params.get('q') === '全聯' && r.params.get('offset') === offset);
            if (!req) throw new Error(`no search read at ${offset} yet`);
            return req;
          });

        pane().commands()!.setQuery('全聯');
        (await searchRead('0')).flush('boom', { status: 500, statusText: 'Server Error' });
        click(await find(harness, '.cal-base app-calendar-day-panel .dp-retry'));
        expect(retrySearch).toHaveBeenCalledTimes(1);

        const items = Array.from({ length: 50 }, (_, i) => makeEntry({ id: i + 1, name: '全聯', currency: 'USD', amount: '-2.0000', entry_date: '2026-10-05' }));
        (await searchRead('0')).flush({ items, total: 60, limit: 50, offset: 0 });
        const net = await find(harness, '.cal-base .dp-day b');
        expect(net.textContent!.trim()).toBe(formatSigned(-100, 'USD'));
        click(await find(harness, '.cal-base .dp-more'));
        expect(loadMore).toHaveBeenCalledTimes(1);
        (await searchRead('50')).flush({ items: [], total: 60, limit: 50, offset: 50 });
      });

      describe('entry drawer', () => {
        const ENTRY = '/accounting/entries/5?month=2026-10&day=2026-10-21';

        function key(target: Element, name: string, init: KeyboardEventInit = {}): KeyboardEvent {
          const event = new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true, ...init });
          target.dispatchEvent(event);
          return event;
        }

        function calBase(harness: RouterTestingHarness): HTMLElement {
          return harness.routeNativeElement!.querySelector<HTMLElement>('.cal-base')!;
        }

        /** Answers the drawer page's detail read; resolves to the page's own ✕ (the drawer draws none). */
        async function answerDetail(harness: RouterTestingHarness, id: number): Promise<HTMLButtonElement> {
          const http = TestBed.inject(HttpTestingController);
          return (await vi.waitFor(() => {
            http.match(`/api/accounting/entries/${id}`).forEach(req => req.flush(makeEntryDetail({ id })));
            return find(harness, '.pane-host.drawer .close[aria-label="關閉（Esc）"]');
          })) as HTMLButtonElement;
        }

        /**
         * The day panel of 10/21 with one row (id 7); clicking it (focused, as a real click leaves it) opens the drawer.
         * The detail is still loading, so the dialog itself takes focus.
         */
        async function openFromRow(harness: RouterTestingHarness): Promise<{ row: HTMLElement; drawer: Element }> {
          await find(harness, 'app-calendar-day-panel .dp-label');
          pane().dayRows.set(buildDays([makeEntry({ id: 7, entry_date: '2026-10-21' })], 'TWD', false)[0].rows);
          const row = (await find(harness, 'app-calendar-day-panel .dp-row[data-entry-id="7"]')) as HTMLElement;
          row.focus();
          row.click();
          const router = TestBed.inject(Router);
          await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/7?month=2026-10&day=2026-10-21'));
          const drawer = await find(harness, '.pane-host.drawer');
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(document.activeElement).toBe(drawer);
          });
          return { row, drawer };
        }

        beforeEach(() => localStorage.setItem('hh.accounting.timelineView', 'calendar'));

        it('renders the entry as a drawer over the day panel at 1100px, day panel still mounted and inert', async () => {
          const harness = await start('panes', ENTRY, 1100);
          const drawer = await find(harness, '.pane-host.drawer');
          expect(drawer.getAttribute('role')).toBe('dialog');
          expect(drawer.getAttribute('aria-modal')).toBe('true');
          expect(drawer.getAttribute('aria-label')).toBe('記錄詳情');
          await find(harness, '.cal-base app-calendar-day-panel');
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(calBase(harness).hasAttribute('inert')).toBe(true);
          });
          const root = harness.routeNativeElement!;
          expect(root.querySelector('.sheet-grip--active')).toBeNull();
          expect(root.querySelector('.list-pane')!.hasAttribute('inert')).toBe(false);
          // One dialog: the pane itself carries no role / aria-modal outside the 760–1023 px sheet.
          const detail = root.querySelector('.detail-pane')!;
          expect(detail.getAttribute('role')).toBeNull();
          expect(detail.getAttribute('aria-modal')).toBeNull();
          expect(root.querySelectorAll('[aria-modal="true"]').length).toBe(1);
          // No ✕ of the drawer's own: exactly one 關閉, the page's.
          await answerDetail(harness, 5);
          expect(root.querySelector('.drawer-close')).toBeNull();
          expect(root.querySelectorAll('.detail-pane [aria-label^="關閉"]').length).toBe(1);
        });

        it('clips the drawer only for a loaded entry detail: not while it loads or after it fails, never for the reminder centre or the group page', async () => {
          const css = readFileSync(join(process.cwd(), 'src/app/components/accounting/accounting-layout/accounting-layout.scss'), 'utf8');
          // The selector the stylesheet clips the drawer with, matched against the live DOM.
          const clipped = css.match(/\n(\.pane-host\.drawer:has\([^{]*\)) \{/)?.[1] ?? '.no-clipped-rule';
          const harness = await start('panes', ENTRY, 1100);
          const router = TestBed.inject(Router);
          const http = TestBed.inject(HttpTestingController);
          const drawer = await find(harness, '.pane-host.drawer');
          await find(harness, '.pane-host.drawer app-entry-detail');
          expect(drawer.matches('.pane-host.drawer')).toBe(true);
          // Loading: the default drawer pads the page's loading state.
          expect(drawer.matches(clipped)).toBe(false);
          await answerDetail(harness, 5);
          expect(drawer.matches(clipped)).toBe(true);

          // Another entry that fails to load: 讀取失敗 sits in the padded default drawer.
          await router.navigateByUrl('/accounting/entries/6?month=2026-10&day=2026-10-21');
          await vi.waitFor(() => {
            http.match('/api/accounting/entries/6').forEach(req => req.flush('boom', { status: 500, statusText: 'Server Error' }));
            harness.detectChanges();
            expect(drawer.querySelector('.page-load-error')).not.toBeNull();
          });
          expect(drawer.matches(clipped)).toBe(false);

          await router.navigateByUrl('/accounting/reminders');
          await find(harness, '.pane-host.drawer app-accounting-reminders');
          expect(drawer.matches(clipped)).toBe(false);

          await router.navigateByUrl('/accounting/entries/5/group?month=2026-10&day=2026-10-21');
          await find(harness, '.pane-host.drawer app-split-group');
          expect(drawer.matches(clipped)).toBe(false);
        });

        it("focuses the page's own ✕ when the drawer opens over a page already shown (清單 → 日曆 with an entry open)", async () => {
          localStorage.setItem('hh.accounting.timelineView', 'list');
          const harness = await start('panes', ENTRY.replace('&day=2026-10-21', ''), 1100);
          const http = TestBed.inject(HttpTestingController);
          const close = (await vi.waitFor(() => {
            http.match('/api/accounting/entries/5').forEach(req => req.flush(makeEntryDetail({ id: 5 })));
            return find(harness, '.detail-pane .close[aria-label="關閉"]');
          })) as HTMLButtonElement;
          expect(harness.routeNativeElement!.querySelector('.pane-host.drawer')).toBeNull();
          ((await find(harness, '.view-toggle [role=radio]:nth-child(2)')) as HTMLButtonElement).click();
          await find(harness, '.pane-host.drawer');
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(document.activeElement).toBe(harness.routeNativeElement!.querySelector('.pane-host.drawer [data-pane-close]'));
          });
        });

        it('✕ and Esc close the drawer back to the day with the same history move and return focus to the day-panel row that opened it', async () => {
          const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
          const router = TestBed.inject(Router);
          // As the app's initial navigation does: popstate (Back, historyGo) drives the router.
          router.setUpLocationChangeListener();
          const back = vi.spyOn(TestBed.inject(Location), 'back');
          let { row } = await openFromRow(harness);
          expect(calBase(harness).hasAttribute('inert')).toBe(true);

          // The page's own ✕ (entry detail 關閉): back to the day it was opened from, history not grown.
          (await answerDetail(harness, 7)).click();
          expect(back).toHaveBeenCalledTimes(1);
          await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-21'));
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(harness.routeNativeElement!.querySelector('.pane-host.drawer')).toBeNull();
            expect(calBase(harness).hasAttribute('inert')).toBe(false);
            expect(document.activeElement).toBe(row);
          });

          // Esc presses that same ✕: the same history move.
          ({ row } = await openFromRow(harness));
          await answerDetail(harness, 7);
          const escape = key(document.activeElement!, 'Escape');
          expect(escape.defaultPrevented).toBe(true);
          expect(back).toHaveBeenCalledTimes(2);
          await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-21'));
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(calBase(harness).hasAttribute('inert')).toBe(false);
            expect(document.activeElement).toBe(row);
          });
        });

        it('Esc after a grid click changed the day: the same back as ✕, the new day written in place, the selected grid cell focused', async () => {
          const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
          const router = TestBed.inject(Router);
          router.setUpLocationChangeListener();
          const back = vi.spyOn(TestBed.inject(Location), 'back');
          const { drawer } = await openFromRow(harness);
          await answerDetail(harness, 7);
          ((await find(harness, '.list-pane button.cell[data-date="2026-10-23"]')) as HTMLButtonElement).click();
          await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/7?month=2026-10&day=2026-10-23'));
          pane().dayRows.set([]);
          harness.detectChanges();
          const navigate = vi.spyOn(router, 'navigate');

          expect(key(drawer, 'Escape').defaultPrevented).toBe(true);
          expect(back).toHaveBeenCalledTimes(1);
          await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-23'));
          expect(navigate).toHaveBeenCalledWith([], {
            queryParams: { month: '2026-10', day: '2026-10-23' }, queryParamsHandling: 'merge', replaceUrl: true,
          });
          await vi.waitFor(() => {
            harness.detectChanges();
            const cell = harness.routeNativeElement!.querySelector('.list-pane .cell.sel');
            expect(cell?.getAttribute('data-date')).toBe('2026-10-23');
            expect(document.activeElement).toBe(cell);
          });
        });

        it('Esc while the page is still loading (no ✕ yet) closes to the day shown now and focuses the selected grid cell', async () => {
          const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
          const router = TestBed.inject(Router);
          const { row, drawer } = await openFromRow(harness);
          ((await find(harness, '.list-pane button.cell[data-date="2026-10-23"]')) as HTMLButtonElement).click();
          await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/7?month=2026-10&day=2026-10-23'));
          // The new day's rows (its read is not answered here) replace 10/21's: the opener row goes.
          pane().dayRows.set([]);
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(row.isConnected).toBe(false);
          });
          expect(harness.routeNativeElement!.querySelector('.pane-host.drawer')).toBe(drawer);

          key(drawer, 'Escape');
          await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-23'));
          await vi.waitFor(() => {
            harness.detectChanges();
            const cell = harness.routeNativeElement!.querySelector('.list-pane .cell.sel');
            expect(cell?.getAttribute('data-date')).toBe('2026-10-23');
            expect(document.activeElement).toBe(cell);
          });
        });

        it("the page's ✕ after a grid click changed the day goes back once, writes the new day in place and focuses the selected grid cell", async () => {
          const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
          const router = TestBed.inject(Router);
          router.setUpLocationChangeListener();
          const back = vi.spyOn(TestBed.inject(Location), 'back');
          await openFromRow(harness);
          const close = await answerDetail(harness, 7);
          ((await find(harness, '.list-pane button.cell[data-date="2026-10-23"]')) as HTMLButtonElement).click();
          await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/7?month=2026-10&day=2026-10-23'));
          pane().dayRows.set([]);
          harness.detectChanges();
          const navigate = vi.spyOn(router, 'navigate');

          close.click();
          // Back lands on 10/21 (history not grown); the day shown now then replaces it, so the next Back leaves 日曆.
          expect(back).toHaveBeenCalledTimes(1);
          await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-23'));
          expect(navigate).toHaveBeenCalledWith([], {
            queryParams: { month: '2026-10', day: '2026-10-23' }, queryParamsHandling: 'merge', replaceUrl: true,
          });
          await vi.waitFor(() => {
            harness.detectChanges();
            const cell = harness.routeNativeElement!.querySelector('.list-pane .cell.sel');
            expect(cell?.getAttribute('data-date')).toBe('2026-10-23');
            expect(document.activeElement).toBe(cell);
          });
        });

        describe('↑ ↓ steps over real history (router over a SpyLocation driven by popstate)', () => {
          const DAY_21 = '/accounting?month=2026-10&day=2026-10-21';
          const DAY_19 = '/accounting?month=2026-10&day=2026-10-19';
          const at = (id: number, day: string) => `/accounting/entries/${id}?month=2026-10&day=${day}`;
          /** 10/21: rows 7, 8, 9; 10/19: rows 11, 12 (newest first, as the API orders them). */
          const ENTRIES: LedgerEntry[] = [
            ...[7, 8, 9].map(id => makeEntry({ id, entry_date: '2026-10-21', posted_date: '2026-10-21' })),
            ...[11, 12].map(id => makeEntry({ id, entry_date: '2026-10-19', posted_date: '2026-10-19' })),
          ];
          /** The entries the reads answer with (a test may swap in a split). */
          let entries = ENTRIES;
          beforeEach(() => (entries = ENTRIES));

          /** Answers the timeline's reads (preference, accounts, a day's rows, the neighbour-day probe) and the drawer's detail reads. */
          function serve(): void {
            const http = TestBed.inject(HttpTestingController);
            http.match('/api/accounting/preference').forEach(req => req.flush(makePreference()));
            http.match('/api/accounting/accounts').forEach(req => req.flush([]));
            http.match(req => req.url === '/api/accounting/entries').forEach(req => {
              const from = req.request.params.get('date_from') ?? '0000-00-00';
              const to = req.request.params.get('date_to') ?? '9999-99-99';
              const limit = Number(req.request.params.get('limit') ?? 50);
              const items = entries.filter(entry => entry.entry_date >= from && entry.entry_date <= to).slice(0, limit);
              req.flush({ items, total: items.length, limit, offset: 0 });
            });
            http.match(req => /^\/api\/accounting\/entries\/\d+$/.test(req.url)).forEach(req => {
              const entry = entries.find(item => item.id === Number(req.request.url.split('/').pop()))!;
              const members = entry.group ? entries.filter(item => item.group?.id === entry.group!.id).map(item => makeGroupMember(item)) : [];
              req.flush(makeEntryDetail({ ...entry, group_members: members }));
            });
          }

          /** Polls (serving the reads each time) until `check` passes. */
          function serving<T>(harness: RouterTestingHarness, check: () => T): Promise<T> {
            return vi.waitFor(
              () => {
                serve();
                harness.detectChanges();
                return check();
              },
              { timeout: 3000, interval: 10 },
            );
          }

          function present(harness: RouterTestingHarness, selector: string): Promise<HTMLElement> {
            return serving(harness, () => {
              const found = harness.routeNativeElement?.querySelector<HTMLElement>(selector);
              if (!found) {
                throw new Error(`no ${selector} yet`);
              }
              return found;
            });
          }

          /** The browser history entries after SpyLocation's initial blank one, and the current index among them. */
          function history(): { paths: string[]; index: number } {
            const stack = TestBed.inject(Location) as unknown as { _history: { path: string }[]; _historyIndex: number };
            return { paths: stack._history.slice(1).map(state => state.path), index: stack._historyIndex - 1 };
          }

          const CLOSE = '.pane-host.drawer .close[aria-label="關閉（Esc）"]';

          /** 日曆 on 10/21 at 1100 px; the day panel's row `id` clicked, the drawer open on it (a push, as every row open). */
          async function openRow(id: number): Promise<{ harness: RouterTestingHarness; router: Router }> {
            const harness = await start('panes', DAY_21, 1100, [provideLocationMocks()]);
            const router = TestBed.inject(Router);
            router.setUpLocationChangeListener();
            expect(TestBed.inject(Location)).toBeInstanceOf(SpyLocation);
            (await present(harness, `app-calendar-day-panel .dp-row[data-entry-id="${id}"]`)).click();
            await serving(harness, () => expect(router.url).toBe(at(id, '2026-10-21')));
            expect(history()).toEqual({ paths: [DAY_21, at(id, '2026-10-21')], index: 1 });
            return { harness, router };
          }

          it('↓ twice then ✕: each step replaced the entry, so ✕ closes back to the day and the next Back leaves 日曆', async () => {
            const { harness, router } = await openRow(7);
            for (const next of [8, 9]) {
              key(await present(harness, CLOSE), 'ArrowDown');
              await serving(harness, () => expect(router.url).toBe(at(next, '2026-10-21')));
            }
            expect(history()).toEqual({ paths: [DAY_21, at(9, '2026-10-21')], index: 1 });

            (await present(harness, CLOSE)).click();
            await serving(harness, () => {
              expect(router.url).toBe(DAY_21);
              expect(harness.routeNativeElement!.querySelector('.pane-host.drawer')).toBeNull();
            });
            // One entry back from the opened entry: the calendar is the current entry, nothing ahead of it but the page.
            expect(history()).toEqual({ paths: [DAY_21, at(9, '2026-10-21')], index: 0 });
          });

          it('↓ onto a split row opens its group view in place; its ✕ closes back to the day and the next Back leaves 日曆', async () => {
            const split: EntryGroupSummary = {
              id: 4, kind: 'split', name: null, merchant: null, description: null, count: 2, total: '-200.0000', currency: 'TWD',
            };
            entries = [
              ENTRIES[0],
              ...[8, 10].map(id => makeEntry({ id, entry_date: '2026-10-21', posted_date: '2026-10-21', amount: '-100.0000', group: split })),
              ENTRIES[2],
            ];
            const { harness, router } = await openRow(7);
            key(await present(harness, CLOSE), 'ArrowDown');
            await serving(harness, () => expect(router.url).toBe('/accounting/entries/8/group?month=2026-10&day=2026-10-21'));
            expect(history()).toEqual({ paths: [DAY_21, '/accounting/entries/8/group?month=2026-10&day=2026-10-21'], index: 1 });

            (await present(harness, '.pane-host.drawer .split-group .close[aria-label="關閉"]')).click();
            await serving(harness, () => {
              expect(router.url).toBe(DAY_21);
              expect(harness.routeNativeElement!.querySelector('.pane-host.drawer')).toBeNull();
            });
            expect(history()).toEqual({ paths: [DAY_21, '/accounting/entries/8/group?month=2026-10&day=2026-10-21'], index: 0 });
          });

          it('下一筆 / 上一筆 by keyboard keep focus on that button of the newly shown entry, and ↓ keeps stepping from it', async () => {
            const { harness, router } = await openRow(7);
            const drawer = await present(harness, '.pane-host.drawer');
            await present(harness, CLOSE);
            const next = await present(harness, '.pane-host.drawer .drawer-bar .step-next');
            next.focus();
            next.click();
            await serving(harness, () => {
              expect(router.url).toBe(at(8, '2026-10-21'));
              expect(drawer.querySelector('.dcompact')).not.toBeNull();
              expect(document.activeElement).toBe(drawer.querySelector('.drawer-bar .step-next'));
            });
            // ↓ from the focused button (the layout's drawer keys) steps again, focus still on 下一筆.
            key(document.activeElement!, 'ArrowDown');
            await serving(harness, () => {
              expect(router.url).toBe(at(9, '2026-10-21'));
              expect(drawer.querySelector('.dcompact')).not.toBeNull();
              expect(document.activeElement).toBe(drawer.querySelector('.drawer-bar .step-next'));
            });
            const prev = drawer.querySelector<HTMLElement>('.drawer-bar .step-prev')!;
            prev.focus();
            prev.click();
            await serving(harness, () => {
              expect(router.url).toBe(at(8, '2026-10-21'));
              expect(drawer.querySelector('.dcompact')).not.toBeNull();
              expect(document.activeElement).toBe(drawer.querySelector('.drawer-bar .step-prev'));
            });
          });

          it('↓ from a foot action lands focus on the bar ✕ of the next entry (the action it left is gone)', async () => {
            const { harness, router } = await openRow(7);
            const drawer = await present(harness, '.pane-host.drawer');
            const copy = await present(harness, '.pane-host.drawer .drawer-foot .action-copy');
            copy.focus();
            key(copy, 'ArrowDown');
            await serving(harness, () => {
              expect(router.url).toBe(at(8, '2026-10-21'));
              expect(drawer.querySelector('.dcompact')).not.toBeNull();
              expect(document.activeElement).toBe(drawer.querySelector(CLOSE.replace('.pane-host.drawer ', '')));
            });
          });

          it('下一筆 onto a split row keeps focus inside the drawer while its group view replaces the detail', async () => {
            const split: EntryGroupSummary = {
              id: 4, kind: 'split', name: null, merchant: null, description: null, count: 2, total: '-200.0000', currency: 'TWD',
            };
            entries = [
              ENTRIES[0],
              ...[8, 10].map(id => makeEntry({ id, entry_date: '2026-10-21', posted_date: '2026-10-21', amount: '-100.0000', group: split })),
              ENTRIES[2],
            ];
            const { harness, router } = await openRow(7);
            const drawer = await present(harness, '.pane-host.drawer');
            const next = await present(harness, '.pane-host.drawer .drawer-bar .step-next');
            next.focus();
            next.click();
            await serving(harness, () => {
              expect(router.url).toBe('/accounting/entries/8/group?month=2026-10&day=2026-10-21');
              expect(drawer.querySelector('app-split-group')).not.toBeNull();
              expect(drawer.contains(document.activeElement)).toBe(true);
            });
          });

          it('↓ past the last row crosses to the earlier day; ✕ closes onto that new day and the next Back leaves 日曆', async () => {
            const { harness, router } = await openRow(9);
            key(await present(harness, CLOSE), 'ArrowDown');
            await serving(harness, () => expect(router.url).toBe(at(11, '2026-10-19')));
            expect(history()).toEqual({ paths: [DAY_21, at(11, '2026-10-19')], index: 1 });

            (await present(harness, CLOSE)).click();
            await serving(harness, () => {
              expect(router.url).toBe(DAY_19);
              expect(harness.routeNativeElement!.querySelector('.pane-host.drawer')).toBeNull();
            });
            expect(history()).toEqual({ paths: [DAY_19, at(11, '2026-10-19')], index: 0 });
          });
        });

        it('keeps N working inside the drawer (data-global-shortcuts) and does not trap a pointer click on the grid', async () => {
          const harness = await start('panes', ENTRY, 1100);
          const router = TestBed.inject(Router);
          const drawer = await find(harness, '.pane-host.drawer');
          expect(drawer.hasAttribute('data-global-shortcuts')).toBe(true);
          // The shell's OPEN_MODAL: a modal without data-global-shortcuts would swallow N.
          expect(document.querySelector('[aria-modal="true"]:not([data-global-shortcuts])')).toBeNull();
          ((await find(harness, '.list-pane button.cell[data-date="2026-10-23"]')) as HTMLButtonElement).click();
          await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/5?month=2026-10&day=2026-10-23'));
          harness.detectChanges();
          expect(harness.routeNativeElement!.querySelector('.pane-host.drawer')).not.toBeNull();
          expect(harness.routeNativeElement!.querySelector('.list-pane')!.hasAttribute('inert')).toBe(false);
        });

        it('wraps Tab inside the drawer', async () => {
          const harness = await start('panes', ENTRY, 1100);
          const drawer = (await find(harness, '.pane-host.drawer')) as HTMLElement;
          await answerDetail(harness, 5);
          const last = document.createElement('button');
          last.textContent = '最後';
          drawer.appendChild(last);
          const first = focusables(drawer)[0];
          expect(first).not.toBe(last);

          last.focus();
          const tab = key(last, 'Tab');
          expect(tab.defaultPrevented).toBe(true);
          expect(document.activeElement).toBe(first);
          const back = key(first, 'Tab', { shiftKey: true });
          expect(back.defaultPrevented).toBe(true);
          expect(document.activeElement).toBe(last);
          last.remove();
        });

        it('widens the drawer for the entry form', async () => {
          const harness = await start('panes', '/accounting/entry?date=2026-10-21&month=2026-10&day=2026-10-21', 1100);
          const drawer = await find(harness, '.pane-host.drawer.drawer--form');
          const formClose = await find(harness, '.pane-host.drawer--form .entry-form .topbar .cancel');
          // One ✕: the form's own (取消, data-pane-close); the drawer adds none.
          expect(harness.routeNativeElement!.querySelector('.drawer-close')).toBeNull();
          expect(drawer.querySelectorAll('[data-pane-close]').length).toBe(1);
          expect(drawer.querySelectorAll('[aria-label="取消"]').length).toBe(1);
          expect(drawer.querySelectorAll('[aria-label="關閉"]').length).toBe(0);
          await vi.waitFor(() => expect(document.activeElement).toBe(formClose));
        });

        it('↑ ↓ inside the drawer call stepEntry and the document-level row stepping stands down', async () => {
          const harness = await start('panes', ENTRY, 1100);
          const router = TestBed.inject(Router);
          await find(harness, '.list-pane button.cell[data-date="2026-10-21"]');
          const close = await answerDetail(harness, 5);
          const stepEntry = vi.fn();
          pane().commands.set({ ...pane().commands()!, stepEntry });

          expect(key(close, 'ArrowDown').defaultPrevented).toBe(true);
          expect(stepEntry).toHaveBeenLastCalledWith(1);
          expect(key(close, 'ArrowUp').defaultPrevented).toBe(true);
          expect(stepEntry).toHaveBeenLastCalledWith(-1);

          // A field inside the drawer keeps its own arrows.
          const field = document.createElement('input');
          close.parentElement!.appendChild(field);
          expect(key(field, 'ArrowDown').defaultPrevented).toBe(false);
          field.remove();
          expect(stepEntry).toHaveBeenCalledTimes(2);

          // Outside the drawer ↑ ↓ stand down without being swallowed: the page still scrolls.
          const navigate = vi.spyOn(router, 'navigate');
          const rows = addRows(harness, [5, 6, 7]);
          expect(press('ArrowDown').defaultPrevented).toBe(false);
          expect(press('ArrowUp').defaultPrevented).toBe(false);
          rows.remove();
          expect(navigate).not.toHaveBeenCalled();
          expect(router.url).toBe(ENTRY);
          expect(stepEntry).toHaveBeenCalledTimes(2);
        });

        it('↑ ↓ on a button of the entry form in the drawer neither step nor navigate (unsaved edits stay)', async () => {
          const FORM = '/accounting/entries/5/edit?month=2026-10&day=2026-10-21';
          const harness = await start('panes', FORM, 1100);
          const router = TestBed.inject(Router);
          const button = await find(harness, '.pane-host.drawer--form .entry-form .topbar .cancel');
          const stepEntry = vi.fn();
          pane().commands.set({ ...pane().commands()!, stepEntry });
          const navigate = vi.spyOn(router, 'navigate');

          expect(key(button, 'ArrowDown').defaultPrevented).toBe(false);
          expect(key(button, 'ArrowUp').defaultPrevented).toBe(false);
          expect(stepEntry).not.toHaveBeenCalled();
          expect(navigate).not.toHaveBeenCalled();
          expect(router.url).toBe(FORM);
        });

        it('↓ in the reminder centre over the calendar opens a reminder row, never a row of the inert day panel under it', async () => {
          const harness = await start('panes', '/accounting?month=2026-10&day=2026-10-21', 1100);
          const router = TestBed.inject(Router);
          await find(harness, 'app-calendar-day-panel .dp-label');
          await router.navigateByUrl('/accounting/reminders');
          const page = await find(harness, '.pane-host.drawer app-accounting-reminders');
          pane().dayRows.set(buildDays([makeEntry({ id: 7, entry_date: '2026-10-21' })], 'TWD', false)[0].rows);
          await find(harness, '.cal-base[inert] app-calendar-day-panel .dp-row[data-entry-id="7"]');
          const expanded = document.createElement('div');
          for (const id of [72, 74]) {
            const row = document.createElement('button');
            row.dataset['entryId'] = String(id);
            expanded.appendChild(row);
          }
          page.appendChild(expanded);

          expect(press('ArrowDown').defaultPrevented).toBe(true);
          await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/72'));
          expect((TestBed.inject(Location).getState() as Record<string, unknown>)['closeTo']).toBe('reminders');
        });

        it("moves focus from the removed detail ✕ to the form ✕ when the drawer switches from a detail to the form", async () => {
          const harness = await start('panes', ENTRY, 1100);
          const close = await answerDetail(harness, 5);
          close.focus();
          await TestBed.inject(Router).navigateByUrl('/accounting/entries/5/edit?month=2026-10&day=2026-10-21');
          const formClose = await find(harness, '.pane-host.drawer--form .entry-form .topbar .cancel');
          expect(close.isConnected).toBe(false);
          await vi.waitFor(() => expect(document.activeElement).toBe(formClose));
        });

        it('keeps the 820px sheet behaviour untouched in 日曆', async () => {
          const harness = await start('sheet', ENTRY, 820);
          const sheet = await find(harness, '.detail-pane.open');
          expect(sheet.getAttribute('role')).toBe('dialog');
          expect(sheet.getAttribute('aria-modal')).toBe('true');
          const root = harness.routeNativeElement!;
          expect(root.querySelector('.sheet-grip--active')).not.toBeNull();
          expect(root.querySelector('.drawer')).toBeNull();
          expect(root.querySelector('.pane-host')!.getAttribute('aria-modal')).toBeNull();
          expect(root.querySelector('.pane-host')!.hasAttribute('tabindex')).toBe(false);
        });

        it('the month navigator ‹ › keeps the drawer open and drops the day (Review Focus 1)', async () => {
          const harness = await start('panes', ENTRY, 1100);
          const router = TestBed.inject(Router);
          const drawer = await find(harness, '.pane-host.drawer');
          await find(harness, '.cal-base app-calendar-day-panel');
          await vi.waitFor(() => expect(drawer.contains(document.activeElement)).toBe(true));
          const prev = (await find(harness, '.list-pane .month-prev')) as HTMLButtonElement;
          // A pointer click leaves focus on the navigator; the drawer never pulls it back.
          prev.focus();
          prev.click();
          await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/5?month=2026-09'));
          await find(harness, '.cal-base app-month-overview');
          expect(harness.routeNativeElement!.querySelector('.pane-host.drawer')).toBe(drawer);
          await vi.waitFor(() => {
            harness.detectChanges();
            expect(calBase(harness).hasAttribute('inert')).toBe(true);
          });
          await new Promise(resolve => setTimeout(resolve, 20));
          harness.detectChanges();
          expect(document.activeElement).toBe(prev);
        });
      });
    });
  });

  describe('empty pane', () => {
    // 清單: the ≥ 1280 px overview and the one-line empty copy (日曆's right pane is the calendar describe's).
    beforeEach(() => localStorage.setItem('hh.accounting.timelineView', 'list'));

    it('shows the month overview instead of the empty copy at 1440px on /accounting', async () => {
      const harness = await start('panes', '/accounting', 1440);
      await find(harness, 'app-month-overview');
      expect(harness.routeNativeElement!.querySelector('.pane-empty')).toBeNull();
    });

    it('keeps the one-line empty copy at 1100px', async () => {
      const harness = await start('panes', '/accounting', 1100);
      const empty = await find(harness, '.pane-empty');
      expect(empty.textContent).toContain('選擇一筆記錄查看明細，或按 ＋ 新增');
      expect(harness.routeNativeElement!.querySelector('app-month-overview')).toBeNull();
    });

    it('says 選擇帳戶 on /accounting/accounts at 1440px', async () => {
      const harness = await start('panes', '/accounting/accounts', 1440);
      const empty = await find(harness, '.pane-empty');
      expect(empty.textContent).toContain('選擇帳戶查看明細，或按 ＋ 新增');
      expect(harness.routeNativeElement!.querySelector('app-month-overview')).toBeNull();
    });

    it('publishes overview visibility to the service', async () => {
      await start('panes', '/accounting', 1440);
      expect(TestBed.inject(AccountingOverviewService).visible()).toBe(true);
    });

    it('publishes overview visibility false at 1100px', async () => {
      await start('panes', '/accounting', 1100);
      expect(TestBed.inject(AccountingOverviewService).visible()).toBe(false);
    });

    it('publishes overview visibility false on /accounting/accounts at 1440px', async () => {
      await start('panes', '/accounting/accounts', 1440);
      expect(TestBed.inject(AccountingOverviewService).visible()).toBe(false);
    });

    it('hides the overview once a pane page opens', async () => {
      const harness = await start('panes', '/accounting', 1440);
      await find(harness, 'app-month-overview');
      await TestBed.inject(Router).navigateByUrl('/accounting/entries/1');
      await find(harness, PANE_PAGE);
      expect(harness.routeNativeElement!.querySelector('app-month-overview')).toBeNull();
      expect(TestBed.inject(AccountingOverviewService).visible()).toBe(false);
    });
  });

  it('leaves --fs-micro to the root token: the layout sets no caption size of its own', async () => {
    const harness = await start('phone', '/accounting');
    harness.detectChanges();
    const host = harness.routeNativeElement!;
    const hostAttribute = Array.from(host.attributes).find(attribute => attribute.name.startsWith('_nghost-'))!.name;
    const installedStyle = Array.from(document.querySelectorAll('style')).find(style =>
      style.textContent?.includes(`[${hostAttribute}]`),
    )!;
    // Sass emits @charset for this stylesheet's Chinese comments. jsdom ignores the first rule after it;
    // browsers ignore this encoding directive in style elements. Normalize only this installed test style.
    installedStyle.textContent = installedStyle.textContent!.replace(/^@charset [^;]+;\s*/, '');
    // The host's own tokens are there (the stylesheet is applied); --fs-micro is not one of them. styles.scss sets it
    // once on :root (0.72rem since polish-frontend-foundations PR C), so captions are one size on every page.
    expect(getComputedStyle(host).getPropertyValue('--tone-neg').trim()).toBe('var(--c-red)');
    expect(getComputedStyle(host).getPropertyValue('--fs-micro').trim()).toBe('');
  });

  it('renders no toast of its own', async () => {
    const harness = await start('panes', '/accounting');
    await find(harness, '.list-pane');
    expect(harness.routeNativeElement!.querySelector('app-toast-outlet, .toast')).toBeNull();
  });

  it('marks the list pane as the page scroller for the shell', async () => {
    const harness = await start('panes', '/accounting');
    const pane = await find(harness, '.list-pane');
    expect(pane.hasAttribute('data-page-scroller')).toBe(true);
  });

  it('keeps the list and updates the URL when a row is selected at 1280px', async () => {
    localStorage.setItem('hh.accounting.timelineView', 'list');
    const harness = await start('panes', '/accounting');
    const list = await find(harness, LIST);
    expect(harness.routeNativeElement!.querySelector('.pane-empty')).not.toBeNull();

    await TestBed.inject(Router).navigateByUrl('/accounting/entries/5');
    await find(harness, PANE_PAGE);

    expect(TestBed.inject(Router).url).toBe('/accounting/entries/5');
    expect(harness.routeNativeElement!.querySelector(LIST)).toBe(list);
    const layout = harness.routeDebugElement!.componentInstance as AccountingLayoutComponent;
    expect(layout.selectedEntryId()).toBe(5);
    expect(layout.paneOpen()).toBe(true);
  });

  it('shows list and detail on a direct load of /accounting/entries/5 at 1280px', async () => {
    const harness = await start('panes', '/accounting/entries/5');

    await find(harness, LIST);
    await find(harness, PANE_PAGE);
    expect(harness.routeNativeElement!.querySelector('.dbody')).not.toBeNull();
  });

  it('renders the detail as its own screen on a phone, without panes', async () => {
    const harness = await start('phone', '/accounting/entries/5');
    const el = harness.routeNativeElement!;

    await find(harness, SCREEN);
    expect(el.querySelector('.dbody')).toBeNull();
  });

  it('opens the detail as a sheet at 820px and closes it with ✕', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    expect(harness.routeNativeElement!.querySelector('.detail-pane.open')).toBeNull();

    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    await find(harness, '.detail-pane.open');
    (await find(harness, '.sheet-close') as HTMLButtonElement).click();

    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
  });

  describe('narrow calendar round-trips (#318 D2/D6)', () => {
    const DAY = '/accounting?month=2026-10&day=2026-10-21';
    const ENTRIES: LedgerEntry[] = [7, 8, 9].map(id => makeEntry({ id, entry_date: '2026-10-21', posted_date: '2026-10-21' }));

    beforeEach(() => localStorage.setItem('hh.accounting.timelineView', 'calendar'));

    /** Answers every read the narrow calendar and the entry page make (preference, accounts, summaries, a day's rows, a detail). */
    function serve(): void {
      const http = TestBed.inject(HttpTestingController);
      http.match('/api/accounting/preference').forEach(req => req.flush(makePreference()));
      http.match('/api/accounting/accounts').forEach(req => req.flush([]));
      http.match(req => req.url === '/api/accounting/calendar/business-days').forEach(req => req.flush({ days: [] }));
      http.match(req => req.url === '/api/accounting/entries/summary').forEach(req =>
        req.flush({ month: '2026-10', currency: 'TWD', expense: '0', income: '0', net: '0', missing_rates: [] }),
      );
      http.match(req => req.url === '/api/accounting/entries/summary/daily').forEach(req =>
        req.flush({ month: '2026-10', currency: 'TWD', days: [], missing_rates: [] }),
      );
      http.match(req => req.url === '/api/accounting/entries').forEach(req => {
        const from = req.request.params.get('date_from') ?? '0000-00-00';
        const to = req.request.params.get('date_to') ?? '9999-99-99';
        const limit = Number(req.request.params.get('limit') ?? 50);
        const items = ENTRIES.filter(entry => entry.entry_date >= from && entry.entry_date <= to).slice(0, limit);
        req.flush({ items, total: items.length, limit, offset: 0 });
      });
      http.match(req => /^\/api\/accounting\/entries\/\d+$/.test(req.url)).forEach(req => {
        const id = Number(req.request.url.split('/').pop());
        req.flush(makeEntryDetail({ id }));
      });
    }

    /** Polls (serving the reads each time) until `selector` is present. */
    function present(harness: RouterTestingHarness, selector: string): Promise<HTMLElement> {
      return vi.waitFor(
        () => {
          serve();
          harness.detectChanges();
          const found = harness.routeNativeElement?.querySelector<HTMLElement>(selector);
          if (!found) throw new Error(`no ${selector} yet`);
          return found;
        },
        { timeout: 3000, interval: 10 },
      );
    }

    it("opening a row at 390 px and closing the entry restores the week strip and the day's rows (tasks 4.4)", async () => {
      const harness = await start('phone', DAY, 390, [provideLocationMocks()]);
      const router = TestBed.inject(Router);
      // As the app's initial navigation does: popstate (the ✕'s Back) drives the router.
      router.setUpLocationChangeListener();
      const root = harness.routeNativeElement!;
      await present(harness, 'app-calendar-day-panel .dp-row');
      expect(root.querySelectorAll('button.cell').length).toBe(7);
      expect(root.querySelectorAll('app-calendar-day-panel .dp-row').length).toBe(3);

      (await present(harness, 'app-calendar-day-panel .dp-row')).click();
      await vi.waitFor(() => expect(router.url).toMatch(/^\/accounting\/entries\/\d+\?month=2026-10&day=2026-10-21$/));
      await present(harness, '.close[aria-label="關閉"]');
      expect(root.querySelector('app-calendar-month')).toBeNull();

      (await present(harness, '.close[aria-label="關閉"]')).click();
      await vi.waitFor(() => expect(router.url).toBe(DAY));
      await present(harness, 'app-calendar-day-panel .dp-row');
      expect(root.querySelectorAll('button.cell').length).toBe(7);
      const cell = root.querySelector('button.cell[data-date="2026-10-21"]')!;
      expect(cell.classList.contains('sel')).toBe(true);
      expect(cell.getAttribute('aria-pressed')).toBe('true');
      expect(root.querySelectorAll('app-calendar-day-panel .dp-row').length).toBe(3);
    });

    it('at 820 px the row opens the right-hand sheet, the strip stays and the opened row is marked', async () => {
      const harness = await start('sheet', DAY, 820);
      const root = harness.routeNativeElement!;
      const row = await present(harness, 'app-calendar-day-panel .dp-row[data-entry-id="8"]');
      row.click();
      await vi.waitFor(() => {
        serve();
        harness.detectChanges();
        expect(root.querySelector('.detail-pane[aria-modal="true"]')).not.toBeNull();
      });
      await present(harness, '.detail-pane .sheet-close');
      expect(root.querySelectorAll('.list-pane button.cell').length).toBe(7);
      expect(root.querySelector('app-calendar-day-panel .dp-row[data-entry-id="8"]')!.getAttribute('aria-current')).toBe('true');
      expect(root.querySelectorAll('app-calendar-day-panel .dp-row[aria-current="true"]').length).toBe(1);
    });
  });

  describe('toast controls inside the 820px sheet', () => {
    // The real jsdom location is left on /accounting/entries/5 otherwise, which later specs inherit.
    afterEach(() => history.replaceState(null, '', '/'));

    const tab = (target: Element, shiftKey = false) => {
      const event = new KeyboardEvent('keydown', { key: 'Tab', shiftKey, bubbles: true, cancelable: true });
      target.dispatchEvent(event);
      return event;
    };

    /** The sheet open on an entry, with the shell's outlet (outside every inerted region) showing a 失敗 toast. */
    async function openSheetWithToast() {
      const harness = await start('sheet', '/accounting', 820);
      await find(harness, LIST);
      await TestBed.inject(Router).navigateByUrl('/accounting/entries/5');
      await find(harness, '.detail-pane.open');
      const closeButton = await find(harness, '.sheet-close');
      await vi.waitFor(() => expect(document.activeElement).toBe(closeButton));
      // Not TestBed.createComponent: a second fixture would remove the harness's root from the document.
      const outlet = createComponent(ToastOutletComponent, {
        environmentInjector: TestBed.inject(EnvironmentInjector),
        hostElement: document.body.appendChild(document.createElement('div')),
      });
      TestBed.inject(ApplicationRef).attachView(outlet.hostView);
      const scope = TestBed.inject(ToastService).scope(
        createEnvironmentInjector([], TestBed.inject(EnvironmentInjector)).get(DestroyRef),
      );
      scope.error('測試儲存失敗', { retry: vi.fn() });
      outlet.changeDetectorRef.detectChanges();
      harness.detectChanges();
      const sheet = () => harness.routeNativeElement!.querySelector<HTMLElement>('.detail-pane.open')!;
      return { harness, sheet, outlet, host: outlet.location.nativeElement as HTMLElement };
    }

    it("Tab from the pane's last control reaches the toast and wraps back into the pane", async () => {
      const { sheet, outlet, host } = await openSheetWithToast();
      const items = focusables(sheet());
      const first = items[0];
      const last = items[items.length - 1];
      last.focus();
      expect(tab(last).defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(host.querySelector('.toast-action'));
      const close = host.querySelector<HTMLElement>('.toast-close')!;
      close.focus();
      expect(tab(close).defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(first);
      outlet.destroy();
      host.remove();
    });

    it('Shift+Tab: the sheet first control goes to the toast last button, the toast first button back to the sheet last', async () => {
      const { sheet, outlet, host } = await openSheetWithToast();
      const items = focusables(sheet());
      items[0].focus();
      expect(tab(items[0], true).defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(host.querySelector('.toast-close'));
      const action = host.querySelector<HTMLElement>('.toast-action')!;
      action.focus();
      expect(tab(action, true).defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(items[items.length - 1]);
      outlet.destroy();
      host.remove();
    });

    it('Shift+Tab with the sheet container itself focused moves to the toast last button', async () => {
      const { sheet, outlet, host } = await openSheetWithToast();
      const pane = sheet();
      pane.tabIndex = -1;
      pane.focus();
      expect(document.activeElement).toBe(pane);
      expect(tab(pane, true).defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(host.querySelector('.toast-close'));
      outlet.destroy();
      host.remove();
    });

    it('Esc in the toast closes the toast and the sheet stays open', async () => {
      const { harness, sheet, outlet, host } = await openSheetWithToast();
      const router = TestBed.inject(Router);
      focusables(sheet())[0].focus();
      host.querySelector<HTMLElement>('.toast-action')!.focus();
      const event = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
      host.querySelector('.toast-action')!.dispatchEvent(event);
      outlet.changeDetectorRef.detectChanges();
      harness.detectChanges();
      expect(event.defaultPrevented).toBe(true);
      expect(host.querySelector('.toast')).toBeNull();
      expect(router.url).toBe('/accounting/entries/5');
      expect(harness.routeNativeElement!.querySelector('.detail-pane.open')).not.toBeNull();
      outlet.destroy();
      host.remove();
    });

    it('Esc in the pane closes the sheet', async () => {
      const { sheet, outlet, host } = await openSheetWithToast();
      focusables(sheet())[0].focus();
      document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      await vi.waitFor(() => expect(TestBed.inject(Router).url).toBe('/accounting'));
      outlet.destroy();
      host.remove();
    });

    it('the outlet is not inert while the sheet inerts the list, header and sidebar', async () => {
      const { harness, outlet, host } = await openSheetWithToast();
      expect(document.querySelector('[inert]')).not.toBeNull();
      expect(host.closest('[inert]')).toBeNull();
      expect(focusables(host).length).toBeGreaterThan(0);
      outlet.destroy();
      host.remove();
    });
  });

  it('closes the sheet on Escape and restores focus', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    opener.focus();

    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    const sheet = await find(harness, '.detail-pane.open');
    expect(sheet.getAttribute('role')).toBe('dialog');
    expect(sheet.getAttribute('aria-modal')).toBe('true');
    expect(sheet.getAttribute('aria-label')).toBe('明細');
    const closeButton = await find(harness, '.sheet-close');
    await vi.waitFor(() => expect(document.activeElement).toBe(closeButton));

    const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    document.dispatchEvent(escape);

    expect(escape.defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
    const layout = harness.routeDebugElement!.componentInstance as AccountingLayoutComponent;
    await vi.waitFor(() => {
      harness.detectChanges();
      expect(layout.paneOpen()).toBe(false);
      expect(document.activeElement).toBe(opener);
    });
    opener.remove();
  });

  it('sends focus to the list, not <body>, when a deep-linked sheet closes with no opener', async () => {
    const harness = await start('sheet', '/accounting/entries/5');
    await find(harness, LIST);
    const closeButton = await find(harness, '.sheet-close');
    await vi.waitFor(() => expect(document.activeElement).toBe(closeButton));

    (closeButton as HTMLButtonElement).click();
    const router = TestBed.inject(Router);
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
    const list = harness.routeNativeElement!.querySelector<HTMLElement>('.list-pane')!;
    await vi.waitFor(() => {
      harness.detectChanges();
      expect(document.activeElement).not.toBe(document.body);
      expect(list.contains(document.activeElement)).toBe(true);
    });
  });

  it('leaves an Escape already handled inside the sheet (the entry form cancels itself)', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    await find(harness, '.detail-pane.open');
    const navigate = vi.spyOn(router, 'navigateByUrl');

    const inner = document.createElement('button');
    document.body.appendChild(inner);
    inner.addEventListener('keydown', event => event.preventDefault());
    inner.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    inner.remove();

    expect(navigate).not.toHaveBeenCalled();
    expect(router.url).toBe('/accounting/entries/5');
  });

  it('leaves an Escape that is part of an IME composition, so an unsaved form is not discarded', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    await find(harness, '.detail-pane.open');
    const navigate = vi.spyOn(router, 'navigateByUrl');

    const composing = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true, isComposing: true });
    document.dispatchEvent(composing);
    const ime = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true, keyCode: 229 } as KeyboardEventInit);
    document.dispatchEvent(ime);

    expect(composing.defaultPrevented).toBe(false);
    expect(ime.defaultPrevented).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
    expect(router.url).toBe('/accounting/entries/5');

    const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    document.dispatchEvent(escape);
    expect(escape.defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
  });

  it('leaves Escape alone when no sheet is open, and has no dialog role in panes mode', async () => {
    const harness = await start('panes', '/accounting/entries/5');
    const pane = await find(harness, '.detail-pane');
    await find(harness, PANE_PAGE);
    expect(pane.getAttribute('role')).toBeNull();
    expect(pane.getAttribute('aria-modal')).toBeNull();

    const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    document.dispatchEvent(escape);

    expect(escape.defaultPrevented).toBe(false);
    expect(TestBed.inject(Router).url).toBe('/accounting/entries/5');
  });

  it('publishes pane and form state for the shell', async () => {
    localStorage.setItem('hh.accounting.timelineView', 'list');
    const harness = await start('panes', '/accounting/entries/9');
    const pane = TestBed.inject(PaneStateService);
    await find(harness, PANE_PAGE);
    harness.detectChanges();
    expect(pane.paneOpen()).toBe(true);
    expect(pane.formOpen()).toBe(false);
    expect(pane.sheetOpen()).toBe(false);

    await TestBed.inject(Router).navigateByUrl('/accounting/entry');
    harness.detectChanges();
    expect(pane.formOpen()).toBe(true);
    expect(pane.paneOpen()).toBe(true);

    await TestBed.inject(Router).navigateByUrl('/accounting');
    harness.detectChanges();
    expect(pane.paneOpen()).toBe(false);

    harness.fixture.destroy();
    expect(pane.paneOpen()).toBe(false);
    expect(pane.formOpen()).toBe(false);
    expect(pane.sheetOpen()).toBe(false);
  });

  it('clears pane state when it is destroyed with a pane still open', async () => {
    const harness = await start('panes', '/accounting/entries/9');
    const pane = TestBed.inject(PaneStateService);
    await find(harness, PANE_PAGE);
    harness.detectChanges();
    expect(pane.paneOpen()).toBe(true);

    harness.fixture.destroy();
    expect(pane.paneOpen()).toBe(false);
  });

  it('publishes the 820px sheet as open, never as a pane', async () => {
    const harness = await start('sheet', '/accounting/entries/9');
    const pane = TestBed.inject(PaneStateService);
    await find(harness, '.detail-pane.open');
    harness.detectChanges();
    expect(pane.sheetOpen()).toBe(true);
    expect(pane.paneOpen()).toBe(false);

    await TestBed.inject(Router).navigateByUrl('/accounting');
    harness.detectChanges();
    expect(pane.sheetOpen()).toBe(false);
  });

  it('re-resolves the routes when the viewport crosses the phone breakpoint', async () => {
    const harness = await start('phone', '/accounting/entries/5');
    await find(harness, SCREEN);

    TestBed.inject(LayoutModeService).set('panes');

    await find(harness, LIST);
    await find(harness, PANE_PAGE);
    expect(TestBed.inject(Router).url).toBe('/accounting/entries/5');
  });

  it('renders the accounting settings page full width at 1280px', async () => {
    const harness = await start('panes', '/accounting/settings');

    await find(harness, SCREEN);
    expect(harness.routeNativeElement!.querySelector('.dbody')).toBeNull();
  });
  it('colours every page from the 支出收入顏色 preference through one layout class', async () => {
    const harness = await start('panes', '/accounting/entries/42');
    const http = TestBed.inject(HttpTestingController);
    const layoutHost = harness.routeNativeElement!;
    http.expectOne('/api/accounting/preference').flush(makePreference({ expense_income_colors: 'green_red' }));
    const total = await vi.waitFor(() => {
      http.match('/api/accounting/entries/42').forEach(req => req.flush(makeEntryDetail({ id: 42, amount: '-170.0000' })));
      return find(harness, '.detail-total');
    });

    expect(layoutHost.classList).toContain('green-red');
    expect(total.classList).toContain('neg');
    // The detail's `.neg` reads --tone-neg, which the layout sets to the green token under `.green-red`.
    expect(getComputedStyle(layoutHost).getPropertyValue('--tone-neg').trim()).toBe('var(--c-green)');

    // A preference saved elsewhere is re-read.
    TestBed.inject(AccountingService).updatePreference(makePreference()).subscribe();
    http.expectOne(r => r.method === 'PUT').flush(makePreference());
    harness.detectChanges();
    await vi.waitFor(() => {
      harness.detectChanges();
      expect(layoutHost.classList).not.toContain('green-red');
    });
  });
  it('shows a passbook entry beside the accounts list at 1280px', async () => {
    const harness = await start('panes', '/accounting/accounts/5/entries/9');

    expect((await find(harness, LIST)).tagName.toLowerCase()).toBe('app-accounting-accounts');
    expect((await find(harness, PANE_PAGE)).tagName.toLowerCase()).toBe('app-entry-detail');
    expect(TestBed.inject(Router).url).toBe('/accounting/accounts/5/entries/9');
  });

  it('shows the reminder centre beside the timeline at 1280px and as its own screen on a phone', async () => {
    const harness = await start('panes', '/accounting/reminders');
    expect((await find(harness, LIST)).tagName.toLowerCase()).toBe('app-ledger-timeline');
    expect((await find(harness, PANE_PAGE)).tagName.toLowerCase()).toBe('app-accounting-reminders');
    expect(TestBed.inject(Router).url).toBe('/accounting/reminders');
  });

  it('renders the reminder centre as a full page on a phone', async () => {
    const harness = await start('phone', '/accounting/reminders');
    expect((await find(harness, SCREEN)).tagName.toLowerCase()).toBe('app-accounting-reminders');
    expect(harness.routeNativeElement!.querySelector('.dbody')).toBeNull();
  });

  it('moves into expanded reminder rows with ↓ and leaves ↓ alone without them', async () => {
    const harness = await start('phone', '/accounting/reminders');
    await find(harness, SCREEN);
    const router = TestBed.inject(Router);
    expect(harness.routeNativeElement!.querySelector('[data-entry-id]')).toBeNull();
    expect(press('ArrowDown').defaultPrevented).toBe(false);
    expect(router.url).toBe('/accounting/reminders');

    addRows(harness, [72, 74]);
    expect(press('ArrowDown').defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/72'));
    // ✕ on that detail returns to the reminder centre.
    expect((TestBed.inject(Location).getState() as Record<string, unknown>)['closeTo']).toBe('reminders');
  });

  it('keeps ↓ inside the reminder centre pane at 1280px, past the timeline rows on the left', async () => {
    const harness = await start('panes', '/accounting/reminders');
    const list = await find(harness, LIST);
    const pane = await find(harness, PANE_PAGE);
    const router = TestBed.inject(Router);
    const timelineRows = document.createElement('div');
    for (const id of [5, 6]) {
      const row = document.createElement('button');
      row.dataset['entryId'] = String(id);
      timelineRows.appendChild(row);
    }
    list.appendChild(timelineRows);
    // No expanded counterparty yet: ↓ is left to the page, never taken by the timeline's rows.
    expect(press('ArrowDown').defaultPrevented).toBe(false);
    expect(router.url).toBe('/accounting/reminders');

    const expanded = document.createElement('div');
    for (const id of [72, 74]) {
      const row = document.createElement('button');
      row.dataset['entryId'] = String(id);
      expanded.appendChild(row);
    }
    pane.appendChild(expanded);
    expect(press('ArrowDown').defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/72'));
    expect((TestBed.inject(Location).getState() as Record<string, unknown>)['closeTo']).toBe('reminders');
  });

  /** Rows as the list pages render them; the layout moves through `[data-entry-id]` in its host. */
  function addRows(harness: RouterTestingHarness, ids: number[]): HTMLElement {
    const box = document.createElement('div');
    for (const id of ids) {
      const row = document.createElement('a');
      row.dataset['entryId'] = String(id);
      box.appendChild(row);
    }
    harness.routeNativeElement!.appendChild(box);
    return box;
  }

  function press(key: string, init: KeyboardEventInit = {}): KeyboardEvent {
    const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init });
    document.body.dispatchEvent(event);
    return event;
  }

  it('✕ returns to the calendar day', async () => {
    const harness = await start('sheet', '/accounting/entries/5?month=2026-10&day=2026-10-21', 820);
    const router = TestBed.inject(Router);
    await find(harness, '.detail-pane.open');
    (await find(harness, '.sheet-close') as HTMLButtonElement).click();
    await vi.waitFor(() => expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-21'));
  });

  it('↓ keeps month and day', async () => {
    const harness = await start('phone', '/accounting/entries/5?month=2026-10&day=2026-10-21');
    const router = TestBed.inject(Router);
    addRows(harness, [5, 6, 7]);
    expect(press('ArrowDown').defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/6?month=2026-10&day=2026-10-21'));
  });

  it('moves through passbook rows with ↓ / ↑ and stays in the passbook', async () => {
    const harness = await start('phone', '/accounting/accounts/5');
    const router = TestBed.inject(Router);
    addRows(harness, [7, 8, 9]);

    expect(press('ArrowDown').defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(router.url).toBe('/accounting/accounts/5/entries/7'));
    addRows(harness, [7, 8, 9]);
    press('ArrowDown');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/accounts/5/entries/8'));
    press('ArrowUp');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/accounts/5/entries/7'));
  });

  it('leaves keys already handled, IME commits and arrows without rows to the page', async () => {
    const harness = await start('phone', '/accounting');
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigate');

    // No rows on screen: ↓ is not taken from the page (it may scroll).
    expect(harness.routeNativeElement!.querySelector('[data-entry-id]')).toBeNull();
    expect(press('ArrowDown').defaultPrevented).toBe(false);

    addRows(harness, [7, 8]);
    const handled = new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true });
    handled.preventDefault();
    document.body.dispatchEvent(handled);
    expect(press('ArrowDown', { isComposing: true }).defaultPrevented).toBe(false);
    expect(press('ArrowDown', { keyCode: 229 } as KeyboardEventInit).defaultPrevented).toBe(false);

    expect(navigate).not.toHaveBeenCalled();
    expect(router.url).toBe('/accounting');
  });
  it('closes the sheet only on a horizontal swipe that starts on the grip', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    const sheet = await find(harness, '.detail-pane.open');
    const grip = await find(harness, '.sheet-grip');
    expect(grip.querySelector('.sheet-close')).not.toBeNull();
    const swipe = (on: Element, dx: number, dy: number) => {
      on.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
      on.dispatchEvent(new MouseEvent('pointermove', { clientX: 100 + dx, clientY: 20 + dy, bubbles: true }));
      on.dispatchEvent(new MouseEvent('pointerup', { clientX: 100 + dx, clientY: 20 + dy, bubbles: true }));
    };

    // Anywhere else in the pane (a text field of the page) never closes.
    const field = document.createElement('input');
    sheet.appendChild(field);
    swipe(field, 100, 10);
    swipe(sheet, 100, 10);
    swipe(grip, 50, 0);
    swipe(grip, 100, 60);
    const control = document.createElement('button'); grip.appendChild(control);
    swipe(control, 100, 10); control.remove();
    grip.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointermove', { clientX: 200, clientY: 80, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointerup', { clientX: 200, clientY: 20, bubbles: true }));
    harness.detectChanges();
    expect(router.url).toBe('/accounting/entries/5');

    // A cancelled pointer never closes either.
    grip.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointercancel', { bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointerup', { clientX: 200, clientY: 20, bubbles: true }));
    expect(router.url).toBe('/accounting/entries/5');

    swipe(grip, 100, 10);
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
    field.remove();
  });

  it("leaves the sheet's ✕ to the entry form's header: one ✕, focused on open, and the grip still swipes", async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entry');
    const sheet = await find(harness, '.detail-pane.open');
    const formClose = await find(harness, '.detail-pane .entry-form .topbar .cancel');
    const grip = await find(harness, '.sheet-grip');
    expect(grip.classList).toContain('sheet-grip--active');
    expect(grip.querySelector('.sheet-handle')).not.toBeNull();
    expect(grip.querySelector('.sheet-close')).toBeNull();
    expect(Array.from(sheet.querySelectorAll('button')).filter(button => button.textContent?.trim() === '✕')).toEqual([formClose]);
    await vi.waitFor(() => expect(document.activeElement).toBe(formClose));

    grip.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointerup', { clientX: 200, clientY: 20, bubbles: true }));
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
  });

  it('moves focus from the removed grip ✕ to the form ✕ when the open sheet switches from a detail to the form', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    opener.focus();
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    const gripClose = await find(harness, '.sheet-close');
    await vi.waitFor(() => expect(document.activeElement).toBe(gripClose));

    await router.navigateByUrl('/accounting/entries/5/edit');
    const formClose = await find(harness, '.detail-pane .entry-form .topbar .cancel');
    expect(harness.routeNativeElement!.querySelector('.sheet-close')).toBeNull();
    await vi.waitFor(() => expect(document.activeElement).toBe(formClose));
    opener.remove();
  });

  it('pins the form header to the top edge of the sheet and of the pane, over their top padding', async () => {
    const sheet = await start('sheet', '/accounting');
    await find(sheet, LIST);
    await TestBed.inject(Router).navigateByUrl('/accounting/entry');
    const pane = await find(sheet, '.detail-pane.open') as HTMLElement;
    const topbar = await find(sheet, '.detail-pane .entry-form .topbar') as HTMLElement;
    expect(getComputedStyle(pane).getPropertyValue('--pane-pad-top').trim()).toBe('56px');
    expect(getComputedStyle(pane).paddingTop).toBe('var(--pane-pad-top)');
    expect(getComputedStyle(topbar).position).toBe('sticky');
    expect(getComputedStyle(topbar).top.replace(/\s+/g, '')).toBe('calc(-1*var(--pane-pad-top,0px))');
  });

  it('starts ↓ / ↑ from a group row when the open entry is one of its later members', async () => {
    const harness = await start('phone', '/accounting/entries/8');
    const router = TestBed.inject(Router);
    const box = addRows(harness, [5, 9, 3]);
    // The group row: first-seen member 9, members 9 / 8 / 7 on the page.
    (box.children[1] as HTMLElement).dataset['memberIds'] = '9 8 7';

    press('ArrowDown');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/3'));
    const again = addRows(harness, [5, 9, 3]);
    (again.children[1] as HTMLElement).dataset['memberIds'] = '9 8 7';
    await router.navigateByUrl('/accounting/entries/7');
    addRows(harness, [5, 9, 3]).children[1].setAttribute('data-member-ids', '9 8 7');
    press('ArrowUp');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/5'));
  });

  it('serves the 多類別 group view as its own screen on a phone', async () => {
    const harness = await start('phone', '/accounting/entries/5/group');
    const screen = await find(harness, SCREEN);
    expect(screen.tagName.toLowerCase()).toBe('app-split-group');
    expect(harness.routeNativeElement!.querySelector('.dbody')).toBeNull();
  });

  it('serves the group view in the right pane at 1280px, beside the list, and marks the routed member', async () => {
    const harness = await start('panes', '/accounting/entries/5/group');
    await find(harness, LIST);
    const page = await find(harness, PANE_PAGE);
    expect(page.tagName.toLowerCase()).toBe('app-split-group');
    const layout = harness.routeDebugElement!.componentInstance as AccountingLayoutComponent;
    expect(layout.selectedEntryId()).toBe(5);
    expect(layout.groupViewOpen()).toBe(true);
    await TestBed.inject(Router).navigateByUrl('/accounting/entries/5');
    expect(layout.groupViewOpen()).toBe(false);
  });

  it('serves a passbook group view in the 820px sheet and closes it back to the passbook', async () => {
    const harness = await start('sheet', '/accounting/accounts/3/entries/5/group');
    await find(harness, LIST);
    const page = await find(harness, '.detail-pane.open ' + 'app-split-group');
    expect(page).not.toBeNull();
    const router = TestBed.inject(Router);
    (await find(harness, '.sheet-close') as HTMLButtonElement).click();
    await vi.waitFor(() => expect(router.url).toBe('/accounting/accounts/3'));
  });

  it('opens the group view of a split row reached with ↓ / ↑ on the timeline', async () => {
    const harness = await start('phone', '/accounting');
    const router = TestBed.inject(Router);
    addRows(harness, [7, 8]).children[1].setAttribute('data-split', '');
    press('ArrowDown');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/7'));
    addRows(harness, [7, 8]).children[1].setAttribute('data-split', '');
    press('ArrowDown');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/8/group'));
    // From the group view the walk goes on.
    addRows(harness, [7, 8]).children[1].setAttribute('data-split', '');
    press('ArrowUp');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/7'));
  });

  it('opens the passbook-scoped group view of a split row reached with ↓', async () => {
    const harness = await start('phone', '/accounting/accounts/5');
    const router = TestBed.inject(Router);
    addRows(harness, [9]).children[0].setAttribute('data-split', '');
    press('ArrowDown');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/accounts/5/entries/9/group'));
  });

  it('opens the entry form in parent mode with E on a group view', async () => {
    await start('phone', '/accounting/entries/5/group');
    const router = TestBed.inject(Router);
    expect(press('e').defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/5/edit?select=parent'));
  });

  it('keeps a grip without handle or ✕ in the two-pane layout and never swipes there', async () => {
    const harness = await start('panes', '/accounting/entries/5');
    await find(harness, PANE_PAGE);
    const grip = await find(harness, '.sheet-grip');
    expect(grip.classList).not.toContain('sheet-grip--active');
    expect(grip.querySelector('.sheet-close')).toBeNull();
    grip.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointerup', { clientX: 300, clientY: 20, bubbles: true }));
    expect(TestBed.inject(Router).url).toBe('/accounting/entries/5');
  });

  it('makes the list and the sidebar inert while the sheet is open, and only then', async () => {
    const sidebar = document.createElement('app-sidebar');
    document.body.appendChild(sidebar);
    const harness = await start('sheet', '/accounting');
    const list = harness.routeNativeElement!.querySelector('.list-pane')!;
    const header = harness.routeNativeElement!.querySelector('app-page-header')!;
    await find(harness, LIST);
    expect(list.hasAttribute('inert')).toBe(false);
    expect(header.hasAttribute('inert')).toBe(false);

    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    await find(harness, '.detail-pane.open');
    await vi.waitFor(() => {
      harness.detectChanges();
      expect(list.hasAttribute('inert')).toBe(true);
      expect(header.hasAttribute('inert')).toBe(true);
      expect(sidebar.hasAttribute('inert')).toBe(true);
    });
    expect(harness.routeNativeElement!.querySelector('.sheet-backdrop')!.getAttribute('aria-hidden')).toBe('true');

    await router.navigateByUrl('/accounting');
    await vi.waitFor(() => {
      harness.detectChanges();
      expect(list.hasAttribute('inert')).toBe(false);
      expect(header.hasAttribute('inert')).toBe(false);
      expect(sidebar.hasAttribute('inert')).toBe(false);
    });
    sidebar.remove();
  });

  it('hides the closed 820px sheet from assistive tech and focus, but not the ≥ 1024px pane', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    const pane = harness.routeNativeElement!.querySelector('.detail-pane')!;
    expect(pane.hasAttribute('inert')).toBe(true);
    expect(pane.getAttribute('aria-hidden')).toBe('true');

    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    await find(harness, '.detail-pane.open');
    expect(pane.hasAttribute('inert')).toBe(false);
    expect(pane.hasAttribute('aria-hidden')).toBe(false);

    await router.navigateByUrl('/accounting');
    await vi.waitFor(() => {
      harness.detectChanges();
      expect(pane.hasAttribute('inert')).toBe(true);
      expect(pane.getAttribute('aria-hidden')).toBe('true');
    });

    // Two panes: the empty pane shows its placeholder and stays exposed.
    TestBed.inject(LayoutModeService).set('panes');
    harness.detectChanges();
    const wide = await find(harness, '.detail-pane');
    expect(wide.hasAttribute('inert')).toBe(false);
    expect(wide.hasAttribute('aria-hidden')).toBe(false);
  });

  it('never closes the sheet when the grip drag selected text', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    const sheet = await find(harness, '.detail-pane.open');
    const grip = await find(harness, '.sheet-grip');
    const title = document.createElement('h2');
    title.textContent = '午餐 便當';
    sheet.appendChild(title);

    grip.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointermove', { clientX: 200, clientY: 22, bubbles: true }));
    document.getSelection()!.selectAllChildren(title);
    grip.dispatchEvent(new MouseEvent('pointerup', { clientX: 200, clientY: 22, bubbles: true }));
    harness.detectChanges();
    expect(router.url).toBe('/accounting/entries/5');

    // A selection that was already there before the gesture (or lies outside the pane) never blocks a swipe.
    const outside = document.createElement('p');
    outside.textContent = '舊的選取';
    document.body.appendChild(outside);
    document.getSelection()!.selectAllChildren(outside);
    grip.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointerup', { clientX: 200, clientY: 22, bubbles: true }));
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
    outside.remove();
    title.remove();

    // Same for an old selection inside the pane: unchanged during the gesture, so the swipe closes.
    await router.navigateByUrl('/accounting/entries/5');
    const reopened = await find(harness, '.detail-pane.open');
    const kept = document.createElement('h2');
    kept.textContent = '晚餐';
    reopened.appendChild(kept);
    document.getSelection()!.selectAllChildren(kept);
    grip.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointerup', { clientX: 200, clientY: 22, bubbles: true }));
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
    kept.remove();

    // And with nothing selected it is a swipe as before.
    await router.navigateByUrl('/accounting/entries/5');
    await find(harness, '.detail-pane.open');
    document.getSelection()!.removeAllRanges();
    grip.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointerup', { clientX: 200, clientY: 22, bubbles: true }));
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
  });

  it('wraps Tab inside the sheet: from the last focusable to ✕ and back with Shift+Tab', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    await TestBed.inject(Router).navigateByUrl('/accounting/entries/5');
    const pane = await find(harness, '.detail-pane.open');
    const closeButton = await find(harness, '.sheet-close') as HTMLButtonElement;
    const last = document.createElement('button');
    last.textContent = '最後';
    pane.appendChild(last);

    last.focus();
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
    document.activeElement!.dispatchEvent(tab);
    expect(tab.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(closeButton);

    const back = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true });
    document.activeElement!.dispatchEvent(back);
    expect(document.activeElement).toBe(last);

    // An overlay inside the pane traps its own Tab: the pane leaves it alone.
    const overlay = document.createElement('div');
    overlay.setAttribute('data-overlay', '');
    const inner = document.createElement('button');
    overlay.appendChild(inner);
    pane.appendChild(overlay);
    inner.focus();
    const overlayTab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
    document.activeElement!.dispatchEvent(overlayTab);
    expect(overlayTab.defaultPrevented).toBe(false);
    [last, overlay].forEach(node => node.remove());
  });


  it('removes inert from the retained list and sidebar when destroyed with a sheet open', async () => {
    const sidebar = document.createElement('app-sidebar'); document.body.appendChild(sidebar);
    try {
      const harness = await start('sheet', '/accounting/entries/5');
      const list = await find(harness, '.list-pane');
      await find(harness, '.detail-pane.open');
      harness.detectChanges();
      expect(list.hasAttribute('inert')).toBe(true);
      expect(sidebar.hasAttribute('inert')).toBe(true);
      harness.fixture.destroy();
      expect(list.hasAttribute('inert')).toBe(false);
      expect(sidebar.hasAttribute('inert')).toBe(false);
    } finally { sidebar.remove(); }
  });

  it('asks a dirty registered form before ✕, backdrop, Esc or swipe closes the sheet', async () => {
    const harness = await start('sheet', '/accounting');
    await find(harness, LIST);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/accounting/entries/5');
    await find(harness, '.detail-pane.open');
    const registry = TestBed.inject(DirtyFormRegistry);
    const form = { isDirty: () => true, showDiscardPrompt: vi.fn() };
    registry.register(form);

    const close = await find(harness, '.sheet-close') as HTMLButtonElement;
    const backdrop = await find(harness, '.sheet-backdrop') as HTMLElement;
    const grip = await find(harness, '.sheet-grip');
    close.click();
    backdrop.click();
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    grip.dispatchEvent(new MouseEvent('pointerdown', { clientX: 100, clientY: 20, bubbles: true }));
    grip.dispatchEvent(new MouseEvent('pointerup', { clientX: 200, clientY: 20, bubbles: true }));
    expect(form.showDiscardPrompt).toHaveBeenCalledTimes(4);
    expect(router.url).toBe('/accounting/entries/5');

    registry.cancelDiscard();
    harness.detectChanges();
    expect(router.url).toBe('/accounting/entries/5');
    expect(harness.routeNativeElement!.querySelector('.detail-pane.open')).not.toBeNull();

    (await find(harness, '.sheet-close') as HTMLButtonElement).click();
    registry.confirmDiscard();
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
    registry.unregister(form);
  });

  it.each(['mouse', 'touch'])('does not capture a %s tap on ✕, while a grip swipe captures and closes', async pointerType => {
    const harness = await start('sheet', '/accounting/entries/5');
    const router = TestBed.inject(Router);
    const grip = await find(harness, '.sheet-grip') as HTMLElement;
    const close = await find(harness, '.sheet-close') as HTMLButtonElement;
    const capture = vi.fn();
    Object.defineProperty(grip, 'setPointerCapture', { configurable: true, value: capture });
    const pointer = (target: HTMLElement, type: string, x: number) => {
      const event = new MouseEvent(type, { clientX: x, clientY: 20, bubbles: true });
      Object.defineProperties(event, { pointerId: { value: 1 }, pointerType: { value: pointerType } });
      target.dispatchEvent(event);
    };
    pointer(close, 'pointerdown', 100);
    pointer(close, 'pointerup', 100);
    expect(capture).not.toHaveBeenCalled();
    // DOM click alone cannot emulate capture retargeting; the capture assertion guards that browser prerequisite.
    close.click();
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
    await router.navigateByUrl('/accounting/entries/5');
    const reopened = await find(harness, '.sheet-grip') as HTMLElement;
    const swipeCapture = vi.fn();
    Object.defineProperty(reopened, 'setPointerCapture', { configurable: true, value: swipeCapture });
    pointer(reopened, 'pointerdown', 100);
    expect(swipeCapture).toHaveBeenCalledWith(1);
    pointer(reopened, 'pointermove', 200);
    pointer(reopened, 'pointerup', 200);
    await vi.waitFor(() => expect(router.url).toBe('/accounting'));
  });

  describe('accounts overview pane', () => {
    const SAMPLE_OVERVIEW = {
      currency: 'TWD',
      groups: [{ name: '現金', subtotal: 5000, partial: false }],
      importFailed: false,
      excludedCount: 0,
    };

    it('renders app-accounts-overview on /accounting/accounts when data is set and pane-empty when null', async () => {
      const harness = await start('panes', '/accounting/accounts');
      await find(harness, '.list-pane > *');
      const root = harness.routeNativeElement!;
      const overview = TestBed.inject(AccountsOverviewService);

      overview.data.set(null);
      harness.detectChanges();
      expect(root.querySelector('app-accounts-overview')).toBeNull();
      expect(root.querySelector('.pane-empty')?.textContent?.trim()).toBe('選擇帳戶查看明細，或按 ＋ 新增');

      overview.data.set(SAMPLE_OVERVIEW);
      harness.detectChanges();
      expect(root.querySelector('app-accounts-overview')).not.toBeNull();
      expect(root.querySelector('.pane-empty')).toBeNull();
    });

    it('keeps pane-empty on non-accounts lists even if AccountsOverviewService has data', async () => {
      const harness = await start('panes', '/accounting', 1100);
      const root = harness.routeNativeElement!;
      await find(harness, '.pane-empty');
      TestBed.inject(AccountsOverviewService).data.set(SAMPLE_OVERVIEW);
      harness.detectChanges();
      expect(root.querySelector('app-accounts-overview')).toBeNull();
      expect(root.querySelector('.pane-empty')?.textContent).toContain('選擇一筆記錄查看明細');
    });
  });

  describe('page title on the page background', () => {
    it('renders the page title above the list card', async () => {
      const harness = await start('panes', '/accounting');
      await find(harness, '.list-pane > *');
      const root = harness.routeNativeElement!;
      expect(root.querySelector(':scope > .dwrap > app-page-header h1')?.textContent).toContain('記帳記錄');
      expect(root.querySelector('.list-pane app-page-header')).toBeNull();
      expect(root.querySelector('.list-pane')?.hasAttribute('data-page-scroller')).toBe(true);
    });

    it('renders 新增帳戶 in the hoisted header on /accounting/accounts', async () => {
      const harness = await start('panes', '/accounting/accounts');
      await find(harness, '.list-pane > *');
      const button = await find(harness, '.dwrap > app-page-header app-btn.add-account button');
      (button as HTMLButtonElement).click();
      await vi.waitFor(() => expect(TestBed.inject(Location).path()).toBe('/accounting/accounts/new'));
    });

    it('hoists the header in sheet mode', async () => {
      const harness = await start('sheet', '/accounting');
      await find(harness, '.dwrap--sheet > app-page-header');
    });

    it('lets .dwrap own the viewport height without a negative margin', () => {
      const css = readFileSync(join(process.cwd(), 'src/app/components/accounting/accounting-layout/accounting-layout.scss'), 'utf8');
      const block = (name: string) => css.match(new RegExp(`\\n${name.replace('.', '\\.')} \\{([^}]*)\\}`))?.[1] ?? '';
      expect(block('.dwrap')).toContain('height: calc(100dvh - var(--page-pad-y) - var(--page-pad-b))');
      expect(block('.dwrap')).not.toContain('margin-bottom: calc(-1');
      expect(block('.dbody')).not.toContain('margin-bottom: calc(-1');
    });
    it("keeps the drawer's default scroll and padding (reminders, group page, form) and clips it only for the compact detail", () => {
      const css = readFileSync(join(process.cwd(), 'src/app/components/accounting/accounting-layout/accounting-layout.scss'), 'utf8');
      const declarations = (block: string) => block.split(';').map(line => line.trim()).filter(Boolean).sort();
      // The default drawer is exactly origin/main's: it scrolls and pads whatever page it hosts.
      const base = css.match(/\n\.pane-host\.drawer \{([^}]*)\}/)?.[1] ?? '';
      expect(declarations(base)).toEqual(
        declarations(`background: var(--app-surface); border: 1px solid var(--app-border); border-radius: var(--radius-lg);
          box-shadow: var(--app-raised-shadow); inset: 0; overflow-y: auto; padding: var(--pane-pad-top) 14px 14px;
          position: absolute; z-index: 3;`),
      );
      // The clipped flex column only when the routed page is the loaded compact entry detail (its own bar / body / foot).
      const compact = css.match(/\n\.pane-host\.drawer:has\(> app-entry-detail\.entry-detail--drawer\) \{([^}]*)\}/)?.[1] ?? '';
      expect(declarations(compact)).toEqual(declarations('display: flex; flex-direction: column; overflow: hidden; padding: 0;'));
      const form = css.match(/\n\.pane-host\.drawer--form \{([^}]*)\}/)?.[1] ?? '';
      expect(declarations(form)).toEqual(declarations('left: auto; width: min(560px, 90vw);'));
    });
  });
});
