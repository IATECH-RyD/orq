# Generadores de recursos (`asset`) y cómo usar otro en lugar de ComfyUI

Los tickets `--kind asset` generan recursos visuales (conceptos, texturas PBR, franjas, calcomanías y mallas 3D) y los pasan a revisión de un modelo de otro laboratorio antes de entregarlos. Hoy el único *backend* integrado es **ComfyUI** en local; esta guía explica exactamente cómo funciona en el código, cómo configurarlo (o prescindir de él) y dónde enganchar otro generador local o en la nube.

---

## 1. Qué hace `orq` con ComfyUI

### Cola, turno y reserva de la GPU

- **Un recurso a la vez.** En `src/orq/core/scheduler.py` (`Scheduler._tick`), los tickets `asset` no se ejecutan en paralelo entre sí (`any(self._is_asset(t) for t in self.active)`): comparten la tarjeta gráfica y el mismo servidor. Si un `prop` depende del concepto de otro ticket (`--image ticket:T-NNN`), espera mediante `_asset_dependency()` y recoge la variante ganadora con `_source_image()`.
- **Control de la tarjeta (`src/orq/core/gpu.py`).** Antes de arrancar, `Scheduler._card_free_for_assets()` llama a `gpu.can_use(comfy.HOLDER, need_mb)` (donde `comfy.HOLDER = "orq comfyui"` y `need_mb` viene de `[gpu] need_gb`, 18 GB por defecto). `can_use()` comprueba cuatro condiciones:
  1. que no exista otra reserva vigente en `gpu.json` (`gpu.read_lease()`);
  2. que nadie haya pedido la tarjeta en `gpu-peticiones.json` (`gpu.pending_requests()`);
  3. que no haya procesos bloqueantes en marcha (`gpu.find_blockers()`: por defecto el Editor de Unity y los ejecutables listados en `[gpu] watch`);
  4. que quede memoria libre suficiente según `nvidia-smi` (`gpu.read_card()`, sumando la memoria que puedan devolver los modelos de Ollama cargados).
  
  Con `[gpu] respect = false` solo se omite la comprobación del `Scheduler` (`_card_free_for_assets()`, incluida la memoria mínima `need_gb`). `comfy.start()` (`src/orq/core/comfy.py`) sigue llamando a `gpu.can_use(HOLDER)` sin consultar `respect` (salvo con `unity_agreed=True`), de modo que si el servidor no estaba ya levantado rechazará arrancar ante una reserva ajena, una petición pendiente de la tarjeta o Unity abierto, y el ticket quedará alternando entre `WAITING_LOCK` y `QUEUED` hasta que la tarjeta quede libre.

### Arranque y parada bajo demanda (`src/orq/core/comfy.py`)

`orq` nunca instala ComfyUI como servicio permanente:

1. `comfy.start(info)` consulta `GET /system_stats` (`comfy.answering()`). Si ya responde en `http://127.0.0.1:<port>`, lo reutiliza.
2. Si no responde, verifica que existan `info.path / "main.py"` y el intérprete `info.python` (`.venv/Scripts/python.exe` o `.venv/bin/python`, o bien `../python_embeded/python.exe` en la versión portátil).
3. Copia los nodos propios de `orq` (`src/orq/assets/comfy_nodes/orq_seamless/__init__.py`) dentro de `custom_nodes/orq_seamless` con `comfy.install_nodes()`. Si ComfyUI ya estaba abierto y los nodos cambiaron, `Scheduler._asset()` lo reinicia para que los cargue.
4. Lanza `main.py --listen 127.0.0.1 --port <port> --disable-auto-launch`, guarda el PID en `comfyui.pid`, toma la reserva con `gpu.reserve(HOLDER, "servidor de ComfyUI", pid=proc.pid)` y espera hasta que `/system_stats` responda.
5. Al terminar el trabajo (`Scheduler._asset()`), si no quedan otros tickets `asset` por generar (`comfy.other_requests_waiting()`) o alguien pidió la tarjeta (`gpu.pending_requests(comfy.HOLDER)`), `comfy.stop(info)` detiene el proceso que arrancó `orq` y llama a `gpu.release(HOLDER)`. Si hay otro `asset` en cola, deja el servidor levantado para el siguiente y corre la revisión del anterior en segundo plano (`self.background`).

### Ejecución del trabajo y flujos (`src/orq/assets/`)

