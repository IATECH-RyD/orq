# Protocolo de `orq rc` (versión 2)

Cómo hablan las piezas que permiten manejar `orq` desde el teléfono. El porqué de cada decisión
está en la propuesta interna del proyecto, que no se publica; esto es el contrato que cumplen el código de `src/orq/rc/`
(el ordenador), `relay/` (el relé), `relay/web/` (el cliente) y `android/` (la app, que lleva dentro
ese mismo cliente).

Los nombres que viajan por el cable van en inglés, como los eventos de `orq` (`core/events.py`). Los
textos para la persona, en español.

**Qué cambia en la versión 2.** Todo lo que el ordenador y el teléfono se dicen va cifrado de extremo a
extremo: el relé lo transporta y lo guarda sin poder leerlo (§2, §5). Entrar pide, además de la clave
del teléfono, una prueba de presencia con la huella o el bloqueo del dispositivo: la puerta (§10). El
relé reparte la app de Android (§11) y limita a quien insiste (§12). La versión 1 no se acepta.

## 1. Piezas y confianza

| Pieza | Qué es | Qué decide | Qué ve |
| --- | --- | --- | --- |
| **PC** | `orq rc`: la sesión de `orq` con su Maestro, su planificador y sus agentes | Todo. Es la única fuente de verdad: qué teléfonos existen y si una orden vale | Todo |
| **Relé** | Un proceso en el servidor de la persona. Reenvía sobres cerrados, guarda la última foto y los archivos vistos, manda avisos, guarda la puerta | Quién pasa la puerta. No puede fabricar una orden ni leer nada | Identificadores de sesión y de dispositivo, nombres de dispositivo, tamaños y horas. Y el audio de la voz (§8) |
| **Cliente** | La app web que sirve el relé, o la misma dentro de la app de Android | Nada; firma y cifra lo que la persona pide | Todo lo de su ordenador |

El ordenador no publica ningún puerto: abre conexiones **salientes** al relé.

El contenido que llega del ordenador (texto de modelos, salidas de herramientas, informes, nombres de
archivo) es **texto no fiable**: lo escribieron agentes. El cliente nunca lo interpreta como HTML ni
como código, y el relé nunca sirve un archivo de forma que pueda ejecutarse en su origen (§6).

**El límite de la app web.** El cifrado protege de un relé que mira o guarda; no de un relé que sirva
un cliente web modificado, porque el navegador ejecuta lo que el relé le da. La app de Android cierra
ese hueco: su cliente va dentro del APK firmado y no se carga del relé (§11).

## 2. Secretos

| Secreto | Quién lo tiene | Para qué |
| --- | --- | --- |
| `token` del relé | El relé (`ORQ_RELAY_TOKEN`) y el ordenador (`[rc] token`) | El ordenador se identifica ante el relé: `Authorization: Bearer <token>` |
| `S`, secreto de emparejamiento | 32 bytes al azar que genera el ordenador; viajan al teléfono **solo** en el fragmento de la URL del código QR | De él salen `A`, `K` y `E` |
| `A = HMAC-SHA256(S, "orq-rc-1 relay")` | Ordenador y teléfono. El relé solo guarda `SHA-256(A)` en hexadecimal | Credencial del teléfono ante el relé |
| `K = HMAC-SHA256(S, "orq-rc-1 orders")` | Ordenador y teléfono. **El relé nunca la ve** | Firma las órdenes |
| `E = HMAC-SHA256(S, "orq-rc-2 seal")` | Ordenador y teléfono. **El relé nunca la ve** | Clave AES-256 del teléfono: cifra sus órdenes y abre la clave de la casa |
| `MK`, clave de la casa | 32 bytes al azar del ordenador (`rc/keys.json`), con un identificador `kid` de 8 hexadecimales. Los teléfonos la reciben envuelta con su `E` | De ella salen las claves de todo lo que el ordenador manda |
| Clave de la puerta | Par P-256 (o RSA) en el hardware del teléfono; el relé guarda la pública | Probar que quien entra tiene el teléfono y su huella (§10) |
| `pass` | 32 bytes al azar del relé, que guarda su `SHA-256` | Haber pasado la puerta hace poco |

- `A` viaja en base64url sin relleno (43 caracteres). `SHA-256(A)` se calcula sobre esos 43 caracteres
  ASCII, no sobre los bytes que representan.
- Identificador de dispositivo `D`: 12 caracteres hexadecimales al azar.
- URL de emparejamiento: `<url del relé>/#pair=<D>.<base64url(S)>`. Lo que va tras `#` no se envía al
  servidor. El cliente lo lee, lo borra de la barra (`history.replaceState`) y deriva `A`, `K` y `E`.
- El cliente guarda `K`, `E` y `MK` como claves **no extraíbles** (WebCrypto, IndexedDB) y `A` en
  IndexedDB.

### Sobres

Todo cifrado es AES-256-GCM con etiqueta de 16 bytes:

```
seal(clave, texto, aad) = base64url( nonce(12 bytes) || cifrado || etiqueta )      # sin relleno
```

`aad` son los bytes UTF-8 de la cadena que se indica en cada caso; si no coincide, el sobre no abre.

| Qué | Clave | Nonce | `aad` |
| --- | --- | --- | --- |
| `wrap`: `MK` para un teléfono | `E` de ese teléfono | Al azar | `"orq-rc-2 wrap\n" + pc + "\n" + dev + "\n" + kid` |
| Mensaje del ordenador | `CK = HMAC-SHA256(MK, "orq-rc-2 boot\n" + boot)` | 4 bytes a cero + contador de 8 bytes (big-endian) | `"orq-rc-2 msg\n" + sid + "\n" + kid + "." + boot` |
| Orden del teléfono | `E` | Al azar | `"orq-rc-2 order\n" + sid + "\n" + dev + "\n" + n` |
| Tarjeta de una sesión | `HMAC-SHA256(MK, "orq-rc-2 card")` | Al azar | `"orq-rc-2 card\n" + sid` |
| Archivo | `HMAC-SHA256(MK, "orq-rc-2 file\n" + sal en hexadecimal)` | §6 | `"orq-rc-2 file"` |

- `boot` son 16 hexadecimales al azar que el ordenador elige cada vez que arranca una sesión. El
  contador empieza en 1 y sube de uno en uno con cada sobre que cierra con esa `CK`, sea para quien
  sea. Así un nonce nunca se repite sin guardar nada en disco.
- Las respuestas conocidas de todo esto, para comprobar una implementación, están en
  `docs/protocolo-rc-vectores.json`.
- **Rotación.** Al revocar un teléfono, el ordenador genera otra `MK` (otro `kid`) y vuelve a declarar
  sus dispositivos con las envolturas nuevas. El relé cierra los sockets de ese ordenador (código
  `4001`) y tira su foto y sus avisos guardados; los teléfonos que siguen emparejados reconectan y
  reciben la clave nueva. La clave cambia antes que la lista de teléfonos, y su archivo dice contra quién
  se hizo (`out`): una sesión que la lea antes que la lista nueva no la envuelve para ese teléfono. Lo que
  la sesión ya había cerrado con la clave anterior y no ha salido (en cola o en reintento) se descarta, y
  la subida de un archivo se corta; en su lugar manda una foto entera con la clave nueva.

## 3. Ordenador ↔ relé (HTTP/1.1)

Todas las peticiones llevan `Authorization: Bearer <token>`. Cuerpos JSON en UTF-8. Un `401` significa
token incorrecto; el ordenador no reintenta sin que la persona lo arregle. Un `429`, `502`, `503` o
`504` (el relé o el gateway de delante limitando, o el relé reiniciando) significa «espera y repite»: el
ordenador lo reintenta con espera creciente sin perder lo que iba a enviar. Un `426
{"error":"version"}` significa que el relé habla otra versión del protocolo.

### `POST /pc/devices`

El ordenador declara sus dispositivos. Sustituye la lista entera de ese `pc`.

```json
{"v": 2, "pc": "9f2c41aa07b3", "kid": "5e1d0c77",
 "devices":  [{"id": "a1b2c3d4e5f6", "auth": "<sha256 hex de A>", "name": "Android", "wrap": "<sobre>"}],
 "pairings": [{"id": "0a1b2c3d4e5f", "auth": "<sha256 hex de A>", "expires": 1764300600, "wrap": "<sobre>"}]}
```

Respuesta: `{"ok": true, "paired": [{"id": "0a1b2c3d4e5f", "name": "Android · Chrome", "at": 1764300123}]}`.
`paired` son los emparejamientos de esa lista que un teléfono ya completó: el ordenador los pasa a
`devices` en su archivo y vuelve a declarar. Un dispositivo que desaparece de la lista se desconecta
en el acto y se borran sus suscripciones de aviso, su puerta y sus `pass`. Si `kid` cambia respecto a
la declaración anterior, es una rotación (§2).

`pc` es un identificador estable del ordenador: 12 caracteres hexadecimales.

### `POST /pc/open`

```json
{"v": 2, "pc": "9f2c41aa07b3", "sid": "9f2c41aa07b3-5e1d0c77", "kid": "5e1d0c77", "card": "<sobre>",
 "wake": {"mac": "02005e100001", "to": "192.168.1.255"}}
```

