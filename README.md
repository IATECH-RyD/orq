# orq

> **English summary:** `orq` is a terminal orchestrator for AI coding agents across multiple labs (`claude`, `agy`, `codex`, and local models via Ollama). One orchestrator (*Maestro*) plans and delegates tickets to worker agents in isolated git worktrees, enforces deterministic gates, and requires blind cross-lab code reviews before integration. It includes an optional end-to-end encrypted relay and mobile app (`orq rc`) to supervise sessions from your phone.

**orq** es un orquestador de terminal para agentes de IA de varios laboratorios. Lanza los CLIs oficiales (`claude` de Anthropic, `agy` de Google, `codex` de OpenAI y modelos locales por Ollama) como subprocesos, muestra en vivo qué hace cada agente y exige que lo que escribe un laboratorio lo revise otro. Funciona sobre cualquier repositorio git —incluso proyectos ya iniciados con Claude Code, Antigravity o Codex— sin ensuciar el repositorio.

![Vista de esquema de orq](docs/capturas/orq-esquema.png)

*Más capturas de la interfaz en `docs/capturas/` (`orq-inicio.png`, `orq-tabla.png`, `orq-agente.png`, `orq-te-esperan.png`). Usado en producción como plataforma principal de desarrollo de un juego en Unity para Android.*

---

## Requisitos

