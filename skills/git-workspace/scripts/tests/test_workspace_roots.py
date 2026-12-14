"""Black-box regressions for the workspace roots and repository selection."""

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier


CLI = Path(__file__).resolve().parents[1] / "git-workspace-cli"


class WorkspaceFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.workspace_root = self.root / "需求 目录"
        self.workspace_root.mkdir()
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
        self.repos = {"api": self.root / "backend", "web": self.root / "前端 仓库"}
        for alias, repo in self.repos.items():
            repo.mkdir()
            self.git(repo, "init", "-b", "dev")
            self.git(repo, "config", "user.name", "Workspace Root Test")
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
        return self.run_command(cwd or self.workspace_root, str(CLI), *args)

    def head(self, repo, ref="HEAD"):
        return self.git(repo, "rev-parse", ref)

    def commit(self, tree, name="feature.txt", text="feature\n"):
        (tree / name).write_text(text, encoding="utf-8")
        self.git(tree, "add", "--", name)
        self.git(tree, "commit", "-m", f"add {name}")
        return self.head(tree)

    def init(self, *entries, cwd=None):
        args = ["init"]
        for entry in entries or tuple(f"{a}={p}" for a, p in self.repos.items()):
            args.extend(["--repo", entry])
        return self.cli(*args, cwd=cwd)

    def branch(self, name="smoke"):
        return f"worktree/{name}"

    def create_args(self, name, base="dev"):
        return [
            "create", "--workspace-name", name, "--base-ref", base,
            "--goal", "Implement a task", "--acceptance", "Behavior verified",
        ]

    def create(self, alias, name="smoke", *, base="dev", cwd=None):
        self.ok(self.cli(*self.create_args(name, base), "--repo", alias, cwd=cwd))
        return (cwd or self.workspace_root) / ".workspace" / name

    def integrate(self, alias, head, *, target=None):
        return self.cli(
            "integrate", "--workspace-name", "smoke", "--target", "dev",
            "--expected-target", target or self.bases[alias], "--expected-head", head,
        )

    def release_plan(self, name="smoke", *, merged=False, cwd=None):
        args = ["release", "--workspace-name", name]
        if merged:
            args.extend(["--merged-into", "dev"])
        output = self.ok(self.cli(*args, cwd=cwd))
        confirmation = shlex.split(output.splitlines()[-1])
        self.assertIn("--confirm", confirmation)
        return confirmation[1:], output

    def archive(self, name, notes):
        archives = list((self.workspace_root / ".workspace/.archives").glob(f"*-{name}"))
        self.assertEqual(1, len(archives), archives)
        archive = archives[0]
        self.assertIsInstance(json.loads((archive / "archive.json").read_text(encoding="utf-8")), dict)
        self.assertEqual(notes, (archive / "records/NOTES.md").read_bytes())
        self.assertFalse((archive / "records/worktree").exists())
        return archive


