"""What a project already uses for its agents, found on disk, and how each engine gets it.

A project that was started with Claude Code, Antigravity (agy), Gemini CLI, Codex, Cursor or Copilot
already carries instructions, rules, roles, skills, hooks, permissions, MCP servers and notes left
between sessions. orq finds them (``scan``), says what it found (``describe``), and, once the person
adopts them (the ``[kit]`` section of the profile), hands each agent only the part its task needs:

- Claude Code loads its own files by itself (it runs inside the project or its worktree); orq only
  opens the tools a role needs to use them (skills, subagents, MCP).
- Engines that do not read Claude Code's files (agy, Codex, local models) get them translated: the
  instruction file and the rules that apply to the files they touch go into their reading list, the
  skills as a short index (name, what for, where) to open only when the task needs one, the role's
  definition when the ticket names a role, and the project's command permissions in their own format.

Nothing here writes to the project.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

#: instruction files each tool reads from the root of a project
INSTRUCTION_FILES = {
    "CLAUDE.md": "Claude Code", "CLAUDE.local.md": "Claude Code (local)", ".claude/CLAUDE.md": "Claude Code",
    "AGENTS.md": "Antigravity / Codex", "AGENTS.override.md": "Codex", "GEMINI.md": "Gemini CLI",
    ".github/copilot-instructions.md": "Copilot", ".cursorrules": "Cursor", ".windsurfrules": "Windsurf",
}
#: folders whose markdown files are rules, by tool
RULE_DIRS = {".claude/rules": "Claude Code", ".agent/rules": "Antigravity", ".agents/rules": "Antigravity",
             ".cursor/rules": "Cursor", ".github/instructions": "Copilot", ".windsurf/rules": "Windsurf"}
ROLE_DIRS = {".claude/agents": "Claude Code", ".agent/agents": "Antigravity", ".agents/agents": "Antigravity",
             ".gemini/agents": "Gemini CLI"}
SKILL_DIRS = {".claude/skills": "Claude Code", ".agent/skills": "Antigravity", ".agents/skills": "Antigravity"}
COMMAND_DIRS = {".claude/commands": "Claude Code", ".agent/workflows": "Antigravity", ".agents/workflows": "Antigravity",
                ".gemini/commands": "Gemini CLI"}
#: notes one session leaves to the next, by common names
HANDOFF_NAMES = ("relevo", "handoff", "handover", "traspaso")


@dataclass
class Rule:
    path: str
    source: str
    globs: list[str] = field(default_factory=list)

    def applies_to(self, touched: list[str] | None) -> bool:
        if not self.globs:
            return True                     # a rule without paths applies everywhere
        return any(fnmatch.fnmatch(t.replace("\\", "/"), g) or fnmatch.fnmatch(t.replace("\\", "/") + "/x", g)
                   for t in touched or [] for g in self.globs)


@dataclass
class Role:
    name: str
    description: str
    path: str
    source: str
    model: str | None = None
    effort: str | None = None
    tools: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    memory_dir: str | None = None
    #: the only folders the role's own hook lets it write (``-AllowOnly "Tests/,docs/perf/"`` in its
    #: definition); empty: no such limit known
    writes_only: list[str] = field(default_factory=list)


#: a role's hook that limits where it writes, as a project writes it (a ticket that asks beyond it stops on it)
_ALLOW_ONLY = re.compile(r"""-AllowOnly\s+\\?["']([^"'\\]+)\\?["']""", re.IGNORECASE)


def writes_only(text: str) -> list[str]:
    found = _ALLOW_ONLY.search(text or "")
    return [p.strip().replace("\\", "/") for p in found.group(1).split(",") if p.strip()] if found else []


def allow_outside_role(allow: list[str], limits: list[str]) -> list[str]:
    """The ``--allow`` globs a role's hook would refuse: those that do not start inside one of its folders."""
    if not limits:
        return []
    out = []
    for glob in allow:
        plain = glob.replace("\\", "/").lstrip("./")
        # the hook checks the folder anywhere in the path (unity/.../Tests/x.cs is under Tests/)
        if not any(("/" + p.lstrip("/")) in ("/" + plain.replace("**/", "")) for p in limits):
            out.append(glob)
    return out


@dataclass
class Skill:
    name: str
    description: str
    path: str                               # the SKILL.md, relative to the project or absolute for user/plugin skills
    source: str


