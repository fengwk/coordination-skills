#!/usr/bin/env python3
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
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


class CliError(Exception):
    """An actionable failure; do not continue with destructive operations."""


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


def git(root: Path, *args: str, check: bool = True, input: str | None = None):
    return subprocess.run(
        ["git", *args],
        cwd=root,
        input=input,
        text=True,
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


def validate_name(name: str) -> None:
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
        or ".." in name
        or name in {"archives", "worktree"}
    ):
        raise CliError("Workspace name must be a flat alphanumeric slug using . _ -.")


@dataclass(frozen=True)
class Location:
    repo: Path
    task_root: Path | None = None
    task_id: str | None = None
    alias: str | None = None

    @property
    def directory(self) -> Path:
        if self.task_root is not None:
            return self.task_root / "work" / self.alias
        return self.repo / ".workspace"

    @property
    def archives(self) -> Path:
        if self.task_root is not None:
            return self.task_root / "archives" / self.alias
        return self.directory / ".archives"

    @property
    def branch_prefix(self) -> str:
        return f"worktree/{self.task_id}/{self.alias}/" if self.alias else "worktree/"

    def check_layout(self) -> None:
        if self.task_root is not None:
            for path in (self.directory.parent, self.directory, self.archives.parent, self.archives):
                plain_directory(path)
                if os.path.lexists(path / ".git"):
                    raise CliError(f"Task layout must not contain a Git repository: {path}")
        else:
            plain_directory(self.directory)


@dataclass(frozen=True)
class Workspace:
    layout: Location
    name: str

    def __post_init__(self):
        validate_name(self.name)
        self.layout.check_layout()
        for path in (self.root, self.tree, self.archives):
            plain_directory(path)
        if self.layout.task_root is not None and os.path.lexists(self.root / ".git"):
            raise CliError(f"Workspace records directory must not be a Git repository: {self.root}")

    @property
    def repo(self) -> Path:
        return self.layout.repo

    @property
    def root(self) -> Path:
        return self.layout.directory / self.name

    @property
    def tree(self) -> Path:
        return self.root / "worktree"

    @property
    def archives(self) -> Path:
        return self.layout.archives

    @property
    def branch(self) -> str:
        return self.layout.branch_prefix + self.name


def workspace(location: Location, name: str | None) -> Workspace:
    if name is None:
        try:
            name = Path.cwd().relative_to(location.directory).parts[0]
        except (ValueError, IndexError) as exc:
            raise CliError("--workspace-name is required outside a workspace.") from exc
    return Workspace(location, name)


def ref_commit(root: Path, ref: str) -> str:
    result = git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    return result.stdout.strip()


def local_branch(root: Path, name: str) -> str:
    ref = f"refs/heads/{name}"
    if git(root, "check-ref-format", ref, check=False).returncode:
        raise CliError(f"Invalid local branch: {name}")
    return ref_commit(root, ref)


