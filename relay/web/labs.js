// Laboratories: the same letters and colours as the terminal (src/orq/core/labs.py), and the names
// of the states orq shows. The colour is never the only signal: every badge carries its logo or its
// letter.

export const LABS = {
  anthropic: ['A', 'Anthropic', '#e0825c'],
  google: ['G', 'Google', '#5b9dff'],
  openai: ['O', 'OpenAI', '#19c39a'],
  alibaba: ['Q', 'Alibaba (Qwen)', '#b48cf2'],
  meta: ['M', 'Meta', '#f2c14e'],
  mistral: ['S', 'Mistral', '#ff8fa3'],
  deepseek: ['D', 'DeepSeek', '#7c8cff'],
  microsoft: ['P', 'Microsoft (Phi)', '#6fc3df'],
  xai: ['X', 'xAI', '#c0c0c0'],
  zhipu: ['Z', 'Zhipu (GLM)', '#8fd694'],
  moonshot: ['K', 'Moonshot (Kimi)', '#d6a8ff'],
  ibm: ['I', 'IBM', '#7aa7ff'],
  nvidia: ['N', 'NVIDIA', '#9bd65b'],
  cohere: ['C', 'Cohere', '#ffb38a'],
  stability: ['T', 'Stability AI', '#a78bfa'],
  unknown: ['?', 'Desconocido', '#8b98a5'],
};

const known = (lab) => LABS[String(lab || '').toLowerCase()] || null;

export function labColor(lab) {
  return (known(lab) || LABS.unknown)[2];
}

export function labLetter(lab) {
  const entry = known(lab);
  if (entry) return entry[0];
  const name = String(lab || '').trim();
  return name ? name[0].toUpperCase() : '?';
}

export function labName(lab, given) {
  if (given) return String(given);
  const entry = known(lab);
  if (entry) return entry[1];
  const name = String(lab || '').trim();
  return name ? name[0].toUpperCase() + name.slice(1) : LABS.unknown[1];
}

// -- logos ---------------------------------------------------------------

// The official logos, as files in icons/marcas/ (where they come from: icons/marcas/FUENTE.md). A
// name ending in `*` is a single-colour mark, kept as two files (-blanco for the dark theme, -negro
// for the light one); the rest carry their own colours. A lab without a logo shows its letter.
const LAB_LOGO = {
  anthropic: 'anthropic*',
  google: 'google-color',
  openai: 'openai*',
  alibaba: 'qwen-color',
  meta: 'meta-color',
  mistral: 'mistral-color',
  deepseek: 'deepseek-color',
  microsoft: 'microsoft-color',
  xai: 'xai*',
  zhipu: 'zhipu-color',
  moonshot: 'moonshot*',
  ibm: 'ibm*',
  nvidia: 'nvidia-color',
  cohere: 'cohere-color',
  stability: 'stability-color',
};

/** The engines orq drives (src/orq/adapters): the name a person reads, and its logo. */
export const ENGINES = {
  claude: ['Claude Code', 'claudecode-color'],
  agy: ['Antigravity', 'antigravity-color'],
  codex: ['Codex', 'codex-color'],
  ollama: ['Ollama', 'ollama*'],
};

const MARKS = 'icons/marcas/';

function logoFiles(entry) {
  if (!entry) return null;
  if (!entry.endsWith('*')) return { src: MARKS + entry + '.svg' };
  const base = MARKS + entry.slice(0, -1);
  return { dark: base + '-blanco.svg', light: base + '-negro.svg' };
}

/** `{src}` for a logo in its own colours, `{dark, light}` for a single-colour one, null without a logo. */
export function labLogo(lab) {
  return logoFiles(LAB_LOGO[String(lab || '').toLowerCase()]);
}

export function engineLogo(engine) {
  const entry = ENGINES[String(engine || '').toLowerCase()];
  return entry ? logoFiles(entry[1]) : null;
}

