# Proxmox MQTT Broadcast

A lightweight bridge that runs directly on a Proxmox VE host and publishes node, VM/container, ZFS, storage, disk, network, and hardware metrics to an MQTT broker. Home Assistant auto-discovers every entity via [MQTT Discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery) — no Proxmox API tokens required.

## What Gets Published

| Category | Metrics |
|---|---|
| **Node** | CPU %, memory used/total (GB), memory %, swap used/total (GB), swap %, uptime (hours), load average (1/5/15 min), CPU frequency (MHz) |
| **Temperatures** | CPU / board thermal zones (°C) |
| **Fan Speeds** | RPM per fan from hwmon |
| **QEMU VMs** | Status, CPU %, memory used (GB), memory %, network in/out (MB/s) |
| **LXC Containers** | Status, CPU %, memory used (GB), memory %, network in/out (MB/s) |
| **Network Interfaces** | RX / TX bytes per second (physical, bridge, and bond interfaces) |
| **Disk I/O** | Read / write bytes per second per block device |
| **Physical Disks** | Temperature (°C), SMART health, standby state, model, serial, size |
| **ZFS Pools** | Used %, health state (ONLINE/DEGRADED/FAULTED) |
| **Storage** (all `pvesm` types) | Status, total/used/available (GB), used % |
| **GPUs** | NVIDIA: utilization %, memory-bandwidth %, encoder/decoder %, VRAM used/free/total (MB) + %, temperature (°C), power draw/limit (W) + %, fan %, GPU/memory clock (MHz), PCIe gen/width, performance state, compute process count and VRAM. AMD: utilization %, VRAM used/total (MB), VRAM %, temperature (°C), power (W), GPU/memory clock (MHz). Intel: utilization %, RC6 residency %, power (W), per-engine busy %, IMC read/write bandwidth, clock frequencies (i915 driver: requires `intel-gpu-tools`; xe driver: read directly, kernel 6.15+, power covers the render block only) |
| **Guest Filesystems** | Per-mount-point disk usage for VMs (via QEMU guest agent) and LXC containers: total/used/available (GB), used % |
| **Pending Updates** | Available update count, security update count, reboot required (reads cached apt data — zero I/O, never runs apt) |

Guests, ZFS pools, storage, disks, GPUs, and network interfaces are **auto-discovered** by default. You can pin specific items in the config if you prefer.

Storage sensors describe Proxmox storage targets, not whole physical drives.
On a typical LVM install, `local` reports the host filesystem while `local-lvm`
reports the separate VM/container thin pool. Use `local-lvm`'s Available sensor
for space available to VM/container disks; free space in `local` is not
automatically available to that pool.

The systemd service permits writes to `/run/lock/lvm` for LVM query locks.
Without that exception, its read-only filesystem restrictions can cause
`local-lvm` to report inactive with zero capacity even when the pool is healthy.

Guest CPU usage is a percentage of the allocated cores. In the cgroup fallback,
an LXC container with no `cores` setting (unlimited) uses the host CPU count
for normalization rather than being treated as a single-core container.

> **Disk spinup protection:** Rotational disks (HDDs) are checked for standby/sleep state before querying SMART data. If a disk is sleeping, temperature and health report as `null` (shown as "unknown" in HA) and the standby sensor shows "on". All `smartctl` calls use `--nocheck standby` to guarantee no spinup.

---

## Proxmox Side — Installation

### Prerequisites

- Proxmox VE 7.x or 8.x
- Python 3 (ships with Proxmox)
- Network access from the Proxmox host to your MQTT broker
- `smartmontools` (for disk health/temperature — `apt install smartmontools`)
- Optional: `intel-gpu-tools` for utilization, power, and engine stats of Intel GPUs on the i915 driver (`apt install intel-gpu-tools`); not needed for the xe driver
- Optional: `drivetemp` kernel module for HDD temps via hwmon (`modprobe drivetemp`)

### Quick Install

SSH into your Proxmox host and run:

```bash
# Clone or copy the project files to the host
cd /tmp
git clone <repo-url> proxmox-broadcast   # or scp the files over
cd proxmox-broadcast

# Run the installer (creates venv, installs deps, enables the service)
bash install.sh
```

The installer does the following:

1. Installs `python3-venv` if missing.
2. Creates a `proxmox-mqtt` system user and group (non-login, no home directory). The group gets read access to the install and config; the service itself runs as root (see below).
3. Copies the package to `/opt/proxmox-mqtt/` and creates a Python virtual environment there.
4. Creates `/etc/proxmox-mqtt/config.yaml` from the example (only on first install), owned `root:proxmox-mqtt` with mode `640`.
5. Installs and enables the `proxmox-mqtt` systemd service (runs as root, limited by a capability bounding set and a read-only sandbox).

