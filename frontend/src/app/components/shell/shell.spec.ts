import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { Component, signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Router, Routes, provideRouter } from '@angular/router';
import { describe, expect, it, vi } from 'vitest';

import { routes } from '../../app.routes';
import {
  COMPACT_QUERY,
  MATCH_MEDIA,
  MatchMediaFn,
  PANES_QUERY,
  PHONE_QUERY,
  SIDEBAR_WIDE_QUERY,
} from '../../services/layout-mode.service';
import { NavBadgeService } from '../../services/nav-badge.service';
import { NO_TASKS } from '../notifications/notif-task';
import { DirtyAware, DirtyFormRegistry } from '../accounting/dirty-form.service';
import { AccountingShortcutsService, EntryCommand } from '../accounting/keyboard-shortcuts';
import { ShellComponent } from './shell';

@Component({ template: '' })
class BlankPage {}

/** A 1280 px wide viewport whose height the test controls. */
function fakeViewport(initialHeight: number) {
  let height = initialHeight;
  const listeners = new Set<() => void>();
  const matchMedia = (query: string) =>
    ({
      media: query,
      get matches() {
        if (query === COMPACT_QUERY) {
          return height <= 820;
        }
        return query === PANES_QUERY;
      },
      addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
    }) as unknown as MediaQueryList;
  return {
    matchMedia,
    setHeight(next: number) {
      height = next;
      listeners.forEach(listener => listener());
    },
  };
}

/** A viewport `width` px wide (and 1000 px tall). */
function viewportOf(width: number): MatchMediaFn {
  return (query: string) =>
    ({
      media: query,
      matches:
        query === PHONE_QUERY
          ? width < 760
          : query === PANES_QUERY
            ? width >= 1024
            : query === SIDEBAR_WIDE_QUERY
              ? width >= 1280
              : false,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }) as unknown as MediaQueryList;
}

interface Rendered {
  fixture: ComponentFixture<ShellComponent>;
  el: HTMLElement;
  router: Router;
  badgeStart: ReturnType<typeof vi.fn>;
  root(): HTMLElement;
  newEntry(): HTMLAnchorElement | null;
  /** Polls through lazy routes and NgComponentOutlet, running change detection each time. */
  find(selector: string): Promise<HTMLElement>;
  settle(): Promise<void>;
}

async function render(
  matchMedia: MatchMediaFn,
  options: { routes?: Routes; url?: string; http?: boolean } = {},
): Promise<Rendered> {
  const badgeStart = vi.fn();
  TestBed.configureTestingModule({
    imports: [ShellComponent],
    providers: [
      provideRouter(options.routes ?? [{ path: '**', component: BlankPage }]),
      ...(options.http ? [provideHttpClient(), provideHttpClientTesting()] : []),
      { provide: MATCH_MEDIA, useValue: matchMedia },
      { provide: NavBadgeService, useValue: { summary: signal(NO_TASKS), badges: signal({}), start: badgeStart } },
    ],
  });
  const fixture = TestBed.createComponent(ShellComponent);
  const router = TestBed.inject(Router);
  if (options.url) {
    await router.navigateByUrl(options.url);
  }
  fixture.detectChanges();
  await fixture.whenStable();
  const el = fixture.nativeElement as HTMLElement;
  const find = (selector: string) =>
    vi.waitFor(
      () => {
        fixture.detectChanges();
        const found = el.querySelector<HTMLElement>(selector);
        if (!found) {
          throw new Error(`no ${selector} yet`);
        }
        return found;
      },
      { timeout: 3000, interval: 10 },
    );
  return {
    fixture,
    el,
    router,
    badgeStart,
    root: () => el.querySelector<HTMLElement>('.hub-layout')!,
    newEntry: () => el.querySelector<HTMLAnchorElement>('a.sidebar-new-entry'),
    find,
    settle: async () => {
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();
    },
  };
}

function press(key: string, from: Element = document.body, init: KeyboardEventInit = {}): KeyboardEvent {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init });
  from.dispatchEvent(event);
  return event;
}

