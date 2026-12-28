import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import { GroupAction, MatchPreview, matchPreviewView } from '../merge-release';

/**
 * The statement matches a confirmed 合併 / 分開 frees, as the server listed them: one row per statement line
 * (statement date, posting date, amount, how many records) and the fixed sentences. Presentation only; the page
 * that hosts it owns the buttons and the request.
 */
@Component({
  selector: 'app-match-preview',
  standalone: true,
  template: `
    <p class="match-preview-title"><b>{{ view().title }}</b></p>
    <p class="match-preview-body">{{ view().body }}</p>
    <ul class="match-preview-rows">
      @for (row of view().rows; track row.lineId) {
        <li class="match-preview-row">
          <span class="match-preview-main">
            <b class="match-preview-statement">{{ row.statement }}</b>
            <span class="match-preview-sub">{{ row.sub }}</span>
            @if (row.marks.length) {
              <span class="match-preview-marks">
                @for (mark of row.marks; track mark) {
                  <span class="match-preview-mark">{{ mark }}</span>
                }
              </span>
            }
          </span>
          <span class="match-preview-amount">{{ row.amount }}</span>
        </li>
      }
    </ul>
    @for (note of view().notes; track note) {
      <p class="match-preview-warning"><i class="pi pi-exclamation-triangle" aria-hidden="true"></i><span>{{ note }}</span></p>
    }
  `,
  styleUrl: './match-preview.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class MatchPreviewComponent {
  readonly preview = input.required<MatchPreview>();
  readonly action = input.required<GroupAction>();

  protected readonly view = computed(() => matchPreviewView(this.preview(), this.action()));
}
