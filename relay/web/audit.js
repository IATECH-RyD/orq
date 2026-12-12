// An audit that is not independent: the ticket's reviewer is of the same lab as its author (`same_lab_audit` in
// the ticket's summary, protocol §5). Its APPROVE is not an approval, and no view of the phone shows it as one:
// the verdict says so in the tone of a warning, with the same words everywhere. A computer whose orq does not
// send the field is treated as if it said false.

import { VERDICT } from './labs.js';

export const SAME_LAB_TEXT = 'Auditoría NO independiente (mismo laboratorio): no cuenta como aprobación';
/** The short form, where only a word or two fit (a round's chip). */
export const SAME_LAB_SHORT = 'no independiente';

/** Whether the computer marked this ticket's audit as not independent. Only a real `true` counts. */
export const sameLab = (ticket) => !!ticket && typeof ticket === 'object' && ticket.same_lab_audit === true;

/** `[label, tone]` of a verdict as the views show it: an APPROVE of a marked ticket is not «APRUEBA». */
export function verdictLabel(verdict, ticket) {
  if (verdict === 'APPROVE' && sameLab(ticket)) return [SAME_LAB_SHORT.toUpperCase(), 'warn'];
  return VERDICT[verdict] || [String(verdict || '?'), 'dim'];
}

/** Whether a ticket carries an approval that does not count: marked, and its last verdict a real APPROVE. Without a
 *  verdict known (none yet, or the whole ticket not loaded), the ticket keeps its own cause and the mark goes apart
 *  (B2 of T-049): it never takes the place of «Parado: …» or of a REQUEST_CHANGES. */
export function approvalDoesNotCount(ticket, verdicts = []) {
  if (!sameLab(ticket)) return false;
  const last = verdicts.length ? verdicts[verdicts.length - 1] : null;
  return !!last && last.verdict === 'APPROVE';
}

/** Whether the mark goes apart, as a notice of its own: marked, and no APPROVE of it shown as the cause. */
export const markApart = (ticket, verdicts = []) => sameLab(ticket) && !approvalDoesNotCount(ticket, verdicts);