@dataclass
class Hook:
    event: str
    matcher: str
    command: str
    source: str


@dataclass
class Kit:
    root: Path
    tools: list[str] = field(default_factory=list)          # which agent tools left their mark
    instructions: list[tuple[str, str]] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    roles: list[Role] = field(default_factory=list)
    skills: list[Skill] = field(default_factory=list)
    commands: list[tuple[str, str]] = field(default_factory=list)
    hooks: list[Hook] = field(default_factory=list)
    allow: list[str] = field(default_factory=list)          # Claude Code permission rules
    deny: list[str] = field(default_factory=list)
    plugins: list[str] = field(default_factory=list)
    mcp: list[tuple[str, str]] = field(default_factory=list)  # (server, where it is declared)
    memories: list[tuple[str, str]] = field(default_factory=list)  # (path, what it is)
    resources: list[tuple[str, str]] = field(default_factory=list)  # (kind, detail)
    locks: list[str] = field(default_factory=list)          # named locks this project needs
    git: dict = field(default_factory=dict)
    local_only: list[str] = field(default_factory=list)     # config that is not in git (worktrees do not get it)

    @property
    def empty(self) -> bool:
        return not (self.instructions or self.rules or self.roles or self.skills or self.hooks or self.mcp
                    or self.memories or self.allow)

    def role(self, name: str) -> Role | None:
        key = name.strip().lower()
        return next((r for r in self.roles if r.name.lower() == key), None)


# -- reading files ---------------------------------------------------------------------

