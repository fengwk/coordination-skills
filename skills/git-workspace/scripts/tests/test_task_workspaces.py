"""Black-box regressions for the external task-directory CLI."""

import json
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "git-workspace-cli"
TASK_ID = "delivery"


class WorkspaceFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.task = self.root / "需求 目录"
        self.task.mkdir()
        home = self.root / "home"
        home.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            HOME=str(home),
            USERPROFILE=str(home),
            XDG_CONFIG_HOME=str(home / "config"),
            XDG_DATA_HOME=str(home / "data"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_TERMINAL_PROMPT="0",
            GIT_CEILING_DIRECTORIES=str(self.root),
            LC_ALL="C",
        )
        self.repos = {"api": self.root / "后端 仓库", "web": self.root / "前端 仓库"}
        for alias, repo in self.repos.items():
            repo.mkdir()
            self.git(repo, "init", "-b", "dev")
            self.git(repo, "config", "user.name", "Task Workspace Test")
            self.git(repo, "config", "user.email", "workspace@example.invalid")
            self.git(repo, "config", "core.hooksPath", str(home / "no-hooks"))
            (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
            self.git(repo, "add", ".gitignore")
            self.commit(repo, "README.md", f"{alias} base\n")
        self.bases = {alias: self.head(repo) for alias, repo in self.repos.items()}

    def run_command(self, cwd, *args):
        return subprocess.run(
            args, cwd=cwd, env=self.env, capture_output=True, encoding="utf-8", timeout=30
        )

    def ok(self, result):
        self.assertEqual(0, result.returncode, f"{result.args!r}\n{result.stdout}{result.stderr}")
        return result.stdout

    def refused(self, result):
        self.assertEqual(2, result.returncode, f"{result.args!r}\n{result.stdout}{result.stderr}")
        self.assertNotIn("Traceback", result.stderr)

    def git(self, cwd, *args):
        return self.ok(self.run_command(cwd, "git", *args)).strip()

    def cli(self, *args, cwd=None):
        return self.run_command(cwd or self.task, str(CLI), *args)

    def head(self, repo, ref="HEAD"):
        return self.git(repo, "rev-parse", ref)

    def commit(self, tree, name="feature.txt", text="feature\n"):
        (tree / name).write_text(text, encoding="utf-8")
        self.git(tree, "add", "--", name)
        self.git(tree, "commit", "-m", f"add {name}")
        return self.head(tree)

    def init(self, *entries, task_id=TASK_ID, cwd=None):
        args = ["init", "--id", task_id]
        for entry in entries or tuple(f"{a}={p}" for a, p in self.repos.items()):
            args.extend(["--repo", entry])
        return self.cli(*args, cwd=cwd)

    def branch(self, alias, name="smoke", task_id=TASK_ID):
        return f"worktree/{task_id}/{alias}/{name}"

    def create_args(self, name, base="dev"):
        return [
            "create", "--workspace-name", name, "--base-ref", base,
            "--goal", "Implement a task", "--acceptance", "Behavior verified",
        ]

    def create(self, alias, name="smoke", *, base="dev", cwd=None):
        self.ok(self.cli(*self.create_args(name, base), "--repo", alias, cwd=cwd))
        return (cwd or self.task) / "work" / alias / name

    def integrate(self, alias, head, *, target=None):
        return self.cli(
            "integrate", "--repo", alias, "--workspace-name", "smoke", "--target", "dev",
            "--expected-target", target or self.bases[alias], "--expected-head", head,
        )

    def release_plan(self, alias, *, merged=False):
        args = ["release", "--repo", alias, "--workspace-name", "smoke"]
        if merged:
            args.extend(["--merged-into", "dev"])
        output = self.ok(self.cli(*args))
        confirmation = shlex.split(output.splitlines()[-1])
        self.assertIn("--confirm", confirmation)
        return confirmation[1:], output

    def archive(self, alias, notes):
        archives = list((self.task / "archives" / alias).glob("*-smoke"))
        self.assertEqual(1, len(archives), archives)
        archive = archives[0]
        self.assertIsInstance(json.loads((archive / "archive.json").read_text(encoding="utf-8")), dict)
        self.assertEqual(notes, (archive / "records/NOTES.md").read_bytes())
        self.assertFalse((archive / "records/worktree").exists())
        return archive


class TaskWorkspaceTests(WorkspaceFixture):
    def test_init_appends_without_overwriting_registrations(self):
        # Reinitialization adds repositories without changing existing bindings.
        first = f"api={self.repos['api']}"
        second = f"web=../{self.repos['web'].name}"
        self.ok(self.init(first))
        for _ in range(2):
            self.ok(self.init(first, second))
        config = self.task / ".git-workspace.json"
        metadata = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(TASK_ID, metadata["id"])
        self.assertEqual(self.repos, {
            alias: (self.task / path).resolve() for alias, path in metadata["repos"].items()
        })
        self.refused(self.init(f"api={self.repos['web']}"))
        self.refused(self.init(first, task_id="different"))
        self.assertEqual(metadata, json.loads(config.read_text(encoding="utf-8")))
        self.assertFalse((self.task / ".git").exists())

    def test_concurrent_registration_preserves_both_repositories(self):
        # Two simultaneous startup calls must not lose an accepted registration.
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(self.init, f"{a}={p}") for a, p in self.repos.items()]
            for call in calls:
                self.ok(call.result())
        for alias in self.repos:
            self.ok(self.cli("list", "--repo", alias))

    def test_registration_rejects_unsafe_locations_and_partial_input(self):
        # A typo in one mapping must not silently authorize the others.
        api = self.repos["api"]
        self.refused(self.init(cwd=api))
        self.assertFalse((api / ".git-workspace.json").exists())
        self.refused(self.init(f"api={api}", "missing=../nonexistent"))
        self.refused(self.init(f"../outside={api}"))
        self.refused(self.init(task_id="../outside"))
        self.assertFalse((self.task / ".git-workspace.json").exists())
        self.assertFalse((self.root / "outside").exists())

    def test_tracked_mapping_cannot_redirect_an_ordinary_checkout(self):
        # A repository file must not silently switch a writer to a different repository.
        api, web = self.repos["api"], self.repos["web"]
        fake = json.dumps({"id": TASK_ID, "repos": {"web": str(web)}})
        self.commit(api, ".git-workspace.json", fake)
        self.refused(self.cli(*self.create_args("wrong"), "--repo", "web", cwd=api))
        self.assertFalse((api / "work").exists())
        self.assertEqual("", self.git(web, "branch", "--list", "worktree/*"))

    def test_archive_parent_cannot_be_redirected_after_confirmation(self):
        # Even if work/ is intact, the archive must not escape the chosen feature root.
        self.ok(self.init())
        ws = self.create("api")
        confirm, _ = self.release_plan("api")
        outside = self.root / "not an archive"
        outside.mkdir()
        (self.task / "archives").symlink_to(outside, target_is_directory=True)
        self.refused(self.cli(*confirm))
        self.assertTrue((ws / "worktree").is_dir())
        self.assertEqual([], list(outside.iterdir()))

    def test_aggregate_list_and_local_workspace_tree(self):
        # Same-name workspaces stay distinct and only the actual child inherits context.
        self.ok(self.init())
        exclusions = {a: (p / ".git/info/exclude").read_bytes() for a, p in self.repos.items()}
        api = self.create("api")
        web = self.create("web")
        child = self.create("api", "child", base=self.branch("api"))
        for alias, workspace in (("api", api), ("web", web)):
            tree = workspace / "worktree"
            self.assertTrue((workspace / "NOTES.md").is_file())
            self.assertEqual(self.branch(alias), self.git(tree, "branch", "--show-current"))
            self.assertEqual(self.bases[alias], self.head(tree))
            self.assertIn(f"{alias} base", (tree / "README.md").read_text(encoding="utf-8"))
            self.assertIn(str(tree), self.ok(self.cli("status", cwd=tree)))
            self.assertIn(str(tree), self.ok(self.cli(
                "status", "--repo", alias, "--workspace-name", "smoke"
            )))
            repo = self.repos[alias]
            self.assertEqual("", self.git(repo, "status", "--porcelain"))
            self.assertEqual(self.bases[alias], self.head(repo))
            self.assertFalse((repo / ".workspace").exists())
            self.assertEqual(exclusions[alias], (repo / ".git/info/exclude").read_bytes())
        notes = (child / "NOTES.md").read_text(encoding="utf-8")
        parent_notes = re.escape(str(api / "NOTES.md"))
        self.assertRegex(notes, rf"Shared context:[^\n]*(?:\.\./smoke/NOTES\.md|{parent_notes})")
        listing = self.ok(self.cli("list"))
        for alias, name in (("api", "smoke"), ("web", "smoke"), ("api", "child")):
            self.assertIn(f"({self.branch(alias, name)})", listing)
        self.assertNotIn(str(self.task), listing)
        api_list = self.ok(self.cli("list", "--repo", "api"))
        entries = re.findall(r"^([ \t]*)Workspace: (smoke|child) \(", api_list, re.M)
        self.assertEqual(["smoke", "child"], [name for _, name in entries])
        self.assertGreater(len(entries[1][0]), len(entries[0][0]))
        web_list = self.ok(self.cli("list", "--repo", "web"))
        self.assertIn(f"({self.branch('web')})", web_list)
        self.assertNotIn(f"({self.branch('api')})", web_list)
        self.assertNotIn(f"({self.branch('api', 'child')})", web_list)
        self.assertNotIn(f"({self.branch('web')})", api_list)

    def test_workspace_selection_cannot_be_ambiguous_or_redirected(self):
        # Repeating an init-style option on a single-repository command is not last-wins.
        self.ok(self.init())
        self.refused(self.cli(*self.create_args("wrong"), "--repo", "api", "--repo", "web"))
        tree = self.create("api") / "worktree"
        self.refused(self.cli(*self.create_args("wrong"), "--repo", "web", cwd=tree))
        for repo in self.repos.values():
            self.assertEqual("", self.git(repo, "branch", "--list", "*/wrong"))

    def test_missing_mapping_never_redirects_a_writer_to_repository_mode(self):
        # Losing feature metadata must not create a second, unrelated repository workspace.
        self.ok(self.init())
        tree = self.create("api") / "worktree"
        (self.task / ".git-workspace.json").unlink()
        self.refused(self.cli(*self.create_args("wrong"), cwd=tree))
        self.assertFalse((self.repos["api"] / ".workspace").exists())
        self.assertEqual("", self.git(tree, "branch", "--list", "worktree/wrong"))

    def test_removed_tree_cannot_authorize_removing_external_notes(self):
        # An external directory alone is insufficient evidence for deleting its contents.
        self.ok(self.init())
        ws = self.create("api")
        notes = (ws / "NOTES.md").read_bytes()
        self.git(self.repos["api"], "worktree", "remove", str(ws / "worktree"))
        self.refused(self.cli("release", "--repo", "api", "--workspace-name", "smoke"))
        self.assertEqual(notes, (ws / "NOTES.md").read_bytes())
        self.assertEqual(self.bases["api"], self.head(self.repos["api"], self.branch("api")))

    def test_bad_repo_selection_never_falls_back_to_a_registered_repo(self):
        # Missing or unknown selection must not act on a same-name workspace by accident.
        self.ok(self.init())
        api = self.create("api")
        self.create("web")
        api_head = self.commit(api / "worktree")
        self.refused(self.cli("list", "--repo", "missing"))
        for selector in ([], ["--repo", "missing"]):
            for args in (
                self.create_args("accidental"),
                ["status", "--workspace-name", "smoke"],
                ["release", "--workspace-name", "smoke"],
                ["integrate", "--workspace-name", "smoke", "--target", "dev",
                 "--expected-target", self.bases["api"], "--expected-head", api_head],
            ):
                with self.subTest(command=args[0], selector=selector):
                    self.refused(self.cli(*args, *selector))
        for alias, repo in self.repos.items():
            self.assertEqual(self.bases[alias], self.head(repo))
            self.assertEqual("", self.git(repo, "branch", "--list", self.branch(alias, "accidental")))
            self.assertTrue((self.task / "work" / alias / "smoke/NOTES.md").is_file())
            self.assertFalse((self.task / "work" / alias / "accidental").exists())

    def test_repos_can_integrate_and_release_independently(self):
        # One repository can integrate and archive while its peer has unsaved work.
        self.ok(self.init())
        api = self.create("api")
        web = self.create("web")
        api_head = self.commit(api / "worktree")
        draft = web / "worktree/draft.txt"
        draft.write_text("unsaved", encoding="utf-8")
        self.ok(self.integrate("api", api_head))
        self.assertEqual(api_head, self.head(self.repos["api"]))
        self.assertEqual("feature\n", (self.repos["api"] / "feature.txt").read_text(encoding="utf-8"))
        self.assertEqual(self.bases["web"], self.head(self.repos["web"]))
        self.refused(self.cli("release", "--repo", "web", "--workspace-name", "smoke"))
        self.assertEqual("unsaved", draft.read_text(encoding="utf-8"))
        build = api / "worktree/build"
        build.mkdir()
        (build / "output").touch()
        (api / ".report").write_bytes(b"verified\0")
        api_notes = (api / "NOTES.md").read_bytes()
        confirm, plan = self.release_plan("api", merged=True)
        self.assertIn("build/", plan)
        self.ok(self.cli(*confirm))
        self.assertFalse(api.exists())
        self.assertEqual("", self.git(self.repos["api"], "branch", "--list", self.branch("api")))
        self.assertEqual(b"verified\0", (self.archive("api", api_notes) / "records/.report").read_bytes())
        web_head = self.commit(web / "worktree", "draft.txt", "finished\n")
        web_notes = (web / "NOTES.md").read_bytes()
        confirm, _ = self.release_plan("web")
        self.ok(self.cli(*confirm))
        self.assertFalse(web.exists())
        self.archive("web", web_notes)
        self.assertEqual(web_head, self.head(self.repos["web"], self.branch("web")))
        self.assertEqual(self.bases["web"], self.head(self.repos["web"]))

    def test_writes_require_clean_and_current_confirmation(self):
        # Dirty worktrees and stale integration or release confirmations preserve the sources.
        self.ok(self.init())
        workspace = self.create("api")
        tree = workspace / "worktree"
        repo = self.repos["api"]
        head = self.commit(tree)
        draft = tree / "draft.txt"
        draft.write_text("draft", encoding="utf-8")
        self.refused(self.integrate("api", head))
        self.assertEqual("draft", draft.read_text(encoding="utf-8"))
        draft.unlink()
        self.refused(self.integrate("api", self.bases["api"]))
        self.assertEqual(self.bases["api"], self.head(repo))
        target = self.commit(repo, "target.txt")
        self.git(tree, "merge", "--no-edit", "dev")
        head = self.head(tree)
        self.refused(self.integrate("api", head))
        self.assertEqual(target, self.head(repo))
        self.ok(self.integrate("api", head, target=target))
        confirm, _ = self.release_plan("api", merged=True)
        (workspace / "new-report").write_bytes(b"new verification")
        self.refused(self.cli(*confirm))
        self.assertEqual(b"new verification", (workspace / "new-report").read_bytes())
        self.assertEqual(head, self.head(tree))
        self.assertFalse(any((self.task / "archives/api").glob("*-smoke")))

    def test_two_task_roots_using_one_repo_do_not_share_operations(self):
        # A release confirmation from one task must not apply to a sibling task.
        self.ok(self.init(f"api={self.repos['api']}"))
        other = self.root / "another task"
        other.mkdir()
        self.ok(self.init(f"api={self.repos['api']}", task_id="other", cwd=other))
        first = self.create("api")
        second = self.create("api", cwd=other)
        repo = self.repos["api"]
        other_branch = self.branch("api", task_id="other")
        self.assertEqual(other_branch, self.git(second / "worktree", "branch", "--show-current"))
        first_list = self.ok(self.cli("list"))
        second_list = self.ok(self.cli("list", cwd=other))
        first_branch = self.branch("api")
        self.assertIn(f"({first_branch})", first_list)
        self.assertNotIn(f"({other_branch})", first_list)
        self.assertIn(f"({other_branch})", second_list)
        self.assertNotIn(f"({first_branch})", second_list)
        confirm, _ = self.release_plan("api")
        self.refused(self.cli(*confirm, cwd=other))
        self.assertEqual(self.bases["api"], self.head(second / "worktree"))
        self.ok(self.cli(*confirm))
        self.assertFalse(first.exists())
        self.assertTrue((second / "NOTES.md").is_file())
        self.assertEqual(self.bases["api"], self.head(repo, other_branch))
        self.ok(self.cli("status", cwd=second / "worktree"))

    def payload(self, *args, code=0, cwd=None):
        result = self.cli(*args, "--json", cwd=cwd)
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        self.assertEqual("", result.stderr)
        data = json.loads(result.stdout)
        self.assertIs(data["ok"], code == 0)
        self.assertEqual(args[0], data["command"])
        return data

    def test_json_handoff_plans_pin_both_tips_and_preserve_scope(self):
        # A plan prepares an exact invocation, not an approval or a branch update.
        meta = self.payload("init", "--id", TASK_ID, "--repo", f"api={self.repos['api']}")
        self.assertEqual({"api": str(self.repos["api"])}, meta["repos"])
        created = self.payload(*self.create_args("smoke"), "--repo", "api")
        tree = self.task / "work/api/smoke/worktree"
        self.assertEqual(str(tree), created["worktree"])
        self.assertEqual("api", created["repo"])
        head = self.commit(tree)
        plan = self.payload("integrate", "--plan", "--target", "dev", cwd=tree)
        self.assertEqual(str(self.task), plan["cwd"])
        self.assertEqual(self.bases["api"], plan["expected_target"])
        self.assertEqual(head, plan["expected_head"])
        self.assertEqual(self.bases["api"], self.head(self.repos["api"]))
        self.assertNotIn("--plan", plan["argv"])
        result = json.loads(self.ok(self.run_command(self.task, *plan["argv"])))
        self.assertTrue(result["ok"])
        self.assertEqual(head, self.head(self.repos["api"]))
        release = self.payload("release", "--merged-into", "dev", cwd=tree)
        self.assertIn("NOTES.md", release["entries"])
        self.assertIn("--confirm", release["argv"])
        self.assertTrue(tree.is_dir())
        released = json.loads(self.ok(self.run_command(self.task, *release["argv"])))
        self.assertTrue(released["ok"])
        self.assertFalse(tree.exists())
        self.assertTrue((Path(released["archive"]) / "records/NOTES.md").is_file())

    def test_previews_do_not_refresh_indexes(self):
        # Stale timestamps must not cause read-only preflight to write either checkout's index.
        self.ok(self.init())
        tree = self.create("api") / "worktree"
        indexes = {}
        for checkout in (tree, self.repos["api"]):
            index = checkout / self.git(checkout, "rev-parse", "--git-path", "index")
            indexes[index] = index.read_bytes(), index.stat().st_mtime_ns
            os.utime(checkout / "README.md", (1, 1))
        self.payload("integrate", "--plan", "--target", "dev", cwd=tree)
        self.payload("release", cwd=tree)
        for index, before in indexes.items():
            self.assertEqual(before, (index.read_bytes(), index.stat().st_mtime_ns))

    def test_integration_plan_refuses_dirty_trees_and_stale_replay(self):
        # Both forms of integrate must share the same ancestry and checkout checks.
        self.ok(self.init())
        tree = self.create("api") / "worktree"
        self.commit(tree)
        target = self.repos["api"]
        args = ["integrate", "--workspace-name", "smoke", "--repo", "api", "--target", "dev"]
        for checkout in (tree, target):
            draft = checkout / "draft.txt"
            draft.write_text("keep")
            self.payload(*args, "--plan", code=2)
            self.assertEqual("keep", draft.read_text())
            draft.unlink()
        command = shlex.split(self.ok(self.cli(*args, "--plan")).splitlines()[-1])
        self.assertEqual(str(CLI), command[0])
        self.assertIn("--expected-head", command)
        self.commit(tree, "new.txt")
        self.refused(self.run_command(self.task, *command))
        self.assertEqual(self.bases["api"], self.head(target))
        plan = self.payload(*args, "--plan")
        new_target = self.commit(target, "target.txt")
        self.refused(self.run_command(self.task, *plan["argv"]))
        self.payload(*args, "--plan", code=2)
        self.assertEqual(new_target, self.head(target))

    def test_json_errors_are_unambiguous_and_cannot_authorize_writes(self):
        # Usage and runtime errors must be a single machine-readable failure, not mixed output.
        self.ok(self.init())
        tree = self.create("api") / "worktree"
        head = self.commit(tree)
        select = ["--repo", "api", "--workspace-name", "smoke"]
        for invalid in (
            ["integrate", *select],
            ["integrate", *select, "--target", "dev"],
            ["integrate", *select, "--target", "dev", "--expected-head", head],
            ["integrate", *select, "--target", "dev", "--plan", "--expected-head", head],
            ["status", "--repo", "missing"],
            ["release", *select, "--confirm", "stale"],
            ["create", "--repo", "api", "--batch", "missing.json"],
            ["create", "--repo", "api", "--batch", "-", "--goal", "incompatible"],
        ):
            with self.subTest(args=invalid):
                self.assertTrue(self.payload(*invalid, code=2)["error"])
        self.assertTrue(tree.is_dir())
        self.assertEqual(self.bases["api"], self.head(self.repos["api"]))

    def test_release_rejects_alias_directory_replaced_by_symlink(self):
        # A valid release plan must not follow a replaced path into another workspace.
        self.ok(self.init())
        intended = self.create("api")
        unrelated = self.create("web")
        notes = (unrelated / "NOTES.md").read_bytes()
        confirm, _ = self.release_plan("api")
        original = self.root / "displaced-api-workspaces"
        intended.parent.rename(original)
        intended.parent.symlink_to(unrelated.parent, target_is_directory=True)
        self.refused(self.cli(*confirm))
        self.assertTrue(intended.parent.is_symlink())
        self.assertTrue((original / "smoke/NOTES.md").is_file())
        self.assertEqual(notes, (unrelated / "NOTES.md").read_bytes())
        self.assertEqual(self.bases["web"], self.head(unrelated / "worktree"))
        self.assertEqual(self.bases["api"], self.head(self.repos["api"], self.branch("api")))
        self.assertFalse(any((self.task / "archives/api").glob("*-smoke")))


if __name__ == "__main__":
    unittest.main()
