# Logos de laboratorios y motores

Los SVG de esta carpeta son los logos oficiales de cada marca, tal como los publica el paquete
**`@lobehub/icons-static-svg`**, versión **1.106.0**, licencia **MIT**
(<https://github.com/lobehub/lobe-icons>). No están redibujados. Las marcas son de sus dueños: aquí
solo se usan para decir qué laboratorio entrenó un modelo y por qué motor corre.

La app los enseña con `<img src>` (la CSP lo permite: `img-src 'self'`). Qué archivo toca a cada uno
lo dice `relay/web/labs.js` (`LAB_LOGO` y `ENGINES`); un laboratorio sin logo enseña su letra de siempre.

## Los de un solo color

`anthropic`, `openai`, `xai`, `ollama`, `moonshot` e `ibm` vienen en el paquete pintados con
`currentColor`, y una imagen no hereda color: saldrían negros. De cada uno hay dos archivos, idénticos
al original salvo esa palabra (una sola aparición en cada archivo):

- `<nombre>-blanco.svg`: `currentColor` → `#FFFFFF`, para el tema oscuro.
- `<nombre>-negro.svg`: `currentColor` → `#111318`, para el tema claro.

`style.css` enseña el que toca (`.mk-dark` / `.mk-light`). Los demás (`*-color.svg`) son copia exacta.

## Laboratorios

| Laboratorio (`labs.js`) | Archivo del paquete | Aquí |
|---|---|---|
| `anthropic` | `icons/anthropic.svg` | `anthropic-blanco.svg`, `anthropic-negro.svg` |
| `google` | `icons/google-color.svg` | `google-color.svg` |
| `openai` | `icons/openai.svg` | `openai-blanco.svg`, `openai-negro.svg` |
| `alibaba` (Qwen) | `icons/qwen-color.svg` | `qwen-color.svg` |
| `meta` | `icons/meta-color.svg` | `meta-color.svg` |
| `mistral` | `icons/mistral-color.svg` | `mistral-color.svg` |
| `deepseek` | `icons/deepseek-color.svg` | `deepseek-color.svg` |
| `microsoft` (Phi) | `icons/microsoft-color.svg` | `microsoft-color.svg` |
| `xai` | `icons/xai.svg` | `xai-blanco.svg`, `xai-negro.svg` |
| `zhipu` (GLM) | `icons/zhipu-color.svg` | `zhipu-color.svg` |
| `moonshot` (Kimi) | `icons/moonshot.svg` | `moonshot-blanco.svg`, `moonshot-negro.svg` |
| `ibm` | `icons/ibm.svg` | `ibm-blanco.svg`, `ibm-negro.svg` |
| `nvidia` | `icons/nvidia-color.svg` | `nvidia-color.svg` |
| `cohere` | `icons/cohere-color.svg` | `cohere-color.svg` |
| `stability` | `icons/stability-color.svg` | `stability-color.svg` |

## Motores

| Motor (`engine`) | Nombre en la app | Archivo del paquete | Aquí |
|---|---|---|---|
| `claude` | Claude Code | `icons/claudecode-color.svg` | `claudecode-color.svg` |
| `agy` | Antigravity | `icons/antigravity-color.svg` | `antigravity-color.svg` |
| `codex` | Codex | `icons/codex-color.svg` | `codex-color.svg` |
| `ollama` | Ollama | `icons/ollama.svg` | `ollama-blanco.svg`, `ollama-negro.svg` |

## Para actualizarlos

Fuera del repo: `npm pack @lobehub/icons-static-svg@<versión>`, descomprimir, copiar de `package/icons/`
los archivos de las tablas y rehacer los dos tonos de los de un solo color. Si se añade un archivo,
va también a `SHELL` en `relay/web/sw.js` (y sube `VERSION`).
