import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import { formatMoney } from '../format';
import { AccountsOverview } from './accounts-overview.service';

interface OverviewGroupRow {
  name: string;
  subtotal: number | null;
  partial: boolean;
  barPct: number | null;
  negative: boolean;
  amountText: string;
}

@Component({
  selector: 'app-accounts-overview',
  standalone: true,
  templateUrl: './accounts-overview.html',
  styleUrl: './accounts-overview.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AccountsOverviewComponent {
  readonly data = input.required<AccountsOverview>();

  protected readonly rows = computed<OverviewGroupRow[]>(() => {
    const { currency, groups } = this.data();
    const maxAbs = Math.max(0, ...groups.map(group => (group.subtotal === null ? 0 : Math.abs(group.subtotal))));
    const sorted = [...groups].sort((a, b) => {
      if (a.subtotal === null && b.subtotal === null) return 0;
      if (a.subtotal === null) return 1;
      if (b.subtotal === null) return -1;
      return Math.abs(b.subtotal) - Math.abs(a.subtotal);
    });
    return sorted.map(group => {
      const subtotal = group.subtotal;
      const barPct =
        subtotal === null
          ? null
          : subtotal === 0 || maxAbs === 0
            ? 0
            : Math.max(2, (Math.abs(subtotal) / maxAbs) * 100);
      return {
        name: group.name,
        subtotal,
        partial: group.partial,
        barPct,
        negative: subtotal !== null && subtotal < 0,
        amountText: subtotal === null ? '—' : formatMoney(subtotal, currency, { sign: true }),
      };
    });
  });

  protected readonly hasTodos = computed(() => {
    const d = this.data();
    return d.importFailed || d.excludedCount > 0;
  });
}
