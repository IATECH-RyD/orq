import { useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import * as THREE from 'three'
import { story, smooth, span } from '../story/state'
import { buildNetwork, COLORS, LAST_LAYER, LAYERS, OUTPUT_POS } from './network'
import { linesFragment, linesVertex, pointsFragment, pointsVertex } from './shaders'
import { pointUniforms, syncPointUniforms } from './pointUniforms'

/**
 * Fases 1 y 2: el caos y la red.
 * Nodos y polvo son un solo THREE.Points cuyas posiciones se recalculan en la CPU en
 * cada frame (son ~370 puntos: es más simple y barato que un shader de morphing).
 */
export function NeuralField() {
  const net = useMemo(buildNetwork, [])
  const nNodes = net.nodes.length
  const total = nNodes + net.dust.length

  const pointsGeo = useMemo(() => {
    const g = new THREE.BufferGeometry()
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(total * 3), 3))
    g.setAttribute('aColor', new THREE.BufferAttribute(new Float32Array(total * 3), 3))
    g.setAttribute('aSize', new THREE.BufferAttribute(new Float32Array(total), 1))
    g.setAttribute('aAlpha', new THREE.BufferAttribute(new Float32Array(total), 1))
    g.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 200)
    return g
  }, [total])

  const pointsMat = useMemo(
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

  // Las líneas usan las posiciones finales de la red: solo se dibujan cuando la capa
  // destino ya está en su lugar, así que no necesitan seguir a los nodos en vuelo.
  const linesGeo = useMemo(() => {
    const n = net.links.length
    const pos = new Float32Array(n * 6)
    const t = new Float32Array(n * 2)
    const layer = new Float32Array(n * 2)
    const seed = new Float32Array(n * 2)
    net.links.forEach((l, i) => {
      const a = net.nodes[l.a].net
      const b = net.nodes[l.b].net
      pos.set([a.x, a.y, a.z, b.x, b.y, b.z], i * 6)
      t.set([0, 1], i * 2)
      layer.set([l.layer, l.layer], i * 2)
      seed.set([l.seed, l.seed], i * 2)
    })
    const g = new THREE.BufferGeometry()
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3))
    g.setAttribute('aT', new THREE.BufferAttribute(t, 1))
    g.setAttribute('aLayer', new THREE.BufferAttribute(layer, 1))
    g.setAttribute('aSeed', new THREE.BufferAttribute(seed, 1))
    return g
  }, [net])

  const linesMat = useMemo(
    () =>
      new THREE.ShaderMaterial({
        vertexShader: linesVertex,
        fragmentShader: linesFragment,
        uniforms: {
          uOpacity: { value: 0 },
          uBuild: { value: 0 },
          uWave: { value: -1 },
          uTime: { value: 0 },
          uLayers: { value: LAST_LAYER },
          uColorA: { value: COLORS.doubt },
          uColorB: { value: COLORS.accent },
        },
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
      }),
    [],
  )

  const lines = useRef<THREE.LineSegments>(null)
  const tmp = useMemo(() => new THREE.Vector3(), [])
  const tmpC = useMemo(() => new THREE.Color(), [])

  useFrame((state) => {
    syncPointUniforms(pointsMat, state)
    const time = state.clock.elapsedTime
    const { gather, build, infer, implode, track } = story

    const pos = pointsGeo.attributes.position.array as Float32Array
    const col = pointsGeo.attributes.aColor.array as Float32Array
    const siz = pointsGeo.attributes.aSize.array as Float32Array
    const alp = pointsGeo.attributes.aAlpha.array as Float32Array

    // Frente de inferencia en unidades de capa.
    const wave = -0.6 + infer * (LAST_LAYER + 1.2)
    const buildL = build * LAST_LAYER
    const drift = 1 - smooth(gather)
    const hide = 1 - smooth(track * 1.4)

    for (let i = 0; i < nNodes; i++) {
      const n = net.nodes[i]
      const k = n.layer
      let alpha: number
      let size = n.size

      if (k === 0) {
        // Nace en el caos y viaja en arco hasta la capa de entrada.
        const lt = smooth(span(gather, n.delay, n.delay + 0.55))
        tmp.lerpVectors(n.chaos, n.net, lt).addScaledVector(n.arc, Math.sin(lt * Math.PI))
        alpha = 0.55 + lt * 0.35
        tmpC.copy(COLORS.haze).lerp(n.color, 0.35 + lt * 0.65)
      } else {
        // Las capas ocultas se despliegan desde la capa anterior.
        const lt = smooth(buildL - (k - 1))
        const prevX = LAYERS[k - 1].x
        tmp.set(prevX + (n.net.x - prevX) * lt, n.net.y * (0.4 + 0.6 * lt), n.net.z * (0.4 + 0.6 * lt))
        alpha = lt
        size *= 0.3 + 0.7 * lt
        tmpC.copy(n.color)
      }

      // deriva lenta del caos
      if (drift > 0) {
        tmp.x += Math.sin(time * 0.22 + n.phase) * 0.35 * drift
        tmp.y += Math.cos(time * 0.18 + n.phase * 1.3) * 0.35 * drift
        tmp.z += Math.sin(time * 0.15 + n.phase * 0.7) * 0.3 * drift
      }

      // inferencia: el frente enciende cada capa y la deja activada
      const boost = Math.exp(-Math.pow((k - wave) * 1.8, 2))
      const active = smooth(span(wave, k - 0.3, k + 0.2))
      tmpC.lerp(COLORS.white, boost * 0.75)
      alpha *= 0.8 + active * 0.2
      alpha += boost * 0.6
      size *= 1 + boost * 0.55

      // la red se contrae hacia la salida
      if (implode > 0) {
        const li = span(implode * 1.5 - (k / LAST_LAYER) * 0.5, 0, 1)
        const e = li * li * li
        tmp.lerp(OUTPUT_POS, e)
        if (k === LAST_LAYER) {
          size *= 1 + implode * 3
          alpha += implode
        } else size *= 1 - e * 0.4
      }

      alpha *= hide
      pos[i * 3] = tmp.x
      pos[i * 3 + 1] = tmp.y
      pos[i * 3 + 2] = tmp.z
      col[i * 3] = tmpC.r
      col[i * 3 + 1] = tmpC.g
      col[i * 3 + 2] = tmpC.b
      siz[i] = size
      alp[i] = alpha
    }

    // Polvo: fragmentos que la capa de entrada absorbe.
    for (let j = 0; j < net.dust.length; j++) {
      const d = net.dust[j]
      const i = nNodes + j
      const lt = smooth(span(gather, d.delay, d.delay + 0.5))
      const target = net.nodes[d.target].net
      tmp.lerpVectors(d.chaos, target, lt).addScaledVector(d.arc, Math.sin(lt * Math.PI))
      tmp.x += Math.sin(time * 0.25 + d.phase) * 0.45 * drift
      tmp.y += Math.cos(time * 0.2 + d.phase * 1.7) * 0.45 * drift
      pos[i * 3] = tmp.x
      pos[i * 3 + 1] = tmp.y
      pos[i * 3 + 2] = tmp.z
      col[i * 3] = d.color.r
      col[i * 3 + 1] = d.color.g
      col[i * 3 + 2] = d.color.b
      siz[i] = d.size * (1 - lt * 0.5)
      alp[i] = 0.7 * (1 - smooth(span(lt, 0.7, 1)))
    }

    pointsGeo.attributes.position.needsUpdate = true
    pointsGeo.attributes.aColor.needsUpdate = true
    pointsGeo.attributes.aSize.needsUpdate = true
    pointsGeo.attributes.aAlpha.needsUpdate = true

    const u = linesMat.uniforms
    u.uOpacity.value = story.lines
    u.uBuild.value = buildL
    u.uWave.value = wave
    u.uTime.value = time
    if (lines.current) lines.current.visible = story.lines > 0.001
  })

  return (
    <group>
      <lineSegments ref={lines} geometry={linesGeo} material={linesMat} frustumCulled={false} />
      <points geometry={pointsGeo} material={pointsMat} frustumCulled={false} />
    </group>
  )
}
