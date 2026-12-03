import { useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import * as THREE from 'three'
import { buildStarfield } from './network'
import { pointsFragment, pointsVertex } from './shaders'
import { pointUniforms, syncPointUniforms } from './pointUniforms'

/** Fondo de estrellas lejanas; da profundidad y queda detrás del contenido de la landing. */
export function Starfield({ count = 1600 }: { count?: number }) {
  const ref = useRef<THREE.Points>(null)
  const geo = useMemo(() => {
    const s = buildStarfield(count)
    const g = new THREE.BufferGeometry()
    g.setAttribute('position', new THREE.BufferAttribute(s.pos, 3))
    g.setAttribute('aColor', new THREE.BufferAttribute(s.col, 3))
    g.setAttribute('aSize', new THREE.BufferAttribute(s.size, 1))
    g.setAttribute('aAlpha', new THREE.BufferAttribute(s.alpha, 1))
    return g
  }, [count])
  const mat = useMemo(
    () =>
      new THREE.ShaderMaterial({
        vertexShader: pointsVertex,
        fragmentShader: pointsFragment,
        uniforms: pointUniforms(),
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
      }),
    [],
  )
  useFrame((state, dt) => {
    syncPointUniforms(mat, state)
    ref.current!.rotation.y += dt * 0.004
  })
  return <points ref={ref} geometry={geo} material={mat} frustumCulled={false} />
}
