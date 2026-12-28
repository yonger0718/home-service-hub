import { Location } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  Injector,
  OnInit,
  afterNextRender,
  computed,
  effect,
  inject,
  signal,
} from '@angular/core';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { map } from 'rxjs';

import { ENTRY_KIND_LABELS, EntryDetail } from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { injectToasts } from '../../../services/toast.service';
import { GroupChangeNoticeComponent } from '../group-change/group-change-notice';
import { MatchPreviewComponent } from '../group-change/match-preview';
import { GroupChangeService } from '../group-change.service';
import { scheduleActionError } from '../http-errors';
import {
  CANCEL_LABEL,
  GroupActionProblem,
  NOT_REMERGEABLE_TEXT,
  PREVIEW_CHANGED_TEXT,
  RELEASE_PREVIEW_FAILED_TEXT,
  ReleasePreview,
  confirmLabel,
  fillHead,
  fillText,
  groupActionProblem,
  isMatchesUnconfirmed,
  parseReleasePreview,
} from '../merge-release';
import { colorOf, iconOf, isHandledKey } from '../accounting-ui';
import { slashDate } from '../dates';
import { storedGroupNet } from '../entry-detail/split-card';
import { calendarParams, readCalendarQuery } from '../timeline/calendar-url';
import { formatMoney } from '../format';
import { LockBannerComponent } from '../lock-banner/lock-banner';
import { SplitFolderComponent } from '../split-folder/split-folder';
import {
  GroupNavState,
  carriedState,
  childState,
  closeKeepingDay,
  entryCommands,
  groupParentUrl,
  readGroupNavState,
} from './group-nav';
import { HeaderBellComponent } from '../../shell/header-bell/header-bell';
import { BannerComponent } from '../../ui/banner/banner';
import { focusPageIfLost, focusRetryIfLost } from '../retry-focus';

/** The 分開 dialog: the server's preview being read, read, or not readable (`retry`: reading it again may help). */
type ReleaseDialog =
  | { state: 'loading' }
  | { state: 'failed'; problem: GroupActionProblem; retry: boolean }
  /** `changed`: a confirm was answered with new matches; this is the preview read again after it. */
  | { state: 'ready'; preview: ReleasePreview; changed: boolean };

/**
 * The 多類別 group view (PR-9): the split as one record, MOZE style. Routed by one of its members
 * (`entries/:id/group`, or `accounts/:id/entries/:eid/group` from a passbook) because the API reads a split through a
 * member; served by the same phone / sheet / pane outlets as the entry detail. Its child list opens a member's detail
 * one history entry above it; ✕ goes back to the page the group view was opened from, never to a child.
 */
@Component({
  selector: 'app-split-group',
  standalone: true,
  imports: [
    BannerComponent, GroupChangeNoticeComponent, HeaderBellComponent, LockBannerComponent, MatchPreviewComponent, RouterLink,
    SplitFolderComponent,
  ],
  templateUrl: './split-group.html',
  styleUrls: ['../entry-detail/entry-detail.scss', './split-group.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(keydown)': 'onKeydown($event)' },
})
export class SplitGroupComponent implements OnInit {
  private service = inject(AccountingService);
  private route = inject(ActivatedRoute);
  private router = inject(Router);
  /**
   * The calendar month / day this page's URL carries (`{}` off the calendar), kept current while the page stays open:
   * ✕, 編輯, the dissolved-split handover and the child links carry it.
   */
  protected readonly calendarQuery = toSignal(this.route.queryParamMap.pipe(map(calendarParams)), {
    initialValue: calendarParams(this.route.snapshot.queryParamMap),
  });
  private location = inject(Location);
  private destroyRef = inject(DestroyRef);
  private layoutMode = inject(LayoutModeService);
  private host = inject<ElementRef<HTMLElement>>(ElementRef);
  private injector = inject(Injector);
  private readonly toasts = injectToasts();
  private readonly changes = inject(GroupChangeService);

