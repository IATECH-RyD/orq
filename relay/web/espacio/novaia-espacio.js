// El espacio de la web de Nova IA, portado a Canvas 2D y sin librerías, para la vista espacial de orq.
//
// Origen: el código de la escena 3D de la web de Nova IA (copiado en ./fuente/). Las fórmulas son las de los
// shaders (glowSprite, novaFragment, ringFragment) y la geometría la de buildStarfield, con la
// misma semilla: el cielo sale idéntico al de la web. Lo que en WebGL hace el bloom aquí lo hace
// el halo de los sprites; ver PARAMETROS.md.
//
// Uso mínimo (ver demo.html):
//   import { campoEstrellas, spriteEstrella, spriteNova, proyectar } from './novaia-espacio.js'

export const COLORES = {
  ink: '#080b10',
  accent: '#22d3ee', // la luz de la nova
  ice: '#c9f6fd',
  white: '#f4fbff', // estrellas
  haze: '#8b98ab', // el gris azulado que tiñe algunas estrellas
  doubt: '#fb7185', // rosa: la tercera onda de choque (y las dudas, en la historia)
  halo: '#0e7490', // el resplandor amplio que queda alrededor de la nova formada
}

// ── Color: los shaders trabajan en lineal y el compositor pasa a sRGB al final ──
const toLin = (c) => (c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4))
const toSrgb = (c) => (c <= 0.0031308 ? c * 12.92 : 1.055 * Math.pow(c, 1 / 2.4) - 0.055)
export function hexLin(hex) {
  const n = parseInt(hex.slice(1), 16)
  return [toLin(((n >> 16) & 255) / 255), toLin(((n >> 8) & 255) / 255), toLin((n & 255) / 255)]
}
const lerp3 = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
const smoothstep = (e0, e1, x) => {
  const t = Math.min(1, Math.max(0, (x - e0) / (e1 - e0)))
  return t * t * (3 - 2 * t)
}