### Configure

Edit the config file:

```bash
nano /etc/proxmox-mqtt/config.yaml
```

At minimum, set your MQTT broker address and credentials:

```yaml
mqtt:
  host: "192.168.1.100"       # your MQTT broker IP
  port: 1883
  username: "mqtt_user"
  password: "mqtt_pass"
  client_id: "proxmox-broadcast"
  topic_prefix: "proxmox"
  discovery_prefix: "homeassistant"

poll_interval: 60              # how often to publish (seconds)
```

#### Optional: MQTT TLS

To encrypt the MQTT connection, add a `tls` block under `mqtt`:

```yaml
mqtt:
  host: "broker.example.com"
  port: 8883
  username: "mqtt_user"
  password: "mqtt_pass"
  tls:
    enabled: true
    ca_certs: "/etc/ssl/certs/ca-certificates.crt"  # CA bundle
    # certfile: "/path/to/client.crt"  # optional, for mutual TLS
    # keyfile: "/path/to/client.key"   # optional, for mutual TLS
    # insecure: false                   # skip server cert verification
```

Omit the `tls` block entirely (or set `enabled: false`) to connect over plaintext.

The `node` name is auto-detected from the hostname. Override it if needed:

```yaml
node: "pve1"
```

By default every guest, ZFS pool, and storage target is auto-discovered. To limit what gets broadcast, list them explicitly:

```yaml
guests:
  - vmid: 100
    type: qemu
    name: MyVM
  - vmid: 101
    type: lxc
    name: MyContainer

zfs_pools:
  - rpool
```

Every metric category can be individually enabled or disabled (all default to `true`):

```yaml
enabled:
  guests: true          # QEMU VMs and LXC containers
  zfs: true             # ZFS pool usage and health
  storage: true         # Proxmox storage (pvesm)
  temperatures: true    # CPU / board thermal zones
  fans: true            # Fan RPMs from hwmon
  network: true         # Per-interface RX/TX throughput
  disk_io: true         # Per-disk read/write throughput
  disks: true           # Physical disk temp, SMART health, model/serial
  gpus: true            # GPU stats (Intel, AMD, NVIDIA)
  updates: true         # Pending apt updates & reboot required (zero I/O)
```

### Start the Service

```bash
systemctl start proxmox-mqtt
systemctl status proxmox-mqtt
```

Check the logs:

```bash
journalctl -u proxmox-mqtt -f
```

The service is already enabled on boot by the installer. To disable it:

```bash
systemctl disable proxmox-mqtt
```

### Updating

To update to a newer version, pull the latest code and re-run the installer. Your config file is preserved automatically.

```bash
cd /tmp
git clone <repo-url> proxmox-broadcast   # or scp the updated files over
cd proxmox-broadcast
bash install.sh
systemctl restart proxmox-mqtt
```

The installer skips config creation if `/etc/proxmox-mqtt/config.yaml` already exists, so your settings are never overwritten. It will update the Python package, rebuild the venv dependencies, and reinstall the systemd service.

If you copied the files manually instead of using git:

```bash
# Copy the updated package into place
cp -r proxmox_mqtt /opt/proxmox-mqtt/
cp requirements.txt /opt/proxmox-mqtt/

# Reinstall dependencies (in case requirements changed)
/opt/proxmox-mqtt/venv/bin/pip install --quiet -r /opt/proxmox-mqtt/requirements.txt

# Fix ownership and restart
chown -R root:proxmox-mqtt /opt/proxmox-mqtt
chmod -R g+rX /opt/proxmox-mqtt
systemctl restart proxmox-mqtt
```

### Manual Install (Without the Script)

If you prefer not to use `install.sh`:

```bash
# Create a dedicated service user
useradd --system --no-create-home --shell /usr/sbin/nologin proxmox-mqtt

mkdir -p /opt/proxmox-mqtt /etc/proxmox-mqtt

cp -r proxmox_mqtt /opt/proxmox-mqtt/
cp requirements.txt /opt/proxmox-mqtt/
cp config.example.yaml /etc/proxmox-mqtt/config.yaml
chown root:proxmox-mqtt /etc/proxmox-mqtt/config.yaml
chmod 640 /etc/proxmox-mqtt/config.yaml

python3 -m venv /opt/proxmox-mqtt/venv
/opt/proxmox-mqtt/venv/bin/pip install -r /opt/proxmox-mqtt/requirements.txt

chown -R root:proxmox-mqtt /opt/proxmox-mqtt
chmod -R g+rX /opt/proxmox-mqtt

cp proxmox-mqtt.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now proxmox-mqtt
```

