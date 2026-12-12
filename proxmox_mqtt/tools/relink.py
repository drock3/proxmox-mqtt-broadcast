"""Point HA config at the entities of a renamed Proxmox node.

Entity IDs come from device names, not from the node name, so old and new
entities are paired by the part of the unique ID after ``pve_<node>_``.
Without ``--apply`` this only prints what it would change.
"""

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from .ha import CONFIG_DIR, HAGuest

# Prints the live config files mentioning any ID from stdin, so only those are
# transferred. Skips directories that hold copies or third-party code.
FIND_FILES = (
    "cat > /tmp/relink-ids && cd {root} && find . "
    r"\( -name .git -o -name .claude -o -name custom_components -o -name deps "
    r"-o -name lighting-yaml-rollback \) -prune -o -type f "
    r"\( -name '*.yaml' -o -path './.storage/lovelace*' -o -path './.storage/core.config_entries' \) "
    r"! -name '*.before*' ! -name '*.bak*' ! -name '*.relink-*' "
    "-exec grep -lFf /tmp/relink-ids {{}} + ; rm -f /tmp/relink-ids"
)


def pair(old: dict[str, str], new: dict[str, str], from_node: str, to_node: str) -> tuple[dict, dict]:
    """Return ``(old->new entity IDs, old entity IDs with no counterpart)``.

    The second dict maps the entity ID to its old unique ID.
    """
    paired, unmatched = {}, {}
    prefix = f"pve_{from_node}_"
    for uid, entity_id in old.items():
        if not uid.startswith(prefix):
            continue
        target = new.get(f"pve_{to_node}_{uid[len(prefix):]}")
        if target:
            paired[entity_id] = target
        else:
            unmatched[entity_id] = uid
    return paired, unmatched


def token_regex(entity_ids) -> re.Pattern:
    """Match any of the entity IDs as a whole token."""
    ids = "|".join(re.escape(e) for e in sorted(entity_ids, key=len, reverse=True))
    return re.compile(rf"(?<![A-Za-z0-9_])(?:{ids})(?![A-Za-z0-9_])" if ids else r"(?!)")


def rewrite(text: str, mapping: dict[str, str]) -> tuple[str, Counter]:
    """Replace all mapped IDs in one pass, so a->b and b->c never chain."""
    hits: Counter = Counter()

    def substitute(match: re.Match) -> str:
        hits[match[0]] += 1
        return mapping[match[0]]

    return token_regex(mapping).sub(substitute, text), hits


def make_plan(ha: HAGuest, mapping: dict[str, str], unmatched: dict[str, str]):
    """Return ``({file: (new text, hits)}, {unmatched ID: {file: count}})``."""
    changes, missing = {}, {}
    missing_re = token_regex(unmatched)
    ids = "".join(f"{e}\n" for e in (*mapping, *unmatched)).encode()
    if not ids:
        return changes, missing
    for line in ha.run(FIND_FILES.format(root=ha.path("")), stdin=ids).splitlines():
        name = line.removeprefix("./")
        text = ha.read(name).decode()
        new_text, hits = rewrite(text, mapping)
        if hits:
            if name.startswith(".storage/"):
                json.loads(new_text)
            changes[name] = (new_text, hits)
        for entity_id, count in Counter(missing_re.findall(text)).items():
            missing.setdefault(entity_id, {})[name] = count
    return changes, missing


def parse_map(value: str) -> tuple[str, str]:
    entity = r"[a-z0-9_]+\.[a-z0-9_]+"
    match = re.fullmatch(rf"({entity})=({entity})", value)
    if not match:
        raise argparse.ArgumentTypeError("expected old_entity_id=new_entity_id")
    return match[1], match[2]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path, help="ha_snapshot output from before the rename")
    parser.add_argument("--from", dest="from_node", required=True)
    parser.add_argument("--to", dest="to_node", required=True)
    parser.add_argument("--map", action="append", default=[], type=parse_map, metavar="OLD=NEW",
                        help="override or add a pairing (entity IDs); repeatable")
    parser.add_argument("--apply", action="store_true", help="stop HA core, rewrite the files, start it again")
    parser.add_argument("--vmid", type=int, default=103)
    parser.add_argument("--config-dir", default=CONFIG_DIR)
    args = parser.parse_args()

    ha = HAGuest(args.vmid, args.config_dir)
    old = json.loads(args.snapshot.read_text())
    new = ha.pve_entities(args.to_node)
    if not new:
        raise SystemExit(f"HA has no pve_{args.to_node}_* entities yet")
    paired, unmatched = pair(old, new, args.from_node, args.to_node)
    if not paired and not unmatched:
        raise SystemExit(f"The snapshot has no pve_{args.from_node}_* entities")
    for source, target in args.map:
        paired[source] = target
        unmatched.pop(source, None)
    mapping = {a: b for a, b in paired.items() if a != b}

    changes, missing = make_plan(ha, mapping, unmatched)
    print(f"{len(paired)} paired ({len(mapping)} with a new entity ID), {len(unmatched)} without a counterpart")
    for name, (_, hits) in sorted(changes.items()):
        print(f"\n{name}: {sum(hits.values())} replacement(s)")
        for entity_id, count in sorted(hits.items()):
            print(f"  {entity_id} -> {mapping[entity_id]}  x{count}")
    if missing:
        print("\nUNMATCHED (referenced, but no new entity; left alone, fix with --map or by hand):")
        for entity_id, files in sorted(missing.items()):
            print(f"  {entity_id}  ({unmatched[entity_id]}) in {', '.join(sorted(files))}")
    if not args.apply:
        print("\nDry run; nothing changed. Use --apply to rewrite.")
        return
    if not changes:
        print("\nNothing to rewrite.")
        return

    suffix = f".relink-{datetime.now():%Y%m%d%H%M%S}"
    print("\nStopping HA core...")
    try:
        ha.core("stop")
        # HA flushes .storage on shutdown: recompute from what is on disk now.
        changes, _ = make_plan(ha, mapping, unmatched)
        for name, (text, _) in sorted(changes.items()):
            ha.replace(name, text.encode(), suffix)
            print(f"Rewrote {name} (backup {name}{suffix})")
    finally:
        print("Starting HA core...")
        ha.core("start")


if __name__ == "__main__":
    main()
