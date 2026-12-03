// Logotipo de orq: la nova de Nova IA + "orq" en Space Grotesk 500, en trazos.
// Mismo método y constantes que el logotipo de la web de Nova IA (la nova junto al nombre).
// Uso: node marca/herramientas/generar-orq.mjs <carpeta de salida>
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import opentype from 'opentype.js'
import { Resvg } from '@resvg/resvg-js'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const OUT = path.resolve(process.argv[2] ?? path.join(ROOT, 'brand-orq'))
fs.mkdirSync(path.join(OUT, 'png'), { recursive: true })
const font = opentype.parse(fs.readFileSync(path.join(ROOT, 'node_modules/@fontsource/space-grotesk/files/space-grotesk-latin-500-normal.woff')).buffer)
const C = { ink: '#080B10', inkPrint: '#0B1220', text: '#F4FBFF', accent: '#22D3EE', accentPrint: '#0E7490' }
const star = (r, w) =>
  `M50 ${50 - r}Q${50 + w} ${50 - w} ${50 + r} 50Q${50 + w} ${50 + w} 50 ${50 + r}` +
  `Q${50 - w} ${50 + w} ${50 - r} 50Q${50 - w} ${50 - w} 50 ${50 - r}Z`
const markLight = (id) => `
  <defs>
    <linearGradient id="${id}f" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#FFFFFF"/><stop offset=".55" stop-color="#C9F6FD"/><stop offset="1" stop-color="${C.accent}"/>
    </linearGradient>
    <radialGradient id="${id}c">
      <stop offset="0" stop-color="#FFFFFF"/><stop offset=".45" stop-color="#FFFFFF"/><stop offset="1" stop-color="#FFFFFF" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <path d="${star(30, 3)}" transform="rotate(45 50 50)" fill="${C.accent}" fill-opacity=".7"/>
  <path d="${star(48, 3.6)}" fill="url(#${id}f)"/>
  <circle cx="50" cy="50" r="8" fill="url(#${id}c)"/>`
const markDark = () => `
  <path d="${star(30, 3)}" transform="rotate(45 50 50)" fill="${C.accentPrint}"/>
  <path d="${star(48, 3.6)}" fill="${C.inkPrint}"/>
  <circle cx="50" cy="50" r="5.5" fill="#FFFFFF"/>`
const svg = (w, h, title, body, attrs = '') =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" ${attrs}role="img" aria-label="${title}">\n  <title>${title}</title>${body}\n</svg>\n`

// "orq" en minúscula: la altura x se centra en la nova (en el de Nova IA se centran las
// mayúsculas). Tamaño: altura x = 0,477 del alto de la nova, la misma proporción que tienen
// las mayúsculas en el logotipo de la marca; separación 0,14 y tracking 0,02 em, iguales.
const upm = font.unitsPerEm
const xH = font.tables.os2.sxHeight / upm
const capH = font.tables.os2.sCapHeight / upm
const SIZE = (47.7 * capH) / xH
function word(text, x0, color) {
  const track = SIZE * 0.02
  const baseline = 50 + (xH * SIZE) / 2
  let x = x0, d = ''
  for (const ch of text) {
    const g = font.charToGlyph(ch)
    d += g.getPath(x, baseline, SIZE).toPathData(2)
    x += (g.advanceWidth / upm) * SIZE + track
  }
  return { width: x - track, body: `\n  <path d="${d}" fill="${color}"/>` }
}
function logo(variant) {
  const wm = word('orq', 100 + 14, variant === 'light' ? C.text : C.inkPrint)
  const w = Math.ceil(wm.width + 2)
  // la "q" baja de la caja de 100: se amplía el alto para que no se corte
  const desc = Math.abs(font.tables.os2.sTypoDescender / upm) * SIZE
  const h = Math.ceil(Math.max(100, 50 + (xH * SIZE) / 2 + desc + 2))
  const mark = variant === 'light' ? markLight('ol') : markDark()
  return svg(w, h, 'orq', mark + wm.body, `width="${Math.round((w * 64) / 100)}" height="${Math.round((h * 64) / 100)}" `)
}
const files = { 'orq-logo-light.svg': logo('light'), 'orq-logo-dark.svg': logo('dark') }
for (const [n, s] of Object.entries(files)) {
  fs.writeFileSync(path.join(OUT, n), s)
  fs.writeFileSync(path.join(OUT, 'png', n.replace('.svg', '-1200.png')), new Resvg(s, { fitTo: { mode: 'width', value: 1200 } }).render().asPng())
}
console.log('SIZE', SIZE.toFixed(2), 'xH', xH, 'capH', capH, Object.keys(files))
