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
  MERGE_MATCHES_GONE_TEXT,
  MERGE_MAX,
  MERGE_REFUSED_NEXT_TEXT,
  MERGE_SPAN_DAYS,
  MERGE_SPAN_TEXT,
  MatchPreview,
  PREVIEW_CHANGED_TEXT,
  confirmLabel,
  groupActionProblem,
  isMatchesUnconfirmed,
  mergeCandidates,
  parseMergePreview,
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
  /** The list on screen replaced one the owner had confirmed: the matches changed in between. */
  readonly previewChanged = signal(false);
  /** A confirmed merge was refused: the listed matches are withdrawn and the owner starts again with 合併. */
  readonly startAgain = signal(false);
  /** The record ids the list on screen was read for; the confirmation sends exactly these, with that list's code. */
  private listed: readonly number[] | null = null;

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
  readonly changedText = PREVIEW_CHANGED_TEXT;
  readonly startAgainText = MERGE_REFUSED_NEXT_TEXT;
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
    this.startAgain.set(false);
  }

  /** 合併: the picked records with the opened one, without a confirmation. */
  merge(): void {
    if (this.canMerge()) {
      this.send([this.entry().id, ...this.picked().map(entry => entry.id)], null);
    }
  }

  /**
   * 取消對應並合併: the records the listed matches were read for, now with the confirmation. The right to confirm
   * belongs to the list on screen and is used once: whatever the server answers but success withdraws it.
   */
  confirm(): void {
    const listed = this.listed;
    const preview = this.preview();
    if (preview !== null && listed !== null && !this.busy()) {
      this.send(listed, preview.confirmToken);
    }
  }

  /** 先不要: back to the rows, the picks kept; nothing was written. */
  backToRows(): void {
    this.dropPreview();
    this.problem.set(null);
    this.startAgain.set(false);
    focusSheetField(this.host.nativeElement, '.sheet', this.injector);
  }

  private dropPreview(): void {
    this.preview.set(null);
    this.previewChanged.set(false);
    this.listed = null;
  }

  /**
   * One merge call. Unconfirmed (`token` null): a 409 `matches_unconfirmed` is the server's list of what a
   * confirmation would release, shown for the owner to confirm. Confirmed (`token`: the code of the list on screen,
   * used for this one call): any refusal drops the list, its code and the confirm button with them. A confirmed
   * call answered with a new list (the matches changed) shows that list, marked as changed, and waits for a new
   * press with the new code; one answered that no match is in the way any more, or any other refusal, goes back to
   * the rows, where 合併 asks again from the start. The unconfirmed call is never sent by the sheet itself: with
   * nothing in the way any more it would merge.
   */
  private send(ids: readonly number[], token: string | null): void {
    const confirmed = token !== null;
    this.busy.set(true);
    this.problem.set(null);
    this.startAgain.set(false);
    this.service
      .mergeEntries({ entry_ids: [...ids] }, token)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: result => {
          this.busy.set(false);
          this.merged.emit(result);
        },
        error: (err: unknown) => {
          this.busy.set(false);
          this.dropPreview();
          if (isMatchesUnconfirmed(err)) {
            const ask = parseMergePreview(err, confirmed);
            if (ask?.kind === 'list') {
              this.listed = ids;
              this.preview.set(ask.preview);
              this.previewChanged.set(confirmed);
            } else if (ask?.kind === 'gone') {
              this.problem.set({ text: MERGE_MATCHES_GONE_TEXT, links: [] });
            } else {
              this.problem.set({ text: previewFailedText('merge'), links: [] });
              this.startAgain.set(confirmed);
            }
          } else {
            this.problem.set(groupActionProblem(err, 'merge', id => this.nameOf(id)));
            this.startAgain.set(confirmed);
          }
          focusSheetField(this.host.nativeElement, '.sheet', this.injector);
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
