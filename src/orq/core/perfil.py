"""``orq perfil``: the Maestro of any project tunes its project's profile, as the person would by hand.

The idea: the way a project works with orq improves as it is used, and the Maestro is
the one who sees what to change (a gate that another one always covers, a rule repeated in every brief, a
lock taken for nothing). So it gets a command that does it safely, in any project:

- the change is validated against the profile's schema before anything is written;
- the file is edited in place with its comments and layout (tomlkit), after a dated ``.bak``;
- every change is on record (``state/<proyecto>/perfil.jsonl``: who, when, why, before and after) and can be
  undone (``orq perfil revertir <n>``);
- the running session takes it without a restart (``Hub.refresh_profile``).

What loosens safety or review (who integrates, what the person kept, permissions, review rules) is not the
Maestro's, whatever the form of the order (a key, a whole section, an undo): what is compared is what the profile
holds before and after (``sensitive``). It becomes a decision for the person, and once answered «Aplicar» the Maestro applies it with
``orq perfil aplicar D-NNN``. Everything else the Maestro changes on its own, and the person is told.
``orq rsi`` (later) proposes changes through this same path.
"""

from __future__ import annotations

import json
import shutil
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

import tomlkit

from ..config import Profile, _global_raw, _profile_from_raw, registry_file_for, save_registry_profile
from .mailbox import atomic_write_text

#: keys only the person changes (a dotted key, or its start). Adding to a list of permissions widens them.
SENSITIVE = (
    "integrate.by", "integrate.push", "integrate.reserved", "integrate.risky", "integrate.risky_reviewers",
    "integrate.remote", "integrate.branch", "labs", "review", "maestro.answer_permissions", "rc",
    "agents.author_allowed_tools", "agents.all_tools", "agents.extra_tools", "agents.mcp", "project.root",
    # the Maestro is the one measured: whether and how orq explores is the person's call (method v3)
    "evaluacion",
    # how far the Maestro may raise a ticket's budget by itself: its own ceiling is the person's (core/presupuesto.py)
    "limits.maestro_budget_max",
    # full power: who may switch it on (a phone, ``[pleno] phone_on``) is the person's alone (PERSON_ONLY)
    "pleno",
    # where orq makes and deletes work folders, and which folders make whoever runs `orq` in them an agent
    # (core/caller.py). The rest of [worktrees] (keep_days, min_free_gb, link, copy, seed) is the Maestro's to tune
    "worktrees.dir",
)
#: Not here, on purpose: ``integrate.reuse_gates``, ``integrate.reuse_gates_minutes`` and ``gates.<name>.reusable``
#: (core/reuso.py). They widen no permission and skip no review: a gate is skipped only on the exact tree a pass of
#: that same definition already proved, and the gates themselves are the Maestro's to tune (``gates`` is not here),
#: all but ``retry_cmd`` (``_is_retry``)
#: keys the Maestro never changes, not even with full power nor through a decision: letting more hands switch full power
#: on is widening the very power it would be using. The person changes them with ``orq perfil`` in her terminal.
PERSON_ONLY = ("pleno",)
#: keys whose removal (not addition) is the sensitive part
SENSITIVE_TO_REMOVE = ("project.never_read",)


class PerfilError(Exception):
    pass


@dataclass
class Change:
    op: str                     # set | remove | add | drop (an element of a list)
    key: str
    value: object = None
    why: str = ""


def split_key(key: str) -> list[str]:
    """``gates."cierre-gate1".locks`` or ``gates.cierre-gate1.locks`` -> its parts."""
    parts, current, quote = [], "", ""
    for ch in key.strip():
        if quote:
            if ch == quote:
                quote = ""
            else:
                current += ch
        elif ch in "\"'":
            quote = ch
        elif ch == ".":
            parts.append(current)
            current = ""
        else:
            current += ch
    parts.append(current)
    if any(not p.strip() for p in parts):
        raise PerfilError(f"clave mal escrita: {key!r} (sección.clave, p. ej. integrate.locks)")
    return [p.strip() for p in parts]


def parse_value(text: str) -> object:
    """A TOML value as written in the file (``["main"]``, ``true``, ``30``, ``"claude:haiku"``); anything
    that is not valid TOML is taken as a string."""
    try:
        return tomllib.loads(f"v = {text}")["v"]
    except tomllib.TOMLDecodeError:
        return text


def _plain_key(key: str) -> str:
    """The key as the file takes it: ``"integrate".by`` is ``integrate.by``, whatever quotes it was written with."""
    try:
        return ".".join(split_key(key))
    except PerfilError:
        return key


