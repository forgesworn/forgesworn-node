"""Regression checks for packaged client selection and release drift."""
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import subprocess
import unittest
from unittest.mock import patch
import sys

MIXED = Path(__file__).resolve().parent / "mixed-call"
sys.path.insert(0, str(MIXED))
import fixture
import shipped_web
from client_release import published_releases


class ClientReleaseTests(unittest.TestCase):
    def setUp(self):
        self.release = published_releases()["0.1.195"]

    def test_default_is_the_highest_verified_version_and_older_pins_remain_selectable(self):
        with TemporaryDirectory() as directory, patch("client_release.RELEASES", Path(directory)):
            for version in ("1.0.9", "1.0.10", "0.9.20"):
                data = asdict(replace(self.release, version=version))
                (Path(directory) / (version + ".json")).write_text(json.dumps(data))
            records = published_releases()
            self.assertEqual(next(reversed(records)), "1.0.10")
            self.assertEqual(records["0.9.20"].tag, "v0.9.20")

    def test_candidate_cannot_silently_fetch_public_packages(self):
        result = subprocess.run([sys.executable, "-B", str(MIXED / "fixture.py"), "--candidate-release", "local.json",
                                 "--m4", "unused", "--kithmoot", ".", "--relay", "."], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("requires both --desktop-zip and --shipped-web", result.stderr)

    def test_staged_files_require_worker_and_complete_tree(self):
        with TemporaryDirectory() as directory:
            site = Path(directory)
            (site / "sw.js").write_text("worker")
            (site / "index.html").write_text("page")
            count, tree = fixture.web_fingerprint(site)
            record = replace(self.release, web_files=count, web_sha256=tree, worker_sha256=sha256(b"worker").hexdigest())
            fixture.verify_web(site, record, "candidate")
            with self.assertRaisesRegex(ValueError, "sw.js"):
                fixture.verify_web(site, replace(record, worker_sha256="0" * 64), "candidate")
            (site / "index.html").write_text("changed")
            with self.assertRaisesRegex(ValueError, "web tree"):
                fixture.verify_web(site, record, "candidate")

    def test_public_version_drift_stops_before_fetching_other_files(self):
        with TemporaryDirectory() as directory, patch.object(shipped_web, "public_file", return_value=b"changed") as fetch:
            with self.assertRaisesRegex(ValueError, "service worker differs"):
                shipped_web.stage_web(Path(directory), MIXED, self.release)
            fetch.assert_called_once_with("sw.js")

    def test_candidate_uses_full_commit_and_published_tag_must_match(self):
        args = SimpleNamespace(kithmoot=MIXED, candidate_release=None)
        with patch.object(fixture.subprocess, "check_output", return_value="0" * 40) as git:
            with self.assertRaisesRegex(ValueError, "driver revision"):
                fixture.driver_revision(args, self.release)
            self.assertEqual(git.call_args.args[0][-1], self.release.tag + "^{commit}")
            args.candidate_release = Path("local.json")
            git.return_value = self.release.driver_commit
            self.assertEqual(fixture.driver_revision(args, self.release), self.release.driver_commit)
            self.assertEqual(git.call_args.args[0][-1], self.release.driver_commit + "^{commit}")
