"""Save the unique ID -> entity ID map of the bridge's HA entities.

HA writes its entity registry some seconds after a change, so wait ~30 s after
entities appear or disappear before taking a snapshot.
"""

import argparse
import json
from collections import Counter
from pathlib import Path

from .ha import CONFIG_DIR, HAGuest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--vmid", type=int, default=103)
    parser.add_argument("--config-dir", default=CONFIG_DIR)
    args = parser.parse_args()

    entities = HAGuest(args.vmid, args.config_dir).pve_entities()
    if not entities:
        raise SystemExit("No pve_* MQTT entities found; not writing an empty snapshot")
    args.out.write_text(json.dumps(entities, indent=2, sort_keys=True) + "\n")
    for node, count in sorted(Counter(uid.split("_")[1] for uid in entities).items()):
        print(f"{node}: {count} entities")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
