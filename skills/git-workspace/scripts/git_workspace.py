#!/usr/bin/env python3
# /// script
# requires-python = ">=3.8"
# dependencies = []
# ///
"""Manage isolated Git workspaces without judging task completion."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


class CliError(Exception):
    """An actionable failure; do not continue with destructive operations."""


CLI_ERRORS = (CliError, OSError, UnicodeError, subprocess.CalledProcessError)


def error_message(exc: Exception) -> str:
    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
        return exc.stderr.strip() or str(exc)
    return str(exc)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Keep malformed requests on the same output channel as runtime failures.
        raise CliError(f"{message}. See {self.prog} --help.")


def emit(args, text: str, *, code: int = 0, **fields) -> int:
    if args.json:
        result = {"ok": code == 0, "command": args.command, **fields}
        print(json.dumps(result, separators=(",", ":"), ensure_ascii=True))
    else:
        print(text, file=sys.stderr if code == 2 else sys.stdout)
    return code


def git(
    root: Path, *args: str, check: bool = True, input: str | None = None, env: dict[str, str] | None = None,
):
    return subprocess.run(
        ["git", *args],
        cwd=root,
        input=input,
        env=env,
        text=True,
        errors="surrogateescape",  # Git's NUL-delimited file names need not be UTF-8.
        capture_output=True,
        check=check,
    )


def worktrees(root: Path) -> list[dict[str, str]]:
    # NUL framing preserves spaces, Unicode and newlines in worktree paths.
    output = git(root, "worktree", "list", "--porcelain", "-z").stdout
    return [
        dict(field.partition(" ")[::2] for field in block.split("\0") if field)
        for block in output.split("\0\0")
        if block
    ]


def common_dir(root: Path) -> Path:
    path = Path(git(root, "rev-parse", "--git-common-dir").stdout[:-1])
    return (root / path).resolve()


# Agents often start several writes at once and each write finishes within seconds,
# so a busy lock is waited for; the bound keeps a hung writer from blocking callers forever.
LOCK_WAIT_SECONDS = 60.0
LOCK_POLL_SECONDS = 0.2


def try_lock(handle) -> bool:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno != errno.EACCES:
                raise
            return False
        return True
    import fcntl

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def repository_lock(root: Path):
    """Serialize cooperating CLI writers across all linked worktrees."""
    path = common_dir(root) / "git-workspace.lock"
    with writer_lock(path):
        yield


@contextmanager
def writer_lock(path: Path, *, secure: bool = False):
    def opener(filename, flags):
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        return os.open(filename, flags, 0o600)

    if secure:
        plain_file(path, missing_ok=True)
    with open(path, "a+b", opener=opener if secure else None) as handle:
        if secure:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise CliError(f"Expected a private regular file: {path}")
        if os.name == "nt" and os.fstat(handle.fileno()).st_size == 0:
            # msvcrt locks a byte range, so the file needs a byte to lock.
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while not try_lock(handle):
            if time.monotonic() >= deadline:
                raise CliError(
                    f"Workspace writer is busy: {path}; another git-workspace-cli write "
                    f"did not finish within {LOCK_WAIT_SECONDS:.0f}s."
                )
            time.sleep(LOCK_POLL_SECONDS)
        # Closing the handle releases the OS lock, including on exceptions.
        yield


def plain_directory(path: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise CliError(f"Expected a real directory, not a link or file: {path}")


def plain_file(path: Path, *, missing_ok: bool = False) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing_ok:
            return
        raise
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CliError(f"Expected a regular file, not a link or special file: {path}")


BRANCH_PREFIX = "worktree/"
CONFIG = "config.json"


def validate_name(name: str) -> None:
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
        or ".." in name
        or name.lower().endswith((".", ".lock"))
        or name.lower() == CONFIG
    ):
        raise CliError(
            f"Invalid workspace name {name!r}. Start with a letter or digit; use ASCII letters, "
            f"digits, dots, underscores or hyphens. Avoid '..', trailing '.' or '.lock', and {CONFIG}."
        )


def records_directory(path: Path) -> None:
    plain_directory(path)
    if os.path.lexists(path / ".git"):
        raise CliError(f"Workspace records must not be a Git checkout: {path}")


@dataclass(frozen=True)
class Root:
    """The only namespace for workspace names, regardless of repository count."""

    path: Path
    repos: dict[str, Path]

    @property
    def storage(self) -> Path:
        return self.path / ".workspace"

    def prepare_storage(self) -> None:
        # Git needs the directory to exist to apply directory-only ignore rules.
        try:
            self.storage.mkdir()
        except FileExistsError:
            records_directory(self.storage)
            created = False
        else:
            created = True
        if self.path in self.repos.values():
            try:
                ignore_workspace(self.path)
            except CLI_ERRORS:
                if created:
                    # Never remove existing storage or files added by a concurrent writer.
                    with suppress(OSError):
                        self.storage.rmdir()
                raise

    def records(self, name: str) -> Path:
        validate_name(name)
        path = self.storage / name
        records_directory(path)
        return path

    def repository(self, name: str) -> Repository:
        if name not in self.repos:
            raise CliError(f"Unknown repository {name!r}; registered: {', '.join(self.repos)}.")
        path = self.repos[name]
        if path != self.path:
            # Validate lazily: one unavailable repository must not hide the others.
            checked_repository(self.path, path)
        return Repository(self, name, path)

    def require_available_name(self, name: str) -> None:
        if not self.storage.is_dir():
            return
        folded = name.casefold()
        for entry in self.storage.iterdir():
            if entry.name.casefold() == folded:
                raise CliError(f"Workspace name {name!r} conflicts with {entry}; inspect it or choose another name.")

    def claim(self, name: str) -> None:
        self.prepare_storage()
        # Different repositories have independent Git locks. Recheck the shared
        # namespace and reserve the directory together, before running Git hooks.
        with writer_lock(self.storage / ".names.lock", secure=True):
            self.require_available_name(name)
            self.records(name).mkdir()

    def require_unregistered(self, trees: set[Path]) -> None:
        # A missing directory may still be registered in a different repository,
        # and case-insensitive filesystems cannot separate names that differ only in case.
        # Check all requested paths together, before even the first batch write.
        folded_names = {tree.parent.name.casefold() for tree in trees}
        for name in self.repos:
            for entry in worktrees(self.repository(name).path):
                path = Path(entry["worktree"])
                if path in trees or (
                    path.name == "worktree"
                    and path.parent.parent == self.storage
                    and path.parent.name.casefold() in folded_names
                ):
                    raise CliError(f"Worktree path is still registered in {name}: {path}. Inspect it before reuse.")

    def owner(self, primary: Path) -> str:
        for name, path in self.repos.items():
            if path == primary:
                return name
        raise CliError(f"Repository {primary} is not registered at {self.path}; check {self.storage / CONFIG}.")


@dataclass(frozen=True)
class Repository:
    root: Root
    name: str
    path: Path


@dataclass(frozen=True)
class Workspace:
    repository: Repository
    name: str

    def __post_init__(self):
        self.repository.root.records(self.name)
        plain_directory(self.tree)
        records_directory(self.archives)

    @property
    def path(self) -> Path:
        return self.repository.root.storage / self.name

    @property
    def tree(self) -> Path:
        return self.path / "worktree"

    @property
    def archives(self) -> Path:
        return self.repository.root.storage / ".archives"

    @property
    def branch(self) -> str:
        return BRANCH_PREFIX + self.name


def check_environment() -> None:
    # Git must use the checkout selected by the root, not an inherited override.
    for key in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
        "GIT_NAMESPACE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
    ):
        if key in os.environ:
            raise CliError(f"Unset {key} before using git-workspace-cli.")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CliError(f"Duplicate key in JSON: {key}")
        result[key] = value
    return result


def checked_directory(path: Path) -> Path:
    # Check before normalizing: link/../repo must not silently change meaning.
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current.parent if part == ".." else current / part
        if current.is_symlink():
            raise CliError(
                f"Expected a real directory, not a symlink: {current}. "
                f"Verify the target and pass its canonical path (for example via realpath)."
            )
        plain_directory(current)
        if not current.is_dir():
            raise CliError(f"Directory does not exist: {current}")
    return current


def checked_repository(root: Path, path: Path) -> Path:
    path = checked_directory(path)
    reserved = root / ".workspace"
    if path == reserved or reserved in path.parents:
        raise CliError(f"Cannot register a repository inside {reserved}.")
    dotgit = path / ".git"
    if dotgit.is_symlink() or not (dotgit.is_file() or dotgit.is_dir()):
        raise CliError(f"Expected a canonical main repository root: {path}")
    top = git(path, "rev-parse", "--show-toplevel", check=False)
    if top.returncode or Path(top.stdout[:-1]) != path or Path(worktrees(path)[0]["worktree"]) != path:
        raise CliError(f"Expected a main Git repository root (not a linked worktree): {path}")
    return path


def add_binding(repos: dict[str, Path], name: str, path: Path) -> None:
    # Repository labels are selectors, never path components or branch names.
    if (not name.strip() or not name.isprintable() or name.startswith("-")
            or name in {".", ".."} or any(c in name for c in "/\\=")):
        raise CliError(f"Invalid repository name: {name!r}. Use --repo NAME=PATH.")
    if repos.get(name) == path:
        return
    if path in repos.values() or any(n.casefold() == name.casefold() for n in repos):
        raise CliError(f"Conflicting repository name or duplicate path: {name}={path}")
    repos[name] = path


def open_root(path: Path) -> Root:
    """Read only this root's bindings. Never inherit another root's configuration."""
    for parent in (path, *path.parents):
        if parent.name == ".workspace" and (
            os.path.lexists(parent / CONFIG) or os.path.lexists(parent.parent / ".git")
        ):
            raise CliError(f"Cannot nest a root inside {parent}. Use the root at {parent.parent}.")
    root = Root(path, {})
    records_directory(root.storage)
    if os.path.lexists(path / ".git"):
        checked_repository(path, path)
        # A tracked file must never supply cross-repository write destinations.
        if git(path, "ls-files", "--", ".workspace").stdout:
            raise CliError(".workspace contains tracked files; resolve that before using workspaces.")
        add_binding(root.repos, path.name, path)
    elif any(os.path.lexists(parent / ".git") for parent in path.parents) or not git(
        path, "rev-parse", "--absolute-git-dir", check=False
    ).returncode:
        raise CliError(f"Use a primary checkout root or a directory outside Git repositories: {path}")

    config = root.storage / CONFIG
    if not os.path.lexists(config):
        return root
    plain_file(config)
    try:
        data = json.loads(config.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as exc:
        raise CliError(f"Invalid repository configuration: {config}") from exc
    if not isinstance(data, dict) or data.keys() != {"repos"} or not isinstance(data["repos"], dict):
        raise CliError(f"Expected a repository mapping in {config}.")
    for name, raw in data["repos"].items():
        if not isinstance(raw, str) or "\0" in raw:
            raise CliError(f"Invalid repository path for {name}.")
        repo = Path(raw)
        if repo == path:
            raise CliError(f"A root cannot register itself in {config}; its own checkout is implicit.")
        if not repo.is_absolute() or str(repo) != raw or ".." in repo.parts:
            raise CliError(f"Expected an absolute, canonical repository path for {name}: {raw}")
        add_binding(root.repos, name, repo)
    return root


def save_bindings(root: Root, repos: dict[str, Path]) -> None:
    # The primary checkout is implicit, even after other repositories are added.
    explicit = {name: str(path) for name, path in repos.items() if path != root.path}
    config = root.storage / CONFIG
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=root.storage, prefix=".config-", delete=False
    ) as handle:
        staged = Path(handle.name)
        try:
            json.dump({"repos": explicit}, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.close()
            staged.replace(config)
        finally:
            staged.unlink(missing_ok=True)


def cmd_init(path: Path, args) -> int:
    root = open_root(path)
    additions = {}
    for spec in args.repo:
        label, separator, raw = spec.partition("=")
        if not separator:
            raw = spec
        if not raw:
            raise CliError("Expected --repo [NAME=]PATH.")
        repo = checked_repository(path, path / raw)
        add_binding(additions, label if separator else repo.name, repo)
    root.prepare_storage()
    with writer_lock(root.storage / ".config.lock", secure=True):
        root = open_root(path)
        updated = dict(root.repos)
        for name, repo in additions.items():
            add_binding(updated, name, repo)
        if updated != root.repos:
            save_bindings(root, updated)
    bindings = {name: str(repo) for name, repo in updated.items()}
    lines = [f"Root: {path}", *(f"Repository: {name} = {repo}" for name, repo in bindings.items())]
    return emit(args, "\n".join(lines), root=str(path), repos=bindings)


def discover(cwd: Path) -> tuple[Root, Workspace | None]:
    top = git(cwd, "rev-parse", "--show-toplevel", check=False)
    if top.returncode:
        return open_root(cwd), None
    tree = Path(top.stdout[:-1])
    entries = worktrees(tree)
    primary = Path(entries[0]["worktree"])
    if tree == primary:
        # Git walks up into the enclosing checkout when a linked .git file is lost.
        # A path inside its workspace storage must never inherit primary-root access.
        root = open_root(primary)
        if cwd == root.storage or root.storage in cwd.parents:
            raise CliError(f"No valid workspace checkout at {cwd}. Inspect it from {primary}.")
        return root, None
    if tree.name != "worktree" or tree.parent.parent.name != ".workspace":
        raise CliError(
            f"Run from a primary checkout, a managed workspace checkout, or a directory outside Git: {tree}"
        )

    # The checkout itself can never choose a different root or redirect writes to
    # its source checkout if the enclosing root's repository mapping disappears.
    root = open_root(tree.parents[2])
    repository = root.repository(root.owner(primary))
    ws = Workspace(repository, tree.parent.name)
    if not any(
        Path(item["worktree"]) == tree and item.get("branch") == f"refs/heads/{ws.branch}"
        for item in entries
    ):
        raise CliError(f"Not a registered workspace on branch {ws.branch}: {tree}")
    checkout_operations(tree, common_dir(primary), linked=True)
    return root, ws


def resolve_workspace_repository(root: Root, tree: Path, name: str) -> str:
    # The checkout on disk cannot rule out a stale registration in another repo.
    # Check the bound main repositories even when the checkout is usable.
    matches, unavailable = [], []
    for repo_name in sorted(root.repos):
        try:
            entries = worktrees(root.repository(repo_name).path)
        except CLI_ERRORS as exc:
            unavailable.append(f"{repo_name} ({error_message(exc)})")
            continue
        if any(Path(entry["worktree"]) == tree for entry in entries):
            matches.append(repo_name)
    if len(matches) > 1:
        raise CliError(
            f"Workspace {name} is registered in multiple repositories ({', '.join(matches)}); "
            f"pass --repo to inspect."
        )
    if len(matches) == 1:
        if unavailable:
            raise CliError(
                f"Cannot verify unique repository ownership for {name} while unavailable: "
                f"{', '.join(unavailable)}. Pass --repo {matches[0]} to inspect it."
            )
        return matches[0]
    if unavailable:
        raise CliError(
            f"Workspace {name} was not found in available repositories and could not check: "
            f"{', '.join(unavailable)}. Pass --repo or restore the repository."
        )
    if os.path.lexists(tree.parent):
        raise CliError(
            f"Workspace {name} has no registered worktree in any bound repository: {tree.parent}"
        )
    raise CliError(f"Workspace directory is missing: {tree.parent}")


def select_repository(root: Root, current: Workspace | None, args) -> str | None:
    if len(args.repo) > 1:
        raise CliError("Only init accepts multiple --repo arguments.")
    explicit_repo = bool(args.repo)
    selected = args.repo[0] if explicit_repo else None
    if selected is not None and selected not in root.repos:
        raise CliError(f"Unknown repository: {selected}. Registered: {', '.join(root.repos)}.")
    infer_owner = len(root.repos) > 1 and not explicit_repo
    if current:
        if selected is not None and selected != current.repository.name:
            raise CliError(f"Current checkout does not belong to {selected}; run from {root.path}.")
        selected = current.repository.name
        if infer_owner and resolve_workspace_repository(root, current.tree, current.name) != selected:
            raise CliError(f"Current checkout registration changed; inspect it from {root.path}.")
    if args.command == "list":
        return selected
    if args.command != "create":
        if args.workspace_name is None:
            if not current:
                raise CliError("--workspace-name is required outside a workspace.")
            args.workspace_name = current.name
        # Names are root-wide. Git's worktree registration is the ownership
        # record; do not maintain a second index or parse human-edited notes.
        tree = root.records(args.workspace_name) / "worktree"
        plain_directory(tree)
        if infer_owner:
            if current and tree == current.tree:
                return selected
            owner = resolve_workspace_repository(root, tree, args.workspace_name)
            if current and owner != selected:
                raise CliError(
                    f"Workspace {args.workspace_name} belongs to {owner}; "
                    f"current checkout belongs to {selected}, run from {root.path} to operate on another repository."
                )
            return owner
        if len(root.repos) > 1:
            # Use the explicitly selected repository's own registration, even
            # when the checkout has been replaced: status reports discrepancies.
            entries = worktrees(root.repository(selected).path)
            if not any(Path(entry["worktree"]) == tree for entry in entries):
                raise CliError(f"Workspace {args.workspace_name} is not registered in {selected}.")
    if selected is not None:
        return selected
    if len(root.repos) == 1:
        return next(iter(root.repos))
    raise CliError(f"Select a repository with --repo: {', '.join(root.repos)}.")


def ref_commit(root: Path, ref: str) -> str:
    result = git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    return result.stdout.strip()


def local_branch(root: Path, name: str) -> str:
    if name.startswith("refs/heads/"):
        short = name[len("refs/heads/"):]
        raise CliError(
            f"Expected a local branch name without 'refs/heads/': {name!r} (use {short!r})."
        )
    if name.startswith("refs/"):
        raise CliError(f"Expected a local branch name, not a full ref: {name!r}.")
    ref = f"refs/heads/{name}"
    if git(root, "check-ref-format", ref, check=False).returncode:
        raise CliError(f"Invalid local branch: {name!r}.")
    if not branch_exists(root, ref):
        if branch_exists(root, f"refs/remotes/{name}"):
            raise CliError(
                f"Local branch not found: {name!r} "
                f"(found remote-tracking branch refs/remotes/{name}; pass a local branch name)."
            )
        raise CliError(
            f"Local branch not found: {name!r}. Pass an existing local branch name without 'refs/heads/'."
        )
    return ref_commit(root, ref)


def require_commit_id(root: Path, value: str, *, label: str = "commit ID") -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", value):
        raise CliError(
            f"Expected a full commit ID for {label}, not a branch name or abbreviation: {value!r}."
        )
    result = git(root, "rev-parse", "--verify", "--end-of-options", f"{value}^{{commit}}", check=False)
    if result.returncode:
        raise CliError(f"{label} does not match a commit in this repository: {value}")
    commit = result.stdout.strip()
    if commit != value.lower():
        raise CliError(f"Expected a commit ID for {label}, not a tag object: {value}")
    return commit


def require_ancestor(root: Path, ancestor: str, descendant: str, message: str) -> None:
    result = git(root, "merge-base", "--is-ancestor", ancestor, descendant, check=False)
    if result.returncode == 1:
        raise CliError(message)
    if result.returncode:
        raise CliError(result.stderr.strip() or "Could not check commit ancestry.")


def branch_worktree(root: Path, branch: str) -> Path | None:
    paths = [
        Path(item["worktree"])
        for item in worktrees(root)
        if item.get("branch") == f"refs/heads/{branch}"
    ]
    if len(paths) > 1:
        raise CliError(f"Branch is checked out in multiple worktrees: {branch}")
    return paths[0] if paths else None


OPERATION_MARKERS = (
    "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge",
    "rebase-apply", "sequencer", "BISECT_START", "index.lock",
)


def checkout_operations(tree: Path, expected_common: Path, *, linked: bool = False) -> list[str]:
    """Verify checkout identity before trusting its Git operation markers."""
    dotgit = tree / ".git"
    try:
        info = dotgit.lstat()
    except FileNotFoundError as exc:
        raise CliError(f"Worktree belongs to a different repository (missing .git): {tree}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise CliError(f"Worktree belongs to a different repository (symlinked .git): {tree}")
    if linked and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise CliError(f"Worktree belongs to a different repository (expected linked .git file): {tree}")
    queries = [("--show-toplevel",), ("--git-common-dir",), ("--absolute-git-dir",)]
    queries += [("--git-path", marker) for marker in OPERATION_MARKERS]
    result = git(tree, "rev-parse", *(arg for query in queries for arg in query))
    paths = result.stdout[:-1].split("\n")
    if len(paths) != len(queries):
        # rev-parse has no NUL framing for paths; fall back for literal newlines.
        paths = [git(tree, "rev-parse", *query).stdout[:-1] for query in queries]
    top, common, gitdir_raw, *markers = paths
    if Path(top).resolve() != tree or (tree / common).resolve() != expected_common:
        raise CliError(f"Worktree belongs to a different repository: {tree}")
    if linked:
        git_dir = Path(gitdir_raw).resolve()
        backref = git_dir / "gitdir"
        if git_dir.parent != expected_common / "worktrees" or backref.is_symlink() or not backref.is_file():
            raise CliError(f"Worktree belongs to a different repository: {tree}")
        recorded = os.fsdecode(backref.read_bytes()).rstrip("\r\n")
        if (git_dir / Path(recorded)).resolve() != dotgit:
            raise CliError(f"Worktree belongs to a different repository: {tree}")
    return [f"Git operation in progress ({name}): {tree}"
            for name, path in zip(OPERATION_MARKERS, markers) if (tree / path).exists()]


def require_idle_checkout(repo: Path, tree: Path, *, linked: bool = False) -> None:
    problems = checkout_operations(tree, common_dir(repo), linked=linked)
    if problems:
        raise CliError(problems[0])


def dirty(tree: Path) -> bool:
    return bool(
        git(
            tree,
            "--no-optional-locks",
            "-c", "core.fsmonitor=false",
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=none",
        ).stdout
    )


def inspect(ws: Workspace, *, clean: bool = False) -> str:
    if not ws.path.is_dir():
        raise CliError(f"Workspace directory is missing: {ws.path}")
    registered = branch_worktree(ws.repository.path, ws.branch)
    if registered is not None and registered != ws.tree:
        raise CliError(f"{ws.branch} is checked out at {registered}")
    if not ws.tree.is_dir():
        raise CliError(f"Worktree is missing; inspect its Git registration: {ws.tree}")
    if registered is None:
        if not any(Path(entry["worktree"]) == ws.tree for entry in worktrees(ws.repository.path)):
            raise CliError(f"Not a registered Git worktree: {ws.tree}")
        raise CliError(f"worktree branch must be '{ws.branch}'.")
    require_idle_checkout(ws.repository.path, ws.tree, linked=True)
    if clean and dirty(ws.tree):
        raise CliError(f"worktree has uncommitted changes: {ws.tree}")
    return local_branch(ws.repository.path, ws.branch)


def ignore_workspace(root: Path) -> None:
    # Check the directory itself: even a trailing slash can match /.workspace/*,
    # which allows exceptions for individual workspaces or configuration files.
    def ignored() -> bool:
        result = git(root, "check-ignore", "-q", "--", ".workspace", check=False)
        if result.returncode != 1:
            result.check_returncode()
        return result.returncode == 0

    if ignored():
        return
    exclude = common_dir(root) / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    with exclude.open("a", encoding="utf-8") as handle:
        handle.write("\n/.workspace/\n")
    if not ignored():
        raise CliError(
            "Repository ignore rules override /.workspace/; resolve them first."
        )


def bullets(items) -> str:
    return "\n".join(f"- {item}" for item in items) or "- (none)"


def write_records(ws: Workspace, args, base: str, shared: str | None) -> None:
    # NOTES.md is the one record that creator and executor share.
    header = [
        "- Read this file first. Keep code in worktree/; commit only when authorized. "
        "Update Progress here before stopping; fill Delivery when done.",
        f"- Repository: `{ws.repository.name}`",
        f"- Baseline: `{args.base_ref}` at `{base}`, branch `{ws.branch}`",
    ]
    if shared:
        header.append(f"- Shared context: read only the Context section of `../{shared}/NOTES.md`")
    sections = [
        ("Goal", args.goal),
        ("Acceptance", bullets(args.acceptance)),
        ("Boundaries", bullets(args.boundary)),
        ("Context", bullets(args.context)),
        ("Progress", "- (not started)"),
        ("Delivery", "- (not delivered)"),
    ]
    body = "".join(f"\n## {title}\n\n{text}\n" for title, text in sections)
    (ws.path / "NOTES.md").write_text(
        f"# NOTES: {ws.name}\n\n" + "\n".join(header) + "\n" + body, encoding="utf-8"
    )


def branch_exists(root: Path, ref: str) -> bool:
    return git(root, "show-ref", "--verify", "--quiet", ref, check=False).returncode == 0


def base_relation(root: Path, head: str, upstream_head: str) -> tuple[int, int]:
    # Compare the captured commits, not a short ref name or the recorded starting point.
    if head == upstream_head:
        return 0, 0
    ahead, behind = git(
        root, "rev-list", "--left-right", "--count", f"{head}...{upstream_head}"
    ).stdout.split()
    return int(ahead), int(behind)


def relation_text(item: dict, *, nested: bool = False) -> str:
    upstream = item["upstream"]
    if not upstream:
        return "Upstream: unresolved" if item["upstream_configured"] else "Upstream: none configured"
    ahead, behind = item["ahead"], item["behind"]
    if ahead is None:
        return f"Upstream: {upstream}; comparison unavailable"
    # In the compact tree, indentation already identifies the upstream workspace.
    prefix = "" if nested else f"Upstream: {upstream}; "
    if item["head"] == item["base"] and ahead == behind == 0:
        return prefix + "at base"
    text = f"{prefix}ahead {ahead}, behind {behind}"
    if item["head"] == item["base"]:
        return text + "; at base"
    if ahead == 0 and item["base"]:
        return text + "; merged"
    return text


@dataclass(frozen=True)
class CreatePlan:
    ws: Workspace
    base: str
    upstream: str | None
    shared: str | None


CHECKOUT_REFS = {
    "@", "HEAD", "FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD", "REBASE_HEAD",
    "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_HEAD", "AUTO_MERGE",
}


def resolve_base(root: Path, ref: str, current: Workspace | None) -> tuple[str, str | None]:
    """Pin a commit and, for a local branch, its exact upstream name."""
    if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", ref):
        return require_commit_id(root, ref, label="--base-ref"), None

    # Never ask Git to guess a short revision: tags can shadow branches, and
    # checkout-relative expressions would be evaluated in the primary checkout.
    if ref.upper() not in CHECKOUT_REFS:
        for prefix in ("refs/heads/", "refs/remotes/"):
            full = ref if ref.startswith("refs/") else prefix + ref
            if full.startswith(prefix) and branch_exists(root, full):
                upstream = full[len(prefix):] if prefix == "refs/heads/" else None
                return ref_commit(root, full), upstream

    example = f" (for example {current.branch})" if current else ""
    raise CliError(f"Invalid --base-ref {ref!r}. Use an explicit branch{example} or a full commit ID.")


def prepare_create(repository: Repository, args, current: Workspace | None = None) -> CreatePlan:
    root = repository.path
    ws = Workspace(repository, args.workspace_name)
    for name in ("goal", "acceptance"):
        values = [args.goal] if name == "goal" else args.acceptance
        if any(not value.strip() for value in values):
            raise CliError(f"--{name} must not be blank.")
    repository.root.require_available_name(ws.name)
    ref = f"refs/heads/{ws.branch}"
    if git(root, "check-ref-format", ref, check=False).returncode:
        raise CliError(f"Invalid workspace branch: {ws.branch}")
    # Git also rejects a branch that would shadow an existing namespace, and
    # case-insensitive filesystems cannot distinguish worktree/Foo from worktree/foo.
    ref_folded = ref.casefold()
    prefix_folded = ref_folded + "/"
    existing_refs = git(root, "for-each-ref", "--format=%(refname)", f"refs/heads/{BRANCH_PREFIX}").stdout.splitlines()
    for existing in existing_refs:
        existing_folded = existing.casefold()
        if existing_folded == ref_folded or existing_folded.startswith(prefix_folded):
            raise CliError(f"Branch already exists or conflicts with {ws.branch}; choose a different workspace name.")
    namespace = BRANCH_PREFIX.rstrip("/")
    if branch_exists(root, f"refs/heads/{namespace}"):
        raise CliError(f"Branch {namespace} blocks the workspace branch namespace.")
    base, upstream = resolve_base(root, args.base_ref, current)
    shared = None
    if upstream and upstream.startswith(BRANCH_PREFIX):
        candidate = upstream[len(BRANCH_PREFIX):]
        # Link only a parent registered in the same root and repository.
        parent_tree = repository.root.storage / candidate / "worktree"
        if "/" not in candidate and branch_worktree(root, upstream) == parent_tree:
            notes = Workspace(repository, candidate).path / "NOTES.md"
            if notes.is_file() and not notes.is_symlink():
                shared = candidate
    return CreatePlan(ws, base, upstream, shared)


def create_workspace(plan: CreatePlan, args) -> None:
    ws = plan.ws
    ws.repository.root.claim(ws.name)
    try:
        git(ws.repository.path, "worktree", "add", "-b", ws.branch, str(ws.tree), plan.base)
        # Drop any leftover config section from a manually removed branch before writing fresh metadata.
        git(ws.repository.path, "config", "--local", "--remove-section", f"branch.{ws.branch}", check=False)
        if plan.upstream:
            git(ws.repository.path, "branch", f"--set-upstream-to=refs/heads/{plan.upstream}", ws.branch)
        git(ws.repository.path, "config", "--local", f"branch.{ws.branch}.workspaceBase", plan.base)
        write_records(ws, args, plan.base, plan.shared)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CliError(
            f"Creation incomplete; inspect anything left at {ws.path}\n{error_message(exc)}"
        ) from exc


def created_fields(plan: CreatePlan) -> dict:
    ws = plan.ws
    return dict(repo=ws.repository.name, name=ws.name, branch=ws.branch, base=plan.base,
                notes=str(ws.path / "NOTES.md"), worktree=str(ws.tree))


def created_text(entry: dict) -> str:
    return (
        "Workspace created: {name}\nRepository: {repo}\nBranch: {branch}\nBase commit: {base}\n"
        "Workspace workdir\n  {worktree}\nRecords: {notes}".format(**entry)
    )


def cmd_create(repository: Repository, args) -> int:
    plan = prepare_create(repository, args, current=getattr(args, "current_workspace", None))
    repository.root.require_unregistered({plan.ws.tree})
    create_workspace(plan, args)
    entry = created_fields(plan)
    return emit(args, created_text(entry), **entry)


def batch_item(item) -> argparse.Namespace:
    def nonblank(value):
        if not isinstance(value, str) or not value.strip():
            return False
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True

    if not isinstance(item, dict):
        raise CliError("Expected an object.")
    unknown = item.keys() - {"name", "base_ref", "goal", "acceptance", "boundary", "context"}
    if unknown:
        raise CliError(f"Unknown fields: {', '.join(sorted(unknown))}")
    for field in ("name", "base_ref", "goal"):
        if not nonblank(item.get(field)):
            raise CliError(f"{field} must be a nonblank UTF-8 string.")
    if "\0" in item["base_ref"]:
        raise CliError("base_ref must not contain NUL.")
    for field in ("acceptance", "boundary", "context"):
        values = item.get(field, [])
        required = field == "acceptance"
        if not isinstance(values, list) or (required and not values) or not all(map(nonblank, values)):
            size = "a nonempty" if required else "an"
            raise CliError(f"{field} must be {size} array of nonblank UTF-8 strings.")
    return argparse.Namespace(
        workspace_name=item["name"], base_ref=item["base_ref"], goal=item["goal"],
        acceptance=item["acceptance"], boundary=item.get("boundary", []), context=item.get("context", []),
    )


def cmd_batch(repository: Repository, args) -> int:
    current = getattr(args, "current_workspace", None)
    items = []
    names = set()
    for index, item in enumerate(args.items, 1):
        try:
            spec = batch_item(item)
            folded = spec.workspace_name.casefold()
            if folded in names:
                raise CliError(f"Duplicate workspace name: {spec.workspace_name}")
            names.add(folded)
            items.append(spec)
        except CliError as exc:
            raise CliError(f"Batch item {index}: {exc}") from exc

    plans = []
    for index, spec in enumerate(items, 1):
        try:
            plan = prepare_create(repository, spec, current=current)
            plans.append((plan, spec))
        except CLI_ERRORS as exc:
            raise CliError(f"Batch item {index} ({spec.workspace_name}): {error_message(exc)}") from exc

    repository.root.require_unregistered({plan.ws.tree for plan, _ in plans})
    # Every base is pinned before the first mutation, including before any Git hook runs.
    created = []
    failed = None
    not_attempted = []
    for index, (plan, spec) in enumerate(plans):
        try:
            create_workspace(plan, spec)
        except CLI_ERRORS as exc:
            failed = dict(name=plan.ws.name, error=error_message(exc))
            not_attempted = [remaining.ws.name for remaining, _ in plans[index + 1:]]
            break
        created.append(created_fields(plan))

    lines = [created_text(entry) for entry in created]
    if failed:
        lines.append("Failed: {name}\n{error}".format(**failed))
        lines.append("Not attempted: " + (", ".join(not_attempted) or "(none)"))
    return emit(args, "\n\n".join(lines), code=1 if failed else 0,
                created=created, failed=failed, not_attempted=not_attempted)


class WorkspaceReads:
    """A per-command observation, never used as authorization for writes."""

    def __init__(self, repository: Repository):
        self.repository = repository
        self.by_path = {}
        self.by_branch = {}
        for entry in worktrees(repository.path):
            path = Path(entry["worktree"])
            self.by_path[path] = entry
            if "branch" in entry:
                self.by_branch.setdefault(entry["branch"], []).append(path)

    def names(self) -> set[str]:
        # Include stale registrations, but not retained branches without checkouts.
        return {
            path.parent.name for path in self.by_path
            if path.name == "worktree" and path.parent.parent == self.repository.root.storage
        }

    def load_metadata(self, names) -> None:
        root = self.repository.path
        self.common = common_dir(root)
        self.refs = {}
        refs = git(root, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(upstream)")
        for line in refs.stdout.split("\n"):
            if line:
                ref, oid, upstream = line.split("\0")
                self.refs[ref] = (oid, upstream)

        def config_entries(pattern: str, *options: str) -> list[str]:
            result = git(root, "config", *options, "--null", "--get-regexp", pattern, check=False)
            if result.returncode != 1 or result.stderr:  # Exit 1 with no output means no matches.
                result.check_returncode()
            return result.stdout.split("\0")[:-1]

        # Only direct local configuration records the initial base, as in review.
        self.base_config = {}
        for entry in config_entries(r"^branch\..*\.workspacebase$", "--local"):
            key, _, value = entry.partition("\n")
            self.base_config.setdefault(key, []).append(value)
        keys = {f"refs/heads/{BRANCH_PREFIX}{name}" for name in names}
        # Empty %(upstream) can mean either absent or configured but unresolvable.
        # Only in that case consult Git's effective configuration, including includes.
        self.merge_keys = set()
        if any(not self.refs.get(key, (None, ""))[1] for key in keys):
            self.merge_keys.update(config_entries(r"^branch\..*\.merge$", "--includes", "--name-only"))
        oids = {self.refs[key][0] for key in keys & self.refs.keys()}
        for name in names:
            values = self.base_config.get(f"branch.{BRANCH_PREFIX}{name}.workspacebase", [])
            if len(values) == 1 and re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", values[0]):
                oids.add(values[0].lower())
        self.commits = set()
        if oids:
            result = git(
                root, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                input="\n".join(sorted(oids)) + "\n",
            )
            self.commits = {oid for oid, _, kind in (line.partition(" ") for line in result.stdout.splitlines())
                            if kind == "commit"}

    def describe(self, name: str) -> dict:
        branch = BRANCH_PREFIX + name
        ref = f"refs/heads/{branch}"
        oid, upstream_ref = self.refs.get(ref, (None, ""))
        head = oid if oid in self.commits else None
        base_values = self.base_config.get(f"branch.{branch}.workspacebase", [])
        upstream = re.sub(r"^refs/(?:heads|remotes)/", "", upstream_ref) or None
        problems = []
        if not head:
            problems.append(f"Workspace branch is missing or does not reference a commit: {branch}")
        base = None
        if len(base_values) > 1:
            problems.append(f"Multiple recorded initial bases in branch.{branch}.workspaceBase")
        elif len(base_values) == 1:
            raw_base = base_values[0]
            if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", raw_base):
                problems.append("Recorded initial base is not a full commit ID")
            elif raw_base.lower() not in self.commits:
                problems.append(f"Recorded initial base is not a commit: {raw_base.lower()}")
            else:
                base = raw_base.lower()
        item = dict(
            repo=self.repository.name, name=name, branch=branch, head=head, base=base, upstream=upstream,
            upstream_ref=upstream_ref or None,
            upstream_configured=bool(upstream_ref or f"branch.{branch}.merge" in self.merge_keys),
            ahead=None, behind=None, dirty=None, worktree=None, notes=None,
            worktree_state="unknown", problems=problems,
        )
        if upstream_ref and upstream_ref not in self.refs:
            problems.append(f"Upstream ref is missing: {upstream_ref}")
        elif upstream_ref and head:
            try:
                item["ahead"], item["behind"] = base_relation(self.repository.path, head, self.refs[upstream_ref][0])
            except CLI_ERRORS as exc:
                problems.append(error_message(exc))
        elif item["upstream_configured"] and not upstream_ref:
            problems.append("Configured upstream could not be resolved")
        try:
            ws = Workspace(self.repository, name)
            if not ws.path.is_dir():
                raise CliError(f"Workspace directory is missing: {ws.path}")
        except CLI_ERRORS as exc:
            problems.append(error_message(exc))
            return item
        notes = ws.path / "NOTES.md"
        try:
            plain_file(notes)
            item["notes"] = str(notes)
        except FileNotFoundError:
            problems.append(f"Workspace notes are missing: {notes}")
        except CLI_ERRORS as exc:
            problems.append(error_message(exc))
        try:
            self.checkout(ws, ref, item)
        except CLI_ERRORS as exc:
            problems.append(error_message(exc))
        return item

    def checkout(self, ws: Workspace, ref: str, item: dict) -> None:
        registered = self.by_branch.get(ref, [])
        if len(registered) > 1:
            raise CliError(f"Branch is checked out in multiple worktrees: {ws.branch}")
        if registered and registered[0] != ws.tree:
            raise CliError(f"{ws.branch} is checked out at {registered[0]}")
        entry = self.by_path.get(ws.tree)
        if not ws.tree.exists():
            item["worktree_state"] = "missing"
            raise CliError(f"Worktree is missing; inspect its Git registration: {ws.tree}")
        if not entry:
            raise CliError(f"Not a registered Git worktree: {ws.tree}")
        item["problems"].extend(checkout_operations(ws.tree, self.common, linked=True))
        if entry.get("branch") != ref:
            raise CliError(f"worktree branch must be '{ws.branch}'.")
        if item["head"] is not None and entry.get("HEAD") != item["head"]:
            raise CliError(f"Worktree HEAD changed during inspection: {ws.tree}")
        item.update(worktree=str(ws.tree), worktree_state="present")
        item["dirty"] = dirty(ws.tree)


def checkout_text(item: dict) -> str:
    if item["dirty"] is not None:
        return "dirty" if item["dirty"] else "clean"
    return "unknown" if item["worktree_state"] == "present" else item["worktree_state"]


def show_status(item: dict) -> str:
    lines = [
        f"Workspace: {item['name']}",
        f"Repository: {item['repo']}",
        f"Branch: {item['branch']}",
        f"HEAD: {item['head'] or 'unknown'}",
        f"Initial base: {item['base'] or 'none recorded'}",
        relation_text(item),
    ]
    if item["worktree"] is not None:
        lines += ["Workspace workdir", f"  {item['worktree']}", f"Git status: {checkout_text(item)}"]
    else:
        lines.append(f"Worktree: {item['worktree_state']}")
    lines.append(f"Notes: {item['notes'] or 'unavailable'}")
    lines.extend(f"Needs inspection: {problem}" for problem in item["problems"])
    return "\n".join(lines)


def cmd_status(repository: Repository, args) -> int:
    name = args.workspace_name
    root = repository.root.records(name)
    reads = WorkspaceReads(repository)
    if not os.path.lexists(root) and root / "worktree" not in reads.by_path:
        raise CliError(f"Workspace directory is missing: {root}")
    reads.load_metadata([name])
    item = reads.describe(name)
    return emit(args, show_status(item), code=int(bool(item["problems"])), workspace=item)


def list_repository(reads: WorkspaceReads, names: list[str]) -> tuple[list[str], list[dict], list[dict]]:
    repository = reads.repository
    lines = [f"Repository: {repository.name}"]
    if not names:
        lines.append("No active workspaces found.")
        return lines, [], []
    reads.load_metadata(names)
    by_ref = {}
    for name in names:
        item = reads.describe(name)
        by_ref[f"refs/heads/{item['branch']}"] = item
    children = {}
    for ref, item in by_ref.items():
        parent = item["upstream_ref"]
        children.setdefault(parent if parent in by_ref and parent != ref else None, []).append(ref)
    workspaces, errors = [], []
    seen = set()
    # Start at roots, then cover cycles without recursion or repeated entries.
    for start in children.get(None, []) + list(by_ref):
        pending = [(start, 0)]
        while pending:
            ref, depth = pending.pop()
            if ref in seen:
                continue
            seen.add(ref)
            item = by_ref[ref]
            name = item["name"]
            label = name if name.isprintable() else repr(name)
            branch = item["branch"]
            branch = branch if branch.isprintable() else repr(branch)
            line = (
                f"{'  ' * depth}Workspace: {label} ({branch}) "
                f"{(item['head'] or 'unknown')[:12]} {checkout_text(item)} | {relation_text(item, nested=depth > 0)}"
            )
            if item["problems"]:
                root = str(repository.root.storage / name)
                summary = "; ".join(
                    " ".join(problem.replace(root, label).splitlines()) for problem in item["problems"]
                )
                line += f" | Needs inspection: {summary}"
                errors.append(dict(repo=repository.name, name=name, message="; ".join(item["problems"])))
            lines.append(line)
            workspaces.append(item)
            pending.extend((child, depth + 1) for child in reversed(children.get(ref, [])))
    return lines, workspaces, errors


def cmd_list(root: Root, selected: str | None, args) -> int:
    lines, workspaces, errors = [], [], []
    # Only the complete inventory can tell whether records lack a registration.
    unclaimed = set()
    if root.storage.exists() and (selected is None or len(root.repos) == 1):
        unclaimed = {p.name for p in root.storage.iterdir()
                     if not p.name.startswith(".") and (p.is_symlink() or p.is_dir())}
    for name in [selected] if selected else sorted(root.repos):
        try:
            reads = WorkspaceReads(root.repository(name))
            names = reads.names()
            unclaimed.difference_update(names)
            repo_lines, repo_items, repo_errors = list_repository(reads, sorted(names))
        except CLI_ERRORS as exc:
            detail = error_message(exc)
            lines.extend([f"Repository: {name}", f"Needs inspection: {detail}"])
            errors.append(dict(repo=name, name=None, message=detail))
        else:
            lines.extend(repo_lines)
            workspaces.extend(repo_items)
            errors.extend(repo_errors)
    if not any(error["name"] is None for error in errors):
        for name in sorted(unclaimed):
            label = name if name.isprintable() else repr(name)
            detail = "No registered worktree; inspect the workspace records."
            lines.append(f"Workspace: {label} | Needs inspection: {detail}")
            errors.append(dict(repo=None, name=name, message=detail))
    if getattr(args, "current_workspace", None) and selected is not None and len(root.repos) > 1 and not args.repo:
        lines.append(
            f"Note: limited to {selected} from inside a managed checkout; "
            f"run from the root to inspect all repositories and unregistered directories."
        )
    return emit(args, "\n".join(lines), code=int(bool(errors)), workspaces=workspaces, errors=errors)


def replay_command(ws: Workspace, args, *options: str) -> list[str]:
    command = [str(Path(__file__).with_name("git-workspace-cli").resolve()), args.command,
               "--workspace-name", ws.name, "--repo", ws.repository.name]
    if args.json:
        command.append("--json")
    return [*command, *options]


def cmd_integrate(repository: Repository, args) -> int:
    root = repository.path
    ws = Workspace(repository, args.workspace_name)
    if args.target == ws.branch:
        raise CliError("Target must differ from the workspace branch.")
    head = inspect(ws, clean=True)
    target = local_branch(root, args.target)
    if not args.plan:
        if head != require_commit_id(root, args.expected_head, label="--expected-head"):
            raise CliError("Candidate HEAD changed; review and verify the new commit.")
        if target != require_commit_id(root, args.expected_target, label="--expected-target"):
            raise CliError(
                "Target advanced or changed; merge its current tip into the candidate and verify again."
            )
    require_ancestor(
        root,
        target,
        head,
        f"Target {args.target} is not an ancestor of {ws.branch}; "
        f"merge {args.target} into {ws.branch} in {ws.tree}, verify, and run integrate again.",
    )
    checked_out = branch_worktree(root, args.target)
    if checked_out is not None:
        plain_directory(checked_out)
        if not checked_out.is_dir():
            raise CliError(f"Target worktree is missing: {checked_out}")
        require_idle_checkout(root, checked_out, linked=checked_out != root)
        if (
            git(checked_out, "symbolic-ref", "HEAD").stdout.strip()
            != f"refs/heads/{args.target}"
        ):
            raise CliError("Target checkout changed; inspect before retrying.")
        if dirty(checked_out):
            raise CliError(f"Target worktree has uncommitted changes: {checked_out}")
    if args.plan:
        command = replay_command(ws, args, "--target", args.target,
                                 "--expected-target", target, "--expected-head", head)
        cwd = str(repository.root.path)
        return emit(
            args, f"Preflight only. After review, tests and authorization, run from {cwd}:\n"
            f"{shlex.join(command)}", plan=True, repo=repository.name, name=ws.name,
            branch=ws.branch, target=args.target, expected_target=target, expected_head=head,
            cwd=cwd, argv=command,
        )
    if checked_out is None:
        git(root, "update-ref", f"refs/heads/{args.target}", head, target)
    else:
        # --config-env handles '=' in branch names. Pin the strategy too: a
        # pull.twohead strategy such as 'ours' can disable even --ff-only.
        git(
            checked_out,
            f"--config-env=branch.{args.target}.mergeoptions=WS_EMPTY_MERGE_OPTIONS",
            "merge",
            "--strategy=ort",
            "--ff-only",
            "--no-squash",
            "--no-commit",
            "--no-edit",
            "--no-autostash",
            "--no-overwrite-ignore",
            head,
            env=dict(os.environ, WS_EMPTY_MERGE_OPTIONS=""),
        )
        if dirty(checked_out):
            raise CliError(
                "Target has changes after fast-forward; inspect before cleanup."
            )
    if local_branch(root, args.target) != head:
        raise CliError("Target changed during integration; inspect before proceeding.")
    return emit(args, f"Integrated {head} into {args.target}. No push or release performed.",
                plan=False, repo=repository.name, name=ws.name, target=args.target,
                previous_target=target, head=head)


def review_git_command(root: Path, *args: str) -> list[str]:
    # An unstaged diff must not refresh the index on disk or invoke fsmonitor.
    return ["git", "--no-optional-locks", "--no-replace-objects", "-C", str(root),
            "-c", "diff.autoRefreshIndex=false", "-c", "core.fsmonitor=false", *args]


def review_git(root: Path, *args: str, allowed: tuple[int, ...] = (0,)):
    result = subprocess.run(review_git_command(root, *args), capture_output=True,
                            env=dict(os.environ, LC_ALL="C"))
    if result.returncode not in allowed:
        detail = os.fsdecode(result.stderr).strip()
        raise CliError(detail or f"git {args[0]} failed (exit {result.returncode}).")
    return result


def review_base(ws: Workspace) -> str:
    key = f"branch.{ws.branch}.workspaceBase"
    value = review_git(ws.repository.path, "config", "--local", "--null", "--get-all", key,
                       allowed=(0, 1)).stdout
    if not re.fullmatch(rb"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\x00", value):
        raise CliError(f"Expected one recorded full creation commit in {key}.")
    base = value[:-1].decode("ascii").lower()
    resolved = review_git(ws.repository.path, "rev-parse", "--verify", "--end-of-options",
                          f"{base}^{{commit}}").stdout.strip()
    if resolved != base.encode("ascii"):
        raise CliError(f"Recorded baseline is not a commit: {base}")
    return base


def review_check(output: bytes, paths: list[bytes]) -> list[dict]:
    if not output or not paths:
        return []
    # --check has no NUL framing. Match known paths verbatim, then omit source lines.
    pattern = re.compile(rb"^(" + b"|".join(map(re.escape, sorted(paths, key=len, reverse=True)))
                         + rb"):([0-9]+): ([^\n]+)\n", re.MULTILINE)
    notes = []
    offset = 0
    while offset < len(output):
        match = pattern.match(output, offset)
        if match is None:
            raise CliError("Could not attribute git diff --check findings; retry with the worktree idle.")
        path, line, message = match.groups()
        notes.append(dict(path=os.fsdecode(path), line=int(line), message=os.fsdecode(message)))
        offset = match.end()
        if (message.endswith(b".") and message != b"new blank line at EOF."
                and output[offset:offset + 1] == b"+"):
            offset = output.index(b"\n", offset) + 1
    return notes


def review_layer(tree: Path, *selection: str) -> tuple[dict, dict]:
    flags = ("--no-ext-diff", "--no-textconv", "--no-renames", "--no-relative",
             "--ignore-submodules=none", "--submodule=short", "--no-color")
    stats = review_git(tree, "diff", *flags, "--numstat", "-z", *selection, "--").stdout
    files, paths = [], []
    for row in stats.split(b"\0")[:-1]:
        added, deleted, path = row.split(b"\t", 2)
        binary = added == deleted == b"-"
        paths.append(path)
        files.append(dict(path=os.fsdecode(path), added=None if binary else int(added),
                          deleted=None if binary else int(deleted), binary=binary))
    checked = review_git(tree, "diff", *flags, "--check", *selection, "--", allowed=(0, 2))
    diagnostics = review_check(checked.stdout, paths)
    if checked.returncode and not diagnostics:
        detail = os.fsdecode(checked.stderr).strip()
        raise CliError(detail or "Could not attribute git diff --check findings; retry with the worktree idle.")
    command = shlex.join(review_git_command(tree, "diff", *flags, "--binary", *selection, "--"))
    return dict(files=files, diff_command=command), dict(ok=checked.returncode == 0,
                                                         diagnostics=diagnostics)


def cmd_review(repository: Repository, args) -> int:
    ws = Workspace(repository, args.workspace_name)
    head = inspect(ws)
    base = review_base(ws)
    upstream = review_git(ws.repository.path, "for-each-ref", "--format=%(upstream:short)",
                          f"refs/heads/{ws.branch}").stdout
    upstream = os.fsdecode(upstream.rstrip(b"\n"))
    if review_git(ws.tree, "ls-files", "--unmerged", "-z").stdout:
        raise CliError(f"Worktree has unmerged index entries: {ws.tree}")
    layers, checks = {}, {}
    for layer, selection in (("committed", (base, head)), ("staged", ("--cached", head)),
                             ("unstaged", ())):
        layers[layer], checks[layer] = review_layer(ws.tree, *selection)
    commits = review_git(ws.repository.path, "rev-list", f"{base}..{head}").stdout.decode("ascii").splitlines()
    layers["committed"]["commits"] = commits
    paths = review_git(ws.tree, "ls-files", "--others", "--exclude-standard", "-z").stdout
    untracked = [os.fsdecode(path) for path in paths.split(b"\0")[:-1]]
    if inspect(ws) != head or review_base(ws) != base:
        raise CliError("Workspace HEAD or recorded baseline changed during review; retry when idle.")

    notes = ws.path / "NOTES.md"
    lines = [f"Workspace: {ws.name}", f"Branch: {ws.branch}", f"Worktree: {str(ws.tree)!r}",
             f"Notes: {str(notes)!r}", f"Base: {base}", f"HEAD: {head}",
             f"Upstream: {upstream or '(none)'}", f"Commits since base: {len(commits)}"]
    if not any(layer["files"] for layer in layers.values()) and not untracked:
        lines.append("No changes in the committed diff, index or worktree.")
    for layer, data in layers.items():
        lines.append(f"{layer.capitalize()}: {len(data['files'])} changed path(s)")
        for item in data["files"]:
            stats = "binary" if item["binary"] else f"+{item['added']} -{item['deleted']}"
            lines.append(f"  {item['path']!r}: {stats}")
        check = checks[layer]
        lines.append("  Diff check: " + ("passed" if check["ok"] else "findings"))
        for note in check["diagnostics"]:
            lines.append(f"    {note['path']!r}:{note['line']}: {note['message']}")
        if data["files"]:
            lines.append(f"  Full diff: {data['diff_command']}")
    lines.append(f"Untracked: {len(untracked)} path(s); inspect separately (contents not read).")
    lines.extend(f"  {path!r}" for path in untracked)
    code = int(any(not check["ok"] for check in checks.values()))
    return emit(args, "\n".join(lines), code=code, repo=repository.name, repository=str(ws.repository.path),
                name=ws.name, base=base, head=head, upstream=upstream or None, branch=ws.branch,
                worktree=str(ws.tree), notes=str(notes), untracked=untracked, checks=checks, **layers)


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def record_manifest(root: Path, *, exclude_worktree: bool = False) -> dict:
    """Inventory real files and directories; never dereference archive links."""
    result = {}

    def visit(directory: Path) -> None:
        for path in sorted(directory.iterdir()):
            relative = path.relative_to(root).as_posix()
            if exclude_worktree and relative == "worktree":
                continue
            if path.name.casefold() == ".git":
                raise CliError(f"Cannot archive a nested Git checkout as workspace records: {directory}")
            info = path.lstat()
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISDIR(info.st_mode):
                result[relative] = {"type": "directory", "mode": mode}
                visit(path)
            elif stat.S_ISREG(info.st_mode):
                result[relative] = {
                    "type": "file",
                    "mode": mode,
                    "size": info.st_size,
                    "sha256": file_digest(path),
                }
            else:
                raise CliError(f"Cannot archive a link or special file: {path}")

    visit(root)
    return result


def ignored_paths(ws: Workspace) -> list[str]:
    output = git(
        ws.tree,
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        "--directory",
        "-z",
    ).stdout
    return sorted(filter(None, output.split("\0")))


def require_leaf(ws: Workspace) -> None:
    # A sibling directory can still depend on this checkout's branch and records.
    refs = git(ws.repository.path, "for-each-ref", "--format=%(refname)%00%(upstream)",
               f"refs/heads/{BRANCH_PREFIX}").stdout
    upstream = f"refs/heads/{ws.branch}"
    children = {line.partition("\0")[0] for line in refs.split("\n") if line.endswith("\0" + upstream)}
    if not children:
        return
    for entry in worktrees(ws.repository.path):
        if entry.get("branch") in children:
            raise CliError(
                f"Cannot release {ws.name}: an active child still tracks its branch at {entry['worktree']}."
            )


def release_snapshot(ws: Workspace, merged_into: str | None) -> dict:
    head = inspect(ws, clean=True)
    require_leaf(ws)
    target = None
    if merged_into is not None:
        if merged_into == ws.branch:
            raise CliError("Recovery target must differ from the workspace branch.")
        target = local_branch(ws.repository.path, merged_into)
        require_ancestor(
            ws.repository.path,
            head,
            target,
            f"Workspace commit {head} is not contained in {merged_into}; "
            f"integrate and verify it first, or omit --merged-into to keep {ws.branch}.",
        )
    return {
        "root": str(ws.repository.root.path),
        "repo": ws.repository.name,
        "repository": str(ws.repository.path),
        "git_common_dir": str(common_dir(ws.repository.path)),
        "workspace_name": ws.name,
        "workspace_path": str(ws.path),
        "worktree_path": str(ws.tree),
        "archive_parent": str(ws.archives),
        "branch": ws.branch,
        "commit_hash": head,
        "merged_into": merged_into,
        "target_commit": target,
        "records": record_manifest(ws.path, exclude_worktree=True),
        "discarded_ignored_paths": ignored_paths(ws),
    }


def confirmation(snapshot: dict) -> str:
    encoded = json.dumps(snapshot, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def publish_archive(ws: Workspace, snapshot: dict) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%fZ")
    archive = ws.archives / f"{stamp}-{ws.name}"
    staging = archive.with_name(f".{archive.name}.staging")
    staging.mkdir(parents=True, mode=0o700)
    records = staging / "records"
    records.mkdir()
    try:
        for path in ws.path.iterdir():
            if path.name == "worktree":
                continue
            if path.is_dir():
                shutil.copytree(path, records / path.name, symlinks=True)
            else:
                shutil.copy2(path, records / path.name, follow_symlinks=False)
        if record_manifest(records) != snapshot["records"]:
            raise CliError(
                "Archive differs from the release plan; source workspace was not removed."
            )
        if release_snapshot(ws, snapshot["merged_into"]) != snapshot:
            raise CliError(
                "Workspace changed while archiving; inspect and request a new plan."
            )
        metadata = dict(snapshot, archived_at=datetime.now(timezone.utc).isoformat())
        (staging / "archive.json").write_text(
            json.dumps(metadata, ensure_ascii=True, indent=2) + "\n",
            encoding="utf-8",
        )
        staging.rename(archive)
    except (OSError, CliError, subprocess.CalledProcessError) as exc:
        raise CliError(
            f"Archive not published; source workspace preserved. "
            f"Inspect partial archive: {staging}\n{exc}"
        ) from exc
    return archive


def delete_merged_branch(ws: Workspace, snapshot: dict) -> None:
    if branch_worktree(ws.repository.path, ws.branch) is not None:
        raise CliError("Workspace branch was checked out again; it was not deleted.")
    # One ref transaction guards both reachability and deletion against tip changes.
    git(
        ws.repository.path,
        "update-ref",
        "--stdin",
        input=(
            "start\n"
            f"verify refs/heads/{snapshot['merged_into']} {snapshot['target_commit']}\n"
            f"delete refs/heads/{ws.branch} {snapshot['commit_hash']}\n"
            "prepare\ncommit\n"
        ),
    )
    # Upstream and recorded base live in the branch section; do not leave them behind.
    git(ws.repository.path, "config", "--remove-section", f"branch.{ws.branch}", check=False)


def cmd_release(repository: Repository, args) -> int:
    ws = Workspace(repository, args.workspace_name)
    snapshot = release_snapshot(ws, args.merged_into)
    token = confirmation(snapshot)
    if args.confirm is None:
        files = [
            item for item in snapshot["records"].values() if item["type"] == "file"
        ]
        entries = sorted({path.split("/")[0] for path in snapshot["records"]})
        size = sum(item["size"] for item in files)
        discarded = snapshot["discarded_ignored_paths"]
        cwd = str(repository.root.path)
        command = replay_command(ws, args)
        if args.merged_into:
            command.extend(["--merged-into", args.merged_into])
        command.extend(["--confirm", token])
        lines = [
            f"Release plan: {ws.name}\nCommit: {snapshot['commit_hash']}",
            f"Archive all records outside worktree/: {len(files)} files, {size} bytes",
            f"Entries: {json.dumps(entries)}",
            f"Archive parent: {ws.archives}",
            f"Remove workspace: {ws.path}",
            f"Ignored worktree paths to discard (not archived): {json.dumps(discarded)}",
            (f"Delete branch after verifying it is contained in {args.merged_into}."
             if args.merged_into else f"Preserve branch: {ws.branch}"),
            f"No workspace or branch changed. Stop writers before confirming from {cwd}:",
            shlex.join(command),
        ]
        return emit(
            args, "\n".join(lines), plan=True, repo=repository.name, name=ws.name,
            branch=ws.branch, head=snapshot["commit_hash"], merged_into=args.merged_into,
            target_commit=snapshot["target_commit"], archive_parent=str(ws.archives),
            remove=str(ws.path), discarded_ignored_paths=discarded, entries=entries,
            files=len(files), bytes=size, cwd=cwd, argv=command,
        )
    if args.confirm != token:
        raise CliError(
            "Release plan changed or confirmation is invalid; request a fresh plan."
        )
    cwd = Path.cwd()
    if cwd == ws.path or ws.path in cwd.parents:
        raise CliError(f"Confirm release from outside the workspace at {repository.root.path}.")
    archive = publish_archive(ws, snapshot)
    try:
        git(ws.repository.path, "worktree", "remove", str(ws.tree))
        if record_manifest(ws.path) != snapshot["records"]:
            raise CliError(
                "Workspace records changed after archiving; remaining files were preserved."
            )
        if args.merged_into:
            delete_merged_branch(ws, snapshot)
        shutil.rmtree(ws.path)
    except (OSError, CliError, subprocess.CalledProcessError) as exc:
        raise CliError(
            f"Release incomplete; verified archive is at {archive}. "
            f"Inspect remaining workspace and branch before retrying.\n{exc}"
        ) from exc
    outcome = (f"deleted; code retained in {args.merged_into}" if args.merged_into
               else f"preserved: {ws.branch}")
    return emit(args, f"Release complete.\nArchive: {archive}\nBranch: {outcome}",
                plan=False, repo=repository.name, name=ws.name, archive=str(archive),
                branch=ws.branch, deleted=args.merged_into is not None, merged_into=args.merged_into)


def read_batch(source: str) -> list:
    try:
        if source == "-":
            if sys.stdin.isatty():
                raise CliError("Pipe a JSON array to --batch - or specify a JSON file.")
            text = sys.stdin.read()
        else:
            path = Path(source)
            if not path.is_file():
                raise CliError(f"Expected a batch JSON file: {path}")
            text = path.read_text(encoding="utf-8")
        items = json.loads(text, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as exc:
        raise CliError(f"Invalid batch JSON: {exc}") from exc
    if not isinstance(items, list) or not items:
        raise CliError("--batch requires a non-empty JSON array of workspace objects.")
    return items


def dispatch(repository: Repository, args) -> int:
    if args.command == "create":
        single = (args.workspace_name, args.base_ref, args.goal, args.acceptance)
        if args.batch is None:
            if not all(single):
                raise CliError("create requires --workspace-name, --base-ref, --goal and --acceptance or --batch.")
        else:
            if any(v is not None for v in single) or args.boundary or args.context:
                raise CliError("--batch cannot be combined with single-workspace fields.")
            # Never hold a repository lock while waiting for the input stream.
            args.items = read_batch(args.batch)
            args.func = cmd_batch
    if args.command == "integrate":
        provided = (args.expected_target is not None, args.expected_head is not None)
        if args.plan and any(provided):
            raise CliError("--plan cannot be combined with expected commits.")
        if not args.plan and not all(provided):
            raise CliError("Pass both --expected-target and --expected-head or use --plan for a preview.")
    if args.command == "create" or (args.command == "integrate" and not args.plan) or (
        args.command == "release" and args.confirm is not None
    ):
        with repository_lock(repository.path):
            return args.func(repository, args)
    return args.func(repository, args)


def run_command(args) -> int:
    check_environment()
    cwd = Path.cwd()
    if args.command == "init":
        return cmd_init(cwd, args)
    root, current = discover(cwd)
    if not root.repos:
        raise CliError(f"No repositories at {root.path}. Register a primary checkout with init --repo PATH.")
    args.current_workspace = current
    selected = select_repository(root, current, args)
    if args.command == "list":
        return cmd_list(root, selected, args)
    return dispatch(root.repository(selected), args)


def build_parser():
    parser = Parser(
        prog="git-workspace-cli",
        description="Manage .workspace/<name>/ checkouts in one root across local Git repositories.",
        epilog="Exit status: 0 on success; 1 on incomplete results or review findings; "
        "2 on error. Inspect reported state before retrying. "
        "Append --json to a command for one JSON result. No tests or pushes.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser(
        "init", help="Register local repositories at the current root.",
        description="Add trusted primary checkouts. A primary checkout always includes itself.",
        epilog="Example: init --repo /src/orders-api --repo web=/src/storefront",
    )
    init.add_argument(
        "--repo", action="append", required=True, metavar="[NAME=]PATH",
        help="Repeatable; defaults to the repository directory name. Existing bindings are preserved.",
    )
    listing = commands.add_parser(
        "list", help="Workspace trees grouped by repository; exit 1 if incomplete.",
        description="Group this root's workspaces by repository and indent children under their Git upstreams. "
        "Run from the root to inspect all repositories and unregistered directories; "
        "inside a managed checkout, output is limited to that checkout's repository.",
        epilog="Exit status: 0 when complete; 1 when any repository or workspace needs inspection; 2 on error. "
        "Example: list --repo orders-api",
    )
    create = commands.add_parser(
        "create", help="Create one workspace or a batch of independent workspaces.",
        description="Create flat .workspace/<name>/ directories with NOTES.md and a linked worktree/. "
        "To split existing work, use the parent branch as --base-ref, for example worktree/orders.",
        epilog='Specify --workspace-name, --base-ref, --goal and --acceptance or use '
        '--batch with a JSON array: [{"name":"ui","base_ref":"dev","goal":"Filter",'
        '"acceptance":["UI test passes"]}]. Optional arrays: boundary, context. '
        'Preflight all items before creating any. Runtime failures preserve partial work.',
    )
    create.add_argument("--batch", metavar="FILE", help="JSON array for one repository; - reads stdin.")
    create.add_argument("--workspace-name", help="Root-wide unique slug; creates branch worktree/<name>.")
    create.add_argument(
        "--base-ref",
        help="Explicit starting branch or full commit ID (not HEAD/@); a local branch becomes the upstream.",
    )
    create.add_argument("--goal", help="What the task must achieve.")
    create.add_argument(
        "--boundary",
        action="append",
        default=[],
        help="Repeatable: write scope, forbidden changes, ports or test data.",
    )
    create.add_argument(
        "--acceptance",
        action="append",
        help="Repeatable: a verifiable completion condition.",
    )
    create.add_argument(
        "--context",
        action="append",
        default=[],
        help="Repeatable: a known fact this task needs.",
    )
    create.set_defaults(func=cmd_create)
    status = commands.add_parser(
        "status",
        help="Inspect Git state; does not judge task completion.",
        description="Inspect one workspace's branch, commits, upstream relation, working tree state and notes. "
        "Does not judge task completion.",
        epilog="Exit status: 0 when healthy; 1 when workspace problems need inspection; 2 on error. "
        "Example: status --workspace-name orders",
    )
    status.set_defaults(func=cmd_status)
    review = commands.add_parser(
        "review", help="Collect changes and diff checks, not an acceptance decision.",
        description="Compare the recorded base to HEAD, the index and the working tree. "
        "List untracked paths separately. Does not run tests or read untracked contents.",
        epilog="Exit status: 0 when diff checks pass; 1 when diff checks report findings; 2 on error. "
        "Example: review --workspace-name orders",
    )
    review.set_defaults(func=cmd_review)
    integrate = commands.add_parser(
        "integrate",
        help="Fast-forward a local target to an already verified candidate.",
        description="Fast-forward a local target branch to an already verified workspace candidate. "
        "Rejects divergent history, dirty checkouts and active Git operations.",
        epilog="Exit status: 0 on plan or update; 2 on error. "
        "Example: integrate --workspace-name feature --target dev "
        "--expected-target <full-base-sha> --expected-head <full-verified-sha>",
    )
    integrate.add_argument("--plan", action="store_true", help="Check without updating; print a command pinned to both current tips.")
    integrate.add_argument(
        "--target", required=True, help="Existing local branch name without 'refs/heads/'; never a remote ref."
    )
    integrate.add_argument(
        "--expected-target", help="Full target commit used for verification. Required unless planning.",
    )
    integrate.add_argument(
        "--expected-head", help="Full verified workspace commit. Required unless planning."
    )
    integrate.set_defaults(func=cmd_integrate)
    release = commands.add_parser(
        "release",
        help="Plan release, or execute an unchanged confirmed plan.",
        description="Archive records and remove the checkout. Release children first, confirm from the root.",
        epilog="Exit status: 0 on plan or release; 2 on error. "
        "Example: release --workspace-name feature --merged-into dev; "
        "inspect the plan, then run its --confirm command.",
    )
    release.add_argument(
        "--merged-into",
        help="Delete the workspace branch only if this local branch (short name without 'refs/heads/') contains its tip.",
    )
    release.add_argument(
        "--confirm",
        help="Exact token from a fresh release plan; does not bypass checks.",
    )
    release.set_defaults(func=cmd_release)
    for command in (init, listing, create, status, review, integrate, release):
        command.allow_abbrev = False
        command.add_argument("--json", action="store_true", help="Print one JSON object to stdout.")
    for command in (status, review, integrate, release):
        command.add_argument("--workspace-name", help="Defaults to the workspace containing the current checkout.")
    for command in (listing, create, status, review, integrate, release):
        repo_help = {
            listing: "Limit output to one repository.",
            create: "Choose a repository if the root has several and no current workspace.",
        }.get(command, "Select the registered repository if ownership cannot be determined uniquely.")
        command.add_argument("--repo", action="append", default=[], metavar="NAME", help=repo_help)
    return parser


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = argparse.Namespace(command=argv[0] if argv else None, json="--json" in argv)
    try:
        args = build_parser().parse_args(argv)
        if shutil.which("git") is None:
            raise CliError("Git is required; install it and ensure git is on PATH.")
        return run_command(args)
    except CLI_ERRORS as exc:
        detail = error_message(exc)
        return emit(args, f"Error: {detail}", code=2, error=detail)


if __name__ == "__main__":
    sys.exit(main())