/** `Claude Code` for `claude`; an engine this app does not know keeps the name it came with. */
export function engineName(engine) {
  const entry = ENGINES[String(engine || '').toLowerCase()];
  return entry ? entry[0] : String(engine || '');
}

/** The engine a usage pool is spent through, guessed from its name like `labOfPool`; null if unknown. */
export function engineOfPool(name) {
  const n = String(name || '').toLowerCase();
  if (/agy|antigravity|gemini|argon/.test(n)) return 'agy';
  if (/anthropic|claude/.test(n)) return 'claude';
  if (/openai|codex|gpt|chatgpt/.test(n)) return 'codex';
  if (/local|ollama/.test(n)) return 'ollama';
  return null;
}

/** Which lab a usage pool belongs to, guessed from its name (the snapshot only carries the name). */
export function labOfPool(name) {
  const n = String(name || '').toLowerCase();
  if (/anthropic|claude/.test(n) && !/agy/.test(n)) return 'anthropic';
  if (/gemini|google|argon|agy|antigravity/.test(n)) return 'google';
  if (/openai|codex|gpt|chatgpt/.test(n)) return 'openai';
  if (/qwen|alibaba/.test(n)) return 'alibaba';
  return null;
}

// -- models --------------------------------------------------------------

/** Short name of a model and its effort, as the terminal writes them: `opus high`, `neon high`, `flash`. */
export function modelTag(model, effort) {
  let name = String(model || '');
  const tail = /-(low|medium|high|xhigh|max)$/.exec(name);
  if (tail) {
    effort = effort || tail[1];
    name = name.slice(0, tail.index);
  }
  for (const prefix of ['gemini-pro-', 'gemini-', 'claude-']) {
    if (name.startsWith(prefix)) {
      name = name.slice(prefix.length);
      break;
    }
  }
  name = name.replace(/^\d+(\.\d+)?-/, '');
  name = name.replace(/(-\d+)+$/, '') || String(model || '');
  return { name: name || '?', effort: effort || null };
}

export const EFFORT_LEVEL = { low: 1, medium: 2, high: 3, xhigh: 4, max: 5 };

/** The engine of a label such as `agy:gemini-3.8-flash@high`. */
export function engineOf(label) {
  const text = String(label || '');
  const at = text.indexOf(':');
  return at > 0 ? text.slice(0, at) : '';
}

// -- states --------------------------------------------------------------

/** Agent states as orq shows them (fleet.py) -> a class that carries the colour and the motion. */
export const AGENT_STATE = {
  'ARRANCANDO': 'start',
  'PENSANDO': 'think',
  'HERRAMIENTA': 'tool',
  'ESPERA PROCESO': 'proc',
  'DA VUELTAS': 'loop',        // the same call again and again (fleet.py LOOPING): a warning of its own
  'SUBAGENTE': 'sub',
  'REINTENTO': 'retry',
  'CORTADO POR CUOTA': 'quota',
  'SILENCIO': 'silent',
  'LISTO': 'idle',
  'ESPERA': 'idle',
  'ENTREGO': 'done',
  'FALLO': 'fail',
  'DETENIDO': 'stopped',
};

export function agentStateClass(state) {
  return AGENT_STATE[String(state || '').toUpperCase()] || 'other';
}

const LIVE = new Set(['PREPARING', 'AUTHORING', 'GATE', 'REVIEW', 'REWORK', 'MERGING']);

/** fail, wait (the person or a quota), done, live or idle: the colour of a ticket's frame. */
export function ticketClass(ticket) {
  const state = ticket && ticket.state;
  if (state === 'FAILED' || state === 'INTERRUPTED') return 'fail';
  if (state === 'AWAITING_HUMAN' || state === 'ESCALATED' || state === 'PAUSED_QUOTA') return 'wait';
  if (state === 'DONE') return 'done';
  if (LIVE.has(state) || (ticket && ticket.active)) return 'live';
  return 'idle';
}

