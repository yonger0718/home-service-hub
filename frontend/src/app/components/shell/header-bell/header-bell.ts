import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { RouterLink } from '@angular/router';

import { LayoutModeService } from '../../../services/layout-mode.service';
import { NavigationStateService } from '../navigation-state.service';

/**
 * The phone-only 通知 bell link with its unread/overdue count pill. Renders nothing on wide
 * layouts or when already on the 通知 page.
 */
@Component({
  selector: 'app-header-bell',
  imports: [RouterLink],
  templateUrl: './header-bell.html',
  styleUrl: './header-bell.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class HeaderBellComponent {
  protected readonly nav = inject(NavigationStateService);
  private readonly layout = inject(LayoutModeService);

  /** The 通知 bell: phones only, on every page but 通知 itself (it would link to the page being viewed). */
  protected readonly show = computed(
    () => this.layout.mode() === 'phone' && this.nav.activeItem().id !== 'notifications',
  );
}
