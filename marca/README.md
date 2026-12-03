# Marca: el ADN de Nova IA en orq

orq es un producto propio de Nova IA (IATECH R&D). Su web (`relay/web/`) y su app nativa llevan la
misma esencia visual que la web de Nova IA: fondo de tinta casi negra, la **nova**
como símbolo con su **resplandor que late**, el cian como única luz, y Space Grotesk + Inter.

Esta carpeta es una **copia** para usar aquí. La fuente de la marca es la web de Nova IA. Si el logo cambia allá,
se copia acá. **No se redibuja la nova ni se inventa otro logo.**

## Qué hay

| Carpeta / archivo | Qué es |
|---|---|
| `logo/` | los SVG de la marca, tal cual: `novaia-mark-light.svg` (la nova sobre fondo oscuro), `novaia-mark-dark.svg` (sobre claro), `novaia-icon.svg` (icono cuadrado), `novaia-logo-light.svg` / `-dark.svg` (nova + "NOVA IA", el texto en trazos) |
| `png/` | los PNG de la marca: icono 512/192/32, `apple-touch-icon`, nova 512 y logos de 1200 px |
| `app/` | para la app nativa (Expo): icono 1024, *adaptive icon* de Android (primer plano y monocromo), splash, icono de notificación y `nova-halo-512.png` para el latido. Con sus SVG de origen |
| `web-icons/` | reemplazos directos de `relay/web/icons/` (mismos nombres): `icon.svg`, `icon-192.png`, `icon-512.png`, `maskable-512.png`, `badge-96.png` |
| `fuentes/web/` | Space Grotesk y Inter en woff2 (400/500/600, latin: cubre á é í ó ú ñ ü ¿ ¡), de @fontsource 5.3.0 |
| `fuentes/ttf/` | las mismas en TTF estáticos, para `expo-font` (Android no lleva bien las variables) |
| `fuentes/OFL-*.txt` | sus licencias (SIL OFL 1.1: se pueden empaquetar y redistribuir con la app) |
| `nova.css` | variables de color y tipo, `@font-face`, la clase `.nova` con el latido, el logotipo como texto y los detalles de la casa |
| `tokens.json` | lo mismo en datos, para la app nativa, más la config de icono, splash y notificaciones |

## Las reglas

**Color.** Fondo `#080B10` (tinta). Superficies `#10151E` y `#182231`, o el vidrio
`rgba(16,21,30,.72)` con bordes `rgba(234,240,247,.09)`. Texto `#EAF0F7`, secundario `#8695AA`.
**El cian `#22D3EE` es la luz de la nova**: el "IA" del logotipo, el foco, lo seleccionado, lo activo,
los enlaces importantes. Se usa poco; si todo es cian, nada brilla. El hielo `#C9F6FD` solo en el
centro de la nova y en el brillo. Error en `#FB7185`. Es una marca oscura: un tema claro, si lo
hay, usa las versiones `-dark` del logo y el acento de papel `#0E7490`.

**Tipografía.** Space Grotesk para títulos, cabeceras, etiquetas y el logotipo (500, títulos con
`letter-spacing: -0.02em`; etiquetas en mayúsculas con tracking 0,14–0,18 em). Inter para todo el
texto corrido y la interfaz. Código en monoespaciada del sistema.

**El logotipo.** Con los SVG de `logo/` siempre que se pueda (el texto ya va en trazos). Como texto
vivo: "NOVA IA" en Space Grotesk 500, mayúsculas, 0,02 em, "NOVA" en `#F4FBFF` y "IA" en `#22D3EE`.
El nombre del producto puede ir al lado, en minúscula y en el gris secundario: **nova · orq**. La
nova va a la izquierda del texto, a la altura de la línea, nunca deformada ni recoloreada.

**La nova que late.** Es la firma: el símbolo respira con un resplandor cian. 3,4 s por ciclo,
`ease-in-out`, sin fin; el brillo pasa de 1,5 px al 35 % a 7 px al 85 % con un toque de hielo.
- Web: la clase `.nova` de `nova.css` sobre el SVG de la nova (es la animación de la cabecera de
  la web de Nova IA, idéntica).
- Idea para orq: que el latido diga algo. Tranquilo (3,4 s) cuando la sesión está conectada y en
  espera; más rápido (`.nova.is-busy`, 1,6 s) mientras el agente trabaja; quieta y apagada (sin
  brillo, `opacity: .4`) sin conexión con el PC.
- Con `prefers-reduced-motion` (o "Quitar animaciones" en Android) no late: queda fija con el
  brillo a medias.

**Iconos de la app.** Cuadrado de tinta con la nova y su halo, ya generados en `app/` y
`web-icons/`. El *maskable* y el *adaptive* dejan la nova dentro de la zona segura.

## En la web (`relay/web/`)

La CSP del relé es `'self'`: **nada desde Google Fonts ni CDN**, todo servido por el relé.

1. Copiar `nova.css` y `fuentes/web/` a `relay/web/` (las rutas de `nova.css` son relativas a él)
   y enlazarlo antes de `style.css`. En `style.css`, usar las variables `--nova-*`.
2. Reemplazar `relay/web/icons/` con `web-icons/` (mismos nombres) y poner en `index.html` y en el
   manifest `theme-color` / `background_color` = `#080B10`.
3. La nova en línea en la cabecera (el SVG de `logo/novaia-mark-light.svg`, con ids únicos si va
   más de una vez) con `class="nova"`.

## En la app nativa (Expo)

- `app.json`: los valores de `tokens.json` → `app` (icono, `android.adaptiveIcon`, `splash`,
  `notification`, `backgroundColor`, `userInterfaceStyle: "dark"`).
- Fuentes: `expo-font` con los TTF de `fuentes/ttf/`; el nombre de familia es el del archivo
  (`SpaceGrotesk-Medium`, `Inter-Regular`…), uno por peso.
- La nova: `logo/novaia-mark-light.svg` con `react-native-svg` (lo trae Expo con `npx expo install`),
  o `png/novaia-mark-light-512.png` con `Image` si no se quiere añadir nada.
- El latido sin librerías: React Native no tiene `drop-shadow`, así que el resplandor es una imagen
  aparte, `app/nova-halo-512.png`, **detrás** de la nova, un 70 % más grande, y lo que late es su
  opacidad y escala con `Animated` (driver nativo):

```tsx
const pulse = useRef(new Animated.Value(0)).current
useEffect(() => {
  if (reduceMotion) { pulse.setValue(0.5); return }
  const half = (busy ? 1600 : 3400) / 2
  const loop = Animated.loop(Animated.sequence([
    Animated.timing(pulse, { toValue: 1, duration: half, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
    Animated.timing(pulse, { toValue: 0, duration: half, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
  ]))
  loop.start(); return () => loop.stop()
}, [busy, reduceMotion])
// halo: opacity 0.35 → 0.85, scale 0.9 → 1.15
<Animated.Image source={require('./marca/app/nova-halo-512.png')} style={{ position: 'absolute', width: size * 1.7, height: size * 1.7,
  opacity: pulse.interpolate({ inputRange: [0, 1], outputRange: [0.35, 0.85] }),
  transform: [{ scale: pulse.interpolate({ inputRange: [0, 1], outputRange: [0.9, 1.15] }) }] }} />
<Image source={require('./marca/png/novaia-mark-light-512.png')} style={{ width: size, height: size }} />
```

`reduceMotion` sale de `AccessibilityInfo.isReduceMotionEnabled()`.