Abre (o reabre) una sesión. `sid` lo elige el ordenador y es estable por ordenador y proyecto
(`[A-Za-z0-9_-]{8,64}`, y empieza por el `pc` seguido de `-`). `card` es el sobre de
`{"name": "PC de escritorio", "project": "reservas"}`: el relé lo guarda y lo reparte sin leerlo. La
sesión de `orq rc home` (Inicio, en una carpeta propia de orq, desde la que se abren las demás) añade
`"home": true`.
Respuesta: `{"ok": true, "devices": 1}` (cuántos teléfonos están mirando esa sesión ahora).

`wake` (opcional) dice cómo se enciende este ordenador por la red (Wake-on-LAN, `orq rc wake on`): la
MAC de su tarjeta de cable y la dirección de broadcast de la red de casa. El relé solo la acepta si la MAC
es de una sola tarjeta (no de grupo) y la dirección es de una red privada o `255.255.255.255`; si no,
la ignora. `"wake": null` la borra; sin la clave, lo que sabía se queda (un `orq` anterior no la manda).

### `GET /pc/stream?sid=…`

Una respuesta que no se cierra: `Content-Type: application/x-ndjson`, un objeto JSON por línea. Abrir
un flujo nuevo para un `sid` cierra el anterior. El relé escribe `{"t":"ping"}` cada 20 s. Si el flujo
se corta, la sesión pasa a «sin conexión» a los 5 s y el ordenador reconecta con espera creciente
(1 s, 2 s, 4 s… hasta 30 s).

| Línea | Cuándo |
| --- | --- |
| `{"t":"ping"}` | Cada 20 s |
| `{"t":"order","dev":"D","n":1764300123456,"body":"<sobre>","sig":"<hex>"}` | Un teléfono mandó una orden (§5) |
| `{"t":"want","what":"snapshot","dev":"D"}` | Un teléfono entró en la sesión: mandar una foto nueva |
| `{"t":"paired","id":"D","name":"…","at":…}` | Se completó un emparejamiento |
| `{"t":"watchers","devs":["D"]}` | Cambió quién está mirando (lista vacía: nadie) |

### `POST /pc/send?sid=…`

```json
{"v": 2, "msgs": [{"to": "*", "m": {"t": "x", "k": "5e1d0c77.0f1e2d3c4b5a6978", "c": "<sobre>"}},
                  {"to": "*", "m": {"t": "x", "as": "snapshot", "k": "…", "c": "<sobre>"}},
                  {"to": "a1b2c3d4e5f6", "m": {"t": "x", "as": "notice", "id": "<32 hexadecimales>", "k": "…", "c": "<sobre>"}}]}
```

`to` es `"*"` (todos los que miran la sesión) o un dispositivo. Cada `m` es un **sobre**: `t` siempre
`"x"`, `k` es `<kid>.<boot>` y `c` el mensaje de §5 cerrado. El relé añade `"sid"` y lo reenvía tal
cual. `as` es lo único que el relé entiende del contenido:

- `"snapshot"`: lo guarda como foto de la sesión (§4), sustituyendo a la anterior;
- `"notice"`: lo guarda como aviso pendiente (con su `id`, para no repetirlo) para el dispositivo de
  `to`, o para todos los del ordenador si `to` es `"*"`, y dispara un aviso *push* (§7). Ese `id` de
  fuera no es el del aviso, que dice qué ticket y por qué: son los 32 primeros hexadecimales de
  `HMAC-SHA256(HMAC-SHA256(MK, "orq-rc-2 notice"), id del aviso)`.

Un `m` que no sea un sobre se rechaza (`400 {"error":"sealed_only"}`). Respuesta:
`{"ok": true, "watchers": 1}`. El ordenador agrupa lo que tenga cada 150 ms. Cuerpo máximo: 8 MB.

**Señal de vida.** Sin nada que enviar, el ordenador manda `{"v": 2, "msgs": []}` cada 20 s. Cuenta como
señal de vida cualquier petición autenticada del ordenador (no lo que el relé escribe en el flujo: en
una conexión medio muerta, escribir sigue «funcionando» minutos). Tras 60 s sin ninguna, el relé corta
el flujo y da la sesión por desconectada aunque el flujo no se hubiera cerrado: así se nota un
ordenador que se durmió. `seen` es la última señal de vida.

### Archivos: `GET` y `PUT /pc/file?sid=…&key=…`

`key` son 64 caracteres hexadecimales que elige el ordenador (resumen de `kid`, ticket, nombre, tamaño
y fecha del archivo). `GET` responde `200 {"ok":true}` si el relé ya lo tiene y `404` si no. `PUT` lo
sube cifrado (§6): el cuerpo son bytes opacos, `Content-Type: application/octet-stream`. Máximo 520 MB.

### La app: `PUT /pc/app?code=…&name=…&package=…&cert=…&sha256=…`

Publica la app de Android que el relé reparte (§11). El cuerpo es el APK (máximo 64 MB); `code` es su
`versionCode` (entero), `name` su versión (`0.3.0`), `package` su identificador, `cert` el SHA-256 en
hexadecimal del certificado que lo firma y `sha256` el del archivo, que el relé comprueba. Sustituye
al anterior solo si `code` es mayor o igual. Respuesta: `{"ok": true}`.

### `POST /pc/close?sid=…`

Cierre limpio: la sesión pasa a «sin conexión» en el acto.

## 4. Teléfono ↔ relé

### Páginas y salud

- `GET /` y sus archivos: la app web. `GET /health` → `{"ok":true,"v":2}`.
- Con el filtro «solo casa y VPN» activo (`ORQ_RELAY_HOME`), todo lo demás responde `403
  {"error":"home_only"}` a quien no llega desde la casa. En IPv6, la casa es su prefijo /64.
- La dirección del cliente es la del socket, salvo que el socket sea el gateway (`ORQ_RELAY_PROXY`):
  entonces es su `X-Real-IP`. Del gateway sin esa cabecera: `400 {"error":"no_client_address"}`; de
  otro con ella: `403 {"error":"untrusted_proxy"}`. Los límites por dirección agrupan IPv6 por /64.
- Una ruta que no existe responde `404` sin cuerpo. Ninguna respuesta dice qué programa ni qué versión
  la sirve.

### WebSocket `GET /ws`

Tramas de texto, un objeto JSON por trama. Un socket que no dice `hello` en 3 s se cierra. Lo que
manda el teléfono, como mucho 256 KB por trama; lo que manda el relé puede ser mayor (una foto ocupa
hasta 700 KB cifrada). El relé comprueba que `Origin` es el suyo.

Primera trama del teléfono, en menos de 3 s:

```json
{"t": "hello", "v": 2, "dev": "a1b2c3d4e5f6", "auth": "<A>", "pass": "<pass, si tiene uno>"}
{"t": "hello", "v": 2, "dev": "0a1b2c3d4e5f", "auth": "<A>", "pair": true, "name": "Android · Chrome"}
```

Con `pair`, el relé busca un emparejamiento pendiente con ese `dev`, sin caducar y cuyo `auth` sea
`SHA-256(A)`; lo convierte en dispositivo y avisa al ordenador. Un emparejamiento vale una vez.

Si la puerta está activa y el `hello` no trae un `pass` vigente, el relé contesta con la puerta (§10)
y espera hasta 120 s. Pasada la puerta, o sin ella:

```json
{"t": "welcome", "v": 2, "dev": "a1b2c3d4e5f6", "voice": true, "push": "<clave pública VAPID, base64url>",
 "door": "on", "pass": "<43 caracteres>", "pass_until": 1764343200,
 "key": {"pc": "9f2c41aa07b3", "kid": "5e1d0c77", "wrap": "<sobre>"},
 "app": {"code": 3, "name": "0.3.0"},
 "sessions": [{"sid": "9f2c41aa07b3-5e1d0c77", "pc": "9f2c41aa07b3", "kid": "5e1d0c77", "card": "<sobre>",
               "online": true, "since": 1764300000, "seen": 1764300100}],
 "wake": false}
```

`pass` y `pass_until` solo vienen cuando se acaba de pasar la puerta; con `"door": "off"` no hay
`pass`. `app` solo viene si hay una app publicada. `wake` dice si el relé puede encender este ordenador
(tiene `ORQ_RELAY_WAKE=on` y el ordenador le dijo cómo). O bien
`{"t":"error","code":"unauthorized"|"version"|"expired"|"busy"|"door","text":"…"}` y cierre.

Del teléfono al relé:

| Trama | Qué hace |
| --- | --- |
| `{"t":"attach","sid":"…"}` | Mirar una sesión (una a la vez). El relé manda la foto guardada, si la hay, con `"cached": true` añadido al sobre, y pide una nueva al ordenador si está conectado |
| `{"t":"order","sid":"…","n":…,"body":"<sobre>","sig":"…"}` | Una orden firmada (§5). Sin ordenador: `{"t":"result","n":…,"ok":false,"error":"El ordenador no está conectado."}` |
| `{"t":"wake","n":…}` | Encender el ordenador (Wake-on-LAN). Solo el del propio teléfono y solo si ninguna de sus sesiones está conectada; una segunda vez en 20 s es la misma petición. Respuesta del relé, en claro: `{"t":"woke","n":…,"ok":true}` o con `"ok":false,"error":"…"` |
| `{"t":"forget","sid":"…","n":…}` | Quitar de la lista una sesión sin conexión del propio ordenador (2026-12-01). El relé olvida su tarjeta, su instantánea y sus avisos; en el ordenador no cambia nada y, si `orq` vuelve a abrirse allí, reaparece. Una sesión conectada no se quita. Respuesta del relé, en claro: `{"t":"forgot","n":…,"ok":true}` o con `"ok":false,"error":"…"`, y a todos los teléfonos del ordenador, la lista nueva |
| `{"t":"ping"}` | Cada 25 s; el relé contesta `{"t":"ping"}` |