class WorkspaceRootTests(WorkspaceFixture):
    def test_init_appends_without_overwriting_registrations(self):
        repo = self.repos["api"]
        name = repo.name
        first = f"../{name}"
        second = f"web=../{self.repos['web'].name}"
        meta = self.payload("init", "--repo", first)
        self.assertEqual(str(self.workspace_root), meta["root"])
        self.assertEqual({name: str(repo)}, meta["repos"])
        created = self.payload(*self.create_args("smoke"))
        self.assertEqual(name, created["repo"])
        tree = self.workspace_root / ".workspace/smoke/worktree"
        notes = tree.parent / "NOTES.md"
        original = notes.read_bytes()
        for _ in range(2):
            self.ok(self.init(first, second))
        config = self.workspace_root / ".workspace/config.json"
        metadata = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual({name: repo, "web": self.repos["web"]}, {
            alias: (self.workspace_root / path).resolve() for alias, path in metadata["repos"].items()
        })
        status = self.payload("status", "--workspace-name", "smoke")["workspace"]
        self.assertEqual((name, str(tree)), (status["repo"], status["worktree"]))
        self.assertEqual(original, notes.read_bytes())
        self.assertEqual(self.branch(), self.git(tree, "branch", "--show-current"))
        self.refused(self.init(f"{name}={self.repos['web']}"))
        self.assertEqual(metadata, json.loads(config.read_text(encoding="utf-8")))
        self.assertFalse((self.workspace_root / ".git").exists())

    def test_primary_checkout_can_add_external_repository(self):
        api, web = self.repos["api"], self.repos["web"]
        created = self.payload(*self.create_args("smoke"), cwd=api)
        self.assertEqual(api.name, created["repo"])
        self.ok(self.init(f"web={web}", cwd=api))
        status = self.payload("status", "--workspace-name", "smoke", cwd=api)["workspace"]
        self.assertEqual(api.name, status["repo"])
        self.assertEqual(str(api / ".workspace/smoke/worktree"), status["worktree"])
        self.refused(self.cli(*self.create_args("peer"), cwd=api))
        peer = self.create("web", "peer", cwd=api)
        self.assertEqual(self.bases["web"], self.head(peer / "worktree"))
        listing = self.payload("list", cwd=api)["workspaces"]
        self.assertEqual({"smoke": api.name, "peer": "web"}, {
            item["name"]: item["repo"] for item in listing
        })

    def test_missing_git_file_does_not_redirect_nested_checkout_writer(self):
        # Without its gitfile, Git walks up from a Web checkout into the API repository.
        api, web = self.repos["api"], self.repos["web"]
        self.ok(self.init(f"web={web}", cwd=api))
        tree = self.create("web", "web-slice", cwd=api) / "worktree"
        subdir = tree / "subdir"
        subdir.mkdir()
        git_file = tree / ".git"
        parked = self.root / "parked web gitfile"
        git_file.rename(parked)
        try:
            result = self.cli(*self.create_args("rogue"), "--repo", api.name, cwd=subdir)
            diag = self.payload("status", "--workspace-name", "web-slice", cwd=api, code=1)["workspace"]
            self.assertEqual("web", diag["repo"])
            self.assertTrue(diag["problems"])
            self.refused(result)
            self.assertFalse((api / ".workspace/rogue").exists())
            self.assertEqual("", self.git(api, "branch", "--list", self.branch("rogue")))
        finally:
            parked.rename(git_file)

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
        subdir = api / "subdir"
        subdir.mkdir()
        linked = self.root / "linked checkout"
        self.git(api, "worktree", "add", "--detach", str(linked), "dev")
        for cwd in (subdir, linked):
            with self.subTest(cwd=cwd):
                self.refused(self.init(f"web={self.repos['web']}", cwd=cwd))
                self.assertFalse((cwd / ".workspace/config.json").exists())
        self.assertFalse((api / ".workspace/config.json").exists())
        self.refused(self.init(f"api={api}", "missing=../nonexistent"))
        self.refused(self.init(f"../outside={api}"))
        self.assertFalse((self.workspace_root / ".workspace/config.json").exists())
        self.assertFalse((self.root / "outside").exists())

    def test_workspace_records_cannot_become_another_root(self):
        # A nested root would be swept into the enclosing workspace's archive.
        self.ok(self.init())
        records = self.create("api")
        self.refused(self.init(cwd=records))
        self.assertFalse((records / ".workspace").exists())
        self.assertTrue((records / "worktree").is_dir())

    def test_release_refuses_a_checkout_inside_the_records(self):
        # Protect an independently created checkout even if it has no workspace binding.
        self.ok(self.init())
        records = self.create("api")
        nested = records / "verification" / "checkout"
        self.git(self.repos["web"], "worktree", "add", "--detach", str(nested), "dev")
        self.refused(self.cli("release", "--workspace-name", "smoke"))
        self.assertEqual(self.bases["web"], self.head(nested))
        self.assertTrue((records / "worktree").is_dir())

    def test_tracked_mapping_cannot_redirect_an_ordinary_checkout(self):
        # A repository file must not silently switch a writer to a different repository.
        api, web = self.repos["api"], self.repos["web"]
        fake = json.dumps({"repos": {"web": str(web)}})
        (api / ".workspace").mkdir()
        self.commit(api, ".workspace/config.json", fake)
        self.refused(self.cli(*self.create_args("wrong"), "--repo", "web", cwd=api))
        self.assertFalse((api / ".workspace/wrong").exists())
        self.assertEqual("", self.git(web, "branch", "--list", "worktree/*"))

    def test_archive_parent_cannot_be_redirected_after_confirmation(self):
        # Even if the worktree is intact, the archive must not escape the chosen root.
        self.ok(self.init())
        ws = self.create("api")
        confirm, _ = self.release_plan()
        outside = self.root / "not an archive"
        outside.mkdir()
        archives = self.workspace_root / ".workspace/.archives"
        if archives.is_dir():
            archives.rmdir()
        archives.symlink_to(outside, target_is_directory=True)
        self.refused(self.cli(*confirm))
        self.assertTrue((ws / "worktree").is_dir())
        self.assertEqual([], list(outside.iterdir()))

    def test_aggregate_list_and_local_workspace_tree(self):
        # Different repositories share a namespace but keep their own upstream chains.
        self.ok(self.init())
        exclusions = {a: (p / ".git/info/exclude").read_bytes() for a, p in self.repos.items()}
        api = self.create("api")
        self.refused(self.cli(*self.create_args("smoke"), "--repo", "web"))
        self.assertEqual("", self.git(self.repos["web"], "branch", "--list", self.branch()))
        web = self.create("web", "peer")
        child = self.create("api", "child", base=self.branch())
        grandchild = self.create("api", "grandchild", base=self.branch("child"))
        for alias, workspace in (("api", api), ("web", web)):
            tree = workspace / "worktree"
            self.assertTrue((workspace / "NOTES.md").is_file())
            self.assertEqual(self.branch(workspace.name), self.git(tree, "branch", "--show-current"))
            self.assertEqual(self.bases[alias], self.head(tree))
            self.assertIn(f"{alias} base", (tree / "README.md").read_text(encoding="utf-8"))
            self.assertIn(str(tree), self.ok(self.cli("status", cwd=tree)))
            self.assertIn(str(tree), self.ok(self.cli(
                "status", "--workspace-name", workspace.name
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
        for workspace in (api, child, grandchild, web):
            tree = workspace / "worktree"
            self.assertTrue(tree.is_dir())
            self.assertEqual(self.workspace_root / ".workspace", tree.resolve().parent.parent)
            self.assertIn(f"({self.branch(workspace.name)})", listing)
        self.assertNotIn(str(self.workspace_root), listing)
        api_list = self.ok(self.cli("list", "--repo", "api"))
        entry_pattern = r"^([ \t]*)Workspace: (\S+) \("
        for text, peer_count in ((listing, 1), (api_list, 0)):
            entries = re.findall(entry_pattern, text, re.M)
            self.assertEqual(peer_count, sum(name == "peer" for _, name in entries))
            chain = [(indent, name) for indent, name in entries if name != "peer"]
            self.assertEqual(["smoke", "child", "grandchild"], [name for _, name in chain])
            depths = [len(indent) for indent, _ in chain]
            self.assertTrue(depths[0] < depths[1] < depths[2], text)
        web_list = self.ok(self.cli("list", "--repo", "web"))
        self.assertEqual(["peer"], [name for _, name in re.findall(entry_pattern, web_list, re.M)])

    def test_displaced_workspace_name_stays_reserved_across_repositories(self):
        # Filesystem absence does not invalidate a Git registration in a peer repository.
        self.ok(self.init())
        original = self.create("api")
        moved = self.root / "displaced"
        original.rename(moved)
        batch = self.root / "items.json"
        batch.write_text(json.dumps([
            dict(name=name, base_ref="dev", goal="Filter", acceptance=["Verified"])
            for name in ("first", "smoke")
        ]), encoding="utf-8")
        for args in (self.create_args("smoke"), ["create", "--batch", str(batch)]):
            with self.subTest(args=args):
                self.refused(self.cli(*args, "--repo", "web"))
                self.assertFalse(original.exists())
                self.assertFalse((original.parent / "first").exists())
                self.assertEqual("", self.git(self.repos["web"], "branch", "--list", "worktree/*"))
        self.assertTrue((moved / "NOTES.md").is_file())

    def test_concurrent_cross_repo_creates_claim_name_only_once(self):
        self.check_concurrent_claims({"api": "contested", "web": "contested"})

    def test_concurrent_case_variants_share_one_root_wide_name(self):
        # Repository-level locks alone cannot serialize these two claims.
        self.check_concurrent_claims({"api": "Race", "web": "race"})

    def check_concurrent_claims(self, names):
        self.ok(self.init())
        ready = Barrier(2, timeout=10)

        def create_in(alias):
            ready.wait()
            return self.cli(*self.create_args(names[alias]), "--repo", alias)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(zip(self.repos, pool.map(create_in, self.repos)))
        self.assertEqual([0, 2], sorted(result.returncode for result in results.values()), results)
        winner, = (alias for alias, result in results.items() if result.returncode == 0)
        loser, = self.repos.keys() - {winner}
        self.refused(results[loser])
        storage = self.workspace_root / ".workspace"
        self.assertEqual([names[winner]], [p.name for p in storage.iterdir() if p.is_dir()])
        tree = storage / names[winner] / "worktree"
        report = self.payload("list")
        workspace, = report["workspaces"]
        self.assertEqual((winner, names[winner], str(tree)), (
            workspace["repo"], workspace["name"], workspace["worktree"],
        ))
        self.assertEqual([], report["errors"])
        self.assertTrue((tree.parent / "NOTES.md").is_file())
        self.assertEqual(self.bases[winner], self.head(tree))
        self.assertEqual("", self.git(self.repos[loser], "branch", "--list", "worktree/*"))

    def test_workspace_selection_cannot_be_ambiguous_or_redirected(self):
        # Repeating an init-style option on a single-repository command is not last-wins.
        self.ok(self.init())
        self.refused(self.cli(*self.create_args("wrong"), "--repo", "api", "--repo", "web"))
        tree = self.create("api") / "worktree"
        self.refused(self.cli(*self.create_args("wrong"), "--repo", "web", cwd=tree))
        for repo in self.repos.values():
            self.assertEqual("", self.git(repo, "branch", "--list", "*/wrong"))

    def test_missing_binding_cannot_redirect_a_writer_to_the_source_checkout(self):
        # A linked checkout belongs to its root even if the bindings go missing.
        self.ok(self.init())
        tree = self.create("api") / "worktree"
        (self.workspace_root / ".workspace/config.json").unlink()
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
        self.assertEqual(self.bases["api"], self.head(self.repos["api"], self.branch()))

    def test_bad_repo_selection_never_falls_back_to_a_registered_repo(self):
        self.ok(self.init())
        api = self.create("api")
        web = self.create("web", "peer")
        api_head = self.commit(api / "worktree")
        self.refused(self.cli("list", "--repo", "missing"))
        for selector in ([], ["--repo", "missing"]):
            self.refused(self.cli(*self.create_args("accidental"), *selector))
        for args in (
            ["status", "--workspace-name", "smoke"],
            ["review", "--workspace-name", "smoke"],
            ["release", "--workspace-name", "smoke"],
            ["integrate", "--workspace-name", "smoke", "--target", "dev",
             "--expected-target", self.bases["api"], "--expected-head", api_head],
        ):
            with self.subTest(command=args[0]):
                self.refused(self.cli(*args, "--repo", "missing"))
                self.refused(self.cli(*args, "--repo", "web"))
                self.refused(self.cli(*args, cwd=web / "worktree"))
        for alias, repo in self.repos.items():
            self.assertEqual(self.bases[alias], self.head(repo))
            self.assertEqual("", self.git(repo, "branch", "--list", self.branch("accidental")))
        for workspace in (api, web):
            self.assertTrue((workspace / "NOTES.md").is_file())
        self.assertFalse((self.workspace_root / ".workspace/accidental").exists())

    def test_repos_can_integrate_and_release_independently(self):
        # One repository can integrate and archive while its peer has unsaved work.
        self.ok(self.init())
        api = self.create("api")
        web = self.create("web", "peer")
        api_head = self.commit(api / "worktree")
        review = self.payload("review", "--workspace-name", "smoke")
        self.assertEqual(("api", api_head), (review["repo"], review["head"]))
        draft = web / "worktree/draft.txt"
        draft.write_text("unsaved", encoding="utf-8")
        self.ok(self.integrate("api", api_head))
        self.assertEqual(api_head, self.head(self.repos["api"]))
        self.assertEqual("feature\n", (self.repos["api"] / "feature.txt").read_text(encoding="utf-8"))
        self.assertEqual(self.bases["web"], self.head(self.repos["web"]))
        self.refused(self.cli("release", "--workspace-name", "peer"))
        self.assertEqual("unsaved", draft.read_text(encoding="utf-8"))
        build = api / "worktree/build"
        build.mkdir()
        (build / "output").touch()
        (api / ".report").write_bytes(b"verified\0")
        api_notes = (api / "NOTES.md").read_bytes()
        confirm, plan = self.release_plan(merged=True)
        self.assertIn("build/", plan)
        self.ok(self.cli(*confirm))
        self.assertFalse(api.exists())
        self.assertEqual("", self.git(self.repos["api"], "branch", "--list", self.branch()))
        self.assertEqual(b"verified\0", (self.archive("smoke", api_notes) / "records/.report").read_bytes())
        web_head = self.commit(web / "worktree", "draft.txt", "finished\n")
        web_notes = (web / "NOTES.md").read_bytes()
        confirm, _ = self.release_plan("peer")
        self.ok(self.cli(*confirm))
        self.assertFalse(web.exists())
        self.archive("peer", web_notes)
        self.assertEqual(web_head, self.head(self.repos["web"], self.branch("peer")))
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
        confirm, _ = self.release_plan(merged=True)
        (workspace / "new-report").write_bytes(b"new verification")
        self.refused(self.cli(*confirm))
        self.assertEqual(b"new verification", (workspace / "new-report").read_bytes())
        self.assertEqual(head, self.head(tree))
        self.assertFalse(any((self.workspace_root / ".workspace/.archives").glob("*-smoke")))

    def test_two_roots_using_one_repo_do_not_share_operations(self):
        repo = self.repos["api"]
        self.ok(self.init(f"api={repo}"))
        other = self.root / "another root"
        other.mkdir()
        self.ok(self.init(f"api={repo}", cwd=other))
        first = self.create("api")
        first_head = self.commit(first / "worktree")
        conflict = self.payload(*self.create_args("smoke"), cwd=other, code=2)
        self.assertIn(self.branch(), conflict["error"])
        self.assertFalse((other / ".workspace/smoke").exists())
        self.assertEqual(first_head, self.head(repo, self.branch()))
        self.assertEqual(first_head, self.head(first / "worktree"))
        second = self.create("api", "second", cwd=other)
        other_branch = self.branch("second")
        self.assertEqual(other_branch, self.git(second / "worktree", "branch", "--show-current"))
        first_list = self.ok(self.cli("list"))
        second_list = self.ok(self.cli("list", cwd=other))
        first_branch = self.branch()
        self.assertIn(f"({first_branch})", first_list)
        self.assertNotIn(f"({other_branch})", first_list)
        self.assertIn(f"({other_branch})", second_list)
        self.assertNotIn(f"({first_branch})", second_list)
        confirm, _ = self.release_plan()
        self.refused(self.cli(*confirm, cwd=other))
        second_confirm, _ = self.release_plan("second", cwd=other)
        # Swap only the token so rejection cannot rely on the workspace being absent.
        token_index = second_confirm.index("--confirm") + 1
        second_confirm[token_index] = confirm[confirm.index("--confirm") + 1]
        self.refused(self.cli(*second_confirm, cwd=other))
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
        self.ok(self.init(f"api={self.repos['api']}"))
        created = self.payload(*self.create_args("smoke"), "--repo", "api")
        tree = self.workspace_root / ".workspace/smoke/worktree"
        self.assertEqual(str(tree), created["worktree"])
        self.assertEqual("api", created["repo"])
        head = self.commit(tree)
        plan = self.payload("integrate", "--plan", "--target", "dev", cwd=tree)
        self.assertEqual(str(self.workspace_root), plan["cwd"])
        self.assertEqual(self.bases["api"], plan["expected_target"])
        self.assertEqual(head, plan["expected_head"])
        self.assertEqual(self.bases["api"], self.head(self.repos["api"]))
        self.assertNotIn("--plan", plan["argv"])
        result = json.loads(self.ok(self.run_command(self.workspace_root, *plan["argv"])))
        self.assertTrue(result["ok"])
        self.assertEqual(head, self.head(self.repos["api"]))
        release = self.payload("release", "--merged-into", "dev", cwd=tree)
        self.assertIn("NOTES.md", release["entries"])
        self.assertIn("--confirm", release["argv"])
        # The preview can be requested in the checkout; confirmation must leave it first.
        self.refused(self.run_command(tree, *release["argv"]))
        self.assertTrue(tree.is_dir())
        released = json.loads(self.ok(self.run_command(self.workspace_root, *release["argv"])))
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
        self.refused(self.run_command(self.workspace_root, *command))
        self.assertEqual(self.bases["api"], self.head(target))
        plan = self.payload(*args, "--plan")
        new_target = self.commit(target, "target.txt")
        self.refused(self.run_command(self.workspace_root, *plan["argv"]))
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

    def test_release_rejects_workspace_directory_replaced_by_symlink(self):
        # A valid release plan must not follow a replaced path into another workspace.
        self.ok(self.init())
        intended = self.create("api")
        unrelated = self.create("web", "peer")
        notes = (unrelated / "NOTES.md").read_bytes()
        confirm, _ = self.release_plan()
        original = self.root / "displaced workspace"
        intended.rename(original)
        intended.symlink_to(unrelated, target_is_directory=True)
        self.refused(self.cli(*confirm))
        self.assertTrue(intended.is_symlink())
        self.assertTrue((original / "NOTES.md").is_file())
        self.assertEqual(notes, (unrelated / "NOTES.md").read_bytes())
        self.assertEqual(self.bases["web"], self.head(unrelated / "worktree"))
        self.assertEqual(self.bases["api"], self.head(self.repos["api"], self.branch()))
        self.assertFalse(any((self.workspace_root / ".workspace/.archives").glob("*-smoke")))

    def test_unmanaged_linked_worktree_cannot_redirect_to_primary_root(self):
        # Only a primary checkout, a managed checkout, or a standalone root may run CLI operations.
        api, web = self.repos["api"], self.repos["web"]
        self.ok(self.init(f"web={web}", cwd=api))
        self.create(api.name, "smoke", cwd=api)
        subdir = api / "subdir"
        subdir.mkdir()
        self.assertIn("smoke", self.ok(self.cli("list", cwd=subdir)))
        manual = self.root / "manual linked checkout"
        self.git(api, "worktree", "add", "-b", "manual", str(manual), "dev")
        for args in (
            ["list"],
            ["status", "--workspace-name", "smoke"],
            [*self.create_args("rogue"), "--repo", api.name],
            [*self.create_args("rogue"), "--repo", "web"],
        ):
            with self.subTest(args=args):
                self.refused(self.cli(*args, cwd=manual))
        self.assertFalse((api / ".workspace/rogue").exists())
        self.assertEqual("", self.git(api, "branch", "--list", self.branch("rogue")))
        self.assertEqual("", self.git(web, "branch", "--list", self.branch("rogue")))

    def test_create_rejects_checkout_relative_base_refs(self):
        # Reject HEAD/@ so splitting from a managed checkout never silently resolves the primary checkout's HEAD.
        self.ok(self.init())
        ws = self.create("api", "parent")
        tree = ws / "worktree"
        parent_head = self.commit(tree, "parent.txt", "parent change\n")
        api = self.repos["api"]
        # A real branch called @ must not turn the checkout-relative alias into a valid base.
        self.git(api, "update-ref", "refs/heads/@", parent_head)
        for bad_ref in ("HEAD", "head", "HEAD~1", "HEAD^", "@", "@{u}", "ORIG_HEAD"):
            with self.subTest(base_ref=bad_ref):
                result = self.cli(*self.create_args("child", base=bad_ref), cwd=tree)
                self.refused(result)
                self.assertIn("worktree/parent", result.stderr)
                self.assertFalse((self.workspace_root / ".workspace/child").exists())
                self.assertEqual("", self.git(api, "branch", "--list", self.branch("child")))
        # Explicit branch names (including names starting with HEAD-) still work as expected.
        self.git(self.repos["api"], "branch", "HEAD-fix", "dev")
        self.ok(self.cli(*self.create_args("from-branch", base="HEAD-fix"), cwd=tree))
        head_fix_ws = self.workspace_root / ".workspace/from-branch"
        self.assertEqual(self.bases["api"], self.head(head_fix_ws / "worktree"))
        self.ok(self.cli(*self.create_args("child", base="worktree/parent"), cwd=tree))
        child = self.workspace_root / ".workspace/child"
        self.assertEqual(parent_head, self.head(child / "worktree"))
        self.assertEqual(
            "worktree/parent",
            self.git(child / "worktree", "rev-parse", "--abbrev-ref", "worktree/child@{upstream}"),
        )

    def test_create_prefers_local_parent_branch_over_same_named_tag(self):
        self.ok(self.init())
        api = self.repos["api"]
        parent = self.create("api", "parent")
        tree = parent / "worktree"
        parent_head = self.commit(tree, "parent.txt", "parent change\n")
        branch = self.branch("parent")
        branch_ref = f"refs/heads/{branch}"
        self.git(api, "tag", branch, self.bases["api"])
        # Both forms must pin the branch tip and set tracking without resolving the tag.
        self.assertNotEqual(self.head(api, f"refs/tags/{branch}"), self.head(api, branch_ref))
        for name, base in (("child-short", branch), ("child-full", branch_ref)):
            with self.subTest(base_ref=base):
                created = self.payload(*self.create_args(name, base=base), cwd=tree)
                child = Path(created["worktree"])
                self.assertEqual(parent_head, created["base"])
                self.assertEqual(parent_head, self.head(child))
                self.assertEqual(
                    branch_ref,
                    self.git(api, "for-each-ref", "--format=%(upstream)", f"refs/heads/{self.branch(name)}"),
                )
                notes = (child.parent / "NOTES.md").read_text(encoding="utf-8")
                parent_notes = re.escape(str(parent / "NOTES.md"))
                self.assertRegex(notes, rf"Shared context:[^\n]*(?:\.\./parent/NOTES\.md|{parent_notes})")

    def test_missing_worktree_ownership_and_diagnostics_without_repo_selector(self):
        # Multi-repo diagnostics resolve missing checkouts via Git registrations without weakening write checks.
        self.ok(self.init())
        api_ws = self.create("api", "api-slice")
        web_ws = self.create("web", "web-slice")
        # Nonexistent workspace reports missing directory rather than raw Errno 2 on worktree/.git.
        missing = self.payload("status", "--workspace-name", "no-such-ws", code=2)
        self.assertIn("Workspace directory is missing", missing["error"])
        self.assertNotIn("Errno 2", missing["error"])
        # Cross-repo address from inside another repository's checkout hints to run from the root.
        cross = self.payload("status", "--workspace-name", "api-slice", cwd=web_ws / "worktree", code=2)
        self.assertIn(str(self.workspace_root), cross["error"])
        # Removing the checkout keeps Git registration: status reports missing (exit 1), writes stay refused (exit 2).
        shutil.rmtree(api_ws / "worktree")
        diag = self.payload("status", "--workspace-name", "api-slice", code=1)["workspace"]
        self.assertEqual(("api", "missing"), (diag["repo"], diag["worktree_state"]))
        self.assertTrue(diag["problems"])
        review = self.payload("review", "--workspace-name", "api-slice", code=2)
        self.assertIn("Worktree is missing", review["error"])
        release = self.payload("release", "--workspace-name", "api-slice", code=2)
        self.assertIn("Worktree is missing", release["error"])
        self.assertTrue((api_ws / "NOTES.md").is_file())
        self.assertEqual(self.bases["api"], self.head(self.repos["api"], self.branch("api-slice")))
        # Broken .git file still lets read-only status resolve ownership, while release refuses.
        (web_ws / "worktree/.git").write_text("gitdir: /nonexistent/path\n", encoding="utf-8")
        broken = self.payload("status", "--workspace-name", "web-slice", code=1)["workspace"]
        self.assertEqual("web", broken["repo"])
        self.assertTrue(broken["problems"])
        self.refused(self.cli("release", "--workspace-name", "web-slice"))
        # If another bound repo is unavailable, refuse to guess ownership without --repo.
        parked_web = self.root / "parked web"
        self.repos["web"].rename(parked_web)
        try:
            ambiguous = self.payload("status", "--workspace-name", "api-slice", code=2)
            self.assertIn("--repo api", ambiguous["error"])
            direct = self.payload("status", "--repo", "api", "--workspace-name", "api-slice", code=1)["workspace"]
            self.assertEqual(("api", "missing"), (direct["repo"], direct["worktree_state"]))
        finally:
            parked_web.rename(self.repos["web"])

    def test_duplicate_registration_cannot_select_live_checkout_implicitly(self):
        self.ok(self.init())
        api, web = self.repos["api"], self.repos["web"]
        tree = self.create("api") / "worktree"
        head = self.commit(tree)
        target = self.bases["api"]
        # Both repositories can satisfy the exact same expected IDs, but only
        # Web's checkout is live at the path registered in both repositories.
        self.git(web, "fetch", "--no-tags", str(api), self.branch())
        self.git(web, "reset", "--hard", target)
        tree.rename(self.root / "parked API checkout")
        self.git(web, "worktree", "add", "-b", self.branch(), str(tree), head)
        self.git(web, "branch", "--set-upstream-to=dev", self.branch())
        self.git(web, "config", f"branch.{self.branch()}.workspaceBase", target)

        for cwd, args in (
            (self.workspace_root, ("status", "--workspace-name", "smoke")),
            (tree, ("status",)),
            (tree, ("list",)),
            (tree, self.create_args("peer")),
        ):
            with self.subTest(cwd=cwd, command=args[0]):
                error = self.payload(*args, cwd=cwd, code=2)["error"]
                self.assertIn("multiple repositories (api, web)", error)

        with self.subTest(command="integrate"):
            result = self.integrate("api", head)
            self.assertEqual((target, target), (self.head(api, "dev"), self.head(web, "dev")))
            self.refused(result)
            self.assertIn("multiple repositories (api, web)", result.stderr)
        self.assertFalse((self.workspace_root / ".workspace/peer").exists())

        live = self.payload("status", "--repo", "web", "--workspace-name", "smoke")["workspace"]
        self.assertEqual(("web", head, "present"), (live["repo"], live["head"], live["worktree_state"]))
        stale = self.payload("status", "--repo", "api", "--workspace-name", "smoke", code=1)["workspace"]
        self.assertEqual("api", stale["repo"])
        self.assertIn("different repository", " ".join(stale["problems"]))

        api.rename(self.root / "unavailable API")
        for cwd in (self.workspace_root, tree):
            with self.subTest(cwd=cwd, unavailable="api"):
                error = self.payload("status", "--workspace-name", "smoke", cwd=cwd, code=2)["error"]
                self.assertIn("Cannot verify unique repository ownership", error)
                self.assertIn("--repo web", error)

    def test_case_insensitive_displaced_name_and_symlink_ancestor_hint(self):
        # Cross-repo displaced names stay reserved case-insensitively, and symlink ancestors give canonical-path hints.
        self.ok(self.init())
        original = self.create("api", "Smoke")
        moved = self.root / "displaced-case"
        original.rename(moved)
        self.refused(self.cli(*self.create_args("smoke"), "--repo", "web"))
        self.assertFalse((self.workspace_root / ".workspace/smoke").exists())
        self.assertEqual("", self.git(self.repos["web"], "branch", "--list", "worktree/*"))
        # Symlink ancestor in repo path is rejected with actionable guidance.
        symlink_parent = self.root / "symlink-root"
        symlink_parent.symlink_to(self.root / "backend", target_is_directory=True)
        other_root = self.root / "symlink-check-root"
        other_root.mkdir()
        rejected = self.cli("init", "--repo", str(symlink_parent), cwd=other_root)
        self.refused(rejected)
        self.assertIn("symlink", rejected.stderr)
        self.assertIn("realpath", rejected.stderr)
        self.ok(self.cli("init", "--repo", str(self.repos["api"]), cwd=other_root))

    def test_replaced_worktree_diagnoses_without_repo_selector(self):
        # Git registrations let status diagnose a replaced checkout, while writes stay refused.
        self.ok(self.init())
        ws = self.create("api")
        tree = ws / "worktree"
        notes = (ws / "NOTES.md").read_bytes()
        rogue = self.root / "unregistered repo"
        rogue.mkdir()
        self.git(rogue, "init", "-b", "dev")
        self.git(rogue, "config", "user.name", "Rogue")
        self.git(rogue, "config", "user.email", "rogue@example.invalid")
        self.commit(rogue, "README.md", "rogue\n")

        tree.rename(self.root / "parked checkout")
        for kind in ("standalone_repo", "unregistered_worktree", "symlinked_dotgit"):
            with self.subTest(kind=kind):
                if tree.exists():
                    shutil.rmtree(tree)
                if kind == "standalone_repo":
                    tree.mkdir()
                    self.git(tree, "init", "-b", "other")
                elif kind == "unregistered_worktree":
                    self.git(rogue, "worktree", "add", "--detach", str(tree), "dev")
                else:
                    tree.mkdir()
                    (tree / ".git").symlink_to(self.repos["api"] / ".git")
                diag = self.payload("status", "--workspace-name", "smoke", code=1)["workspace"]
                self.assertEqual("api", diag["repo"])
                self.assertIsNone(diag["dirty"])
                self.assertIn("different repository", " ".join(diag["problems"]))
                self.refused(self.cli("release", "--workspace-name", "smoke"))
                self.assertEqual(notes, (ws / "NOTES.md").read_bytes())
                self.assertEqual(self.bases["api"], self.head(self.repos["api"], self.branch()))
                if kind == "unregistered_worktree":
                    self.git(rogue, "worktree", "remove", "--force", str(tree))


if __name__ == "__main__":
    unittest.main()
