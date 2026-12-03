# orq-relay

El relé de `orq rc`: el proceso que deja manejar desde el teléfono una sesión de `orq` que corre en el
ordenador. El ordenador abre conexiones **salientes** hacia él (HTTP), el teléfono le habla por
WebSocket, y el relé reenvía **sobres cerrados**, guarda la última foto de cada sesión y las entregas ya
vistas, manda los avisos, reparte la app de Android y guarda la puerta. No decide nada del proyecto y,
desde la versión 2 del protocolo, tampoco puede leerlo: lo que el ordenador y el teléfono se dicen va
cifrado de extremo a extremo con claves que el relé nunca ve.

El contrato está en [`docs/protocolo-rc.md`](../docs/protocolo-rc.md) (versión 2; la 1 no se acepta: un
ordenador que la hable recibe `426`, un teléfono el error `version`); el porqué está en la propuesta
interna del proyecto, que no se publica.

Está hecho con **Bun 1.4.5 y cero paquetes de npm**: no hay `node_modules` ni paso de instalación. La
criptografía de la puerta es la de WebCrypto.

## Qué hay aquí

| Ruta | Qué es |
| --- | --- |
| `src/core.ts` | Lo que el relé sabe y decide: quién entra, emparejamientos, la puerta y sus pases, sesiones, a quién va cada sobre, avisos pendientes |
| `src/door.ts` | Comprobar una prueba de la puerta: WebAuthn (ES256 y RS256) y la clave de la app. Puro: bytes dentro, veredicto fuera |
| `src/limits.ts` | Las cuentas de §12: intentos fallidos con bloqueo creciente, cupos por dirección y por dispositivo, cierre de la puerta por dispositivo. Todo con memoria acotada |
| `src/http.ts` | Todas las rutas HTTP del protocolo, de `Request` a `Response`, y las cabeceras de seguridad |
| `src/files.ts` | La caché de entregas en disco (bytes opacos), con su tope |
| `src/apk.ts` | La app de Android que se reparte: guardarla comprobando su SHA-256, y lo que Android pide saber de ella |
| `src/push.ts` | Avisos *push* sin contenido, firmados con VAPID |
| `src/home.ts` | El filtro «solo casa y VPN» y a quién se le cree `X-Real-IP` |
| `src/ip.ts` | Leer direcciones IP y redes |
| `src/store.ts` | SQLite (`bun:sqlite`; `node:sqlite` en las pruebas con Node) y la migración desde la versión 1 |
| `src/config.ts` | Las variables de entorno |
| `src/server.ts` | El proceso: `Bun.serve`, los WebSocket y poco más. Es lo único que necesita Bun |
| `web/` | El cliente web, que el relé sirve en `/` |
| `test/` | Las pruebas |

## Qué ve y qué no ve el relé

**No ve** nada de lo que pasa en una sesión: ni la conversación, ni los tickets, ni los avisos, ni las
órdenes, ni el nombre del ordenador o del proyecto, ni el nombre, el tipo o el contenido de las
entregas. Todo eso son sobres (`{"t":"x","k":…,"c":…}`) y archivos cifrados que transporta y guarda
sin poder abrirlos. `POST /pc/send` rechaza cualquier mensaje que no sea un sobre (`400 sealed_only`),
y `PUT /pc/file` cualquier archivo que no empiece como empieza uno cifrado (`ORQF2`).

**Ve** identificadores de ordenador, sesión y dispositivo, el nombre que cada teléfono se pone al
emparejarse («Android · Chrome»), tamaños, horas y direcciones IP. De un sobre solo entiende `as`:
`snapshot` (lo guarda como última foto) y `notice` (lo guarda como aviso pendiente, sin repetir su `id`
opaco, y manda un *push* vacío).

**La voz es la excepción**: `POST /voice` recibe el audio y devuelve su texto, así que el relé (y el
servicio de voz) los ven mientras los procesan. No se guardan.

**El límite de la app web**: el cifrado protege de un relé que mira o guarda, no de uno que sirva un
cliente web modificado. Por eso existe la app de Android, que lleva el cliente dentro del APK.

## Variables