  /** The member the route names (`:eid` under a passbook, else `:id`). */
  readonly routeEntryId = signal<number | null>(null);
  readonly passbookId = signal<number | null>(null);
  /** In the 760–1023 px sheet the sheet's own ✕ closes it. */
  readonly inSheet = computed(() => this.layoutMode.mode() === 'sheet');
  readonly detail = signal<EntryDetail | null>(null);
  readonly loadError = signal(false);
  readonly deleting = signal(false);
  readonly busy = signal(false);
  readonly formError = signal<string | null>(null);
  /** 分開: open while not null. Nothing is written before the owner confirms what the server's preview lists. */
  readonly release = signal<ReleaseDialog | null>(null);
  /** A refused 分開 (the dialog stays, with the pages that help). */
  readonly releaseProblem = signal<GroupActionProblem | null>(null);
  private releaseSeq = 0;
  private readonly navState = signal<GroupNavState>({});
  private panelOpener: HTMLElement | null = null;
  private loadSeq = 0;

  readonly kindLabels = ENTRY_KIND_LABELS;
  readonly formatMoney = formatMoney;
  readonly slashDate = slashDate;
  readonly iconOf = iconOf;
  readonly colorOf = colorOf;

  readonly group = computed(() => this.detail()?.group ?? null);
  /** Every member in group order, protected ones included. */
  readonly members = computed(() => this.detail()?.group_members ?? []);
  readonly first = computed(() => this.members()[0] ?? this.detail());
  /** Per account currency, from the server-signed stored amounts (protected members included). */
  readonly net = computed(() => storedGroupNet(this.members()));
  readonly icons = computed(() => this.members().map(member => ({ icon: iconOf(member), color: colorOf(member) })));
  readonly accountCount = computed(() => new Set(this.members().map(member => member.account_id)).size);
  readonly title = computed(() => this.group()?.name?.trim() || '多類別');
  readonly locked = computed(() => this.detail()?.locked ?? false);
  /** A scheduled period's group is saved by its schedule (PUT /splits answers 409, D29), as the member detail rules. */
  readonly canEdit = computed(() => !!this.detail() && !this.locked() && !this.detail()?.schedule);
  /** 刪除整組 as the member detail offers it: not for a scheduled period's group. */
  readonly canDeleteGroup = computed(() => !!this.detail()?.group && !this.detail()?.schedule);
  /** 分開 as 刪除整組: not for a scheduled period's group (the API answers 409 `group_scheduled`), nor a locked one. */
  readonly canRelease = computed(() => this.canDeleteGroup() && !this.locked());
  /** The members that take the group's name / merchant at the release, as the preview lists them. */
  readonly releaseFills = computed(() => {
    const dialog = this.release();
    if (dialog?.state !== 'ready') {
      return [];
    }
    const preview = dialog.preview;
    return preview.wouldFill.map(item => ({ id: item.entryId, label: this.memberLabel(item.entryId), text: fillText(item.fields, preview) }));
  });
  readonly releaseFillHead = computed(() => fillHead(this.releaseFills().length));
  readonly releaseGoLabel = computed(() => {
    const dialog = this.release();
    return confirmLabel('release', dialog?.state === 'ready' && dialog.preview.matches !== null);
  });
  readonly releaseCancelLabel = computed(() => {
    const dialog = this.release();
    return dialog?.state === 'ready' && dialog.preview.matches !== null ? CANCEL_LABEL : '取消';
  });
  readonly notRemergeableText = NOT_REMERGEABLE_TEXT;
  readonly previewChangedText = PREVIEW_CHANGED_TEXT;
  /** A child opened from here sits one history entry above this view. */
  readonly childState = computed<GroupNavState>(() => childState(this.navState()));
  /** This view took a child's place (「← 多類別」): its children take its place in turn, nothing stacks. */
  readonly childReplacesUrl = computed(() => this.navState().viaGroup === true);

  constructor() {
    // A 復原 of a merge took this group apart (or one of a release built a new one): read the member again.
    let seen = this.changes.undone();
    effect(() => {
      const count = this.changes.undone();
      if (count !== seen) {
        seen = count;
        const id = this.routeEntryId();
        if (id !== null) {
          this.load(id);
        }
      }
    });
  }

  ngOnInit(): void {
    this.route.paramMap.pipe(takeUntilDestroyed(this.destroyRef)).subscribe(params => {
      const passbook = params.get('eid') !== null;
      const id = Number(passbook ? params.get('eid') : params.get('id'));
      this.navState.set(readGroupNavState(this.router, this.location));
      this.routeEntryId.set(id);
      this.passbookId.set(passbook ? Number(params.get('id')) : null);
      this.deleting.set(false);
      this.busy.set(false);
      this.formError.set(null);
      this.release.set(null);
      this.releaseProblem.set(null);
      this.releaseSeq++;
      this.panelOpener = null;
      if (this.detail()?.id !== id) {
        this.detail.set(null);
      }
      this.load(id);
    });
  }

