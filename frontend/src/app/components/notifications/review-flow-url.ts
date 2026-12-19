/**
 * The review flow's URL, `/notifications/recon/<statementId>`, and the e-invoice flow's segment, known in one place:
 * the route matcher and the notification page both read them.
 */

/** A statement id as the flow's URL writes it: a positive integer, no leading zero, at most 15 digits (a safe integer). */
export const REVIEW_FLOW_ID = /^[1-9]\d{0,14}$/;

/** The e-invoice flow's segment: `/notifications/einvoices` (D10; F3 adds `?state=unmatched` on the same URL). */
export const EINVOICE_FLOW_SEGMENT = 'einvoices';
