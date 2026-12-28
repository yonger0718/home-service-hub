import { ChangeDetectionStrategy, Component, computed, inject, input } from '@angular/core';

import { GroupChangeService } from '../group-change.service';

/**
 * What the last 合併 / 分開 did, on the page of a record it touched: how many statement matches were freed and
 * whether their statements were reconciled again, which records took the group's name or merchant, and what 復原
 * covers. Stays until ✕ (or the next 合併 / 分開, or a 復原).
 */
@Component({
  selector: 'app-group-change-notice',
  standalone: true,
  template: `
    @if (shown(); as outcome) {
      <div class="group-change-notice" role="status">
        <i class="notice-icon pi pi-info-circle" aria-hidden="true"></i>
        <div class="notice-body">
          <b class="notice-title">{{ outcome.heading }}</b>
          @for (line of outcome.lines; track line) {
            <span class="notice-line">{{ line }}</span>
          }
        </div>
        <button type="button" class="notice-close" aria-label="關閉這則說明" title="關閉這則說明" (click)="close()">
          <i class="pi pi-times" aria-hidden="true"></i>
        </button>
      </div>
    }
  `,
  styleUrl: './group-change-notice.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class GroupChangeNoticeComponent {
  private readonly changes = inject(GroupChangeService);

  /** The record the page shows; the notice appears only for a record of the group that was made or taken apart. */
  readonly entryId = input.required<number | null>();

  protected readonly shown = computed(() => {
    const outcome = this.changes.outcome();
    const id = this.entryId();
    return outcome && id !== null && outcome.memberIds.includes(id) ? outcome : null;
  });

  protected close(): void {
    this.changes.dismiss();
  }
}