/** PRNG determinista (mulberry32), el mismo de network.ts. */
export function rng(seed) {
  let a = seed
  return () => {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

/**
 * El campo de estrellas de la web (buildStarfield): 1600 estrellas en un cascarón de radio 70–160,
 * achatado en Y (×0,6). Color: blanco teñido hasta un 60 % de cian (30 % de ellas) o de gris
 * azulado. Tamaño 0,3–1,2 en mundo (casi todas chicas: r⁴). Alfa 0,08–0,33: son tenues, el
 * brillo lo pone el sprite. No parpadean: lo vivo es el giro lento del conjunto (0,004 rad/s en Y).
 */
export function campoEstrellas(count = 1600, seed = 7) {
  const r = rng(seed)
  const white = hexLin(COLORES.white), accent = hexLin(COLORES.accent), haze = hexLin(COLORES.haze)
  const out = []
  for (let i = 0; i < count; i++) {
    const u = r() * 2 - 1
    const th = r() * Math.PI * 2
    const rad = 70 + r() * 90
    const s = Math.sqrt(1 - u * u)
    const x = Math.cos(th) * s * rad, y = u * rad * 0.6, z = Math.sin(th) * s * rad
    const color = lerp3(white, r() < 0.3 ? accent : haze, r() * 0.6)
    const size = 0.3 + Math.pow(r(), 4) * 0.9
    const alpha = 0.08 + r() * 0.25
    out.push({ x, y, z, color, size, alpha })
  }
  return out
}

/**
 * Sprite de un punto luminoso (glowSprite): núcleo nítido + halo gaussiano, color reforzado en el
 * centro. `color` en lineal. Dibujarlo con ctx.globalCompositeOperation = 'lighter' (aditivo,
 * como en la web) y ctx.globalAlpha = alfa de la estrella.
 */
export function spriteEstrella(px, color = hexLin(COLORES.white)) {
  const c = lienzo(px)
  const ctx = c.getContext('2d')
  const img = ctx.createImageData(px, px)
  for (let j = 0; j < px; j++)
    for (let i = 0; i < px; i++) {
      const dx = (i + 0.5) / px - 0.5, dy = (j + 0.5) / px - 0.5
      const d = Math.hypot(dx, dy)
      if (d > 0.5) continue
      const core = smoothstep(0.17, 0.09, d)
      const glow = Math.exp(-d * d * 24)
      const a = Math.min(1, core + glow * 0.6)
      const k = 1 + core * 1.4
      const o = (j * px + i) * 4
      img.data[o] = 255 * toSrgb(Math.min(1, color[0] * k))
      img.data[o + 1] = 255 * toSrgb(Math.min(1, color[1] * k))
      img.data[o + 2] = 255 * toSrgb(Math.min(1, color[2] * k))
      img.data[o + 3] = 255 * a
    }
  ctx.putImageData(img, 0, 0)
  return c
}

/**
 * La nova (novaFragment): cuatro rayos largos en cruz, cuatro cortos en diagonal (al 62 % y a
 * media intensidad), núcleo blanco y halo exponencial. Es la misma figura que el logo.
 * intensity: 1,25 es la nova ya formada; halo: 1 completa, 0,3 la del logo en la esquina.
 * Pintarla en 'lighter' sobre el fondo. Para el latido, variar intensity ±15 % y el halo.
 */
export function spriteNova(px, { intensity = 1.25, halo = 1, color = hexLin(COLORES.accent) } = {}) {
  const c = lienzo(px)
  const ctx = c.getContext('2d')
  const img = ctx.createImageData(px, px)
  const ray = (x, y, w) => {
    const ax = Math.abs(x)
    const width = w * (1 - Math.min(ax, 1)) + 0.0015
    return Math.exp(-Math.abs(y) / width) * (1 - smoothstep(0.55, 1, ax))
  }
  const k = 0.7071 / 0.62
  for (let j = 0; j < px; j++)
    for (let i = 0; i < px; i++) {
      const x = ((i + 0.5) / px) * 2 - 1, y = ((j + 0.5) / px) * 2 - 1
      const r = Math.hypot(x, y)
      let spikes = ray(x, y, 0.075) + ray(y, x, 0.075)
      const qx = (x - y) * k, qy = (x + y) * k
      spikes += (ray(qx, qy, 0.05) + ray(qy, qx, 0.05)) * 0.5
      const core = Math.exp(-r * r * 90) * 2
      const h = Math.exp(-r * 3.2) * 0.35 * halo
      const v = spikes + core + h
      const m = Math.min(1, Math.max(0, core + spikes * 0.55))
      const col = lerp3(color, [1, 1, 1], m)
      const o = (j * px + i) * 4
      // gl_FragColor = col·v·intensity con alfa clamp(v): en canvas se guarda sin premultiplicar
      const a = Math.min(1, v)
      const s = a > 0 ? (v * intensity) / a : 0
      img.data[o] = 255 * toSrgb(Math.min(1, col[0] * s))
      img.data[o + 1] = 255 * toSrgb(Math.min(1, col[1] * s))
      img.data[o + 2] = 255 * toSrgb(Math.min(1, col[2] * s))
      img.data[o + 3] = 255 * a
    }
  ctx.putImageData(img, 0, 0)
  return c
}

/**
 * Resplandor amplio de la nova formada (el plano de 3,2× con ringFragment en #0e7490, radio 0,
 * ancho 0,55, alfa 0,9): un disco que se desvanece. Es lo que da el "azul profundo" alrededor.
 */
export function spriteHalo(px) {
  const c = lienzo(px)
  const ctx = c.getContext('2d')
  const img = ctx.createImageData(px, px)
  const col = hexLin(COLORES.halo)
  for (let j = 0; j < px; j++)
    for (let i = 0; i < px; i++) {
      const r = Math.hypot(((i + 0.5) / px) * 2 - 1, ((j + 0.5) / px) * 2 - 1)
      const band = Math.exp(-Math.pow(r / 0.55, 2))
      const edge = 1 - smoothstep(0.75, 1, r)
      const a = Math.min(1, band * 0.9 * edge)
      const o = (j * px + i) * 4
      img.data[o] = 255 * toSrgb(Math.min(1, col[0] * 1.6))
      img.data[o + 1] = 255 * toSrgb(Math.min(1, col[1] * 1.6))
      img.data[o + 2] = 255 * toSrgb(Math.min(1, col[2] * 1.6))
      img.data[o + 3] = 255 * a
    }
  ctx.putImageData(img, 0, 0)
  return c
}

/**
 * Proyección en perspectiva como la cámara de la web (fov 45°). Devuelve {x, y, escala} en px de
 * pantalla, o null si queda detrás. `rotY` gira el mundo (el giro lento del cielo).
 */
export function proyectar(p, { ancho, alto, camZ = 24, fov = 45, rotY = 0 }) {
  const cs = Math.cos(rotY), sn = Math.sin(rotY)
  const x = p.x * cs + p.z * sn
  const z = -p.x * sn + p.z * cs
  const vz = z - camZ
  if (vz > -0.1) return null
  const f = alto / (2 * Math.tan(((fov / 2) * Math.PI) / 180))
  return { x: ancho / 2 + (x * f) / -vz, y: alto / 2 - (p.y * f) / -vz, escala: f / -vz }
}

function lienzo(px) {
  if (typeof OffscreenCanvas !== 'undefined') return new OffscreenCanvas(px, px)
  const c = document.createElement('canvas')
  c.width = c.height = px
  return c
}
