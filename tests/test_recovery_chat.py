import contextlib
import io
import itertools
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from time import time_ns
from unittest.mock import patch


MIXED = Path(__file__).resolve().parent / "mixed-call"
DESKTOP = "qa-chat-00000000-0000-4000-8000-000000000001"
KEEPER = "qa-chat-00000000-0000-4000-8000-000000000002"
REPLY = "qa-chat-00000000-0000-4000-8000-000000000003"


class RecoveryChatTests(unittest.TestCase):
    def test_android_reuses_the_observed_composer_and_checks_send_and_return_afresh(self):
        screens = iter([
            f'<node text="{DESKTOP}"/><node text="{KEEPER}"/>'
            '<node class="android.widget.EditText" bounds="[0,0][20,20]" enabled="true"/>',
            '<node text="Send" bounds="[20,20][40,40]" enabled="true"/>',
            '<node text="Return" bounds="[40,40][60,60]" enabled="true"/>',
        ])

        def adb(command, **kwargs):
            args = command[3:]
            if args == ["emu", "avd", "name"]:
                return "test-avd\n"
            if args[:2] == ["exec-out", "cat"]:
                return "<hierarchy>" + next(screens) + "</hierarchy>"
            return ""

        args = [str(MIXED / "android.py"), "recovery-chat", "handoff-wifi", str(time_ns() // 1_000_000),
                DESKTOP, KEEPER, REPLY]
        output = io.StringIO()
        with (
            patch.dict("os.environ", {"CALL_LAB": "/test", "CALL_SERIAL": "test-serial", "CALL_AVD": "test-avd"}),
            patch("subprocess.check_output", side_effect=adb) as shell,
            patch("sys.argv", args),
            contextlib.redirect_stdout(output),
        ):
            runpy.run_path(str(MIXED / "android.py"))
        commands = [call.args[0][3:] for call in shell.call_args_list]
        self.assertEqual(sum(call[:3] == ["shell", "uiautomator", "dump"] for call in commands), 3)
        self.assertEqual([call for call in commands if call[:2] == ["shell", "input"]], [
            ["shell", "input", "tap", "10", "10"], ["shell", "input", "text", REPLY],
            ["shell", "input", "tap", "30", "30"], ["shell", "input", "tap", "50", "50"],
        ])
        actions = [json.loads(line) for line in output.getvalue().splitlines() if '"androidRecoveryChatAction"' in line]
        self.assertEqual([(row["action"], row["result"]) for row in actions], [
            ("read-receipts", "pass"), ("focus-input", "pass"), ("fill", "pass"),
            ("submit", "pass"), ("return-to-call", "pass"),
        ])

    def test_android_retains_a_read_receipt_and_replies_after_missing_the_other(self):
        def node(value="", class_name="android.widget.TextView"):
            return f'<node text="{value}" class="{class_name}" bounds="[0,0][20,20]" enabled="true"/>'

        composer = node(KEEPER, "android.widget.EditText")
        screens = iter([node(DESKTOP) + composer, composer, composer, composer, node("Send"), node("Return")])

        def adb(command, **kwargs):
            args = command[3:]
            if args == ["emu", "avd", "name"]:
                return "test-avd\n"
            if args[:2] == ["exec-out", "cat"]:
                return "<hierarchy>" + next(screens) + "</hierarchy>"
            return ""

        args = [str(MIXED / "android.py"), "recovery-chat", "first-cut", str(time_ns() // 1_000_000 - 1000),
                DESKTOP, KEEPER, REPLY]
        output = io.StringIO()
        with (
            patch.dict("os.environ", {"CALL_LAB": "/test", "CALL_SERIAL": "test-serial", "CALL_AVD": "test-avd"}),
            patch("subprocess.check_output", side_effect=adb) as shell,
            patch("time.monotonic", side_effect=itertools.count(step=10)),
            patch("sys.argv", args),
            contextlib.redirect_stdout(output),
            self.assertRaisesRegex(RuntimeError, "checkpoint incomplete"),
        ):
            runpy.run_path(str(MIXED / "android.py"))
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        receipts = {row["messageId"]: row for row in events if "androidRecoveryChatReceipt" in row}
        self.assertEqual(receipts[DESKTOP]["result"], "observed")
        self.assertGreaterEqual(receipts[DESKTOP]["firstObservedAfterReferenceMs"], 1000)
        self.assertEqual(receipts[KEEPER]["result"], "not-observed")
        self.assertIsNone(receipts[KEEPER]["firstObservedAfterReferenceMs"])
        actions = [(row["action"], row["result"]) for row in events if "androidRecoveryChatAction" in row]
        self.assertEqual(actions, [
            ("read-receipts", "timeout"), ("focus-input", "pass"), ("fill", "pass"),
            ("submit", "pass"), ("return-to-call", "pass"),
        ])
        self.assertTrue(any(call.args[0][-4:] == ["shell", "input", "text", REPLY] for call in shell.call_args_list))

    def test_summary_retains_new_probe_records_and_remains_compatible_with_old_logs(self):
        summary = runpy.run_path(str(MIXED / "summarise-outages.py"))["summary"]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "trial.log"
            legacy = [{"stage": "first-cut/chat", "result": "shortfall", "desktopChat": True, "keeperChat": False},
                      {"androidRecoveryChat": "first-cut", "received": 1}]
            path.write_text("\n".join(map(json.dumps, legacy)))
            old = summary(path)
            self.assertEqual(old["recoveryChat"], {})
            self.assertEqual(old["chatSenderChecks"], {"desktopChat": True, "keeperChat": False})
            self.assertEqual(old["androidChatMessages"], 1)

            detail = {"probes": [{"messageId": KEEPER, "sender": "keeper", "actions": [{"action": "submit", "result": "pass"}],
                                  "recipients": [{"recipient": "android", "result": "not-observed",
                                                  "firstObservedAfterReferenceMs": None}]}], "androidActions": []}
            with path.open("a") as log:
                log.write("\n" + json.dumps({"stage": "first-cut/chat-probes", **detail}))
            self.assertEqual(summary(path)["recoveryChat"], {"first-cut": detail})

    def test_candidate_summary_identifies_the_exact_inputs_and_preserves_a_failed_endpoint(self):
        summary = runpy.run_path(str(MIXED / "summarise-outages.py"))["summary"]
        events = [
            {"stage": "fixture-room", "driverRevision": "candidate-commit"},
            {"stage": "candidate-desktop", "version": "0.1.199", "archiveSha256": "desktop-digest"},
            {"stage": "candidate-web", "sha256": "web-digest"},
            {"stage": "first-cut/receiver-media", "androidOutput": {"virtualSpeaker": {
                "source": "emulator-grpc-stream-audio", "paths": {}, "transport": {"passed": False}}}},
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "trial.log"
            path.write_text("\n".join(map(json.dumps, events)))
            result = summary(path)
        self.assertEqual((result["clientSelection"], result["desktopWeb"], result["driverRevision"]),
                         ("candidate", "0.1.199", "candidate-commit"))
        self.assertEqual((result["sha256"]["desktopZip"], result["sha256"]["webTree"]),
                         ("desktop-digest", "web-digest"))
        self.assertFalse(result["nativeSpeakerTransport"]["passed"])