| Variable | Qué es |
| --- | --- |
| `ORQ_RELAY_TOKEN` | Obligatoria. El mismo valor que `[rc] token` en el ordenador. Sin espacios. **Que sean 32 bytes al azar** (`openssl rand -base64 32`): es lo único que guarda las rutas del ordenador. Con menos de 16 caracteres el relé no arranca; con menos de 32 arranca y lo avisa en el registro (sin escribir el token) |
| `ORQ_RELAY_PORT` | Puerto (8000) |
| `ORQ_RELAY_DATA` | Carpeta de datos (`/data`): `relay.db`, `files/` y `app/` |
| `ORQ_RELAY_URL` | La URL pública (`https://…`). Con ella se comprueba `Origin`, se firman los avisos y es la identidad de la puerta. **Obligatoria con la puerta encendida**: sin ella el relé no arranca y lo dice |
| `ORQ_RELAY_PROXY` | El gateway que tiene delante: su nombre de contenedor (por ejemplo `proxy`), una IP o una red (por ejemplo `10.10.0.0/16`). Solo a él se le cree `X-Real-IP`. Vacía: la cabecera se ignora y el cliente es quien conecta. **Detrás de un gateway hay que ponerla** |
| `ORQ_RELAY_HOME` | Nombre (o IP) cuya dirección es la IP pública de la casa. Si está, el relé solo atiende a esa IP (si es IPv6, a su /64), a `127.0.0.1` y a redes privadas; lo demás recibe `403 {"error":"home_only"}`, salvo `/health` |
| `ORQ_RELAY_PC_HOME` | Lo mismo que `ORQ_RELAY_HOME` (un nombre o una IP: la IP pública de la casa), pero solo para las rutas del ordenador, `/pc/*`. Si está, desde fuera de esa IP (su /64 si es IPv6), de `127.0.0.1` y de las redes privadas esas rutas **no existen**: `404` vacío, igual que una ruta inventada, antes de mirar el token y sin contar intento fallido. Vacía: se atienden desde cualquier red que el relé atienda |
| `ORQ_RELAY_DOOR` | `on` (por defecto) u `off`. Cualquier otro valor detiene el arranque: una errata no deja la puerta abierta |
| `ORQ_RELAY_DOOR_HOURS` | Cuánto vale haber pasado la puerta (12). Mayor que cero, admite decimales, como mucho 720 |
| `ORQ_RELAY_CACHE_GB` | Tope de la caché de entregas (5). Al pasarlo se borra lo que lleva más tiempo sin usarse |
| `ORQ_VOICE_URL` | URL del servidor de voz (whisper.cpp); vacía: sin voz. Con el servicio del compose, `http://orq-voz:8080` |

### Abrir el relé a internet

Para que los teléfonos entren desde cualquier red sin VPN, y el ordenador siga hablando solo desde casa:

```
ORQ_RELAY_HOME=
ORQ_RELAY_PC_HOME=casa.ejemplo.net
```

`ORQ_RELAY_HOME` vacía abre lo de los teléfonos (la página, `/ws`, `/session`, `/key`, `/notices`, `/f/`,
`/voice`, `/app/`), que queda guardado por la clave de cada teléfono, la puerta y los límites de más
abajo. `ORQ_RELAY_PC_HOME` lleva el nombre (o la IP) que antes iba en `ORQ_RELAY_HOME`: las rutas
`/pc/*`, que solo guarda el token, siguen existiendo solo para la IP pública de la casa y las redes
privadas (la VPN, la red de contenedores). Hace falta `ORQ_RELAY_PROXY`, como siempre detrás del
gateway: sin ella todo el mundo llegaría con la dirección privada del gateway y pasaría por «de casa».
Antes de abrir: la puerta encendida (`ORQ_RELAY_DOOR=on`), un token de 32 bytes al azar y los límites
del gateway anchos (véase «El gateway»).

## La puerta

Con `ORQ_RELAY_DOOR=on`, tener la clave del teléfono (`A`) no basta: tras un `hello` válido sin `pass`
vigente el relé manda un reto y el teléfono lo firma con una clave que vive en su hardware y pide la
huella o el bloqueo del dispositivo (WebAuthn en el navegador; el almacén de claves de Android en la
app). Una copia del perfil del navegador no sirve.

- **Registrar la clave** solo puede hacerlo un teléfono sin ninguna y que se emparejó **en este relé**
  hace menos de 10 minutos. Pasado ese plazo, o si el relé nunca lo vio emparejarse, se empareja de
  nuevo. Una clave por dispositivo.
- **Qué se comprueba** en cada prueba: el tipo, el reto y el origen de `clientDataJSON` (y que no
  venga de un marco de otro sitio), el `rpIdHash`, las banderas de presencia y de verificación, y la
  firma: ES256 llega en DER y se convierte a `r||s` de forma estricta (longitudes mínimas, sin bytes de
  sobra, sin ceros de relleno); RS256 es RSASSA-PKCS1-v1_5. De una clave pública solo se acepta P-256
  (punto sin comprimir y que esté en la curva) o RSA de 2048 a 8192 bits con exponente ≥ 65537.
