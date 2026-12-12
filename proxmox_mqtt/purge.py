"""Delete the retained MQTT topics a (renamed or retired) node left behind."""

import re
import threading
import time
from collections import Counter

from .mqtt_client import make_client

COLLECT_SECONDS = 5


def is_node_topic(topic: str, node: str, prefix: str, disc_prefix: str) -> bool:
    """Whether a topic is the node's discovery config or lives in its state tree."""
    if topic.startswith(f"{prefix}/{node}/"):
        return True
    match = re.fullmatch(rf"{re.escape(disc_prefix)}/[^/]+/([^/]+)/config", topic)
    return bool(match) and match[1].startswith(f"pve_{node}_")


def component(topic: str, disc_prefix: str) -> str:
    """Group name for the summary: the HA component, or ``state``."""
    if topic.startswith(disc_prefix + "/"):
        return topic[len(disc_prefix) + 1:].split("/")[0]
    return "state"


def purge_node(cfg: dict, node: str, *, dry_run: bool = False, force: bool = False) -> list[str]:
    """Clear every retained topic of ``node``; returns the matched topics.

    Uses its own client ID and sets no will, so it neither disconnects a
    running bridge nor touches the shared availability topic.
    """
    if not re.fullmatch(r"[A-Za-z0-9-]+", node):
        raise SystemExit(f"Invalid node name: {node!r}")
    if node == cfg["node"] and not force:
        raise SystemExit(f"{node} is the node this config publishes; use --force to purge it anyway")

    mqtt_cfg = cfg["mqtt"]
    prefix = mqtt_cfg.get("topic_prefix", "proxmox")
    disc_prefix = mqtt_cfg.get("discovery_prefix", "homeassistant")
    found: set[str] = set()
    connected = threading.Event()
    failure: list[str] = []

    def on_connect(client, _userdata, _flags, reason_code, _properties):
        if reason_code.is_failure:
            failure.append(str(reason_code))
        else:
            client.subscribe([(f"{disc_prefix}/+/+/config", 1), (f"{prefix}/{node}/#", 1)])
        connected.set()

    def on_message(_client, _userdata, msg):
        if msg.retain and msg.payload and is_node_topic(msg.topic, node, prefix, disc_prefix):
            found.add(msg.topic)

    client = make_client(mqtt_cfg, f"{mqtt_cfg.get('client_id', 'proxmox-broadcast')}-purge")
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(mqtt_cfg["host"], mqtt_cfg.get("port", 1883), keepalive=60)
    client.loop_start()
    try:
        if not connected.wait(10):
            raise SystemExit("Timed out connecting to the MQTT broker")
        if failure:
            raise SystemExit(f"MQTT connection failed: {failure[0]}")
        time.sleep(COLLECT_SECONDS)
        topics = sorted(found)
        for topic in topics:
            if dry_run:
                print(topic)
            else:
                client.publish(topic, "", qos=1, retain=True).wait_for_publish(10)
    finally:
        client.disconnect()
        client.loop_stop()

    for name, count in sorted(Counter(component(t, disc_prefix) for t in topics).items()):
        print(f"{name}: {count}")
    print(f"{'Would clear' if dry_run else 'Cleared'} {len(topics)} retained topic(s) of {node}")
    return topics