> **Running as root:** The shipped service file runs as root, because `smartctl`, `zpool`, privileged container filesystems and LXC power control need it. `CapabilityBoundingSet` and `ProtectSystem=strict` limit what it can do. To try the dedicated user instead, uncomment the `User=`, `Group=` and `SupplementaryGroups=` lines; some metrics and LXC power control will then not work.

---

## Renaming the Proxmox Node

Entity unique IDs contain the node name, so a renamed or replaced host shows up in Home Assistant as a new set of entities. These tools move HA's references over. They run on the Proxmox host that runs the HAOS VM (default VMID 103, `--vmid` to change), from `/opt/proxmox-mqtt` with `venv/bin/python`.

Order matters. If the old entities still exist when the new bridge first publishes, entities whose IDs don't contain the node name get an `_2` suffix.

```bash
# 1. With the new bridge NOT running yet: save the old entity IDs
venv/bin/python -m proxmox_mqtt.tools.ha_snapshot --out /root/ha-pve-before.json

# 2. Delete the old node's retained topics (add --dry-run to list them first)
venv/bin/python -m proxmox_mqtt --purge-node oldnode /etc/proxmox-mqtt/config.yaml

# 3. Start the bridge, then wait a minute for discovery and for HA to save its registry
systemctl start proxmox-mqtt

# 4. Review the plan, then run it again with --apply
venv/bin/python -m proxmox_mqtt.tools.relink --snapshot /root/ha-pve-before.json --from oldnode --to newnode
```

`relink` rewrites `*.yaml`, `.storage/lovelace*` and `.storage/core.config_entries` in HA's config directory. `--apply` stops HA core, backs up each changed file as `<file>.relink-<timestamp>`, and starts core again. Referenced entities with no counterpart (removed guests, a different GPU) are listed and left alone; pair them with `--map old_entity_id=new_entity_id`. Renamed entities start with fresh history.

---

## Home Assistant Side — Setup

### 1. Install an MQTT Broker

If you don't already have one, install the **Mosquitto** add-on:

1. Go to **Settings → Add-ons → Add-on Store**.
2. Search for **Mosquitto broker** and install it.
3. Start the add-on.
4. Create a dedicated MQTT user under **Settings → People → Users** (or use an existing one).

### 2. Enable the MQTT Integration

1. Go to **Settings → Devices & Services → Add Integration**.
2. Search for **MQTT** and add it.
3. Enter your broker details (if using the Mosquitto add-on, it auto-configures).

### 3. Verify Entities Appear

Once the Proxmox service connects and publishes discovery messages, entities show up automatically:

1. Go to **Settings → Devices & Services → MQTT**.
2. You should see devices named **Proxmox \<node\>**, plus one device per VM/container, ZFS pool, and storage target.
3. Each device contains sensors for CPU, memory, status, etc.

No manual YAML configuration is needed on the HA side.

### Guest entity consistency

Every VM and container gets the same entities: Status, CPU Usage, Memory
Used, Memory Usage, Network In/Out (MB/s, from the guest's perspective,
measured on its host-side veth/tap interfaces), plus Disk Usage/Total/Used/Free per mount point
(LXC via the host, QEMU via the guest agent). Docker layer mounts inside
guests are ignored. Disk entities of a stopped guest are kept from the last
time it ran. Opt-in extras: **Power** for `lxc_power` containers.

Entity IDs are suggested to HA as `<guest name>_<vmid>_<entity name>`
(e.g. `sensor.plex_102_cpu_usage`). HA only applies this when an entity is
first created; rename older entities in HA to match.

### 4. Rediscover New Guests

When you create a new VM or container on Proxmox, you can trigger re-discovery without restarting the service:

- In Home Assistant, find the **Rediscover** button entity under the Proxmox node device and press it.
- Or publish any message to the MQTT topic `proxmox/<node>/rediscover`.

### 5. Optional: LXC Power Control

Power control is disabled by default. To expose a **Power** switch on the
Steam Headless container's existing MQTT device, add this to
`/etc/proxmox-mqtt/config.yaml` and restart the bridge:

```yaml
lxc_power:
  - 106
```

Only listed, monitored LXC containers can be controlled. Keep `enabled.guests`
enabled and, if you specify `guests`, include these containers there.
The bridge must run as root; the existing monitoring sandbox can stay enabled.
Re-run the installer to install the two `proxmox-mqtt-lxc-*@.service` templates.
For manual installations, copy both templates into `/etc/systemd/system/`
and run `systemctl daemon-reload`. Do not enable the templates at boot.

