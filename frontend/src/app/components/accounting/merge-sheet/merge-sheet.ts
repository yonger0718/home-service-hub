import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  Injector,
  OnInit,
  computed,
  inject,
  input,
  output,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';

import { EntryDetail, LedgerEntry, SplitMergeResult } from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { focusSheetField, isHandledKey, restoreOverlayFocus, trapFocus } from '../accounting-ui';
import { addDays, slashDate } from '../dates';
import { displayCategory, displayTitle, formatMoney } from '../format';
import { MatchPreviewComponent } from '../group-change/match-preview';
import {
  CANCEL_LABEL,
  GroupActionProblem,
  MERGE_MAX,
  MERGE_SPAN_DAYS,
  MERGE_SPAN_TEXT,
  MatchPreview,
  confirmLabel,
  groupActionProblem,
  isMatchesUnconfirmed,
  mergeCandidates,
  parseMatchPreview,
  previewFailedText,
  spanDays,
} from '../merge-release';
import { SheetPullDirective } from '../sheet-pull.directive';

/** The most rows one read brings (the API's page limit). */
const PAGE = 500;

type RowsState = { status: 'loading' } | { status: 'error' } | { status: 'ready'; rows: LedgerEntry[]; more: boolean };

interface RowView {
  entry: LedgerEntry;
  name: string;
  sub: string;
  amount: string;
}

/**
 * 與其他記錄合併: the records near the opened one that the server would take into one 多類別 group, as check rows
 * (laid out as the 選帳 rows), and the merge itself. Only the group link is written.
 *
 * A record the reconciliation matched by itself makes the server answer with the matches it would free instead of
 * merging; the sheet then shows them (`app-match-preview`) and sends the same records again with the confirmation
 * only when the owner presses 取消對應並合併. A refusal of that second call is shown and nothing is sent again.
 */
