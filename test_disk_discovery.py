import json
import subprocess
import unittest
from unittest import mock

from proxmox_mqtt.collectors.disks import DiskCollector


class DiskDiscoveryTests(unittest.TestCase):
    def test_virtual_block_devices_are_not_disks(self):
        devices = [
            {"name": f"/dev/{dev}", "type": "disk", "rota": False, "model": None, "serial": None, "size": 1000}
            for dev in ("nvme0n1", "zd0", "zram0")
        ]
        listing = subprocess.CompletedProcess([], 0, json.dumps({"blockdevices": devices}), "")
        with (
            mock.patch("proxmox_mqtt.collectors.disks.subprocess.run", return_value=listing),
            mock.patch.object(DiskCollector, "_is_physical", side_effect=lambda dev: dev.startswith("nvme")),
            mock.patch.object(DiskCollector, "_temperature", return_value=30.0),
            mock.patch.object(DiskCollector, "_health", return_value="PASSED"),
        ):
            disks = DiskCollector().discover()
        self.assertEqual([d["dev"] for d in disks], ["nvme0n1"])


if __name__ == "__main__":
    unittest.main()