Del relé al teléfono: los sobres del ordenador (con `"sid"` añadido) y

| Trama | Cuándo |
| --- | --- |
| `{"t":"presence","sid":"…","online":true,"since":…,"seen":…}` | Una sesión del ordenador se abre o se cierra |
| `{"t":"sessions","sessions":[…],"wake":false}` | Cambia la lista de sesiones, o si el ordenador se puede encender desde el relé |
| `{"t":"result","n":…,"ok":false,"error":"…"}` | El relé no pudo entregar una orden |
| `{"t":"app","app":{"code":17,"name":"0.5.5"}}` | El ordenador acaba de publicar una app (`PUT /pc/app`): llega a todos los teléfonos conectados, el mismo `app` que lleva `welcome` |

**Lo que el cliente cree.** Del estado de `orq` solo vale lo que llega en un sobre que abre con su
clave. De una trama en claro el cliente acepta `welcome`, `door`, `error`, `ping`, `presence`,
`sessions`, `woke` y `forgot` (las respuestas del relé a `wake` y `forget`: es el relé quien actúa), `app` y un `result` con `ok: false`;
cualquier otra la descarta. De una misma pareja `sid` y `k`
descarta un sobre cuyo contador (los 8 últimos bytes del nonce) no sea mayor que el último que abrió,
salvo la foto con `cached` (un sobre marcado `cached` que al abrirse no es una foto se descarta). Un
`result` en claro es del relé (el ordenador no está): el cliente lo enseña como error, pero nunca ofrece a
partir de él una segunda orden más fuerte (`accept_changes`, `confirm`); eso solo tras un rechazo sellado.

### Sesión HTTP para lo que no va por el WebSocket

`POST /session` con `Authorization: Bearer <D>.<A>.<pass>` (o `<D>.<A>` con la puerta apagada) → `204`
y una cookie `__Host-orq` con ese mismo valor (`HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/`, hasta
que caduque el `pass`; un año sin puerta). Con ella se piden archivos, voz y suscripción a avisos.
Toda petición `POST` con cookie comprueba `Origin`, y toda ruta con cookie responde `403
{"error":"cross_site"}` si trae `Sec-Fetch-Site` distinto de `same-origin` o `none`: una página de otro
subdominio del mismo dominio no puede usar la cookie. Con un `pass` caducado: `401 {"error":"door"}`.

Dos rutas valen con solo `<D>.<A>` (cookie o `Authorization`), porque lo que devuelven está cerrado:

- `GET /key` → `{"ok":true,"pc":"…","kid":"…","wrap":"<sobre>"}`.
- `GET /notices` (§7).

## 5. Órdenes y mensajes

### Firma y cierre de una orden

```
body = seal(E, <JSON de la orden>, "orq-rc-2 order\n" + sid + "\n" + dev + "\n" + n)
sig  = hex(HMAC-SHA256(K, "orq-rc-2\n" + sid + "\n" + dev + "\n" + n + "\n" + body))
```

- `n` es un entero: milisegundos desde 1970 en el reloj del teléfono, y siempre mayor que el anterior
  que mandó ese teléfono.
- El ordenador rechaza: firma incorrecta; `n` a más de 10 minutos de su propio reloj; un `body` que no
  abre; `n` no mayor que el último aceptado de ese dispositivo (lo guarda en disco; una orden rechazada
  no gasta número). En todos los casos contesta `{"t":"result","n":…,"ok":false,"error":"…"}` (en un sobre) y no hace
  nada más.
- Cada orden aceptada queda en el registro del proyecto, con el nombre del dispositivo.

### Órdenes (el JSON dentro de `body`)

Todas llevan `"op"`. El ordenador contesta a quien la mandó con
`{"t":"result","n":<n>,"ok":true|false,"error":"…", …}`; lo que añade cada una va en la tabla.

