"""Live stats for Intel GPUs on the ``xe`` driver.

intel_gpu_top only understands i915, so engine usage is read straight from the
xe perf PMU. Power comes from RAPL and memory bandwidth from the IMC
free-running counters, the same sources intel_gpu_top uses on i915.

Sleep, power and memory figures cover the whole time since the last sample. Engine
usage does not: an open engine counter keeps the GPU out of C6 (~1 W on Arrow
Lake), so those are opened for a short window only, and not at all when the GPU
slept through the interval. That window is left out of the other figures.
"""

import ctypes
import logging
import os
import struct
import time
from pathlib import Path

LOG = logging.getLogger(__name__)

PMU_ROOT = Path("/sys/bus/event_source/devices")
RAPL_ROOT = Path("/sys/class/powercap")

_SYS_PERF_EVENT_OPEN = 298  # x86_64, the only platform with these GPUs' RAPL/IMC
_ATTR_SIZE = 128

# xe PMU config layout: event 0-11, engine_instance 12-19, engine_class 20-27, gt 60-63
_EVENT_ACTIVE = 0x02
_EVENT_TOTAL = 0x03
_ENGINE_CLASSES = {
    0: "render_3d",
    1: "blitter",
    2: "video",
    3: "videoenhance",
    4: "compute",
}
_MAX_GTS = 2
_MAX_INSTANCES = 8
_ENGINE_WINDOW = 1.0  # seconds
_FIRST_WINDOW = 0.5  # seconds
_IDLE_C6_PCT = 99.5  # asleep at least this much: engines did nothing worth measuring


def _perf_open(pmu_type: int, config: int, cpu: int = 0) -> int | None:
    """Open a system-wide counter; None when the event does not exist."""
    attr = struct.pack("=IIQ", pmu_type, _ATTR_SIZE, config).ljust(_ATTR_SIZE, b"\0")
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.syscall(_SYS_PERF_EVENT_OPEN, attr, -1, cpu, -1, 8)  # 8 = FD_CLOEXEC
    if fd >= 0:
        return fd
    err = ctypes.get_errno()
    if err in (1, 13):  # EPERM, EACCES
        raise PermissionError(err, os.strerror(err))
    return None


def _read_number(path: Path) -> float | None:
    try:
        return float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _read_counter(fd: int) -> int:
    return int.from_bytes(os.read(fd, 8), "little")


