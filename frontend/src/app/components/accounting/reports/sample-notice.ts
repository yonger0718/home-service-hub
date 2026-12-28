import { SAMPLE_FAMILIES, SampleFamily } from '../../../services/reports.service';

/** What the reports page calls the figures each route family feeds. */
const FAMILY_LABEL: Record<SampleFamily, string> = {
  breakdown: '收支統計',
  trend: '趨勢',
  budgets: '預算',
  saved: '自訂報表',
};

/**
 * The 示範資料 banner of the reports page (#258): no text when every route answered for itself; otherwise the
 * blocks still on the sample, by name, in the fixed order of `SAMPLE_FAMILIES` (never the order they fell back in).
 * It says nothing about the other blocks: they may be the ledger's, still loading, or have failed.
 */
export function sampleNotice(families: readonly SampleFamily[]): string | null {
  const names = SAMPLE_FAMILIES.filter(key => families.includes(key)).map(key => FAMILY_LABEL[key]);
  if (names.length === 0) return null;
  return `報表 API 尚未就緒：${names.join('、')}目前顯示的是示範資料（手稿的 2026 年 10 月範例），不是帳本。`;
}
