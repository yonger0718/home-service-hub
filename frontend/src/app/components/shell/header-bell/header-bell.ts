import { LocationStrategy } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { Router } from '@angular/router';

import { LayoutModeService } from '../../../services/layout-mode.service';
import { DirtyFormRegistry } from '../../accounting/dirty-form.service';
import { NavigationStateService } from '../navigation-state.service';

/**
 * The phone-only 通知 bell link with its unread/overdue count pill. Renders nothing on wide
 * layouts or when already on the 通知 page.
 *
 * Some of its hosts are forms (記一筆／編輯, 帳戶資訊, 對帳明細). A plain tap therefore goes through
 * `DirtyFormRegistry`, the same guard as the form's own ✕: a dirty form asks 放棄未儲存的內容？ first and the
 * bell navigates only after 放棄. The link keeps a real href, so a modified click still opens a new tab.
 */
@Component({
  selector: 'app-header-bell',
  templateUrl: './header-bell.html',
  styleUrl: './header-bell.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class HeaderBellComponent {
  protected readonly nav = inject(NavigationStateService);
  private readonly layout = inject(LayoutModeService);
  private readonly router = inject(Router);
  private readonly dirty = inject(DirtyFormRegistry);

  protected readonly href = inject(LocationStrategy).prepareExternalUrl('/notifications');

  /** The 通知 bell: phones only, on every page but 通知 itself (it would link to the page being viewed). */
  protected readonly show = computed(
    () => this.layout.mode() === 'phone' && this.nav.activeItem().id !== 'notifications',
  );

  protected open(event: MouseEvent): void {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    this.dirty.requestClose(() => void this.router.navigateByUrl('/notifications'));
  }
}
