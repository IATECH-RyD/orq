"""Which laboratory trained a model.

The cross-review rule compares laboratories, not CLIs: ``agy`` also serves
Claude and GPT models, so "different CLI" does not mean "different lab".
"""

from __future__ import annotations

import re

ANTHROPIC = "anthropic"
GOOGLE = "google"
OPENAI = "openai"
ALIBABA = "alibaba"
META = "meta"
MISTRAL = "mistral"
DEEPSEEK = "deepseek"
MICROSOFT = "microsoft"
XAI = "xai"
ZHIPU = "zhipu"
MOONSHOT = "moonshot"
IBM = "ibm"
NVIDIA = "nvidia"
COHERE = "cohere"
STABILITY = "stability"
UNKNOWN = "unknown"

#: lab -> (one-letter badge, display name, Rich colour)
LABS: dict[str, tuple[str, str, str]] = {
    ANTHROPIC: ("A", "Anthropic", "#e0825c"),     # the orange Claude is drawn in
    GOOGLE: ("G", "Google", "#5b9dff"),           # Gemini's blue
    OPENAI: ("O", "OpenAI", "#19c39a"),
    ALIBABA: ("Q", "Alibaba (Qwen)", "#b48cf2"),
    META: ("M", "Meta", "#f2c14e"),
    MISTRAL: ("S", "Mistral", "#ff8fa3"),
    DEEPSEEK: ("D", "DeepSeek", "#7c8cff"),
    MICROSOFT: ("P", "Microsoft (Phi)", "#6fc3df"),
    XAI: ("X", "xAI", "#c0c0c0"),
    ZHIPU: ("Z", "Zhipu (GLM)", "#8fd694"),
    MOONSHOT: ("K", "Moonshot (Kimi)", "#d6a8ff"),
    IBM: ("I", "IBM", "#7aa7ff"),
    NVIDIA: ("N", "NVIDIA", "#9bd65b"),
    COHERE: ("C", "Cohere", "#ffb38a"),
    STABILITY: ("T", "Stability AI", "#a78bfa"),
    UNKNOWN: ("?", "Desconocido", "grey50"),
}

_CLAUDE_ALIASES = {"fable", "opus", "sonnet", "haiku", "mythos"}

#: name prefix -> lab, for open models. The lab is whoever trained them, wherever they run.
_PREFIXES: list[tuple[tuple[str, ...], str]] = [
    (("gemini", "gemma", "codegemma"), GOOGLE),
    (("gpt", "o1", "o3", "o4", "codex"), OPENAI),
    (("qwen", "qwq", "z-image", "z_image", "wan"), ALIBABA),
    (("sdxl", "sd_xl", "sd3", "stable-diffusion", "stable_diffusion"), STABILITY),
    (("trellis",), MICROSOFT),
    (("llama", "codellama"), META),
    (("mistral", "mixtral", "codestral", "devstral", "magistral", "ministral"), MISTRAL),
    (("deepseek",), DEEPSEEK),
    (("phi",), MICROSOFT),
    (("grok",), XAI),
    (("glm",), ZHIPU),
    (("kimi",), MOONSHOT),
    (("granite",), IBM),
    (("nemotron",), NVIDIA),
    (("command-r", "command-a", "aya"), COHERE),
]

#: prefixes declared by the user in ``[labs]``, checked before the built-in ones
_declared: dict[str, str] = {}


def declare(mapping: dict[str, str] | None) -> None:
    """Replace the user's own ``prefix -> lab`` table (from ``[labs]`` in the configuration)."""
    _declared.clear()
    for prefix, lab in (mapping or {}).items():
        if prefix and lab:
            _declared[str(prefix).strip().lower()] = str(lab).strip().lower()


def _bare(model: str) -> str:
    """Model name without registry or owner: ``hf.co/someone/Qwen3-GGUF:Q4`` -> ``qwen3-gguf:q4``."""
    return model.strip().lower().rsplit("/", 1)[-1]


def lab_of(model: str | None) -> str:
    """Laboratory of a model id or alias. Unknown ids are ``UNKNOWN``, never guessed."""
    if not model:
        return UNKNOWN
    full = model.strip().lower()
    m = _bare(model)
    for prefix, lab in sorted(_declared.items(), key=lambda item: -len(item[0])):
        if full.startswith(prefix) or m.startswith(prefix):
            return lab
    if m in _CLAUDE_ALIASES or m.startswith("claude"):
        return ANTHROPIC
    for prefixes, lab in _PREFIXES:
        if m.startswith(prefixes):
            return lab
    return UNKNOWN


def badge(lab: str) -> str:
    return f"[{LABS.get(lab, LABS[UNKNOWN])[0]}]"


def lab_name(lab: str) -> str:
    known = LABS.get(lab)
    if known is not None:
        return known[1]
    return lab.capitalize() if lab else LABS[UNKNOWN][1]      # a lab the user declared by name


def lab_color(lab: str) -> str:
    return LABS.get(lab, LABS[UNKNOWN])[2]


def same_lab(model_a: str | None, model_b: str | None) -> bool:
    """True when both models are known to come from the same lab.

    Two unknown models are treated as the same lab: the rule exists to
    guarantee independence, and independence cannot be shown for them.
    """
    a, b = lab_of(model_a), lab_of(model_b)
    return a == b


# -- who signed a commit ---------------------------------------------------

#: what a commit trailer or author line must contain to count as a lab's signature
_SIGNATURES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"anthropic\.com|\bclaude\b", re.I), ANTHROPIC),
    (re.compile(r"\bgemini\b|\bantigravity\b|\bjules\b|google-labs", re.I), GOOGLE),
    (re.compile(r"\bopenai\b|\bchatgpt\b|\bcodex\b|\bgpt-", re.I), OPENAI),
    (re.compile(r"\bqwen\b", re.I), ALIBABA),
    (re.compile(r"\bdeepseek\b", re.I), DEEPSEEK),
    (re.compile(r"\bmistral\b|\bdevstral\b|\bcodestral\b", re.I), MISTRAL),
]

_TRAILER = re.compile(r"^\s*(co-authored-by|generated-by|assisted-by|author)\s*:\s*(.+)$", re.I)


def labs_signing(text: str) -> dict[str, str]:
    """Labs whose models signed the given commit text, with the line that says so.

    Only trailer lines count (``Co-Authored-By:`` and the like): a commit *about* Claude is not a
    commit *by* Claude.
    """
    found: dict[str, str] = {}
    for line in text.splitlines():
        m = _TRAILER.match(line)
        if not m:
            continue
        who = m.group(2).strip()
        for pattern, lab in _SIGNATURES:
            if pattern.search(who) and lab not in found:
                found[lab] = line.strip()
    return found
