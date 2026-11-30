"""Regression checks for packaged client selection and release drift."""
from contextlib import redirect_stdout
from dataclasses import asdict, replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import runpy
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

    def test_room_reports_selected_speaker_before_the_trial_starts(self):
        for selected, grpc, skip, scenario, expected, diagnostic in (
            ("framework", True, False, "ordinary", "emulator-grpc-stream-audio", "enabled"),
            ("framework", True, True, "handoff", "emulator-grpc-stream-audio", "skipped"),
            ("framework", False, False, "handoff", "emulator-screenrecord", None),
            ("wav", False, False, "ordinary", "virtual-speaker-wav", None),
            ("wav", False, False, "rotation", None, None),
        ):
            with self.subTest(selected=selected, grpc=grpc, skip=skip, scenario=scenario):
                output = StringIO()
                args = SimpleNamespace(kithmoot=MIXED, relay=MIXED / "emulator.sh", local_emulator=True, two_rooms=False, host_gpu=grpc,
                                       android_input=selected, grpc_speaker=grpc, skip_console_diagnostic=skip)
                with (redirect_stdout(output),
                      patch.object(fixture, "file_digest", side_effect=RuntimeError("stop after manifest")),
                      self.assertRaisesRegex(RuntimeError, "stop after manifest")):
                    fixture.run_room(args, None, None, scenario, "test-revision", None)
                manifest = json.loads(output.getvalue())
                self.assertEqual(manifest["emulatorGpuRequested"], "host" if grpc else "swiftshader_indirect")
                self.assertEqual(manifest["virtualSpeakerSource"], expected)
                self.assertEqual(manifest.get("consoleSpeakerDiagnostic"), diagnostic)

    def test_host_gpu_needs_local_avd_and_its_observed_hardware_renderer(self):
        result = subprocess.run([sys.executable, "-B", str(MIXED / "fixture.py"), "--host-gpu", "--m4", "unused",
                                 "--kithmoot", ".", "--relay", "."], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--host-gpu requires --local-emulator", result.stderr)
        valid = "GLES: Google (Apple), Android Emulator OpenGL ES Translator (Apple M4 Pro), OpenGL ES 3.0 (4.1 Metal)"
        self.assertEqual(fixture.gpu_receipt(valid)["gpu"], "Apple M4 Pro")
        self.assertTrue(fixture.gpu_receipt(valid)["metalReported"])
        self.assertTrue(fixture.gpu_receipt("GLES: Google (Apple), ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version), OpenGL ES 3.0")["passed"])
        for renderer in ("SwiftShader Device", "llvmpipe", "Software Renderer Apple M4", "lavapipe", "Adreno"):
            row = valid.replace("Translator (Apple M4 Pro)", "Translator (" + renderer + ")")
            self.assertFalse(fixture.gpu_receipt(row)["passed"])
        for invalid in ("", "GLES: Apple M4, Unknown GPU, OpenGL ES 3.0 (Apple M4)",
                        valid + "\nGLES: Android, Another GPU, OpenGL ES 3.0"):
            self.assertFalse(fixture.gpu_receipt(invalid)["passed"])
        with patch.object(subprocess, "run", return_value=SimpleNamespace(stdout="different-avd\n")) as adb:
            with self.assertRaisesRegex(RuntimeError, "owned AVD"):
                fixture.verify_host_gpu("/sdk/adb", "emulator-5594", "fsn-mixed-0123456789ab")
            self.assertEqual(adb.call_count, 1)

    def test_console_diagnostic_can_only_be_omitted_with_grpc_speaker(self):
        result = subprocess.run([sys.executable, "-B", str(MIXED / "fixture.py"), "--local-emulator", "--handoff-only",
                                 "--android-input", "framework", "--skip-console-diagnostic", "--kithmoot", ".",
                                 "--relay", "."], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--skip-console-diagnostic requires --grpc-speaker", result.stderr)

    def test_summary_keeps_readiness_bounds_and_speaker_provenance_without_a_recording(self):
        summarise = runpy.run_path(str(MIXED / "summarise-outages.py"))["summary"]
        with TemporaryDirectory() as directory:
            log = Path(directory) / "trial.log"
            speaker = "emulator-grpc-stream-audio"
            readiness = {"dockerStartRequestedAtMs": 8000, "dockerStartCompletedAtMs": 8050,
                         "earliestPossibleReadyAtMs": 8000, "readyProbeStartedAtMs": 8050,
                         "observedReadyAtMs": 8060, "readinessBoundMs": 60}
            log.write_text("\n".join(map(json.dumps, [
                {"stage": "fixture-room", "androidInput": "framework", "virtualSpeakerSource": speaker,
                 "consoleSpeakerDiagnostic": "skipped"},
                {"stage": "android-input-speech", "virtualSpeakerSource": speaker, "consoleSpeakerDiagnostic": "skipped"},
                {"stage": "first-cut/listener-readiness", "elapsedMs": 8060, **readiness},
                {"stage": "first-cut/restored", "interruptionMs": 8060, "interruptionBoundsMs": [8000, 8060]},
            ])))
            result = summarise(log)
            self.assertEqual(result["desktopListenerReadiness"], readiness)
            self.assertEqual(result["interruptionBoundsMs"], [8000, 8060])
            self.assertEqual(result["virtualSpeakerSource"], speaker)
            self.assertEqual(result["consoleSpeakerDiagnostic"], "skipped")
            self.assertEqual(result["androidInput"]["source"]["virtualSpeakerSource"], speaker)
            self.assertEqual(result["androidInput"]["source"]["consoleSpeakerDiagnostic"], "skipped")
            self.assertIsNone(result["nativeSpeakerTransport"])


class AndroidReleaseTests(unittest.TestCase):
    def setUp(self):
        from android_release import AndroidRelease, DEFAULT_RELEASE, RELEASES
        self.release = AndroidRelease.read(RELEASES / (DEFAULT_RELEASE + ".json"))

    def test_local_record_cannot_override_the_trusted_signer_or_app(self):
        from android_release import AndroidRelease
        with TemporaryDirectory() as directory:
            path = Path(directory, "candidate.json")
            for changed in ({"signer_sha256": "0" * 64}, {"application_id": "dev.other.app"}):
                path.write_text(json.dumps(dict(asdict(self.release), **changed)))
                with self.assertRaisesRegex(ValueError, "published KithMoot"):
                    AndroidRelease.read(path)

    def test_rejects_an_apk_with_wrong_signer_or_manifest(self):
        import android_release
        signature = f"Signer #1 certificate SHA-256 digest: {self.release.signer_sha256}\n"
        manifest = (f"package: name='{self.release.application_id}' versionCode='{self.release.version_code}' "
                    f"versionName='{self.release.version}'\n")
        with patch.object(android_release, "build_tools", return_value=Path("/tools")):
            for signatures, badging, message in (
                (signature.replace(self.release.signer_sha256, "0" * 64), manifest, "signing certificate"),
                (signature + signature.replace("#1", "#2"), manifest, "signing certificate"),
                (signature, manifest.replace(self.release.version, "0.0.0"), "application ID or version"),
                (signature, manifest.replace(str(self.release.version_code), "1"), "application ID or version"),
                (signature, manifest.replace(self.release.application_id, "dev.other.app"), "application ID or version"),
                (signature, manifest + "application-debuggable\n", "non-debuggable"),
            ):
                with self.subTest(message=message), patch.object(subprocess, "check_output", side_effect=[signatures, badging]):
                    with self.assertRaisesRegex(ValueError, message):
                        android_release.verify_apk(Path("candidate.apk"), self.release)

    def test_framework_input_requires_an_isolated_audio_scenario(self):
        for scenario in ([], ["--two-rooms"], ["--rotation-only"]):
            result = subprocess.run([sys.executable, "-B", str(MIXED / "fixture.py"), "--android-input", "framework",
                                     "--kithmoot", ".", "--relay", ".", *scenario], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("--android-input framework requires", result.stderr)

    def test_local_emulator_excludes_remote_and_browser_only_modes(self):
        for options, message in [
            (["--m4", "unused", "--local-emulator"], "not allowed with argument"),
            (["--two-rooms", "--local-emulator"], "uses browser clients only"),
        ]:
            result = subprocess.run([sys.executable, "-B", str(MIXED / "fixture.py"), "--kithmoot", ".",
                                     "--relay", ".", *options], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(message, result.stderr)

    def test_android_candidate_requires_local_apk(self):
        result = subprocess.run([sys.executable, "-B", str(MIXED / "fixture.py"), "--android-candidate", "local.json",
                                 "--m4", "unused", "--kithmoot", ".", "--relay", "."], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--android-candidate requires --apk", result.stderr)