`Scheduler._asset()` escribe `trabajo.json` en la carpeta de entregas del ticket (`deliveries/<T-NNN>`, o `intento-<N>` en reintentos) con los campos de `AssetSpec` (`src/orq/core/models.py`) más `out_dir`, `comfy_url`, `comfy_root`, `blender` (`comfy.find_blender()`) y `blender_script` (`src/orq/assets/blender_glb.py`).

Después, `Scheduler._run_asset_job()` lanza un subproceso registrado en la flota (`engine="comfy"`) con el propio Python de ComfyUI (que ya tiene `numpy`, `Pillow` y `scipy`):

```text
<info.python> src/orq/assets/comfy_job.py <out_dir>/trabajo.json
```

Dentro de `src/orq/assets/comfy_job.py`:

- La clase `Comfy` habla con la API HTTP local de ComfyUI: encola grafos con `POST /prompt`, sondea `GET /history/<prompt_id>` hasta terminar, sube imágenes de entrada con `POST /upload/image`, lee definiciones de nodos con `GET /object_info` (`template_to_api()`) y descarga las salidas con `GET /view`.
- `VramPeak` muestrea `nvidia-smi` en segundo plano para informar el pico de memoria.
- Cada valor de `AssetSpec.type` tiene su flujo y postprocesado:
  - `concept` (`run_concept`, grafo `z_image` con Z-Image Turbo): genera `variants` imágenes PNG y una hoja de contacto `*_conceptos.jpg`.
  - `texture` (`run_texture`, grafo `sdxl_seamless` con SDXL base 1.0 y los nodos `OrqSeamlessModel`/`OrqSeamlessVAE` con *padding* circular): genera el color base repetible (o la superficie de piedra para un `layout` por regla en `assemble()`/`plaster_over()`), amplía x2 con `upscaler()` (Real-ESRGAN) si se pide `upscale` o `size > 1024`, deriva mapas `BC`, `N` y `MS` (URP Lit) con `derived_maps()`/`layout_maps()`, mide la costura (`seam_score`) y crea un mosaico `*_mosaico.jpg`.
  - `trim` (`run_texture` con `axis="x"`): franja 4:1 que solo repite en horizontal, con los mismos mapas y mosaico 3×1.
  - `decal` (`run_decal`, `sdxl_seamless` con `axis="none"`): recorta el material con máscara irregular (`blob_mask`, `decal_key`, `bleed_colour`), entrega `BC` (RGBA), `N` y `MS`, y una vista `*_sobre_piedra.jpg`.
  - `prop` (`run_prop`, concepto opcional con `z_image` y malla 3D con `trellis` a partir de la plantilla `3d_pixal3d_trellis2_image_to_model.json`): guarda el `.glb`, extrae mapas y, si Blender está instalado, ejecuta `src/orq/assets/blender_glb.py` en `--background` para orientar a Unity, opcionalmente reconstruir la malla/UV y hornear `BC`/`N`/`ORM` con Cycles en CPU, exportar `.fbx` y renderizar tres vistas (`_vista_a.png`, `_vista_b.png`, `_alambre.png`).

### Qué espera de vuelta un ticket `asset`

El subproceso comunica progreso y resultado por `stdout` y por disco:

- Líneas `PASO <texto>`: `Scheduler._run_asset_job()` las emite como eventos de avance en la TUI y en `orq rc`.
- Última línea `RESULTADO <json>` (y el mismo JSON guardado en `out_dir/resultado.json`):
  - **Obligatorios:** `ok` (`bool`), `error` (`str` si `ok` es `false`), `type`, `name` y `review_images` (lista de nombres de archivo relativos a `out_dir` que abrirá el revisor). `comfy_job.py` incluye también `generator`, aunque hoy `orq` lo ignora y usa `AssetSpec.generator`.
  - **Por tipo (leídos por `_asset_summary()` en `src/orq/core/scheduler.py`):**
    - `concept`: `files` (lista de PNG).
    - `texture` / `trim`: `variants`, cada una con `variant`, `files`, `sizes`, `seam` (`{"x", "y"}`) y `luminance` (`{"mean", "p2"}`).
    - `decal`: `variants`, cada una con `variant`, `files`, `sizes`, `coverage` y `border_alpha`.
    - `prop`: `glb`, `mesh` (`triangles`, `vertices`, `uv_islands`), `maps`, y opcionalmente `fbx` y `fbx_mesh` (`triangles`, `vertices`, `uv_layers`, `uv_islands`, `size_m`).
  - **Informativos opcionales:** `total_seconds`, `vram_peak_mb`, `notes`.

