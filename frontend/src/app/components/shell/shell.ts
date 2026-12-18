import { DOCUMENT } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';

import { LayoutModeService } from '../../services/layout-mode.service';
import { NavBadgeService } from '../../services/nav-badge.service';
import { isHandledKey } from '../accounting/accounting-ui';
import { MobileNavComponent } from '../mobile-nav/mobile-nav';
import { SidebarComponent } from '../sidebar/sidebar';
import { EntryFormLauncher } from './entry-form-launcher';
import { resolveGlobalShortcut } from './global-shortcuts';
import { NavigationStateService } from './navigation-state.service';
import { ToastOutletComponent } from './toast-outlet/toast-outlet';

const EXPANDED_WIDTH = '248px';
const RAIL_WIDTH = '72px';
/** Dialogs whose keys are their own; the accounting detail sheet opts in to app-wide keys (`data-global-shortcuts`). */
const BLOCKING_DIALOG = [
  '[role="dialog"]:not([data-global-shortcuts])',
  '[role="alertdialog"]:not([data-global-shortcuts])',
  '[aria-modal="true"]:not([data-global-shortcuts])',
].join(', ');
/**
 * An open modal anywhere in the page: a click on a PrimeNG p-dialog's plain content moves focus to <body>, outside the
 * dialog's subtree, and N must not tear the dialog down then either.
 */
const OPEN_MODAL = '[aria-modal="true"]:not([data-global-shortcuts]), [role="alertdialog"]:not([data-global-shortcuts])';
/** ARIA text widgets whose letters are input: p-select focuses a `<span role="combobox">`. */
const TYPING_ROLES = '[role="combobox"], [role="listbox"], [role="spinbutton"]';

@Component({
  selector: 'app-shell',
  imports: [RouterOutlet, SidebarComponent, MobileNavComponent, ToastOutletComponent],
  templateUrl: './shell.html',
  styleUrl: './shell.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    '(document:keydown)': 'onGlobalKey($event)',
  },
})
export class ShellComponent {
  private readonly router = inject(Router);
  private readonly document = inject(DOCUMENT);
  protected readonly layout = inject(LayoutModeService);
  protected readonly nav = inject(NavigationStateService);

  protected readonly sidebarExpanded = computed(() => this.nav.sidebarMode() === 'expanded');
  protected readonly sidebarWidth = computed(() => (this.sidebarExpanded() ? EXPANDED_WIDTH : RAIL_WIDTH));

  protected readonly entryForm = inject(EntryFormLauncher);

  constructor() {
    inject(NavBadgeService).start();
  }

  /** N / ⇧N on any page opens the entry form (with the calendar month / day on the calendar); a dirty form is asked first. */
  protected onGlobalKey(event: KeyboardEvent): void {
    if (isHandledKey(event)) {
      return;
    }
    const target = event.target instanceof Element ? event.target : null;
    const typing = target instanceof HTMLElement && (target.isContentEditable || !!target.closest(TYPING_ROLES));
    const targetTag = typing ? 'TEXTAREA' : (target?.tagName ?? null);
    const action = resolveGlobalShortcut(event, {
      url: this.router.url,
      targetTag: targetTag === 'BODY' ? null : targetTag,
      inDialog: !!target?.closest(BLOCKING_DIALOG) || !!this.document.querySelector(OPEN_MODAL),
    });
    if (!action) {
      return;
    }
    event.preventDefault();
    this.entryForm.go();
  }
}
