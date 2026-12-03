# Contribuir a orq

¡Gracias por tu interés en contribuir a **orq**! Antes de empezar, conviene revisar [`docs/arquitectura.md`](docs/arquitectura.md) para ubicarte en el código.

## Entorno de desarrollo

Requisitos: Python 3.12+, [uv](https://docs.astral.sh/uv/) y git.

```bash
uv sync
```

## Pruebas

- **Python (`orq`):**

  ```bash
  uv run pytest
  ```

  Las pruebas no gastan cuota de IA: usan un CLI simulado (`tests/fakes/fake_cli.py`) y flujos capturados (`tests/fixtures/`).

- **Relé (`relay/`):**

  ```bash
  node --test relay/test/
  ```

  (Con Bun instalado también puedes ejecutar `bun test` dentro de `relay/`.)

- **App de Android (`android/`):** si modificas el código Java, ejecuta `.\android\test.ps1` (solo requiere un JDK).

## Estilo y convenciones

- **Idioma para la persona:** todo texto visible para quien usa `orq` (interfaz de terminal, app web/Android, ayuda del CLI, avisos, mensajes de error y documentación) va **en español**.
- **Código y comentarios:** los identificadores internos, *docstrings* y comentarios en Python (`src/orq/`) y TypeScript (`relay/src/`) van **en inglés**, siguiendo el estilo existente del repositorio.
- **Sin dependencias innecesarias:** `relay/` no tiene paquetes de npm y `android/` no usa bibliotecas externas; procura mantener esa ligereza.
- **TUI (Textual):** evita reutilizar nombres de atributos internos de `textual.app.App` (puedes comprobarlo con `hasattr(App(), nombre)`).

## Cómo se integran las contribuciones

Este repositorio público es una exportación limpia del repositorio de origen (sin historial interno), generada desde un commit concreto con [`tools/publico/exportar.py`](tools/publico/exportar.py) y la lista blanca [`tools/publico/publico.allow`](tools/publico/publico.allow). Las contribuciones aceptadas mediante *pull request* o parche se integran en el repositorio de origen y vuelven a publicarse aquí en la siguiente exportación, bajo la licencia Apache-2.0 ([`LICENSE`](LICENSE)).

Cada exportación pasa cuatro compuertas automáticas antes de salir:

- **`gitleaks`** con `.gitleaks.toml`.
- **Lista externa de términos prohibidos** (fuera del repositorio).
- **Compuerta de restos genéricos** (`restos`): rechaza rutas absolutas de usuario fuera de los nombres de ejemplo permitidos, letras de unidad distintas de `C:` seguidas de carpeta, modelos concretos de hardware por palabra completa y frases de medición personal, informando solo `archivo:línea` y categoría.
- **Pruebas completas** en una copia limpia (Python y relé).

Para publicar en un solo paso sobre un clon local ya existente del repositorio público (con todas las compuertas activas, identidad configurada en `[publico]` de `config.toml` o mediante `--autor`/`--correo`, nunca el usuario global de git, y sin líneas de sesión en el commit):

```bash
uv run python tools/publico/exportar.py --publicar <carpeta-del-clon> --mensaje "Resumen del cambio"
```

Sin `--push`, deja el commit listo tras mostrar `git diff --stat` e indica cómo subirlo; añadiendo `--push`, sube la rama actual del clon a su remoto. El guion nunca crea repositorios ni modifica su visibilidad.

- No incluyas secretos, credenciales ni datos personales en tus cambios ni en las pruebas.
- Respeta los lineamientos de marca de [`TRADEMARKS.md`](TRADEMARKS.md).
- Para vulnerabilidades de seguridad, sigue [`SECURITY.md`](SECURITY.md) en privado.