- **El pase** son 32 bytes al azar; se guarda solo su SHA-256 con su caducidad, y como mucho 16 vivos
  por dispositivo. Se comprueba en `hello`, en `POST /session` y en la cookie (`<D>.<A>.<pass>`, cuya
  vida es lo que le quede al pase). Caducado o ajeno: `401 {"error":"door"}`. Un socket abierto
  tampoco lo sobrevive: cuando caduca el pase con el que entró, el relé lo cierra con el código `4002`
  y el teléfono, al reconectar, se encuentra el reto de la puerta.
- `GET /key` y `GET /notices` valen con solo `<D>.<A>` (cookie o `Authorization: Bearer`), porque lo
  que devuelven está cerrado.
- Las claves de puerta y los pases **mueren con su dispositivo** (al quitarlo el ordenador de su lista
  o al cambiarle la credencial).
- Con `ORQ_RELAY_DOOR=off` todo va como en la versión 1: `welcome` dice `"door":"off"`, no hay pase y
  la cookie es `<D>.<A>` durante un año.

**Borrar la carpeta de datos con la puerta encendida obliga a emparejar otra vez los teléfonos**: el
ordenador vuelve a declararlos, pero ya no tienen clave de puerta ni pueden registrar una.

## La app de Android

El ordenador la publica con `PUT /pc/app?code=…&name=…&package=…&cert=…&sha256=…` (hasta 64 MB). El
relé calcula el SHA-256 mientras la recibe y solo la da por buena si es el anunciado, empieza como un
APK y su `code` no baja (`409 downgrade` si baja). Se guarda en `app/<sha256>.apk` y nunca hay más de
una. Se reparte, sin credenciales, en:

- `GET /app/version` → `{"ok":true,"code","name","bytes","sha256","at"}`
- `GET /app/orq.apk` → el archivo, como descarga (`Range` y `ETag` incluidos; 6 por minuto y dirección)
- `GET /.well-known/assetlinks.json` → la declaración con la que Android abre en la app los enlaces de
  este relé

Las tres responden `404` mientras no haya nada publicado. `welcome.app` dice la versión publicada.

## Límites

Los de §12 del protocolo. Todos responden `429` con `Retry-After`, y todos tienen la memoria acotada
(10 000 direcciones por tabla; al llenarse se olvida primero lo que menos importa y nunca a quien está
bloqueado; una tabla llena de lo que no se puede olvidar no se vuelve a recorrer hasta pasado un
segundo, para que un barrido desde todo internet no pague un recorrido por cada dirección nueva).

| Qué | Límite |
| --- | --- |
| Intentos fallidos (token, `A`, emparejamiento), por dirección | 10 por minuto. Bloqueo de 1 minuto; el siguiente en menos de una hora, 15 minutos; desde el tercero, 1 hora |
| Pruebas de puerta fallidas, por dispositivo | 5 seguidas: 15 minutos; otras 5 en el mismo día, 1 hora. Una buena pone la cuenta a cero |
| Peticiones HTTP sin credencial válida, por dirección | 240 por minuto |
| Peticiones HTTP con credencial válida (`<D>.<A>` en la cookie o en `Authorization`), por dispositivo | 240 por minuto |
| Peticiones del ordenador, con su token | 6000 por minuto entre todas sus sesiones |
| `GET /app/orq.apk` | 6 por minuto: por dispositivo con credencial válida, por dirección sin ella. Y 4 descargas enviándose a la vez en todo el relé (la quinta: `429`, `Retry-After: 5`, sin gastar cupo); el sitio se libera al acabar, fallar o colgar el cliente |
| `/pc/*` | Con `ORQ_RELAY_PC_HOME`, solo desde casa y redes privadas; desde fuera, `404` vacío sin mirar el token |
| `POST /voice` | 20 por minuto y dispositivo, y 2 a la vez en todo el relé |
| Sockets sin `hello` | 8 por dirección y 128 en total; 3 s para decirlo. Llenos, nunca se rechaza al que llega: cede otro (`1013`). Los de una dirección, su más antiguo; los 128, el más antiguo de la dirección que más ocupa. Con la cookie válida en la petición de apertura el sitio es del dispositivo (8), y es el último en ceder |
| Sockets de teléfono | 8 por dispositivo (contando los que esperan en la puerta) y 256 en total. Llenos, cede el más antiguo de los que solo esperan en la puerta; si todos han entrado, se rechaza al nuevo |
| Vida de un socket de teléfono | La del pase con el que entró; al caducar, cierre `4002` |
| Tramas de un socket | 100 tramas o 2 MB cada 10 s |
| Retos de puerta | 1 por socket, 120 s |
| `GET /notices?wait=` abiertos | 2 por dispositivo y 256 en total; 50 s como mucho |