def _flat(node: dict, path: tuple = ()) -> dict[tuple, object]:
    """A profile's text as parsed, one entry per value: ``{("integrate", "by"): "maestro"}``. A list is one value,
    and an empty table is kept as itself."""
    out: dict[tuple, object] = {}
    for key, value in node.items():
        here = (*path, key)
        if isinstance(value, dict) and value:
            out.update(_flat(value, here))
        else:
            out[here] = value
    return out


def _under(path: tuple, keys: tuple[str, ...]) -> bool:
    return any(path[:len(k)] == k for k in (tuple(name.split(".")) for name in keys))


def _is_retry(path: tuple) -> bool:
    """A gate's ``retry_cmd``, the person's call unlike the rest of a gate: a retry that checks nothing would turn
    every failure of its gate into a pass (core/reintento.py)."""
    return len(path) >= 3 and path[0] == "gates" and path[2] == "retry_cmd"


def _moves_sensitive(before_text: str, after_text: str) -> bool:
    """Whether going from one text to the other changes, adds or removes a sensitive value, or takes something out of
    a list of SENSITIVE_TO_REMOVE."""
    missing = object()
    before, after = (_flat(tomllib.loads(text)) for text in (before_text, after_text))
    for flat in (before, after):
        for path in [p for p, v in flat.items() if _is_retry(p) and not v]:
            del flat[path]                  # an empty retry_cmd is none
    for path in before.keys() | after.keys():
        was, now = before.get(path, missing), after.get(path, missing)
        if was == now:
            continue
        if _is_retry(path) or _under(path, SENSITIVE):
            return True
        if _under(path, SENSITIVE_TO_REMOVE) and was is not missing:
            if not isinstance(was, list) or not isinstance(now, list) or any(item not in now for item in was):
                return True
    return False


def sensitive(change: Change, profile: Profile | None = None) -> bool:
    """Whether the change is the person's call. It is told by what the profile holds before and after it, not by the
    key the order names, so a whole section or an undo count like the key itself; a section rewritten with the same
    sensitive values does not. Without ``profile`` only the key can be told, and any of ``gates`` is taken as one."""
    key = _plain_key(change.key)
    if change.op == "drop" and key == "agents.author_allowed_tools":
        return False                        # taking a permission away never loosens anything
    if profile is None:
        path = tuple(key.split("."))
        removes = change.op in ("drop", "remove") and _under(path, SENSITIVE_TO_REMOVE)
        return path[0] == "gates" or removes or _under(path, SENSITIVE)
    text = profile_file(profile).read_text(encoding="utf-8")
    try:
        new_text = apply_to(text, change)[0]
    except PerfilError:
        return False                        # it cannot be applied: nothing would change
    try:
        return _moves_sensitive(text, new_text)
    except tomllib.TOMLDecodeError:
        return True


def person_only(change: Change) -> bool:
    key = _plain_key(change.key)
    return any(key == k or key.startswith(k + ".") for k in PERSON_ONLY)


def refuse_unless_person(change: Change, by: str) -> None:
    """``PerfilError`` when ``by`` is not the person and the key is hers alone (PERSON_ONLY)."""
    if person_only(change) and by != "humano":
        raise PerfilError(f"{change.key} solo la persona lo cambia, en su terminal: orq perfil cambiar {change.key} "
                          f"<valor> --por \"<motivo>\". El Maestro no puede, ni con el poder pleno.")


def profile_file(profile: Profile) -> Path:
    """The file this project's profile lives in; a project without one gets one in orq's registry."""
    if profile.source == "orq.toml":
        return profile.root / "orq.toml"
    found = registry_file_for(profile.root)
    return found or save_registry_profile(profile.root, {})


def _get(doc, parts: list[str]):
    node = doc
    for part in parts:
        if not hasattr(node, "get") or part not in node:
            return None
        node = node[part]
    return node


def _plain(value):
    unwrap = getattr(value, "unwrap", None)
    return unwrap() if callable(unwrap) else value


