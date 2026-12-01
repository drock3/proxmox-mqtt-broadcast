import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from proxmox_mqtt.bridge import MQTTBridge


class GuestDiscoveryTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("proxmox_mqtt.bridge.mqtt.Client")
        self.client = patcher.start().return_value
        self.addCleanup(patcher.stop)
        self.collector = Mock()
        self.collector.guest_filesystems.return_value = [{"mountpoint": "/"}, {"mountpoint": "/data/media"}]
        self.bridge = MQTTBridge({
            "mqtt": {"host": "localhost"},
            "node": "pve",
            "guests": [
                {"vmid": 102, "type": "lxc", "name": "plex (102)"},
                {"vmid": 103, "type": "qemu", "name": "haos-16.2 (103)"},
            ],
            "enabled": {name: False for name in (
                "zfs", "storage", "temperatures", "fans", "network",
                "disk_io", "disks", "gpus", "updates",
            )},
        }, self.collector)

    def discovered(self):
        configs = {}
        for call in self.client.publish.call_args_list:
            if call.args[0].endswith("/config") and call.args[1]:
                config = json.loads(call.args[1])
                configs[config["unique_id"]] = config
        return configs

    def test_guest_entity_ids_follow_name_vmid_metric(self):
        self.bridge._publish_discovery()
        ids = {uid: c.get("default_entity_id") for uid, c in self.discovered().items()}
        self.assertEqual(ids["pve_pve_lxc_102_cpu"], "sensor.plex_102_cpu_usage")
        self.assertEqual(ids["pve_pve_lxc_102_status"], "sensor.plex_102_status")
        self.assertEqual(ids["pve_pve_lxc_102_fs_root_avail"], "sensor.plex_102_disk_free")
        self.assertEqual(ids["pve_pve_lxc_102_fs_data_media_used_pct"], "sensor.plex_102_disk_usage_data_media")
        self.assertEqual(ids["pve_pve_qemu_103_mem_used"], "sensor.haos_16_2_103_memory_used")

    def test_stopped_guest_keeps_last_known_disk_entities(self):
        self.bridge._publish_discovery()
        self.collector.guest_filesystems.return_value = []
        self.client.publish.reset_mock()
        self.bridge._publish_discovery()
        self.assertIn("pve_pve_lxc_102_fs_data_media_avail", self.discovered())
        cleared = [c.args[0] for c in self.client.publish.call_args_list if c.args[1] == ""]
        self.assertFalse([t for t in cleared if "_fs_" in t])

    def test_sweep_clears_only_retained_configs_of_deleted_guests(self):
        def replay(topic, retain=True, payload=b"{}"):
            self.bridge._on_message(self.client, None, SimpleNamespace(topic=topic, payload=payload, retain=retain))

        replay("homeassistant/sensor/pve_pve_lxc_105_cpu/config")
        replay("homeassistant/sensor/pve_pve_lxc_102_cpu/config")
        replay("homeassistant/sensor/pve_pve_lxc_106_activity/config", retain=False)
        replay("homeassistant/sensor/pve_pve_lxc_107_cpu/config", payload=b"")
        replay("homeassistant/sensor/pve_other_lxc_105_cpu/config")
        replay("homeassistant/sensor/scale_weight/config")
        self.client.publish.assert_called_once_with(
            "homeassistant/sensor/pve_pve_lxc_105_cpu/config", "", qos=1, retain=True,
        )


if __name__ == "__main__":
    unittest.main()
