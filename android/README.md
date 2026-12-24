# orq para Android

Una envoltura nativa mínima alrededor del cliente web de `relay/web/`, que viaja **dentro del APK**.
Le da lo que un navegador no puede: código que no cambia el relé (va firmado con la app), una puerta
con la huella y una llave en el hardware del teléfono, avisos sin servicios de terceros y guardar
archivos. El contrato es `docs/protocolo-rc.md` (§1, §2, §7, §10 y §11).

Java contra el framework de Android y nada más: sin Kotlin, sin AndroidX, sin Gradle, sin bibliotecas.

## La clave de firma: léelo antes de nada

La app se firma con una clave que vive **fuera del repositorio**:

```
%LOCALAPPDATA%\orq\android\orq-release.jks          la clave (RSA 3072, válida 30 años)
%LOCALAPPDATA%\orq\android\orq-release.properties   su contraseña
```

`build.ps1` la crea la primera vez y la reutiliza después. **Si esos dos archivos se pierden, se
acabaron las actualizaciones**: Android solo instala una versión nueva sobre la app ya instalada si
la firma la misma clave. Sin ella, cada teléfono tendría que desinstalar la app (y con ella su
emparejamiento y su llave de la puerta), instalar la nueva y emparejarse otra vez; y el relé dejaría
de abrir sus enlaces en la app hasta publicar el certificado nuevo.

- **Haz una copia de los dos archivos** en un sitio seguro que no sea este ordenador.
- No los metas en el repositorio ni los mandes por ningún canal. Quien los tenga puede firmar una app
  que Android acepte como actualización de la tuya.
- La contraseña no se enseña nunca: las herramientas la reciben por una variable de entorno del
  proceso que firma, que se borra al terminar.

## Construir, probar, publicar

Hace falta el SDK de Android (`build-tools` y `platforms\android-34`) y un JDK 11 o posterior. Los
guiones los buscan solos: `ANDROID_HOME` o `%LOCALAPPDATA%\Android\Sdk`; `ORQ_JDK`, `JAVA_HOME`, el
`javac` del PATH o una carpeta `jdk*` en `%USERPROFILE%\Tools`.

```powershell
.\android\test.ps1                 # las pruebas: solo el JDK, sin Android
.\android\build.ps1                # pruebas + android\build\orq.apk + android\build\orq.apk.json
.\android\build.ps1 -Clean         # desde cero
.\android\build.ps1 -RelayHost orq.ejemplo.net   # otro relé (ver «Enlaces»)
.\android\build.ps1 -DebugBuild    # android\build\orq-debug.apk: depurable, para probar
```

`build.ps1` hace, en orden: pruebas → iconos de `marca/` a las densidades de Android → `aapt2
compile` y `link` → `javac` (Java 8, contra `android.jar`) → `tools/ApiCheck.java` → `d8` → añade
`classes.dex`, `relay/web/` entero (en `assets/web/`) y las fuentes → `zipalign` → `apksigner` (firmas
v2 y v3) → comprueba lo que salió: firma, paquete, versiones, permisos, que `resources.arsc` no va
comprimido, que dentro están todos los archivos del cliente y ninguno de más.

La ficha `orq.apk.json` lleva `code`, `name`, `package`, `cert` (SHA-256 del certificado que firma),
`sha256` y `bytes`: con esos valores el ordenador publica el APK en el relé (`PUT /pc/app`, §3).

**Subir de versión**: en `version.properties`, sube `code` (un entero; Android y el relé solo aceptan
uno mayor o igual) y pon el `name` nuevo. Construye y publica.

**Cuando cambia el cliente web** (`relay/web/`), hay que construir y publicar una app nueva: la app no
carga del relé ni una línea de su cliente. Es justo lo que se quiere, y tiene ese precio.

Una construcción depurable (`-DebugBuild`) permite inspeccionar la vista web desde
`chrome://inspect` y hacer capturas de pantalla; no lleva ficha, para que no se publique por error.
Va firmada con la misma clave, así que se instala sobre la normal y al revés sin perder datos.

Los `.ps1` están en UTF-8 **con** marca (BOM): Windows PowerShell 5.1 la necesita para leer los
acentos. Si un editor la quita, vuelve a guardarlos así.

## Qué hay

```
AndroidManifest.xml      permisos, la pantalla, el servicio, los filtros de enlaces (${relayHost})
version.properties       code y name
build.ps1  test.ps1      construir y probar
api-guarded.txt          usos de Android posteriores al 9 ya revisados (ver tools/ApiCheck.java)
tools/toolchain.ps1      encontrar JDK y SDK, llamar a las herramientas, la clave de firma
tools/ApiCheck.java      falla la construcción si se usa algo que Android 9 no tiene sin protegerlo
res/                     textos, colores, tema oscuro, icono adaptativo, red solo cifrada, sin copias
src/tech/novaia/orq/
  MainActivity.java      la pantalla: emparejar, la vista web y qué se le sirve desde el APK
  Bridge.java            window.OrqNative (§11)
  Door.java              la puerta: llave P-256 en el Keystore + BiometricPrompt (§10)
  Store.java             el relé, D y S cerrados con una clave del Keystore, ajustes
  NoticeService.java     el servicio que escucha GET /notices?wait=50 (§7)
  Notify.java            canales y avisos
  BootReceiver.java      vuelve a escuchar tras reiniciar, si estaba encendido
  Saver.java             guardar en Descargas/orq (MediaStore)
  FilesProvider.java     solo Android 9: prestar a un visor un archivo guardado
  core/                  lo que no necesita Android, y por eso se prueba con el JDK:
    Seal.java  B64.java    secretos y sobres de §2
    Notices.java           abrir GET /key y GET /notices
    WebAssets.java         qué peticiones contesta el APK y cuáles van al relé; tipos y cabeceras
    Link.java              enlaces de emparejamiento y de ticket
    Native.java            lo que firma la puerta y el guion de cada evento orq-native
    FileNames.java         nombres de archivo y qué se ofrece abrir
    Backoff.java           esperas del servicio
    FullScreen.java        entrar y salir de la pantalla completa del vídeo, una vez cada cosa
    Json.java              JSON pequeño y estricto
test/                    CoreTest.java: las pruebas, contra docs/protocolo-rc-vectores.json
```

