import unittest
from pathlib import Path
from unittest.mock import patch

from proxmox_mqtt.collectors import intel_xe
from proxmox_mqtt.collectors.intel_xe import XeSampler


class XeSamplerTests(unittest.TestCase):
    def setUp(self):
        with patch.object(XeSampler, "_find_engines"), patch.object(XeSampler, "_open_imc"), \
                patch.object(XeSampler, "_find_rapl"):
            self.sampler = XeSampler("0000:00:02.0", Path("/nonexistent"))
        self.sampler._engines = [(0, 0, 0), (1, 2, 0), (1, 2, 1)]
        for target in (patch.object(intel_xe.time, "sleep"),):
            target.start()
            self.addCleanup(target.stop)

    def test_rates_use_least_idle_gt_and_skip_wrapped_counters(self):
        stats = self.sampler._rates(
            {("idle", "gt0"): 0, ("idle", "gt1"): 0, ("energy", "power_w"): 500,
             ("energy", "power_package_w"): 0},
            {("idle", "gt0"): 10_000, ("idle", "gt1"): 2_500, ("energy", "power_w"): 1,
             ("energy", "power_package_w"): 100_000_000},
            10.0,
        )
        self.assertEqual(stats, {"rc6_pct": 25.0, "power_package_w": 10.0})

    def _sample(self, idle_ms, usage):
        reads = [(0.0, {("idle", "gt0"): 0}), (10.0, {("idle", "gt0"): idle_ms}), (11.0, {})]
        with patch.object(self.sampler, "_read", side_effect=reads), \
                patch.object(self.sampler, "_engine_usage", return_value=usage) as measure:
            return self.sampler.sample(), measure

    def test_sleeping_gpu_is_not_woken_to_measure_engines(self):
        stats, measure = self._sample(10_000, {})
        measure.assert_not_called()
        self.assertEqual(stats["utilization_pct"], 0.0)
        self.assertEqual(stats["engine_video_pct"], 0.0)

    def test_busy_gpu_reports_busiest_engine(self):
        stats, measure = self._sample(0, {"render_3d": 5.0, "video": 80.04})
        measure.assert_called_once()
        self.assertEqual(stats["utilization_pct"], 80.0)
        self.assertEqual(stats["engine_video_pct"], 80.0)


if __name__ == "__main__":
    unittest.main()
