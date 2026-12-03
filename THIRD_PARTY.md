# Componentes y licencias de terceros

Este documento recoge las fuentes tipográficas, iconos y dependencias de terceros utilizados en **orq**, junto con sus licencias.

---

## Fuentes tipográficas

Ubicadas en `marca/fuentes/` y `relay/web/fuentes/` (subconjuntos `woff2` tomados de `@fontsource` 5.3.0 y archivos `ttf` estáticos), acompañadas de sus textos completos de licencia:

| Fuente | Titular / Origen | Licencia | Archivo de licencia |
| --- | --- | --- | --- |
| **Inter** | Copyright 2020 The Inter Project Authors (`https://github.com/rsms/inter`) | SIL Open Font License 1.1 (OFL-1.1) | `marca/fuentes/OFL-Inter.txt`, `relay/web/fuentes/OFL-Inter.txt` |
| **Space Grotesk** | Copyright 2020 The Space Grotesk Project Authors (`https://github.com/floriankarsten/space-grotesk`) | SIL Open Font License 1.1 (OFL-1.1) | `marca/fuentes/OFL-SpaceGrotesk.txt`, `relay/web/fuentes/OFL-SpaceGrotesk.txt` |

---

## Iconos y logos de laboratorios y motores

Ubicados en `relay/web/icons/marcas/` (ver detalle completo en `relay/web/icons/marcas/FUENTE.md`):

| Paquete | Versión | Origen | Licencia |
| --- | --- | --- | --- |
| **`@lobehub/icons-static-svg`** | 1.106.0 | `https://github.com/lobehub/lobe-icons` | MIT |

Las marcas representadas en dichos SVG (Anthropic, Google, OpenAI, Alibaba/Qwen, Meta, Mistral, DeepSeek, Microsoft, xAI, Zhipu, Moonshot, IBM, NVIDIA, Cohere, Stability, Claude Code, Antigravity, Codex, Ollama) pertenecen a sus respectivos titulares y se emplean solo de manera descriptiva.

---

## Dependencias de Python (`pyproject.toml` y `uv.lock`)

Versiones y licencias verificadas en los metadatos instalados del entorno (`.dist-info/METADATA`):

### Dependencias directas de ejecución

| Paquete | Versión en `uv.lock` | Licencia |
| --- | --- | --- |
| `cryptography` | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| `psutil` | 7.2.2 | BSD-3-Clause |
| `pydantic` | 2.14.4 | MIT |
| `textual` | 8.2.8 | MIT |
| `tomlkit` | 0.15.3 | MIT |

### Dependencias directas de desarrollo

| Paquete | Versión en `uv.lock` | Licencia |
| --- | --- | --- |
| `pytest` | 9.2.0 | MIT |
| `pytest-asyncio` | 1.5.0 | Apache-2.0 |

### Sistema de construcción (`[build-system]`)

| Paquete | Versión | Licencia |
| --- | --- | --- |
| `hatchling` | — | por confirmar |

### Dependencias transitivas (`uv.lock`)

| Paquete | Versión en `uv.lock` | Licencia |
| --- | --- | --- |
| `annotated-types` | 0.8.0 | MIT |
| `cffi` | 2.1.1 | MIT-0 |
| `colorama` | 0.4.6 | BSD-3-Clause |
| `iniconfig` | 2.3.1 | MIT |
| `linkify-it-py` | 2.2.0 | MIT |
| `markdown-it-py` | 4.3.0 | MIT |
| `mdit-py-plugins` | 0.7.0 | MIT |
| `mdurl` | 0.1.2 | MIT |
| `packaging` | 26.3 | Apache-2.0 OR BSD-2-Clause |
| `platformdirs` | 4.14.7 | MIT |
| `pluggy` | 1.7.0 | MIT |
| `pycparser` | 3.12 | BSD-3-Clause |
| `pydantic-core` | 2.50.5 | MIT |
| `pygments` | 2.21.0 | BSD-2-Clause |
| `rich` | 15.0.0 | MIT |
| `typing-extensions` | 4.16.0 | PSF-2.0 |
| `typing-inspection` | 0.4.5 | MIT |

---

## Relé (`relay/package.json`)

El relé (`orq-relay`) **no tiene dependencias de npm**: utiliza únicamente las APIs integradas de **Bun** en ejecución (y `node:test` / `node:sqlite` en las pruebas con Node.js).

## App de Android (`android/`)

La app de Android se compila directamente en Java contra el framework de Android, **sin bibliotecas de terceros**.