`build/` no se versiona.

## Cómo funciona, en lo que importa

**El cliente va en el APK.** La vista web abre `https://<relé>/`, el origen de verdad (cookies,
WebSocket y WebCrypto se comportan como en el navegador), pero `shouldInterceptRequest` contesta
desde `assets/web/` todo lo que es un archivo del cliente, con las mismas cabeceras que pone el relé
(la CSP incluida; una prueba compara la de la app con `STATIC_CSP` de `relay/src/http.ts`). Al relé
solo van las rutas de §11, y nunca como página: una navegación hacia algo que no esté en el APK se
contesta aquí con un 403. Lo que no es un archivo del APK ni una de esas rutas, no existe (404). La
vista no carga nada de otro origen, y un enlace que la persona toca se abre en el navegador.

**Emparejar.** Sin relé guardado no hay vista web: una pantalla nativa lo explica y deja pegar el
enlace. El enlace llega por `https://<relé>/#pair=…` (App Link), por el botón de la página web
(`https://<relé>/` con el extra `pair`) o por `orq://pair?relay=…&pair=…`. Siempre se pregunta
«¿Emparejar con `host`?» antes de fiarse. Un teléfono tiene un relé: un enlace hacia otro se rechaza
hasta que la persona use «Olvidar».

**Enlaces.** El filtro `https` del manifiesto lleva un host fijo, el de `-RelayHost` (por defecto
el de `[rc] url` en la configuración de orq), y solo su raíz (`/`): así `/app/orq.apk` sigue siendo cosa del navegador.
Android lo verifica contra `https://<host>/.well-known/assetlinks.json`, que sirve el relé con el
`package` y el `cert` de la ficha. Para un relé en otro host, o se construye con `-RelayHost`, o se
empareja con `orq://pair` o pegando el enlace.

**La puerta.** Un par P-256 creado dentro del Keystore (en StrongBox si el teléfono lo tiene), que
solo firma una vez tras pasar el diálogo del sistema. En Android 11+ vale la huella (o cara de clase
3) o el PIN, patrón o contraseña del teléfono. En Android 9 y 10 solo la huella: ahí el sistema no
sabe atar el PIN a una firma, y si se registra una huella nueva la llave deja de valer (hay que
emparejar de nuevo). En Android 11+, como el PIN también abre, registrar una huella nueva no invalida
la llave: quien puede registrarla ya sabe el PIN.

**Avisos.** Un servicio en primer plano (tipo `specialUse`) pide `GET /notices?wait=50` una y otra
vez con `Authorization: Bearer <D>.<A>`, abre cada aviso con la clave de la casa y lo enseña. TLS con
las autoridades del sistema y nada más. Sin *wake lock*: con el teléfono dormido la petición espera y
la red lo despierta cuando el relé contesta; en reposo profundo (Doze) Android corta la red de todas
las apps y los avisos llegan cuando la devuelve. Quien quiera que lleguen al momento siempre puede
poner la batería de orq en «Sin restricciones» en los ajustes de Android. Con un 401 el servicio se
apaga y lo dice.

**Olvidar** borra el relé, `D` y `S`, las claves del Keystore, las cookies y lo que guardó la vista
(IndexedDB incluida), y en el siguiente arranque sin emparejar, la carpeta entera de la vista.

**Vídeo a pantalla completa.** El botón del reproductor pone el vídeo sobre toda la ventana, sin las
barras del sistema (deslizando desde un borde salen un momento). Se sale con el mismo botón o con el
atrás del sistema, que entonces no hace nada más; también si la app pasa a segundo plano. La actividad
no fija la orientación, así que el giro es el del teléfono; si algún día se fija en vertical, mientras
dure el vídeo se deja girar.

**Pantalla.** `FLAG_SECURE` (sin capturas ni miniatura en recientes; la construcción depurable sí
las deja). De borde a borde, con `env(safe-area-inset-*)` del cliente, solo donde el WebView del
teléfono lo hace bien (versión 144 o posterior, Android 11+); en el resto, barras en tinta y la
página entre ellas. El teclado encoge la vista (lo que el cliente pide con
`interactive-widget=resizes-content`).

## Límites conocidos

- `targetSdk` 34. Al subirlo a 35, Android obliga a dibujar de borde a borde también donde hoy se usa
  la disposición clásica (WebView anterior a la 144): habrá que rellenar ahí a mano.
- El APK no es reproducible bit a bit (las fechas de los archivos van dentro): el `sha256` cambia en
  cada construcción aunque no cambie nada.
- Sin emulador: lo que no es lógica pura (ciclo de vida, Keystore y diálogo
  biométrico por versión de Android, servicio en primer plano, la vista web sirviendo módulos desde el
  APK) solo se ha podido leer contra el código de la plataforma, no ejecutar. Pruébalo en un teléfono.
