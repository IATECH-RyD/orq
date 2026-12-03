/**
 * Estado compartido de la historia.
 *
 * Es un objeto mutable, no estado de React: la línea de tiempo de GSAP (atada al scroll)
 * escribe estos canales y la escena 3D los lee en cada frame con useFrame. Así el scroll
 * nunca provoca renders de React y la coreografía vive en un solo lugar (timeline.ts).
 *
 * Todos los canales van de 0 a 1, salvo `cam`, que va de 0 a 2 (tres poses de cámara).
 */
export const story = {
  /** Progreso bruto del scroll de la historia. */
  progress: 0,
  /** Fase 1 → 2: los nodos dispersos viajan y forman la capa de entrada. */
  gather: 0,
  /** Las capas ocultas aparecen una tras otra, de entrada a salida. */
  build: 0,
  /** Opacidad global de las conexiones. Solo existe durante la fase 2. */
  lines: 0,
  /** Frente de inferencia que recorre la red de izquierda a derecha. */
  infer: 0,
  /** La red se contrae hacia el nodo de salida justo antes de la nova. */
  implode: 0,
  /** Destello cegador. */
  flash: 0,
  /** Expansión de la nova (chispas y ondas de choque). */
  nova: 0,
  /** Pose de cámara: 0 caos, 1 red en perspectiva, 2 frente a la nova. */
  cam: 0,
  /** 0 → 1: la nova 3D deja de estar en su sitio y sigue a la estrella del logo en el DOM. */
  track: 0,
  /** El logo viaja a la esquina superior izquierda. */
  dock: 0,
}

/** Elementos del DOM que la escena necesita medir. */
export const domRefs: { star: HTMLElement | null } = { star: null }

export const clamp01 = (v: number) => (v < 0 ? 0 : v > 1 ? 1 : v)
export const smooth = (v: number) => {
  const t = clamp01(v)
  return t * t * (3 - 2 * t)
}
/** Progreso local de un tramo [a, b] dentro de un canal. */
export const span = (v: number, a: number, b: number) => clamp01((v - a) / (b - a))
