import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from proxmox_mqtt.collectors import guests
from proxmox_mqtt.collectors.guests import GuestCollector

MB = 1_048_576


class GuestNetworkRateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        patcher = patch.object(guests, "NET_ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        clock = patch.object(guests.time, "monotonic", side_effect=[0, 10, 20, 30, 40])
        clock.start()
        self.addCleanup(clock.stop)
        self.collector = GuestCollector("pve")

    def counters(self, iface, host_rx, host_tx):
        stats = self.root / iface / "statistics"
        stats.mkdir(parents=True, exist_ok=True)
        (stats / "rx_bytes").write_text(str(host_rx))
        (stats / "tx_bytes").write_text(str(host_tx))

    def test_rate_from_guest_perspective_across_interfaces(self):
        self.counters("veth106i0", 0, 0)
        self.counters("veth106i1", 0, 0)
        self.counters("veth1061i0", 0, 0)
        self.assertEqual(self.collector._net_rates("lxc", 106, True), {"net_in_mb_sec": 0.0, "net_out_mb_sec": 0.0})
        self.counters("veth106i0", 10 * MB, 40 * MB)
        self.counters("veth106i1", 0, 10 * MB)
        self.counters("veth1061i0", 999 * MB, 999 * MB)
        self.assertEqual(self.collector._net_rates("lxc", 106, True), {"net_in_mb_sec": 5.0, "net_out_mb_sec": 1.0})

    def test_counter_reset_and_stopped_guest_report_zero(self):
        self.counters("tap103i0", 50 * MB, 50 * MB)
        self.collector._net_rates("qemu", 103, True)
        self.counters("tap103i0", 0, 0)
        self.assertEqual(self.collector._net_rates("qemu", 103, True)["net_in_mb_sec"], 0.0)
        self.assertEqual(self.collector._net_rates("qemu", 103, False)["net_in_mb_sec"], 0.0)
        self.counters("tap103i0", 0, 30 * MB)
        self.assertEqual(self.collector._net_rates("qemu", 103, True)["net_in_mb_sec"], 0.0)


class GuestCpuResetTests(unittest.TestCase):
    def test_cpu_usage_normalized_by_guest_allocation(self):
        cases = (
            ("lxc", "hostname: unlimited\n", 14_000_000, 87.5),
            ("lxc", "cores: 4\n", 2_000_000, 50.0),
            ("qemu", "name: default\n", 500_000, 50.0),
        )
        with tempfile.TemporaryDirectory() as directory:
            conf = Path(directory) / "106.conf"
            for guest_type, config, usage, expected in cases:
                with self.subTest(guest_type=guest_type, config=config):
                    conf.write_text(config)
                    collector = GuestCollector("pve")
                    collector._cgroup_v2 = True
                    with patch.object(GuestCollector, "_pve_conf_path", return_value=conf), \
                            patch.object(collector, "_cg_cpu_usage_v2", side_effect=[0, usage]), \
                            patch.object(guests.os, "cpu_count", return_value=16), \
                            patch.object(guests.time, "monotonic_ns", side_effect=[0, 1_000_000_000]):
                        collector._cg_cpu(guest_type, 106, Path("/unused"))
                        self.assertEqual(
                            collector._cg_cpu(guest_type, 106, Path("/unused")), expected
                        )

    def test_cpu_counter_reset_reports_zero_not_negative(self):
        collector = GuestCollector("pve")
        collector._cgroup_v2 = True
        with patch.object(collector, "_cg_cpu_usage_v2", side_effect=[5_000_000, 1_000]), \
                patch.object(collector, "_guest_cores", return_value=1):
            collector._cg_cpu("lxc", 106, Path("/unused"))
            self.assertEqual(collector._cg_cpu("lxc", 106, Path("/unused")), 0.0)


if __name__ == "__main__":
    unittest.main()
