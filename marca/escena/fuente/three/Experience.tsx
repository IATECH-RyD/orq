import { useEffect } from 'react'
import { Canvas, useThree } from '@react-three/fiber'
import { Bloom, EffectComposer } from '@react-three/postprocessing'
import { ScrollTrigger } from 'gsap/ScrollTrigger'
import { CameraRig } from './CameraRig'
import { NeuralField } from './NeuralField'
import { Nova } from './Nova'
import { Starfield } from './Starfield'

/**
 * Deja de renderizar cuando la historia quedó atrás (el lienzo se congela en el último
 * frame, que es solo el fondo de estrellas) y retoma al volver. Ahorra GPU y batería
 * mientras se lee la landing.
 */
function FrameloopGuard() {
  const setFrameloop = useThree((s) => s.setFrameloop)
  useEffect(() => {
    const st = ScrollTrigger.create({
      trigger: '#story',
      start: 'top top',
      end: () => 'bottom+=' + window.innerHeight * 0.5 + ' top',
      onLeave: () => setFrameloop('never'),
      onEnterBack: () => setFrameloop('always'),
    })
    return () => st.kill()
  }, [setFrameloop])
  return null
}

export function Experience() {
  return (
    <Canvas
      className="webgl"
      flat
      dpr={[1, 1.75]}
      gl={{ antialias: false, powerPreference: 'high-performance', alpha: false }}
      camera={{ fov: 45, near: 0.1, far: 400, position: [0, 0.5, 24] }}
      style={{ position: 'fixed', inset: 0, width: '100%', height: '100%' }}
    >
      <color attach="background" args={['#080b10']} />
      <CameraRig />
      <Starfield />
      <NeuralField />
      <Nova />
      <EffectComposer multisampling={4}>
        <Bloom mipmapBlur intensity={1.1} luminanceThreshold={0.18} luminanceSmoothing={0.35} radius={0.72} />
      </EffectComposer>
      <FrameloopGuard />
    </Canvas>
  )
}