/**
 * What a ticket's state means to the person, as one of the palette's fixed meanings: `ok` (approved,
 * ready, done), `warn` (changes asked for, or held back), `bad` (failed or stuck), `live` (someone is
 * at work) or `idle`.
 */
export function ticketTone(ticket) {
  const state = ticket && ticket.state;
  if (state === 'FAILED' || state === 'INTERRUPTED' || state === 'ESCALATED') return 'bad';
  if (state === 'AWAITING_HUMAN' || state === 'DONE') return 'ok';
  if (state === 'PAUSED_QUOTA') return 'quota';
  if (state === 'REWORK') return 'warn';
  if (LIVE.has(state) || (ticket && ticket.active)) return 'live';
  return 'idle';
}

export const KIND_LABEL = {
  implement: 'implementación',
  spike: 'spike',
  research: 'investigación',
  audit_only: 'auditoría ciega',
  spec_review: 'revisión de especificación',
  validate_only: 'validación',
  asset: 'recurso generado',
};

export const VERDICT = {
  APPROVE: ['APRUEBA', 'ok'],
  REQUEST_CHANGES: ['PIDE CAMBIOS', 'warn'],
  ESCALATE: ['ESCALA', 'bad'],
};

// -- which lab trained a model (labs.py, for the places where the PC only sends a label) --------------

const PREFIXES = [
  [['gemini', 'gemma', 'codegemma'], 'google'],
  [['gpt', 'o1', 'o3', 'o4', 'codex'], 'openai'],
  [['qwen', 'qwq', 'z-image', 'z_image', 'wan'], 'alibaba'],
  [['sdxl', 'sd_xl', 'sd3', 'stable-diffusion', 'stable_diffusion'], 'stability'],
  [['trellis', 'phi'], 'microsoft'],
  [['llama', 'codellama'], 'meta'],
  [['mistral', 'mixtral', 'codestral', 'devstral', 'magistral', 'ministral'], 'mistral'],
  [['deepseek'], 'deepseek'],
  [['grok'], 'xai'],
  [['glm'], 'zhipu'],
  [['kimi'], 'moonshot'],
  [['granite'], 'ibm'],
  [['nemotron'], 'nvidia'],
  [['command-r', 'command-a', 'aya'], 'cohere'],
];

/** Lab of a model id or of a label such as `agy:gemini-3.8-flash@high`. Unknown ids are `unknown`. */
export function labOf(modelOrLabel) {
  let m = String(modelOrLabel || '').trim().toLowerCase();
  if (/^[a-z]+:/.test(m) && !m.startsWith('hf.co')) m = m.slice(m.indexOf(':') + 1);
  m = m.split('@')[0];
  m = m.slice(m.lastIndexOf('/') + 1);
  if (!m) return 'unknown';
  if (['fable', 'opus', 'sonnet', 'haiku', 'mythos'].includes(m) || m.startsWith('claude')) return 'anthropic';
  for (const [prefixes, lab] of PREFIXES) if (prefixes.some((p) => m.startsWith(p))) return lab;
  return 'unknown';
}

// -- permissions ---------------------------------------------------------

/**
 * A permission's question, taken apart (permissions.py writes it): who asks, through which engine and
 * model, for which tool and with what, what for, and the rule «always» would add. Null when it is
 * not written that way: the card then shows the question as it came.
 */
export function parsePermission(question) {
  const lines = String(question || '').split('\n');
  const head = /^(.+?) \(([^()\s]+)\) pide usar ([^:\s]+): ([\s\S]*)$/.exec(lines[0] || '');
  if (!head) return null;
  const out = { who: head[1], label: head[2], tool: head[3], what: head[4], why: '', rule: '' };
  for (const line of lines.slice(1)) {
    const rule = /añade la regla (.+?)\.?$/.exec(line);
    if (line.startsWith('Para qué: ')) out.why = line.slice(10);
    else if (rule && line.startsWith('«')) out.rule = rule[1];
    else if (out.why) out.why += '\n' + line;
    else out.what += '\n' + line;
  }
  return out;
}
