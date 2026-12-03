import { useMemo } from 'react'
import { useFrame } from '@react-three/fiber'
import * as THREE from 'three'
import { domRefs, smooth, story } from '../story/state'
import { OUTPUT_POS } from './network'

const v = (x: number, y: number, z: number) => new THREE.Vector3(x, y, z)

/** Tres poses. La 1 mira la red en tres cuartos para que se lean todas las capas. */
const POSES = [
  { pos: v(0, 0.5, 24), target: v(-1, 0, 0) }, // caos
  { pos: v(-11, 6, 17.5), target: v(0.5, -0.3, 0) }, // red
  { pos: OUTPUT_POS.clone().add(v(0, 0, 17)), target: OUTPUT_POS.clone() }, // nova
]

/**
 * La cámara no gira sola: su movimiento lo decide el scroll (canal `cam`), con un
 * amortiguado para que se sienta física. El único giro es una órbita de ±4° que acompaña
 * a la inferencia.
 *
 * Desde el destello, `setViewOffset` corre el centro de proyección para que la nova
 * quede exactamente bajo la estrella del logo del DOM y la siga hasta la esquina.
 */
export function CameraRig() {
  const s = useMemo(
    () => ({ pos: POSES[0].pos.clone(), look: POSES[0].target.clone(), dPos: v(0, 0, 0), dLook: v(0, 0, 0), off: v(0, 0, 0), ready: false }),
    [],
  )

  useFrame((state, dt) => {
    const cam = state.camera as THREE.PerspectiveCamera
    const { width, height } = state.size
    const c = Math.min(2, Math.max(0, story.cam))
    const i = Math.min(1, Math.floor(c))
    const t = smooth(c - i)
    const A = POSES[i]
    const B = POSES[i + 1]

    s.dLook.lerpVectors(A.target, B.target, t)
    s.off.lerpVectors(A.pos, B.pos, t).sub(s.dLook)

    // Órbita lenta que acompaña a la inferencia (solo cerca de la pose de la red).
    const netW = Math.max(0, 1 - Math.abs(c - 1) * 1.5)
    s.off.applyAxisAngle(THREE.Object3D.DEFAULT_UP, (story.infer - 0.5) * 0.14 * netW)

    // En pantallas verticales la cámara retrocede para que la escena quepa a lo ancho.
    const fit = THREE.MathUtils.clamp(1.5 / (width / height), 1, 3.4)
    s.off.multiplyScalar(THREE.MathUtils.lerp(fit, 1, story.track))
    s.dPos.copy(s.dLook).add(s.off)

    if (!s.ready) {
      s.pos.copy(s.dPos)
      s.look.copy(s.dLook)
      s.ready = true
    }
    const k = 1 - Math.exp(-dt * 6)
    s.pos.lerp(s.dPos, k)
    s.look.lerp(s.dLook, k)
    cam.position.copy(s.pos)
    cam.lookAt(s.look)

    const el = domRefs.star
    if (story.track > 0.001 && el) {
      const r = el.getBoundingClientRect()
      const ox = (width / 2 - (r.left + r.width / 2)) * story.track
      const oy = (height / 2 - (r.top + r.height / 2)) * story.track
      cam.setViewOffset(width, height, ox, oy, width, height)
    } else if (cam.view?.enabled) {
      cam.clearViewOffset()
    }
  })
  return null
}