| `op` | Campos | Qué hace · qué devuelve |
| --- | --- | --- |
| `say` | `text` | Mensaje al Maestro. `/clear` (o `/nuevo`, `/nueva`, `/new`, `/limpiar`, `/reset`) solo abre una conversación nueva y `/compactar` (`/compact`, `/resumir`) compacta, como en la interfaz del terminal: no llegan al Maestro y devuelven `text` (2026-12-01) |
| `session.close` | — | Cierra la sesión en el ordenador, como `orq rc stop`, segundo y medio después de contestar. Queda en la lista como sin conexión. Devuelve `text` |
| `maestro.stop` | | Detiene el turno del Maestro |
| `maestro.choices` | | `choices`: `[{engine, model, label, name, efforts: [], lab, lab_name, confirm}]`. `label` es lo que `maestro.switch` acepta (`agy:gemini-4-neon`, y se le añade `@medium`); `name`, el nombre para mostrar. `confirm` es `true` en los modelos que pueden facturar aparte |
| `maestro.switch` | `label` (`claude:fable@high`), `confirm` (opcional) | Cambia de Maestro; la conversación sigue. `text`: qué costó el cambio. Para un modelo con `confirm`, sin `"confirm": true` responde `ok: false` con `"needs_confirm": true` y el motivo en `error` |
| `conversation.new` | | Conversación nueva |
| `conversation.compact` | | Releva al Maestro a una sesión limpia. `text`: qué se hizo |
| `conversation.list` | | `conversations`: `[{id, title, maestro, messages, updated, current}]` |
| `conversation.open` | `id` | Retoma esa conversación |
| `ticket.get` | `id` | `ticket`: el ticket entero (abajo) |
| `ticket.approve` | `id` | Lo da por hecho, como `orq ticket approve`. Un `implement` o `spike` con trabajo sin integrar no se cierra: sigue esperando y `text` lo dice, con cómo integrarlo. Si además está escalado, `ok: false` con lo mismo en `error` |
| `ticket.budget` | `id`, `usd` | Sube el presupuesto de un ticket que lo agotó y lo devuelve a la cola |
| `ticket.resolve` | `id`, `n`, `why` | Da por resuelto el hallazgo `n` de la última ronda, con su motivo (la persona puede con cualquier gravedad) |
| `ticket.requeue` | `id`, `note` (opcional) | Lo devuelve a la cola, con una nota para su autor |
| `ticket.cancel` | `id` | Lo cancela |
| `ticket.integrate` | `id`, `accept_changes` (opcional) | Pide integrarlo, como `orq ticket integrate`. `text`: en qué rama |
| `ticket.note` | `id`, `text` | Añade una nota |
| `decision.answer` | `id`, `answer` | Contesta una decisión |
| `agent.get` | `id` | `agent` (abajo, más `files_read`, `files_written`, `skills` y `last_text`) y `events`: sus últimos eventos |
| `agent.stop` | `id` | Detiene ese agente |
| `file.get` | `ticket` o `artifact` (`A-NNN`), y `name` (tal como viene en `ticket.files` o en `artifact.list`) | Sube el archivo al relé si no lo tiene. `file`: `{key, name, type, mime, bytes}`. Con `artifact`, el archivo se elige de la lista de ese artefacto del Maestro; con `ticket`, de las entregas de ese ticket: nunca de otro origen |
| `artifact.list` | `offset` (entero ≥ 0, por defecto 0), `limit` (de 1 a 500, por defecto 500) | El índice de todo lo que se le dejó a la persona en la sesión, tickets y Maestro, un archivo por fila y lo más reciente primero (abajo). `artifacts`: la página; `total`: cuántos hay; `next`: el `offset` de la página siguiente o `null`; `capped`: `true` si hay más de 5000 (solo se dan los 5000 más recientes); `mark`: como `artifacts` del estado (2026-12-11) |
| `quota.refresh` | | Vuelve a leer las cuotas |
| `auto.resume` | `on` (booleano) | Enciende o apaga la reanudación automática de lo que la cuota corte |
| `auto.pilot` | `on` (booleano) | Enciende o apaga el piloto automático del proyecto: sus agentes trabajan en el modo automático de su motor (`src/orq/core/autopilot.py`). Vale para los agentes que arranquen después |
| `pleno.on` | `hours` (entero de 1 a 24), `objective` (texto de hasta 1000 caracteres; obligatorio para encenderlo, opcional para alargarlo) | Enciende el poder pleno (`src/orq/core/pleno.py`) a nombre de `humano` o, si ya estaba encendido, lo alarga. Solo si el proyecto lo permite: `[pleno] phone_on` del perfil, **apagada por defecto**, que solo la persona cambia (`orq perfil cambiar pleno.phone_on true`; el Maestro no puede, ni con el poder pleno ni por una decisión: `PERSON_ONLY` de `core/perfil.py`); apagada, `ok: false` con la orden que lo permite. Alargar **reinicia el plazo desde ahora**, como en la terminal, y nunca lo acorta: unas horas que acabarían antes de lo que queda se rechazan con cuántas hacen falta (para que acabe antes, `pleno.off`). Sin `objective`, al alargar se queda el que tenía; si el plazo vence entre medias, es encenderlo y pide el objetivo. El objetivo pasa por el mismo filtro que un paso de «Te toca» (`pendientes.clean`: caracteres de control y de formato a espacios). El rastro (`pleno.jsonl`) guarda en la línea de `encendido` o `alargado` el teléfono que lo pidió (`device: {id, name}`), el resumen lo dice («desde el teléfono «…»») y la persona recibe un aviso por `[notify]` (evento `pleno`, siempre) y en cada teléfono (`notice` con `event: "pleno"`). Antes la app pide la huella (§10, «La huella antes de una orden»). Devuelve `text` y `pleno` (la forma del estado, abajo). Unas horas que no son un entero de 1 a 24 (`true` tampoco): `ok: false` y no cambia nada (2026-12-11) |
| `pleno.off` | — | Lo apaga, a nombre de `humano`. Sin huella. Apagado ya: lo dice y no cambia nada. Si su línea no se pudo escribir en el rastro, se apaga igualmente y `text` lo dice, como la terminal. Devuelve `text` y `pleno` |
| `pleno.summary` | — | `text`: el resumen del último poder pleno, el mismo que `orq pleno resumen` (qué hizo el Maestro con él y qué sigue vigente después). Si pasa de 20 000 caracteres se recorta el medio (la lista de acciones), nunca su principio ni «Sigue vigente después de apagarse» |
| `batch.plan` | — | El plan de «Integrar todos» (`src/orq/core/lote.py`), calculado como `humano`: `plan` (forma abajo). No pide nada, pero **no es una lectura pura**: antes cierra los lotes ya parados (`lote.settle`, en el hilo del bucle del ordenador, no en el de git), queda en el registro y, si cerró alguno, deja una nota |
| `batch.run` | `shown`: `[{id, commit}]`, los `places` del plan que vio la persona, en su orden (de 1 a 1000; el plan no se recorta) | Pide el lote solo si el plan de ahora es ese mismo (`lote.same_plan`: mismos tickets, mismo orden, mismos commits). La comprobación y la petición van en el mismo paso del mismo hilo; otro proceso de orq sí podría pedir uno de esos tickets justo entre medias, y entonces el lote se pide solo hasta ahí y `stopped` lo dice. Si el plan cambió, no pide nada y responde `ok: false`, `changed: true` y el `plan` nuevo. Si sigue igual: `text`, `batch` (su id), `asked` (los tickets pedidos) y `stopped` (vacío, o por qué se paró al pedirlo) |
| `todo.mark` | `n` (entero de 1 a 12), `done` (booleano), `rev` (la `rev` de la lista que vio el teléfono) | Marca el paso `n` de «Te toca» como hecho, o lo vuelve a dejar por hacer, a nombre de `humano` (`src/orq/core/pendientes.py`). Si la lista cambió desde esa `rev`, o no tiene ese paso, no marca nada: `ok: false`, `changed` y la lista de ahora en `todo`. Devuelve `text` y `todo`. Poner o borrar la lista no se puede desde el teléfono: es del Maestro |
| `limits.set` | `agents` (entero de 1 a 8) y/o `stop` (`{"claude": 0.95, "agy": 1.0}`: motor → parte de su cuota, de 0,50 a 1,00) | Lo que esta sesión trabaja a la vez y gasta: agentes a la vez por laboratorio y la parte de la ventana de cuota de cada motor (`claude`, `agy`, `codex`) a la que orq deja de lanzarle trabajo nuevo; 1,00 = puede gastarla entera. Manda sobre `[limits] max_agents_per_lab` y `stop_at`/`stop_at_engine` del perfil solo en este proyecto (se guarda en su `session.json`); lo no elegido sigue al perfil. Deja una nota en la sesión con el teléfono. Devuelve `text`. Un valor fuera de rango o un motor desconocido: `ok: false` y no cambia nada |
| `snapshot` | | Manda una foto nueva |
| `project.list` | | `projects`: `[{id, name, where, open, here, used}]`, los proyectos de este ordenador: los de su registro y las carpetas con `.git` u `orq.toml` dentro de `[rc] projects` de la configuración de orq (nunca la de un proyecto). `roots`: `[{id, name, path}]`, esas carpetas |
| `project.open` | `id` (de `project.list`) | Abre `orq rc` en ese proyecto, en su propia ventana; aparece como otra sesión. `opened: false` si ya estaba abierto |
| `project.new` | `name`, `root` (id de `roots`, por defecto `"0"`) | Crea la carpeta vacía con `git init` y la abre igual. `name`: `[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}` |
| `session.rename` | `name` (hasta 60; vacío: vuelve al nombre del proyecto) | La persona da nombre a la sesión. Queda en la tarjeta (`"title"`, junto a `name` y `project`) y en `project.title` de la instantánea. Devuelve `title` |

No hay ninguna orden que ejecute un comando ni que lea un archivo fuera de las entregas de un ticket o de los
artefactos del Maestro (`deliveries/maestro/A-NNN/`, `src/orq/core/artefactos.py`). Un
proyecto se nombra por su `id`: una ruta que mande el teléfono no se abre nunca.
Las que solo leen (`maestro.choices`, `conversation.list`, `ticket.get`, `agent.get`, `file.get`,
`artifact.list`, `snapshot`, `quota.refresh`, `project.list`, `pleno.summary`) no quedan en el registro; las demás, sí.
Las que cambian el poder pleno, piden un lote o marcan un paso dejan además una nota de `orq` en el registro de
actividad de la sesión, con el nombre del teléfono. Al Maestro le llega lo de siempre (el aviso de que el poder pleno
se encendió, por su buzón), que no dice desde dónde.

### Mensajes del ordenador

Lo que sigue es lo que va **dentro** de cada sobre.

**`snapshot`** (sobre con `"as": "snapshot"`): la foto entera. La primera vez, al entrar un teléfono,
al cambiar de conversación y, como mucho, una vez por minuto si algo cambió (para que el relé tenga una
reciente).

```json
{"t": "snapshot", "v": 2, "at": 1764300000.0,
 "project": {"name": "reservas"},
 "maestro": {"label": "claude:fable@high", "engine": "claude", "model": "fable", "effort": "high",
             "lab": "anthropic", "lab_name": "Anthropic", "state": "ESPERA", "activity": "",
             "busy": false, "context": {"tokens": 41000, "window": 200000}},
 "conversation": {"id": "C-003", "title": "Pulido del nivel 2", "events": [ {…Ev…} ]},
 "tickets": [ {…resumen de ticket…} ],
 "fleet": [ {…agente…} ],
 "decisions": [{"id": "D-002", "kind": "decision", "question": "…", "options": ["a", "b"], "recommended": "a",
                "interim": "a", "tickets": ["T-012"],
                "artifacts": [{"id": "A-003", "title": "Plan de implementación", "version": 1, "name": "maestro/A-003/plan.md"}],
                "created": 1764300000.0}],
 "quota": [{"name": "Claude", "windows": [{"key": "5h", "used": 0.42, "resets_at": 1764310000, "status": "allowed"}]}],
 "spend": {"project": 1.23, "all": 4.56},
 "notice": "12:03  T-012 te espera",
 "auto": {"resume": true, "held": [{"name": "Anthropic", "until": 1764310000, "tickets": ["T-012"], "maestro": false}],
          "pilot": false,
          "limits": {"agents": 2, "agents_chosen": false,
                     "engines": [{"id": "claude", "name": "Claude Code", "stop": 0.85, "chosen": false}]}},
 "artifacts": {"count": 42, "last": "A-003"},
 "pleno": {"active": true, "may_on": true, "max_hours": 24, "trail": true, "id": "P-20261211-1930-a1b2",
           "by": "humano", "start": 1764300000.0, "until": 1764314400.0, "objective": "…"},
 "todo": {"rev": "3be07c51a9d2", "updated": 1764300000.0, "note": "",
          "steps": [{"n": 1, "text": "Prueba el pago en el móvil (T-013)", "done": false, "done_by": "", "done_at": null}]},
 "batch": {"candidates": 3,
           "last": {"batch": "L-20261211-193000", "at": 1764300000.0, "failed": "T-019", "stopped": true,
                    "text": "Lote parado: 0 de 2 integrados. no entró T-019: …; no se intentaron T-018."}}}
```

`pleno` (2026-12-11): el poder pleno de este proyecto. `active` dice si está encendido; `id`, `by`, `start`,
`until` y `objective` solo van cuando lo está. `may_on` es `[pleno] phone_on` del perfil (apagada por defecto): `false` si este proyecto no deja encenderlo ni
alargarlo desde el teléfono (apagarlo, sí); `max_hours`, el tope; `trail`, si hay un resumen que leer. El tiempo
que queda no viaja (cambiaría cada segundo): el cliente lo cuenta desde `until`.

