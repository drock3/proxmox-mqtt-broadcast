"""Access to a Home Assistant OS VM through the QEMU guest agent."""

import base64
import json
import shlex
import subprocess

CONFIG_DIR = "/mnt/data/supervisor/homeassistant"
CHUNK = 512 * 1024  # guest-exec replies are size-limited; large ones can hang the agent


class HAGuest:
    """Runs commands and reads/writes files in the HAOS VM."""

    def __init__(self, vmid: int = 103, config_dir: str = CONFIG_DIR) -> None:
        self.vmid = vmid
        self.config_dir = config_dir.rstrip("/")

    def run(self, command: str, *, stdin: bytes | None = None, timeout: int = 60) -> str:
        """Run a shell command in the VM and return stdout; raises on failure."""
        args = ["qm", "guest", "exec", str(self.vmid), "--timeout", str(timeout)]
        if stdin is not None:
            args += ["--pass-stdin", "1"]
        result = subprocess.run(
            [*args, "--", "sh", "-c", command],
            input=stdin if stdin is not None else b"", capture_output=True, timeout=timeout + 30,
        )
        if result.returncode:
            raise RuntimeError(f"qm guest exec failed: {result.stderr.decode().strip()}")
        reply = json.loads(result.stdout)
        if not reply.get("exited") or reply.get("exitcode") != 0:
            raise RuntimeError(f"Command failed in VM {self.vmid}: {reply.get('err-data', reply.get('exitcode'))}")
        if reply.get("out-truncated"):
            raise RuntimeError("Guest agent truncated the output")
        return reply.get("out-data", "")

    def path(self, name: str) -> str:
        return shlex.quote(f"{self.config_dir}/{name}")

    def read(self, name: str) -> bytes:
        """Read a file (relative to the config dir) in chunks, verified by checksum."""
        path = self.path(name)
        size, digest = self.run(f"stat -c %s {path} && sha256sum < {path}").split()[:2]
        data = b"".join(
            base64.b64decode(self.run(f"dd if={path} bs={CHUNK} skip={i} count=1 2>/dev/null | base64 -w0"))
            for i in range(-(-int(size) // CHUNK))
        )
        if _sha256(data) != digest:
            raise RuntimeError(f"{name} changed while it was being read; try again")
        return data

    def replace(self, name: str, data: bytes, backup_suffix: str) -> None:
        """Back a file up, then overwrite it in place (keeps owner and mode)."""
        path, backup, tmp = (self.path(name + s) for s in ("", backup_suffix, ".relink-tmp"))
        encoded = base64.b64encode(data)
        self.run(f"cp -p {path} {backup} && : > {tmp} && chmod 600 {tmp}")
        for i in range(0, len(encoded), CHUNK):
            self.run(f"cat >> {tmp}", stdin=encoded[i:i + CHUNK])
        self.run(
            f"base64 -d {tmp} > {tmp}.out && "
            f'[ "$(sha256sum < {tmp}.out | cut -d" " -f1)" = {_sha256(data)} ] && '
            f"cat {tmp}.out > {path} && rm {tmp} {tmp}.out"
        )

    def core(self, action: str) -> None:
        """Run ``ha core <action>`` through the Supervisor CLI container."""
        self.run(f"docker exec hassio_cli ha core {action}", timeout=600)

    def pve_entities(self, node: str | None = None) -> dict[str, str]:
        """Current ``{unique_id: entity_id}`` of the bridge's MQTT entities."""
        return pve_entities(json.loads(self.read(".storage/core.entity_registry")), node)


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def pve_entities(registry: dict, node: str | None = None) -> dict[str, str]:
    """Pick live ``pve_*`` MQTT entities from a registry (ignores deleted ones)."""
    prefix = f"pve_{node}_" if node else "pve_"
    return {
        e["unique_id"]: e["entity_id"]
        for e in registry["data"]["entities"]
        if e["platform"] == "mqtt" and str(e["unique_id"]).startswith(prefix)
    }
