// Inicio: the session drawn one of two ways, the schema (cards hanging from a rail) or the space
// view (a small planetary system), with a switch between them that this phone remembers. Above
// both, one line that puts the nova's halo into words.
//
// `#view=esquema` opens the one chosen last; `#view=esquema/espacio` and `#view=esquema/lista`
// open one or the other without changing the choice.

import { h, icon, clear, setText } from '../dom.js';
import { prefs } from '../prefs.js';
import { novaState, onNova } from '../nova.js';
import * as esquema from './esquema.js';
import * as espacio from './espacio.js';

const KINDS = { esquema, espacio };

export function mount(root, ctx, params = []) {
  const forced = params[0] === 'espacio' ? 'espacio' : params[0] === 'lista' ? 'esquema' : '';
  let kind = '';
  let inner = null;

  const capText = h('span');
  const cap = h('div', { class: 'home-cap', role: 'status' }, h('i'), capText);
  const tab = (name, iconName, label) => h('button', { type: 'button', class: 'vswitch-b', 'aria-pressed': 'false', on: { click: () => choose(name) } }, icon(iconName), h('span', { text: label }));
  const tabs = { esquema: tab('esquema', 'schema', 'Esquema'), espacio: tab('espacio', 'orbit', 'Espacio') };
  const body = h('div', { class: 'home-body' });
  const el = h('div', { class: 'home' },
    h('div', { class: 'home-bar' }, cap, h('div', { class: 'vswitch', role: 'group', 'aria-label': 'Cómo ver la sesión' }, tabs.esquema, tabs.espacio)),
    body);
  root.append(el);

  function show(next) {
    if (next === kind) return;
    if (inner && inner.unmount) inner.unmount();
    kind = next;
    const space = kind === 'espacio';
    el.classList.toggle('is-space', space);
    ctx.scroller.classList.toggle('is-space', space);
    ctx.scroller.scrollTop = 0;
    for (const [name, button] of Object.entries(tabs)) {
      button.classList.toggle('on', name === kind);
      button.setAttribute('aria-pressed', name === kind ? 'true' : 'false');
    }
    const holder = h('div', { class: 'home-in' });
    clear(body).append(holder);
    inner = KINDS[kind].mount(holder, ctx) || {};
  }

  function choose(next) {
    prefs.set('home', next);
    show(next);
  }

  const caption = (state) => setText(capText, state.caption);
  const offNova = onNova(caption);
  caption(novaState());
  show(forced || (prefs.get('home') === 'espacio' ? 'espacio' : 'esquema'));

  return {
    update(keys, payload) {
      if (inner && inner.update) inner.update(keys, payload);
    },
    unmount() {
      offNova();
      if (inner && inner.unmount) inner.unmount();
      ctx.scroller.classList.remove('is-space');
    },
    /** For the demo and the self-test: fire a light by hand. */
    pulse: (...args) => inner && inner.pulse && inner.pulse(...args),
  };
}