describe('ShellComponent', () => {
  it('marks the layout compact-height on a short (800 px) screen', async () => {
    const { root } = await render(fakeViewport(800).matchMedia);

    expect(root().classList.contains('compact-height')).toBe(true);
  });

  it('leaves the layout at full density on a tall (1080 px) screen', async () => {
    const { root } = await render(fakeViewport(1080).matchMedia);

    expect(root().classList.contains('compact-height')).toBe(false);
  });

  it('toggles compact-height as the viewport height crosses 820 px', async () => {
    const viewport = fakeViewport(1080);
    const { fixture, root } = await render(viewport.matchMedia);

    viewport.setHeight(800);
    fixture.detectChanges();
    expect(root().classList.contains('compact-height')).toBe(true);

    viewport.setHeight(900);
    fixture.detectChanges();
    expect(root().classList.contains('compact-height')).toBe(false);
  });

  it('has no frosted header: the sidebar and each page carry the logo and title', async () => {
    const { el } = await render(viewportOf(1440), { url: '/portfolio' });

    expect(el.querySelector('header.hub-header')).toBeNull();
    expect(el.querySelector('.hub-logo')).toBeNull();
    expect(el.querySelector('app-sidebar')).not.toBeNull();
    expect(el.querySelector('.hub-main > main.hub-page router-outlet')).not.toBeNull();
    expect(el.querySelector('app-mobile-nav')).not.toBeNull();
  });

  it('no floating 記一筆 at 1024 px and at 800 px, and the sidebar link is present', async () => {
    for (const width of [1024, 800] as const) {
      TestBed.resetTestingModule();
      const { el, newEntry } = await render(viewportOf(width), { url: '/portfolio' });
      expect(el.querySelector('.hub-fab'), `${width}`).toBeNull();
      expect(newEntry(), `${width}`).not.toBeNull();
    }
  });

  it('scss: the page keeps no bottom clearance for a floating button', () => {
    for (const file of ['src/app/components/shell/shell.scss', 'src/styles.scss']) {
      const css = readFileSync(join(process.cwd(), file), 'utf8');
      expect(css, file).not.toContain('--fab-clear');
      expect(css, file).not.toContain('hub-fab');
    }
  });

  it('N still opens the entry form on the report pages', async () => {
    const { router } = await render(viewportOf(1440), { url: '/accounting/reports?month=2026-08' });
    press('n');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
  });

  it('opens the entry form with N on /portfolio', async () => {
    const { router } = await render(viewportOf(1440), { url: '/portfolio' });

    const event = press('n');

    expect(event.defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
  });

  it('N on the calendar opens the entry form with the month and day', async () => {
    const { router } = await render(viewportOf(1440), { url: '/accounting?month=2026-10&day=2026-10-21' });

    expect(press('n').defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry?month=2026-10&day=2026-10-21'));
  });

  it('N off the calendar carries no other query to the entry form', async () => {
    const { router } = await render(viewportOf(1440), { url: '/portfolio?tab=dividends' });

    press('n');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
  });

  it("N on a page whose ?month is not the calendar's (報表) opens a bare entry form", async () => {
    const { router } = await render(viewportOf(1440), { url: '/accounting/reports?month=2026-08' });

    press('n');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
  });

  it('N on a page the timeline opened beside it (an entry on the calendar) keeps the month and day', async () => {
    const { router } = await render(viewportOf(1440), { url: '/accounting/entries/7?month=2026-10&day=2026-10-21' });

    press('n');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry?month=2026-10&day=2026-10-21'));
  });

  it('ignores an N another handler already handled, and IME commits', async () => {
    const { router } = await render(viewportOf(1440), { url: '/portfolio' });
    const navigate = vi.spyOn(router, 'navigate');

    const handled = new KeyboardEvent('keydown', { key: 'n', bubbles: true, cancelable: true });
    handled.preventDefault();
    document.body.dispatchEvent(handled);
    expect(press('n', document.body, { isComposing: true }).defaultPrevented).toBe(false);
    expect(press('n', document.body, { keyCode: 229 } as KeyboardEventInit).defaultPrevented).toBe(false);

    expect(navigate).not.toHaveBeenCalled();
    expect(router.url).toBe('/portfolio');
  });

  it('ignores N typed into a field', async () => {
    const { router } = await render(viewportOf(1440), { url: '/portfolio' });
    const input = document.createElement('input');
    document.body.appendChild(input);
    try {
      expect(press('n', input).defaultPrevented).toBe(false);
      expect(router.url).toBe('/portfolio');
    } finally {
      input.remove();
    }
  });

  it('ignores N on a combobox, listbox or spinbutton (p-select focuses a span role="combobox")', async () => {
    const { router } = await render(viewportOf(1440), { url: '/portfolio' });
    const host = document.createElement('div');
    host.innerHTML = `
      <span role="combobox" tabindex="0"></span>
      <ul role="listbox"><li role="option" tabindex="0">A</li></ul>
      <div role="spinbutton" tabindex="0"></div>`;
    document.body.appendChild(host);
    const navigate = vi.spyOn(router, 'navigate');
    try {
      for (const target of Array.from(host.querySelectorAll<HTMLElement>('[role="combobox"], [role="option"], [role="spinbutton"]'))) {
        target.focus();
        expect(press('n', target).defaultPrevented, target.getAttribute('role')!).toBe(false);
      }
      expect(navigate).not.toHaveBeenCalled();
      expect(router.url).toBe('/portfolio');
    } finally {
      host.remove();
    }
  });

  it('ignores N from <body> while a modal dialog is open elsewhere in the page', async () => {
    const { router } = await render(viewportOf(1440), { url: '/portfolio/dividends' });
    const navigate = vi.spyOn(router, 'navigate');
    for (const attrs of [{ role: 'dialog', 'aria-modal': 'true' }, { role: 'alertdialog' }]) {
      const dialog = document.createElement('div');
      for (const [name, value] of Object.entries(attrs)) dialog.setAttribute(name, value);
      document.body.appendChild(dialog);
      try {
        (document.activeElement as HTMLElement | null)?.blur();
        expect(press('n').defaultPrevented, attrs.role).toBe(false);
      } finally {
        dialog.remove();
      }
    }
    expect(navigate).not.toHaveBeenCalled();
    expect(router.url).toBe('/portfolio/dividends');
  });

  it('a 記一筆 click asks a dirty form first and navigates once 放棄 is confirmed', async () => {
    const { newEntry, router } = await render(viewportOf(1440), { url: '/accounting/accounts/5/settings' });
    const registry = TestBed.inject(DirtyFormRegistry);
    const dirty: DirtyAware = { isDirty: () => true, showDiscardPrompt: vi.fn() };
    registry.register(dirty);

    const click = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 });
    newEntry()!.dispatchEvent(click);

    expect(click.defaultPrevented).toBe(true);
    expect(dirty.showDiscardPrompt).toHaveBeenCalledTimes(1);
    expect(router.url).toBe('/accounting/accounts/5/settings');

    registry.confirmDiscard();
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
  });

  it('a 記一筆 click without a dirty form opens the entry form', async () => {
    const { newEntry, router } = await render(viewportOf(1440), { url: '/portfolio' });

    newEntry()!.click();

    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
  });

  it('a 記一筆 click on the calendar carries the month and day', async () => {
    const { newEntry, router } = await render(viewportOf(1440), { url: '/accounting?month=2026-10&day=2026-10-21' });

    newEntry()!.click();

    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry?month=2026-10&day=2026-10-21'));
  });

  it("the 記一筆 link's href follows the calendar month and day after a navigation", async () => {
    const { newEntry, router, settle } = await render(viewportOf(1440), { url: '/portfolio' });
    expect(newEntry()!.getAttribute('href')).toBe('/accounting/entry');

    await router.navigateByUrl('/accounting?month=2026-10&day=2026-10-21');
    await settle();
    expect(newEntry()!.getAttribute('href')).toBe('/accounting/entry?month=2026-10&day=2026-10-21');

    await router.navigateByUrl('/accounting?month=2026-11');
    await settle();
    expect(newEntry()!.getAttribute('href')).toBe('/accounting/entry?month=2026-11');

    await router.navigateByUrl('/settings');
    await settle();
    expect(newEntry()!.getAttribute('href')).toBe('/accounting/entry');
  });

  it("記一筆 (N key) on a page whose ?month is not the calendar's (報表) opens a bare entry form", async () => {
    const { router } = await render(viewportOf(1440), { url: '/accounting/reports?month=2026-08' });

    press('n');
    await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
  });

  it('a modified 記一筆 click (new tab) is left to the browser', async () => {
    const { newEntry, router } = await render(viewportOf(1440), { url: '/portfolio' });
    const navigate = vi.spyOn(router, 'navigate');
    let preventedByShell: boolean | null = null;
    // Records what the shell did, then stops jsdom from following the link.
    const swallow = (event: Event) => {
      preventedByShell = event.defaultPrevented;
      event.preventDefault();
    };
    document.addEventListener('click', swallow, { once: true });

    newEntry()!.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, button: 0, ctrlKey: true }));

    expect(preventedByShell).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
    expect(router.url).toBe('/portfolio');
  });

  it('offsets the main column by the sidebar: expanded when wide, the rail otherwise', async () => {
    const wide = await render(viewportOf(1440), { url: '/portfolio' });
    expect(wide.root().classList.contains('sidebar-expanded')).toBe(true);
    expect(wide.root().classList.contains('sidebar-rail')).toBe(false);
    expect(wide.root().style.getPropertyValue('--sidebar-w')).toBe('248px');

    TestBed.resetTestingModule();
    const narrow = await render(viewportOf(1100), { url: '/portfolio' });
    expect(narrow.root().classList.contains('sidebar-rail')).toBe(true);
    expect(narrow.root().classList.contains('sidebar-expanded')).toBe(false);
    expect(narrow.root().style.getPropertyValue('--sidebar-w')).toBe('72px');
  });

  it('starts the badge refresh once', async () => {
    const { badgeStart, fixture, router } = await render(viewportOf(1440), { url: '/portfolio' });
    await router.navigateByUrl('/settings');
    fixture.detectChanges();

    expect(badgeStart).toHaveBeenCalledTimes(1);
  });

  describe('with the real routes and the accounting layout', () => {
    const real = (width: number, url: string) => render(viewportOf(width), { routes, url, http: true });

    it('820 px: N inside the detail sheet opens the form', async () => {
      const { router, find } = await real(820, '/accounting/entries/9');
      const close = await find('.detail-pane.open .sheet-close');
      close.focus();

      expect(press('n', close).defaultPrevented).toBe(true);
      await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
      await find('.detail-pane app-entry-form');
    });

    it('N inside a nested dialog does nothing', async () => {
      const { router, find } = await real(1440, '/accounting/entries/9');
      await find('.detail-pane app-entry-detail');
      const dialog = document.createElement('div');
      dialog.setAttribute('role', 'dialog');
      const button = document.createElement('button');
      dialog.appendChild(button);
      document.body.appendChild(dialog);
      try {
        button.focus();
        expect(press('n', button).defaultPrevented).toBe(false);
        expect(router.url).toBe('/accounting/entries/9');
      } finally {
        dialog.remove();
      }
    });

    it('820 px: N inside a confirmation (alertdialog) in the sheet does nothing', async () => {
      const { router, find } = await real(820, '/accounting/entries/9');
      const sheet = await find('.detail-pane.open');
      // As the inline 刪除記錄 / 刪除整組 confirmations render: role="alertdialog" without aria-modal.
      const confirm = document.createElement('div');
      confirm.setAttribute('role', 'alertdialog');
      const button = document.createElement('button');
      confirm.appendChild(button);
      sheet.appendChild(confirm);
      try {
        button.focus();
        expect(press('n', button).defaultPrevented).toBe(false);
        expect(router.url).toBe('/accounting/entries/9');
      } finally {
        confirm.remove();
      }
    });

    it('N on a dirty entry form is ignored', async () => {
      const { router, find } = await real(1440, '/accounting/entries/9/edit');
      await find('.detail-pane app-entry-form');
      const dirty: DirtyAware = { isDirty: () => true, showDiscardPrompt: vi.fn() };
      TestBed.inject(DirtyFormRegistry).register(dirty);
      (document.activeElement as HTMLElement | null)?.blur();

      expect(press('n').defaultPrevented).toBe(false);
      expect(dirty.showDiscardPrompt).not.toHaveBeenCalled();
      expect(router.url).toBe('/accounting/entries/9/edit');
    });

    it('820 px: N over unsaved account input asks first and opens the form only after 放棄', async () => {
      const { router, find, settle } = await real(820, '/accounting/accounts/new');
      const name = (await find('.detail-pane app-account-settings .name-input')) as HTMLInputElement;
      name.value = '悠遊卡';
      name.dispatchEvent(new Event('input'));
      const credit = await find('.detail-pane .credit-toggle');
      credit.focus();

      expect(press('n', credit).defaultPrevented).toBe(true);
      const leave = await find('.detail-pane .discard-strip .discard-leave');
      await settle();
      expect(router.url).toBe('/accounting/accounts/new');
      expect(name.value).toBe('悠遊卡');

      leave.click();
      await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
    });

    it('1440 px: a 記一筆 click over unsaved account input asks first and opens the form only after 放棄', async () => {
      const { router, find, newEntry, settle } = await real(1440, '/accounting/accounts/new');
      const name = (await find('.detail-pane app-account-settings .name-input')) as HTMLInputElement;
      name.value = '悠遊卡';
      name.dispatchEvent(new Event('input'));
      await settle();

      const click = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 });
      newEntry()!.dispatchEvent(click);
      expect(click.defaultPrevented).toBe(true);
      const leave = await find('.detail-pane .discard-strip .discard-leave');
      await settle();
      expect(router.url).toBe('/accounting/accounts/new');

      leave.click();
      await vi.waitFor(() => expect(router.url).toBe('/accounting/entry'));
    });

    it('E still edits the selected entry (the layout\'s key)', async () => {
      const { router, find } = await real(1440, '/accounting/entries/9');
      await find('.detail-pane app-entry-detail');

      expect(press('e').defaultPrevented).toBe(true);
      await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/9/edit'));
    });

    it('↓ still walks the list rows (the layout\'s key)', async () => {
      const { router, find } = await real(1440, '/accounting');
      const layout = await find('app-accounting-layout');
      const rows = document.createElement('div');
      for (const id of [7, 8]) {
        const row = document.createElement('a');
        row.dataset['entryId'] = String(id);
        rows.appendChild(row);
      }
      layout.appendChild(rows);

      expect(press('ArrowDown').defaultPrevented).toBe(true);
      await vi.waitFor(() => expect(router.url).toBe('/accounting/entries/7'));
    });

    it('⇧⏎ on the entry form still saves and continues (the layout\'s key)', async () => {
      const { find } = await real(1440, '/accounting/entry');
      await find('.detail-pane app-entry-form');
      const received: EntryCommand[] = [];
      const subscription = TestBed.inject(AccountingShortcutsService).entryCommands.subscribe(command => received.push(command));

      press('Enter', document.body, { shiftKey: true });
      subscription.unsubscribe();

      expect(received).toEqual(['save-continue']);
    });
  });

  describe('toast outlet', () => {
    const outletOf = (el: HTMLElement) => el.querySelector<HTMLElement>('.hub-layout > app-toast-outlet')!;

    it.each([1440, 820, 390])('renders one toast outlet inside .hub-layout at %i px', async (width) => {
      const { el } = await render(viewportOf(width));

      expect(el.querySelectorAll('app-toast-outlet')).toHaveLength(1);
      expect(outletOf(el)).not.toBeNull();
    });
  });
});
