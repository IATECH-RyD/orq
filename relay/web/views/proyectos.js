// Opening another project of the computer from the phone: the list the PC offers, and a new one.
// The PC opens `orq rc` in the project chosen; it shows up in Sesiones a few seconds later.

import { h, icon, clear, fmtAgo } from '../dom.js';
import { canOrder } from '../state.js';
import { sheet, toast, button } from '../ui.js';

function loading(text) {
  return h('div', { class: 'loading' }, h('i', { class: 'spin' }), h('span', { text }));
}

export async function openProjects(ctx) {
  const content = h('div', { class: 'convs' }, loading('Pidiendo los proyectos al ordenador…'));
  const box = sheet({ title: 'Abrir un proyecto', content });
  if (!canOrder()) {
    clear(content).append(h('p', { class: 'sheet-err', text: 'El ordenador no está conectado. Enciéndelo, o abre orq rc home en él.' }));
    return;
  }
  let res;
  try {
    res = await ctx.net.order({ op: 'project.list' });
  } catch (err) {
    clear(content).append(h('p', { class: 'sheet-err', text: err.code === 'rejected' && /no conoce/.test(err.message)
      ? 'El orq de este ordenador es anterior: actualízalo para abrir proyectos desde aquí.' : err.message }));
    return;
  }
  const items = Array.isArray(res.projects) ? res.projects : [];
  const roots = Array.isArray(res.roots) ? res.roots : [];
  clear(content);

  const go = async (body, label) => {
    box.close();
    toast(`Abriendo ${label}…`, { ms: 3000 });
    try {
      const r = await ctx.net.order(body, { timeout: 45000 });
      toast(r.text || `${label} abierto.`, { kind: 'ok', ms: 7000 });
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  };

  // a new project, empty, with its repository
  if (roots.length) {
    const name = h('input', { class: 'field', type: 'text', placeholder: 'nombre-del-proyecto', 'aria-label': 'Nombre del proyecto nuevo',
      maxLength: 60, autocapitalize: 'off', autocomplete: 'off', spellcheck: false, enterKeyHint: 'go' });
    const where = roots.length > 1
      ? h('select', { class: 'field', 'aria-label': 'Carpeta' }, roots.map((r) => h('option', { value: r.id, text: r.path })))
      : null;
    const create = button('Crear y abrir', { kind: 'small primary', iconName: 'plus', disabled: true, onClick: () => {
      const value = name.value.trim();
      if (value) go({ op: 'project.new', name: value, root: where ? where.value : roots[0].id }, value);
    } });
    name.addEventListener('input', () => { create.disabled = !/^[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}$/.test(name.value.trim()); });
    name.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter') return;
      e.preventDefault();          // else the Enter also presses «Abrir un proyecto» once the focus is back on it
      if (!create.disabled) create.click();
    });
    content.append(h('div', { class: 'proj-new' },
      h('b', { text: 'Proyecto nuevo' }),
      h('span', { class: 'proj-s', text: `Una carpeta vacía con su repositorio git, en ${roots.length > 1 ? 'la carpeta que elijas' : roots[0].path}. Después le pides al Maestro qué construir.` }),
      where, h('div', { class: 'proj-row' }, name, create)));
  }

  if (!items.length) {
    content.append(h('p', { class: 'sheet-err', text: roots.length
      ? 'No hay proyectos en esas carpetas todavía.'
      : 'Este ordenador no dice dónde están los proyectos: en la configuración de orq, añade en [rc] projects = ["C:/ruta/a/tus/proyectos"].' }));
    return;
  }
  for (const p of items) {
    const sub = [p.where, p.open ? 'abierto' : '', p.used ? 'usado ' + fmtAgo(p.used) : ''].filter(Boolean).join(' · ');
    content.append(h('button', {
      type: 'button', class: 'menu-i' + (p.open ? ' on' : ''), disabled: !!p.here,
      on: { click: () => (p.open ? (box.close(), toast(`${p.name} ya está abierto: elígelo en Sesiones.`)) : go({ op: 'project.open', id: p.id }, p.name)) },
    },
    icon('box'),
    h('span', { class: 'menu-t' }, h('b', { text: p.name }), h('span', { text: sub })),
    p.here ? h('span', { class: 'tag ok', text: 'aquí' }) : p.open ? h('span', { class: 'tag ok', text: 'abierto' }) : icon('chevron')));
  }
}