def frontmatter(text: str) -> dict:
    """The YAML-ish header of a markdown file: scalars, inline lists and indented lists. Enough for agent,
    skill and rule headers; not a YAML parser."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    data: dict = {}
    key = None
    for raw in text[3:end].splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith((" ", "\t")) and key is not None:
            item = raw.strip()
            if item.startswith("- "):
                value = item[2:].strip().strip("\"'")
                if not isinstance(data.get(key), list):
                    data[key] = []
                data[key].append(value)
            continue
        m = re.match(r"([A-Za-z0-9_-]+)\s*:\s*(.*)$", raw)
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if value.startswith("[") and value.endswith("]"):
            data[key] = [v.strip().strip("\"'") for v in value[1:-1].split(",") if v.strip()]
        elif value in ("", "|", ">"):
            data[key] = ""
        else:
            data[key] = value.strip("\"'")
    return data


def _listish(value) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str) and value:
        return [v.strip() for v in value.split(",") if v.strip()]
    return []


def _read(path: Path, limit: int = 20000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def claude_memory_dir(root: Path) -> Path:
    """Where Claude Code keeps its automatic memory for a project: the path with every character that is
    not a letter or a digit turned into '-'."""
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root.resolve()))
    return Path.home() / ".claude" / "projects" / slug / "memory"


# -- the scan ------------------------------------------------------------------------------

def scan(root: Path, *, user_level: bool = True) -> Kit:
    root = Path(root)
    kit = Kit(root=root)
    tools: set[str] = set()

    for name, tool in INSTRUCTION_FILES.items():
        if (root / name).is_file():
            kit.instructions.append((name, tool))
            tools.add(tool.split(" (")[0])

    for folder, tool in RULE_DIRS.items():
        for path in sorted((root / folder).rglob("*")) if (root / folder).is_dir() else []:
            if path.suffix.lower() not in (".md", ".mdc") or not path.is_file():
                continue
            meta = frontmatter(_read(path, 4000))
            globs = _listish(meta.get("paths") or meta.get("globs") or meta.get("applyTo"))
            kit.rules.append(Rule(_rel(root, path), tool, globs))
            tools.add(tool)

    for folder, tool in ROLE_DIRS.items():
        for path in sorted((root / folder).glob("*.md")) if (root / folder).is_dir() else []:
            text = _read(path, 6000)
            meta = frontmatter(text)
            name = meta.get("name") or path.stem
            memory = root / ".claude" / "agent-memory" / name
            kit.roles.append(Role(name=name, description=str(meta.get("description", ""))[:300], path=_rel(root, path),
                                  source=tool, model=meta.get("model") or None, effort=meta.get("effort") or None,
                                  tools=_listish(meta.get("tools")), skills=_listish(meta.get("skills")),
                                  memory_dir=_rel(root, memory) if memory.is_dir() else None,
                                  writes_only=writes_only(text)))
            tools.add(tool)

    for folder, tool in SKILL_DIRS.items():
        base = root / folder
        for path in sorted(base.glob("*/SKILL.md")) if base.is_dir() else []:
            meta = frontmatter(_read(path, 6000))
            kit.skills.append(Skill(meta.get("name") or path.parent.name, str(meta.get("description", ""))[:300],
                                    _rel(root, path), tool))
            tools.add(tool)

    for folder, tool in COMMAND_DIRS.items():
        base = root / folder
        for path in sorted(base.glob("*.md")) + sorted(base.glob("*.toml")) if base.is_dir() else []:
            kit.commands.append((_rel(root, path), tool))

    _claude_settings(root, kit, tools)
    if (root / ".mcp.json").is_file():
        try:
            servers = json.loads(_read(root / ".mcp.json")).get("mcpServers", {})
            kit.mcp += [(name, ".mcp.json") for name in servers]
        except ValueError:
            pass
    if (root / ".gemini" / "settings.json").is_file():
        tools.add("Gemini CLI")
        try:
            servers = json.loads(_read(root / ".gemini" / "settings.json")).get("mcpServers", {})
            kit.mcp += [(name, ".gemini/settings.json") for name in servers]
        except ValueError:
            pass
    if (root / ".codex").is_dir():
        tools.add("Codex")

    # notes that sessions leave to each other
    for base in (root / ".claude", root / "docs", root):
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            low = child.name.lower()
            if child.is_dir() and any(h in low for h in HANDOFF_NAMES):
                main = next((p for p in sorted(child.glob("*.md")) if p.stem.lower() in ("relevo", "handoff", "readme", "index")),
                            None) or next(iter(sorted(child.glob("*.md"))), None)
                kit.memories.append((_rel(root, main or child), f"relevo entre sesiones ({_rel(root, child)}/)"))
            elif child.is_file() and child.suffix.lower() == ".md" and any(h in low for h in HANDOFF_NAMES):
                kit.memories.append((_rel(root, child), "relevo entre sesiones"))
    for role in kit.roles:
        if role.memory_dir:
            kit.memories.append((role.memory_dir, f"memoria del rol {role.name}"))
    if user_level:
        auto = claude_memory_dir(root) / "MEMORY.md"
        if auto.is_file():
            kit.memories.append((str(auto), "memoria automática de Claude Code"))
        _user_level(root, kit)

    _resources(root, kit)
    _git(root, kit)
    kit.tools = sorted(tools)
    return kit


def _claude_settings(root: Path, kit: Kit, tools: set[str]) -> None:
    for name in (".claude/settings.json", ".claude/settings.local.json"):
        path = root / name
        if not path.is_file():
            continue
        tools.add("Claude Code")
        if name.endswith("local.json"):
            kit.local_only.append(name)
        try:
            data = json.loads(_read(path, 200000))
        except ValueError:
            continue
        perms = data.get("permissions") or {}
        kit.allow += [r for r in perms.get("allow", []) if r not in kit.allow]
        kit.deny += [r for r in perms.get("deny", []) if r not in kit.deny]
        for event, entries in (data.get("hooks") or {}).items():
            for entry in entries or []:
                for hook in entry.get("hooks", []) if isinstance(entry, dict) else []:
                    kit.hooks.append(Hook(event, entry.get("matcher", ""), str(hook.get("command", "")), name))
        kit.plugins += [p for p, on in (data.get("enabledPlugins") or {}).items() if on and p not in kit.plugins]
        for server in data.get("enabledMcpjsonServers") or []:
            kit.mcp.append((server, name))


def _user_level(root: Path, kit: Kit) -> None:
    """Skills and MCP servers that Claude Code would bring from the user's own setup into this project."""
    home = Path.home() / ".claude"
    for path in sorted((home / "skills").glob("*/SKILL.md")) if (home / "skills").is_dir() else []:
        meta = frontmatter(_read(path, 6000))
        kit.skills.append(Skill(meta.get("name") or path.parent.name, str(meta.get("description", ""))[:300],
                                str(path), "Claude Code (usuario)"))
    installed = home / "plugins" / "installed_plugins.json"
    if kit.plugins and installed.is_file():
        try:
            data = json.loads(_read(installed, 500000))
        except ValueError:
            data = {}
        entries = data.get("plugins", data) if isinstance(data, dict) else {}
        for plugin in kit.plugins:
            for entry in entries.get(plugin, []) if isinstance(entries.get(plugin), list) else [entries.get(plugin) or {}]:
                where = Path(str((entry or {}).get("installPath", "")))
                for path in sorted((where / "skills").glob("*/SKILL.md")) if where and (where / "skills").is_dir() else []:
                    meta = frontmatter(_read(path, 6000))
                    name = meta.get("name") or path.parent.name
                    kit.skills.append(Skill(f"{plugin.split('@')[0]}:{name}", str(meta.get("description", ""))[:300],
                                            str(path), f"plugin {plugin}"))
    config = Path.home() / ".claude.json"
    if config.is_file():
        try:
            data = json.loads(_read(config, 5_000_000))
        except ValueError:
            data = {}
        for name in (data.get("mcpServers") or {}):
            kit.mcp.append((name, "Claude Code (usuario)"))
        project = (data.get("projects") or {}).get(str(root.resolve()).replace("\\", "/")) or \
            (data.get("projects") or {}).get(str(root.resolve())) or {}
        for name in (project.get("mcpServers") or {}):
            kit.mcp.append((name, "Claude Code (este proyecto)"))


