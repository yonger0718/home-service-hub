import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { Component, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { LayoutMode, LayoutModeService, MATCH_MEDIA } from '../../../services/layout-mode.service';
import { NavBadgeService } from '../../../services/nav-badge.service';
import { DirtyAware, DirtyFormRegistry } from '../../accounting/dirty-form.service';
import { NO_TASKS, NotifSummary, notifLabel } from '../../notifications/notif-task';
import { HeaderBellComponent } from './header-bell';

@Component({ template: '' })
class BlankPage {}

async function render(
  mode: LayoutMode = 'phone',
  url = '/accounting',
  notif: NotifSummary = NO_TASKS,
) {
  TestBed.configureTestingModule({
    providers: [
      provideRouter([{ path: '**', component: BlankPage }]),
      { provide: MATCH_MEDIA, useValue: null },
      { provide: NavBadgeService, useValue: { summary: signal(notif), badges: signal({}) } },
    ],
  });
  TestBed.inject(LayoutModeService).set(mode);
  await TestBed.inject(Router).navigateByUrl(url);
  const fixture = TestBed.createComponent(HeaderBellComponent);
  fixture.detectChanges();
  return fixture.nativeElement as HTMLElement;
}

const RED_5: NotifSummary = { total: 5, overdue: 2, tone: 'red', label: notifLabel(5, 2) };
const PRIMARY_3: NotifSummary = { total: 3, overdue: 0, tone: 'primary', label: notifLabel(3, 0) };

describe('HeaderBellComponent', () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => localStorage.clear());

  it('phone + another page: links to /notifications with label, count pill and red tone class', async () => {
    const el = await render('phone', '/accounting', RED_5);
    const link = el.querySelector<HTMLAnchorElement>('a.header-bell')!;

    expect(link).not.toBeNull();
    expect(link.getAttribute('href')).toBe('/notifications');
    expect(link.getAttribute('aria-label')).toBe('通知，5 件要處理，2 件已逾期');
    expect(link.querySelector('i.pi-bell')).not.toBeNull();

    const pill = link.querySelector('.notif-count.header-bell-count')!;
    expect(pill).not.toBeNull();
    expect(pill.textContent?.trim()).toBe('5');
    expect(pill.classList.contains('notif-count--red')).toBe(true);
    expect(pill.getAttribute('aria-hidden')).toBe('true');
  });

  it('phone + primary tone: renders count pill without the red tone class', async () => {
    const el = await render('phone', '/accounting', PRIMARY_3);
    const link = el.querySelector<HTMLAnchorElement>('a.header-bell')!;
    const pill = link.querySelector('.notif-count.header-bell-count')!;

    expect(link.getAttribute('aria-label')).toBe('通知，3 件要處理');
    expect(pill.textContent?.trim()).toBe('3');
    expect(pill.classList.contains('notif-count--red')).toBe(false);
  });

  it('phone + 0 tasks: renders the bell with label 通知 and no count pill', async () => {
    const el = await render('phone', '/accounting', NO_TASKS);
    const link = el.querySelector<HTMLAnchorElement>('a.header-bell')!;

    expect(link).not.toBeNull();
    expect(link.getAttribute('aria-label')).toBe('通知');
    expect(link.querySelector('.notif-count')).toBeNull();
  });

  it.each<LayoutMode>(['sheet', 'panes'])('wide layout (%s): renders nothing', async mode => {
    const el = await render(mode, '/accounting', RED_5);

    expect(el.querySelector('a.header-bell')).toBeNull();
  });

  it('on the notifications nav item: renders nothing', async () => {
    const el = await render('phone', '/notifications', RED_5);

    expect(el.querySelector('a.header-bell')).toBeNull();
  });

  it('uses a 44 × 44 px circle tap target', () => {
    const scss = readFileSync(join(process.cwd(), 'src/app/components/shell/header-bell/header-bell.scss'), 'utf8');
    const rule = /\.header-bell[^{]*\{[^}]*\}/.exec(scss.replace(/\/\*[\s\S]*?\*\//g, ''))![0];
    expect(rule).toContain('flex: 0 0 44px');
    expect(rule).toContain('height: 44px');
    expect(rule).toContain('width: 44px');
  });

  describe('tap', () => {
    function form(dirty: boolean): DirtyAware & { prompts: number } {
      return { prompts: 0, isDirty: () => dirty, showDiscardPrompt() { this.prompts += 1; } };
    }

    function tap(el: HTMLElement, init: MouseEventInit = {}): MouseEvent {
      const event = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0, ...init });
      el.querySelector<HTMLAnchorElement>('a.header-bell')!.dispatchEvent(event);
      return event;
    }

    it('no form: goes to /notifications at once', async () => {
      const el = await render('phone', '/accounting', RED_5);
      const router = TestBed.inject(Router);

      const event = tap(el);
      await Promise.resolve();
      await new Promise(resolve => setTimeout(resolve));

      expect(event.defaultPrevented).toBe(true);
      expect(router.url).toBe('/notifications');
    });

    it('dirty form: asks 放棄 first, stays on 留下, leaves on 放棄', async () => {
      const el = await render('phone', '/accounting/new', RED_5);
      const router = TestBed.inject(Router);
      const registry = TestBed.inject(DirtyFormRegistry);
      const dirty = form(true);
      registry.register(dirty);

      tap(el);
      await new Promise(resolve => setTimeout(resolve));
      expect(dirty.prompts).toBe(1);
      expect(registry.promptOpen()).toBe(true);
      expect(router.url).toBe('/accounting/new');

      registry.cancelDiscard();
      await new Promise(resolve => setTimeout(resolve));
      expect(router.url).toBe('/accounting/new');

      tap(el);
      registry.confirmDiscard();
      await new Promise(resolve => setTimeout(resolve));
      expect(router.url).toBe('/notifications');
    });

    it('clean form: goes at once without a prompt', async () => {
      const el = await render('phone', '/accounting/new', RED_5);
      const clean = form(false);
      TestBed.inject(DirtyFormRegistry).register(clean);

      tap(el);
      await new Promise(resolve => setTimeout(resolve));

      expect(clean.prompts).toBe(0);
      expect(TestBed.inject(Router).url).toBe('/notifications');
    });

    it.each<MouseEventInit>([{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { button: 1 }])(
      'a modified click (%o) is left to the browser',
      async init => {
        const el = await render('phone', '/accounting', RED_5);
        const event = tap(el, init);
        await new Promise(resolve => setTimeout(resolve));

        expect(event.defaultPrevented).toBe(false);
        expect(TestBed.inject(Router).url).toBe('/accounting');
      },
    );
  });
});
