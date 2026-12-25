"""Offline integration tests with disposable repositories and synthetic jobs."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import yaml

from runguard.checks import matches, relative
from runguard.cli import parse
from runguard.git import Block, git


class Units(unittest.TestCase):
    def test_relative(self):
        for path in ("../a", "/a", "a/../b", "./a", ""):
            with self.assertRaises(Block):
                relative(path)

    def test_recursive(self):
        self.assertTrue(matches("job.py", ["**/*.py"]))
        self.assertTrue(matches("lib/job.py", ["**/*.py"]))
        self.assertFalse(matches("job.sh", ["**/*.py"]))

    def test_cli(self):
        self.assertEqual(parse(["run", "job", "--", "/bin/echo", "-n"]).command,
                         ["/bin/echo", "-n"])


class Deployment(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "origin"
        self.root = self.base / "service"
        self.config = self.base / "projects.yaml"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "test@example.invalid")
        self.src = self.repo / "app"
        self.src.mkdir()
        (self.src / "job.py").write_text("open('ran', 'w').close()\n")
        (self.repo / "settings.yaml").write_text("meta: {version: '1.0'}\nlimit: 3\n")
        self.sha = self.commit()
        shutil.copytree(self.src, self.root)
        self.settings = self.root / "params.yaml"
        shutil.copyfile(self.repo / "settings.yaml", self.settings)
        self.policy = dict(repository="demo", runtime=str(self.root), source="app",
                           version=dict(file="params.yaml", field="meta.version"),
                           map_config={"params.yaml": "settings.yaml"},
                           commands=[[sys.executable, "job.py"]], exclude=["logs/**"],
                           deny_env=["DEMO_OVERRIDE"])
        self.data = dict(repositories=dict(demo=dict(url=str(self.repo))),
                         projects=dict(job=self.policy))
        self.write()

    def commit(self):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "fixture")
        return git(self.repo, "rev-parse", "HEAD").decode().strip()

    def write(self):
        self.config.write_text(yaml.safe_dump(self.data))

    def cli(self, *args, code=0, env=None):
        result = subprocess.run(
            [sys.executable, "-m", "runguard.cli", "-c", str(self.config), "--json", *args],
            text=True, capture_output=True, env={**os.environ, **(env or {})})
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def approve(self):
        return self.cli("approve", "job", self.sha)[0]

    def test_missing_baseline(self):
        self.cli("run", "job", code=2)
        self.assertFalse((self.root / "ran").exists())

    def test_times_and_successful_exec(self):
        row = self.approve()
        for group in ("config", "code"):
            self.assertTrue(row[f"github_{group}_time"])
            self.assertTrue(row[f"local_{group}_mtime"])
        self.assertEqual(row["local_version"], "1.0")
        self.cli("run", "job", "--", sys.executable, "job.py")
        self.assertTrue((self.root / "ran").exists())

    def test_metadata_only(self):
        self.approve()
        os.utime(self.settings, (1, 1))
        self.cli("check", "--all")

    def test_drift_same_mtime_prevents_exec(self):
        self.approve()
        old = self.settings.stat().st_mtime
        self.settings.write_text("meta: {version: '1.0'}\nlimit: 9\nsecret: example-secret\n")
        os.utime(self.settings, (old, old))
        row = self.cli("run", "job", code=2)[0]
        self.assertEqual(row["changes"], {"params.yaml": "modified"})
        self.assertFalse((self.root / "ran").exists())
        self.assertNotIn("example-secret", (self.base / ".runguard/audit.jsonl").read_text())

    def test_bad_approval(self):
        (self.root / "job.py").write_text("print('changed')")
        self.cli("approve", "job", self.sha, code=2)
        self.assertFalse((self.base / ".runguard/job.json").exists())

    def test_untracked_and_deleted(self):
        self.approve()
        (self.root / "job.py").unlink()
        (self.root / "extra.py").touch()
        row = self.cli("diff", "job", code=2)[0]
        self.assertEqual(row["changes"], {"job.py": "missing", "extra.py": "added"})

    def test_symlink(self):
        self.approve()
        self.settings.unlink()
        self.settings.symlink_to(self.repo / "settings.yaml")
        self.cli("check", code=2)

    def test_pending_does_not_block(self):
        self.approve()
        (self.repo / "settings.yaml").write_text("meta: {version: '1.1'}\n")
        latest = self.commit()
        row = self.cli("status")[0]
        self.assertEqual((row["status"], row["github_version"]), ("PENDING", "1.1"))
        shutil.copyfile(self.repo / "settings.yaml", self.settings)
        self.cli("check", code=2)
        self.cli("approve", "job", latest)
        self.assertEqual(self.cli("check")[0]["status"], "OK")

    def test_unrelated_commit(self):
        self.approve()
        (self.repo / "notes.md").touch()
        self.commit()
        self.assertEqual(self.cli("check")[0]["status"], "OK")

    def test_unmerged_commit(self):
        git(self.repo, "checkout", "-qb", "feature")
        (self.repo / "notes.md").touch()
        self.cli("approve", "job", self.commit(), code=2)

    def test_offline_expiry(self):
        self.approve()
        shutil.rmtree(self.repo)
        self.assertTrue(self.cli("check")[0]["cached"])
        self.cli("--offline", "approve", "job", self.sha, code=2)
        stamp = next(self.base.glob(".runguard/*/verified.json"))
        data = json.loads(stamp.read_text())
        data["time"] = int(time.time()) - 86401
        stamp.write_text(json.dumps(data))
        self.cli("--offline", "run", "job", code=2)

    def test_disallow_override(self):
        self.approve()
        self.cli("run", "job", env={"DEMO_OVERRIDE": "x"}, code=2)
        self.cli("run", "job", "--", sys.executable, "job.py", "--config", "other", code=2)
        self.assertFalse((self.root / "ran").exists())

    def test_multi_project(self):
        self.data["projects"]["second"] = dict(self.policy)
        self.write()
        self.approve()
        rows = self.cli("check", "--all", code=2)
        self.assertEqual([r["status"] for r in rows], ["OK", "BLOCKED"])
        self.cli("approve", "second", self.sha)
        rows = self.cli("status")
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(self.cli("history", "job")), 3)

    def test_policy_change(self):
        self.approve()
        self.policy["exclude"].append("job.py")
        self.write()
        self.cli("check", code=2)

    def test_excluded_runtime_files(self):
        self.approve()
        (self.root / "logs").mkdir()
        (self.root / "logs/generated.py").touch()
        self.cli("check")

    def test_checkout_mode(self):
        self.policy.update(runtime=str(self.repo), source=".", map_config={},
                           config=["settings.yaml"], commands=[[sys.executable, "app/job.py"]],
                           version=dict(file="settings.yaml", field="meta.version"))
        self.write()
        self.approve()
        (self.src / "job.py").write_text("pass")
        self.cli("run", "job", code=2)

    def test_initialize_and_add(self):
        self.config.unlink()
        self.cli("init")
        self.cli("init", code=2)
        args = ["add", "sample", "--runtime", str(self.root), "--url", str(self.repo),
                "--source", "app"]
        self.cli(*args)
        self.cli(*args, code=2)
        self.cli("approve", "sample", self.sha)
        self.cli("run", "sample", code=2)

    def test_bad_remote_and_wrong_pin(self):
        self.cli("approve", "job", "HEAD", code=2)
        self.data["repositories"]["demo"]["url"] = "https://example.invalid/fake/repo"
        self.write()
        self.cli("approve", "job", self.sha, code=2)

    def test_invalid_version_is_redacted(self):
        self.approve()
        self.settings.write_text("meta: {version: [bad-secret")
        row = self.cli("check", code=2)[0]
        self.assertNotIn("bad-secret", json.dumps(row))

    def test_command_status_propagation(self):
        self.policy["commands"] = [["/bin/false"]]
        self.write()
        self.approve()
        self.cli("run", "job", code=1)

    def test_deployed_at(self):
        self.cli("approve", "job", self.sha, "--deployed-at", "invalid", code=2)
        when = "2024-05-01T12:03:59+08:00"
        self.cli("approve", "job", self.sha, "--deployed-at", when)
        self.assertEqual(self.cli("check")[0]["deployed_at"], when)

    def test_rollback_requires_explicit_approval(self):
        self.approve()
        (self.src / "job.py").write_text("pass")
        version = self.commit()
        shutil.copyfile(self.src / "job.py", self.root / "job.py")
        self.cli("approve", "job", version)
        (self.root / "job.py").write_text("open('ran', 'w').close()\n")
        self.cli("run", "job", code=2)
        self.approve()

    def test_duplicate_and_unknown_policy_keys(self):
        self.config.write_text(self.config.read_text() + "\nprojects: {}\n")
        self.cli("check", code=2)
        self.policy["configs"] = ["*.yaml"]
        self.write()
        self.cli("check", code=2)