`todo` (2026-12-11): la lista «Te toca» (`orq pendientes`): lo que el Maestro dejó para que lo haga la persona.
`rev` cambia con cada cambio de la lista y es lo que `todo.mark` devuelve. Sin lista, `steps` vacío. Si el
archivo no se puede leer, `steps` vacío y `note` dice por qué.

`batch` (2026-12-11): `candidates`, cuántos tickets podría mirar «Integrar todos» (los de implementación que
esperan a la persona con su commit entregado y sin integración pedida); el cliente ofrece el botón desde 2 y el
plan dice el resto. `last`, cómo acabó el último lote de las últimas 24 h (`lotes/<id>.fin.json`, que escribe
`lote.close`), o `null`; `stopped` es `true` si algún ticket no entró, y `failed`, el primero que no entró.

Un orq anterior no manda `pleno`, `todo` ni `batch`, y no conoce sus órdenes: el cliente no enseña esas
secciones.

`artifacts` no es el índice: es una marca que cambia cuando el índice cambia (cuántos archivos entregaron los
tickets más cuántos artefactos publicó el Maestro, y el id del último). Un cliente que tiene el índice abierto lo
vuelve a pedir con `artifact.list` cuando la marca cambia. Un orq anterior no la manda.

`auto.limits` son los valores que orq obedece ahora en esta sesión (lo elegido con `limits.set` o, si no, el
perfil); `agents_chosen` y `chosen` dicen si los eligió la sesión. `engines` lista solo los motores con cuota
que este ordenador tiene instalados (los que encuentra `orq doctor`: su CLI en el PATH); ollama no tiene cuota
y no sale. Un orq anterior no manda `limits`: la app no enseña esos ajustes.

`maestro` es `null` si la sesión no tiene Maestro. `conversation.events` van en orden de tiempo, sin
repetir, con la misma forma que los de `ev`: los últimos 120 eventos de la transcripción guardada y, delante,
lo que falte de los últimos 60 mensajes de la conversación (lo que va al chat, abajo: también los artefactos
publicados y los turnos fallidos; las líneas `[registro]`, los resúmenes de relevo y el «Listo» de una apertura
no cuentan). Si los 120 últimos empiezan dentro de un relevo o de una apertura, va también el `user` de orq que
lo pidió. No hay campo nuevo: un cliente anterior recibe solo algunos eventos más. Si la foto pasa de 400 000
bytes se quitan primero los resúmenes de relevo y los «Listo» de apertura, luego lo demás que no son mensajes,
los más antiguos antes, y solo al final mensajes. Lo mismo vale para `conversation`. Con mucha transcripción por
leer, la foto puede llegar un momento después de pedirla (y después del `result` de la orden `snapshot`). En `decisions`, `kind` es `"decision"`
(una pregunta del Maestro) o `"permiso"` (un agente está parado hasta que se conteste; sus opciones son las
de `core/permissions.py`), y `created` es cuándo se preguntó. Una de `"permiso"` lleva además `expires`
(segundos epoch): cuándo deja de esperarla su agente. `artifacts` son los artefactos que la pregunta
pide leer (`orq decision ask --artefacto`): con su `id` y su `name` se abren con `file.get`.

**`state`**: como `snapshot` pero solo con las claves que cambiaron, de entre `maestro`, `tickets`,
`fleet`, `decisions`, `quota`, `spend`, `notice`, `auto`, `artifacts`, `pleno`, `todo` y `batch`. Cada clave presente **sustituye** entera a la que
tenía el cliente. Como mucho cada 2 s.

**`ev`**: un evento en vivo, `{"t":"ev","ev":{"ts","agent_id","kind","summary","parent","data"}}`. Es el
`Ev` de `orq` tal cual. `agent_id` es `"maestro"` para el Maestro y `"orq"` para las notas de `orq`
(`kind: "status"` con `data.orq: true`). Los `text_delta` seguidos de un mismo agente llegan unidos en
uno. Solo se envían mientras alguien mira la sesión. Cuando el Maestro publica un artefacto, una nota de `orq`
lo dice con `data.artifact`: `{"id", "title", "version", "name"}` (queda igual en el historial de la
conversación); el cliente la hace tocable para abrirlo.

Tipos de evento (`kind`): `init`, `status`, `text_delta`, `text`, `thinking`, `tool_start`
(`data`: `id`, `name`, `input`), `tool_end` (`id`, `name`, `is_error`, `output`), `subagent_start`,
`subagent_progress`, `subagent_end`, `permission_denied`, `rate_limit`, `retry`, `usage`, `result`
(`ok`, `text`), `error`, `stderr`, `exit`, `user` (`text`: lo que dijo la persona).

**`conversation`**: `{"t":"conversation","id","title","events":[…]}`, cuando la conversación abierta
pasa a ser otra.

**Qué enseña el cliente de la conversación** (`relay/web/actividad.js`; no viaja ningún campo nuevo). En el
chat, los `user` sin `data.internal`, los `text` del Maestro (sin `parent`), la nota con `data.artifact` y
los finales de turno fallidos (`result` o `exit` con `ok: false`, `error`). Todo lo demás va a «Actividad»:
herramientas y subagentes, los `user` con `data.internal` (avisos de orq y, si el texto empieza por
`[mensaje de `, de otras sesiones), el resumen que el Maestro escribe tras un `user` con
`internal: "relevo"`, las notas `status` de orq y los reintentos. Una línea de un `text` del Maestro que
empieza por `[registro]` (`REGISTRO` en `core/maestro.py`; dentro de un bloque de código no cuenta) es su
registro: se quita del chat y se lee en «Actividad». Un cliente anterior enseña esas líneas como texto.

Una foto (`snapshot`) de la conversación que el cliente ya tiene se **suma** a lo que tenía (la foto trae
solo una parte de la transcripción guardada, que no guarda todos los tipos): no borra nada de lo que la
persona está leyendo, tampoco si llega sin eventos. Lo que solo se vio en vivo queda detrás de lo que trae la
foto con su misma hora. El texto que el Maestro está escribiendo (`text_delta`) se conserva, salvo que cambie
la conversación, el Maestro ya no esté ocupado o la foto traiga un `text` o `result` suyo posterior. La nota de
un artefacto es la misma por su `id` y su `version` (la que llega en vivo y la guardada tienen horas
distintas). Al pasar de 400 eventos, el cliente quita primero lo que responde a orq (resúmenes de relevo y
«Listo» de apertura) y luego lo que no son mensajes.

**`result`**: la respuesta a una orden.

**`notice`** (sobre con `"as": "notice"` y su `id` fuera):
`{"t":"notice","id":"…","event":"awaiting"|"escalated"|"failed"|"done"|"decision"|"reply"|"quota"|"resumed"|"artifact","title":"…","text":"…","ticket":"T-012","group":"T-012","level":"urgente"|"normal"}`.
`title` y `text` vienen escritos para una persona (`src/orq/core/notices.py`): sin rutas, comandos ni etiquetas de
motor. `group` es lo que el aviso sustituye en el teléfono (un ticket tiene un solo aviso, que cambia) y `level` dice
si suena (`urgente`: un permiso, un fallo, un atasco) o llega en silencio (`normal`). Un ordenador anterior no manda
ninguno de los dos: entonces cada aviso va aparte y suena, como antes. Uno de una decisión añade
`"decision":"D-012","answers":["Permitir","Rechazar"],"free":false` (§7, contestar desde el aviso).
Algo espera a la persona: un ticket (`ticket` dice cuál), una pregunta (`decision`), o el Maestro acabó
de contestar a lo que se le dijo desde el teléfono cuando ya nadie miraba (`reply`; las líneas
`[registro]` no cuentan: un turno sin nada para la persona (solo registro, el «Listo» de una apertura, un
resumen de relevo o una compactación) no avisa y la respuesta sigue pendiente; uno fallido avisa igual).
`done`: un ticket
terminó solo. `quota`: la cuota de una cuenta cortó el trabajo (el texto dice a qué hora vuelve y qué
quedó en pausa); `resumed`: volvió y el trabajo siguió por su cuenta. `artifact`: el Maestro (o la persona)
publicó un artefacto; añade `"artifact":"A-003","name":"maestro/A-003/plan.md"` para abrirlo. Un cliente trata
un `event` que no conoce como un aviso genérico.

### Formas

Resumen de ticket (en `snapshot.tickets`, los abiertos y los 20 últimos cerrados):

```json
{"id": "T-012", "kind": "implement", "title": "…", "state": "AWAITING_HUMAN", "label": "TE ESPERA",
 "needs_human": true, "active": false, "closed": false, "round": 1,
 "author": {"label": "agy:gemini-3.8-flash", "model": "gemini-3.8-flash", "effort": null, "lab": "google", "lab_name": "Google"},
 "reviewers": [{"label": "claude:haiku", "model": "haiku", "effort": null, "lab": "anthropic", "lab_name": "Anthropic"}],
 "same_lab_audit": false, "cost": 0.12, "files": 3, "merged": null, "merge_requested": false,
 "note": "aprobado por el revisor", "updated": 1764300000.0}
```