  private lastLoadId: number | null = null;

  /** A 重試 in flight: the banner stays (same element, nothing re-announced) with its button disabled. */
  readonly retrying = signal(false);

  private endRetry(ok: boolean): void {
    if (!this.retrying()) {
      return;
    }
    this.retrying.set(false);
    if (ok) {
      focusPageIfLost(this.host.nativeElement, this.injector, 'h1');
    } else {
      focusRetryIfLost(this.host.nativeElement, this.injector, '.page-load-error .banner-action');
    }
  }

  /** 重試 on the read-failure banner: the entry the route last asked for. */
  retry(): void {
    if (this.retrying()) {
      return;
    }
    if (this.lastLoadId !== null) {
      this.retrying.set(true);
      this.load(this.lastLoadId);
    }
  }

  private load(id: number): void {
    this.lastLoadId = id;
    const seq = ++this.loadSeq;
    this.service
      .getEntry(id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: detail => {
          if (seq !== this.loadSeq) {
            return;
          }
          if (detail.group?.kind !== 'split') {
            // No longer a split (dissolved to one member): the entry's own detail takes this history entry.
            void this.router.navigate(entryCommands(id, this.passbookId()), {
              replaceUrl: true,
              state: carriedState(this.navState()),
              queryParams: this.calendarQuery(),
            });
            return;
          }
          this.detail.set(detail);
          this.loadError.set(false);
          this.endRetry(true);
        },
        error: () => {
          if (seq === this.loadSeq) {
            this.detail.set(null);
            this.loadError.set(true);
            this.endRetry(false);
          }
        },
      });
  }

  childCommands(memberId: number): (string | number)[] {
    return entryCommands(memberId, this.passbookId());
  }

  memberTitle(member: EntryDetail['group_members'][number]): string {
    return member.name || member.category?.split('/').pop() || this.kindLabels[member.kind];
  }

  /** 應收／應付 for a receivable / payable member (its row shows 對象 instead of the account), else null. */
  partyMark(member: EntryDetail['group_members'][number]): string | null {
    return member.kind === 'receivable' ? '應收' : member.kind === 'payable' ? '應付' : null;
  }

  /**
   * ✕ and after 刪除整組: opened from a list row, back to that list (nothing added to history); with `closeTo` that
   * fixed page; else (deep link, ↑ ↓) the parent list. On the calendar (a `day` in the URL) the list it lands on then
   * shows the day the URL shows now, in place: the grid may have moved the day since the page opened (`closeKeepingDay`).
   */
  close(): void {
    const state = this.navState();
    const query = this.route.snapshot.queryParamMap;
    const parentUrl = groupParentUrl(this.router, state, this.passbookId(), query);
    closeKeepingDay(this.router, this.location, state, parentUrl, readCalendarQuery(query), true);
  }

  /** 編輯: the entry form for this split with the parent (多類別) bubble selected, keeping the calendar month / day. */
  edit(): void {
    const detail = this.detail();
    if (!detail || !this.canEdit()) {
      return;
    }
    void this.router.navigate(['/accounting/entries', detail.id, 'edit'], { queryParams: { select: 'parent', ...this.calendarQuery() } });
  }

  openDelete(): void {
    if (!this.detail() || this.locked()) {
      return;
    }
    const active = this.host.nativeElement.ownerDocument.activeElement;
    this.panelOpener = active instanceof HTMLElement && this.host.nativeElement.contains(active) ? active : null;
    this.formError.set(null);
    this.deleting.set(true);
  }

  closePanel(): void {
    this.deleting.set(false);
    this.release.set(null);
    this.releaseProblem.set(null);
    this.releaseSeq++;
    const opener = this.panelOpener;
    this.panelOpener = null;
    if (opener?.isConnected) {
      afterNextRender(() => opener.focus(), { injector: this.injector });
    }
  }

  /** `機票 −$1,200`: a member as the dialogs and the notice name it. */
  private memberLabel(entryId: number): string {
    const member = this.members().find(candidate => candidate.id === entryId);
    return member ? `${this.memberTitle(member)} ${formatMoney(member.amount, member.currency, { sign: true })}` : `記錄 #${entryId}`;
  }

  private memberName(entryId: number): string | null {
    const member = this.members().find(candidate => candidate.id === entryId);
    return member ? this.memberTitle(member) : null;
  }

  /**
   * 分開: opens the dialog and reads the server's preview (a route that writes nothing). The dialog offers the
   * confirm only for a preview that holds together.
   */
  openRelease(): void {
    const group = this.detail()?.group;
    if (!group || !this.canRelease() || this.busy()) {
      return;
    }
    const active = this.host.nativeElement.ownerDocument.activeElement;
    this.panelOpener = active instanceof HTMLElement && this.host.nativeElement.contains(active) ? active : null;
    this.deleting.set(false);
    this.formError.set(null);
    this.readReleasePreview(group.id, false);
    afterNextRender(() => this.host.nativeElement.querySelector<HTMLElement>('.release-confirm')?.focus(), { injector: this.injector });
  }

  /** 重試 on a preview that could not be read. */
  retryReleasePreview(): void {
    const group = this.detail()?.group;
    if (group && this.release()?.state === 'failed') {
      this.readReleasePreview(group.id, false);
    }
  }

  private readReleasePreview(groupId: number, changed: boolean): void {
    const seq = ++this.releaseSeq;
    this.releaseProblem.set(null);
    this.release.set({ state: 'loading' });
    this.service
      .getReleasePreview(groupId)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: answer => {
          if (seq !== this.releaseSeq) {
            return;
          }
          const preview = parseReleasePreview(answer, groupId);
          this.release.set(
            preview
              ? { state: 'ready', preview, changed }
              : { state: 'failed', problem: { text: RELEASE_PREVIEW_FAILED_TEXT, links: [] }, retry: true },
          );
        },
        error: (error: unknown) => {
          if (seq !== this.releaseSeq) {
            return;
          }
          // A refusal the server words (409 / 404) is final until something changes; anything else may be retried.
          const refused = error instanceof HttpErrorResponse && (error.status === 409 || error.status === 404 || error.status === 403);
          this.release.set({
            state: 'failed',
            problem: refused ? groupActionProblem(error, 'release', id => this.memberName(id)) : { text: RELEASE_PREVIEW_FAILED_TEXT, links: [] },
            retry: !refused,
          });
        },
      });
  }

  /**
   * The dialog's confirm. `release_matches` is sent only when the preview the owner is looking at listed matches.
   * If the server then asks for a confirmation the owner has not given (matches made since the preview), nothing is
   * resent: the preview is read again and shown, marked as changed.
   */
  confirmRelease(): void {
    const detail = this.detail();
    const group = detail?.group;
    const dialog = this.release();
    if (!detail || !group || dialog?.state !== 'ready' || this.busy() || !this.canRelease()) {
      return;
    }
    const id = detail.id;
    const labels = new Map(dialog.preview.memberIds.map(entryId => [entryId, this.memberLabel(entryId)]));
    this.busy.set(true);
    this.releaseProblem.set(null);
    this.service
      .releaseSplit(group.id, dialog.preview.matches !== null)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: result => {
          this.changes.released(result, entryId => labels.get(entryId) ?? `記錄 #${entryId}`);
          if (this.detail()?.id !== id) {
            return;
          }
          this.busy.set(false);
          this.release.set(null);
          this.panelOpener = null;
          // The group is gone: the read hands this history entry to the member's own page.
          this.load(id);
        },
        error: (error: unknown) => {
          if (this.detail()?.id !== id) {
            return;
          }
          this.busy.set(false);
          if (isMatchesUnconfirmed(error)) {
            this.readReleasePreview(group.id, true);
            return;
          }
          this.releaseProblem.set(groupActionProblem(error, 'release', entryId => this.memberName(entryId)));
        },
      });
  }

  /** Esc with the delete confirmation open closes it first and is marked handled (the sheet stays open). */
  onKeydown(event: KeyboardEvent): void {
    if (isHandledKey(event) || (!this.deleting() && this.release() === null) || event.key !== 'Escape') {
      return;
    }
    event.preventDefault();
    this.closePanel();
  }

  confirmDeleteGroup(): void {
    const detail = this.detail();
    const group = detail?.group;
    if (!detail || !group || this.locked() || this.busy()) {
      return;
    }
    const id = detail.id;
    this.busy.set(true);
    this.service
      .deleteSplit(group.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: () => {
          if (this.detail()?.id !== id) {
            return;
          }
          this.busy.set(false);
          this.close();
        },
        error: error => {
          if (this.detail()?.id !== id) {
            return;
          }
          this.busy.set(false);
          this.formError.set(scheduleActionError(error, this.toasts));
        },
      });
  }
}
