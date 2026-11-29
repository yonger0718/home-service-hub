import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import { displayedSign, formatMoney } from '../format';

/** TWD amount in the same pill look as app-pct-badge; null shows 「—」 neutral. */
@Component({
  selector: 'app-amount-badge',
  template: `<span class="pct-badge" [class.down]="isDown()" [class.neutral]="isNeutral()">{{ formatted() }}</span>`,
  styleUrl: '../pct-badge/pct-badge.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AmountBadgeComponent {
  readonly value = input<number | null | undefined>(null);

  private readonly num = computed(() => {
    const raw = this.value();
    if (raw == null) return null;
    const n = Number(raw);
    return Number.isFinite(n) ? n : null;
  });
  protected readonly formatted = computed(() => {
    const n = this.num();
    return n === null ? '—' : formatMoney(n, { sign: 'change' });
  });
  private readonly sign = computed(() => {
    const n = this.num();
    return n === null ? 0 : displayedSign(n, this.formatted());
  });
  protected readonly isDown = computed(() => this.sign() < 0);
  protected readonly isNeutral = computed(() => this.sign() === 0);
}