**ON** starts the container. **OFF** requests a graceful shutdown with a
60-second timeout and no forced stop. The switch reflects observed guest state,
not the requested state. Repeating an already-satisfied command is harmless.
Commands run serially outside the MQTT network thread; allow an in-progress
poll to finish before a command runs.

For direct MQTT control, publish non-retained `ON` or `OFF` to
`proxmox/<node>/lxc/106/power/set`. Results are published as
`{"success": true, "error": null}` (or `false` with an error) on
`proxmox/<node>/lxc/106/power/result`. Retained and invalid commands are rejected.
Failures are also logged to `journalctl -u proxmox-mqtt`; action details are in
`journalctl -u proxmox-mqtt-lxc-start@106` or
`journalctl -u proxmox-mqtt-lxc-shutdown@106`.

Treat MQTT write access as power-control permission: restrict broker ACLs to
trusted clients and use TLS on untrusted networks.

#### Steam Headless idle shutdown (this host)

Idle detection lives entirely in Home Assistant, using bridge entities and
native helpers (Settings > Devices & services > Helpers):

| Helper | Source | On (busy) when |
|---|---|---|
| Steam 106 streaming (template sensor) | `sensor.steam_106_network_out` | above 0.1 MB/s (streaming sends 4-7 MB/s, idle 0.0) |
| Steam 106 CPU busy | `sensor.steam_106_cpu_usage` | above 30 % (idle is about 20 %) |
| Steam 106 downloading | `sensor.steam_106_network_in` | above 0.5 MB/s |

A binary sensor group, **Steam 106 busy**, is on when any of them
is on. `steam-headless-ha.yaml` turns the power switch off once that group
has been `off` for 20 minutes, including when the container is started and
never used (it re-checks every 5 minutes). Unknown or unavailable readings
reset the countdown. Paused or queued downloads that move no data do not keep it awake.

### 6. Build a Dashboard

All sensors are standard HA entities. Add them to any dashboard using cards like:

- **Gauge** — for CPU % or memory %
- **Entities** — for a quick overview of all VMs
- **Glance** — for a compact multi-sensor view

Example entity IDs (pattern: `sensor.pve_<node>_<metric>`):

```
# Node
sensor.pve_mynode_cpu
sensor.pve_mynode_mem_used
sensor.pve_mynode_swap_pct
sensor.pve_mynode_uptime
sensor.pve_mynode_load_1m
sensor.pve_mynode_cpu_freq
sensor.pve_mynode_temp_x86_pkg_temp
sensor.pve_mynode_fan_cpu_fan1

# Guests (pattern: <guest name>_<vmid>_<metric>, fixed at discovery)
sensor.haos_100_status
sensor.plex_101_cpu_usage
switch.plex_101_power          # only for lxc_power containers

# Network
sensor.pve_mynode_net_eno1_rx
sensor.pve_mynode_net_eno1_tx

# Disk I/O
sensor.pve_mynode_diskio_sda_read
sensor.pve_mynode_diskio_nvme0n1_write

# Physical disks
sensor.pve_mynode_disk_sda_temp
sensor.pve_mynode_disk_sda_health
sensor.pve_mynode_disk_sda_standby

# ZFS & Storage
sensor.pve_mynode_zfs_rpool_used
sensor.pve_mynode_zfs_rpool_health
sensor.pve_mynode_storage_local_pct

# GPUs
sensor.pve_mynode_gpu_pci_0000_00_02_0_clock_mhz
sensor.pve_mynode_gpu_nvidia_0_utilization_pct
sensor.pve_mynode_gpu_nvidia_0_temperature_c

# Guest Filesystems (root mount has no suffix)
sensor.haos_100_disk_usage
sensor.plex_101_disk_total_data_media

# Pending Updates
sensor.pve_mynode_updates_available
sensor.pve_mynode_security_updates
sensor.pve_mynode_reboot_required
```

---

## MQTT Topic Reference

All topics are published under `{topic_prefix}/{node}/`:

