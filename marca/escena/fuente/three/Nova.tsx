import { useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import * as THREE from 'three'
import { domRefs, smooth, span, story } from '../story/state'
import { buildSparks, COLORS, OUTPUT_POS } from './network'
import { billboardVertex, novaFragment, ringFragment, sparksFragment, sparksVertex } from './shaders'
import { pointUniforms, syncPointUniforms } from './pointUniforms'

const SPARKS = 1600
const RING_SIZE = 90 // lado del plano de las ondas de choque, en mundo

/**
 * Fase 3: la nova nace en el nodo de salida de la red.
 *
 * Después del destello, el núcleo se ajusta en posición (vía viewOffset en CameraRig) y
 * en tamaño a la estrella del logo en el DOM, y la acompaña mientras viaja a la esquina.
 */
export function Nova() {
  const group = useRef<THREE.Group>(null)
  const core = useRef<THREE.Mesh>(null)
  const halo = useRef<THREE.Mesh>(null)
  const rings = useRef<THREE.Group>(null)

  const coreMat = useMemo(
    () =>
      new THREE.ShaderMaterial({
        vertexShader: billboardVertex,
        fragmentShader: novaFragment,
        uniforms: {
          uIntensity: { value: 0 },
          uHalo: { value: 1 },
          uColor: { value: COLORS.accent },
        },
        transparent: true,
        depthWrite: false,
        depthTest: false,
        blending: THREE.AdditiveBlending,
      }),
    [],
  )
  const haloMat = useMemo(
    () =>
      new THREE.ShaderMaterial({
        vertexShader: billboardVertex,
        fragmentShader: ringFragment,
        uniforms: {
          uRadius: { value: 0 },
          uWidth: { value: 0.55 },
          uAlpha: { value: 0 },
          uColor: { value: new THREE.Color('#0e7490') },
        },
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
      }),
    [],
  )
  const ringMats = useMemo(
    () =>
      [
        { color: COLORS.white, width: 0.018, speed: 1 },
        { color: COLORS.accent, width: 0.035, speed: 0.72 },
        { color: COLORS.doubt, width: 0.05, speed: 0.5 },
      ].map(
        (r) =>
          Object.assign(
            new THREE.ShaderMaterial({
              vertexShader: billboardVertex,
              fragmentShader: ringFragment,
              uniforms: {
                uRadius: { value: 0 },
                uWidth: { value: r.width },
                uAlpha: { value: 0 },
                uColor: { value: r.color },
              },
              transparent: true,
              depthWrite: false,
              blending: THREE.AdditiveBlending,
            }),
            { userData: { speed: r.speed } },
          ),
      ),
    [],
  )

  const sparksGeo = useMemo(() => {
    const s = buildSparks(SPARKS)
    const g = new THREE.BufferGeometry()
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(SPARKS * 3), 3))
    g.setAttribute('aDir', new THREE.BufferAttribute(s.dir, 3))
    g.setAttribute('aSpeed', new THREE.BufferAttribute(s.speed, 1))
    g.setAttribute('aSize', new THREE.BufferAttribute(s.size, 1))
    g.setAttribute('aColor', new THREE.BufferAttribute(s.col, 3))
    return g
  }, [])
  const sparksMat = useMemo(
    () =>
      new THREE.ShaderMaterial({
        vertexShader: sparksVertex,
        fragmentShader: sparksFragment,
        uniforms: { ...pointUniforms(), uT: { value: 0 }, uAlpha: { value: 0 } },
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
      }),
    [],
  )
  const sparks = useRef<THREE.Points>(null)

  useFrame((state) => {
    const cam = state.camera as THREE.PerspectiveCamera
    const { implode, flash, nova, track, dock } = story
    syncPointUniforms(sparksMat, state)

    // Todo lo plano mira siempre a la cámara.
    core.current!.quaternion.copy(cam.quaternion)
    halo.current!.quaternion.copy(cam.quaternion)
    rings.current!.quaternion.copy(cam.quaternion)

    // Tamaño en mundo de la estrella del logo, para que el relevo 3D → DOM calce.
    let trackSize = 6
    const el = domRefs.star
    if (el) {
      const rect = el.getBoundingClientRect()
      const dist = cam.position.distanceTo(OUTPUT_POS)
      const worldPerPx = (2 * dist * Math.tan(THREE.MathUtils.degToRad(cam.fov) / 2)) / state.size.height
      // la estrella del SVG llega al 48 % del ancho desde el centro; el shader, al 100 %
      trackSize = rect.width * 0.96 * worldPerPx
    }

    // Antes del destello la estrella crece dentro del nodo de salida; en el destello
    // llena la pantalla; al apagarse, se encoge hasta calzar con la estrella del logo.
    const pre = smooth(implode) * 4.5 * (1 - track)
    const size = pre + trackSize * track * 1.12 + flash * 70
    core.current!.scale.setScalar(Math.max(0.001, size))
    const fadeOut = 1 - smooth(span(dock, 0.55, 1))
    coreMat.uniforms.uIntensity.value =
      (smooth(implode) * 1.3 * (1 - track) + track * 1.25 * (1 - dock * 0.5) + flash * 5) * fadeOut
    coreMat.uniforms.uHalo.value = 1 - dock * 0.7
    core.current!.visible = coreMat.uniforms.uIntensity.value > 0.002

    // Resplandor amplio que queda alrededor de la nova ya formada.
    const haloOn = smooth(span(nova, 0.05, 0.3)) * fadeOut
    halo.current!.scale.setScalar(Math.max(0.001, trackSize * 3.2 * track + 0.001))
    haloMat.uniforms.uAlpha.value = haloOn * 0.9
    halo.current!.visible = haloOn > 0.002

    // Ondas de choque y chispas.
    const n = nova
    ringMats.forEach((m) => {
      const t = Math.min(1, n / m.userData.speed)
      m.uniforms.uRadius.value = (1 - Math.pow(1 - t, 3)) * 0.95
      m.uniforms.uAlpha.value = n > 0 ? (1 - smooth(t)) * 0.9 : 0
    })
    rings.current!.visible = n > 0 && n < 1
    sparksMat.uniforms.uT.value = n
    sparksMat.uniforms.uAlpha.value = n > 0 ? 1 : 0
    sparks.current!.visible = n > 0 && n < 1

    group.current!.position.copy(OUTPUT_POS)
  })

  return (
    <group ref={group}>
      <mesh ref={halo} material={haloMat} renderOrder={1}>
        <planeGeometry args={[1, 1]} />
      </mesh>
      <group ref={rings} scale={RING_SIZE}>
        {ringMats.map((m, i) => (
          <mesh key={i} material={m} renderOrder={2}>
            <planeGeometry args={[1, 1]} />
          </mesh>
        ))}
      </group>
      <points ref={sparks} geometry={sparksGeo} material={sparksMat} frustumCulled={false} renderOrder={3} />
      <mesh ref={core} material={coreMat} renderOrder={4}>
        <planeGeometry args={[1, 1]} />
      </mesh>
    </group>
  )
}