La regla de revisión cruzada (`lab_rule_violation(spec.generator, review.model)` en `src/orq/core/review.py`, apoyada en `src/orq/core/labs.py`) se comprueba **antes de generar**: al crear el ticket en `src/orq/cli.py` y al empezar `Scheduler._asset()`. Con el resultado devuelto, `Scheduler._asset()` escribe `ENTREGA.md` (`_asset_summary`), ejecuta `_review_asset()` con el esquema `ASSET_VERDICT`, reintenta con otra semilla hasta `spec.retries` si se rechaza, y deja el ticket en `AWAITING_HUMAN` sin modificar el repositorio del proyecto.

---

## 2. Punto de extensión: usar otro generador

**Estado actual:** hoy **no existe una interfaz configurable** para cambiar de generador desde `orq.toml` (a diferencia de los motores de agentes en `src/orq/adapters/`). ComfyUI está acoplado en cuatro puntos concretos:

1. `src/orq/core/comfy.py`: ciclo de vida local (`ComfyInfo`, `start`, `stop`, `answering`, `install_nodes`).
2. `src/orq/core/scheduler.py`: `_asset()`, `_card_free_for_assets()`, `_run_asset_job()` y `_asset_argv()`. El `Scheduler` ya tiene tres ganchos en memoria usados por `tests/test_assets.py` (`comfy_starter`, `comfy_stopper` y `asset_argv`), pero no están expuestos a configuración.
3. `src/orq/assets/comfy_job.py`: mezcla el cliente HTTP `Comfy` y los grafos de ComfyUI con el postprocesado independiente del generador (`derived_maps`, `assemble`, `run_decal`, empaquetado de mapas URP Lit y llamada a `blender_glb.py`).
4. `src/orq/core/models.py` (`AssetSpec.generator`), `src/orq/assets/comfy_job.py` (`GENERATOR`) y `src/orq/cli.py` (`cmd_comfy` y creación de tickets `asset`): el nombre del modelo generador está fijado por tipo en tablas estáticas.

### Qué cambia según el tipo de generador

- **Otro generador local con API HTTP** (por ejemplo **Forge / Automatic1111** o **InvokeAI**):
  - Conserva la coordinación de GPU (`gpu.can_use` y `gpu.reserve`) y el arranque/parada bajo demanda (o solo comprobación de salud si prefieres dejar su servidor levantado y que `orq` no lo detenga).
  - En lugar de enviar un grafo de ComfyUI a `POST /prompt`, el script de trabajo traduce `trabajo.json` a la API del servidor (por ejemplo `POST /sdapi/v1/txt2img` en Automatic1111/Forge, o las colas HTTP de InvokeAI), guarda las imágenes devueltas y ejecuta el mismo postprocesado y contrato `PASO` / `RESULTADO`.
  - **Límites por tipo:** Automatic1111/Forge admite repetición en ambos ejes (`tiling: true`) para `texture`, pero una franja solo horizontal (`trim`) requiere extensión o recorte; y un generador solo 2D no cubre `prop` (habría que fallar con un mensaje claro en `prop` o delegarlo a otro servicio 3D).
- **Un servicio en la nube** (API de generación de imágenes o 3D):
  - **No usa la GPU local**: no debe comprobar `nvidia-smi`, ni esperar a Unity, ni reservar `gpu.json`, ni arrancar procesos locales.
  - Solo recibe `trabajo.json`, hace las peticiones HTTPS autenticadas (leyendo la clave de una variable de entorno fuera del repositorio), descarga los resultados en `out_dir`, corre el postprocesado si aplica y emite `RESULTADO <json>`.
  - **Revisión cruzada:** hoy `orq` ignora `result["generator"]`. Tanto `lab_rule_violation()` como el encargo al revisor y el registro de independencia leen `spec.generator`, que sale de la tabla fija `AssetSpec.generator` (`src/orq/core/models.py`: `z-image-turbo`, `sdxl-base-1.0` o `trellis-2`). Si cambias a otro proveedor sin actualizar `AssetSpec.generator` en `src/orq/core/models.py` (y `GENERATOR` en `src/orq/assets/comfy_job.py` si mantienes ese archivo) —o sin implementar la interfaz propuesta abajo—, la regla de otro laboratorio se comprobará contra Alibaba, Stability o Microsoft en lugar del proveedor real y no será fiable. Si el modelo nuevo no está en `src/orq/core/labs.py`, decláralo en `[labs]`.

