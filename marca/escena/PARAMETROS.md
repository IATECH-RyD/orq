# El espacio de la web de Nova IA: parámetros

Lo que hace que el espacio de la vista espacial de orq se vea como el de la casa. Sale del código de
la web de Nova IA (copiado en `fuente/`, sin cambios). Allá es three.js con
bloom. Aquí va en Canvas 2D y sin librerías: `novaia-espacio.js` porta las fórmulas y `demo.html` lo
muestra funcionando (a 60 fps en Chromium sin interfaz).

`capturas/` tiene tres fotogramas de la web real, a 2×:
- `nova-logo-1600x900@2x.png`: la nova formada con "NOVA IA", el final de la animación.
- `nova-vertical-540x1170@2x.png`: lo mismo, en un teléfono.
- `nova-estallido-1600x900@2x.png`: el destello con chispas y ondas de choque.

`demo-canvas-540x1170.png` es `demo.html` en un teléfono.

## Escena

| | |
|---|---|
| Fondo | `#080B10`, sin degradado |
| Cámara | perspectiva, fov 45°, near 0,1, far 400, en `(0, 0.5, 24)` al inicio |
| Mezcla | todo aditivo (`AdditiveBlending`; en canvas, `globalCompositeOperation = 'lighter'`) |
| Color | los shaders trabajan en lineal y el compositor pasa a sRGB. `novaia-espacio.js` hace lo mismo |
| Bloom | `mipmapBlur`, intensidad 1,1, umbral de luminancia 0,18, suavizado 0,35, radio 0,72. Es lo que da el resplandor. En Canvas 2D no hay bloom: los sprites ya traen su halo y la nova lleva un halo aparte |
| DPR | tope 1,75 |
| Movimiento reducido | la web salta la animación. Aquí: el cielo quieto y la nova sin latido |

## Campo de estrellas (`Starfield.tsx`, `buildStarfield` en `network.ts`)

- **1600 estrellas**, semilla fija 7 (mulberry32): el cielo es el mismo en cada visita.
- Posición: cascarón esférico de **radio 70–160**, achatado en Y (`y × 0,6`). Rodea a la cámara.
- Color: blanco `#F4FBFF` mezclado hasta un 60 % (al azar) con **cian `#22D3EE` (30 % de las
  estrellas)** o con gris azulado `#8B98AB` (el resto).
- Tamaño en mundo: `0,3 + r⁴ × 0,9`. Casi todas son pequeñas y unas pocas, grandes. En pantalla:
  `tamaño × (alto / (2·tan(fov/2))) / distancia`.
- Alfa: `0,08 + r × 0,25`. Son tenues; el brillo lo da el sprite y el bloom.
- **No parpadean.** Lo vivo es el **giro lento de todo el cielo, 0,004 rad/s en Y**: un giro
  completo cada ~26 min. Casi no se nota, pero se siente. Si la vista de orq quiere un centelleo,
  que sea muy sutil (alfa ±15 %, períodos de 3–8 s y desfasados), para no traicionar ese aire quieto.
- Sprite de cada punto (`glowSprite`): distancia `d` al centro (0–0,5):
  - núcleo `smoothstep(0,17; 0,09; d)`;
  - halo `exp(−24·d²)`;
  - alfa `(núcleo + 0,6·halo) × alfa`;
  - color `color × (1 + 1,4·núcleo)`.

## La nova (`novaFragment` en `shaders.ts`, `Nova.tsx`)

Es **la misma figura que el logo**: cuatro rayos largos en cruz, cuatro cortos en diagonal y un
núcleo blanco. En coordenadas `p ∈ [−1, 1]²`:

- `rayo(p, w) = exp(−|p.y| / (w·(1 − |p.x|) + 0,0015)) × (1 − smoothstep(0,55; 1; |p.x|))`
- `puntas = rayo(p, 0,075) + rayo(p.yx, 0,075)`
- a 45°, escalados ×1/0,62: `puntas += 0,5 × (rayo(q, 0,05) + rayo(q.yx, 0,05))`
- `núcleo = 2·exp(−90·r²)`
- `halo = 0,35·exp(−3,2·r) × uHalo`
- `color = mix(cian, blanco, clamp(núcleo + 0,55·puntas))`
- salida: `color × (puntas + núcleo + halo) × intensidad`

Valores:
- Intensidad de la nova formada: **1,25**. En el destello sube a +5.
- `uHalo` 1. Cuando el logo está en la esquina, 0,3.
- **Resplandor amplio** alrededor de la nova formada: un disco 3,2× el tamaño de la nova, en
  `#0E7490` (el cian de papel), gaussiano de ancho 0,55, alfa 0,9 y bordes suavizados. Es el "azul
  profundo" de las capturas.

Lo que pasa en el estallido (por si orq quiere un momento así, p. ej. al terminar un ticket):
- **Ondas de choque:** tres anillos que crecen con `1 − (1 − t)³` hasta 0,95 del plano y se apagan.
  Uno blanco (ancho 0,018, velocidad 1), uno cian (0,035, 0,72) y uno rosa `#FB7185` (0,05, 0,5).
- **Chispas:** 1600. El 55 % viaja en un disco de frente a la cámara y el resto, achatado.
  - Velocidad `5 + r^1,8 × 42` y tamaño `0,12 + r³ × 0,45`.
  - Las mueve `1 − (1 − t)³`; más grandes y brillantes al principio; se apagan entre t = 0,45 y 1.

## El latido en la vista espacial

La web no hace latir la nova 3D: la nova que late es el logo de la web de Nova IA (3,4 s,
`ease-in-out`). `demo.html` une las dos cosas:
- la intensidad de la nova sube un 15 % y su tamaño un 4 %;
- el resplandor amplio sube un 25 % y crece un 8 %;
- todo en un ciclo coseno de 3,4 s.

Para "el agente trabaja", el mismo ciclo a 1,6 s, como `.nova.is-busy` en `nova.css`.

## Rendimiento en Canvas 2D

- Los sprites se generan una vez (`spriteEstrella`, `spriteNova`, `spriteHalo`) y en cada cuadro
  solo se hace `drawImage`.
- Para las estrellas basta un sprite por color cuantizado; en la demo salen 16.
- 1600 `drawImage` con `'lighter'` pueden ir a 60 fps en Chromium sin interfaz incluso en una placa ARM modesta (cifra orientativa). **No está medido en un teléfono**: mídelo en un teléfono real.
- Si hace falta, se baja a 800 estrellas sin que se note.