Una casa entera sale por una sola dirección, y detrás de una sola dirección de una operadora móvil hay
miles de personas, así que **ningún límite por dirección deja fuera a quien trae una credencial
válida**: la credencial se mira primero (una comparación en tiempo constante, que no cuenta ni rechaza
nada por sí misma), y los bloqueos y cupos por dirección solo se aplican a quien no la trae o la trae
mal. Quien la trae gasta del cupo de su dispositivo, así que una credencial robada tampoco sirve para
inundar. Una credencial mala desde una dirección bloqueada o sin cupo sigue rechazada y sigue contando
como intento fallido. Los fallos del ordenador y los de los teléfonos se cuentan aparte, y las
peticiones autenticadas del ordenador gastan solo de su propio cupo. Una IPv6 cuenta por su /64. Una
ruta que no existe responde `404` sin cuerpo, y ninguna respuesta dice qué programa la sirve.

Lo que el relé no puede arreglar: los límites **del gateway** (`limit_req`, `limit_conn`) son por
dirección y no ven credenciales, así que ahí un abuso desde la misma dirección (la casa, o la de una
operadora) sí puede dejar fuera a un teléfono legítimo. Tienen que ser anchos (véase abajo). Y un
teléfono que aún no tiene credencial que enseñar (el primer emparejamiento, o la carga de la página sin
cookie y sin el *service worker*) gasta del cupo de su dirección, como cualquiera.

## Ponerlo en marcha en tu servidor

```sh
cd relay
cp .env.example .env        # y rellenar ORQ_RELAY_TOKEN y ORQ_RELAY_URL
mkdir -p data               # ver la nota de permisos
docker compose up -d --build
docker compose logs -f relay
```

- **Permisos de `data/`.** El contenedor no corre como root sino como el usuario `bun` de la imagen.
  La carpeta `./data` del host tiene que ser suya: `docker run --rm oven/bun:1.4.5-slim id bun` dice
  su número (en la imagen oficial, 1000) y `sudo chown 1000:1000 data` lo arregla. Si no puede escribir,
  el relé se detiene al arrancar y lo dice en el registro.
- **Red.** No publica puertos. El gateway de delante lo alcanza como `orq-relay:8000` por `edge-net`,
  una red de Docker externa que ya tiene que existir (si la del gateway se llama de otra forma, se da su
  nombre con `ORQ_EDGE_NET` en `.env`),
  con HTTP/1.1, sin búfer, pasando `Upgrade`/`Connection` en `/ws` y la dirección real del cliente en
  `X-Real-IP`.
- **A quién se le cree `X-Real-IP`.** `edge-net` puede compartirla cualquier otro contenedor del servidor, y
  cualquiera puede escribir esa cabecera. Con `ORQ_RELAY_PROXY=proxy` el relé resuelve ese
  nombre cada minuto y:
  - si quien conecta es el gateway, el cliente es el de `X-Real-IP`; una petición suya **sin** la
    cabecera recibe `400` (el gateway la pone siempre);
  - si quien conecta **no** es el gateway y trae la cabecera, recibe `403
    {"error":"untrusted_proxy"}` y el nombre se vuelve a resolver en el acto. Es lo que se ve durante
    unos segundos si el gateway reinicia con otra dirección; atenderla con la dirección privada del
    gateway dejaría pasar a cualquiera por el filtro de casa;
  - si no trae la cabecera, el cliente es quien conecta (la comprobación de salud del contenedor).

  Sin `ORQ_RELAY_PROXY`, `X-Real-IP` se ignora y el relé lo dice al arrancar: detrás de un gateway
  todos los clientes serían el gateway (una red privada, que el filtro de casa deja pasar, y una sola
  dirección para todos los límites).
- **Voz.** El relé arranca y funciona sin servicio de voz (`welcome.voice` es `false` y el cliente usa
  el reconocimiento del navegador). El servicio `voz` del compose (`voz/`) es aparte.
