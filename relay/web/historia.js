// Where the person is in the app's own history, so that «Volver», Android's back button or gesture and the
// browser's all do the same: one step back is the screen this one was opened from.
//
// Every entry carries its position in `history.state` (`{at, under}`: how many steps of the app are below it, and
// the view it was opened from), because the browser says that the address changed but not which way it went. A count
// kept only in memory went wrong with a reload, with the browser's forward button and with an app opened straight on
// an artefact: «Volver» then asked for a step back that did not exist, and nothing happened.
//
// It takes the browser's `history` as an argument: relay/test/web-visor.test.ts walks it without a browser.

const markOf = (state) => (state && typeof state === 'object' && Number.isInteger(state.at) && state.at >= 0
  ? { at: state.at, under: typeof state.under === 'string' ? state.under : '' } : null);

export function createTrail(history) {
  let at = -1;           // the position of the entry on screen; -1 before the first one
  let under = '';        // the view it was opened from
  let here = '';         // the view it shows
  return {
    get at() {
      return Math.max(0, at);
    },
    get under() {
      return under;
    },
    /**
     * The address changed (or the app starts): mark the entry and say how the person got to it.
     * `first`: the page has just loaded · `new`: opened from another screen · `back` / `forward`: a step in the
     * history · `same`: this entry shows something else now (`swap`).
     */
    arrive(name) {
      const mark = markOf(history.state);
      let how;
      if (mark) {
        how = at < 0 ? 'first' : mark.at < at ? 'back' : mark.at > at ? 'forward' : 'same';
        ({ at, under } = mark);
      } else {
        how = at < 0 ? 'first' : 'new';
        under = at < 0 ? '' : here;
        at += 1;
        history.replaceState({ at, under }, '');
      }
      here = name;
      return how;
    },
    /** The app opened straight on a screen that has another above it (a notice, a link): put that one below. */
    ground(parentHash, parentName, hash) {
      history.replaceState({ at: 0, under: '' }, '', parentHash);
      history.pushState({ at: 1, under: parentName }, '', hash);
      at = 1;
      under = parentName;
    },
    /** Show something else in this same entry (the next artefact): a step back still leaves where it did. */
    swap(hash) {
      history.replaceState({ at: Math.max(0, at), under }, '', hash);
    },
  };
}