`same_lab_audit` es `true` en una auditoría del mismo laboratorio (`orq ticket new --mismo-laboratorio`): NO es
independiente y su veredicto no cuenta como aprobación. La línea `independence` de cada revisión de `ticket.get`
lo dice con palabras. Un cliente que no conoce el campo lo ignora.
En el cliente, un `APPROVE` de un ticket marcado no se enseña nunca como aprobación: el titular del ticket, las
rondas de su revisión, el informe del revisor y la franja de «Te esperan» dicen, en tono de aviso, «Auditoría NO
independiente (mismo laboratorio): no cuenta como aprobación». Sin veredicto todavía, o con otro veredicto, cada
vista dice su causa de siempre y la marca va aparte. Ausente vale `false`.

Un ticket en cola que va después de otro (`--despues-de`) y aún lo espera dice `"note": "espera a T-001"` en lugar de
su última nota, y `"waiting_for": {"kind": "after", "label": "Espera a T-001", "action": ""}`. No pide nada a la
persona (`needs_human` es `false`).

`wait` va en todos los resúmenes, en cualquier estado: `null` o `{"kind": "seat", "text": "Espera plaza: …",
"since": 1764300000.0}`, lo que retiene ahora al ticket y desde cuándo. `kind` es `seat` (plaza), `card`
(tarjeta gráfica), `quota` (cuota), `disk` (disco), `lock` (cerrojo), `batch` (su turno en un lote) o `after`
(otro ticket); `since` puede ser `null`. Cuando hay `wait`, `waiting_for` añade además `reason` (su `kind`),
`why` y `since`; en pausa por cuota no, y ahí `waiting_for` sigue siendo la oferta de otro laboratorio o
`null`. `waiting_for.kind` es `"unverified"` (`action: "decide"`) cuando un revisor pide cambios con
hallazgos graves sin ninguna cita verificada.

`batch` (2026-12-11), solo en los tickets de un lote que no ha terminado: `{"id": "L-…", "pos": 2, "total": 3,
"running": false, "wait": "antes va T-019"}`. `running`: se está integrando ahora; `wait`: por qué espera su turno.

Plan de «Integrar todos» (`batch.plan`, y `plan` en el rechazo de `batch.run`):

```json
{"target": "main", "problem": "", "rehearsed": true, "publishes": false, "ahead": ["T-011"], "left_total": 1,
 "places": [{"id": "T-019", "title": "…", "reason": "el primero que llegó a esperarte; no depende de ningún otro", "commit": "<sha>"}],
 "left": [{"id": "T-020", "title": "…", "reason": "no entra limpio después de T-019: …", "files": ["src/…"], "clashes_with": ["T-019"]}]}
```

`publishes`: si después de cada uno se publica la rama (`[integrate] push`), como lo dice la terminal; `places` va
entero (si se recortara, nunca se podría confirmar), `left` lista como mucho 60 y `left_total` dice cuántos son.
`problem` no vacío: no hay plan (y dice por qué). `ahead`: los ya pedidos antes, que van primero. `places`, en el
orden en que se integrarán, con por qué va ahí; `left`, los que se quedan fuera y por qué. `rehearsed` es
`false` si el git del ordenador no permite ensayar la fusión: el orden va entonces por dependencias y llegada.

Ticket entero (`ticket.get`): lo anterior más

```json
{"brief": "…", "criteria": ["…"], "gates": ["tests"], "locks": ["unity"],
 "history": [{"ts": 1764300000.0, "state": "REVIEW", "label": "REVISION", "by": "orq", "note": "…"}],
 "verdicts": [ {…tal como los guarda orq…} ],
 "summary": "…",
 "runs": [{"role": "autor", "model": "…", "lab": "google", "lab_name": "Google", "turns": 12, "cost": 0.1,
           "started": 1764300000.0, "ended": 1764300300.0, "ok": true}],
 "files": [{"name": "informe.md", "type": "text", "bytes": 5120, "attachment": false}],
 "actions": ["approve", "integrate", "requeue", "cancel"]}
```

`actions` lo calcula el ordenador según el estado: el cliente no repite esas reglas. `files[].type` es
`text`, `image`, `video`, `audio`, `pdf` u `other`; `files[].name` es la ruta dentro de las entregas
(`T-012-autor-r0.md`, `T-012-adjuntos/captura.png`) y es lo que se le pasa a `file.get`.

Fila del índice (`artifact.list`):

```json
{"name": "maestro/A-003/plan.md", "file": "plan.md", "title": "Plan de implementación", "type": "text",
 "bytes": 18000, "at": 1764300000.0, "version": 1, "attachment": false,
 "origin": {"kind": "maestro", "id": "A-003", "title": "Plan de implementación", "by": "maestro",
            "note": "confírmame si seguimos", "main": true}}
{"name": "T-012-adjuntos/captura.png", "file": "captura.png", "title": "captura.png", "type": "image",
 "bytes": 5120, "at": 1764290000.0, "version": 0, "attachment": true,
 "origin": {"kind": "ticket", "id": "T-012", "title": "Calendario sin reservas dobles"}}
```

`name` es lo que se le pasa a `file.get` (con `artifact` = `origin.id` si `origin.kind` es `"maestro"`, con
`ticket` si es `"ticket"`). `title` es el del artefacto, o el nombre del informe (`Informe del autor · ronda 0`)
o del archivo para un ticket. `version` es 0 en lo de los tickets; `attachment`, si es un adjunto (de un ticket)
o un archivo secundario de un artefacto (el principal lleva `origin.main`). `at` es la fecha del archivo o la
de la publicación; `by`, `"maestro"` o `"humano"`. `origin.note` (la nota de quien publicó, hasta 600 caracteres) va solo en la fila
principal (`origin.main`), no repetida en cada archivo. Las páginas de una misma lectura salen de un índice que el
ordenador guarda unos segundos (`INDEX_KEEP_S`), no de recorrer el disco cada vez.

Agente (en `snapshot.fleet`):

```json
{"id": "T-012-autor-120301-4", "number": "1", "role": "autor", "engine": "agy", "model": "gemini-3.8-flash",
 "effort": null, "lab": "google", "lab_name": "Google", "ticket": "T-012", "parent": null,
 "state": "HERRAMIENTA", "activity": "Edit src/calc.py", "live": true, "conversation": false,
 "started": 1764300000.0, "ended": null, "turns": 3, "cost": 0.04,
 "tokens_in": 52000, "tokens_out": 3100, "context": 0.26, "tools": 14, "error": "", "loop": null}
```

El Maestro es el agente con `"conversation": true`. `state` es el que enseña `orq`
(`fleet.AgentView.shown_state`), en español. `loop` es `{"times": 7, "call": "Bash: npm test"}` si el agente,
aún en marcha, repite la misma llamada (`[limits] loop_warn_at`); `null` si no. `state` vale entonces
`DA VUELTAS` mientras usa una herramienta o piensa, salvo que espere un cerrojo o lleve mucho en silencio.

## 6. Archivos (entregas y artefactos)

- El cliente pide `file.get`; con la `key` de la respuesta hace `GET /f/<sid>/<key>` (cookie de §4),
  lo abre con la clave de la casa y lo enseña desde memoria (`Blob`) con el `mime` de la respuesta.
  `mime` es uno de: `text/plain; charset=utf-8`, `image/png`, `image/jpeg`, `image/gif`, `image/webp`,
  `video/mp4`, `video/webm`, `audio/mpeg`, `audio/wav`, `audio/ogg`, `application/pdf`,
  `application/octet-stream`. El ordenador da como `text/plain` todo lo que sea texto (`.md`, `.json`,
  `.diff`, `.html`, `.svg`…): el cliente nunca enseña HTML ni SVG como tal, y lo que no es de esa lista
  solo se ofrece para guardar.
- **Formato cifrado.** `"ORQF2\n"` (6 bytes) + sal (16 bytes al azar) + trozos. La clave es la de §2 con
  esa sal. Cada trozo es `AES-256-GCM(texto) || etiqueta`, con nonce = `uint32(1 si es el último, 0 si
  no) || uint64(índice desde 0)` (big-endian). Todos los trozos llevan 1 048 576 bytes de texto salvo el
  último, que lleva entre 0 y 1 048 576. Un archivo cuyo último trozo no dice ser el último está cortado.
- El cliente abre en memoria archivos de hasta 256 MB; para más, dice que se vea en el ordenador.
- El relé guarda cada archivo en disco y lo borra por antigüedad de uso cuando la caché pasa de su
  tope (`ORQ_RELAY_CACHE_GB`, 5 por defecto).
- Toda respuesta de `/f/` es `application/octet-stream` con `Content-Disposition: attachment`,
  `Content-Security-Policy: sandbox; default-src 'none'`, `X-Content-Type-Options: nosniff` y
  `Cache-Control: private, max-age=31536000, immutable`.

## 7. Avisos

- `GET /push/key` → `{"key":"<clave pública VAPID>"}`. `POST /push/subscribe` con el JSON de
  `PushSubscription` (`endpoint`, `keys`) lo guarda para ese dispositivo. `POST /push/unsubscribe`.
  Solo se aceptan servicios de aviso conocidos: `fcm.googleapis.com`,
  `updates.push.services.mozilla.com`, `*.push.apple.com` y `*.notify.windows.com`.
- Ante un sobre `notice`, el relé manda a cada suscripción un *push* **sin contenido**, firmado con
  VAPID (JWT ES256). Por los servidores del navegador no pasa nada.