@Component({
  selector: 'app-merge-sheet',
  standalone: true,
  imports: [MatchPreviewComponent, RouterLink, SheetPullDirective],
  templateUrl: './merge-sheet.html',
  styleUrls: ['../sheet.scss', './merge-sheet.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(keydown)': 'onHostKeydown($event)' },
})
export class MergeSheetComponent implements OnInit {
  private readonly service = inject(AccountingService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly injector = inject(Injector);
  private opener: HTMLElement | null = null;

  /** The record the sheet was opened from: always part of the merge. */
  readonly entry = input.required<EntryDetail>();
  readonly merged = output<SplitMergeResult>();
  readonly closed = output<void>();

  readonly state = signal<RowsState>({ status: 'loading' });
  private readonly picks = signal<ReadonlySet<number>>(new Set());
  readonly busy = signal(false);
  readonly problem = signal<GroupActionProblem | null>(null);
  /** The matches the server would free for the picked records: the confirm step while not null. */
  readonly preview = signal<MatchPreview | null>(null);

  readonly anchorText = computed(() => this.rowView(this.entry()));
  readonly rows = computed(() => {
    const state = this.state();
    return state.status === 'ready' ? state.rows.map(entry => this.rowView(entry)) : [];
  });
  readonly more = computed(() => {
    const state = this.state();
    return state.status === 'ready' && state.more;
  });
  readonly pickedCount = computed(() => this.picks().size);
  /** The picked records with the opened one: what the merge sends. */
  private readonly picked = computed(() => {
    const picks = this.picks();
    const state = this.state();
    return state.status === 'ready' ? state.rows.filter(entry => picks.has(entry.id)) : [];
  });
  readonly spanTooWide = computed(
    () => spanDays([this.entry().entry_date, ...this.picked().map(entry => entry.entry_date)]) > MERGE_SPAN_DAYS,
  );
  readonly full = computed(() => this.pickedCount() >= MERGE_MAX - 1);
  readonly canMerge = computed(() => this.pickedCount() > 0 && !this.spanTooWide() && !this.busy());
  readonly mergeLabel = computed(() => (this.pickedCount() > 0 ? `合併 ${this.pickedCount() + 1} 筆` : '合併'));
  readonly confirmLabel = confirmLabel('merge', true);
  readonly cancelLabel = CANCEL_LABEL;
  readonly spanText = MERGE_SPAN_TEXT;
  readonly scopeText = `只列出前後 ${MERGE_SPAN_DAYS} 天內、同幣別、還沒有分組的支出、收入、應收、應付記錄。`;

  ngOnInit(): void {
    this.opener = this.host.nativeElement.ownerDocument.activeElement as HTMLElement | null;
    focusSheetField(this.host.nativeElement, '.sheet', this.injector);
    this.load();
  }

  /** The records around the opened one's date (also 重試 after a failed read). */
  load(): void {
    const anchor = this.entry();
    this.state.set({ status: 'loading' });
    this.service
      .getAllEntries({ date_from: addDays(anchor.entry_date, -MERGE_SPAN_DAYS), date_to: addDays(anchor.entry_date, MERGE_SPAN_DAYS), limit: PAGE })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: page => this.state.set({ status: 'ready', rows: mergeCandidates(anchor, page.items), more: page.total > page.items.length }),
        error: () => this.state.set({ status: 'error' }),
      });
  }

  isPicked(id: number): boolean {
    return this.picks().has(id);
  }

  toggle(id: number): void {
    if (this.busy()) {
      return;
    }
    const next = new Set(this.picks());
    if (!next.delete(id)) {
      if (this.full()) {
        return;
      }
      next.add(id);
    }
    this.picks.set(next);
    this.problem.set(null);
  }

  /** 合併: the picked records with the opened one, without a confirmation. */
  merge(): void {
    if (this.canMerge()) {
      this.send(false);
    }
  }

  /** 取消對應並合併: the same records again, now with the confirmation of the matches the sheet lists. */
  confirm(): void {
    if (this.preview() !== null && !this.busy()) {
      this.send(true);
    }
  }

  /** 先不要: back to the rows, the picks kept; nothing was written. */
  backToRows(): void {
    this.preview.set(null);
    this.problem.set(null);
    focusSheetField(this.host.nativeElement, '.sheet', this.injector);
  }

  private send(confirmed: boolean): void {
    const ids = [this.entry().id, ...this.picked().map(entry => entry.id)];
    this.busy.set(true);
    this.problem.set(null);
    this.service
      .mergeEntries({ entry_ids: ids }, confirmed)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: result => {
          this.busy.set(false);
          this.merged.emit(result);
        },
        error: (err: unknown) => {
          this.busy.set(false);
          if (!confirmed && isMatchesUnconfirmed(err)) {
            const preview = parseMatchPreview(err);
            if (preview !== null) {
              this.preview.set(preview);
              focusSheetField(this.host.nativeElement, '.sheet', this.injector);
              return;
            }
            this.problem.set({ text: previewFailedText('merge'), links: [] });
            return;
          }
          // A refused confirm (the matches changed, a manual match, a concurrent reconcile) is shown; never sent again.
          this.problem.set(groupActionProblem(err, 'merge', id => this.nameOf(id)));
        },
      });
  }

  private nameOf(id: number): string | null {
    const anchor = this.entry();
    const state = this.state();
    const entry = id === anchor.id ? anchor : state.status === 'ready' ? state.rows.find(row => row.id === id) : undefined;
    return entry ? displayTitle(entry) : null;
  }

  private rowView(entry: LedgerEntry): RowView {
    return {
      entry,
      name: displayTitle(entry),
      sub: [entry.account_name, slashDate(entry.entry_date), entry.category ? displayCategory(entry) : null]
        .filter((part): part is string => !!part)
        .join(' · '),
      amount: formatMoney(entry.amount, entry.currency, { sign: true }),
    };
  }

  cancel(): void {
    if (this.busy()) {
      return;
    }
    restoreOverlayFocus(this.opener, this.host.nativeElement);
    this.closed.emit();
  }

  onHostKeydown(event: KeyboardEvent): void {
    if (isHandledKey(event)) {
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      // Esc on the confirm step leaves that step first (as 先不要); on the rows it closes the sheet.
      if (this.preview() !== null && !this.busy()) {
        this.backToRows();
      } else {
        this.cancel();
      }
      return;
    }
    const sheet = this.host.nativeElement.querySelector<HTMLElement>('.sheet');
    if (event.key === 'Tab' && sheet) {
      trapFocus(sheet, event);
    }
  }
}
