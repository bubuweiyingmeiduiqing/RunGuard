import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_guard
from runguard.notify import notify


class Release(unittest.TestCase):
    setUp = test_guard.Deployment.setUp
    cli = test_guard.Deployment.cli
    commit = test_guard.Deployment.commit
    write = test_guard.Deployment.write

    def managed(self, sha):
        self.policy.update(receipt_file="state/receipt.json", optional_config=["overrides.yaml"])
        self.write()
        self.receipt = self.root / "state/receipt.json"
        self.receipt.parent.mkdir(exist_ok=True)
        self.receipt.write_text(json.dumps(dict(
            app="job", branch="origin/main", deployed_at="2025-01-01T01:00:00+00:00", commit=sha)))

    def test_fresh_tip_only(self):
        self.managed(self.sha)
        self.cli("approve", "job", self.sha, code=2)
        self.cli("release", "job", self.sha)
        self.cli("--offline", "release", "job", self.sha, code=2)
        (self.repo / "other").touch()
        head = self.commit()
        self.cli("release", "job", self.sha, code=2)
        self.cli("release", "job", head, code=2)
        self.managed(head)
        self.cli("run", "job", code=2)
        self.assertFalse((self.root / "ran").exists())
        self.cli("release", "job", head)
        self.cli("run", "job")

    def test_local_override_and_forged_receipt(self):
        self.managed(self.sha)
        self.cli("release", "job", self.sha)
        (self.root / "overrides.yaml").write_text("x: true")
        self.cli("run", "job", code=2)
        self.cli("release", "job", self.sha, code=2)
        (self.root / "overrides.yaml").unlink()
        self.managed("a" * 40)
        self.cli("run", "job", code=2)
        self.assertFalse((self.root / "ran").exists())

    def test_failed_release_preserves_pin(self):
        self.managed(self.sha)
        self.cli("release", "job", self.sha)
        (self.src / "job.py").write_text("pass")
        head = self.commit()
        self.managed(head)
        self.cli("release", "job", head, code=2)
        self.assertEqual(json.loads((self.base / ".runguard/job.json").read_bytes())["commit"],
                         self.sha)
        self.cli("check", code=2)

    def test_token_permissions(self):
        self.managed(self.sha)
        token = self.base / "pushplus.tokens"
        token.write_text("synthetic")
        token.chmod(0o644)
        self.assertEqual(self.cli("run", "job", code=2)[0]["pushplus"], "unsafe-token-file")


class Push(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / ".runguard"
        self.home.mkdir()
        token = self.home.parent / "pushplus.tokens"
        token.write_text("fake1,fake2")
        token.chmod(0o600)
        self.event = dict(project="test", action="run", status="BLOCKED",
                          checked_at="now", changes={"sensitive-file": "modified"})

    @patch("runguard.notify.send", side_effect=[False, True, True])
    def test_delivery_and_redaction(self, send):
        self.assertEqual(notify(self.home, self.event), "accepted")
        self.assertNotIn("sensitive-file", send.call_args.args[-1])
        self.assertEqual(notify(self.home, self.event), "deduplicated")
        notify(self.home, dict(self.event, status="OK"))
        self.assertEqual(notify(self.home, self.event), "accepted")
        self.assertEqual(send.call_count, 3)

    @patch("runguard.notify.send", side_effect=TimeoutError)
    def test_retry_after_failure(self, send):
        for _ in range(2):
            self.assertEqual(notify(self.home, self.event), "failed")
        self.assertEqual(send.call_count, 4)
