import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  ElementRef,
  Injector,
  afterNextRender,
  inject,
  Component,
  computed,
  effect,
  input,
  model,
  output,
  signal,
  untracked,
} from '@angular/core';

import { isHandledKey } from '../accounting-ui';
import { SplitFolderComponent } from '../split-folder/split-folder';

import { CategoryNode, defaultCategoryIcon } from '../../../models/accounting.model';

export function categoryIcon(node: CategoryNode, parent: CategoryNode | null, kind: string): string {
  return node.icon ?? parent?.icon ?? defaultCategoryIcon(parent?.name ?? node.name, kind);
}

export function categoryColor(node: CategoryNode, parent: CategoryNode | null): string {
  return node.color ?? parent?.color ?? 'var(--app-surface-soft)';
}

/** Pinned on the server; an API older than the field (no `is_pinned`) reads as not pinned. */
export function isPinnedCategory(node: CategoryNode): boolean {
  return node.is_pinned === true;
}

/** Separator of a pinned sub-category's label on the main page: 「主分類 › 子分類」. */
export const PINNED_PATH_SEPARATOR = ' › ';

/**
 * One tile of the main page. `child` is set for a pinned sub-category shown there as 「主分類 › 子分類」: one tap
 * selects it (parent and child at once). Without `child` the tile is the main category `main`.
 */
export interface MainTile {
  key: string;
  main: CategoryNode;
  child: CategoryNode | null;
  pinned: boolean;
}

/**
 * Main-page order: the pinned main categories, then the pinned sub-categories (by their main category's place in the
 * list, then their own place under it), then every other main category. Each group keeps the list's order, a pinned
 * main category is moved (never listed twice), and a pinned sub-category also stays under its main category. Hidden
 * categories, and the sub-categories of a hidden main category, are left out; without a pin this is `mains` as it was.
 */
export function mainTiles(mains: CategoryNode[]): MainTile[] {
  const tile = (main: CategoryNode, child: CategoryNode | null, pinned: boolean): MainTile => ({
    key: child ? `c${child.id}` : `m${main.id}`, main, child, pinned,
  });
  return [
    ...mains.filter(isPinnedCategory).map(main => tile(main, null, true)),
    ...mains.flatMap(main =>
      main.children.filter(child => !child.is_hidden && isPinnedCategory(child)).map(child => tile(main, child, true)),
    ),
    ...mains.filter(main => !isPinnedCategory(main)).map(main => tile(main, null, false)),
  ];
}

/** Space kept between a revealed bubble and the strip's edge (or the pinned parent tile), in px. */
const BUBBLE_GAP = 8;

/** One child of the entry form's split strip. */
export interface Bubble {
  key: string;
  label: string;
  icon: string;
  color: string;
  amount: string;
  empty: boolean;
  protected: boolean;
}

/** The form's `多類別 TWD −$2,479 · USD +$3 (3)` as its net lines, one per currency. */
export function parentNetLines(text: string | null): string[] {
  const nets = (text ?? '').replace(/^\s*多類別/, '').replace(/\(\d+\)\s*$/, '');
  return nets.split(' · ').map(line => line.trim()).filter(line => line !== '');
}

/**
 * Category chooser with one drill-in grid on every layout. The entry form passes `bubbles` (its children, a parent
 * bubble and ＋); other callers keep the single selected strip.
 */
@Component({
  selector: 'app-category-picker',
  standalone: true,
  imports: [SplitFolderComponent],
  templateUrl: './category-picker.html',
  styleUrl: './category-picker.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(keydown)': 'onGridKeydown($event)' },
})
export class CategoryPickerComponent {
  readonly kind = input.required<string>();
  readonly categories = input<CategoryNode[]>([]);
  readonly amount = input<string | null>(null);
  readonly selected = model<CategoryNode | null>(null);
  readonly picked = output<CategoryNode>();
  readonly bubbles = input<Bubble[]>([]);
  readonly activeBubble = input<string | null>(null);
  readonly parentText = input<string | null>(null);
  readonly addVisible = input(false);
  readonly addDisabled = input(false);
  readonly addHint = input<string | null>(null);
  /** False for the parent and for a protected child: no category can be chosen. */
  readonly gridAllowed = input(true);
  readonly bubbleSelected = output<string>();
  readonly addChild = output<void>();

  readonly parentLines = computed(() => parentNetLines(this.parentText()));

  /** main category whose sub-categories are on screen. */
  readonly openParent = signal<CategoryNode | null>(null);
  /** true while the owner is choosing again after a pick. */
  readonly reopened = signal(false);

  readonly mains = computed(() => this.categories().filter(node => !node.is_hidden));
  /** The main page: pinned main categories, pinned sub-categories, then the rest (see `mainTiles`). */
  readonly tiles = computed(() => mainTiles(this.mains()));
  readonly pathSeparator = PINNED_PATH_SEPARATOR;
  private readonly parentById = computed(() => {
    const parents = new Map<number, CategoryNode>();
    for (const main of this.categories()) {
      for (const child of main.children) {
        parents.set(child.id, main);
      }
    }
    return parents;
  });

  /** The selected node while the grid is collapsed into the strip. */
  readonly strip = computed(() => (this.reopened() ? null : this.selected()));

  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly cdr = inject(ChangeDetectorRef);
  private readonly injector = inject(Injector);

  constructor() {
    effect(() => {
      if (this.selected() === null) {
        untracked(() => {
          this.openParent.set(null);
          this.reopened.set(false);
        });
      }
    });
    // Another bubble never inherits the previous child's drill-in or reopened grid, and is scrolled into the strip.
    effect(() => {
      const key = this.activeBubble();
      untracked(() => {
        this.openParent.set(null);
        this.reopened.set(false);
      });
      if (key !== null) {
        afterNextRender(() => this.revealBubble(key), { injector: this.injector });
      }
    });
  }

