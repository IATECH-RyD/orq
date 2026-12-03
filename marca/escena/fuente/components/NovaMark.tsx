import { useId } from 'react'

/** Estrella de cuatro puntas con curvas cóncavas; `w` controla lo angosto de la cintura. */
const star = (r: number, w: number) =>
  `M50 ${50 - r}Q${50 + w} ${50 - w} ${50 + r} 50Q${50 + w} ${50 + w} 50 ${50 + r}` +
  `Q${50 - w} ${50 + w} ${50 - r} 50Q${50 - w} ${50 - w} 50 ${50 - r}Z`

/**
 * Símbolo de Nova IA: la nova. Cuatro puntas largas, cuatro cortas en diagonal y un
 * núcleo. Es la misma figura que dibuja el shader de la nova 3D (novaFragment).
 */
export function NovaMark({ className }: { className?: string }) {
  const id = useId().replace(/:/g, '')
  return (
    <svg className={className} viewBox="0 0 100 100" aria-hidden="true">
      <defs>
        <linearGradient id={`${id}f`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#ffffff" />
          <stop offset=".55" stopColor="#c9f6fd" />
          <stop offset="1" stopColor="#22d3ee" />
        </linearGradient>
        <radialGradient id={`${id}c`}>
          <stop offset="0" stopColor="#ffffff" />
          <stop offset=".45" stopColor="#ffffff" />
          <stop offset="1" stopColor="#ffffff" stopOpacity="0" />
        </radialGradient>
      </defs>
      <path d={star(30, 3)} transform="rotate(45 50 50)" fill="#22d3ee" opacity=".7" />
      <path d={star(48, 3.6)} fill={`url(#${id}f)`} />
      <circle cx="50" cy="50" r="8" fill={`url(#${id}c)`} />
    </svg>
  )
}

/** Logotipo completo en línea: la nova + "Nova IA". */
export function NovaLogo({ className }: { className?: string }) {
  return (
    <span className={`logo ${className ?? ''}`}>
      <NovaMark className="logo-mark" />
      <span className="logo-word">
        Nova <span className="logo-ia">IA</span>
      </span>
    </span>
  )
}
