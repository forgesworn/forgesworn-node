import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent / "mixed-call"))
from android_handoff import default_network, egress_bytes, handoff, interface_snapshot, prepare_counters, prepare_radios, withdraw_mobile


def connectivity(active):
    return f"""Active default network: {active}
  NetworkAgentInfo{{network{{100}} handle{{4329}} ni{{MOBILE[HSPA] CONNECTED extra: test}}
  NetworkAgentInfo{{network{{101}} handle{{4371}} ni{{WIFI CONNECTED extra: }}
"""


class AndroidHandoffTest(unittest.TestCase):
    def test_call_starts_on_wifi_with_mobile_available(self):
        initial = connectivity(101)
        ready = initial.replace("extra: test}", "extra: test} InterfaceName: eth0").replace(
            "extra: }", "extra: } InterfaceName: wlan0")
        # Link properties can lag the connected standby network, and Android
        # can describe the same agent more than once in the snapshot.
        repeated = ready + ready.splitlines()[1] + "\n"
        adb = Mock(side_effect=["", "", "", initial, "", initial, repeated,
                                "package:dev.forgesworn.kithmoot uid:10191"] + [""] * 5)
        with patch("android_handoff.sleep"):
            observed = prepare_radios(adb)
        adb.assert_any_call("shell", "settings", "put", "global", "mobile_data_always_on", "1")
        adb.assert_any_call("shell", "svc", "data", "enable")
        self.assertIn("MOBILE connected=2", observed)
        self.assertEqual(adb.call_args_list[-1].args[-1], "FSN_QA_HANDOFF")

    def test_ambiguous_unconnected_or_missing_interfaces_cannot_install_counters(self):
        ready = connectivity(101).replace("extra: test}", "extra: test} InterfaceName: eth0").replace(
            "extra: }", "extra: } InterfaceName: wlan0")
        duplicate = ready.splitlines()[1]
        devices, _ = interface_snapshot(ready + duplicate.replace("CONNECTED", "DISCONNECTED").replace("eth0", "eth3"))
        self.assertEqual(devices, {"WIFI": "wlan0", "MOBILE": "eth0"})
        for invalid in [ready + duplicate.replace("eth0", "eth1"), ready.replace("eth0", "wlan0"),
                        ready.replace("eth0", "null"), ready.replace("eth0", "eth+"),
                        ready.replace("MOBILE[HSPA] CONNECTED", "MOBILE[HSPA] CONNECTING"),
                        ready.replace("Active default network: 101", "Active default network: 100")]:
            with self.subTest(invalid=invalid):
                self.assertIsNone(interface_snapshot(invalid)[0])
        adb = Mock(side_effect=["", "", "", ready, "", ready.replace("eth0", "null")])
        with patch("android_handoff.monotonic", side_effect=[0, 1, 2, 3, 40]), patch("android_handoff.sleep"):
            with self.assertRaisesRegex(RuntimeError, "MOBILE connected=1 missing=1") as error:
                prepare_radios(adb)
        self.assertNotIn("extra:", str(error.exception))
        self.assertFalse(any("iptables" in call.args for call in adb.call_args_list))

    def test_egress_counts_are_scoped_to_the_test_app_and_edge(self):
        adb = Mock(side_effect=["package:dev.forgesworn.kithmoot uid:10191"] + [""] * 5)
        prepare_counters(adb, {"WIFI": "wlan0", "MOBILE": "eth0"})
        adb.assert_called_with("shell", "iptables", "-I", "FSN_QA_OUTPUT", "-p", "tcp", "-d", "10.0.2.2",
                               "--dport", "19443", "-m", "owner", "--uid-owner", "10191", "-j", "FSN_QA_HANDOFF")
        rules = ('[7:700] -A FSN_QA_HANDOFF -o wlan0 -m comment --comment "WIFI" -j RETURN\n'
                 '[9:900] -A FSN_QA_HANDOFF -o eth0 -m comment --comment MOBILE -j RETURN\n'
                 '[0:0] -A FSN_QA_HANDOFF -m comment --comment OTHER -j RETURN')
        self.assertEqual(egress_bytes(Mock(return_value=rules)), {"WIFI": 700, "MOBILE": 900, "OTHER": 0})
        with self.assertRaisesRegex(RuntimeError, "counters"):
            egress_bytes(Mock(return_value=rules.splitlines()[0]))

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

    def test_final_wifi_check_waits_for_mobile_to_disconnect(self):
        before = connectivity(101)
        wifi_only = "\n".join(line for line in before.splitlines() if "ni{MOBILE" not in line)
        adb = Mock(side_effect=[before, "42", "", before, wifi_only])
        change = withdraw_mobile(adb, "101", 42)
        self.assertGreaterEqual(change["observedAt"], change["requestedAt"])
        self.assertEqual(change["processId"], 42)
        adb.assert_any_call("shell", "svc", "data", "disable")
        self.assertEqual(adb.call_count, 5)