- **Memoria.** El límite del compose es 256 MB. En reposo ronda los 30 MB; falta medirlo bajo carga.
  Para caber: a un teléfono que no lee se le guardan como mucho 2 MB antes de cerrarle la conexión, al
  flujo de un ordenador que no lee 4 MB, se transcriben dos audios a la vez como mucho, y las subidas
  y las descargas grandes (entregas, la app) van de disco a red por trozos.
- **Avisos.** Solo se aceptan suscripciones de los servicios de los navegadores: `fcm.googleapis.com`,
  `updates.push.services.mozilla.com`, `*.push.apple.com` y `*.notify.windows.com`.

Fuera de Docker, con Bun instalado: `bun src/server.ts` (lee `.env` solo).

### El gateway (nginx)

TLS termina en el gateway, y **HSTS es cosa suya**: el relé habla HTTP plano por la red interna y no
manda `Strict-Transport-Security`. El gateway pone además sus propios límites por dirección, que cortan
antes de llegar al relé (más anchos que los del relé, para que quien decida sea el relé y el gateway
solo pare las avalanchas; el ordenador reintenta solo ante `429`, `502`, `503` y `504`).

```nginx
# En http { }: por dirección del cliente.
limit_req_zone  $binary_remote_addr zone=orq_req:10m  rate=20r/s;
limit_req_zone  $binary_remote_addr zone=orq_apk:10m  rate=12r/m;
limit_conn_zone $binary_remote_addr zone=orq_conn:10m;
limit_req_status  429;
limit_conn_status 429;

map $http_upgrade $orq_connection {
    default upgrade;
    ''      '';
}

server {
    listen 443 ssl;
    http2 on;
    server_name orq.ejemplo.net;
    # ssl_certificate, ssl_certificate_key…

    server_tokens off;
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;

    limit_conn orq_conn 40;
    client_max_body_size 26m;                 # la voz (25 MB) es lo mayor que sube un teléfono
    client_body_timeout 30s;
    client_header_timeout 15s;

    # Lo común a todo lo que va al relé.
    proxy_http_version 1.1;
    proxy_set_header Host              $host;
    proxy_set_header X-Real-IP         $remote_addr;   # el relé solo se la cree al gateway
    proxy_set_header X-Forwarded-For   "";
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Connection        "";
    proxy_buffering         off;              # /pc/stream es una respuesta que no acaba
    proxy_request_buffering off;              # las subidas van al relé según llegan
    proxy_connect_timeout   5s;
    proxy_read_timeout      75s;              # por encima de los 50 s de GET /notices?wait=
    proxy_send_timeout      75s;

    location / {
        limit_req zone=orq_req burst=80 nodelay;
        proxy_pass http://orq-relay:8000;
    }

    # El WebSocket del teléfono.
    location = /ws {
        limit_req zone=orq_req burst=20 nodelay;
        # un proxy_set_header en una location anula todos los del server: hay que repetirlos aquí
        proxy_set_header Host              $host;
        proxy_set_header X-Real-IP         $remote_addr;
        proxy_set_header X-Forwarded-For   "";
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade    $http_upgrade;
        proxy_set_header Connection $orq_connection;
        proxy_read_timeout 120s;              # el teléfono manda un ping cada 25 s
        proxy_send_timeout 120s;
        proxy_pass http://orq-relay:8000;
    }

    # El ordenador: habla varias veces por segundo y sube archivos grandes. Se identifica con su
    # token ante el relé; aquí solo se le deja sitio.
    location /pc/ {
        limit_req zone=orq_req burst=200 nodelay;
        client_max_body_size 9m;              # /pc/send: 8 MB
        proxy_read_timeout 3600s;             # /pc/stream: el relé escribe un ping cada 20 s
        proxy_pass http://orq-relay:8000;
    }
    location = /pc/file {
        limit_req zone=orq_req burst=200 nodelay;
        client_max_body_size 521m;            # entregas cifradas: 520 MB
        client_body_timeout 120s;
        proxy_read_timeout 900s;
        proxy_send_timeout 900s;
        proxy_pass http://orq-relay:8000;
    }
    location = /pc/app {
        limit_req zone=orq_req burst=20 nodelay;
        client_max_body_size 65m;             # la app: 64 MB
        client_body_timeout 120s;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
        proxy_pass http://orq-relay:8000;
    }

    # La descarga de la app: pocas y lentas.
    location = /app/orq.apk {
        limit_req zone=orq_apk burst=6 nodelay;
        proxy_read_timeout 300s;
        proxy_pass http://orq-relay:8000;
    }
}
```

