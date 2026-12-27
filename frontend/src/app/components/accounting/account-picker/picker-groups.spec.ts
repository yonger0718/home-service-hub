// frontend/src/app/components/accounting/account-picker/picker-groups.spec.ts
import { describe, expect, it } from 'vitest';

import { AccountGroup } from '../../../models/accounting.model';
import { makeAccount } from '../testing/fixtures';
import { PINNED_GROUP, PINNED_KEY, isPinnedAccount, pickerGroups, visibleAccounts } from './picker-groups';

const ACCOUNTS = [
  makeAccount({ id: 1, name: '錢包', group_id: 1, group_name: '現金' }),
  makeAccount({ id: 2, name: '玉山 UNI', group_id: 3, group_name: '信用卡', is_credit: true }),
  makeAccount({ id: 3, name: 'Line Bank', group_id: 2, group_name: '銀行' }),
  makeAccount({ id: 4, name: '舊卡', group_id: 3, group_name: '信用卡', is_archived: true }),
  makeAccount({ id: 5, name: '悠遊卡', group_id: null, group_name: null }),
];
const GROUPS: AccountGroup[] = [
  { id: 3, name: '信用卡', sort_order: 0, moze_id: null },
  { id: 1, name: '現金', sort_order: 1, moze_id: null },
  { id: 2, name: '銀行', sort_order: 2, moze_id: null },
];
const names = (groups: ReturnType<typeof pickerGroups>) => groups.map(group => [group.name, group.accounts.map(a => a.name)]);

describe('pickerGroups', () => {
  it('orders groups by sort_order, then 未分組, then 已封存 when allowed', () => {
    expect(names(pickerGroups(ACCOUNTS, GROUPS, { allowArchived: true, exclude: [], query: '' }))).toEqual([
      ['信用卡', ['玉山 UNI']],
      ['現金', ['錢包']],
      ['銀行', ['Line Bank']],
      ['未分組', ['悠遊卡']],
      ['已封存', ['舊卡']],
    ]);
  });

  it('derives groups from group_name order without AccountGroup data and hides archived by default', () => {
    expect(names(pickerGroups(ACCOUNTS, null, { allowArchived: false, exclude: [], query: '' }))).toEqual([
      ['現金', ['錢包']],
      ['信用卡', ['玉山 UNI']],
      ['銀行', ['Line Bank']],
      ['未分組', ['悠遊卡']],
    ]);
  });

  it('hides excluded ids and filters by name or group name, ignoring case', () => {
    const filter = { allowArchived: false, exclude: [1], query: '' };
    expect(visibleAccounts(ACCOUNTS, filter).map(a => a.id)).toEqual([2, 3, 5]);
    expect(names(pickerGroups(ACCOUNTS, null, { ...filter, query: 'line' }))).toEqual([['銀行', ['Line Bank']]]);
    expect(names(pickerGroups(ACCOUNTS, null, { ...filter, query: '信用' }))).toEqual([['信用卡', ['玉山 UNI']]]);
    expect(pickerGroups(ACCOUNTS, null, { ...filter, query: 'zzz' })).toEqual([]);
  });
  it('keeps API group order when excluded or searched accounts hide the first member', () => {
    const accounts = [...ACCOUNTS, makeAccount({ id: 6, name: '零錢', group_name: '現金' })];
    expect(pickerGroups(accounts, null, { allowArchived: false, exclude: [1], query: '' }).map(g => g.name))
      .toEqual(['現金', '信用卡', '銀行', '未分組']);
  });

});

