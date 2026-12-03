# orq en el iPhone

No hay app de iPhone que compilar. orq llega al iPhone como **app web instalada en la pantalla de
inicio** (PWA): el mismo cliente de `relay/web/` que usa la app de Android, servido por tu relé. No cuesta
nada, no pasa por la App Store y no necesita Mac. Un Mac ayuda a probar y depurar, y es imprescindible solo
si algún día quieres una app nativa.

Esta guía dice qué funciona, cómo instalarla, qué aporta tener un Mac y cuándo compensaría una app nativa.

## Lo que funciona en una PWA instalada (iOS 16.4 o posterior)

| | En el iPhone | Nota |
| --- | --- | --- |
| Ver y manejar tickets, conversación, entregas, cuotas | Sí | Es el mismo cliente |
| Avisos con la app cerrada | Sí, **solo instalada** | Web Push con VAPID; el relé ya acepta el servicio de Apple. A Apple solo le llega un aviso vacío |
| Puerta con Face ID | Sí (passkey, WebAuthn) | Probarla en la app instalada: hay informes de fallos en algunas versiones |
| Voz | Sí | Graba en `audio/mp4`, que el relé acepta. iOS puede volver a pedir el micrófono a menudo |
| Cifrado de extremo a extremo | Sí | Claves no extraíbles en IndexedDB |
| Segundo plano | No | Al salir de la app se corta la conexión; los avisos llegan igual |
| Abrir enlaces del relé en la app | No | iOS los abre en Safari. Afecta al emparejamiento (abajo) |

El límite de fondo es el del navegador en Android: **el código lo sirve el relé**. Con un relé propio, en tu
casa y detrás de tu VPN, es un riesgo razonable. La app de Android lo evita porque lleva el cliente dentro.

## Instalar y emparejar

1. Abre la dirección de tu relé en **Safari** (no en otro navegador).
2. Compartir → **Añadir a pantalla de inicio**. Abre orq **desde el icono**, no desde Safari.
3. Empareja **dentro de la app instalada**. Safari y la app instalada no comparten almacenamiento: si
   escaneas el QR con la cámara, se abre Safari y el emparejamiento se queda allí. Copia el enlace de
   emparejamiento (`orq rc pair` lo imprime) y pégalo en la pantalla «sin emparejar» de la app.
4. Activa los avisos desde Sesiones → Este teléfono, con un toque (iOS solo pregunta así, y una vez).
5. Si el relé solo admite tu casa y tu VPN, configura WireGuard con *On-Demand* para llegar desde fuera.

> Estado: el campo para pegar el enlace, las instrucciones de instalación en iOS y el icono de 180×180 están
> pendientes en el cliente. Hasta entonces, emparejar en iOS no es cómodo. Lista completa al final.

## Si tienes un Mac

El Mac no cambia lo que la cuenta gratuita de Apple permite, pero acelera mucho el trabajo con la PWA:

- **Simulador de iOS (Xcode, gratis).** Prueba la PWA instalada en varias versiones de iOS sin un iPhone
  a mano, incluidos los avisos web (simulador de iOS 16.4 o posterior en macOS 13 o posterior). Abre el
  relé en el Safari del simulador y añádelo a la pantalla de inicio como en un teléfono.
- **Inspector web de Safari.** Con el iPhone conectado por cable (Ajustes → Safari → Avanzado →
  Inspector web), Safari del Mac → Desarrollo → *tu iPhone* inspecciona la app instalada: consola,
  red, almacenamiento y el *service worker*. Es la forma de ver por qué falla una passkey o un aviso.
- **Generar los iconos de Apple** (`sips` o el guion de `marca/`) y probar la pantalla de arranque.

### App nativa con la cuenta gratuita: solo para experimentar

Con Xcode y un Apple ID gratuito (*Personal Team*) puedes instalar una envoltura nativa en **tu** iPhone,
pero:

- la firma caduca a los **7 días** y hay que reinstalar desde el Mac (SideStore lo renueva desde el
  teléfono, con los mismos límites);
- sin **avisos**: la cuenta gratuita no tiene APNs, e iOS no deja un servicio en segundo plano como el de
  Android;
- como mucho 3 apps y 3 dispositivos;
- un `WKWebView` no hace passkeys sin *associated domains*, que también son de pago; la puerta habría que
  hacerla en nativo (Secure Enclave y Face ID).

Resultado: peor que la PWA para el uso diario. Sirve para probar una idea, no para usar orq.

## Cuándo compensa una app nativa

Solo si, tras probar la PWA en un iPhone real, falla algo imprescindible (la puerta con Face ID o un
micrófono inusable), o si quieres que el código del cliente no dependa del relé. Entonces:

- **Programa de desarrolladores de Apple (99 USD al año), distribución *ad hoc*:** instalas un `.ipa`
  firmado en tus dispositivos registrados, sin revisión de Apple y sin publicar en la App Store, con avisos
  y todas las capacidades. TestFlight también sirve, pero cada versión caduca a los 90 días.
- **Envoltura mínima en SwiftUI con `WKWebView`**, sin Capacitor ni dependencias, como `android/`.
- **Lo que costaría** (2 a 3 semanas): servir el cliente desde el paquete con un esquema propio
  (`WKURLSchemeHandler`) y hablar con el relé entre orígenes; la puerta en el Secure Enclave; un emisor de
  APNs en el relé (`relay/src/push.ts`).
- Se compila en un Mac con Xcode (o en un runner macOS de GitHub Actions). Instalar el `.ipa` no necesita
  Mac.

## Lo que falta en el cliente para iOS

| # | Cambio | Dónde |
| --- | --- | --- |
| 1 | Campo «Pegar el enlace de emparejamiento» en la pantalla sin emparejar; en la oferta de emparejar en iOS, decir que se instale primero | `relay/web/views/estado.js`, `app.js`, `keys.js` |
| 2 | Instrucciones de instalación cuando es iOS y no está instalada (no existe `beforeinstallprompt`) | `views/sesiones.js`, `push.js` |
| 3 | `apple-touch-icon` de 180×180 y `apple-mobile-web-app-title` | `relay/web/index.html`, `icons/` |
| 4 | Insignia con el número de «Te esperan» (`navigator.setAppBadge`) | `app.js`, `sw.js` |
| 5 | `navigator.storage.persist()` tras emparejar | `keys.js` |
| 6 | Reutilizar el mismo `MediaStream` para no pedir el micrófono en cada cambio de vista | `voice.js` |
| 7 | Probar en un iPhone real (iOS 18 y 26): instalar, emparejar, puerta, avisos con la app cerrada, voz, entregas | — |

Unos 2 a 4 días, la mitad en pruebas. El análisis completo, con fuentes, está en el plan interno del
proyecto.