- `GET /notices` → `{"notices":[{"id","sid","at","k","c"}]}`: los sobres pendientes de ese dispositivo,
  que quedan marcados como entregados. Con `?wait=<segundos>` (hasta 50) la respuesta espera a que
  haya alguno: así escucha la app de Android sin servicios de terceros.
- El *service worker* del cliente (o el servicio de la app) abre cada sobre con la clave de la casa y
  enseña el aviso. Si no puede abrirlo, enseña «orq: algo te espera». Tocar uno abre
  `/#ticket=<sid>/<id>`.

### Contestar desde el aviso: `POST /order`

Un aviso de una decisión trae `decision` (`D-012`), `answers` (las respuestas que se ofrecen) y `free`
(si vale un texto propio). La app de Android pone botones: los de un permiso son «Permitir» y
«Rechazar» («Permitir siempre» queda en la app, donde se lee la regla); una pregunta del Maestro tiene
«Responder», con un campo y sus opciones como sugerencias. Los botones solo se pulsan con el teléfono
desbloqueado: con la pantalla bloqueada se ve el aviso público, sin botones, y desde Android 12 el
sistema además pide desbloquear.

El botón manda un `decision.answer` firmado y cerrado como cualquier orden (§5), sin WebSocket:

```
POST /order    Authorization: Bearer <D>.<A>.<pass>   (o <D>.<A> con la puerta apagada)
{"sid": "…", "n": …, "body": "<sobre>", "sig": "…"}
→ 200 {"ok": true, "reply": "<el primer sobre del ordenador para ese dispositivo, como lo reenvía el relé>" | null}
```

- La puerta es la misma que la del socket: sin un `pass` vigente, `401 {"error":"door"}`. La app guarda
  el último `pass` que recibió el cliente (`keepPass`, §11) y, sin él, el aviso dice que hay que abrir la
  app.
- El relé la pasa al ordenador igual que una del socket y espera hasta 20 s el primer sobre que el
  ordenador mande a ese dispositivo (no a todos, ni una foto ni un aviso). No puede leerlo: la app lo
  abre y solo lo cree si es el `result` de su mismo `n`. `null`: enviada, sin respuesta a tiempo.
- `503` sin ordenador; `404` si la sesión no es de ese teléfono; `429` si ya espera otra suya.

## 8. Voz

`POST /voice` (cookie), cuerpo: el audio grabado, con su `Content-Type` (`audio/webm`, `audio/ogg`,
`audio/mp4`). Máximo 25 MB. El relé lo pasa a `ORQ_VOICE_URL` (el servidor de whisper.cpp:
`POST <url>/inference`, multipart con `file`, `language=es`, `response_format=json`).

- `200 {"ok":true,"text":"…","ms":1840}`
- `503 {"ok":false,"error":"La voz no está disponible ahora."}` si no hay servicio de voz o no responde.

`welcome.voice` dice si hay servicio. Sin él, el cliente usa el reconocimiento del navegador si existe.

**La voz es la única excepción al cifrado de extremo a extremo**: quien la pasa a texto es el servidor
de la persona, así que el relé ve ese audio y ese texto mientras los procesa. No los guarda. El
cliente lo dice junto al micrófono, y el dictado del teclado sigue ahí para quien no lo quiera.

## 9. Configuración

Relé (variables de entorno):

| Variable | Qué es |
| --- | --- |
| `ORQ_RELAY_TOKEN` | Obligatoria. La del ordenador |
| `ORQ_RELAY_PORT` | Puerto (8000) |
| `ORQ_RELAY_DATA` | Carpeta de datos (`/data`) |
| `ORQ_RELAY_URL` | Su URL pública, para comprobar `Origin`, firmar VAPID y como identidad de la puerta |
| `ORQ_RELAY_HOME` | Nombre cuya dirección es la IP pública de la casa. Si está, solo atiende a esa IP y a redes privadas |
| `ORQ_RELAY_PROXY` | El gateway de delante (nombre, IP o red): solo a él se le cree `X-Real-IP`. Sin ella, la cabecera se ignora |
| `ORQ_RELAY_DOOR` | `on` (por defecto) u `off`: la puerta de §10 |
| `ORQ_RELAY_DOOR_HOURS` | Cuánto vale haber pasado la puerta (12) |
| `ORQ_RELAY_CACHE_GB` | Tope de la caché de archivos (5) |
| `ORQ_VOICE_URL` | URL del servidor de voz; vacía: sin voz |
| `ORQ_RELAY_WAKE` | `on` u `off` (por defecto): encender el ordenador desde el teléfono. El relé deja la petición en `<datos>/wake/<pc>.json` y el servicio `wake` (`bun src/wake.ts`, con la red del host) manda el paquete mágico tres veces al broadcast de la casa y a `255.255.255.255`, puerto 9. Una petición de más de 2 min se descarta |

Ordenador (`config.toml` general de `orq`):

```toml
[rc]
url = "https://orq.ejemplo.net"
token = "…"
name = "PC de escritorio"
projects = ["C:/Users/tu-usuario/proyectos"]    # dónde busca y crea proyectos project.list / project.new
```

Los dispositivos emparejados, con su clave, están en `rc/devices.json` dentro de la carpeta de datos
de `orq`; ahí está también el identificador del ordenador. La clave de la casa, en `rc/keys.json`.

Un fallo de lectura del libro de teléfonos o de la clave de la casa nunca los sobrescribe, y un archivo
ilegible se aparta como `<nombre>.roto-<fecha>` antes de empezar uno nuevo (hay que reiniciar `orq rc` y
volver a emparejar). Una sesión en marcha que ve cambiada la clave de la casa y no puede leerla no manda
nada hasta leerla (el cambio puede ser una revocación), y entonces manda una foto entera. Si ni siquiera
puede mirar la fecha del archivo, lo lee: un fallo al mirarlo no cuenta como «sin cambios». Cuando la clave
cambia, la sesión vuelve a declarar los teléfonos, y lo repite si el relé no la atiende.

## 10. La puerta

Tener `A` no basta para entrar: hay que probar que quien entra tiene el teléfono en la mano y su
huella (o el bloqueo del dispositivo). La prueba es una firma con una clave que vive en el hardware
del teléfono y no se puede copiar, así que una copia del perfil del navegador no sirve.

Tras un `hello` válido sin `pass` vigente, el relé manda:

```json
{"t": "door", "challenge": "<43 caracteres base64url>", "rp": "orq.ejemplo.net", "origin": "https://orq.ejemplo.net",
 "registered": [{"id": "<identificador de la clave>", "kind": "webauthn"}], "may_register": false}
```

`may_register` es `true` cuando ese dispositivo no tiene ninguna clave de puerta y se emparejó hace
menos de 10 minutos. Un dispositivo sin clave al que se le pasó ese plazo ya no entra: se empareja de
nuevo. El cliente contesta, en menos de 120 s, con una de estas dos tramas:

```json
{"t": "door", "register": {"kind": "webauthn", "id": "…", "alg": -7, "spki": "<clave pública, DER en base64url>",
                           "auth_data": "<base64url>", "client_data": "<base64url>"}}
{"t": "door", "assert":   {"kind": "webauthn", "id": "…", "auth_data": "<base64url>", "client_data": "<base64url>",
                           "sig": "<base64url>"}}
```

**`webauthn`** (el navegador). Registro: `navigator.credentials.create` con `rp.id = rp`,
`challenge`, `user.id` = los bytes de `dev`, `pubKeyCredParams` ES256 (`-7`) y RS256 (`-257`),
`authenticatorSelection: {authenticatorAttachment: "platform", userVerification: "required",
residentKey: "discouraged"}` y `attestation: "none"`; el cliente manda `getPublicKey()`,
`getAuthenticatorData()` y `clientDataJSON`. Entrada: `navigator.credentials.get` con
`allowCredentials` = `registered` y `userVerification: "required"`. El relé comprueba, en las dos:
`clientDataJSON.type` (`webauthn.create` o `webauthn.get`), que su `challenge` es el que dio y su
`origin` el propio; que los 32 primeros bytes de `auth_data` son `SHA-256(rp)`; y que las banderas
dicen presencia y verificación del usuario (`0x01` y `0x04`). En la entrada, además, la firma de
`auth_data || SHA-256(client_data)` con la clave guardada (ES256 llega en DER).

**`app`** (la app de Android, que no tiene WebAuthn en su vista web). La clave es un par P-256 del
almacén de claves de Android, que solo firma tras la huella o el bloqueo del dispositivo:

```json
{"t": "door", "register": {"kind": "app", "id": "<16 hexadecimales al azar>", "spki": "<DER en base64url>", "sig": "<DER en base64url>"}}
{"t": "door", "assert":   {"kind": "app", "id": "…", "sig": "<DER en base64url>"}}
```

`sig` es ECDSA con SHA-256 sobre `"orq-door-1\n" + ("register" o "assert") + "\n" + rp + "\n" + challenge`.

Si la prueba vale, el relé manda `welcome` con un `pass` nuevo, que vale `ORQ_RELAY_DOOR_HOURS`. Si
no, `{"t":"error","code":"door",…}`, cierre, y cuenta como intento fallido (§12). Un reto vale una vez.
El ordenador no interviene en la puerta: la guarda el relé.