def _resources(root: Path, kit: Kit) -> None:
    """Shared things agents would fight over: an engine editor, a phone, the main branch."""
    text = " ".join(kit.allow + [h.command for h in kit.hooks] + [s.name for s in kit.skills]).lower()
    for depth_glob in ("ProjectSettings/ProjectVersion.txt", "*/ProjectSettings/ProjectVersion.txt",
                       "*/*/ProjectSettings/ProjectVersion.txt"):
        for path in root.glob(depth_glob):
            version = re.search(r"m_EditorVersion:\s*(\S+)", _read(path, 2000))
            kit.resources.append(("Unity", f"{_rel(root, path.parent.parent) or '.'} (Editor {version.group(1) if version else '?'})"))
    if (root / "project.godot").is_file() or any(root.glob("*/project.godot")):
        kit.resources.append(("Godot", "project.godot"))
    if any(root.glob("*.uproject")) or any(root.glob("*/*.uproject")):
        kit.resources.append(("Unreal", "*.uproject"))
    if "adb" in text or any("android" in s.name.lower() or "device" in s.name.lower() for s in kit.skills):
        kit.resources.append(("Android", "adb y un teléfono conectado"))
    if "blender" in text or any("blender" in s.name.lower() for s in kit.skills):
        kit.resources.append(("Blender", "exportación de modelos"))
    kinds = {k for k, _ in kit.resources}
    if kinds & {"Unity", "Godot", "Unreal"}:
        kit.locks.append(next(k for k in ("Unity", "Godot", "Unreal") if k in kinds).lower())
    if "Android" in kinds:
        kit.locks += ["adb", "phone"]


def _git(root: Path, kit: Kit) -> None:
    head = root / ".git" / "HEAD"
    if head.is_file():
        ref = _read(head, 200).strip()
        kit.git["branch"] = ref.split("refs/heads/")[-1] if ref.startswith("ref:") else ref[:10]
        worktrees = root / ".git" / "worktrees"
        kit.git["worktrees"] = len([p for p in worktrees.iterdir() if p.is_dir()]) if worktrees.is_dir() else 0


# -- what each engine gets ---------------------------------------------------------------------

#: tools Claude Code needs to use a project's skills, subagents and plan list
CLAUDE_KIT_TOOLS = ("Skill", "Task", "TodoWrite")


def skill_index(kit: Kit, *, wanted: list[str] | None = None) -> str:
    """Skills as a short index for an engine that cannot load them: each one is a line, the agent opens
    the file only when the task needs it. ``wanted`` puts a role's own skills first."""
    if not kit.skills:
        return ""
    first = [s for s in kit.skills if wanted and s.name in wanted]
    own = [s for s in kit.skills if s not in first and not s.source.startswith(("plugin", "Claude Code (usuario)"))]
    lines = [f"- **{s.name}** (`{s.path}`): {shorten(s.description, 140)}" for s in first + own]
    # Plugin and user skills are many and general: their names and folder are enough to find one.
    groups: dict[str, list[Skill]] = {}
    for s in kit.skills:
        if s not in first and s not in own:
            groups.setdefault(s.source, []).append(s)
    for source, items in groups.items():
        folder = Path(items[0].path).parent.parent
        lines.append(f"- {source}, en `{folder}`: " + ", ".join(s.name.split(":")[-1] for s in items))
    return ("\n## Skills del proyecto\nGuías para tareas concretas. Ábrelas solo si tu tarea es de ese tipo y "
            "sigue sus pasos como si fueran instrucciones del proyecto.\n" + "\n".join(lines) + "\n")