| Topic | Payload |
|---|---|
| `proxmox/{node}/state` | `{"cpu": 12.3, "mem_used_gb": 8.5, "mem_total_gb": 32.0, "mem_used_pct": 26.6, "swap_used_gb": 0.5, "swap_total_gb": 8.0, "swap_used_pct": 6.3, "uptime": 123.45, "load_1m": 0.5, "load_5m": 0.3, "load_15m": 0.2, "cpu_freq_mhz": 3200}` |
| `proxmox/{node}/temperatures/state` | `{"x86_pkg_temp": 45.0, "acpitz": 27.8}` |
| `proxmox/{node}/fans/state` | `{"cpu_fan1": 1200, "sys_fan1": 800}` |
| `proxmox/{node}/qemu/{vmid}/state` | `{"status": "running", "cpu": 5.1, "mem_used_gb": 2.0, "mem_used_pct": 50.0, "net_in_mb_sec": 0.12, "net_out_mb_sec": 0.03}` |
| `proxmox/{node}/lxc/{vmid}/state` | `{"status": "running", "cpu": 1.2, "mem_used_gb": 0.5, "mem_used_pct": 25.0, "net_in_mb_sec": 0.12, "net_out_mb_sec": 0.03}` |
| `proxmox/{node}/net/{iface}/state` | `{"rx_mb_sec": 0.98, "tx_mb_sec": 0.49}` |
| `proxmox/{node}/diskio/{dev}/state` | `{"read_mb_sec": 1.95, "write_mb_sec": 0.98}` |
| `proxmox/{node}/disk/{dev}/state` | `{"temperature": 35.0, "health": "PASSED", "standby": "off", "model": "WDC WD40EFRX", "serial": "WD-ABC123", "size": "3.6T"}` |
| `proxmox/{node}/zfs/{pool}/state` | `{"used_pct": 42.3, "health": "ONLINE"}` |
| `proxmox/{node}/storage/{name}/state` | `{"status": "active", "total_gb": 100.0, "used_gb": 45.0, "avail_gb": 55.0, "used_pct": 45.0}` |
| `proxmox/{node}/gpu/{id}/state` | NVIDIA: `{"utilization_pct": 30.0, "memory_used_mb": 2048, "memory_total_mb": 8192, "encoder_pct": 0.0, "power_w": 24.1, "power_limit_w": 50.0, "pcie_gen": 4, "performance_state": "P0", "processes": 1, ...}` · AMD: `{"utilization_pct": 30.0, "memory_total_mb": 8192, "memory_used_mb": 2048, ...}` · Intel: `{"utilization_pct": 15.0, "clock_mhz": 1100, "rc6_pct": 85.0, "power_w": 4.5, "engine_render_3d_pct": 12.0, "engine_video_pct": 0.0, "imc_reads_mib_s": 150.0, ...}` |
| `proxmox/availability` | `online` / `offline` (LWT) |

> **Note:** For disks in standby, `temperature` and `health` will be `null` and `standby` will be `"on"`.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| No entities in HA | Check that the MQTT integration is active and the `discovery_prefix` in `config.yaml` matches HA's setting (default `homeassistant`). |
| Service won't start | Run `journalctl -u proxmox-mqtt -e` and check for config/connection errors. |
| CPU always shows 0% | The first poll primes the baseline delta — values appear after the second poll cycle. Same applies to network throughput and disk I/O. |
| Stale / missing guests | Press the **Rediscover** button in HA or restart the service. Also re-discovers new disks and network interfaces. Entities of deleted guests are removed automatically on bridge start. |
| MQTT auth errors | Verify `username`/`password` in `config.yaml` match the broker credentials. |
| Disk temp shows unknown | The disk is in standby/sleep. This is intentional — querying SMART would spin it up. It will update when the disk wakes. |
| No temperature sensors | Ensure `lm-sensors` / thermal zone modules are loaded. For disk temps, the `drivetemp` kernel module helps (`modprobe drivetemp`). |
| No fan speed sensors | Not all hardware exposes fan data via hwmon. Check `ls /sys/class/hwmon/*/fan*_input`. |
| Intel GPU only shows clocks | i915 driver: install `intel-gpu-tools` (`apt install intel-gpu-tools`). xe driver: needs kernel 6.15+ (`ls /sys/bus/event_source/devices \| grep xe_`). Either way the service must run as root (or with `CAP_PERFMON`) to read perf counters. |
| SMART health missing | Install `smartmontools` (`apt install smartmontools`). If running as the `proxmox-mqtt` user, ensure `smartctl` has the necessary permissions (e.g., setuid or `CAP_SYS_RAWIO` capability). |

## Uninstall

```bash
systemctl disable --now proxmox-mqtt
rm /etc/systemd/system/proxmox-mqtt.service
rm /etc/systemd/system/proxmox-mqtt-lxc-start@.service
rm /etc/systemd/system/proxmox-mqtt-lxc-shutdown@.service
systemctl daemon-reload
rm -rf /opt/proxmox-mqtt /etc/proxmox-mqtt
userdel proxmox-mqtt 2>/dev/null || true
```