// 釘選 (add-pinned-accounts-categories): invented accounts only.
describe('pickerGroups: 釘選', () => {
  const PIN_GROUPS: AccountGroup[] = [
    { id: 1, name: '測試群組甲', sort_order: 0, moze_id: null },
    { id: 2, name: '測試群組乙', sort_order: 1, moze_id: null },
  ];
  const A1 = makeAccount({ id: 1, name: '測試帳戶一', group_id: 1, group_name: '測試群組甲' });
  const A2 = makeAccount({ id: 2, name: '測試帳戶二', group_id: 1, group_name: '測試群組甲', is_pinned: true });
  const B1 = makeAccount({ id: 3, name: '測試帳戶三', group_id: 2, group_name: '測試群組乙', is_pinned: true, currency: 'JPY' });
  const LOOSE = makeAccount({ id: 4, name: '測試帳戶四', group_id: null, group_name: null });
  const ALL = [A1, A2, B1, LOOSE];
  const open = { allowArchived: false, exclude: [], query: '' };

  it('without a pin there is no 釘選 section and the list is what it was', () => {
    const plain = ALL.map(account => ({ ...account, is_pinned: false }));
    const sections = pickerGroups(plain, PIN_GROUPS, open);
    expect(sections.map(section => section.key)).toEqual(['g1', 'g2', 'none']);
    expect(names(sections)).toEqual([
      ['測試群組甲', ['測試帳戶一', '測試帳戶二']],
      ['測試群組乙', ['測試帳戶三']],
      ['未分組', ['測試帳戶四']],
    ]);
  });

  it('an API older than the field (no is_pinned) reads as no pins', () => {
    const old = ALL.map(account => {
      const { is_pinned: _dropped, ...rest } = account;
      return rest;
    });
    expect(old.some(isPinnedAccount)).toBe(false);
    expect(pickerGroups(old, PIN_GROUPS, open).map(section => section.key)).toEqual(['g1', 'g2', 'none']);
  });

  it('puts pinned accounts first in list order, moved out of their groups; a group left empty is not shown', () => {
    const sections = pickerGroups(ALL, PIN_GROUPS, open);
    expect(sections[0]).toMatchObject({ key: PINNED_KEY, name: PINNED_GROUP });
    expect(names(sections)).toEqual([
      ['釘選', ['測試帳戶二', '測試帳戶三']],
      ['測試群組甲', ['測試帳戶一']],
      ['未分組', ['測試帳戶四']],
    ]);
    // no account is listed twice
    const ids = sections.flatMap(section => section.accounts.map(account => account.id));
    expect(ids).toEqual([2, 3, 1, 4]);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it('keeps the list order inside 釘選 whatever the group order, also without AccountGroup data', () => {
    const reversed = [B1, LOOSE, A2, A1];
    expect(names(pickerGroups(reversed, PIN_GROUPS, open))[0]).toEqual(['釘選', ['測試帳戶三', '測試帳戶二']]);
    expect(names(pickerGroups(ALL, null, open))).toEqual([
      ['釘選', ['測試帳戶二', '測試帳戶三']],
      ['測試群組甲', ['測試帳戶一']],
      ['未分組', ['測試帳戶四']],
    ]);
  });

  it('a pinned archived account is not in 釘選: hidden, or in 已封存 where archived accounts are allowed', () => {
    const archived = [A1, { ...A2, is_archived: true }, B1];
    expect(names(pickerGroups(archived, PIN_GROUPS, open))).toEqual([
      ['釘選', ['測試帳戶三']],
      ['測試群組甲', ['測試帳戶一']],
    ]);
    expect(names(pickerGroups(archived, PIN_GROUPS, { ...open, allowArchived: true }))).toEqual([
      ['釘選', ['測試帳戶三']],
      ['測試群組甲', ['測試帳戶一']],
      ['已封存', ['測試帳戶二']],
    ]);
    // un-archived, the flag it kept puts it back
    expect(names(pickerGroups([A1, A2, B1], PIN_GROUPS, open))[0]).toEqual(['釘選', ['測試帳戶二', '測試帳戶三']]);
  });

  it('an excluded account (the other side of a transfer) is not offered, pinned or not', () => {
    expect(names(pickerGroups(ALL, PIN_GROUPS, { ...open, exclude: [2] }))).toEqual([
      ['釘選', ['測試帳戶三']],
      ['測試群組甲', ['測試帳戶一']],
      ['未分組', ['測試帳戶四']],
    ]);
    expect(pickerGroups(ALL, PIN_GROUPS, { ...open, exclude: [2, 3] }).map(section => section.key)).toEqual(['g1', 'none']);
  });

  it('search narrows 釘選 like every other section, by account or group name', () => {
    expect(names(pickerGroups(ALL, PIN_GROUPS, { ...open, query: '帳戶三' }))).toEqual([['釘選', ['測試帳戶三']]]);
    expect(names(pickerGroups(ALL, PIN_GROUPS, { ...open, query: '群組甲' }))).toEqual([
      ['釘選', ['測試帳戶二']],
      ['測試群組甲', ['測試帳戶一']],
    ]);
    expect(names(pickerGroups(ALL, PIN_GROUPS, { ...open, query: '帳戶一' }))).toEqual([['測試群組甲', ['測試帳戶一']]]);
  });
});