def role_brief(kit: Kit, role: Role) -> str:
    """For an engine that cannot load the role as a subagent: who it is and where its definition is."""
    memory = f" Su memoria está en `{role.memory_dir}`." if role.memory_dir else ""
    return (f"\n## Tu rol en este proyecto: {role.name}\n{shorten(role.description, 400)}\n"
            f"Su definición completa, con sus reglas, está en `{role.path}`: léela antes de empezar.{memory}\n")


def rules_for(kit: Kit, touched: list[str] | None, engine: str) -> list[str]:
    """The rule files an agent should read. Claude Code loads its own .claude/rules itself."""
    out = []
    for rule in kit.rules:
        if engine == "claude" and rule.source == "Claude Code":
            continue
        if rule.applies_to(touched):
            out.append(rule.path)
    return out


_CLAUDE_RULE = re.compile(r"^(Bash|PowerShell)\((.*)\)$")


def _regex_literal(text: str) -> str:
    """Escape what RE2 (agy's regexes) reads as syntax; a space stays a space (RE2 rejects ``\\ ``)."""
    return "".join("\\" + c if c in ".^$|?*+()[]{}\\" else c for c in text)


def agy_command_rule(pattern: str) -> str:
    """A Claude Code rule's content (``git status*``, ``npm test:*``) as an agy ``command(regex:...)`` rule.

    Measured on agy 1.5.20: ``command(git push*)`` and ``command(git push)`` stop nothing (the
    ``*`` is literal and there is no prefix match); ``command(regex:^git push.*)`` does, and wins over a
    PreToolUse hook that allows. Only ``command(*)`` worked before.
    """
    text = pattern.strip()
    if text == "*":
        return "command(*)"
    for tail in (":*", "*"):
        if text.endswith(tail):
            return f"command(regex:^{_regex_literal(text[: -len(tail)].rstrip())}.*)"
    return f"command(regex:^{_regex_literal(text)}$)"


def command_rules(rules: list[str]) -> list[str]:
    """Claude Code's ``Bash(...)``/``PowerShell(...)`` permission rules as agy ``command(...)`` rules."""
    out = []
    for rule in rules:
        m = _CLAUDE_RULE.match(rule.strip())
        if m:
            converted = agy_command_rule(m.group(2))
            if converted not in out:
                out.append(converted)
    return out


def describe(kit: Kit) -> list[str]:
    """What was found, in plain words, for the person to decide."""
    out = []
    if kit.tools:
        out.append("Herramientas que ya trabajaron aquí: " + ", ".join(kit.tools))
    if kit.instructions:
        out.append("Instrucciones: " + ", ".join(f"{p} ({t})" for p, t in kit.instructions))
    if kit.rules:
        scoped = sum(1 for r in kit.rules if r.globs)
        out.append(f"Reglas: {len(kit.rules)} ({scoped} solo para ciertas rutas): " +
                   ", ".join(Path(r.path).stem for r in kit.rules[:12]) + ("…" if len(kit.rules) > 12 else ""))
    if kit.roles:
        out.append(f"Roles (agentes con nombre): {len(kit.roles)}: " +
                   ", ".join(f"{r.name}" + (f" [{r.model}]" if r.model else "") for r in kit.roles))
    if kit.skills:
        local = [s for s in kit.skills if not s.source.startswith(("plugin", "Claude Code (usuario)"))]
        other = len(kit.skills) - len(local)
        out.append(f"Skills: {len(local)} del proyecto" + (f" y {other} de plugins o del usuario" if other else "") + ": " +
                   ", ".join(s.name for s in local[:14]) + ("…" if len(local) > 14 else ""))
    if kit.commands:
        out.append(f"Comandos o flujos guardados: {len(kit.commands)}")
    if kit.hooks:
        events = sorted({h.event for h in kit.hooks})
        out.append(f"Hooks: {len(kit.hooks)} ({', '.join(events)}); Claude los ejecuta solo, otros motores no")
    if kit.allow or kit.deny:
        out.append(f"Permisos: {len(kit.allow)} reglas de permitir y {len(kit.deny)} de denegar")
    if kit.plugins:
        out.append("Plugins: " + ", ".join(kit.plugins))
    if kit.mcp:
        out.append("Servidores MCP: " + ", ".join(f"{n} ({w})" for n, w in kit.mcp))
    if kit.memories:
        out.append("Memoria y relevos: " + "; ".join(f"{what}: {path}" for path, what in kit.memories[:8]))
    if kit.resources:
        out.append("Recursos compartidos: " + ", ".join(f"{k} — {d}" for k, d in kit.resources))
    if kit.locks:
        out.append("Cerrojos que propone orq: " + ", ".join(kit.locks))
    if kit.local_only:
        out.append("Solo en esta máquina (no llega a las carpetas de trabajo): " + ", ".join(kit.local_only))
    if kit.git:
        out.append(f"Git: rama {kit.git.get('branch', '?')}, {kit.git.get('worktrees', 0)} carpetas de trabajo abiertas")
    return out


