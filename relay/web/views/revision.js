// Revisión: what each reviewer said of a ticket, round by round, made to be read on a phone.
//
//   on top ......... one chip per round (its verdict in its colour, its findings by severity) and «Comparar»
//   a round ........ the verdict and who gave it, the summary (folded when long), the acceptance criteria
//                    (met, failed, not checked; each opens its evidence), the findings (one line each, by
//                    severity; each opens the problem, the quote, the proposed fix and whether the citation
//                    held), what could not be checked, and the reports of the reviewer and of the author
//   comparar ....... two rounds side by side: how the counts moved, which findings were resolved, which
//                    remain and which are new, and which criteria changed
//
// The PC sends `reviews` with the whole ticket (src/orq/rc/bridge.py review_rounds); an older one only sends
// `verdicts`, and this view makes do with them.

import { h, icon, clear, shorten } from '../dom.js';
import { labBadge, modelEl } from '../ui.js';
import { SAME_LAB_TEXT, verdictLabel } from '../audit.js';

const SEV = [['blocker', 'bloqueante', 'bloqueantes', 'bad'], ['major', 'importante', 'importantes', 'warn'], ['minor', 'menor', 'menores', 'dim']];
const SEV_RANK = { blocker: 0, major: 1, minor: 2 };
const CRITERION = { PASS: ['check', 'ok', 'cumple'], FAIL: ['close', 'bad', 'no cumple'], NOT_CHECKED: ['wait', 'dim', 'sin comprobar'] };

