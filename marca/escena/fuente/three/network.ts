import * as THREE from 'three'

/**
 * Geometría de la red: dónde está cada nodo en el caos y en la red, y qué conexiones
 * hay entre capas. Todo se calcula una vez, con una semilla fija, para que la escena
 * sea idéntica en cada visita.
 *
 * La red avanza por el eje X (de la entrada a la salida). Cada capa es una grilla en el
 * plano YZ —un "feature map"—, y la cámara la mira en tres cuartos para que se vean
 * todas las capas a la vez.
 */

export type LayerKind = 'input' | 'conv' | 'pool' | 'dense' | 'output'

interface LayerDef {
  kind: LayerKind
  x: number
  rows: number
  cols: number
  gap: number
}

export const LAYERS: LayerDef[] = [
  { kind: 'input', x: -10, rows: 7, cols: 7, gap: 0.85 },
  { kind: 'conv', x: -5.8, rows: 6, cols: 6, gap: 0.8 },
  { kind: 'conv', x: -1.8, rows: 5, cols: 5, gap: 0.8 },
  { kind: 'pool', x: 2.2, rows: 3, cols: 3, gap: 0.95 },
  { kind: 'dense', x: 5.6, rows: 6, cols: 1, gap: 0.9 },
  { kind: 'output', x: 9, rows: 1, cols: 1, gap: 0 },
]
export const LAST_LAYER = LAYERS.length - 1
export const OUTPUT_POS = new THREE.Vector3(LAYERS[LAST_LAYER].x, 0, 0)

export const COLORS = {
  doubt: new THREE.Color('#fb7185'),
  haze: new THREE.Color('#8b98ab'),
  accent: new THREE.Color('#22d3ee'),
  white: new THREE.Color('#f4fbff'),
}