class XeSampler:
    """Keeps the counters of one xe GPU open and turns them into rates."""

    def __init__(self, pci_slot: str, card: Path) -> None:
        self._gts = sorted((card / "device").glob("tile*/gt*"))
        self._pmu_type: int | None = None
        self._engines: list[tuple[int, int, int]] = []  # (gt, class, instance)
        self._perf: dict[tuple, int] = {}     # counter key -> perf fd
        self._imc_scale: dict[tuple, float] = {}
        self._rapl: dict[tuple, Path] = {}
        self._last: tuple[float, dict[tuple, float]] | None = None
        try:
            self._find_engines(pci_slot)
            self._open_imc()
        except PermissionError as exc:
            LOG.warning("Cannot read GPU perf counters (needs root or CAP_PERFMON): %s", exc)
        self._find_rapl()

    def _find_engines(self, pci_slot: str) -> None:
        pmu_type = _read_number(PMU_ROOT / f"xe_{pci_slot.replace(':', '_')}" / "type")
        if pmu_type is None:
            LOG.warning("No xe PMU for %s (needs kernel 6.15+): no engine usage", pci_slot)
            return
        self._pmu_type = int(pmu_type)
        for gt in range(_MAX_GTS):
            for cls in _ENGINE_CLASSES:
                for inst in range(_MAX_INSTANCES):
                    fd = self._open_engine((gt, cls, inst), _EVENT_TOTAL)
                    if fd is not None:
                        os.close(fd)
                        self._engines.append((gt, cls, inst))

    def _open_engine(self, engine: tuple[int, int, int], event: int) -> int | None:
        gt, cls, inst = engine
        return _perf_open(self._pmu_type, gt << 60 | cls << 20 | inst << 12 | event)

    def _engine_usage(self) -> dict[str, float]:
        """Measure engine busy % over a short window; keeps the GPU awake meanwhile."""
        fds: dict[tuple, int] = {}
        try:
            for engine in self._engines:
                for event in (_EVENT_ACTIVE, _EVENT_TOTAL):
                    fd = self._open_engine(engine, event)
                    if fd is not None:
                        fds[engine, event] = fd
            before = {key: _read_counter(fd) for key, fd in fds.items()}
            time.sleep(_ENGINE_WINDOW)
            ticks = {key: _read_counter(fd) - before[key] for key, fd in fds.items()}
        except OSError as exc:
            LOG.warning("Reading GPU engine counters failed: %s", exc)
            return {}
        finally:
            for fd in fds.values():
                os.close(fd)

        # Each class reports its busiest engine, e.g. one of two video engines.
        usage: dict[str, float] = {}
        for engine in self._engines:
            total = ticks.get((engine, _EVENT_TOTAL), 0)
            if total <= 0 or (engine, _EVENT_ACTIVE) not in ticks:
                continue
            busy = min(100.0, max(0.0, ticks[engine, _EVENT_ACTIVE] / total * 100))
            name = _ENGINE_CLASSES[engine[1]]
            usage[name] = max(usage.get(name, 0.0), busy)
        return usage

    def _open_imc(self) -> None:
        for pmu in sorted(PMU_ROOT.glob("uncore_imc_free_running_*")):
            pmu_type = _read_number(pmu / "type")
            for event, kind in (("data_read", "reads"), ("data_write", "writes")):
                try:
                    spec = dict(
                        part.split("=") for part in
                        (pmu / "events" / event).read_text(encoding="utf-8").strip().split(",")
                    )
                    config = int(spec["event"], 0) | int(spec["umask"], 0) << 8
                except (OSError, KeyError, ValueError):
                    continue
                scale = _read_number(pmu / "events" / f"{event}.scale")  # to MiB
                if pmu_type is None or scale is None:
                    continue
                fd = _perf_open(int(pmu_type), config)
                if fd is not None:
                    self._perf["imc", kind, pmu.name] = fd
                    self._imc_scale["imc", kind, pmu.name] = scale

    def _find_rapl(self) -> None:
        """Package and "uncore" (= integrated GPU) energy counters."""
        for zone in sorted(RAPL_ROOT.glob("intel-rapl:*")):
            try:
                name = (zone / "name").read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if name == "package-0":
                self._rapl["energy", "power_package_w"] = zone / "energy_uj"
            elif name == "uncore":
                self._rapl["energy", "power_w"] = zone / "energy_uj"

    def _read(self) -> tuple[float, dict[tuple, float]]:
        values: dict[tuple, float] = {}
        for key, fd in self._perf.items():
            try:
                values[key] = _read_counter(fd)
            except OSError:
                continue
        for key, path in self._rapl.items():
            values[key] = _read_number(path)
        for gt in self._gts:
            values["idle", gt.name] = _read_number(gt / "gtidle" / "idle_residency_ms")
        return time.monotonic(), {k: v for k, v in values.items() if v is not None}

    def sample(self) -> dict:
        """Return usage since the previous call (the first call waits briefly)."""
        if self._last is None:
            self._last = self._read()
            time.sleep(_FIRST_WINDOW)
        (then, before), (now, after) = self._last, self._read()
        stats = self._rates(before, after, now - then)

        if self._engines:
            if stats.get("rc6_pct", 0.0) >= _IDLE_C6_PCT:
                usage = {_ENGINE_CLASSES[cls]: 0.0 for _, cls, _ in self._engines}
            else:
                usage = self._engine_usage()
            if usage:
                stats["utilization_pct"] = round(max(usage.values()), 1)
                stats.update({f"engine_{k}_pct": round(v, 1) for k, v in usage.items()})

        self._last = self._read()
        return stats

    def _rates(self, before: dict, after: dict, seconds: float) -> dict:
        # A counter that went backwards wrapped or was reset: skip it this time.
        delta = {
            k: after[k] - before[k]
            for k in after
            if k in before and after[k] >= before[k]
        }
        stats: dict = {}

        # Render and media GTs sleep separately; report the one that slept least.
        idle = [v for k, v in delta.items() if k[0] == "idle"]
        if idle:
            stats["rc6_pct"] = round(min(100.0, min(idle) / (seconds * 10)), 1)

        for key, value in delta.items():
            if key[0] == "energy":
                stats[key[1]] = round(value / 1e6 / seconds, 2)
            elif key[0] == "imc":
                name = f"imc_{key[1]}_mib_s"
                stats[name] = round(
                    stats.get(name, 0.0) + value * self._imc_scale[key] / seconds, 2,
                )
        return stats