  /**
   * Scrolls the strip just enough to show `key`. The parent tile is pinned at the strip's start, so a child is kept clear
   * of it (a plain `scrollIntoView` would leave it under the tile, or scroll the tile itself out of reach).
   */
  private revealBubble(key: string): void {
    const strip = this.host.nativeElement.querySelector<HTMLElement>('.strip.bubbles');
    const bubble = Array.from(strip?.querySelectorAll<HTMLElement>('[data-bubble]') ?? []).find(
      element => element.dataset['bubble'] === key,
    );
    if (!strip || !bubble || key === 'parent') {
      return;
    }
    const pinned = strip.querySelector<HTMLElement>('.parent-bubble')?.offsetWidth ?? 0;
    // The strip is the bubbles' offset parent (position: relative): offsets are in its scroll coordinates.
    const left = bubble.offsetLeft;
    const right = left + bubble.offsetWidth;
    if (left - pinned < strip.scrollLeft) {
      strip.scrollLeft = Math.max(0, left - pinned - BUBBLE_GAP);
    } else if (right > strip.scrollLeft + strip.clientWidth) {
      strip.scrollLeft = right - strip.clientWidth + BUBBLE_GAP;
    }
  }

  /** The selected bubble again reopens its main grid; any other bubble (or the parent) is a selection change. */
  chooseBubble(key: string): void {
    if (key === this.activeBubble() && key !== 'parent' && this.gridAllowed()) {
      this.reopen();
    } else {
      this.bubbleSelected.emit(key);
    }
  }

  /** Colour of a signed amount: `−` negative, `+` positive, zero / unknown neutral. */
  tone(amount: string): string {
    return /[−-]/.test(amount) ? 'neg' : amount.includes('+') ? 'pos' : '';
  }

  parentOf(node: CategoryNode): CategoryNode | null {
    return this.parentById().get(node.id) ?? null;
  }

  /** The sub-categories shown under `main`: the pinned ones first, each part in the list's order. */
  visibleChildren(main: CategoryNode): CategoryNode[] {
    const shown = main.children.filter(child => !child.is_hidden);
    return [...shown.filter(isPinnedCategory), ...shown.filter(child => !isPinnedCategory(child))];
  }

  isPinned(node: CategoryNode): boolean {
    return isPinnedCategory(node);
  }

  iconOf(node: CategoryNode): string {
    return categoryIcon(node, this.parentOf(node), this.kind());
  }

  colorOf(node: CategoryNode): string {
    return categoryColor(node, this.parentOf(node));
  }

  isSelectedMain(main: CategoryNode): boolean {
    const selected = this.selected();
    return !!selected && (selected.id === main.id || this.parentOf(selected)?.id === main.id);
  }

  tapMain(main: CategoryNode): void {
    if (this.visibleChildren(main).length) {
      this.openParent.set(main);
      this.cdr.detectChanges();
      const grid = this.host.nativeElement;
      (grid.querySelector<HTMLButtonElement>('.cat.on:not(.back)') ??
        grid.querySelector<HTMLButtonElement>('.cat:not(.back)'))?.focus();
      return;
    }
    this.pick(main);
  }

  pick(node: CategoryNode): void {
    this.selected.set(node);
    this.openParent.set(null);
    this.reopened.set(false);
    this.picked.emit(node);
  }

  onGridKeydown(event: KeyboardEvent): void {
    if (isHandledKey(event)) return;
    const host = this.host.nativeElement;
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>('.grid button');
    if (!button || !host.contains(button)) return;
    if (event.key === 'Escape' && this.openParent()) {
      event.preventDefault();
      this.back();
    } else if (event.key === 'Escape' && this.reopened() && this.selected()) {
      event.preventDefault();
      this.reopened.set(false);
      this.cdr.detectChanges();
      (host.querySelector<HTMLButtonElement>('[data-bubble][aria-pressed="true"]') ??
        host.querySelector<HTMLButtonElement>('.strip .sel'))?.focus();
    } else if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      if (!event.repeat) button.click();
    } else {
      const buttons = Array.from(host.querySelectorAll<HTMLButtonElement>('.grid button'));
      const columns = this.renderedColumns(buttons);
      const delta: Record<string, number> = {
        ArrowLeft: -1, ArrowRight: 1, ArrowUp: -columns, ArrowDown: columns,
      };
      if (!(event.key in delta)) return;
      event.preventDefault();
      const index = buttons.indexOf(button);
      buttons[Math.max(0, Math.min(buttons.length - 1, index + delta[event.key]))]?.focus();
    }
  }

  /** Measure the first rendered row, including the back tile; adapts to container width. */
  private renderedColumns(buttons: HTMLButtonElement[]): number {
    const top = buttons[0]?.getBoundingClientRect().top;
    const nextRow = buttons.findIndex(button => Math.abs(button.getBoundingClientRect().top - top!) > 1);
    return nextRow > 0 ? nextRow : Math.max(1, buttons.length);
  }

  reopen(): void {
    this.openParent.set(null);
    this.reopened.set(true);
    this.cdr.detectChanges();
    (this.host.nativeElement.querySelector<HTMLButtonElement>('.cat.on') ??
      this.host.nativeElement.querySelector<HTMLButtonElement>('.cat'))?.focus();
  }

  back(): void {
    const parent = this.openParent();
    this.openParent.set(null);
    this.cdr.detectChanges();
    this.host.nativeElement.querySelector<HTMLButtonElement>(
      '[data-category-id="' + parent?.id + '"]',
    )?.focus();
  }
}
