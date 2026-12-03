import { useEffect, useRef } from 'react'
import { domRefs } from '../story/state'
import { NovaMark } from './NovaMark'

/**
 * El logo que nace de la nova. Es un solo elemento fijo: aparece centrado, el texto se
 * revela con un barrido y al final viaja (x, y, scale animados por GSAP) hasta la
 * esquina superior izquierda, donde se queda como logo de la cabecera.
 */
export function Lockup() {
  const star = useRef<HTMLSpanElement>(null)
  useEffect(() => {
    domRefs.star = star.current
    return () => {
      domRefs.star = null
    }
  }, [])
  return (
    <a
      className="lockup"
      href="#top"
      aria-label="Nova IA, volver al inicio"
      onClick={(e) => {
        e.preventDefault()
        window.scrollTo({ top: 0, behavior: 'smooth' })
      }}
    >
      <span className="lockup-star" ref={star}>
        <NovaMark />
      </span>
      <span className="lockup-word">
        <span className="lockup-text">
          Nova <span className="logo-ia">IA</span>
        </span>
        <span className="lockup-scan" aria-hidden="true" />
      </span>
    </a>
  )
}