- `server_tokens off` quita la versión de la cabecera `Server` de nginx; para quitar la cabecera entera
  hace falta el módulo *headers-more* (`more_clear_headers Server;`).
- Si el gateway aplica `limit_req` por dirección a `/pc/`, que sea holgado: el ordenador comparte
  dirección con toda la casa y manda un lote cada 150 ms.
- El gateway no debe añadir cabeceras de seguridad propias a las respuestas del relé (CSP y demás ya
  van puestas, y dos CSP se suman restringiendo); solo HSTS.

## Cabeceras de seguridad

El cliente web sale con `Content-Security-Policy` (`default-src 'self'`, sin *script* en línea,
`font-src 'self'`, `img-src 'self' blob: data:`, `media-src 'self' blob:`, `connect-src 'self'` más su
propio WebSocket `wss://<relé>`, `object-src 'none'`, `frame-ancestors 'none'`, `base-uri 'none'`,
`form-action 'none'`), `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`,
`Permissions-Policy` (solo micrófono y claves de acceso, para sí mismo),
`Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin` y
`X-Frame-Options: DENY`. Las entregas salen siempre como `application/octet-stream`, `attachment` y
`Content-Security-Policy: sandbox; default-src 'none'`.

## Qué guarda

Todo bajo `ORQ_RELAY_DATA`:

- `relay.db` (SQLite): dispositivos y emparejamientos de cada ordenador (de la credencial del teléfono
  solo el SHA-256; la clave de la casa, cerrada para cada uno), la mitad pública de las claves de
  puerta, el SHA-256 de cada pase, sesiones con su tarjeta y su última foto (sobres), avisos
  pendientes (sobres), índice de entregas (tamaños), suscripciones de aviso, lo publicado de la app y
  el par de claves VAPID. **Nada de eso se puede leer**: lo borrado se sobrescribe (`secure_delete`).
- `files/<sid>/<key>`: las entregas, cifradas por el ordenador.
- `app/<sha256>.apk`: la app publicada.

**Al arrancar sobre datos de la versión 1** el relé tira lo que aquella guardaba en claro: dispositivos,
emparejamientos, sesiones con su foto, avisos, suscripciones y las entregas del disco. Se queda solo
con el par VAPID. El ordenador vuelve a declarar al conectar y los teléfonos se emparejan de nuevo.

## Pruebas

Casi todo el relé es independiente de Bun y se prueba también con Node 24, que ejecuta TypeScript tal
cual:

```sh
cd relay && node --test test/           # todo, en un proceso
node --test "relay/test/*.test.ts"      # desde la raíz: lo mismo, un proceso por archivo
```

En el servidor, o donde haya Bun:

```sh
cd relay && bun test
```

`test/server.test.ts` arranca el servidor de verdad en un puerto libre y lo recorre por HTTP y
WebSocket; solo corre con Bun (con Node aparece como omitida). **Hay que pasarla en el servidor (con Bun) antes de
dar el relé por bueno**: es la única comprobación de la parte que depende de Bun (qué cabeceras añade
por su cuenta, el cierre `4001`, que una espera de `/notices` se suelte cuando el teléfono cuelga, la
descarga de la app por trozos). La puerta se prueba con un autenticador falso hecho con WebCrypto
(`test/authenticator.ts`); con un navegador y una huella de verdad solo se prueba a mano.

Las pruebas escriben en la carpeta temporal del sistema y la limpian al acabar.

## Encender el ordenador (Wake-on-LAN)

El relé vive en una red de Docker: un broadcast suyo no sale del host. Por eso, con `ORQ_RELAY_WAKE=on`,
solo deja la petición en `./data/wake/<pc>.json`, y el servicio `wake` del compose (la misma imagen,
`bun src/wake.ts`, con `network_mode: host`, sin puertos, sin capacidades, solo lectura salvo esa carpeta)
la lee cada segundo y manda el paquete mágico a la red de casa. Pasos en el servidor:

```
ORQ_RELAY_WAKE=on            # en .env
mkdir -p data/wake           # del mismo usuario que ./data (el bun de la imagen)
docker compose up -d --build relay wake
docker logs orq-wake         # «mirando /wake»; al pedirlo: «paquete mágico a … por …»
```

El servidor tiene que estar en la misma red que el ordenador (el broadcast no cruza routers). El ordenador
dice su MAC y su red al conectarse, después de `orq rc wake on`.