// PRNG determinista (mulberry32)
function rng(seed: number) {
  let a = seed
  return () => {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

export interface NetNode {
  layer: number
  row: number
  col: number
  net: THREE.Vector3
  /** Solo la capa de entrada nace en el caos; el resto se construye desde la capa anterior. */
  chaos: THREE.Vector3
  /** Retardo de su viaje desde el caos (0..0.45). */
  delay: number
  /** Desvío del arco que describe al viajar. */
  arc: THREE.Vector3
  phase: number
  color: THREE.Color
  size: number
}

export interface Dust {
  chaos: THREE.Vector3
  target: number // índice del nodo de entrada que lo absorbe
  delay: number
  arc: THREE.Vector3
  phase: number
  color: THREE.Color
  size: number
}

export interface Link {
  a: number
  b: number
  layer: number // capa de origen
  seed: number
}

function scatter(r: () => number) {
  // Nube amplia y achatada, cargada hacia la izquierda: el caso "llega" desde ahí.
  return new THREE.Vector3((r() * 2 - 1) * 17 - 2, (r() * 2 - 1) * 8.5, -10 + r() * 16)
}

export function buildNetwork() {
  const r = rng(20260930)
  const nodes: NetNode[] = []
  const layerStart: number[] = []

  LAYERS.forEach((L, li) => {
    layerStart.push(nodes.length)
    const t = li / LAST_LAYER
    for (let row = 0; row < L.rows; row++) {
      for (let col = 0; col < L.cols; col++) {
        const y = (row - (L.rows - 1) / 2) * L.gap
        const z = (col - (L.cols - 1) / 2) * L.gap
        // Las capas se tiñen de la duda (rosa) al acento (cian), como en la referencia.
        const color =
          L.kind === 'output'
            ? COLORS.white.clone()
            : COLORS.doubt.clone().lerp(COLORS.accent, Math.min(1, t * 1.35))
        nodes.push({
          layer: li,
          row,
          col,
          net: new THREE.Vector3(L.x, y, z),
          chaos: scatter(r),
          delay: r() * 0.45,
          arc: new THREE.Vector3(r() * 2 - 1, r() * 2 - 1, r() * 2 - 1).multiplyScalar(3),
          phase: r() * Math.PI * 2,
          color,
          size: L.kind === 'output' ? 1.1 : L.kind === 'input' ? 0.62 : 0.5,
        })
      }
    }
  })
  layerStart.push(nodes.length)

  const inputCount = layerStart[1]

  // Polvo: fragmentos del caos que la capa de entrada absorbe.
  const dust: Dust[] = []
  for (let i = 0; i < 240; i++) {
    const c = r()
    dust.push({
      chaos: scatter(r),
      target: Math.floor(r() * inputCount),
      delay: 0.05 + r() * 0.5,
      arc: new THREE.Vector3(r() * 2 - 1, r() * 2 - 1, r() * 2 - 1).multiplyScalar(4),
      phase: r() * Math.PI * 2,
      color: (c < 0.45 ? COLORS.doubt : c < 0.85 ? COLORS.haze : COLORS.white).clone(),
      size: 0.18 + r() * 0.22,
    })
  }

  // Conexiones. Entre grillas: campo receptivo local (lo que hace una convolución).
  // Hacia la capa densa y la salida: todas contra todas.
  const links: Link[] = []
  for (let li = 0; li < LAST_LAYER; li++) {
    const A = LAYERS[li]
    const B = LAYERS[li + 1]
    const dense = B.kind === 'dense' || B.kind === 'output'
    for (let rb = 0; rb < B.rows; rb++) {
      for (let cb = 0; cb < B.cols; cb++) {
        const b = layerStart[li + 1] + rb * B.cols + cb
        if (dense) {
          for (let k = layerStart[li]; k < layerStart[li + 1]; k++) {
            links.push({ a: k, b, layer: li, seed: r() })
          }
          continue
        }
        // centro del campo receptivo en coordenadas de la capa A
        const cr = B.rows === 1 ? (A.rows - 1) / 2 : (rb * (A.rows - 1)) / (B.rows - 1)
        const cc = B.cols === 1 ? (A.cols - 1) / 2 : (cb * (A.cols - 1)) / (B.cols - 1)
        const reach = B.kind === 'pool' ? 1.01 : 0.75
        for (let ra = 0; ra < A.rows; ra++) {
          for (let ca = 0; ca < A.cols; ca++) {
            if (Math.abs(ra - cr) <= reach && Math.abs(ca - cc) <= reach) {
              links.push({ a: layerStart[li] + ra * A.cols + ca, b, layer: li, seed: r() })
            }
          }
        }
      }
    }
  }

  return { nodes, dust, links, layerStart }
}

export function buildStarfield(count: number) {
  const r = rng(7)
  const pos = new Float32Array(count * 3)
  const col = new Float32Array(count * 3)
  const size = new Float32Array(count)
  const alpha = new Float32Array(count)
  const c = new THREE.Color()
  for (let i = 0; i < count; i++) {
    const u = r() * 2 - 1
    const th = r() * Math.PI * 2
    const rad = 70 + r() * 90
    const s = Math.sqrt(1 - u * u)
    pos.set([Math.cos(th) * s * rad, u * rad * 0.6, Math.sin(th) * s * rad], i * 3)
    c.copy(COLORS.white).lerp(r() < 0.3 ? COLORS.accent : COLORS.haze, r() * 0.6)
    col.set([c.r, c.g, c.b], i * 3)
    size[i] = 0.3 + Math.pow(r(), 4) * 0.9
    alpha[i] = 0.08 + r() * 0.25
  }
  return { pos, col, size, alpha }
}

export function buildSparks(count: number) {
  const r = rng(99)
  const dir = new Float32Array(count * 3)
  const speed = new Float32Array(count)
  const size = new Float32Array(count)
  const col = new Float32Array(count * 3)
  const v = new THREE.Vector3()
  const c = new THREE.Color()
  for (let i = 0; i < count; i++) {
    const u = r() * 2 - 1
    const th = r() * Math.PI * 2
    const s = Math.sqrt(1 - u * u)
    v.set(Math.cos(th) * s, Math.sin(th) * s, u)
    // 55 % viaja en un disco de frente a la cámara (el anillo de la nova); el resto
    // también se achata, para que pocas chispas pasen rozando la cámara.
    v.z *= r() < 0.55 ? 0.08 : 0.45
    v.normalize()
    dir.set([v.x, v.y, v.z], i * 3)
    speed[i] = 5 + Math.pow(r(), 1.8) * 42
    size[i] = 0.12 + Math.pow(r(), 3) * 0.45
    const k = r()
    c.copy(k < 0.55 ? COLORS.white : k < 0.9 ? COLORS.accent : COLORS.doubt)
    col.set([c.r, c.g, c.b], i * 3)
  }
  return { dir, speed, size, col }
}