def shorten(text: str, width: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def kit_for(profile) -> Kit | None:
    """The project's kit when the person adopted it (``[kit] adopted``), scanned once per process."""
    spec = getattr(profile, "kit", None)
    if spec is None or not spec.adopted:
        return None
    key = (str(profile.root), os.environ.get("ORQ_HOME", ""))
    cached = _CACHE.get(key)
    if cached is None:
        cached = _CACHE[key] = scan(profile.root)
    return cached


_CACHE: dict[tuple, Kit] = {}


def session_notes(profile) -> tuple[list[str], Path | None]:
    """What earlier sessions left for the next one, as a Maestro needs it: the handoff files inside the
    project, and the index of Claude Code's own memory of this project, which lives outside it and which
    only a Claude Code session opened in that folder would load by itself."""
    found = kit_for(profile)
    if found is None or not profile.kit.memories:
        return [], None
    inside: list[str] = []
    index: Path | None = None
    for path, what in found.memories:
        if "memoria del rol" in what:
            continue
        candidate = Path(path)
        if candidate.is_absolute():
            if candidate.is_file():
                index = candidate
        elif path not in inside:
            inside.append(path)
    return inside, index


def forget() -> None:
    _CACHE.clear()


# -- adopting -----------------------------------------------------------------------------------

#: what the person can say yes or no to, in the order it is asked
CHOICES = ("rules", "roles", "skills", "memories", "permissions", "mcp", "locks")
CHOICE_LABELS = {
    "rules": "reglas", "roles": "roles", "skills": "skills", "memories": "memoria y relevos",
    "permissions": "permisos", "mcp": "servidores MCP", "locks": "cerrojos",
}


def offered(kit: Kit) -> list[str]:
    """The choices that make sense for this project: only what was found."""
    present = {
        "rules": bool(kit.rules), "roles": bool(kit.roles), "skills": bool(kit.skills),
        "memories": bool(kit.memories), "permissions": bool(kit.allow or kit.deny),
        "mcp": bool(kit.mcp), "locks": bool(kit.locks),
    }
    return [c for c in CHOICES if present[c]]


def plan(kit: Kit, chosen: list[str]) -> list[str]:
    """How orq will use each adopted thing, engine by engine, so nothing is a surprise."""
    out = []
    if kit.instructions:
        files = ", ".join(p for p, _ in kit.instructions)
        out.append(f"Instrucciones ({files}): cada motor lee las suyas; al que no las carga, orq se las pone como "
                   f"primera lectura. Esto ya lo hace orq siempre.")
    if "rules" in chosen:
        out.append("Reglas: Claude las carga solo; a Gemini, Codex y modelos locales orq les pasa solo las que "
                   "afectan a los archivos que tocan.")
    if "roles" in chosen:
        out.append("Roles: un ticket puede pedir uno con --as <rol>. Claude lo ejecuta como su propio subagente; "
                   "a los demás motores orq les da la definición del rol como encargo.")
    if "skills" in chosen:
        out.append("Skills: Claude recibe la herramienta Skill; los demás, un índice corto (nombre, para qué y ruta) "
                   "y leen la guía entera solo cuando la tarea lo pide.")
    if "memories" in chosen:
        out.append("Memoria y relevos: el Maestro y quien investiga reciben dónde están, para consultarlos; no se "
                   "copian en cada encargo.")
    if "permissions" in chosen:
        out.append("Permisos: Claude usa los del proyecto tal cual; a Gemini (agy) y Codex orq se los traduce "
                   "(permitir y denegar comandos), así también pueden escribir código con las mismas fronteras.")
    if "mcp" in chosen:
        out.append("MCP: los agentes de Claude que escriben ven todos tus servidores, no solo los del proyecto.")
    if "locks" in chosen:
        out.append(f"Cerrojos {', '.join(kit.locks)}: un ticket que los nombre (--lock) espera a que estén libres; "
                   "otras sesiones los piden con orq lock.")
    if "memories" in chosen or "locks" in chosen:
        out.append("Carpetas de trabajo: lo que está fuera de git y los agentes usan (relevo, memoria de cada rol) se "
                   "enlaza con el checkout principal, y la caché de paquetes del motor se siembra para no reimportarla. "
                   "Bórralas con orq worktree remove, que quita los enlaces sin tocar lo que hay detrás.")
    if kit.hooks:
        out.append("Hooks: Claude los sigue ejecutando solo. Con otros motores no corren; las comprobaciones que "
                   "importen deben ir como compuertas ([gates]) del perfil.")
    return out


def adoption_changes(kit: Kit, chosen: list[str], when: str, current_extra: list[str] | None = None) -> dict:
    """The profile sections to write for what the person chose."""
    changes: dict = {"kit": {"adopted": True, "adopted_at": when}}
    for c in ("rules", "roles", "skills", "memories", "permissions"):
        changes["kit"][c] = c in chosen
    extra = list(current_extra or [])
    if "skills" in chosen or "roles" in chosen:
        extra += [t for t in CLAUDE_KIT_TOOLS if t not in extra]
    agents: dict = {}
    if extra:
        agents["extra_tools"] = extra
    if "mcp" in chosen:
        agents["mcp"] = "all"
    if agents:
        changes["agents"] = agents
    if "locks" in chosen and kit.locks:
        changes["project"] = {"locks": list(kit.locks)}
    from .worktrees import proposals
    needs = proposals(kit.root, kit) if ("memories" in chosen or "locks" in chosen) else {}
    if needs:
        changes["worktrees"] = needs
    engines = {k for k, _ in kit.resources} & set(GENERATED)
    if engines:
        patterns: list[str] = []
        for engine in sorted(engines):
            patterns += [p for p in GENERATED[engine] if p not in patterns]
        changes["review"] = {"exclude": patterns}
    return changes


#: files an engine writes itself, left out of the patch a reviewer reads
GENERATED = {
    "Unity": ["**/*.meta", "**/*.anim", "**/*.controller", "**/*.prefab", "**/*.unity", "**/*.asset",
              "**/*.mat", "**/*.fbx", "**/*.png", "**/*.psd", "**/*.wav", "**/*.overrideController"],
    "Godot": ["**/*.import", "**/*.tscn", "**/*.tres"],
    "Unreal": ["**/*.uasset", "**/*.umap"],
}


def should_offer(profile) -> bool:
    """Whether to ask the person when orq opens: something was found, nothing decided yet."""
    spec = getattr(profile, "kit", None)
    if spec is None or spec.adopted or spec.declined:
        return False
    return not scan(profile.root, user_level=False).empty


def adopt(profile, chosen: list[str] | None = None) -> tuple[str, str]:
    """Adopt what was found (everything that applies, or ``chosen``) for this project.

    Returns ``("registro", path)`` after writing orq's own profile for it, or ``("orq.toml", text)`` with
    the lines to add when the project keeps its own ``orq.toml`` (orq never writes in the project)."""
    import datetime

    from ..config import registry_file_for, save_registry_profile, toml_text

    found = scan(profile.root)
    options = offered(found)
    picked = [c for c in options if chosen is None or c in chosen]
    when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    changes = adoption_changes(found, picked, when, list(profile.extra_tools))
    if profile.source == "orq.toml":
        return "orq.toml", toml_text(changes)
    header = "" if registry_file_for(profile.root) else \
        f"# Perfil de orq para {profile.name}, fuera de su repositorio. Escrito al adoptar su configuración."
    path = save_registry_profile(profile.root, changes, header=header)
    forget()
    return "registro", str(path)


def decline(profile) -> str:
    """Never ask again in this project (``orq adopt`` still works)."""
    from ..config import save_registry_profile

    if profile.source == "orq.toml":
        return ""
    return str(save_registry_profile(profile.root, {"kit": {"declined": True}}))
