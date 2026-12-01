import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from proxmox_mqtt.bridge import MQTTBridge


class LXCPowerTests(unittest.TestCase):
    def setUp(self):
        self.client_patch = patch("proxmox_mqtt.bridge.mqtt.Client")
        self.client = self.client_patch.start().return_value
        self.addCleanup(self.client_patch.stop)
        self.root_patch = patch("proxmox_mqtt.bridge.os.geteuid", return_value=0)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.collector = Mock()
        self.collector.guest_filesystems.return_value = []
        self.collector.guest_status.return_value = {"status": "running", "cpu": 0}
        self.cfg = {
            "mqtt": {"host": "localhost"},
            "node": "test",
            "guests": [
                {"vmid": 106, "type": "lxc", "name": "Steam"},
                {"vmid": 102, "type": "lxc", "name": "Plex"},
                {"vmid": 103, "type": "qemu", "name": "HA"},
            ],
            "lxc_power": [106],
            "enabled": {
                name: False for name in (
                    "zfs", "storage", "temperatures", "fans", "network",
                    "disk_io", "disks", "gpus", "updates",
                )
            },
        }
        self.bridge = MQTTBridge(self.cfg, self.collector)
        self.topic = "proxmox/test/lxc/106/power/set"

    def send(self, payload=b"OFF", retain=False, topic=None):
        self.bridge._on_message(
            self.client, None,
            SimpleNamespace(topic=topic or self.topic, payload=payload, retain=retain),
        )

    def result(self):
        calls = [
            call for call in self.client.publish.call_args_list
            if call.args[0] == "proxmox/test/lxc/106/power/result"
        ]
        return json.loads(calls[-1].args[1])

    def test_discovery_is_opt_in_and_uses_observed_state(self):
        self.bridge._publish_discovery()
        switches = {
            call.args[0]: json.loads(call.args[1])
            for call in self.client.publish.call_args_list
            if "/switch/" in call.args[0] and call.args[1]
        }
        self.assertEqual(list(switches), ["homeassistant/switch/pve_test_lxc_106_power/config"])
        config = next(iter(switches.values()))
        self.assertEqual(config["command_topic"], self.topic)
        self.assertEqual(config["state_topic"], "proxmox/test/lxc/106/state")
        self.assertEqual(config["state_on"], "running")
        self.assertEqual(config["state_off"], "stopped")
        self.assertFalse(config["optimistic"])
        self.assertFalse(config["retain"])
        self.assertEqual(config["device"]["identifiers"], ["proxmox_test_lxc_106"])

    def test_reconnect_subscribes_only_to_allowed_container(self):
        for _ in range(2):
            self.bridge._on_connect(self.client, None, None, SimpleNamespace(is_failure=False), None)
        topics = [call.args[0] for call in self.client.subscribe.call_args_list]
        self.assertEqual(topics.count(self.topic), 2)
        self.assertNotIn("proxmox/test/lxc/102/power/set", topics)

    @patch("proxmox_mqtt.bridge.subprocess.run")
    def test_commands_are_queued_and_start_and_shutdown_are_verified(self, run):
        for payload, before, after, action in (
            (b"OFF", "running", "stopped", "shutdown"),
            (b"ON", "stopped", "running", "start"),
        ):
            with self.subTest(payload=payload):
                run.reset_mock()
                self.collector.guest_status.side_effect = [
                    {"status": before}, {"status": after},
                ]
                self.send(payload)
                run.assert_not_called()
                self.bridge.process_commands()
                run.assert_called_once_with(
                    ["/usr/bin/systemctl", "start", f"proxmox-mqtt-lxc-{action}@106.service"],
                    check=True, capture_output=True, text=True, timeout=100,
                )
                self.assertEqual(self.result(), {"success": True, "error": None})
                self.client.publish.assert_any_call(
                    "proxmox/test/lxc/106/state", json.dumps({"status": after}), qos=1,
                )

    @patch("proxmox_mqtt.bridge.subprocess.run")
    def test_repeated_satisfied_command_does_not_restart_container(self, run):
        self.send(b"ON")
        self.bridge.process_commands()
        run.assert_not_called()
        self.assertTrue(self.result()["success"])

    @patch("proxmox_mqtt.bridge.subprocess.run")
    def test_unsafe_messages_and_unlisted_guests_never_execute(self, run):
        for payload, retained in ((b"OFF", True), (b"stop", False), (b"\xff", False)):
            self.send(payload, retained)
            self.assertFalse(self.result()["success"])
        self.send(topic="proxmox/test/lxc/102/power/set")
        self.bridge.process_commands()
        run.assert_not_called()

    @patch("proxmox_mqtt.bridge.subprocess.run")
    def test_failures_are_reported_without_claiming_success(self, run):
        for error in (
            subprocess.CalledProcessError(1, ["systemctl"], stderr="shutdown failed"),
            subprocess.TimeoutExpired(["systemctl"], 100),
            FileNotFoundError("systemctl"),
        ):
            with self.subTest(error=error):
                run.side_effect = error
                self.send()
                self.bridge.process_commands()
                self.assertFalse(self.result()["success"])
                self.assertTrue(self.result()["error"])
        run.side_effect = None
        self.send()
        self.bridge.process_commands()
        self.assertFalse(self.result()["success"])
        self.assertIn("did not reach stopped", self.result()["error"])

    def test_unmonitored_container_and_full_queue_are_reported(self):
        self.bridge.guests = []
        self.send()
        self.bridge.process_commands()
        self.assertIn("not a monitored guest", self.result()["error"])
        for _ in range(17):
            self.send()
        self.assertIn("queue is full", self.result()["error"])

    def test_invalid_configuration_fails_explicitly(self):
        for value in (None, "106", [True], [99], ["106;reboot"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                MQTTBridge({**self.cfg, "lxc_power": value}, self.collector)


if __name__ == "__main__":
    unittest.main()
