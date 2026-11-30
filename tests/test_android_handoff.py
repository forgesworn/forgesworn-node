import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).parent / "mixed-call"))
from android_handoff import default_network, handoff


def connectivity(active):
    return f"""Active default network: {active}
  NetworkAgentInfo{{network{{100}} handle{{4329}} ni{{MOBILE[HSPA] CONNECTED extra: test}}
  NetworkAgentInfo{{network{{101}} handle{{4371}} ni{{WIFI CONNECTED extra: }}
"""


class AndroidHandoffTest(unittest.TestCase):
    def test_only_the_selected_network_counts(self):
        self.assertEqual(default_network(connectivity(100)), ("100", "MOBILE"))
        self.assertEqual(default_network(connectivity(101)), ("101", "WIFI"))
        self.assertIsNone(default_network(connectivity(102)))
        self.assertIsNone(default_network(connectivity("none")))

    def test_switch_confirms_selection_and_process_continuity(self):
        for target, before, after, toggle in [("MOBILE", 101, 100, "disable"), ("WIFI", 100, 101, "enable")]:
            with self.subTest(target=target):
                adb = Mock(side_effect=["42", connectivity(before), "", connectivity(after), connectivity(after), "42"])
                result = handoff(adb, target)
                self.assertEqual(result["to"], target)
                self.assertTrue(result["defaultNetworkChanged"])
                adb.assert_any_call("shell", "svc", "wifi", toggle)
                self.assertGreaterEqual(result["observedAt"], result["requestedAt"])

    def test_rejects_missing_baseline_and_app_restart(self):
        with self.assertRaisesRegex(RuntimeError, "before the handoff"):
            handoff(Mock(side_effect=["42", connectivity(100)]), "MOBILE")
        with self.assertRaisesRegex(RuntimeError, "restarted"):
            handoff(Mock(side_effect=["42", connectivity(101), "", connectivity(100), connectivity(100), "43"]), "MOBILE")
