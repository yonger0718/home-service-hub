import { HttpErrorResponse } from '@angular/common/http';
import type { Observable } from 'rxjs';

import { guardedRetry } from '../../../services/toast-retry';
import { type ToastScope, toastText } from '../../../services/toast.service';
import { knownWriteReason } from '../../accounting/http-errors';

/** The 409 answer of an undo: the row moved after 已處理 (a new statement, new findings, another ack). */
export const UNDO_CHANGED_TOAST = '這筆已經變動，沒有復原';

/**
 * 復原 of an 已處理 (#426), shared by the notification page and the two import cards: posts the undo, toasts the answer
 * and always re-reads (on success the item is pending again; on a failure the undo may have committed).
 */
export function undoAck(toasts: ToastScope, name: string, send: () => Observable<void>, reread: () => void): void {
  send().subscribe({
    next: () => {
      toasts.done(`已復原：${name}`);
      reread();
    },
    error: (err: unknown) => {
      if (err instanceof HttpErrorResponse && err.status === 409) {
        toasts.error(UNDO_CHANGED_TOAST);
      } else {
        console.error(`復原失敗（${name}）`, err);
        const reason = knownWriteReason(err);
        const text = reason === null ? `${name} 復原失敗` : toastText(`${name} 復原失敗`, reason);
        toasts.error(text, { retry: guardedRetry(err, toasts, text, () => false, () => undoAck(toasts, name, send, reread)) });
      }
      reread();
    },
  });
}
