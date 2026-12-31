"""ChangeMind v1.0.4 tests: GitHub connector validation, DB, Kotlin,
commit parsing, API, and live-watch logic. Stdlib unittest + FastAPI
TestClient (skipped cleanly if FastAPI is not installed).
"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from changemind.config import Settings
from changemind.db import Database
from changemind.github_repos import (RepoError, RepoRef, _clear_stale_locks,
                                     _remove_cache_tree,
                                     clone_args, clone_or_update,
                                     commit_changed_files, current_branch,
                                     parse_github_url, recent_commits)
from changemind.kotlin_parser import parse_kotlin
from changemind.watch import WatchManager

SAMPLE = ROOT / "sample_project" / "CampusHub"


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(cwd), *args],
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


def make_android_repo(path: Path) -> Path:
    """A tiny real Android-style git repo created by the test itself."""
    (path / "app/src/main/java/com/demo").mkdir(parents=True)
    (path / "app/src/main/res/layout").mkdir(parents=True)
    (path / "app/src/test/java/com/demo").mkdir(parents=True)
    (path / "app/src/main/java/com/demo/LoginActivity.java").write_text(
        "package com.demo;\nimport android.os.Bundle;\n"
        "public class LoginActivity extends AppCompatActivity {\n"
        "  AuthRepository repo;\n"
        "  void onCreate(Bundle b) { setContentView(R.layout.activity_login); }\n"
        "  void attemptLogin() { repo.login(); }\n}\n", encoding="utf-8")
    (path / "app/src/main/java/com/demo/AuthRepository.java").write_text(
        "package com.demo;\npublic class AuthRepository {\n"
        "  SessionManager session;\n  void login() { session.save(); }\n}\n",
        encoding="utf-8")
    (path / "app/src/main/java/com/demo/SessionManager.java").write_text(
        "package com.demo;\npublic class SessionManager { void save() {} }\n",
        encoding="utf-8")
    (path / "app/src/main/res/layout/activity_login.xml").write_text(
        '<LinearLayout xmlns:android="http://schemas.android.com/apk/res/android"'
        ' android:layout_width="match_parent" android:layout_height="match_parent">'
        '<EditText android:id="@+id/email_input" android:layout_width="match_parent"'
        ' android:layout_height="wrap_content"/></LinearLayout>\n', encoding="utf-8")
    (path / "app/src/test/java/com/demo/LoginActivityTest.java").write_text(
        "package com.demo;\npublic class LoginActivityTest {\n"
        "  LoginActivity activity;\n}\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main", str(path)],
                   capture_output=True, timeout=60, check=True)
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "ChangeMind Test")
    git(path, "add", "-A")
    git(path, "commit", "-m", "Initial Android app")
    return path


class UrlValidationTest(unittest.TestCase):
    def test_accepts_public_github_urls(self):
        for url in ("https://github.com/Saad9231/agrismart",
                    "https://github.com/Saad9231/agrismart.git",
                    "https://www.github.com/owner/repo-name_1.0/"):
            ref = parse_github_url(url)
            self.assertTrue(ref.clone_url.startswith("https://github.com/"))
            self.assertTrue(ref.clone_url.endswith(".git"))

    def test_rejects_unsafe_or_unsupported_urls(self):
        bad = [
            "http://github.com/owner/repo",                 # not https
            "https://evil.example.com/owner/repo",          # other host
            "https://github.com.evil.com/owner/repo",       # lookalike host
            "file:///etc/passwd",                           # file scheme
            "git@github.com:owner/repo.git",                # ssh form
            "https://user:pass@github.com/owner/repo",      # credentials
            "https://github.com:8443/owner/repo",           # port
            "https://github.com/owner/repo/tree/main",      # extra path
            "https://github.com/owner",                     # missing repo
            "https://github.com/owner/repo?x=1",            # query
            "https://github.com/../repo",                   # traversal-ish
            "", "not a url",
        ]
        for url in bad:
            with self.assertRaises(RepoError, msg=url):
                parse_github_url(url)


class CloneHooksHardeningTest(unittest.TestCase):
    """Regression: `-c core.hooksPath=/dev/null` on `git clone` is
    rejected by newer Git for Windows clone protection ("fatal: active
    `core.hooksPath` found in the local repository config"). Clone must
    use --no-checkout and harden hooks in the clone config afterwards.
    """

    def test_clone_args_have_no_hookspath_and_no_checkout(self):
        settings = Settings(data_dir=Path("data"))
        args = clone_args("https://github.com/o/r.git", Path("dest"), settings)
        self.assertIn("--no-checkout", args)
        self.assertIn("protocol.ext.allow=never", args)
        self.assertFalse(any("core.hooksPath" in a for a in args), args)
        self.assertFalse(any("GIT_CLONE_PROTECTION_ACTIVE" in a for a in args))

    def test_clone_and_update_from_bare_remote_harden_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = make_android_repo(tmp / "source")
            remote = tmp / "remote.git"
            subprocess.run(["git", "clone", "--bare", str(source), str(remote)],
                           capture_output=True, timeout=60, check=True)
            settings = Settings(data_dir=tmp / "data")
            ref = parse_github_url("https://github.com/owner/repo")
            # Point the (validated) clone URL at the local bare remote;
            # production URLs still only come from parse_github_url.
            with mock.patch.object(
                    RepoRef, "clone_url",
                    new_callable=mock.PropertyMock,
                    return_value=str(remote)):
                dest = clone_or_update(ref, settings)
                # --no-checkout clone still ends up checked out on the
                # default branch with working-tree files present.
                self.assertEqual(current_branch(dest, settings), "main")
                login = dest / "app/src/main/java/com/demo/LoginActivity.java"
                self.assertTrue(login.is_file())
                self.assertEqual(
                    git(dest, "config", "--get", "core.hooksPath"),
                    os.devnull)

                # Update path: new commit on the remote + a tampered
                # hooksPath in the cached clone must be re-hardened
                # before fetch/checkout, and the update must land.
                login_src = source / "app/src/main/java/com/demo/LoginActivity.java"
                login_src.write_text(login_src.read_text() + "\n// v2\n")
                git(source, "add", "-A")
                git(source, "commit", "-m", "Login v2")
                git(source, "push", str(remote), "main")
                git(dest, "config", "core.hooksPath", str(tmp / "evil-hooks"))
                dest2 = clone_or_update(ref, settings)
                self.assertEqual(dest2, dest)
                self.assertIn("// v2", login.read_text())
                self.assertEqual(current_branch(dest, settings), "main")
                self.assertEqual(
                    git(dest, "config", "--get", "core.hooksPath"),
                    os.devnull)


class StaleLockRecoveryTest(unittest.TestCase):
    """Regression: a stale .git/shallow.lock (interrupted clone, or a
    data folder copied mid-operation) made every cached-clone update
    fail with "Unable to create '.../shallow.lock': File exists".
    Update must clear stale locks inside the managed cache clone,
    retry, and re-clone fresh if the cache is corrupt — without ever
    touching files outside the cache clone.
    """

    def _bare_remote(self, tmp: Path):
        source = make_android_repo(tmp / "source")
        remote = tmp / "remote.git"
        subprocess.run(["git", "clone", "--bare", str(source), str(remote)],
                       capture_output=True, timeout=60, check=True)
        settings = Settings(data_dir=tmp / "data")
        ref = parse_github_url("https://github.com/owner/repo")
        patcher = mock.patch.object(
            RepoRef, "clone_url", new_callable=mock.PropertyMock,
            return_value=str(remote))
        return source, settings, ref, patcher

    def test_stale_locks_cleaned_and_update_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source, settings, ref, patcher = self._bare_remote(tmp)
            with patcher:
                dest = clone_or_update(ref, settings)
                # Plant the stale locks an interrupted clone leaves,
                # including the exact shallow.lock from the bug report.
                locks = [dest / ".git" / name for name in
                         ("shallow.lock", "index.lock", "config.lock",
                          "packed-refs.lock")]
                locks.append(dest / ".git/refs/remotes/origin/main.lock")
                for lock in locks:
                    lock.parent.mkdir(parents=True, exist_ok=True)
                    lock.write_text("stale", encoding="utf-8")
                keep = dest / "keep.lock"          # outside .git: untouched
                keep.write_text("keep", encoding="utf-8")
                # New commit upstream so the update has real work to do.
                login_src = source / "app/src/main/java/com/demo/LoginActivity.java"
                login_src.write_text(login_src.read_text() + "\n// v2\n")
                git(source, "add", "-A")
                git(source, "commit", "-m", "Login v2")
                git(source, "push", str(tmp / "remote.git"), "main")

                dest2 = clone_or_update(ref, settings)
                self.assertEqual(dest2, dest)
                for lock in locks:
                    self.assertFalse(lock.exists(), lock)
                self.assertTrue(keep.is_file())
                login = dest / "app/src/main/java/com/demo/LoginActivity.java"
                self.assertIn("// v2", login.read_text())
                self.assertEqual(
                    git(dest, "config", "--get", "core.hooksPath"),
                    os.devnull)

    def test_lock_cleanup_never_touches_outside_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            settings = Settings(data_dir=tmp / "data")
            settings.ensure_dirs()
            # A user project outside data/repos with its own stale lock.
            user_project = tmp / "my-project"
            (user_project / ".git").mkdir(parents=True)
            lock = user_project / ".git" / "shallow.lock"
            lock.write_text("mine", encoding="utf-8")
            self.assertEqual(_clear_stale_locks(user_project, settings), 0)
            self.assertTrue(lock.is_file())
            # The repos dir itself is not a cache clone either.
            self.assertEqual(
                _clear_stale_locks(settings.repos_dir, settings), 0)

    def test_corrupt_cache_falls_back_to_fresh_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source, settings, ref, patcher = self._bare_remote(tmp)
            with patcher:
                dest = clone_or_update(ref, settings)
                # Corrupt the cache beyond lock recovery.
                (dest / ".git" / "config").write_text(
                    "[core\nnot valid config", encoding="utf-8")
                dest2 = clone_or_update(ref, settings)
                self.assertEqual(dest2, dest)
                login = dest / "app/src/main/java/com/demo/LoginActivity.java"
                self.assertTrue(login.is_file())
                self.assertEqual(current_branch(dest, settings), "main")
                self.assertEqual(
                    git(dest, "config", "--get", "core.hooksPath"),
                    os.devnull)


class LeftoverCacheFolderTest(unittest.TestCase):
    """Regression: reconnecting failed with "fatal: destination path
    '.../data/repos/Saad9231__agrismart' already exists and is not an
    empty directory" when a leftover cache folder (junk without .git,
    corrupt .git, or read-only .git pack files that Windows refuses to
    delete) survived cleanup. Connect must clear the leftover folder
    completely — or clone into a fresh sibling if it cannot — instead
    of failing, and never touch anything outside the managed cache.
    """

    def _bare_remote(self, tmp: Path):
        source = make_android_repo(tmp / "source")
        remote = tmp / "remote.git"
        subprocess.run(["git", "clone", "--bare", str(source), str(remote)],
                       capture_output=True, timeout=60, check=True)
        settings = Settings(data_dir=tmp / "data")
        settings.ensure_dirs()
        ref = parse_github_url("https://github.com/owner/repo")
        patcher = mock.patch.object(
            RepoRef, "clone_url", new_callable=mock.PropertyMock,
            return_value=str(remote))
        return settings, ref, patcher

    def _assert_cloned(self, dest: Path, settings):
        login = dest / "app/src/main/java/com/demo/LoginActivity.java"
        self.assertTrue(login.is_file(), dest)
        self.assertEqual(current_branch(dest, settings), "main")
        self.assertEqual(
            git(dest, "config", "--get", "core.hooksPath"), os.devnull)

    def test_leftover_junk_folder_without_git_is_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            settings, ref, patcher = self._bare_remote(tmp)
            dest = settings.repos_dir / "owner__repo"
            dest.mkdir(parents=True)
            (dest / "junk.txt").write_text("leftover", encoding="utf-8")
            with patcher:
                out = clone_or_update(ref, settings)
            self.assertEqual(out, dest)
            self.assertFalse((dest / "junk.txt").exists())
            self._assert_cloned(dest, settings)

    def test_leftover_corrupt_git_folder_is_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            settings, ref, patcher = self._bare_remote(tmp)
            dest = settings.repos_dir / "owner__repo"
            (dest / ".git").mkdir(parents=True)
            (dest / ".git" / "config").write_text(
                "[core\nnot valid config", encoding="utf-8")
            (dest / "junk.txt").write_text("leftover", encoding="utf-8")
            with patcher:
                out = clone_or_update(ref, settings)
            self.assertEqual(out, dest)
            self.assertFalse((dest / "junk.txt").exists())
            self._assert_cloned(dest, settings)

    def test_leftover_readonly_pack_files_are_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            settings, ref, patcher = self._bare_remote(tmp)
            dest = settings.repos_dir / "owner__repo"
            pack_dir = dest / ".git" / "objects" / "pack"
            pack_dir.mkdir(parents=True)
            pack = pack_dir / "pack-deadbeef.pack"
            pack.write_text("pack", encoding="utf-8")
            pack.chmod(0o444)
            pack_dir.chmod(0o555)
            (dest / "junk.txt").write_text("leftover", encoding="utf-8")
            try:
                with patcher:
                    out = clone_or_update(ref, settings)
            finally:
                # If anything readonly survived, unblock tmp cleanup.
                for path in (pack_dir, pack):
                    try:
                        path.chmod(0o755)
                    except OSError:
                        pass
            self.assertEqual(out, dest)
            self.assertFalse((dest / "junk.txt").exists())
            self._assert_cloned(dest, settings)

    def test_undeletable_leftover_falls_back_to_sibling_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            settings, ref, patcher = self._bare_remote(tmp)
            dest = settings.repos_dir / "owner__repo"
            dest.mkdir(parents=True)
            (dest / "junk.txt").write_text("locked", encoding="utf-8")
            real_remove = _remove_cache_tree

            def refuse_original(path, settings_):
                if Path(path).name == "owner__repo":
                    return False   # e.g. a file held open on Windows
                return real_remove(path, settings_)

            with patcher, mock.patch(
                    "changemind.github_repos._remove_cache_tree",
                    side_effect=refuse_original):
                out = clone_or_update(ref, settings)
            self.assertEqual(out, settings.repos_dir / "owner__repo__2")
            self._assert_cloned(out, settings)
            # The undeletable leftover is left exactly as it was.
            self.assertEqual(
                (dest / "junk.txt").read_text(encoding="utf-8"), "locked")

    def test_cache_removal_never_touches_outside_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            settings = Settings(data_dir=tmp / "data")
            settings.ensure_dirs()
            user_project = tmp / "my-project"
            user_project.mkdir()
            keep = user_project / "keep.txt"
            keep.write_text("mine", encoding="utf-8")
            self.assertFalse(_remove_cache_tree(user_project, settings))
            self.assertTrue(keep.is_file())
            self.assertFalse(
                _remove_cache_tree(settings.repos_dir, settings))
            self.assertTrue(settings.repos_dir.is_dir())


class KotlinParserTest(unittest.TestCase):
    def test_compose_and_activity_signals(self):
        content = (
            "package com.demo.ui\n"
            "import androidx.compose.runtime.Composable\n"
            "import com.demo.data.AuthRepository\n"
            "class LoginActivity : ComponentActivity() {\n"
            "  private val repo = AuthRepository()\n"
            "  override fun onCreate() { setContentView(R.layout.activity_login) }\n"
            "  fun openHome() { startActivity(Intent(this, MainActivity::class.java)) }\n"
            "}\n"
            "@Composable fun LoginScreen(viewModel: LoginViewModel) {}\n")
        node = parse_kotlin("ui/LoginActivity.kt", content)
        self.assertEqual(node.language, "kotlin")
        self.assertEqual(node.kind, "activity")
        self.assertIn("LoginActivity", node.class_names)
        self.assertIn("AuthRepository", node.referenced_types)
        self.assertIn("activity_login", node.layout_refs)
        self.assertIn("MainActivity", node.intent_targets)
        self.assertTrue(node.is_compose)
        self.assertIn("LoginScreen", node.methods)


class DatabaseTest(unittest.TestCase):
    def test_repo_and_analysis_crud(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "test.db")
            repo = db.upsert_repo("owner", "repo", "https://github.com/owner/repo",
                                  "https://github.com/owner/repo.git",
                                  str(Path(tmp) / "clone"), "main", "main", "abc123")
            self.assertEqual(db.get_repo(repo["id"])["repo"], "repo")
            updated = db.update_repo_state(repo["id"], watch_enabled=1,
                                           watch_interval_s=15)
            self.assertEqual(updated["watch_enabled"], 1)
            self.assertEqual(updated["watch_interval_s"], 15)
            report = {"summary": {"affected_files": 3}, "affected": []}
            aid = db.save_analysis(report, repo_id=repo["id"], source="github",
                                   repo_full_name="owner/repo", branch="main",
                                   commit_sha="abc123", commit_message="init")
            self.assertEqual(db.list_analyses(repo_id=repo["id"])[0]["id"], aid)
            self.assertEqual(db.get_analysis(aid)["report"]["summary"]
                             ["affected_files"], 3)
            self.assertTrue(db.delete_analysis(aid))
            self.assertTrue(db.delete_repo(repo["id"]))
            self.assertIsNone(db.get_repo(repo["id"]))


class GitCommitParsingTest(unittest.TestCase):
    def test_root_second_and_merge_commits(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(data_dir=Path(tmp) / "data")
            repo = make_android_repo(Path(tmp) / "app")
            root_sha = git(repo, "rev-parse", "HEAD")
            root_changed = commit_changed_files(repo, settings, root_sha)
            self.assertGreaterEqual(len(root_changed), 5)

            login = repo / "app/src/main/java/com/demo/LoginActivity.java"
            login.write_text(login.read_text() + "\n// session fix\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-m", "Fix login session handling")
            second_sha = git(repo, "rev-parse", "HEAD")
            changed = commit_changed_files(repo, settings, second_sha)
            self.assertEqual([c["path"] for c in changed],
                             ["app/src/main/java/com/demo/LoginActivity.java"])

            git(repo, "checkout", "-b", "feature")
            (repo / "FEATURE.txt").write_text("feature\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-m", "Add feature note")
            git(repo, "checkout", "main")
            git(repo, "merge", "--no-ff", "feature", "-m", "Merge feature")
            merge_sha = git(repo, "rev-parse", "HEAD")
            merge_changed = commit_changed_files(repo, settings, merge_sha)
            self.assertIn("FEATURE.txt", [c["path"] for c in merge_changed])

            commits = recent_commits(repo, settings, branch=None, limit=10)
            # recent_commits with branch=None reads HEAD of the clone; in this
            # fixture HEAD is main. (API always passes an explicit branch
            # backed by origin/<branch> in cached clones.)
            self.assertGreaterEqual(len(commits), 3)
            self.assertEqual(commits[0]["message"], "Merge feature")


class WatchLogicTest(unittest.TestCase):
    def test_head_change_triggers_callback_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "test.db")
            repo = db.upsert_repo("owner", "repo", "https://github.com/owner/repo",
                                  "https://github.com/owner/repo.git",
                                  str(Path(tmp) / "clone"), "main", "main",
                                  "aaaa1111")
            db.update_repo_state(repo["id"], watch_enabled=1,
                                 last_seen_sha="aaaa1111")
            repo = db.get_repo(repo["id"])
            heads = iter(["aaaa1111", "bbbb2222", "bbbb2222"])
            calls = []
            manager = WatchManager(
                db, ls_remote_fn=lambda url, branch: next(heads),
                on_new_commit=lambda r, sha: calls.append(sha) or 42)
            self.assertFalse(manager.check_repo(repo)["changed"])
            result = manager.check_repo(db.get_repo(repo["id"]))
            self.assertTrue(result["changed"])
            self.assertEqual(result["analysis_id"], 42)
            self.assertEqual(calls, ["bbbb2222"])
            self.assertEqual(db.get_repo(repo["id"])["last_seen_sha"], "bbbb2222")
            self.assertFalse(manager.check_repo(db.get_repo(repo["id"]))["changed"])

    def test_ls_remote_error_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "test.db")
            repo = db.upsert_repo("o", "r", "https://github.com/o/r",
                                  "https://github.com/o/r.git",
                                  str(Path(tmp) / "c"), "main", "main", "aaaa")
            def boom(url, branch):
                raise RuntimeError("network down")
            manager = WatchManager(db, ls_remote_fn=boom,
                                   on_new_commit=lambda r, s: 1)
            result = manager.check_repo(repo)
            self.assertFalse(result["changed"])
            self.assertIn("network down", result["error"])


try:
    from fastapi.testclient import TestClient
    from changemind import api as api_mod
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


@unittest.skipUnless(HAS_FASTAPI, "FastAPI not installed")
class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        api_mod.reset_state_for_tests(Path(cls.tmp.name) / "data")
        cls.client = TestClient(api_mod.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.tmp.cleanup()

    def test_health_config_dashboard(self):
        self.assertEqual(self.client.get("/api/health").json()["status"], "ok")
        config = self.client.get("/api/config").json()
        self.assertEqual(config["example_repo_url"],
                         "https://github.com/Saad9231/agrismart")
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Connect &amp; Analyze", page.text)
        self.assertIn("Impact Graph", page.text)

    def test_connect_rejects_non_github_url(self):
        for url in ("https://evil.example.com/o/r", "file:///etc/passwd",
                    "https://github.com/owner/repo/tree/main"):
            res = self.client.post("/api/repos/connect", json={"url": url})
            self.assertIn(res.status_code, (400, 404), url)
            self.assertIn("detail", res.json())

    def test_local_analysis_history_roundtrip(self):
        res = self.client.post("/api/analyze/local", json={
            "project_path": str(SAMPLE), "changed_files": ["LoginActivity.java"]})
        self.assertEqual(res.status_code, 200, res.text)
        report = res.json()
        self.assertGreater(report["summary"]["affected_files"], 5)
        self.assertIn("graph", report)
        self.assertTrue(report["prioritized_tests"][0]["gradle_command"]
                        .startswith("./gradlew"))
        aid = report["analysis_id"]
        history = self.client.get("/api/analyses").json()["analyses"]
        self.assertTrue(any(a["id"] == aid for a in history))
        fetched = self.client.get(f"/api/analyses/{aid}").json()
        self.assertEqual(fetched["report"]["summary"]["files_scanned"],
                         report["summary"]["files_scanned"])
        self.assertEqual(self.client.delete(f"/api/analyses/{aid}")
                         .status_code, 200)

    def _register_temp_repo(self, tmp: str, owner: str, name: str):
        repo_path = make_android_repo(Path(tmp) / name)
        head = git(repo_path, "rev-parse", "HEAD")
        repo = api_mod.get_db().upsert_repo(
            owner, name, f"https://github.com/{owner}/{name}",
            f"https://github.com/{owner}/{name}.git", str(repo_path),
            "main", "main", head)
        return repo_path, repo

    def test_empty_diff_commit_returns_empty_report(self):
        # Regression: a commit that changed no files (e.g. a merge commit
        # with an empty first-parent diff) used to return HTTP 500
        # (ValueError: No changed files given).
        with tempfile.TemporaryDirectory() as tmp:
            repo_path, repo = self._register_temp_repo(
                tmp, "empty-diff-owner", "empty-diff-repo")
            git(repo_path, "commit", "--allow-empty", "-m", "Empty commit")
            empty_sha = git(repo_path, "rev-parse", "HEAD")
            res = self.client.post(
                f"/api/repos/{repo['id']}/analyze",
                json={"commit_sha": empty_sha})
            self.assertEqual(res.status_code, 200, res.text)
            report = res.json()
            self.assertTrue(report["empty_diff"])
            self.assertIn("changed no files (empty diff)", report["message"])
            self.assertEqual(report["changed_files"], [])
            self.assertEqual(report["affected"], [])
            self.assertEqual(report["prioritized_tests"], [])
            self.assertEqual(report["graph"], {"nodes": [], "edges": []})
            summary = report["summary"]
            for key in ("files_scanned", "graph_edges", "affected_files",
                        "total_affected_files", "high_risk", "medium_risk",
                        "low_risk", "tests_to_run_first"):
                self.assertEqual(summary[key], 0, key)
            self.assertEqual(report["commit"]["changed_files_detail"], [])
            self.assertIn("analysis_id", report)

    def test_custom_empty_changed_files_returns_400(self):
        with tempfile.TemporaryDirectory() as tmp:
            _repo_path, repo = self._register_temp_repo(
                tmp, "custom-empty-owner", "custom-empty-repo")
            res = self.client.post(
                f"/api/repos/{repo['id']}/analyze",
                json={"changed_files": []})
            self.assertEqual(res.status_code, 400, res.text)
            self.assertIn("at least one file", res.json()["detail"])
            local = self.client.post("/api/analyze/local", json={
                "project_path": str(SAMPLE), "changed_files": []})
            self.assertEqual(local.status_code, 400, local.text)
            self.assertIn("at least one file", local.json()["detail"])

    def test_sample_report_labelled(self):
        report = self.client.get("/api/sample-report").json()
        self.assertTrue(report["sample"])
        self.assertIn("offline demo", report["sample_note"])


if __name__ == "__main__":
    unittest.main()
