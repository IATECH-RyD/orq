// Where the person is in a list that grows at its end (the chat, «Actividad»), so that nothing that arrives or is
// drawn again moves what they are reading. Items that stay across a redraw say which they are with `data-k`.

import { NEAR_END } from './actividad.js';

export const atEnd = (scroller) => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < NEAR_END;

// layout position, which neither scrolling nor the entry animation changes
function topOf(el) {
  let y = 0;
  for (; el; el = el.offsetParent) y += el.offsetTop;
  return y;
}

/** `{end: true}` at the end of the list; else the first item in view and how far from the top of the screen it is. */
export function placeOf(scroller, list) {
  if (atEnd(scroller)) return { end: true };
  const base = topOf(scroller);
  const top = scroller.scrollTop;
  for (const item of list.children) {
    if (!item.dataset.k) continue;
    const at = topOf(item) - base;
    if (at + item.offsetHeight > top) return { end: false, k: item.dataset.k, off: at - top, top };
  }
  return { end: false, top };
}

/** Put the person back where `placeOf` found them. An item no longer there leaves the position by its number. */
export function goBackTo(scroller, list, place) {
  const item = place.k ? [...list.children].find((e) => e.dataset.k === place.k) : null;
  scroller.scrollTop = item ? topOf(item) - topOf(scroller) - place.off : place.top || 0;
}

export const itemKey = (ev) => `${ev.ts}|${ev.kind}|${(ev.data && ev.data.id) || ''}`;
