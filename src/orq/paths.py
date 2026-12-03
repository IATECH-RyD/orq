"""Where orq keeps its own files.

Nothing is written inside a project's repository unless the project opts in
with an ``orq.toml``. State lives under the user's data directory so that a
project can be orchestrated without a single change to its working tree.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path


def data_dir() -> Path:
    """Root of orq's data. ``ORQ_HOME`` overrides it (used by the tests)."""
    override = os.environ.get("ORQ_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "orq"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "orq"


def global_config_file() -> Path:
    return data_dir() / "config.toml"


def registry_dir() -> Path:
    """Profiles for projects that do not carry their own ``orq.toml``."""
    return data_dir() / "projects"


def project_key(root: Path) -> str:
    """Stable folder name for a project root: readable name plus a short hash."""
    resolved = str(root.resolve()).lower()
    digest = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:8]
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in root.name) or "proyecto"
    return f"{safe}-{digest}"


def state_dir(root: Path) -> Path:
    return data_dir() / "state" / project_key(root)


def ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path
