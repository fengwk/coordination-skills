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
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


class CliError(Exception):
    """An actionable failure; do not continue with destructive operations."""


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


def repo_root() -> Path:
    root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").stdout.strip())
    return Path(worktrees(root)[0]["worktree"]).resolve()


def common_dir(root: Path) -> Path:
    path = Path(git(root, "rev-parse", "--git-common-dir").stdout.strip())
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
    with path.open("a+b") as handle:
        if os.name == "nt" and path.stat().st_size == 0:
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


def validate_name(name: str) -> None:
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
        or ".." in name
        or name in {"archives", "worktree"}
    ):
        raise CliError("Workspace name must be a flat alphanumeric slug using . _ -.")


@dataclass(frozen=True)
class Workspace:
    repo: Path
    name: str

    def __post_init__(self):
        validate_name(self.name)
        for path in (self.repo / ".workspace", self.root, self.tree, self.archives):
            plain_directory(path)

    @property
    def root(self) -> Path:
        return self.repo / ".workspace" / self.name

    @property
    def tree(self) -> Path:
        return self.root / "worktree"

    @property
    def archives(self) -> Path:
        return self.repo / ".workspace" / ".archives"

    @property
    def branch(self) -> str:
        return f"worktree/{self.name}"


def workspace(root: Path, name: str | None) -> Workspace:
    if name is None:
        try:
            name = Path.cwd().resolve().relative_to(root / ".workspace").parts[0]
        except (ValueError, IndexError) as exc:
            raise CliError("--workspace-name is required outside a workspace.") from exc
    return Workspace(root, name)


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


def require_idle(tree: Path) -> None:
    for name in (
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "rebase-merge",
        "rebase-apply",
        "sequencer",
        "BISECT_START",
        "index.lock",
    ):
        path = Path(git(tree, "rev-parse", "--git-path", name).stdout.strip())
        if (tree / path).exists():
            raise CliError(f"Git operation in progress ({name}): {tree}")


def dirty(tree: Path) -> bool:
    return bool(
        git(
            tree,
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=none",
        ).stdout
    )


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
        actual = Path(
            git(ws.tree, "rev-parse", "--show-toplevel").stdout.strip()
        ).resolve()
        if actual != ws.tree or common_dir(ws.tree) != common_dir(ws.repo):
            raise CliError(f"Worktree belongs to a different repository: {ws.tree}")
        require_idle(ws.tree)
        if clean and dirty(ws.tree):
            raise CliError(f"worktree has uncommitted changes: {ws.tree}")
    elif require_tree or registered is not None:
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
        "- Executor: read this file first. Change and commit only inside worktree/. "
        "Update Progress before you stop; fill Delivery when done.",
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


def base_relation(ws: Workspace) -> str:
    """Describe the branch against the base it was created from; Git holds both."""
    upstream = git(
        ws.repo, "rev-parse", "--abbrev-ref", f"{ws.branch}@{{upstream}}", check=False
    ).stdout.strip()
    if not upstream:
        return "Base: none recorded"
    head = local_branch(ws.repo, ws.branch)
    base = git(
        ws.repo, "config", "--get", f"branch.{ws.branch}.workspaceBase", check=False
    ).stdout.strip()
    behind, ahead = git(
        ws.repo, "rev-list", "--left-right", "--count", f"{upstream}...{ws.branch}"
    ).stdout.split()
    if head == base:
        return f"Base: {upstream}; no commits yet"
    if ahead == "0" and base:
        return f"Base: {upstream}; merged, release when no longer needed"
    return f"Base: {upstream}; ahead {ahead}, behind {behind}"


def cmd_create(root: Path, args) -> None:
    ws = workspace(root, args.workspace_name)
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
    if upstream and upstream.startswith("worktree/"):
        candidate = upstream[len("worktree/") :]
        if (root / ".workspace" / candidate / "NOTES.md").is_file():
            shared = candidate
    ignore_workspace(root)
    ws.root.mkdir(parents=True)
    try:
        git(root, "worktree", "add", "-b", ws.branch, str(ws.tree), base)
        if upstream:
            git(root, "branch", f"--set-upstream-to={upstream}", ws.branch)
        git(root, "config", f"branch.{ws.branch}.workspaceBase", base)
        write_records(ws, args, base, shared)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise CliError(
            f"Creation incomplete; inspect the preserved workspace: {ws.root}\n{exc}"
        ) from exc
    print(f"Workspace created: {ws.name}\nBranch: {ws.branch}\nBase commit: {base}")
    print(f"Workspace workdir\n  {ws.tree}")
    print(f"Records: {ws.root / 'NOTES.md'}")