### La huella antes de una orden (2026-12-11)

Antes de `pleno.on` (encender o alargar el poder pleno), el cliente pide la huella con la **misma clave de la
puerta**: un reto de 32 bytes al azar que genera él mismo, firmado con `door("assert")` en la app o con
`navigator.credentials.get` (`userVerification: "required"`, y la bandera `0x04` comprobada) en el navegador
(`relay/web/door.js`, `presence`). Sin huella confirmada no manda la orden.

Esa comprobación ocurre **solo en el teléfono**. Con este protocolo nadie más puede verificarla: el relé solo
pide la puerta al entrar (`hello`) y no lee las órdenes (van cifradas de extremo a extremo), y el ordenador no
tiene las claves públicas de la puerta. Protege de un toque sin querer y de un teléfono desbloqueado en otras
manos con la app abierta; no protege de un cliente modificado que tenga `K` y `E`, que podría mandar
`pleno.on` sin pedirla. Hacer que el ordenador la verifique pediría llevarle las claves de la puerta y una
firma por orden: un cambio de protocolo, no de cliente. Por eso viene apagado: hasta que la persona pone
`[pleno] phone_on = true` en el perfil (solo ella puede), el teléfono no enciende ni alarga (apagar y leer el
resumen, siempre). Lo que sí ve el ordenador es qué teléfono lo pidió: va al rastro, al resumen y a un aviso.

## 11. La app de Android

La app es una envoltura nativa mínima (Java, sin bibliotecas) alrededor del mismo cliente de
`relay/web/`, que viaja **dentro del APK**. Abre `https://<relé>/` en su vista web, pero sirve desde el
APK los archivos del cliente; al relé solo llegan `/ws`, `/session`, `/f/`, `/voice`, `/key`,
`/notices`, `/app/` y `/health`. Así el origen, las cookies y el cifrado son los mismos que en el
navegador, y el código que maneja las claves no lo puede cambiar el relé.

**Reparto.** `GET /app/version` → `{"ok":true,"code":3,"name":"0.3.0","bytes":…,"sha256":"…","at":…}`
(o `404`). `GET /app/orq.apk` → el APK (`application/vnd.android.package-archive`, como descarga).
`GET /.well-known/assetlinks.json` → la declaración de Android para que los enlaces de este relé abran
la app (`package` y `cert` de lo publicado). Las tres son públicas, salvo el filtro de casa.

**Emparejar.** El QR es el mismo. La página web, al abrirse con un `#pair=` en Android, ofrece
«Abrir en la app» además de emparejar el navegador; nunca empareja sin que la persona lo toque. El
botón lleva a `intent://<relé>/#Intent;scheme=https;package=tech.novaia.orq;S.pair=<D>.<base64url(S)>;end`.
La app guarda el origen del relé y carga `https://<relé>/#pair=…` en su vista.

**El puente.** Dentro de la app, el cliente tiene `window.OrqNative`. Los métodos devuelven enseguida;
lo que tarda contesta con un evento `orq-native` en `window`, cuyo `detail` lleva el `id` de la
petición.

| Método | Qué hace |
| --- | --- |
| `info()` | JSON: `{"app": true, "code": 3, "name": "0.3.0", "biometric": "strong"\|"weak"\|"none", "dictation": "device"\|"online"\|"none"}` (`dictation` desde la 0.5.0) |
| `door(id, mode, rp, challenge)` | `mode`: `register` o `assert`. Pide la huella y firma (§10). Evento: `{id, ok, kind: "app", key_id, spki, sig, error}` |
| `keep(dev, secret)` | Guarda `D` y `S` (base64url) cifrados con el almacén de claves, para el servicio de avisos |
| `forget()` | Borra lo guardado, la clave de la puerta y los datos de la vista |
| `notices(on)` | Enciende o apaga el servicio que escucha `GET /notices?wait=50` y enseña los avisos. `noticesOn()` dice cómo está |
| `save(id, name, mime)`, `saveChunk(id, base64)`, `saveEnd(id)` | Guarda un archivo ya abierto en Descargas y lo abre. Evento: `{id, ok, error}` |
| `open(url)` | Abre un enlace `https` fuera de la app |
| `keepPass(pass, until)` | Guarda (cerrado con el almacén de claves) el `pass` de la puerta, o `""` con la puerta apagada, para los botones de los avisos (§7) |
| `dictate(id)`, `dictateStop()`, `dictateCancel()` | Dictado con el reconocimiento de voz del teléfono (en el propio teléfono cuando `dictation` es `device`). Eventos con `kind: "dictation"` y el mismo `id`: `{state: "listening"}`, `{level}` (0–1), `{text}` mientras oye, y al final `{final: true, ok, text\|error}`. `dictateStop` termina y manda el texto; `dictateCancel` lo descarta |
| `capture(on)`, `captureOn()` | «Permitir capturas»: la app quita o vuelve a poner `FLAG_SECURE`. Apagado por defecto; «Olvidar» lo apaga. Una app anterior no tiene `captureOn` y el cliente no enseña el interruptor |

Con `OrqNative` presente, el cliente no registra el *service worker* ni pide avisos *push*, usa la
puerta `app` y, si `welcome.app.code` es mayor que el suyo, ofrece actualizar (`open` de
`/app/orq.apk`). La vista de la app no navega nunca fuera del origen del relé.

## 12. Límites

Pensados para que un robot o alguien que insiste no pueda ni adivinar ni tumbar el servicio. Responden
`429` con `Retry-After`. Una dirección IPv6 cuenta por su /64.

Una casa entera sale a internet por una sola dirección: el ordenador, todos sus teléfonos y los de la
VPN. Y detrás de una sola dirección de una operadora móvil hay miles de personas. Por eso **ningún
límite por dirección deja fuera a quien trae una credencial válida** (el token del ordenador, o el
`<D>.<A>` de un teléfono, en la cookie o en `Authorization`): los bloqueos y los cupos por dirección
solo cuentan para quien no la trae o la trae mal. Quien la trae gasta de un cupo propio, **por
dispositivo** (y uno para el ordenador), de modo que una credencial robada tampoco sirve para inundar.
Una credencial mala desde una dirección bloqueada o sin cupo sigue rechazada, y sigue contando como
intento fallido. Los fallos del ordenador y los de los teléfonos se cuentan aparte.

| Qué | Límite |
| --- | --- |
| Intentos fallidos (token, `A`, emparejamiento) | 10 por minuto. Al pasarse, bloqueo de 1 minuto; la segunda vez en una hora, 15 minutos; la tercera, 1 hora |
| Pruebas de puerta fallidas, **por dispositivo** | 5 seguidas: la puerta de ese dispositivo se cierra 15 minutos; otras 5 en el mismo día, 1 hora. Una prueba buena pone la cuenta a cero |
| Peticiones HTTP sin credencial válida, por dirección | 240 por minuto |
| Peticiones HTTP con credencial válida, **por dispositivo** | 240 por minuto |
| Peticiones del ordenador (con su token) | 6000 por minuto entre todas sus sesiones |
| `GET /app/orq.apk` | 6 por minuto: por dispositivo con credencial válida, por dirección sin ella. Y 4 descargas enviándose a la vez en todo el relé: la quinta recibe `429` con `Retry-After: 5`, sin gastar del cupo |
| Rutas del ordenador (`/pc/*`) | Con `ORQ_RELAY_PC_HOME` (misma forma que `ORQ_RELAY_HOME`) solo existen para la casa y las redes privadas: desde cualquier otra dirección responden como una ruta que no existe (`404` vacío), antes de mirar el token y sin contar intento fallido |
| `POST /voice`, **por dispositivo** | 20 por minuto, y 2 a la vez en todo el relé |
| Sockets sin `hello` | 8 por dirección y 128 en total; 3 s para decirlo. Con todos ocupados no se rechaza al que llega: cede su sitio otro (cierre `1013`). Si se llenan los de una dirección, el que más lleva esperando de ella; si se llenan los 128, el más antiguo de la dirección que más sitios ocupa, de modo que quien los llena desde muchas direcciones se echa sobre todo a sí mismo y el único socket de un teléfono es el último elegido. Un socket cuya petición de apertura trae una credencial válida (la cookie) ocupa sitio de su dispositivo (8), no de su dirección, y es el último en ceder |
| Sockets de teléfono | 8 por dispositivo y 256 en total. Si los 8 están ocupados y alguno solo espera en la puerta, cede ese (`error` `busy`); si todos han entrado, se rechaza al nuevo |
| Vida de un socket de teléfono | La del `pass` con el que entró: al caducar, el relé lo cierra con el código `4002`, sin trama `error`. El cliente reconecta, y su `hello` sin `pass` vigente recibe el reto de la puerta (§10) |
| Tramas de un socket | 100 tramas o 2 MB cada 10 s |
| Retos de puerta pendientes | 1 por socket, 120 s |

El gateway de delante añade los suyos (peticiones y conexiones por dirección), que cortan antes de
llegar al relé. Contra un ataque de volumen que sature la conexión de la casa no hay defensa en el
propio servidor: eso solo lo para un servicio de red delante del dominio.
