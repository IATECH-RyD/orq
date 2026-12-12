// A CSV (or TSV) file as the table the viewer shows (views/entregas.js): its rows read as the file has them, and
// how much of it is drawn. Plain functions, no DOM (relay/test/web-auditoria.test.ts).

export const ROWS_MAX = 2000;
/** At most this many columns are drawn, and this many cells in all: a wide file is cut, and says so. */
export const COLS_MAX = 60;
export const CELLS_MAX = 20000;

/**
 * The rows of `text`, split by `sep`, with quoted cells as CSV writes them: at most COLS_MAX cells kept per row
 * (`rows.widest` counts them all) and nothing read past ROWS_MAX rows.
 */
export function parseCsv(text, sep) {
  const rows = [];
  let row = [];
  let cell = '';
  let quoted = false;
  let count = 0;
  rows.widest = 0;
  const push = () => {
    count += 1;
    if (row.length < COLS_MAX) row.push(cell);
  };
  const end = () => {
    push();
    if (count > rows.widest && (count > 1 || cell)) rows.widest = count;
    rows.push(row);
    row = [];
    cell = '';
    count = 0;
  };
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') {
        cell += '"';
        i += 1;
      } else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"' && !cell) quoted = true;
    else if (ch === sep) {
      push();
      cell = '';
    } else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && text[i + 1] === '\n') i += 1;
      end();
      if (rows.length > ROWS_MAX + 1) return rows;
    } else cell += ch;
  }
  if (cell || count) end();
  return rows;
}

/** The separator of a file: a tab for .tsv, else the one the first line has most of. */
export function separatorOf(name, text) {
  const end = text.indexOf('\n');
  const first = text.slice(0, end === -1 ? text.length : end);
  return /\.tsv$/i.test(name) ? '\t' : [';', '\t', ','].sort((a, b) => first.split(b).length - first.split(a).length)[0];
}

/**
 * What the table shows of a file: `{head, rows, width, numeric, totalRows, totalCols, more}` — at most COLS_MAX
 * columns and CELLS_MAX cells (`more`: there are rows past what was read) — or null when it has no rows.
 */
export function shapeCsv(name, text) {
  const read = parseCsv(text, separatorOf(name, text));
  const rows = read.filter((r) => r.length > 1 || r[0]);
  if (rows.length < 1) return null;
  const [head, ...body] = rows;
  const width = Math.min(COLS_MAX, Math.max(...rows.map((r) => r.length)));
  const fit = Math.min(ROWS_MAX, Math.max(1, Math.floor(CELLS_MAX / width)));
  const numeric = Array.from({ length: width }, (_, k) => body.length > 0 && body.slice(0, 200).every((r) => !r[k] || /^-?[\d.,]+\s*%?$/.test(r[k].trim())));
  return { head, rows: body.slice(0, fit), width, numeric, totalRows: body.length, totalCols: Math.max(width, read.widest), more: body.length > ROWS_MAX };
}

/** The line over the table: how many rows and columns, and how much of it is shown when it is cut. */
export function csvSummary(shape) {
  const { rows, totalRows, totalCols, more, width } = shape;
  const fewerRows = more || rows.length < totalRows;
  const fewerCols = width < totalCols;
  const shown = fewerRows && fewerCols ? `${rows.length} filas y ${width} columnas` : fewerRows ? `${rows.length} filas` : `${width} columnas`;
  return `${totalRows}${more ? '+' : ''} filas · ${totalCols} columnas` + (fewerRows || fewerCols ? ` · se muestran las primeras ${shown}` : '');
}
