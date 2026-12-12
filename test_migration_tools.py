import json
import unittest
from unittest.mock import patch

from proxmox_mqtt.__main__ import parse_args
from proxmox_mqtt.purge import component, is_node_topic, purge_node
from proxmox_mqtt.tools.ha import pve_entities
from proxmox_mqtt.tools.relink import make_plan, pair, parse_map, rewrite


class PairingTests(unittest.TestCase):
    def test_pairs_by_suffix_and_reports_the_rest(self):
        old = {
            "pve_old_cpu": "sensor.proxmox_old_cpu_usage",
            "pve_old_lxc_102_cpu": "sensor.plex_102_cpu",
            "pve_old_gpu_nvidia_0_power": "sensor.gpu_power",
            "pve_other_cpu": "sensor.other_cpu",
        }
        new = {"pve_new_cpu": "sensor.proxmox_new_cpu_usage", "pve_new_lxc_102_cpu": "sensor.plex_102_cpu"}
        paired, unmatched = pair(old, new, "old", "new")
        self.assertEqual(paired, {
            "sensor.proxmox_old_cpu_usage": "sensor.proxmox_new_cpu_usage",
            "sensor.plex_102_cpu": "sensor.plex_102_cpu",
        })
        self.assertEqual(unmatched, {"sensor.gpu_power": "pve_old_gpu_nvidia_0_power"})

    def test_registry_ignores_deleted_and_other_platforms(self):
        registry = {"data": {
            "entities": [
                {"platform": "mqtt", "unique_id": "pve_a_cpu", "entity_id": "sensor.a"},
                {"platform": "mqtt", "unique_id": "pve_b_cpu", "entity_id": "sensor.b"},
                {"platform": "hue", "unique_id": "pve_a_x", "entity_id": "light.x"},
                {"platform": "mqtt", "unique_id": 7, "entity_id": "sensor.n"},
            ],
            "deleted_entities": [{"platform": "mqtt", "unique_id": "pve_a_old", "entity_id": "sensor.old"}],
        }}
        self.assertEqual(set(pve_entities(registry)), {"pve_a_cpu", "pve_b_cpu"})
        self.assertEqual(pve_entities(registry, "a"), {"pve_a_cpu": "sensor.a"})


class RewriteTests(unittest.TestCase):
    def test_whole_tokens_only(self):
        text = "sensor.disk_x_temp sensor.disk_x_temp_2 binary_sensor.disk_x_temp {{ states.sensor.disk_x_temp.state }}"
        result, hits = rewrite(text, {"sensor.disk_x_temp": "sensor.new"})
        self.assertEqual(
            result, "sensor.new sensor.disk_x_temp_2 binary_sensor.disk_x_temp {{ states.sensor.new.state }}")
        self.assertEqual(hits["sensor.disk_x_temp"], 2)

    def test_swaps_do_not_chain(self):
        result, _ = rewrite("sensor.a sensor.b", {"sensor.a": "sensor.b", "sensor.b": "sensor.a"})
        self.assertEqual(result, "sensor.b sensor.a")

    def test_empty_mapping_changes_nothing(self):
        self.assertEqual(rewrite("sensor.a", {}), ("sensor.a", {}))

    def test_plan_lists_changes_and_unmatched(self):
        files = {"a.yaml": "x: sensor.old\ny: sensor.gone\n", ".storage/core.config_entries": '{"e": "sensor.old"}'}

        class FakeHA:
            def path(self, name): return "/config"
            def run(self, command, stdin): return "\n".join(f"./{f}" for f in files)
            def read(self, name): return files[name].encode()

        changes, missing = make_plan(FakeHA(), {"sensor.old": "sensor.new"}, {"sensor.gone": "uid"})
        self.assertEqual(changes["a.yaml"][0], "x: sensor.new\ny: sensor.gone\n")
        self.assertEqual(json.loads(changes[".storage/core.config_entries"][0]), {"e": "sensor.new"})
        self.assertEqual(missing, {"sensor.gone": {"a.yaml": 1}})

    def test_map_argument(self):
        self.assertEqual(parse_map("sensor.a=sensor.b"), ("sensor.a", "sensor.b"))
        with self.assertRaises(Exception):
            parse_map("sensor.a")


class PurgeTests(unittest.TestCase):
    def test_topic_filter(self):
        def match(topic):
            return is_node_topic(topic, "old", "proxmox", "homeassistant")

        self.assertTrue(match("homeassistant/sensor/pve_old_cpu/config"))
        self.assertTrue(match("proxmox/old/lxc/102/state"))
        for topic in (
            "homeassistant/sensor/pve_older_cpu/config",
            "homeassistant/sensor/pve_new_cpu/config",
            "homeassistant/sensor/zigbee_old/config",
            "homeassistant/sensor/node/pve_old_cpu/config",
            "proxmox/older/state",
            "proxmox/availability",
        ):
            self.assertFalse(match(topic), topic)

    def test_component(self):
        self.assertEqual(component("homeassistant/switch/pve_old_x/config", "homeassistant"), "switch")
        self.assertEqual(component("proxmox/old/state", "homeassistant"), "state")

    def test_refuses_current_node_without_connecting(self):
        with patch("proxmox_mqtt.purge.make_client") as client, self.assertRaises(SystemExit):
            purge_node({"node": "old", "mqtt": {"host": "x"}}, "old")
        client.assert_not_called()

    def test_rejects_wildcards(self):
        with patch("proxmox_mqtt.purge.make_client") as client, self.assertRaises(SystemExit):
            purge_node({"node": "new", "mqtt": {"host": "x"}}, "#")
        client.assert_not_called()

    def test_arguments(self):
        self.assertEqual(parse_args([]).config, "/etc/proxmox-mqtt/config.yaml")
        self.assertEqual(parse_args(["--purge-node", "old", "c.yaml"]).config, "c.yaml")


if __name__ == "__main__":
    unittest.main()