def show_status(ws: Workspace, indent: str = "") -> None:
    head = inspect(ws)
    lines = [
        f"Workspace: {ws.name}",
        f"Branch: {ws.branch}",
        f"HEAD: {head}",
        base_relation(ws),
    ]
    if ws.tree.exists():
        lines += ["Workspace workdir", f"  {ws.tree}"]
        lines.append(f"Git status: {'dirty' if dirty(ws.tree) else 'clean'}")
    else:
        lines.append("Worktree: removed; records can still be released.")
    lines.append(f"Records: {ws.root}")
    print("\n".join(indent + line for line in lines))


def cmd_status(root: Path, args) -> None:
    show_status(workspace(root, args.workspace_name))


def cmd_list(root: Path, args) -> None:
    directory = root / ".workspace"
    plain_directory(directory)
    items = sorted(directory.iterdir()) if directory.exists() else []
    items = [item for item in items if not item.name.startswith(".") and item.is_dir()]
    if not items:
        print("No active workspaces found.")
        print(
            "Create: git-workspace-cli create --workspace-name <name> --base-ref <ref> "
            '--goal "<goal>" --acceptance "<acceptance>"'
        )
    names = [item.name for item in items]
    parents = {}
    for name in names:
        upstream = git(
            root,
            "rev-parse",
            "--abbrev-ref",
            f"worktree/{name}@{{upstream}}",
            check=False,
        ).stdout.strip()
        parent = (
            upstream[len("worktree/") :] if upstream.startswith("worktree/") else None
        )
        parents[name] = parent if parent in names and parent != name else None

    def show(name: str, depth: int, seen: set) -> None:
        indent = "  " * depth
        try:
            show_status(workspace(root, name), indent)
        except (CliError, subprocess.CalledProcessError) as exc:
            print(f"{indent}Workspace: {name}\n{indent}Needs inspection: {exc}")
        print()
        seen.add(name)
        for child in names:
            if parents[child] == name and child not in seen:
                show(child, depth + 1, seen)

    seen: set = set()
    for name in names:
        if parents[name] is None:
            show(name, 0, seen)
    for name in names:
        if name not in seen:
            show(name, 0, seen)


