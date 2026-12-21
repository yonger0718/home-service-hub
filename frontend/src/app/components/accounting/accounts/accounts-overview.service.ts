import { Injectable, signal } from '@angular/core';

export interface AccountsOverviewGroup {
  name: string;
  subtotal: number | null;
  partial: boolean;
}

export interface AccountsOverview {
  currency: string;
  groups: AccountsOverviewGroup[];
  importFailed: boolean;
  excludedCount: number;
}

/**
 * What the accounts list publishes for the accounting layout's empty right pane. The latest import's review count is
 * left out on purpose: it is the stored summary of that run, never goes down, and no page acts on it.
 */
@Injectable({ providedIn: 'root' })
export class AccountsOverviewService {
  readonly data = signal<AccountsOverview | null>(null);
}
