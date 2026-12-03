import * as THREE from 'three'
import type { RootState } from '@react-three/fiber'

export const pointUniforms = () => ({
  uPx: { value: 1 },
  uScale: { value: 500 },
})

/** Mantiene el tamaño de los puntos en unidades de mundo, sin importar la pantalla. */
export function syncPointUniforms(mat: THREE.ShaderMaterial, state: RootState) {
  const cam = state.camera as THREE.PerspectiveCamera
  mat.uniforms.uPx.value = state.viewport.dpr
  mat.uniforms.uScale.value = state.size.height / (2 * Math.tan(THREE.MathUtils.degToRad(cam.fov) / 2))
}