def cmd_integrate(root: Path, args) -> None:
    ws = workspace(root, args.workspace_name)
    head = inspect(ws, clean=True, require_tree=True)
    expected_head = require_commit_id(root, args.expected_head)
    expected_target = require_commit_id(root, args.expected_target)
    if args.target == ws.branch:
        raise CliError("Target must differ from the workspace branch.")
    if head != expected_head:
        raise CliError("Candidate HEAD changed; review and verify the new commit.")
    target = local_branch(root, args.target)
    if target != expected_target:
        raise CliError(
            "Target advanced or changed; merge its current tip into the candidate and verify again."
        )
    require_ancestor(root, target, head)
    checked_out = branch_worktree(root, args.target)
    if checked_out is None:
        git(root, "update-ref", f"refs/heads/{args.target}", head, target)
    else:
        # Updating only the ref would leave the checked-out index and files stale.
        plain_directory(checked_out)
        if not checked_out.is_dir():
            raise CliError(f"Target worktree is missing: {checked_out}")
        if (
            git(checked_out, "symbolic-ref", "HEAD").stdout.strip()
            != f"refs/heads/{args.target}"
        ):
            raise CliError("Target checkout changed; inspect before retrying.")
        require_idle(checked_out)
        if dirty(checked_out):
            raise CliError(f"Target worktree has uncommitted changes: {checked_out}")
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
    print(f"Integrated {head} into {args.target}. No push or release performed.")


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
    return {
        "repository": str(ws.repo),
        "workspace_name": ws.name,
        "branch": ws.branch,
        "commit_hash": head,
        "merged_into": merged_into,
        "target_commit": target,
        "records": record_manifest(ws.root, exclude_worktree=True),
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


def cmd_release(root: Path, args) -> None:
    ws = workspace(root, args.workspace_name)
    snapshot = release_snapshot(ws, args.merged_into)
    token = confirmation(snapshot)
    if args.confirm is None:
        files = [
            item for item in snapshot["records"].values() if item["type"] == "file"
        ]
        entries = sorted({path.split("/")[0] for path in snapshot["records"]})
        print(f"Release plan: {ws.name}\nCommit: {snapshot['commit_hash']}")
        print(
            f"Archive all records outside worktree/: {len(files)} files, "
            f"{sum(item['size'] for item in files)} bytes"
        )
        print(f"Entries: {json.dumps(entries, ensure_ascii=True)}")
        print(f"Archive parent: {ws.archives}")
        print(f"Remove workspace: {ws.root}")
        print("Ignored worktree paths to discard (not archived):")
        print(
            json.dumps(snapshot["discarded_ignored_paths"], ensure_ascii=True, indent=2)
        )
        print(
            f"Delete branch after verifying it is contained in {args.merged_into}."
            if args.merged_into
            else f"Preserve branch: {ws.branch}"
        )
        command = [
            str(Path(__file__).with_name("git-workspace-cli").resolve()),
            "release",
            "--workspace-name",
            ws.name,
        ]
        if args.merged_into:
            command.extend(["--merged-into", args.merged_into])
        command.extend(["--confirm", token])
        print(
            "No workspace or branch changed. Stop all workspace writers before confirming."
        )
        print(shlex.join(command))
        return
    if args.confirm != token:
        raise CliError(
            "Release plan changed or confirmation is invalid; request a fresh plan."
        )
    archive = publish_archive(ws, snapshot)
    try:
        if ws.tree.exists():
            git(root, "worktree", "remove", str(ws.tree))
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
    print(f"Release complete.\nArchive: {archive}")
    print(
        f"Branch: {'deleted; code retained in ' + args.merged_into if args.merged_into else 'preserved: ' + ws.branch}"
    )


def build_parser():
    parser = argparse.ArgumentParser(
        prog="git-workspace-cli",
        description="Create, inspect, fast-forward and safely release Git workspaces.",
        epilog="No command runs project tests or pushes. Exit status: 0 on success; "
        "2 on any error, with the workspace left in place for inspection.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "list", help="List workspaces and structural problems."
    ).set_defaults(func=cmd_list)
    create = commands.add_parser(
        "create", help="Create a branch, worktree and task notes."
    )
    create.add_argument(
        "--workspace-name",
        required=True,
        help="Unique slug of letters, digits, . _ -; the branch is worktree/<name>.",
    )
    create.add_argument(
        "--base-ref",
        required=True,
        help="Starting point; a local branch also becomes the base that list compares.",
    )
    create.add_argument("--goal", required=True, help="What the task must achieve.")
    create.add_argument(
        "--boundary",
        action="append",
        default=[],
        help="Repeatable: write scope, forbidden changes, ports or test data.",
    )
    create.add_argument(
        "--acceptance",
        action="append",
        required=True,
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
    status.add_argument("--workspace-name", help="Defaults to the workspace that contains the current directory.")
    status.set_defaults(func=cmd_status)
    integrate = commands.add_parser(
        "integrate",
        help="Fast-forward a local target to an already verified candidate.",
        epilog="Example: integrate --workspace-name feature --target dev "
        "--expected-target <full-base-sha> --expected-head <full-verified-sha>",
    )
    integrate.add_argument("--workspace-name", help="Defaults to the workspace that contains the current directory.")
    integrate.add_argument(
        "--target", required=True, help="Existing local branch; never a remote ref."
    )
    integrate.add_argument(
        "--expected-target",
        required=True,
        help="Full target commit used for verification.",
    )
    integrate.add_argument(
        "--expected-head", required=True, help="Full verified workspace commit."
    )
    integrate.set_defaults(func=cmd_integrate)
    release = commands.add_parser(
        "release",
        help="Plan release, or execute an unchanged confirmed plan.",
        epilog="Example: release --workspace-name feature --merged-into dev; "
        "inspect the plan, then run its --confirm command.",
    )
    release.add_argument("--workspace-name", help="Defaults to the workspace that contains the current directory.")
    release.add_argument(
        "--merged-into",
        help="Delete the workspace branch only if this local branch contains its tip.",
    )
    release.add_argument(
        "--confirm",
        help="Exact token from a fresh release plan; does not bypass checks.",
    )
    release.set_defaults(func=cmd_release)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if shutil.which("git") is None:
            raise CliError("Git is required; install it and ensure git is on PATH.")
        root = repo_root()
        if args.command in {"create", "integrate", "release"}:
            with repository_lock(root):
                args.func(root, args)
        else:
            args.func(root, args)
        return 0
    except (CliError, OSError, subprocess.CalledProcessError) as exc:
        detail = (
            exc.stderr.strip()
            if isinstance(exc, subprocess.CalledProcessError)
            else str(exc)
        )
        print(f"Error: {detail}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
