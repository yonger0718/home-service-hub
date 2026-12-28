import { DestroyRef, Injectable, Signal, inject, signal } from '@angular/core';
import { catchError, forkJoin, map, of } from 'rxjs';

import { ReleasedMatch, SplitMergeResult, SplitReleaseResult } from '../../models/accounting.model';
import { AccountingService } from '../../services/accounting.service';
import { ToastService } from '../../services/toast.service';
import {
  GroupAction,
  NOT_REMERGEABLE_TEXT,
  ReconcileState,
  filledLine,
  releasedLine,
  releasedLineCount,
  releasedStatements,
  undoFailedText,
  undoScopeLine,
} from './merge-release';
import { StatementsService } from './statements/statements.service';

/** What a finished 合併 / 分開 did, shown on the pages of the records it touched until it is closed. */
export interface GroupChangeOutcome {
  readonly action: GroupAction;
  /** The records of the group that was made or taken apart. */
  readonly memberIds: readonly number[];
  readonly heading: string;
  readonly lines: readonly string[];
}

/**
 * The part of 合併 / 分開 that outlives the page that asked: after the write the group page is gone (a release) or
 * the record page reloads into a group member (a merge), so the result is kept here.
 *
 * After a write it: raises 完成 with 復原 where the reverse call can work (after a merge: the release of the new
 * group; after a release: a merge of the former members, only when the server said `remergeable`); reconciles each
 * statement a freed match belonged to, once, so the inbox is current (a failure is reported in the notice and never
 * retried); and keeps the notice (`outcome`) with what was freed and what was filled.
 *
 * 復原 sends the reverse call without a confirmation: if the records were matched again meanwhile the server asks
 * for one, and the toast sends the owner to the page whose dialog lists those matches. Root-provided with the root
 * injector's DestroyRef, so the toast's action outlives the page.
 */
@Injectable({ providedIn: 'root' })
export class GroupChangeService {
  private readonly accounting = inject(AccountingService);
  private readonly statements = inject(StatementsService);
  private readonly toasts = inject(ToastService).scope(inject(DestroyRef));
  private readonly outcomeState = signal<GroupChangeOutcome | null>(null);
  private readonly undoneCount = signal(0);
  private seq = 0;

  /** The last finished 合併 / 分開, until closed, undone or replaced by the next one. */
  readonly outcome: Signal<GroupChangeOutcome | null> = this.outcomeState.asReadonly();
  /** Bumped after a 復原 changed the ledger: an open record or group page reads its record again. */
  readonly undone: Signal<number> = this.undoneCount.asReadonly();

  /** The notice's ✕. */
  dismiss(): void {
    this.seq++;
    this.outcomeState.set(null);
  }

  /** A merge the server answered 201. */
  merged(result: SplitMergeResult): void {
    const count = result.member_ids.length;
    this.finish('merge', result.member_ids, `已把 ${count} 筆記錄合併成一組。`, result.released_matches, () => [], true);
    this.toasts.done(`已合併成一組（${count} 筆）`, { undo: () => this.undoMerge(result) });
  }

  /** A release the server answered 200; `labelOf` names a former member as the group page showed it. */
  released(result: SplitReleaseResult, labelOf: (entryId: number) => string): void {
    const count = result.member_ids.length;
    const filled = filledLine(result.filled, labelOf);
    const extra = (): string[] => [...(filled ? [filled] : []), ...(result.remergeable ? [] : [NOT_REMERGEABLE_TEXT])];
    this.finish('release', result.member_ids, `已分開成 ${count} 筆記錄，群組已移除。`, result.released_matches, extra, result.remergeable);
    const text = `已分開成 ${count} 筆記錄`;
    if (result.remergeable) {
      this.toasts.done(text, { undo: () => this.undoRelease(result) });
    } else {
      this.toasts.done(text);
    }
  }

  private finish(
    action: GroupAction,
    memberIds: readonly number[],
    heading: string,
    released: readonly ReleasedMatch[],
    extra: () => string[],
    undoable: boolean,
  ): void {
    const seq = ++this.seq;
    const count = releasedLineCount(released);
    const show = (reconcile: ReconcileState): void => {
      if (seq !== this.seq) {
        return; // closed, undone or replaced meanwhile
      }
      const line = releasedLine(count, reconcile);
      const lines = [...(line ? [line] : []), ...extra(), ...(count > 0 && undoable ? [undoScopeLine(action)] : [])];
      this.outcomeState.set({ action, memberIds, heading, lines });
    };
    const statements = releasedStatements(released);
    if (statements.length === 0) {
      show({ state: 'none' });
      return;
    }
    show({ state: 'running' });
    // Each statement once; a failure (or a run that re-derived nothing) is counted, never retried.
    forkJoin(
      statements.map(statement =>
        this.statements.reconcile(statement.accountId, statement.statementId).pipe(
          map(result => !result?.skipped),
          catchError(() => of(false)),
        ),
      ),
    ).subscribe(results => {
      show({ state: 'done', total: results.length, failed: results.filter(ok => !ok).length });
      this.accounting.markEntriesChanged();
    });
  }

  private undoMerge(result: SplitMergeResult): void {
    this.toasts.progress('復原中…');
    this.accounting.releaseSplit(result.group_id).subscribe({
      next: () => this.afterUndo('已復原：群組已拆開'),
      error: (err: unknown) => this.toasts.error(undoFailedText(err, 'merge')),
    });
  }

  private undoRelease(result: SplitReleaseResult): void {
    this.toasts.progress('復原中…');
    this.accounting
      .mergeEntries({ entry_ids: [...result.member_ids], name: result.name, merchant: result.merchant, description: result.description })
      .subscribe({
        next: () => this.afterUndo('已復原：記錄已合回一組'),
        error: (err: unknown) => this.toasts.error(undoFailedText(err, 'release')),
      });
  }

  private afterUndo(text: string): void {
    this.dismiss();
    this.undoneCount.update(count => count + 1);
    this.toasts.done(text);
  }
}