const sevOf = (f) => SEV.find(([key]) => key === String(f.severity || '').toLowerCase()) || ['', String(f.severity || '—'), String(f.severity || '—'), 'dim'];
const firstSentence = (text) => {
  const t = String(text || '').trim();
  const cut = t.search(/[.:;](\s|$)/);
  return shorten(cut > 30 ? t.slice(0, cut + 1) : t, 180);
};
const words = (text) => new Set(String(text || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').match(/[a-z0-9_]{4,}/g) || []);

function similar(a, b) {
  if ((a.file || '') !== (b.file || '')) return 0;
  const x = words(a.problem);
  const y = words(b.problem);
  if (!x.size || !y.size) return 0;
  let both = 0;
  for (const w of x) if (y.has(w)) both += 1;
  return both / (x.size + y.size - both);
}

/** Pairs the findings of two rounds: what was resolved, what remains (with its earlier form), what is new. */
function diffFindings(before, after) {
  const used = new Set();
  const stay = [];
  const fresh = [];
  for (const f of after) {
    let best = -1;
    let score = 0.28;
    before.forEach((g, i) => {
      if (used.has(i)) return;
      const s = similar(g, f);
      if (s > score) {
        score = s;
        best = i;
      }
    });
    if (best >= 0) {
      used.add(best);
      stay.push({ now: f, was: before[best] });
    } else fresh.push(f);
  }
  return { gone: before.filter((_, i) => !used.has(i)), stay, fresh };
}

/** The reviews as the view wants them, from `reviews` or, failing that, from `verdicts`. */
function roundsOf(full) {
  if (Array.isArray(full.reviews) && full.reviews.length) return full.reviews;
  const verdicts = Array.isArray(full.verdicts) ? full.verdicts.filter((v) => v && typeof v === 'object') : [];
  return verdicts.map((v) => ({
    round: v.round, reviewer: v.reviewer, mode: v.mode, verdict: v.verdict, summary: v.summary || '', report: v.report || '',
    author_report: '', criteria: [], not_checked: [], independence: v.independence || '',
    findings: Array.isArray(v.findings) ? v.findings : [], count: Array.isArray(v.findings) ? null : Number(v.findings) || 0,
  }));
}

const counts = (r) => {
  const out = { blocker: 0, major: 0, minor: 0, total: r.findings.length || r.count || 0 };
  for (const f of r.findings) if (out[String(f.severity || '').toLowerCase()] != null) out[String(f.severity).toLowerCase()] += 1;
  return out;
};

/**
 * The panel. `ctx` gives `reviewerOf(v)` (who reviewed, with lab and model) and `fileHref(name)` (the
 * viewer of a delivery, or '' when the PC did not list it).
 */
export function reviewPanel(full, { reviewerOf, fileHref, onResolve = null, notIndependent = false }) {
  // an APPROVE of the author's own lab is not shown as one (audit.js): its chip and its head say so
  const marked = { same_lab_audit: notIndependent === true };
  const verdictOf = (r) => verdictLabel(r.verdict, marked);
  const rounds = roundsOf(full).slice().sort((a, b) => (a.round ?? 0) - (b.round ?? 0));
  const box = h('div', { class: 'rv' });
  if (!rounds.length) return box;
  let pick = rounds.length - 1;            // the latest round first
  let comparing = false;
  let sevFilter = '';

  const chips = h('div', { class: 'rv-chips', role: 'tablist', 'aria-label': 'Rondas de revisión' });
  const body = h('div', { class: 'rv-body' });
  box.append(chips, body);

  function chip(r, i) {
    const [label, cls] = verdictOf(r);
    const n = counts(r);
    const on = !comparing && i === pick;
    return h('button', {
      type: 'button', role: 'tab', class: 'rv-chip v-' + cls + (on ? ' on' : ''), 'aria-selected': on ? 'true' : 'false',
      title: label, on: { click: () => { pick = i; comparing = false; sevFilter = ''; render(); } },
    },
    h('b', { text: 'R' + (r.round ?? i) }),
    h('span', { class: 'rv-chip-v', text: label.toLowerCase() }),
    h('span', { class: 'rv-dots' }, SEV.map(([key, , , tone]) => (n[key] ? h('i', { class: 'tone-' + tone, text: String(n[key]) }) : null)),
      !n.blocker && !n.major && !n.minor && n.total ? h('i', { class: 'tone-dim', text: String(n.total) }) : null));
  }

  function render() {
    clear(chips);
    rounds.forEach((r, i) => chips.append(chip(r, i)));
    if (rounds.length > 1) {
      chips.append(h('button', { type: 'button', role: 'tab', class: 'rv-chip cmp' + (comparing ? ' on' : ''), 'aria-selected': comparing ? 'true' : 'false',
        on: { click: () => { comparing = true; render(); } } }, icon('swap'), h('span', { text: 'Comparar' })));
    }
    clear(body);
    body.append(comparing ? compareView() : roundView(rounds[pick]));
  }

  // -- one round -----------------------------------------------------------

  function roundView(r) {
    const [label, cls] = verdictOf(r);
    const req = reviewerOf(r);
    const n = counts(r);
    const out = h('div', { class: 'rv-round' });
    out.append(h('div', { class: 'rv-head v-' + cls },
      h('strong', { class: 'v-chip', text: label.toLowerCase() }),
      h('span', { class: 'req' }, labBadge(req.lab, req.lab_name), modelEl(req.model, req.effort, req.lab)),
      h('span', { class: 'rv-r', text: 'ronda ' + (r.round ?? '?') })));
    if (notIndependent === true && r.verdict === 'APPROVE') {
      out.append(h('p', { class: 'v-samelab', role: 'note' }, icon('warn'), h('span', { text: SAME_LAB_TEXT + '.' })));
    }
    if (r.summary) out.append(foldText(r.summary, 'rv-sum'));

    // the criteria, with how many hold
    if (r.criteria.length) {
      const ok = r.criteria.filter((c) => c.status === 'PASS').length;
      out.append(section('Criterios', `${ok} de ${r.criteria.length} cumplen`, h('div', { class: 'rv-list' }, r.criteria.map(criterionRow))));
    }

    // the findings, by severity, each one line until opened
    const found = r.findings.slice().sort((a, b) => (SEV_RANK[a.severity] ?? 3) - (SEV_RANK[b.severity] ?? 3));
    if (found.length) {
      const filters = h('div', { class: 'rv-filters' },
        SEV.filter(([key]) => n[key]).map(([key, one, many, tone]) => h('button', {
          type: 'button', class: 'rv-f tone-' + tone + (sevFilter === key ? ' on' : ''), 'aria-pressed': sevFilter === key ? 'true' : 'false',
          on: { click: () => { sevFilter = sevFilter === key ? '' : key; render(); } },
        }, h('b', { text: String(n[key]) }), h('span', { text: n[key] === 1 ? one : many }))));
      const kinds = SEV.filter(([key]) => n[key]).length;
      const shown = sevFilter ? found.filter((f) => String(f.severity).toLowerCase() === sevFilter) : found;
      const verified = found.filter((f) => f.citation === 'ok').length;
      out.append(section('Hallazgos', `${found.length}${found.some((f) => f.citation) ? ` · ${verified} con cita verificada` : ''}`,
        kinds > 1 ? filters : null, h('div', { class: 'rv-list' }, shown.map((f) => findingRow(f, null, r === rounds[rounds.length - 1])))));
    } else if (r.count) {
      out.append(section('Hallazgos', String(r.count), h('p', { class: 'quiet', text: 'El detalle está en el informe del revisor.' })));
    } else if (r.mode !== 'asset') {
      out.append(h('p', { class: 'rv-none' }, icon('check'), h('span', { text: 'Sin hallazgos.' })));
    }

    if (r.not_checked.length) {
      out.append(section('No pudo comprobar', String(r.not_checked.length),
        h('ul', { class: 'rv-nc' }, r.not_checked.map((t) => h('li', { text: t })))));
    }
    const links = [
      r.report && fileHref(r.report) ? h('a', { class: 'rv-link', href: fileHref(r.report) }, icon('text'), h('span', { text: 'Informe del revisor' }), icon('chevron')) : null,
      r.author_report && fileHref(r.author_report) ? h('a', { class: 'rv-link', href: fileHref(r.author_report) }, icon('text'), h('span', { text: 'Informe del autor de esta ronda' }), icon('chevron')) : null,
    ].filter(Boolean);
    if (links.length) out.append(h('div', { class: 'rv-links' }, links));
    if (r.independence) {
      const sure = /^(comprobada|deducida)/.test(String(r.independence));
      out.append(h('p', { class: 'v-ind' + (sure ? '' : ' warnish') }, h('b', { text: 'Independencia: ' }), String(r.independence)));
    }
    return out;
  }

  function criterionRow(c) {
    const [mark, tone, said] = CRITERION[c.status] || ['info', 'dim', String(c.status || '').toLowerCase()];
    return h('details', { class: 'rv-item rv-c tone-' + tone },
      h('summary', null, h('span', { class: 'rv-mark' }, icon(mark)), h('span', { class: 'rv-t', text: c.criterion }), h('span', { class: 'sr-only', text: said })),
      c.evidence ? h('p', { class: 'rv-ev' }, h('b', { text: said[0].toUpperCase() + said.slice(1) + '. ' }), c.evidence) : null);
  }

  function findingRow(f, extra, latest = false) {
    const [, one, , tone] = sevOf(f);
    const where = `${f.file || '?'}${f.line != null && f.line !== '' ? ':' + f.line : ''}`;
    const done = f.resolved && typeof f.resolved === 'object' ? f.resolved : null;
    // only the last round's open findings can be set aside: they are the ones that still hold the integration
    const settle = latest && onResolve && f.n != null && !done
      ? h('button', { type: 'button', class: 'btn small rv-settle', on: { click: (e) => { e.preventDefault(); onResolve(f); } } },
        icon('check'), h('span', { text: 'Dar por resuelto' }))
      : null;
    return h('details', { class: 'rv-item rv-fd tone-' + tone + (done ? ' settled' : '') },
      h('summary', null,
        f.n != null ? h('span', { class: 'rv-n', text: String(f.n) }) : null,
        h('span', { class: 'tag ' + tone, text: one }),
        h('span', { class: 'rv-t' }, h('span', { class: 'rv-p', text: firstSentence(f.problem) }), h('code', { class: 'rv-at', text: where })),
        done ? h('span', { class: 'tag ok', text: 'resuelto' }) : null,
        extra || null),
      done ? h('p', { class: 'rv-settled' }, icon('check'), h('span', null, h('b', { text: `Resuelto por ${done.by === 'maestro' ? 'el Maestro' : done.by === 'humano' ? 'ti' : done.by}: ` }), String(done.why || ''))) : null,
      h('div', { class: 'rv-open' },
        f.problem ? h('p', { class: 'rv-pp', text: f.problem }) : null,
        f.quote ? h('pre', { class: 'finding-q', text: f.quote }) : null,
        f.fix ? h('div', { class: 'rv-fix' }, h('b', { text: 'Propuesta' }), h('p', { text: f.fix })) : null,
        f.citation ? h('p', { class: 'rv-cit ' + (f.citation === 'ok' ? 'good' : 'warnish') },
          f.citation === 'ok' ? 'Cita verificada contra el código.' : 'Cita sin verificar: ' + f.citation) : null,
        // orq found the quote somewhere else in the file: the line above is the real one (core/review.py)
        f.line_given != null ? h('p', { class: 'rv-cit warnish', text: `Línea recolocada: el revisor dio la ${f.line_given}.` }) : null,
        settle));
  }

  // -- comparing two rounds --------------------------------------------------

  let pair = [Math.max(0, rounds.length - 2), rounds.length - 1];

  function compareView() {
    const out = h('div', { class: 'rv-cmp' });
    // how the counts moved, round after round
    const max = Math.max(1, ...rounds.map((r) => counts(r).total));
    out.append(section('Evolución', `${rounds.length} rondas`, h('div', { class: 'rv-trend' }, rounds.map((r, i) => {
      const n = counts(r);
      const bar = h('span', { class: 'rv-bar' });
      for (const [key, , , tone] of SEV) if (n[key]) bar.append(h('i', { class: 'tone-' + tone, vars: { '--n': n[key] } }));
      const rest = n.total - n.blocker - n.major - n.minor;
      if (rest > 0) bar.append(h('i', { class: 'tone-dim', vars: { '--n': rest } }));
      bar.style.width = (n.total / max) * 100 + '%';
      const [label, cls] = verdictOf(r);
      return h('div', { class: 'rv-tr' }, h('b', { text: 'R' + (r.round ?? i) }), h('span', { class: 'rv-bar-w' }, bar),
        h('span', { class: 'rv-n', text: String(n.total) }), h('span', { class: 'rv-tv v-' + cls, text: label.toLowerCase() }));
    }))));

    // which two
    const choose = (side, i) => {
      if (side) pair = [pair[0] < i ? pair[0] : i - 1, i];
      else pair = [i, pair[1] > i ? pair[1] : i + 1];
      render();
    };
    if (rounds.length > 2) {
      out.append(h('div', { class: 'rv-pair' },
        h('span', { text: 'De' }), h('span', { class: 'seg' }, rounds.slice(0, -1).map((r, i) => h('button', { type: 'button', class: 'seg-b' + (pair[0] === i ? ' on' : ''), text: 'R' + (r.round ?? i), on: { click: () => choose(0, i) } }))),
        h('span', { text: 'a' }), h('span', { class: 'seg' }, rounds.map((r, i) => (i > 0 ? h('button', { type: 'button', class: 'seg-b' + (pair[1] === i ? ' on' : ''), text: 'R' + (r.round ?? i), on: { click: () => choose(1, i) } }) : null)))));
    }
    const a = rounds[pair[0]];
    const b = rounds[pair[1]];
    const ra = 'R' + (a.round ?? pair[0]);
    const rb = 'R' + (b.round ?? pair[1]);
    if (!a.findings.length && !b.findings.length && (a.count || b.count)) {
      out.append(h('p', { class: 'quiet', text: 'Este ordenador no manda el detalle de los hallazgos: actualiza orq para comparar rondas.' }));
      return out;
    }
    const { gone, stay, fresh } = diffFindings(a.findings, b.findings);
    out.append(h('div', { class: 'rv-sumline' },
      h('span', { class: 'good' }, h('b', { text: String(gone.length) }), ' resueltos'),
      h('span', { class: 'warnish' }, h('b', { text: String(stay.length) }), ' siguen'),
      h('span', { class: 'bad' }, h('b', { text: String(fresh.length) }), ' nuevos')));
    if (fresh.length) out.append(section(`Nuevos en ${rb}`, String(fresh.length), h('div', { class: 'rv-list' }, fresh.map((f) => findingRow(f)))));
    if (stay.length) {
      out.append(section(`Siguen de ${ra} a ${rb}`, String(stay.length), h('div', { class: 'rv-list' }, stay.map(({ now, was }) => {
        const moved = was.severity !== now.severity ? h('span', { class: 'rv-moved', text: `${sevOf(was)[1]} → ${sevOf(now)[1]}` }) : null;
        return findingRow(now, moved);
      }))));
    }
    if (gone.length) out.append(section(`Resueltos en ${rb}`, String(gone.length), h('div', { class: 'rv-list done' }, gone.map((f) => findingRow(f)))));
    // the criteria whose status changed
    const changed = [];
    for (const c of b.criteria) {
      const before = a.criteria.find((d) => d.criterion === c.criterion) || a.criteria.find((d) => similar({ problem: d.criterion }, { problem: c.criterion }) > 0.5);
      if (before && before.status !== c.status) changed.push([before, c]);
    }
    if (changed.length) {
      out.append(section('Criterios que cambiaron', String(changed.length), h('div', { class: 'rv-list' }, changed.map(([was, now]) => h('div', { class: 'rv-item rv-cc' },
        h('span', { class: 'rv-t', text: now.criterion }),
        h('span', { class: 'rv-moved' }, (CRITERION[was.status] || [, , was.status])[2], ' → ', h('b', { text: (CRITERION[now.status] || [, , now.status])[2] })))))));
    }
    return out;
  }

  render();
  return box;
}

function section(title, aside, ...kids) {
  return h('section', { class: 'rv-sec' }, h('div', { class: 'rv-sec-h' }, h('h3', { text: title }), aside ? h('span', { text: aside }) : null), kids);
}

/** A long text folded to a few lines, with a button that opens it. */
function foldText(text, cls) {
  const p = h('p', { class: cls + ' folded', text });
  if (String(text).length < 320) {
    p.classList.remove('folded');
    return p;
  }
  const more = h('button', { type: 'button', class: 'rv-more', text: 'Leer todo', on: { click: () => {
    const open = p.classList.toggle('folded');
    more.textContent = open ? 'Leer todo' : 'Plegar';
  } } });
  return h('div', null, p, more);
}
