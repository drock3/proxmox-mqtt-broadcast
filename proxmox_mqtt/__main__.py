"""Entry point for ``python -m proxmox_mqtt``."""

import argparse
import logging
import signal
import time

from .bridge import MQTTBridge
from .collectors import LocalCollector
from .config import load_config
from .purge import purge_node

LOG = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="proxmox_mqtt")
    parser.add_argument("config", nargs="?", default="/etc/proxmox-mqtt/config.yaml")
    parser.add_argument(
        "--purge-node", metavar="NODE",
        help="delete every retained discovery/state topic of NODE, then exit",
    )
    parser.add_argument("--dry-run", action="store_true", help="with --purge-node: only list topics")
    parser.add_argument(
        "--force", action="store_true",
        help="with --purge-node: allow purging the node this config publishes",
    )
    args = parser.parse_args(argv)
    if (args.dry_run or args.force) and not args.purge_node:
        parser.error("--dry-run and --force only apply to --purge-node")
    return args


def main() -> None:
    """Run the Proxmox -> MQTT bridge, or purge a node's retained topics."""
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s  %(message)s",
    )

    LOG.info("Loading config: %s", args.config)
    cfg = load_config(args.config)

    if args.purge_node:
        purge_node(cfg, args.purge_node, dry_run=args.dry_run, force=args.force)
        return

    collector = LocalCollector(cfg["node"])
    bridge = MQTTBridge(cfg, collector)

    running = True

    def stop(signum: int, _frame: object) -> None:
        nonlocal running
        LOG.info("Signal %s — shutting down", signum)
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    bridge.seed_poll()
    bridge.connect()
    time.sleep(2)  # let MQTT connect + publish discovery

    interval = cfg.get("poll_interval", 60)
    LOG.info("Polling every %ds", interval)

    while running:
        bridge.poll_and_publish()
        deadline = time.monotonic() + interval
        while running and time.monotonic() < deadline:
            bridge.process_commands()
            time.sleep(1)

    bridge.disconnect()
    LOG.info("Stopped")


if __name__ == "__main__":
    main()
