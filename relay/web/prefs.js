// What the person chose on this phone: reading replies aloud, the theme, and how the session is drawn
// (`home`: esquema | espacio; in the space view, `legend`: whether it shows its key, `clean`: whether it shows only
// the scene, without names or the buttons it can do without, `spin`: whether it turns by itself). Kept in localStorage.

const KEY = 'orq.prefs';
// `noticeSeconds`: how long a notice shows inside the open app, 0 (not at all) to 5.
// `read`: the size of what is read (the Maestro's replies, reports, reviews), against the phone's own text size.
// `motion`: how often what moves is drawn: `auto` (smooth on a computer and on a phone that charges, saving on a
// phone on its battery), `smooth` or `saving`.
const DEFAULTS = { speak: false, theme: 'auto', home: 'esquema', legend: true, noticeSeconds: 2.5, read: 1, motion: 'auto' };
const listeners = new Set();
let cache = null;

function read() {
  if (cache) return cache;
  try {
    cache = { ...DEFAULTS, ...JSON.parse(localStorage.getItem(KEY) || '{}') };
  } catch {
    cache = { ...DEFAULTS };
  }
  return cache;
}

/** How long a notice shows with the app open, in seconds: 0 to 5, 2.5 when what is kept is not a number. */
export function noticeSeconds() {
  const value = Number(read().noticeSeconds);
  return Number.isFinite(value) ? Math.min(5, Math.max(0, value)) : DEFAULTS.noticeSeconds;
}

export const prefs = {
  get: (name) => read()[name],
  set(name, value) {
    read()[name] = value;
    try {
      localStorage.setItem(KEY, JSON.stringify(cache));
    } catch { /* it lasts for this visit only */ }
    for (const fn of [...listeners]) fn(name, value);
  },
  on(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  },
  clear() {
    cache = { ...DEFAULTS };
    try {
      localStorage.removeItem(KEY);
    } catch { /* nothing kept */ }
  },
};

/** The sizes of reading text offered, from denser to larger. */
export const READ_SIZES = [[0.87, 'Compacto'], [1, 'Normal'], [1.13, 'Grande']];

/** `auto` follows the phone; `dark` and `light` force one. Also sets the size of reading text. */
export function applyTheme() {
  const read = Number(prefs.get('read'));
  document.documentElement.style.setProperty('--read', String(READ_SIZES.some(([v]) => v === read) ? read : 1));
  const theme = prefs.get('theme');
  const root = document.documentElement;
  if (theme === 'dark' || theme === 'light') root.dataset.theme = theme;
  else delete root.dataset.theme;
  const dark = theme === 'dark' || (theme !== 'light' && !window.matchMedia('(prefers-color-scheme: light)').matches);
  for (const meta of document.querySelectorAll('meta[name="theme-color"]')) meta.setAttribute('content', dark ? '#0a0d13' : '#f4f6f9');
}

/** The ways of drawing what moves offered, as `[value, label]`. */
export const MOTIONS = [['auto', 'Auto'], ['smooth', 'Fluida'], ['saving', 'Ahorro']];

// Whether the phone is on its charger, when the browser says (null when it does not): it decides `auto`.
let charging = null;
try {
  if (typeof navigator !== 'undefined' && navigator.getBattery) {
    navigator.getBattery().then((battery) => {
      const note = () => {
        charging = !!battery.charging;
        for (const fn of [...listeners]) fn('charging', charging);
      };
      note();
      battery.addEventListener('chargingchange', note);
    }).catch(() => {});
  }
} catch { /* no battery to ask */ }

/** Whether what moves is drawn at every refresh of the screen, or sparingly to save the battery. */
export function smoothMotion() {
  const chosen = read().motion;
  if (chosen === 'smooth') return true;
  if (chosen === 'saving') return false;
  const phone = typeof window !== 'undefined' && (!!window.OrqNative || window.matchMedia('(pointer: coarse)').matches);
  return !phone || charging === true;
}
