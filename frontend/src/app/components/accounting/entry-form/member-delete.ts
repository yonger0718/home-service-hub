import { codedJson, isDate, isDecimal, isId, isText } from '../moze-reward';

export interface DeletedMemberRow {
  id: number;
  entry_date: string;
  account_id: number;
  account_name: string;
  amount: string;
  currency: string;
  name: string | null;
  kind: string;
}

export interface MemberDeletionPreview {
  members: (DeletedMemberRow & { children: DeletedMemberRow[] })[];
  confirm_token: string;
}

/** Refuse malformed or partial previews: only a complete list offers a confirming request. */
export function memberDeletionPreview(error: unknown): MemberDeletionPreview | null {
  const body = codedJson(error, 'members_unconfirmed') as Partial<MemberDeletionPreview> | null;
  const row = (value: unknown): value is DeletedMemberRow => {
    if (!value || typeof value !== 'object') return false;
    const item = value as Partial<DeletedMemberRow>;
    return isId(item.id) && isDate(item.entry_date) && isId(item.account_id) && isText(item.account_name) &&
      isDecimal(item.amount) && isText(item.currency) && (item.name === null || typeof item.name === 'string') && isText(item.kind);
  };
  if (!body || typeof body.confirm_token !== 'string' || !/^[a-f0-9]{64}$/.test(body.confirm_token) ||
      !Array.isArray(body.members) || !body.members.length) return null;
  const ids: number[] = [];
  for (const member of body.members) {
    if (!row(member) || !Array.isArray(member.children)) return null;
    ids.push(member.id);
    for (const child of member.children) {
      if (!row(child) || !['fee', 'discount'].includes(child.kind)) return null;
      ids.push(child.id);
    }
  }
  return new Set(ids).size === ids.length ? body as MemberDeletionPreview : null;
}
