# Seguridad

## Cómo informar de una vulnerabilidad

Si encuentras un problema de seguridad en **orq**, en su relé (`relay/`) o en la app de Android (`android/`), infórmalo **en privado** mediante **GitHub Security Advisories** de este repositorio:

1. Ve a la pestaña **Security** del repositorio en GitHub.
2. Selecciona **Advisories** → **Report a vulnerability**.
3. Describe el componente afectado, los pasos para reproducirlo y el impacto estimado.

**Nunca abras un issue público ni un pull request** con detalles de una vulnerabilidad sin corregir.

---

## Modelo de seguridad

Resumen del modelo definido en [`docs/protocolo-rc.md`](docs/protocolo-rc.md) §1:

### Piezas y confianza

- **Ordenador (`orq rc`):** es la única fuente de verdad. Decide qué teléfonos están autorizados y valida la firma criptográfica de cada orden. Solo abre conexiones **salientes** hacia el relé; no expone ningún puerto local.
- **Relé (`relay/`):** **no es de fiar** para leer sesiones ni emitir órdenes. Transporta sobres cerrados, almacena la última instantánea cifrada y entregas opacas, despacha avisos *push* vacíos y aplica la puerta de acceso y límites de tasa.
- **Cliente (app web o app Android):** cifra y firma lo que solicita la persona usando claves locales no extraíbles (WebCrypto en IndexedDB o Android Keystore).

### Qué protege el cifrado de extremo a extremo

- Todo el contenido de la sesión (conversación, tickets, estado, órdenes, avisos y archivos entregados) viaja cifrado con **AES-256-GCM** usando claves derivadas de un secreto de emparejamiento (`S`) y la clave de la casa (`MK`) que **el relé nunca ve**.
- El secreto `S` viaja al teléfono únicamente en el fragmento `#pair=` del enlace/QR (los fragmentos no se envían al servidor HTTP).
- Las órdenes del teléfono van firmadas con **HMAC-SHA256** (`K`), verificadas por el ordenador: un relé comprometido no puede fabricar órdenes válidas.
- Al revocar un teléfono (`orq rc revoke`), el ordenador rota `MK` y el relé descarta instantáneas y avisos previos.

### Qué NO protege el cifrado

- **Metadatos del relé:** el relé conoce identificadores de ordenador, sesión y dispositivo, nombres de dispositivo, tamaños de mensaje, marcas de tiempo y direcciones IP.
- **Dictado por voz (`POST /voice`):** si se habilita el servicio de voz en el relé, el audio y el texto transcrito pasan en claro por el relé y el servicio de transcripción mientras se procesan (no se persisten en disco).
- **Código del cliente web:** el cifrado protege frente a un relé que espía o guarda tráfico, pero **no** frente a un relé comprometido que sirva un cliente web (`relay/web/`) modificado, ya que el navegador ejecuta lo que el relé entrega. **La app de Android (`android/`) cierra este límite** empaquetando el cliente dentro del APK firmado.

### Contenido de agentes y credenciales

- Toda salida generada por agentes o herramientas (texto, informes, nombres de archivo) se trata como **texto no fiable**: el cliente nunca lo interpreta como HTML ni código ejecutable, y `orq` nunca ejecuta adjuntos no visuales.
- `orq` aplica redacción de patrones habituales de credenciales en salidas de compuertas y avisos; esto es una red de seguridad adicional y no sustituye una gestión adecuada de secretos.
