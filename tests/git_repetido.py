"""Ask git once for what has not changed: a read-only question whose answer hangs on the same content as before.

Most of the git processes of this suite are orq asking again what git already said (which commit a branch is, which
branch is checked out, what a setting says), in one copy after another of the same small repository. In Windows each
one is a new process and a look from the antivirus. Here the first time a question is asked git answers it, for
real; asked again, it gets that answer **only if everything git reads to answer it is, byte for byte, the same**: the
refs it names (and what they point to), the settings, the packed refs, and the commits it names being there (or, to
know whether a path is ignored, the lists that say it and the index). That is compared by content on every question,
never by date, so whoever moves a branch, git is asked again.

It makes no answer up, and whatever is not in ``_repeatable`` (what writes, looks at the files of the folder, or
merges) always runs. ``pytest --git-sin-memoria`` turns it off; ``--git-comprobar`` launches git every
time and fails if the kept answer is not the one git gives now.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

_COMMIT = re.compile(r"[0-9a-f]{40}")
_SHORTENED = re.compile(r"[0-9a-f]{4,39}")
#: options of the commands that walk commits whose answer hangs only on the commits
_WALK = re.compile(r"--(format|pretty)=.*|--(reverse|count|first-parent|no-merges|merges|no-color|name-only|name-status|"
                   r"no-renames|is-ancestor|all-match|left-right|cherry-pick|no-walk|topo-order|parents|diff-filter=\w+)"
                   r"|--max-count=\d+|-\d+|-z", re.S)
#: in a format: dates that hang on the clock, names on the mailmap, and what hangs on other refs or commits
_LOOSE_FORMAT = re.compile(r"%([ac][rhNEL]|[dDSGghpt]|\(|C)")
#: options of ``rev-parse`` that may be kept; those of the second answer with a path
_PARSE = {"--verify", "--quiet", "-q", "--abbrev-ref", "--abbrev-ref=loose", "--symbolic-full-name",
          "--is-inside-work-tree", "--is-bare-repository"}
#: those that make it say the name of what comes after them, and not its commit
_PARSE_NAME = {"--abbrev-ref", "--abbrev-ref=loose", "--symbolic-full-name"}
_PARSE_PATH = {"--show-toplevel", "--git-common-dir", "--git-dir", "--absolute-git-dir"}
#: settings that change nothing of what git says of commits already made: by section, or by key in [core]
_NOT_OF_COMMITS = {"user", "commit", "maintenance", "gc", "extensions", "remote", "branch"}
_NOT_OF_COMMITS_CORE = {"longpaths", "trustctime", "bare", "filemode", "symlinks", "ignorecase", "logallrefupdates",
                        "repositoryformatversion", "hookspath", "autocrlf"}


def _repeatable(args: list[str]) -> bool:
    """Whether what git answers to ``args`` hangs only on refs, settings and commits."""
    if not args:
        return False
    command, rest = args[0], args[1:]
    if command == "version":
        return not rest
    options = [a for a in rest if a.startswith("-") and a != "--"]
    names = [a for a in rest if not a.startswith("-")]
    if any("@" in a or a.startswith(":") or set(a) & set("*?[\\") for a in names):       # reflog, index, patterns
        return False
    if command == "rev-parse":
        return bool(rest) and "--" not in rest and set(options) <= _PARSE | _PARSE_PATH
    if command == "symbolic-ref":
        return len(names) == 1 and set(options) <= {"--quiet", "-q", "--short"}
    if command == "config":
        return "--get" in options and set(options) <= {"--get", "--local", "--type=bool"} and len(names) == 1
    if command == "check-ignore":
        return options == ["-q"] and len(names) == 1 and not re.search(r":|\.\.|\\|^/|//|/$", names[0])
    if command == "merge-base":
        return set(options) <= {"--is-ancestor"}
    if command in ("log", "rev-list", "diff"):
        if not all(_WALK.fullmatch(o) and not _LOOSE_FORMAT.search(o) for o in options):
            return False
        # ``diff`` with one commit or none looks at the files of the folder
        return command != "diff" or ("--name-only" in options and len(names) >= 1 and bool(re.search(r"\w\.\.\.?\w", names[0])))
    return False


def _question(argv, cwd) -> tuple[Path, list[str]] | None:
    """The folder and the arguments of a git command that may be kept; None for anything else."""
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(a, (str, os.PathLike)) for a in argv):
        return None
    argv = [os.fspath(a) for a in argv]
    if re.split(r"[\\/]", argv[0])[-1].lower() not in ("git", "git.exe"):
        return None
    folder, args = Path(cwd or os.getcwd()), argv[1:]
    if len(args) > 1 and args[0] == "-C":
        folder, args = folder / args[1], args[2:]
    return (folder, args) if _repeatable(args) else None


def _read(path: Path) -> bytes | None:
    """What a file says, None if there is none. One that cannot be read is an error: the question is not kept."""
    try:
        return path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except PermissionError:
        if path.is_dir():
            return b"(carpeta)"
        raise


def _git_folders(folder: Path) -> tuple[Path, Path, Path] | None:
    """The top of the checkout ``folder`` is in, its git folder and the one that is shared (the same but in a worktree)."""
    for up in (folder, *folder.parents):
        dot = up / ".git"
        if (up / "HEAD").is_file() and (up / "objects").is_dir():
            return None                    # inside a git folder (a bare repository, maybe within another one)
        if dot.is_dir():
            return up, dot, dot
        if dot.is_file():
            own = up / dot.read_text(encoding="utf-8").partition("gitdir:")[2].strip()
            common = _read(own / "commondir")
            return up, own, (own / common.decode("utf-8").strip()) if common else own
    return None


def _ref(name: str, own: Path, common: Path, seen: dict) -> None:
    """Into ``seen``, every file git looks at to know what ``name`` is, and what those point to."""
    if name in seen or not name:
        return
    seen[name] = found = [_read(own / name)] + [
        _read(common / where) for where in (name, f"refs/{name}", f"refs/tags/{name}", f"refs/heads/{name}",
                                            f"refs/remotes/{name}", f"refs/remotes/{name}/HEAD")]
    for content in found:
        if content and content.startswith(b"ref:"):
            target = content[4:].decode("utf-8").strip()
            _ref(target, own, common, seen)
            _ref(target.removeprefix("refs/heads/"), own, common, seen)     # a tag of that name changes how it is said


def _includes(config: bytes | None) -> bool:
    """Whether a settings file brings in others, which are not looked at here."""
    return b"[include" in (config or b"").lower()


def _for_commits(config: bytes | None) -> list[str]:
    """The lines of a settings file that could change what git says of commits already made."""
    kept, section = [], ""
    for line in (config or b"").decode("utf-8", "replace").splitlines():
        line = line.strip()
        if line.startswith("["):
            section = re.split(r"[\s\].]", line[1:])[0].lower()
        elif line and section not in _NOT_OF_COMMITS and not (
                section == "core" and re.split(r"[\s=]", line)[0].lower() in _NOT_OF_COMMITS_CORE):
            kept.append(f"{section}: {line}")
    return kept


def _points_at(name: str, own: Path, common: Path, refs: dict) -> str | None:
    """The commit ``name`` is at according to its file, when only one place could be meant; None otherwise."""
    for _ in range(5):
        _ref(name, own, common, refs)
        own_file, shared, *more = refs[name]
        # HEAD and its like are of each worktree; a whole name («refs/...»), of the repository
        found = {content for content in (own_file, shared if name.startswith("refs/") else None, *more) if content}
        content = found.pop().decode("utf-8", "replace").strip() if len(found) == 1 else ""
        if _COMMIT.fullmatch(content):
            return content
        if not content.startswith("ref:"):
            return None
        name = content[4:].strip()
    return None


def commit_of(folder: Path, name: str) -> str | None:
    """The commit a ref is at, read where git keeps it: a test that has just made a commit needs no process to know
    which one it is. None when it takes more than reading a file (``HEAD~1``, a packed ref, one that is not there)."""
    if not re.fullmatch(r"\w[\w./-]*", name) or ".." in name or _SHORTENED.fullmatch(name) or _COMMIT.fullmatch(name):
        return None
    here = _git_folders(folder.absolute()) if folder.is_dir() else None
    if here is None:
        return None
    return _points_at(name, here[1], here[2], {})


def _ignored_by(top: Path, own: Path, common: Path, path: str, env) -> list:
    """What decides whether git ignores ``path``: the .gitignore of each folder down to it, the lists that are not
    versioned, whether the index has anything there (what git follows is not ignored) and which folders exist."""
    says: list = [path.split("/")[0].encode("utf-8") in (_read(own / "index") or b""), _read(common / "info" / "exclude"), _read(top / ".gitignore")]
    says += [_read(Path(env[k], *rest)) for k, rest in (("HOME", (".config", "git", "ignore")), ("USERPROFILE", (
        ".config", "git", "ignore")), ("XDG_CONFIG_HOME", ("git", "ignore"))) if env.get(k)]
    at = top
    for part in path.split("/"):
        at = at / part
        says += [at.is_dir(), at.is_symlink(), _read(at / ".gitignore")]
    return says


def state(folder: Path, args: list[str], env) -> str | None:
    """The question ``args`` asked in ``folder`` with everything git reads to answer it, by content; None if it is
    not to be kept. A branch that is at a commit counts as that commit: what ``main..HEAD`` says does not change with
    the names, unless the question is about the names themselves."""
    if args[0] == "version":
        return "version"
    try:
        folder = folder.absolute()
        here = _git_folders(folder) if folder.is_dir() else None
        if here is None:
            return None
        top, own, common = here
        inside = folder.relative_to(top).as_posix()
        says: list = [inside, own == common, _read(common / "config"), _read(own / "config.worktree"),
                      (own / "HEAD").is_file(), (common / "objects").is_dir(), (common / "refs").is_dir()]
        if not (own / "HEAD").is_file() or (common / "reftable").exists() or any(map(_includes, says[2:4])):
            return None                    # not where the refs or the settings are looked for here
        if set(args) & _PARSE_PATH and (own != common or inside != "." or set(args) & {"--show-toplevel", "--absolute-git-dir"}):
            says += [str(folder), str(own), str(common)]
        if args[0] == "config":
            return repr((args, says))
        if args[0] == "check-ignore":
            return repr((args, says, _ignored_by(top, own, common, args[-1], env))) if inside == "." else None
        packed = _read(common / "packed-refs")
        if (common / "refs" / "replace").exists() or b"refs/replace/" in (packed or b""):
            return None                    # a commit is not what its name says
        history = [_read(common / name) for name in ("shallow", "info/grafts")]
        refs: dict = {}
        paths = args.index("--") if "--" in args else len(args)
        by_name = args[0] == "symbolic-ref" or bool(_PARSE_NAME & set(args))
        # what comes before such an option is still told by its commit: both count, the name and where it is
        only_names = by_name and (args[0] == "symbolic-ref" or not any(
            not a.startswith("-") for a in args[1:min(args.index(o) for o in _PARSE_NAME & set(args))]))
        asked = args[:1]
        for arg in args[1:paths]:
            parts = [arg] if arg.startswith("-") else re.split(r"(\.\.\.?)", arg)
            asked.append("")
            for part in parts:
                if part.startswith((".", "-")):
                    asked[-1] += part
                    continue
                name = re.split(r"[\^~:]", part.lstrip("^"))[0] or "HEAD"
                at = None
                if not by_name and not _COMMIT.fullmatch(name) and not _SHORTENED.fullmatch(name):
                    at = _points_at(name, own, common, {})
                    if at and (folder / name).exists():                     # git doubts between a ref and a file
                        return None
                asked[-1] += part.replace(name, at, 1) if at and part else at or part
                name = at or name
                if _COMMIT.fullmatch(name):
                    # a commit is what its name says wherever it is, but it has to be there
                    if not (common / "objects" / name[:2] / name[2:]).is_file():
                        pack = common / "objects" / "pack"
                        history.append((str(common), sorted(os.listdir(pack)) if pack.is_dir() else []))
                elif _SHORTENED.fullmatch(name) or re.search(r"-g[0-9a-f]{4,}$", name):
                    return None            # a shortened commit: it may come, or stop being the only one, on its own
                else:
                    _ref(name, own, common, refs)
                    says.append((folder / name).exists())
        if args[0] in ("log", "rev-list") and not any(a for a in asked[1:] if not a.startswith("-")):
            _ref("HEAD", own, common, refs)                                 # what they walk when nothing is named
        if only_names:
            # which commit a branch is at does not change its name, only that it is at one
            refs = {name: [b"en un commit" if c and _COMMIT.fullmatch(c.decode("utf-8", "replace").strip()) else c
                           for c in found] for name, found in refs.items()}
        if not refs and "--" not in args and (args[0] != "rev-parse" or "--verify" in args):
            # only of commits, by what they are: the same from any folder of the repository
            return repr((asked, history, _for_commits(says[2]) + _for_commits(says[3])))
        return repr((asked, args[paths:], says, packed, history, sorted(refs.items())))
    except (OSError, ValueError):
        return None


def _around(env) -> list | None:
    """The settings of the person and of the process, which count too; None if they send git to another repository."""
    if any(env.get(name) for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                                      "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE")):
        return None
    mine = sorted((k.upper(), v) for k, v in env.items()
                  if k.upper().startswith("GIT_") or k.upper() in ("PATH", "HOME", "USERPROFILE", "XDG_CONFIG_HOME"))
    files = [Path(env[k], ".gitconfig") for k in ("HOME", "USERPROFILE") if env.get(k)]
    files += [Path(env[k]) for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM") if env.get(k)]
    files += [Path(env["XDG_CONFIG_HOME"], "git", "config")] if env.get("XDG_CONFIG_HOME") else []
    said = [_read(f) for f in files]
    return None if any(map(_includes, said)) else [mine, said]


def _asked_with(how: str, options: dict) -> str:
    """``how`` a function reads git, told apart by the options it is given: with any, its answers are only its own
    («con ...»), because what they change is not known here."""
    return f"con {sorted(options.items())!r}: {how}" if options else how


class Memory:
    """The answers git has given in this process. ``answers`` (question and state -> answer) may outlive a test."""

    def __init__(self, real_run, real_capture, real_git, answers: dict, check: bool = False) -> None:
        self.real_run, self.real_capture, self.real_git = real_run, real_capture, real_git
        self.answers, self.check = answers, check
        self.repeated = 0
        self.wrong: list[str] = []         # with ``check``; told at the end of the test: orq catches what fails inside

    def _key(self, argv, cwd, env) -> str | None:
        question = _question(argv, cwd)
        if question is None:
            return None
        env = os.environ if env is None else env
        try:
            around = _around(env)
        except OSError:
            return None
        now = state(*question, env) if around is not None else None
        return None if now is None else repr((re.split(r"[\\/]", os.fspath(argv[0]))[-1].lower().removesuffix(".exe"), around, now))

    def _look(self, key: str | None, how: str):
        """What was kept, as ``how`` reads it. Plain ASCII lines are the same for all that read text, so one asks for all."""
        ways = self.answers.get(key, {}) if key else {}
        found = ways.get(how)
        if found is None and how != "bytes" and not how.startswith("con ") and "text" in ways:
            code, out, err = ways["text"]
            found = (code, out.strip() if how == "worktrees" else out, err)
        self.repeated += found is not None
        return found

    def _keep(self, key: str | None, argv, cwd, env, how, answer: tuple) -> None:
        code, out, err = answer
        if key is None or err or code not in (0, 1):
            return
        args = _question(argv, cwd)[1]
        if code == 1 and args[0] == "rev-parse" and any(_COMMIT.search(a) for a in args):
            return                                     # that commit may come later without any ref moving
        # looked at again: if something moved meanwhile, there is no telling which of the two it answers for
        if self._key(argv, cwd, env) == key:
            ways = self.answers.setdefault(key, {})
            ways[how] = answer
            if how not in ("bytes", "worktrees") and not how.startswith("con ") and out.isascii() and "\r" not in out:
                ways["text"] = answer

    def _compare(self, argv, kept, now) -> None:
        if kept is not None and kept != now:
            self.wrong.append(f"git ya no contesta lo mismo a {argv}: {kept!r} -> {now!r}")

    def run(self, *popenargs, **kwargs):
        """``subprocess.run``."""
        plain = len(popenargs) == 1 and kwargs.get("capture_output") and not (
            set(kwargs) - {"capture_output", "cwd", "env", "text", "encoding", "errors", "timeout", "creationflags",
                           "input", "stdin"}) and kwargs.get("input") is None and (
            kwargs.get("stdin") in (None, subprocess.DEVNULL))
        if not plain:
            return self.real_run(*popenargs, **kwargs)
        argv, cwd, env = popenargs[0], kwargs.get("cwd"), kwargs.get("env")
        reads = [kwargs.get(k) for k in ("text", "encoding", "errors")]
        how = repr(reads) if any(reads) else "bytes"
        key = self._key(argv, cwd, env)
        kept = self._look(key, how)
        if kept is not None and not self.check:
            return subprocess.CompletedProcess(argv, *kept)
        done = self.real_run(*popenargs, **kwargs)
        answer = (done.returncode, done.stdout, done.stderr)
        self._compare(argv, kept, answer)
        self._keep(key, argv, cwd, env, how, answer)
        return done

    async def run_capture(self, argv, cwd=None, timeout: float = 60, env=None, **more):
        """``orq.adapters.process.run_capture``. ``more``: what it may take one day, handed over as it comes."""
        key, how = self._key(argv, cwd, env), _asked_with("capture", more)
        kept = self._look(key, how)
        if kept is not None and not self.check:
            return kept
        answer = await self.real_capture(argv, cwd=cwd, timeout=timeout, env=env, **more)
        self._compare(argv, kept, answer)
        self._keep(key, argv, cwd, env, how, answer)
        return answer

    def git(self, root, *args, **kwargs) -> tuple[int, str]:
        """``orq.core.worktrees._git``, which has a way of its own to launch it. Its options (``timeout``, ``errors``
        and any to come) are not known here: they go to the real one as they come, and each has its own answers."""
        argv = ["git", *args]
        key, how = self._key(argv, root, None), _asked_with("worktrees", kwargs)
        kept = self._look(key, how)
        if kept is not None and not self.check:
            return kept[:2]
        code, out = self.real_git(root, *args, **kwargs)
        self._compare(argv, kept, (code, out, ""))
        self._keep(key, argv, root, None, how, (code, out, ""))
        return code, out