### Interfaz mínima propuesta (sin implementar)

La extensión mínima sin reescribir el flujo de tickets ni de revisión sería extraer un protocolo de *backend* (por ejemplo en `src/orq/assets/backend.py`) elegido desde `config.py` (con `comfy` por defecto):

```python
from pathlib import Path
from typing import Protocol


class AssetBackend(Protocol):
    name: str
    uses_local_gpu: bool          # False en APIs en la nube: omite gpu.can_use / gpu.reserve

    def generator_for(self, asset_type: str) -> str:
        """Modelo que genera ese tipo, para la regla de otro laboratorio (core/labs.py)."""
        ...

    def ensure_ready(self, *, unity_agreed: bool = False) -> tuple[bool, str]:
        """Arranca o comprueba el generador antes de lanzar un trabajo."""
        ...

    def release(self) -> str:
        """Detiene el servidor propio y suelta la GPU si no quedan más tickets en cola."""
        ...

    def job_command(self, job_file: Path) -> list[str]:
        """Comando que lee trabajo.json, escribe en out_dir y emite PASO / RESULTADO."""
        ...
```

Dónde se engancharía:

- **`src/orq/core/scheduler.py`**: `_card_free_for_assets()` devolvería `(True, "")` si `not backend.uses_local_gpu`; `_asset()` llamaría a `backend.ensure_ready()` y `backend.release()`; `_asset_argv()` delegaría en `backend.job_command(job_file)`. Eso unifica los ganchos actuales `comfy_starter`, `comfy_stopper` y `asset_argv`.
- **`src/orq/core/models.py` y `src/orq/cli.py`**: permitir que `AssetSpec` guarde el `generator` devuelto por `backend.generator_for(asset_type)` en lugar de una tabla fija para ComfyUI.
- **`src/orq/config.py`**: añadir la selección del backend (manteniendo `[comfy]` sin cambios para compatibilidad).
- **Paso opcional recomendable:** mover de `src/orq/assets/comfy_job.py` a un módulo común las funciones de postprocesado (`derived_maps`, `assemble`, `plaster_over`, `decal_key`, `baked_maps`, `contact_sheet`, `mosaic` y la llamada a `blender_glb.py`) para que un adaptador de Forge, InvokeAI o nube solo implemente la generación de imágenes o mallas.

---

## 3. Configurar ComfyUI y cómo trabajar sin generador

### Ruta y puerto (`[comfy]`)

En `src/orq/config.py` (`ComfySpec`), los valores por defecto son `~/ComfyUI` (`Path.home() / "ComfyUI"`) y el puerto `8188`. Para cambiarlos, añade la sección `[comfy]` en el `orq.toml` del proyecto o en `%LOCALAPPDATA%\orq\config.toml`:

```toml
[comfy]
path = "C:/ComfyUI"    # ruta completa: al leerla del TOML no se expande ~
port = 8188

[gpu]
respect = true         # espera mientras Unity u otra reserva use la tarjeta
need_gb = 18           # memoria libre mínima para arrancar trabajo local
```

Puedes comprobar o manejar el servidor manualmente con `orq comfy` (estado), `orq comfy start` y `orq comfy stop`.

### Prescindir de los tickets `asset`

Hoy **no existe un interruptor** en `orq.toml` (como `enabled = false`) que bloquee `--kind asset`:

- Si no usas generación de recursos, **no hace falta configurar ni instalar ComfyUI**. `orq` nunca busca su carpeta ni toca la GPU salvo que se cree un ticket `--kind asset` o se ejecute `orq comfy`.
- Las instrucciones base del Maestro (`src/orq/core/maestro.py`) describen el tipo `asset`. Para que el Maestro no los proponga en un proyecto sin generador, déjalo anotado en la memoria o en las instrucciones del proyecto:

  ```bash
  orq memory add "Este proyecto no usa ComfyUI ni generación de recursos: no crear tickets --kind asset."
  ```

- Si aun así se creara un ticket `asset` sin ComfyUI instalado, solo fallará en `comfy.start()` (al no encontrar `main.py`, sin arrancar procesos ni reservar la tarjeta) si antes pasa la comprobación de GPU de `Scheduler._card_free_for_assets()`; si no (una tarjeta NVIDIA con menos de `[gpu] need_gb` libres —18 GB por defecto—, Unity abierto, o la tarjeta reservada o pedida), quedará en cola indefinidamente esperando la tarjeta y habrá que cancelarlo con `orq ticket cancel`.
