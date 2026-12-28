import { HttpErrorResponse } from '@angular/common/http';

/**
 * The real bodies of the merge / release routes: `contracts/merge-release/*.contract.json` at the repository root,
 * written by the service's `tests/integration/test_merge_release_contract.py` from its own answers and compared
 * with them on every run of that module. The app's contract spec reads the same files, so a body the service
 * really sends and the parser refuses fails a test. One import per file (the bundler inlines them); the folder's
 * `index` names every scenario, and the spec checks that this list is that one.
 */
import index from '../../../../../../contracts/merge-release/index.contract.json';
import merge201 from '../../../../../../contracts/merge-release/merge-201.contract.json';
import merge409ConfirmChanged from '../../../../../../contracts/merge-release/merge-409-confirm-changed.contract.json';
import merge409ConfirmGone from '../../../../../../contracts/merge-release/merge-409-confirm-gone.contract.json';
import merge409MatchesUnconfirmed from '../../../../../../contracts/merge-release/merge-409-matches-unconfirmed.contract.json';
import merge409SettlementDividendLine from '../../../../../../contracts/merge-release/merge-409-settlement-dividend-line.contract.json';
import merge409SettlementDividendTwin from '../../../../../../contracts/merge-release/merge-409-settlement-dividend-twin.contract.json';
import merge409StatementMatchedOwner from '../../../../../../contracts/merge-release/merge-409-statement-matched-owner.contract.json';
import release200 from '../../../../../../contracts/merge-release/release-200.contract.json';
import release409MatchesUnconfirmed from '../../../../../../contracts/merge-release/release-409-matches-unconfirmed.contract.json';
import release409StatementMatchedAction from '../../../../../../contracts/merge-release/release-409-statement-matched-action.contract.json';
import releasePreview200ConfirmedOutsidePeriod from '../../../../../../contracts/merge-release/release-preview-200-confirmed-outside-period.contract.json';
import releasePreview200Fill from '../../../../../../contracts/merge-release/release-preview-200-fill.contract.json';
import releasePreview200GroupLine from '../../../../../../contracts/merge-release/release-preview-200-group-line.contract.json';
import releasePreview200NoGroupHint from '../../../../../../contracts/merge-release/release-preview-200-no-group-hint.contract.json';
import releasePreview409SettlementLine from '../../../../../../contracts/merge-release/release-preview-409-settlement-line.contract.json';

/** One recorded answer. `body` is the wire; `detail` (a coded 409 only) is its message parsed, for the reader. */
export interface ContractFixture {
  scenario: string;
  about: string;
  request: { method: string; path: string; query: Record<string, string>; json: unknown };
  status: number;
  body: unknown;
  code?: string;
  detail?: unknown;
}

export const CONTRACT_INDEX = (index as { scenarios: string[] }).scenarios;

export const CONTRACT: Record<string, ContractFixture> = {
  'merge-201': merge201 as ContractFixture,
  'merge-409-confirm-changed': merge409ConfirmChanged as ContractFixture,
  'merge-409-confirm-gone': merge409ConfirmGone as ContractFixture,
  'merge-409-matches-unconfirmed': merge409MatchesUnconfirmed as ContractFixture,
  'merge-409-settlement-dividend-line': merge409SettlementDividendLine as ContractFixture,
  'merge-409-settlement-dividend-twin': merge409SettlementDividendTwin as ContractFixture,
  'merge-409-statement-matched-owner': merge409StatementMatchedOwner as ContractFixture,
  'release-200': release200 as ContractFixture,
  'release-409-matches-unconfirmed': release409MatchesUnconfirmed as ContractFixture,
  'release-409-statement-matched-action': release409StatementMatchedAction as ContractFixture,
  'release-preview-200-confirmed-outside-period': releasePreview200ConfirmedOutsidePeriod as ContractFixture,
  'release-preview-200-fill': releasePreview200Fill as ContractFixture,
  'release-preview-200-group-line': releasePreview200GroupLine as ContractFixture,
  'release-preview-200-no-group-hint': releasePreview200NoGroupHint as ContractFixture,
  'release-preview-409-settlement-line': releasePreview409SettlementLine as ContractFixture,
};

/** The fixture's answer as the app's HTTP client hands a failed call to the screens. */
export function contractError(name: string): HttpErrorResponse {
  const fixture = CONTRACT[name];
  return new HttpErrorResponse({ status: fixture.status, statusText: 'Conflict', error: fixture.body });
}
