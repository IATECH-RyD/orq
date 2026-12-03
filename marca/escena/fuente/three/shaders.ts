/**
 * Shaders de la escena. Los colores se escriben en espacio lineal; el EffectComposer
 * hace la conversión a sRGB al final. Todo se dibuja con mezcla aditiva, así que un
 * valor por sobre 1 es lo que el bloom convierte en brillo.
 */

/** Tamaño de un punto en píxeles a partir de su tamaño en mundo. */
const pointSize = /* glsl */ `
  uniform float uPx;    // devicePixelRatio
  uniform float uScale; // alto del viewport / (2·tan(fov/2)), en px CSS
  float worldToPx(float s, float viewZ) { return s * uPx * uScale / max(0.001, -viewZ); }
`

const glowSprite = /* glsl */ `
  varying vec3 vColor;
  varying float vAlpha;
  void main() {
    vec2 c = gl_PointCoord - 0.5;
    float d = length(c);
    if (d > 0.5) discard;
    float core = smoothstep(0.17, 0.09, d);
    float glow = exp(-d * d * 24.0);
    float a = (core + glow * 0.6) * vAlpha;
    gl_FragColor = vec4(vColor * (1.0 + core * 1.4), a);
  }
`

/** Puntos con posición, color, tamaño y alfa por vértice (nodos, polvo, estrellas). */
export const pointsVertex = /* glsl */ `
  ${pointSize}
  attribute vec3 aColor;
  attribute float aSize;
  attribute float aAlpha;
  varying vec3 vColor;
  varying float vAlpha;
  void main() {
    vec4 mv = modelViewMatrix * vec4(position, 1.0);
    gl_Position = projectionMatrix * mv;
    gl_PointSize = worldToPx(aSize, mv.z);
    vColor = aColor;
    vAlpha = aAlpha;
  }
`
export const pointsFragment = glowSprite

/** Chispas de la nova: la posición se calcula en la GPU a partir de la dirección. */
export const sparksVertex = /* glsl */ `
  ${pointSize}
  attribute vec3 aDir;
  attribute float aSpeed;
  attribute float aSize;
  attribute vec3 aColor;
  uniform float uT;
  uniform float uAlpha;
  varying vec3 vColor;
  varying float vAlpha;
  void main() {
    float t = 1.0 - pow(1.0 - uT, 3.0);
    vec3 p = aDir * aSpeed * t;
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mv;
    gl_PointSize = min(40.0 * uPx, worldToPx(aSize * (1.0 + (1.0 - uT) * 1.2), mv.z));
    vColor = aColor * (1.0 + (1.0 - uT) * 2.0);
    vAlpha = uAlpha * (1.0 - smoothstep(0.45, 1.0, uT));
  }
`
export const sparksFragment = glowSprite

/**
 * Conexiones entre capas.
 *  - uBuild hace crecer cada segmento desde su origen mientras se arma la capa destino.
 *  - uWave es el frente de inferencia, en "unidades de capa" (0 = entrada, 5 = salida).
 *  - Los paquetes que viajan por las líneas (fract - uTime) mantienen viva la red.
 */
export const linesVertex = /* glsl */ `
  attribute float aT;
  attribute float aLayer;
  attribute float aSeed;
  varying float vT;
  varying float vLayer;
  varying float vSeed;
  void main() {
    vT = aT; vLayer = aLayer; vSeed = aSeed;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`
export const linesFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uBuild;
  uniform float uWave;
  uniform float uTime;
  uniform float uLayers;
  uniform vec3 uColorA;
  uniform vec3 uColorB;
  varying float vT;
  varying float vLayer;
  varying float vSeed;
  void main() {
    float grow = clamp(uBuild - vLayer, 0.0, 1.0);
    if (vT > grow) discard;
    float lp = vLayer + vT;
    vec3 col = mix(uColorA, uColorB, clamp(lp / (uLayers * 0.75), 0.0, 1.0));
    float wave = exp(-pow((lp - uWave) * 2.4, 2.0));
    float passed = smoothstep(lp - 0.2, lp + 0.4, uWave);
    float packet = pow(fract(vT * 0.9 - uTime * 0.35 + vSeed), 18.0);
    float a = 0.07 + passed * 0.08 + wave * 0.9 + packet * 0.55;
    gl_FragColor = vec4(col * (1.0 + wave * 1.6), a * uOpacity);
  }
`

/** Plano orientado a cámara. */
export const billboardVertex = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`

/**
 * La nova: cuatro puntas largas en cruz, cuatro cortas en diagonal y un núcleo blanco.
 * Es la misma figura que la estrella del logo (NovaMark), para que el relevo entre la
 * nova 3D y el logo del DOM sea continuo.
 */
export const novaFragment = /* glsl */ `
  uniform float uIntensity;
  uniform float uHalo;
  uniform vec3 uColor;
  varying vec2 vUv;
  float ray(vec2 p, float w) {
    float ax = abs(p.x);
    float width = w * (1.0 - min(ax, 1.0)) + 0.0015;
    return exp(-abs(p.y) / width) * (1.0 - smoothstep(0.55, 1.0, ax));
  }
  void main() {
    vec2 p = vUv * 2.0 - 1.0;
    float r = length(p);
    float spikes = ray(p, 0.075) + ray(p.yx, 0.075);
    vec2 q = mat2(0.7071, -0.7071, 0.7071, 0.7071) * p / 0.62;
    spikes += (ray(q, 0.05) + ray(q.yx, 0.05)) * 0.5;
    float core = exp(-r * r * 90.0) * 2.0;
    float halo = exp(-r * 3.2) * 0.35 * uHalo;
    float i = spikes + core + halo;
    vec3 col = mix(uColor, vec3(1.0), clamp(core + spikes * 0.55, 0.0, 1.0));
    gl_FragColor = vec4(col * i * uIntensity, clamp(i, 0.0, 1.0));
  }
`

/** Onda de choque: un anillo que se expande y se apaga. */
export const ringFragment = /* glsl */ `
  uniform float uRadius; // en unidades de UV (0..1 = borde del plano)
  uniform float uWidth;
  uniform float uAlpha;
  uniform vec3 uColor;
  varying vec2 vUv;
  void main() {
    float r = length(vUv * 2.0 - 1.0);
    float band = exp(-pow((r - uRadius) / uWidth, 2.0));
    float inner = smoothstep(uRadius, 0.0, r) * 0.08;
    float edge = 1.0 - smoothstep(0.75, 1.0, r); // sin bordes cuadrados del plano
    gl_FragColor = vec4(uColor * (band * 1.6 + inner), (band + inner) * uAlpha * edge);
  }
`
