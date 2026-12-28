import { SAMPLE_FAMILIES } from '../../../services/reports.service';
import { sampleNotice } from './sample-notice';

const TAIL = '目前顯示的是示範資料（手稿的 2026 年 10 月範例），不是帳本。';

describe('sampleNotice (#258)', () => {
  it('has no text while every route answers for itself', () => {
    expect(sampleNotice([])).toBeNull();
  });

  it('names the one block on the sample', () => {
    expect(sampleNotice(['breakdown'])).toBe(`報表 API 尚未就緒：收支統計${TAIL}`);
    expect(sampleNotice(['trend'])).toBe(`報表 API 尚未就緒：趨勢${TAIL}`);
    expect(sampleNotice(['budgets'])).toBe(`報表 API 尚未就緒：預算${TAIL}`);
    expect(sampleNotice(['saved'])).toBe(`報表 API 尚未就緒：自訂報表${TAIL}`);
  });

  it('names several blocks in the fixed order, whatever order they arrive in', () => {
    const expected = `報表 API 尚未就緒：趨勢、預算、自訂報表${TAIL}`;
    expect(sampleNotice(['saved', 'trend', 'budgets'])).toBe(expected);
    expect(sampleNotice(['budgets', 'saved', 'trend'])).toBe(expected);
    expect(sampleNotice([...SAMPLE_FAMILIES].reverse())).toBe(`報表 API 尚未就緒：收支統計、趨勢、預算、自訂報表${TAIL}`);
  });

  it('names a block once', () => {
    expect(sampleNotice(['budgets', 'budgets'])).toBe(`報表 API 尚未就緒：預算${TAIL}`);
  });
});