- **Python 3.12+**
- **[uv](https://docs.astral.sh/uv/)**
- **git**
- Al menos un CLI de agentes con sesión iniciada:
  - `claude` (Claude Code — Anthropic)
  - `agy` (Antigravity — Google)
  - `codex` (OpenAI Codex)
  - **Ollama** (modelos locales con soporte de herramientas)

Con un solo motor ya funciona; con dos o más laboratorios se activa la revisión cruzada entre laboratorios.

---

## Instalación y primer uso

Instala `orq` como herramienta global con `uv`:

```bash
uv tool install git+https://github.com/IATECH-RyD/orq
```

O desde una copia local del repositorio:

```bash
uv tool install /ruta/a/orq
```

Comprueba qué motores y cuotas detecta en tu equipo:

```bash
orq doctor
orq models
```

En la carpeta de cualquier proyecto git:

```bash
orq init          # opcional: crea un orq.toml comentado en el proyecto
orq               # abre la interfaz de terminal (TUI)
```

Si el proyecto ya usa instrucciones, reglas, roles, skills, permisos o MCP de Claude Code, Antigravity o Codex, `orq` los detecta al abrirse y ofrece adoptarlos sin escribir archivos en el repositorio (también puedes correr `orq adopt --dry-run` u `orq adopt`).

Para actualizar `orq` tras un cambio de versión:

```bash
orq update
```

Otros comandos frecuentes:

```bash
orq --maestro claude:opus@high   # elige motor, modelo y esfuerzo del Maestro al arrancar
orq --new                        # empieza una conversación nueva
orq --resume                     # lista conversaciones anteriores para retomar una
orq status                       # agentes, tickets, decisiones y cuotas
orq work --until-empty           # procesa la cola sin interfaz hasta vaciarla
orq ticket list                  # lista los tickets del proyecto
orq ticket integrate <id>        # integra un ticket aprobado en la rama del proyecto
orq worktree prune               # limpia worktrees y ramas ya integradas
```

---

## Conceptos clave

- **El Maestro.** Es el agente con quien conversas (se cambia en cualquier momento con `F2`, incluso entre laboratorios, sin perder el hilo). Planifica, crea tickets y responde consultas; **no edita código**.
- **Tickets y ramas aisladas.** Cada encargo (`implement`, `research`, `audit_only`, `spec_review`, `asset`) corre en su propia carpeta de trabajo (*git worktree*) y rama `orq/t-NNN`. Ningún autor puede hacer `git push`.
- **Revisión cruzada entre laboratorios.** Lo que escribe un modelo de un laboratorio lo revisa a ciegas un modelo de otro laboratorio sobre una copia del commit, sin ver el informe ni los mensajes de commit del autor. Cada hallazgo se verifica contra el código antes de mostrarse.
- **Compuertas deterministas (*gates*).** Antes de gastar un revisor, `orq` exige árbol limpio, respeta las rutas permitidas y ejecuta tus comandos de compilación, tests o lint. Al aceptar un ticket, `orq ticket integrate <id>` fusiona el commit revisado en un solo commit, vuelve a correr las compuertas de integración y avanza la rama con `--ff-only`.
- **Cerrojos compartidos.** Con `orq lock` (por ejemplo `unity`, `adb`, `phone`, `main`) los tickets y sesiones se turnan recursos exclusivos sin pisarse.
- **Recursos generados (`asset`, opcional).** Si el proyecto genera conceptos, texturas PBR o modelos 3D, `orq` arranca y detiene ComfyUI bajo demanda respetando la tarjeta gráfica. Consulta [`docs/generadores.md`](docs/generadores.md) para configurarlo, conectar otro generador o trabajar sin él.

Para el mapa completo del código y sus módulos, consulta [`docs/arquitectura.md`](docs/arquitectura.md).

---

## Configuración

`orq` funciona sin configuración. Si quieres definir compuertas, cerrojos o límites para un proyecto, crea un `orq.toml` con `orq init` (o guárdalo fuera del repositorio en `%LOCALAPPDATA%\orq\projects\<nombre>.toml`):

```toml
[project]
locks = ["build", "main"]

[limits]
max_agents_per_lab = 4
stop_at = 0.85

[gates.tests]
cmd = "uv run pytest"
default = true

[integrate]
gates = ["tests"]
locks = ["main"]

[notify]
# Opcional: avisos cuando un ticket te espera, escala o falla
# url = "https://ntfy.ejemplo.net/orq"
```

La configuración general (por ejemplo, la URL y token del relé remoto) vive en `%LOCALAPPDATA%\orq\config.toml`. Todo el estado de `orq` (conversaciones, buzones, entregas, worktrees y registros) se guarda fuera de tu repositorio.

---

## Control desde el teléfono (`orq rc`, opcional)

`orq rc` permite ver la flota en vivo, conversar con el Maestro, aprobar o integrar tickets, recibir avisos y descargar entregas desde el teléfono. La sesión sigue corriendo en tu ordenador; entre ambos hay un **relé** ligero en Bun sin dependencias (`relay/`) que levantas tú mismo.

1. **Levanta tu propio relé** siguiendo [`relay/README.md`](relay/README.md): usa `relay/docker-compose.yml`, crea `relay/.env` a partir de `relay/.env.example` y publícalo bajo un dominio propio con HTTPS en tu *reverse proxy*.
2. **Configura el ordenador** en `%LOCALAPPDATA%\orq\config.toml`:

```toml
[rc]
url = "https://orq.ejemplo.net"
token = "<el mismo valor que ORQ_RELAY_TOKEN>"
name = "Mi PC"
projects = ["C:/repos"]
```

3. **Empareja y abre sesión**:

```bash
orq rc pair --name "Mi teléfono"   # genera el QR / enlace de emparejamiento (un solo uso)
orq rc home                        # sesión Inicio: abre o crea proyectos desde el teléfono
orq rc                             # sesión sin interfaz para el proyecto actual
orq --rc                           # interfaz TUI + acceso remoto simultáneo
orq rc status                      # comprueba el relé y las sesiones abiertas
orq rc devices                     # lista los teléfonos emparejados
orq rc revoke <nombre>             # revoca un teléfono y rota la clave de cifrado
```

- **Manual de la app:** [`docs/manual-app.md`](docs/manual-app.md)
- **Uso en iPhone (PWA):** [`docs/iphone.md`](docs/iphone.md)
- **Alternativa sin relé propio:** `orq remote` abre una sesión de control remoto mediante la app oficial de Claude.

---

## App de Android

El directorio `android/` contiene una envoltura nativa mínima en Java (sin bibliotecas externas) que empaqueta el cliente web (`relay/web/`) dentro del APK firmado, añade puerta biométrica con Android Keystore y avisos sin servicios de terceros.

Para construir tu propia copia:

```powershell
.\android\build.ps1 -RelayHost orq.ejemplo.net
orq rc app android\build\orq.apk
```

- Necesitas el SDK de Android (`build-tools` y `platforms\android-34`) y JDK 11+.
- `build.ps1` genera y reutiliza tu clave de firma fuera del repositorio (`%LOCALAPPDATA%\orq\android\`): **haz copia de seguridad**, porque sin ella Android no permite actualizar la app.
- Si haces un *fork* o distribuyes tu propia versión, **debes cambiar el nombre del paquete** (`tech.novaia.orq`), usar tu propia clave de firma y no usar la marca de Nova IA (ver [`TRADEMARKS.md`](TRADEMARKS.md)).

Consulta [`android/README.md`](android/README.md) para el detalle completo.

---

## Seguridad

El protocolo de `orq rc` ([`docs/protocolo-rc.md`](docs/protocolo-rc.md) §1) asume que **el relé no es de fiar**:

- **Qué protege el cifrado (AES-256-GCM):** la conversación, los tickets, el estado, las órdenes firmadas por el teléfono, los avisos y los archivos entregados viajan cifrados de extremo a extremo con claves que el relé nunca ve. El ordenador solo abre conexiones salientes.
- **Qué no protege:** el relé ve metadatos (identificadores, nombres de dispositivo, tamaños, horas e IPs) y, si activas dictado por voz, el audio enviado a `POST /voice` (no se almacena).
- **Límite del cliente web:** el navegador ejecuta el código servido por el relé, por lo que un relé comprometido podría servir un cliente modificado. La app de Android cierra ese hueco sirviendo el cliente desde el APK firmado.

Para informar de una vulnerabilidad de forma privada, consulta [`SECURITY.md`](SECURITY.md). **Nunca abras un issue público para problemas de seguridad.**

---

## Estado y límites

- **Windows primero.** Se desarrolla y prueba en Windows. El código evita dependencias innecesarias de plataforma, pero su ejecución en Linux y macOS no está probada de punta a punta.
- **Codex como Maestro.** Los modelos de OpenAI pueden trabajar como autores, revisores o investigadores (adaptador probado contra *fixtures* y documentación, pendiente de pruebas extensivas en vivo), pero `codex` todavía no funciona como Maestro.
- **Hooks en otros motores.** Los hooks de Claude Code solo se ejecutan con Claude; para otros motores se configuran como compuertas (`[gates.*]`).
- **iPhone.** Se usa como PWA instalada desde Safari ([`docs/iphone.md`](docs/iphone.md)); no hay app nativa para iOS.

---

## Licencia, marcas y contribuciones

- **Licencia:** Apache License 2.0 ([`LICENSE`](LICENSE) y [`NOTICE`](NOTICE)).
- **Marcas:** «Nova IA», «orq», el logo y los recursos de `marca/` no se licencian bajo Apache-2.0 salvo para uso descriptivo; consulta [`TRADEMARKS.md`](TRADEMARKS.md).
- **Terceros:** fuentes, iconos y dependencias en [`THIRD_PARTY.md`](THIRD_PARTY.md).
- **Contribuciones:** cómo desarrollar, probar y enviar cambios en [`CONTRIBUTING.md`](CONTRIBUTING.md).