def require_commit_id(root: Path, value: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", value):
        raise CliError("Expected a full commit ID, not a branch name or abbreviation.")
    return ref_commit(root, value)


def require_ancestor(root: Path, ancestor: str, descendant: str) -> None:
    result = git(root, "merge-base", "--is-ancestor", ancestor, descendant, check=False)
    if result.returncode == 1:
        raise CliError(
            "Commit is not an ancestor of the destination; merge and verify first."
        )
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


def require_idle(tree: Path) -> None:
    for name in OPERATION_MARKERS:
        path = Path(git(tree, "rev-parse", "--git-path", name).stdout.strip())
        if (tree / path).exists():
            raise CliError(f"Git operation in progress ({name}): {tree}")


def dirty(tree: Path, *, read_only: bool = False) -> bool:
    return bool(
        git(
            tree,
            *(["--no-optional-locks"] if read_only else []),
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=none",
        ).stdout
    )


def require_checkout(repo: Path, tree: Path) -> None:
    actual = Path(git(tree, "rev-parse", "--show-toplevel").stdout[:-1]).resolve()
    if actual != tree or common_dir(tree) != common_dir(repo):
        raise CliError(f"Worktree belongs to a different repository: {tree}")


def inspect(ws: Workspace, *, clean: bool = False, require_tree: bool = False) -> str:
    if not ws.root.is_dir():
        raise CliError(f"Workspace root is missing: {ws.root}")
    registered = branch_worktree(ws.repo, ws.branch)
    if registered is not None and registered.resolve() != ws.tree:
        raise CliError(f"{ws.branch} is checked out at {registered}")
    if ws.tree.exists():
        entries = [
            item for item in worktrees(ws.repo) if Path(item["worktree"]) == ws.tree
        ]
        if not entries:
            raise CliError(f"Not a registered Git worktree: {ws.tree}")
        if entries[0].get("branch") != f"refs/heads/{ws.branch}":
            raise CliError(f"worktree branch must be '{ws.branch}'.")
        require_checkout(ws.repo, ws.tree)
        require_idle(ws.tree)
        if clean and dirty(ws.tree):
            raise CliError(f"worktree has uncommitted changes: {ws.tree}")
    elif require_tree or registered is not None or ws.layout.task_root is not None:
        raise CliError(f"Worktree is missing; inspect its Git registration: {ws.tree}")
    return local_branch(ws.repo, ws.branch)


def ignore_workspace(root: Path) -> None:
    # This is local tooling state, not a change to the project's tracked files.
    probe = ".workspace/.ignore-probe"
    if git(root, "ls-files", "--", ".workspace").stdout:
        raise CliError(
            ".workspace contains tracked files; resolve that before creating workspaces."
        )
    if git(root, "check-ignore", "-q", "--", probe, check=False).returncode == 0:
        return
    exclude = common_dir(root) / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    with exclude.open("a", encoding="utf-8") as handle:
        handle.write("\n/.workspace/\n")
    if git(root, "check-ignore", "-q", "--", probe, check=False).returncode:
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
    (ws.root / "NOTES.md").write_text(
        f"# NOTES: {ws.name}\n\n" + "\n".join(header) + "\n" + body, encoding="utf-8"
    )


def local_branch_name(root: Path, ref: str) -> str | None:
    name = ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else ref
    probe = git(
        root, "show-ref", "--verify", "--quiet", f"refs/heads/{name}", check=False
    )
    return name if probe.returncode == 0 else None


def base_relation(root: Path, head: str, upstream_head: str) -> tuple[int, int]:
    # Compare the captured commits, not a short ref name or the recorded starting point.
    ahead, behind = git(
        root, "rev-list", "--left-right", "--count", f"{head}...{upstream_head}"
    ).stdout.split()
    return int(ahead), int(behind)


def relation_text(item: dict) -> str:
    upstream = item["upstream"]
    if not upstream:
        return "Upstream: unresolved" if item["upstream_configured"] else "Upstream: none configured"
    ahead, behind = item["ahead"], item["behind"]
    if ahead is None:
        return f"Upstream: {upstream}; comparison unavailable"
    text = f"Upstream: {upstream}; ahead {ahead}, behind {behind}"
    if item["head"] == item["base"]:
        return text + "; no commits yet"
    if ahead == 0 and item["base"]:
        return text + "; merged"
    return text


@dataclass(frozen=True)
class CreatePlan:
    ws: Workspace
    base: str
    upstream: str | None
    shared: str | None


def prepare_create(location: Location, args) -> CreatePlan:
    root = location.repo
    ws = workspace(location, args.workspace_name)
    for name in ("goal", "acceptance"):
        values = [args.goal] if name == "goal" else args.acceptance
        if any(not value.strip() for value in values):
            raise CliError(f"--{name} must not be blank.")
    if ws.root.exists():
        raise CliError(f"Workspace already exists: {ws.root}; use status to continue.")
    ref = f"refs/heads/{ws.branch}"
    if git(root, "check-ref-format", ref, check=False).returncode:
        raise CliError(f"Invalid workspace branch: {ws.branch}")
    if git(root, "show-ref", "--verify", "--quiet", ref, check=False).returncode == 0:
        raise CliError(f"Branch already exists: {ws.branch}")
    base = ref_commit(root, args.base_ref)
    upstream = local_branch_name(root, args.base_ref)
    shared = None
    prefix = location.branch_prefix
    if upstream and upstream.startswith(prefix):
        candidate = upstream[len(prefix) :]
        # Never point an implementer at notes from another feature or checkout.
        if "/" not in candidate and branch_worktree(root, upstream) == location.directory / candidate / "worktree":
            notes = Workspace(location, candidate).root / "NOTES.md"
            if notes.is_file() and not notes.is_symlink():
                shared = candidate
    return CreatePlan(ws, base, upstream, shared)


def create_workspace(plan: CreatePlan, args) -> None:
    ws = plan.ws
    if ws.layout.task_root is None:
        ignore_workspace(ws.repo)
    ws.root.mkdir(parents=True)
    try:
        git(ws.repo, "worktree", "add", "-b", ws.branch, str(ws.tree), plan.base)
        if plan.upstream:
            git(ws.repo, "branch", f"--set-upstream-to={plan.upstream}", ws.branch)
        git(ws.repo, "config", f"branch.{ws.branch}.workspaceBase", plan.base)
        write_records(ws, args, plan.base, plan.shared)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CliError(
            f"Creation incomplete; inspect the preserved workspace: {ws.root}\n{exc}"
        ) from exc


def created_fields(plan: CreatePlan) -> dict:
    ws = plan.ws
    return dict(name=ws.name, branch=ws.branch, base=plan.base,
                notes=str(ws.root / "NOTES.md"), worktree=str(ws.tree))


def created_text(entry: dict) -> str:
    return (
        "Workspace created: {name}\nBranch: {branch}\nBase commit: {base}\n"
        "Workspace workdir\n  {worktree}\nRecords: {notes}".format(**entry)
    )


def cmd_create(location: Location, args) -> int:
    plan = prepare_create(location, args)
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


def create_error(exc: Exception) -> str:
    if isinstance(exc, subprocess.CalledProcessError):
        return (exc.stderr or "").strip() or str(exc)
    return str(exc)


def cmd_batch(location: Location, args) -> int:
    items = []
    names = set()
    for index, item in enumerate(args.items, 1):
        try:
            spec = batch_item(item)
            if spec.workspace_name in names:
                raise CliError(f"Duplicate workspace name: {spec.workspace_name}")
            names.add(spec.workspace_name)
            items.append(spec)
        except CliError as exc:
            raise CliError(f"Batch item {index}: {exc}") from exc

    # Git rejects a branch if a parent or child ref already occupies its namespace.
    try:
        branches = git(location.repo, "for-each-ref", "--format=%(refname)", "refs/heads").stdout.splitlines()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CliError(create_error(exc)) from exc
    plans = []
    for index, spec in enumerate(items, 1):
        try:
            plan = prepare_create(location, spec)
            ref = f"refs/heads/{plan.ws.branch}"
            for branch in branches:
                if ref.startswith(branch + "/") or branch.startswith(ref + "/"):
                    raise CliError(f"Branch {plan.ws.branch} conflicts with {branch}.")
            plans.append((plan, spec))
        except (CliError, OSError, subprocess.CalledProcessError) as exc:
            raise CliError(f"Batch item {index} ({spec.workspace_name}): {create_error(exc)}") from exc

    # Every base is pinned before the first mutation, including before any Git hook runs.
    created = []
    failed = None
    not_attempted = []
    for index, (plan, spec) in enumerate(plans):
        try:
            create_workspace(plan, spec)
        except (CliError, OSError, subprocess.CalledProcessError) as exc:
            failed = dict(name=plan.ws.name, error=create_error(exc))
            not_attempted = [remaining.ws.name for remaining, _ in plans[index + 1:]]
            break
        created.append(created_fields(plan))

    lines = [created_text(entry) for entry in created]
    if failed:
        lines.append("Failed: {name}\n{error}".format(**failed))
        lines.append("Not attempted: " + (", ".join(not_attempted) or "(none)"))
    return emit(args, "\n\n".join(lines), code=1 if failed else 0,
                created=created, failed=failed, not_attempted=not_attempted)


READ_ERRORS = (CliError, OSError, subprocess.CalledProcessError)


def read_error(exc: Exception) -> str:
    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
        return exc.stderr.strip()
    return str(exc)


def checkout_paths(tree: Path) -> list[str]:
    queries = [("--show-toplevel",), ("--git-common-dir",)]
    queries += [("--git-path", marker) for marker in OPERATION_MARKERS]
    result = git(tree, "rev-parse", *(arg for query in queries for arg in query))
    paths = result.stdout[:-1].split("\n")
    if len(paths) != len(queries):
        # rev-parse has no NUL framing for paths; fall back for literal newlines.
        paths = [git(tree, "rev-parse", *query).stdout[:-1] for query in queries]
    return paths


class WorkspaceReads:
    """A per-command observation, never used as authorization for writes."""

    def __init__(self, location: Location):
        self.location = location
        self.by_path = {}
        self.by_branch = {}
        for entry in worktrees(location.repo):
            path = Path(entry["worktree"])
            self.by_path[path] = entry
            if "branch" in entry:
                self.by_branch.setdefault(entry["branch"], []).append(path)

    def names(self) -> set[str]:
        directory = self.location.directory
        result = set()
        if directory.exists():
            result.update(
                path.name for path in directory.iterdir()
                if not path.name.startswith(".") and (path.is_symlink() or path.is_dir())
            )
        # Include registered checkouts whose records have disappeared. Do not include
        # every matching ref: release can intentionally retain a branch without records.
        for path in self.by_path:
            if path.name == "worktree" and path.parent.parent == directory:
                result.add(path.parent.name)
        return result

    def load_metadata(self, names) -> None:
        root = self.location.repo
        self.common = common_dir(root)
        self.refs = {}
        refs = git(root, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(upstream)")
        for line in refs.stdout.split("\n"):
            if line:
                ref, oid, upstream = line.split("\0")
                self.refs[ref] = (oid, upstream)
        keys = {f"refs/heads/{self.location.branch_prefix}{name}" for name in names}
        oids = sorted({self.refs[key][0] for key in keys & self.refs.keys()})
        self.commits = set()
        if oids:
            result = git(
                root, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                input="\n".join(oids) + "\n",
            )
            self.commits = {oid for oid, _, kind in (line.partition(" ") for line in result.stdout.splitlines())
                            if kind == "commit"}
        config = git(
            root, "config", "--null", "--get-regexp", r"^branch\..*\.(workspacebase|merge)$",
            check=False,
        )
        if config.returncode != 1 or config.stderr:
            config.check_returncode()
        self.config = dict(entry.partition("\n")[::2] for entry in config.stdout.split("\0") if entry)

    def describe(self, name: str) -> dict:
        loc = self.location
        branch = loc.branch_prefix + name
        ref = f"refs/heads/{branch}"
        oid, upstream_ref = self.refs.get(ref, (None, ""))
        head = oid if oid in self.commits else None
        base = self.config.get(f"branch.{branch}.workspacebase")
        upstream = re.sub(r"^refs/(?:heads|remotes)/", "", upstream_ref) or None
        problems = []
        if not head:
            problems.append(f"Workspace branch is missing or does not reference a commit: {branch}")
        if base is not None and not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", base):
            problems.append("Recorded initial base is not a full commit ID")
            base = None
        base = base.lower() if base else None
        item = dict(
            repo=loc.alias, name=name, branch=branch, head=head, base=base, upstream=upstream,
            upstream_ref=upstream_ref or None,
            upstream_configured=bool(upstream_ref or f"branch.{branch}.merge" in self.config),
            ahead=None, behind=None, dirty=None, worktree=None, notes=None,
            worktree_state="unknown", problems=problems,
        )
        if upstream_ref and upstream_ref not in self.refs:
            problems.append(f"Upstream ref is missing: {upstream_ref}")
        elif upstream_ref and head:
            try:
                item["ahead"], item["behind"] = base_relation(loc.repo, head, self.refs[upstream_ref][0])
            except READ_ERRORS as exc:
                problems.append(read_error(exc))
        elif item["upstream_configured"] and not upstream_ref:
            problems.append("Configured upstream could not be resolved")
        try:
            ws = Workspace(loc, name)
            if not ws.root.is_dir():
                raise CliError(f"Workspace root is missing: {ws.root}")
        except READ_ERRORS as exc:
            problems.append(read_error(exc))
            return item
        notes = ws.root / "NOTES.md"
        try:
            plain_file(notes)
            item["notes"] = str(notes)
        except FileNotFoundError:
            problems.append(f"Workspace notes are missing: {notes}")
        except READ_ERRORS as exc:
            problems.append(read_error(exc))
        try:
            self.checkout(ws, ref, item)
        except READ_ERRORS as exc:
            problems.append(read_error(exc))
        return item

    def checkout(self, ws: Workspace, ref: str, item: dict) -> None:
        registered = self.by_branch.get(ref, [])
        if len(registered) > 1:
            raise CliError(f"Branch is checked out in multiple worktrees: {ws.branch}")
        if registered and registered[0].resolve() != ws.tree:
            raise CliError(f"{ws.branch} is checked out at {registered[0]}")
        entry = self.by_path.get(ws.tree)
        if not ws.tree.exists():
            if entry or registered or ws.layout.task_root is not None:
                item["worktree_state"] = "missing"
                raise CliError(f"Worktree is missing; inspect its Git registration: {ws.tree}")
            item["worktree_state"] = "removed"
            return
        if not entry:
            raise CliError(f"Not a registered Git worktree: {ws.tree}")
        top, common, *paths = checkout_paths(ws.tree)
        if Path(top).resolve() != ws.tree or (ws.tree / common).resolve() != self.common:
            raise CliError(f"Worktree belongs to a different repository: {ws.tree}")
        for marker, path in zip(OPERATION_MARKERS, paths):
            if (ws.tree / path).exists():
                item["problems"].append(f"Git operation in progress ({marker}): {ws.tree}")
        if entry.get("branch") != ref:
            raise CliError(f"worktree branch must be '{ws.branch}'.")
        if item["head"] is not None and entry.get("HEAD") != item["head"]:
            raise CliError(f"Worktree HEAD changed during inspection: {ws.tree}")
        item.update(worktree=str(ws.tree), worktree_state="present")
        item["dirty"] = dirty(ws.tree, read_only=True)


def checkout_text(item: dict) -> str:
    if item["dirty"] is not None:
        return "dirty" if item["dirty"] else "clean"
    return "unknown" if item["worktree_state"] == "present" else item["worktree_state"]


def show_status(item: dict) -> str:
    lines = [
        f"Workspace: {item['name']}",
        f"Repository: {item['repo'] or '(current repository)'}",
        f"Branch: {item['branch']}",
        f"HEAD: {item['head'] or 'unknown'}",
        f"Initial base: {item['base'] or 'none recorded'}",
        relation_text(item),
    ]
    if item["worktree"] is not None:
        lines += ["Workspace workdir", f"  {item['worktree']}", f"Git status: {checkout_text(item)}"]
    elif item["worktree_state"] == "removed":
        lines.append("Worktree: removed; records can still be released.")
    else:
        lines.append(f"Worktree: {item['worktree_state']}")
    lines.append(f"Notes: {item['notes'] or 'unavailable'}")
    lines.extend(f"Needs inspection: {problem}" for problem in item["problems"])
    return "\n".join(lines)


def cmd_status(location: Location, args) -> int:
    name = args.workspace_name
    if name is None:
        try:
            name = Path.cwd().relative_to(location.directory).parts[0]
        except (ValueError, IndexError) as exc:
            raise CliError("--workspace-name is required outside a workspace.") from exc
    validate_name(name)
    root = location.directory / name
    try:
        location.check_layout()
        reads = WorkspaceReads(location)
        if not os.path.lexists(root) and root / "worktree" not in reads.by_path:
            raise CliError(f"Workspace root is missing: {root}")
        reads.load_metadata([name])
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CliError(read_error(exc)) from exc
    item = reads.describe(name)
    return emit(args, show_status(item), code=int(bool(item["problems"])), workspace=item)


def list_repository(location: Location) -> tuple[list[str], list[dict], list[dict]]:
    location.check_layout()
    reads = WorkspaceReads(location)
    names = sorted(reads.names())
    lines = [f"Repository: {location.alias}"] if location.alias else []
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
                f"{(item['head'] or 'unknown')[:12]} {checkout_text(item)} | {relation_text(item)}"
            )
            if item["problems"]:
                root = str(location.directory / name)
                summary = "; ".join(
                    " ".join(problem.replace(root, label).splitlines()) for problem in item["problems"]
                )
                line += f" | Needs inspection: {summary}"
                errors.append(dict(repo=location.alias, name=name, message="; ".join(item["problems"])))
            lines.append(line)
            workspaces.append(item)
            pending.extend((child, depth + 1) for child in reversed(children.get(ref, [])))
    lines.append("See status for details.")
    return lines, workspaces, errors


def cmd_list(location: Location, args) -> int:
    try:
        lines, workspaces, errors = list_repository(location)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CliError(read_error(exc)) from exc
    return emit(args, "\n".join(lines), code=int(bool(errors)), workspaces=workspaces, errors=errors)


def list_all(cwd: Path, task_id: str, repos: dict, args) -> int:
    lines, workspaces, errors = [], [], []
    for alias in sorted(repos):
        try:
            location = task_location(cwd, task_id, repos, alias)
            repo_lines, repo_items, repo_errors = list_repository(location)
        except READ_ERRORS as exc:
            detail = read_error(exc)
            lines.extend([f"Repository: {alias}", f"Needs inspection: {detail}"])
            errors.append(dict(repo=alias, name=None, message=detail))
        else:
            lines.extend(repo_lines)
            workspaces.extend(repo_items)
            errors.extend(repo_errors)
    return emit(args, "\n".join(lines), code=int(bool(errors)), workspaces=workspaces, errors=errors)


def replay_command(ws: Workspace, args, *options: str) -> list[str]:
    command = [str(Path(__file__).with_name("git-workspace-cli").resolve()), args.command,
               "--workspace-name", ws.name]
    if ws.layout.alias:
        command.extend(["--repo", ws.layout.alias])
    if args.json:
        command.append("--json")
    return [*command, *options]


def cmd_integrate(location: Location, args) -> int:
    root = location.repo
    ws = workspace(location, args.workspace_name)
    if args.target == ws.branch:
        raise CliError("Target must differ from the workspace branch.")
    head = inspect(ws, clean=True, require_tree=True)
    target = local_branch(root, args.target)
    if not args.plan:
        if head != require_commit_id(root, args.expected_head):
            raise CliError("Candidate HEAD changed; review and verify the new commit.")
        if target != require_commit_id(root, args.expected_target):
            raise CliError(
                "Target advanced or changed; merge its current tip into the candidate and verify again."
            )
    require_ancestor(root, target, head)
    checked_out = branch_worktree(root, args.target)
    if checked_out is not None:
        plain_directory(checked_out)
        if not checked_out.is_dir():
            raise CliError(f"Target worktree is missing: {checked_out}")
        require_checkout(root, checked_out)
        if (
            git(checked_out, "symbolic-ref", "HEAD").stdout.strip()
            != f"refs/heads/{args.target}"
        ):
            raise CliError("Target checkout changed; inspect before retrying.")
        require_idle(checked_out)
        if dirty(checked_out):
            raise CliError(f"Target worktree has uncommitted changes: {checked_out}")
    if args.plan:
        command = replay_command(ws, args, "--target", args.target,
                                 "--expected-target", target, "--expected-head", head)
        cwd = str(location.task_root or root)
        return emit(
            args, f"Preflight only. After review, tests and authorization, run from {cwd}:\n"
            f"{shlex.join(command)}", plan=True, repo=location.alias, name=ws.name,
            branch=ws.branch, target=args.target, expected_target=target, expected_head=head,
            cwd=cwd, argv=command,
        )
    if checked_out is None:
        git(root, "update-ref", f"refs/heads/{args.target}", head, target)
    else:
        # Updating only the ref would leave the checked-out index and files stale.
        git(
            checked_out,
            "merge",
            "--ff-only",
            "--no-edit",
            "--no-autostash",
            "--no-overwrite-ignore",
            head,
        )
        if dirty(checked_out):
            raise CliError(
                "Target has changes after fast-forward; inspect before cleanup."
            )
    if local_branch(root, args.target) != head:
        raise CliError("Target changed during integration; inspect before proceeding.")
    return emit(args, f"Integrated {head} into {args.target}. No push or release performed.",
                plan=False, repo=location.alias, name=ws.name, target=args.target,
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
    value = review_git(ws.repo, "config", "--local", "--null", "--get-all", key,
                       allowed=(0, 1)).stdout
    if not re.fullmatch(rb"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\x00", value):
        raise CliError(f"Expected one recorded full creation commit in {key}.")
    base = value[:-1].decode("ascii").lower()
    resolved = review_git(ws.repo, "rev-parse", "--verify", "--end-of-options",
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


def cmd_review(location: Location, args) -> int:
    ws = workspace(location, args.workspace_name)
    try:
        head = inspect(ws, require_tree=True)
        base = review_base(ws)
        upstream = review_git(ws.repo, "for-each-ref", "--format=%(upstream:short)",
                              f"refs/heads/{ws.branch}").stdout
        upstream = os.fsdecode(upstream.rstrip(b"\n"))
        if review_git(ws.tree, "ls-files", "--unmerged", "-z").stdout:
            raise CliError(f"Worktree has unmerged index entries: {ws.tree}")
        layers, checks = {}, {}
        for layer, selection in (("committed", (base, head)), ("staged", ("--cached", head)),
                                 ("unstaged", ())):
            layers[layer], checks[layer] = review_layer(ws.tree, *selection)
        commits = review_git(ws.repo, "rev-list", f"{base}..{head}").stdout.decode("ascii").splitlines()
        layers["committed"]["commits"] = commits
        paths = review_git(ws.tree, "ls-files", "--others", "--exclude-standard", "-z").stdout
        untracked = [os.fsdecode(path) for path in paths.split(b"\0")[:-1]]
        if inspect(ws, require_tree=True) != head or review_base(ws) != base:
            raise CliError("Workspace HEAD or recorded baseline changed during review; retry when idle.")
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        raise CliError(detail or str(exc)) from exc

    notes = ws.root / "NOTES.md"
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
        lines.append(f"  Full diff: {data['diff_command']}")
    lines.append(f"Untracked: {len(untracked)} path(s); inspect separately (contents not read).")
    lines.extend(f"  {path!r}" for path in untracked)
    code = int(any(not check["ok"] for check in checks.values()))
    return emit(args, "\n".join(lines), code=code, repo=str(ws.repo), repo_alias=location.alias,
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
    if not ws.tree.exists():
        return []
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


def release_snapshot(ws: Workspace, merged_into: str | None) -> dict:
    head = inspect(ws, clean=True)
    target = None
    if merged_into is not None:
        if merged_into == ws.branch:
            raise CliError("Recovery target must differ from the workspace branch.")
        target = local_branch(ws.repo, merged_into)
        require_ancestor(ws.repo, head, target)
    snapshot = {
        "repository": str(ws.repo),
        "workspace_name": ws.name,
        "branch": ws.branch,
        "commit_hash": head,
        "merged_into": merged_into,
        "target_commit": target,
        "records": record_manifest(ws.root, exclude_worktree=True),
        "discarded_ignored_paths": ignored_paths(ws),
    }
    if ws.layout.task_root is not None:
        snapshot.update(
            task_root=str(ws.layout.task_root),
            task_id=ws.layout.task_id,
            repo_alias=ws.layout.alias,
            git_common_dir=str(common_dir(ws.repo)),
            workspace_path=str(ws.root),
            worktree_path=str(ws.tree),
            archive_parent=str(ws.archives),
        )
    return snapshot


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
        for path in ws.root.iterdir():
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
    if branch_worktree(ws.repo, ws.branch) is not None:
        raise CliError("Workspace branch was checked out again; it was not deleted.")
    # One ref transaction guards both reachability and deletion against tip changes.
    git(
        ws.repo,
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
    git(ws.repo, "config", "--remove-section", f"branch.{ws.branch}", check=False)


def cmd_release(location: Location, args) -> int:
    ws = workspace(location, args.workspace_name)
    snapshot = release_snapshot(ws, args.merged_into)
    token = confirmation(snapshot)
    if args.confirm is None:
        files = [
            item for item in snapshot["records"].values() if item["type"] == "file"
        ]
        entries = sorted({path.split("/")[0] for path in snapshot["records"]})
        size = sum(item["size"] for item in files)
        discarded = snapshot["discarded_ignored_paths"]
        cwd = str(location.task_root or ws.repo)
        command = replay_command(ws, args)
        if args.merged_into:
            command.extend(["--merged-into", args.merged_into])
        command.extend(["--confirm", token])
        lines = [
            f"Release plan: {ws.name}\nCommit: {snapshot['commit_hash']}",
            f"Archive all records outside worktree/: {len(files)} files, {size} bytes",
            f"Entries: {json.dumps(entries)}",
            f"Archive parent: {ws.archives}",
            f"Remove workspace: {ws.root}",
            f"Ignored worktree paths to discard (not archived): {json.dumps(discarded)}",
            (f"Delete branch after verifying it is contained in {args.merged_into}."
             if args.merged_into else f"Preserve branch: {ws.branch}"),
            f"No workspace or branch changed. Stop writers before confirming from {cwd}:",
            shlex.join(command),
        ]
        return emit(
            args, "\n".join(lines), plan=True, repo=location.alias, name=ws.name,
            branch=ws.branch, head=snapshot["commit_hash"], merged_into=args.merged_into,
            target_commit=snapshot["target_commit"], archive_parent=str(ws.archives),
            remove=str(ws.root), discarded_ignored_paths=discarded, entries=entries,
            files=len(files), bytes=size, cwd=cwd, argv=command,
        )
    if args.confirm != token:
        raise CliError(
            "Release plan changed or confirmation is invalid; request a fresh plan."
        )
    archive = publish_archive(ws, snapshot)
    try:
        if ws.tree.exists():
            git(ws.repo, "worktree", "remove", str(ws.tree))
        if record_manifest(ws.root) != snapshot["records"]:
            raise CliError(
                "Workspace records changed after archiving; remaining files were preserved."
            )
        if args.merged_into:
            delete_merged_branch(ws, snapshot)
        shutil.rmtree(ws.root)
    except (OSError, CliError, subprocess.CalledProcessError) as exc:
        raise CliError(
            f"Release incomplete; verified archive is at {archive}. "
            f"Inspect remaining workspace and branch before retrying.\n{exc}"
        ) from exc
    outcome = (f"deleted; code retained in {args.merged_into}" if args.merged_into
               else f"preserved: {ws.branch}")
    return emit(args, f"Release complete.\nArchive: {archive}\nBranch: {outcome}",
                plan=False, repo=location.alias, name=ws.name, archive=str(archive),
                branch=ws.branch, deleted=args.merged_into is not None, merged_into=args.merged_into)


TASK_CONFIG = ".git-workspace.json"


def task_slug(value: str, label: str) -> None:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value)
        or ".." in value
        or value.lower().endswith((".", ".lock"))
    ):
        raise CliError(f"Invalid {label}: expected a flat alphanumeric slug using . _ -.")


def external_environment() -> None:
    # Do not let inherited repository overrides change the identity selected by a path.
    for key in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
        "GIT_NAMESPACE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
    ):
        if key in os.environ:
            raise CliError(f"Unset {key} before using a task-root workspace.")


def require_task_root(root: Path) -> None:
    external_environment()
    if any(os.path.lexists(path / ".git") for path in (root, *root.parents)) or not git(
        root, "rev-parse", "--absolute-git-dir", check=False
    ).returncode:
        raise CliError(f"Task root must be outside Git repositories: {root}")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CliError(f"Duplicate key in JSON: {key}")
        result[key] = value
    return result


def validate_repos(repos: dict) -> None:
    aliases = set()
    paths = set()
    for alias, raw in repos.items():
        task_slug(alias, "repository alias")
        if not isinstance(raw, str) or "\0" in raw:
            raise CliError(f"Invalid repository path for {alias}.")
        path = Path(raw)
        if not path.is_absolute() or str(path) != raw or ".." in path.parts:
            raise CliError(f"Expected an absolute, canonical repository path for {alias}: {raw}")
        if alias.lower() in aliases or path in paths:
            raise CliError(f"Conflicting repository alias or duplicate repository: {alias}={path}")
        aliases.add(alias.lower())
        paths.add(path)


def read_task(root: Path) -> tuple[str, dict]:
    path = root / TASK_CONFIG
    plain_file(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as exc:
        raise CliError(f"Invalid task configuration: {path}") from exc
    if not isinstance(data, dict) or data.keys() != {"id", "repos"} or not isinstance(
        data["repos"], dict
    ) or not data["repos"]:
        raise CliError(f"Expected task id and a non-empty repository mapping in {path}.")
    task_slug(data["id"], "task id")
    validate_repos(data["repos"])
    return data["id"], data["repos"]


def checked_directory(path: Path) -> Path:
    # Check before normalizing: a path such as link/../repo must not silently change meaning.
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current.parent if part == ".." else current / part
        plain_directory(current)
        if not current.is_dir():
            raise CliError(f"Directory does not exist: {current}")
    return current


def checked_repository(root: Path, path: Path) -> Path:
    path = checked_directory(path)
    for reserved in (root / "work", root / "archives"):
        if path == reserved or reserved in path.parents:
            raise CliError(f"Repository is inside reserved task layout: {path}")
    dotgit = path / ".git"
    if dotgit.is_symlink() or not (
        dotgit.is_file() or dotgit.is_dir()
    ):
        raise CliError(f"Expected a canonical main repository root: {path}")
    top = git(path, "rev-parse", "--show-toplevel", check=False)
    if (
        top.returncode
        or Path(top.stdout[:-1]) != path
        or Path(worktrees(path)[0]["worktree"]) != path
    ):
        raise CliError(f"Expected a main Git repository root (not a linked worktree): {path}")
    return path


def cmd_init(root: Path, args) -> int:
    require_task_root(root)
    task_slug(args.id, "task id")
    config = root / TASK_CONFIG
    with writer_lock(root / (TASK_CONFIG + ".lock"), secure=True):
        repos = {}
        if os.path.lexists(config):
            task_id, repos = read_task(root)
            if args.id != task_id:
                raise CliError(f"Task root is already initialized with id {task_id}.")
        updated = dict(repos)
        for spec in args.repo:
            alias, separator, raw = spec.partition("=")
            if not separator or not raw:
                raise CliError("Expected --repo ALIAS=PATH.")
            task_slug(alias, "repository alias")
            path = checked_repository(root, root / raw)
            Location(path, root, args.id, alias).check_layout()
            if alias in updated and updated[alias] != str(path):
                raise CliError(f"Repository alias {alias} already points to {updated[alias]}.")
            updated[alias] = str(path)
        validate_repos(updated)
        if updated != repos:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=root, prefix=TASK_CONFIG + ".", delete=False
            ) as handle:
                staged = Path(handle.name)
                try:
                    json.dump({"id": args.id, "repos": updated}, handle, indent=2, sort_keys=True)
                    handle.write("\n")
                    handle.close()
                    staged.replace(config)
                finally:
                    if staged.exists():
                        staged.unlink()
    return emit(args, f"Task root: {root}\nTask id: {args.id}\nRepositories: {', '.join(sorted(updated))}",
                task_root=str(root), id=args.id, repos=updated)


def task_location(root: Path, task_id: str, repos: dict, alias: str) -> Location:
    if alias not in repos:
        raise CliError(f"Unknown repository alias: {alias}")
    repo = checked_repository(root, Path(repos[alias]))
    return Location(repo, root, task_id, alias)


def linked_task(tree: Path) -> Location | None:
    # Discover only the exact external layout from Git's actual checkout root;
    # never read a config from inside the checkout or search arbitrary ancestors.
    if len(tree.parents) < 4 or tree.name != "worktree" or tree.parents[2].name != "work":
        return None
    root = tree.parents[3]
    entries = worktrees(tree)
    primary = Path(entries[0]["worktree"])
    if primary == tree:
        return None
    alias, name = tree.parents[1].name, tree.parent.name
    if not os.path.lexists(root / TASK_CONFIG):
        # A lost mapping must not redirect writes to the primary .workspace/.
        for item in entries:
            branch = item.get("branch", "")
            if (Path(item["worktree"]) == tree and branch.startswith("refs/heads/worktree/")
                    and branch.endswith(f"/{alias}/{name}")):
                raise CliError(f"Missing feature directory mapping: {root / TASK_CONFIG}")
        return None
    require_task_root(root)
    task_id, repos = read_task(root)
    location = task_location(root, task_id, repos, alias)
    ws = Workspace(location, name)
    if location.repo != primary or branch_worktree(location.repo, ws.branch) != tree:
        raise CliError(f"Not a registered task worktree on branch {ws.branch}: {tree}")
    require_checkout(location.repo, tree)
    return location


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


def dispatch(location: Location, args) -> int:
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
        with repository_lock(location.repo):
            return args.func(location, args)
    return args.func(location, args)


def run_command(args) -> int:
    cwd = Path.cwd()
    if args.command == "init":
        return cmd_init(cwd, args)
    if len(args.repo) > 1:
        raise CliError("Only init accepts multiple --repo arguments.")
    selected = args.repo[0] if args.repo else None
    if os.path.lexists(cwd / TASK_CONFIG):
        external_environment()
    top = git(cwd, "rev-parse", "--show-toplevel", check=False)
    if top.returncode == 0:
        tree = Path(top.stdout[:-1])
        location = linked_task(tree) or Location(Path(worktrees(tree)[0]["worktree"]).resolve())
        if selected is not None and selected != location.alias:
            raise CliError(f"Current checkout does not belong to repository alias {selected}.")
        return dispatch(location, args)
    if not os.path.lexists(cwd / TASK_CONFIG):
        top.check_returncode()
    require_task_root(cwd)
    task_id, repos = read_task(cwd)
    if selected is not None:
        return dispatch(task_location(cwd, task_id, repos, selected), args)
    if args.command == "list":
        return list_all(cwd, task_id, repos, args)
    raise CliError("--repo is required from a task root.")


def build_parser():
    parser = Parser(
        prog="git-workspace-cli",
        description="Create, inspect, review, fast-forward and safely release Git workspaces.",
        epilog="Append --json to a command for one JSON result. No tests or pushes. "
        "Exit status: 0 on success; 1 on incomplete results or review findings; "
        "2 on error. Inspect reported state before retrying.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Initialize a non-Git task root or add repositories.")
    init.add_argument("--id", required=True, help="Stable task id used in workspace branches.")
    init.add_argument(
        "--repo", action="append", required=True, metavar="ALIAS=PATH",
        help="Repeatable: register a main Git repository root.",
    )
    listing = commands.add_parser("list", help="Compact workspace tree; exit 1 if incomplete.")
    listing.set_defaults(func=cmd_list)
    create = commands.add_parser(
        "create", help="Create one workspace or a batch of independent workspaces.",
        epilog='Specify --workspace-name, --base-ref, --goal and --acceptance or use '
        '--batch with a JSON array: [{"name":"ui","base_ref":"dev","goal":"Filter",'
        '"acceptance":["UI test passes"]}]. Optional arrays: boundary, context. '
        'Preflight all items before creating any. Runtime failures preserve partial work.',
    )
    create.add_argument("--batch", metavar="FILE", help="JSON array for one repository; - reads stdin.")
    create.add_argument("--workspace-name", help="Unique workspace slug using letters, digits, . _ -.")
    create.add_argument("--base-ref", help="Starting revision; a local branch becomes the upstream.")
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
        "status", help="Inspect Git state; does not judge task completion."
    )
    status.set_defaults(func=cmd_status)
    review = commands.add_parser(
        "review", help="Collect changes and diff checks, not an acceptance decision.",
        description="Compare the recorded base to HEAD, the index and the working tree. "
        "List untracked paths separately. Does not run tests or read untracked contents.",
    )
    review.set_defaults(func=cmd_review)
    integrate = commands.add_parser(
        "integrate",
        help="Fast-forward a local target to an already verified candidate.",
        epilog="Example: integrate --workspace-name feature --target dev "
        "--expected-target <full-base-sha> --expected-head <full-verified-sha>",
    )
    integrate.add_argument("--plan", action="store_true", help="Check without updating; print a command pinned to both current tips.")
    integrate.add_argument(
        "--target", required=True, help="Existing local branch; never a remote ref."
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
        epilog="Example: release --workspace-name feature --merged-into dev; "
        "inspect the plan, then run its --confirm command.",
    )
    release.add_argument(
        "--merged-into",
        help="Delete the workspace branch only if this local branch contains its tip.",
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
        command.add_argument(
            "--repo", action="append", default=[], metavar="ALIAS",
            help="Select one registered repository. At a task root only list can omit this.",
        )
    return parser


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = argparse.Namespace(command=argv[0] if argv else None, json="--json" in argv)
    try:
        args = build_parser().parse_args(argv)
        if shutil.which("git") is None:
            raise CliError("Git is required; install it and ensure git is on PATH.")
        return run_command(args)
    except (CliError, OSError, UnicodeError, subprocess.CalledProcessError) as exc:
        detail = str(exc)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            detail = exc.stderr.strip()
        return emit(args, f"Error: {detail}", code=2, error=detail)


if __name__ == "__main__":
    sys.exit(main())
