import gsap from 'gsap'
import { ScrollTrigger } from 'gsap/ScrollTrigger'
import { story } from './state'

gsap.registerPlugin(ScrollTrigger)

/** Dónde se estaciona el logo, en px de pantalla. */
const DOCK = { left: 24, leftMobile: 16, top: 18, height: 40 }

/**
 * Coreografía completa. La línea de tiempo mide 100 unidades y se estira sobre el alto
 * de #story, así que cada número es "porcentaje del scroll de la historia".
 *
 *   0–28   Fase 1 · caos: nodos dispersos a la deriva; se juntan en la capa de entrada.
 *  22–58   Fase 2 · red: se construyen las capas, aparecen las conexiones, inferencia.
 *  57–62   las conexiones se apagan: no pasan a la fase 3.
 *  58–67   la red se contrae hacia la salida y la nova estalla (destello cegador).
 *  69–84   aparece el logo: la estrella queda y "Nova IA" entra con un barrido.
 *  88–100  el logo viaja a la esquina superior izquierda.
 */
export function buildStoryTimeline() {
  const lockup = document.querySelector<HTMLElement>('.lockup')!

  const centered = () => ({
    x: (window.innerWidth - lockup.offsetWidth) / 2,
    y: (window.innerHeight - lockup.offsetHeight) / 2,
    scale: 1,
  })
  const docked = () => ({
    x: window.innerWidth < 640 ? DOCK.leftMobile : DOCK.left,
    y: DOCK.top,
    scale: DOCK.height / lockup.offsetHeight,
  })

  const tl = gsap.timeline({
    defaults: { ease: 'none' },
    scrollTrigger: {
      trigger: '#story',
      start: 'top top',
      end: 'bottom bottom',
      scrub: 1,
      invalidateOnRefresh: true,
      onUpdate: (self) => {
        story.progress = self.progress
        document.documentElement.classList.toggle('is-docked', self.progress > 0.985)
      },
    },
  })

  // ── Fase 1: caos ──────────────────────────────────────────────
  tl.to('.hero', { autoAlpha: 0, y: -40, duration: 6 }, 3)
    .to(story, { gather: 1, ease: 'power1.inOut', duration: 22 }, 6)
    .to(story, { cam: 1, ease: 'power1.inOut', duration: 24 }, 8)

  // ── Fase 2: la red se arma e infiere ──────────────────────────
  tl.to(story, { build: 1, duration: 16 }, 22)
    .to(story, { lines: 1, duration: 8 }, 24)
    .fromTo('.caption-build', { autoAlpha: 0, y: 30 }, { autoAlpha: 1, y: 0, duration: 4 }, 27)
    .to('.caption-build', { autoAlpha: 0, y: -30, duration: 4 }, 39)
    .to(story, { infer: 1, duration: 21 }, 37)
    .fromTo('.caption-infer', { autoAlpha: 0, y: 30 }, { autoAlpha: 1, y: 0, duration: 4 }, 44)
    .to('.caption-infer', { autoAlpha: 0, y: -30, duration: 4 }, 54)
    .to(story, { lines: 0, duration: 5 }, 57)

  // ── Fase 3: nova ──────────────────────────────────────────────
  tl.to(story, { implode: 1, ease: 'power2.in', duration: 8 }, 58)
    .to(story, { flash: 1, ease: 'power3.in', duration: 2.5 }, 64.5)
    .to('.flash', { opacity: 1, ease: 'power3.in', duration: 2.5 }, 64.5)
    // cambio de cámara y relevo al logo escondidos detrás del destello
    .to(story, { cam: 2, track: 1, duration: 0.8 }, 66.8)
    .to(story, { nova: 1, ease: 'power1.out', duration: 22 }, 66.5)
    .to(story, { flash: 0, ease: 'power2.out', duration: 9 }, 67)
    .to('.flash', { opacity: 0, ease: 'power2.out', duration: 9 }, 67)

  // ── El logo nace de la nova ───────────────────────────────────
  tl.fromTo('.lockup', { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.1 }, 66.9)
    .fromTo('.lockup-star', { opacity: 0, scale: 1.25 }, { opacity: 1, scale: 1, ease: 'power2.out', duration: 5 }, 69)
    .fromTo(
      '.lockup-text',
      { clipPath: 'inset(-20% 100% -20% 0%)' },
      { clipPath: 'inset(-20% 0% -20% 0%)', ease: 'power1.inOut', duration: 8 },
      74,
    )
    .fromTo('.lockup-scan', { left: '0%', opacity: 0 }, { left: '100%', ease: 'power1.inOut', duration: 8 }, 74)
    .to('.lockup-scan', { opacity: 1, duration: 1.5 }, 74)
    .to('.lockup-scan', { opacity: 0, duration: 1.5 }, 80.5)
    .fromTo('.tagline', { autoAlpha: 0, y: 16 }, { autoAlpha: 1, y: 0, duration: 3 }, 81)
    .to('.tagline', { autoAlpha: 0, duration: 2 }, 87)

  // ── Viaje a la esquina ────────────────────────────────────────
  // Posiciones en función del viewport: con invalidateOnRefresh se recalculan al redimensionar.
  gsap.set(lockup, { transformOrigin: '0 0' })
  tl.fromTo(
    lockup,
    { x: () => centered().x, y: () => centered().y, scale: 1 },
    { x: () => docked().x, y: () => docked().y, scale: () => docked().scale, ease: 'power2.inOut', duration: 11 },
    88,
  )
    .to(story, { dock: 1, ease: 'power2.inOut', duration: 11 }, 88)
    .fromTo('.site-nav', { autoAlpha: 0, y: -8 }, { autoAlpha: 1, y: 0, duration: 3 }, 97)
    .to({}, { duration: 0 }, 100)

  return tl
}