def apply_to(text: str, change: Change) -> tuple[str, object, object]:
    """The file's new text, with what the key held before and after."""
    doc = tomlkit.parse(text)
    parts = split_key(change.key)
    parent = doc
    for part in parts[:-1]:
        if part not in parent:
            if change.op in ("remove", "drop"):
                raise PerfilError(f"no existe {change.key}")
            parent[part] = tomlkit.table()
        parent = parent[part]
        if not hasattr(parent, "get"):
            raise PerfilError(f"{change.key}: {part} no es una sección")
    last = parts[-1]
    before = _plain(parent.get(last)) if hasattr(parent, "get") else None
    if change.op == "set":
        parent[last] = change.value
    elif change.op == "remove":
        if last not in parent:
            raise PerfilError(f"no existe {change.key}")
        del parent[last]
    elif change.op in ("add", "drop"):
        current = list(before or []) if isinstance(before, list) or before is None else None
        if current is None:
            raise PerfilError(f"{change.key} no es una lista")
        if change.op == "add":
            if change.value in current:
                raise PerfilError(f"{change.key} ya tiene {change.value!r}")
            current.append(change.value)
        else:
            if change.value not in current:
                raise PerfilError(f"{change.key} no tiene {change.value!r}")
            current.remove(change.value)
        array = tomlkit.array()
        array.extend(current)
        if len(current) > 3:
            array.multiline(True)
        parent[last] = array
    else:
        raise PerfilError(f"operación desconocida: {change.op}")
    after = _plain(parent.get(last)) if last in parent else None
    return tomlkit.dumps(doc), before, after


def validate(text: str, profile: Profile) -> Profile:
    """The profile this text would give, or why it cannot be one."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise PerfilError(f"el perfil dejaría de ser TOML válido: {exc}") from None
    try:
        return _profile_from_raw(raw, profile.root, profile.source, _global_raw())
    except Exception as exc:            # pydantic's message says which field and why
        raise PerfilError(f"el perfil no sería válido: {exc}") from None


def _log(profile: Profile) -> Path:
    return profile.state_dir / "perfil.jsonl"


def history(profile: Profile) -> list[dict]:
    try:
        lines = _log(profile).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def check(profile: Profile, what: Change) -> tuple[str, str, object, object]:
    """What ``change`` refuses, said before anything is written (a reason too short, a change that changes nothing,
    a profile that would not be valid): raises ``PerfilError``. Returns the text before and after, and the value
    before and after."""
    if len(" ".join(what.why.split())) < 8:
        raise PerfilError("di por qué (--por), con algo que otro pueda comprobar")
    text = profile_file(profile).read_text(encoding="utf-8")
    new_text, before, after = apply_to(text, what)
    if new_text == text:
        raise PerfilError("no cambia nada")
    validate(new_text, profile)
    return text, new_text, before, after


def change(profile: Profile, what: Change, by: str) -> dict:
    """Validate, back up, write and record one change; returns the record."""
    refuse_unless_person(what, by)
    path = profile_file(profile)
    _, new_text, before, after = check(profile, what)
    backup = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, backup)
    atomic_write_text(path, new_text)
    from .. import __version__

    record = {"n": len(history(profile)) + 1, "ts": time.time(), "by": by, "op": what.op, "key": what.key,
              "value": what.value, "before": before, "after": after, "why": " ".join(what.why.split()),
              "file": str(path), "backup": str(backup), "orq": __version__}
    log = _log(profile)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    return record


def undo_of(profile: Profile, n: int, why: str = "") -> Change:
    """The change that undoes change ``n``: its key back to what it held before."""
    found = next((r for r in history(profile) if r.get("n") == n), None)
    if found is None:
        raise PerfilError(f"no hay un cambio {n} (orq perfil historial)")
    if found.get("before") is None:
        return Change("remove", found["key"], why=why or f"revierte el cambio {n}")
    return Change("set", found["key"], found["before"], why=why or f"revierte el cambio {n}")


def revert(profile: Profile, n: int, by: str, why: str) -> dict:
    """Undo change ``n``: its key goes back to what it held before."""
    return change(profile, undo_of(profile, n, why), by)


def describe(record: dict) -> str:
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(record.get("ts") or 0))
    what = {"set": f"{record['key']} = {json.dumps(record.get('after'), ensure_ascii=False)}",
            "remove": f"quita {record['key']}",
            "add": f"{record['key']} += {json.dumps(record.get('value'), ensure_ascii=False)}",
            "drop": f"{record['key']} -= {json.dumps(record.get('value'), ensure_ascii=False)}"}.get(record.get("op"), "?")
    return f"{record.get('n'):>3}. {when} {record.get('by'):<8} {what}  ({record.get('why')})"


def value_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def refreshed(profile: Profile, seen_mtime: float) -> tuple[Profile | None, float]:
    """A fresh profile when its file changed since ``seen_mtime``; (None, mtime) otherwise."""
    try:
        path = profile.root / "orq.toml" if profile.source == "orq.toml" else registry_file_for(profile.root)
        mtime = path.stat().st_mtime if path else 0.0
    except OSError:
        return None, seen_mtime
    if not seen_mtime or not mtime or mtime == seen_mtime:
        return None, mtime or seen_mtime    # the first look only learns when the file was last written
    from ..config import load_profile

    try:
        return load_profile(profile.root), mtime
    except Exception:
        return None, mtime              # a broken file by hand: keep working with what was loaded

