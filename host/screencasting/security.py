"""TLS identity of this computer and the list of paired devices."""
import hashlib
import hmac
import json
import logging
import secrets
import ssl
import subprocess
import time
from pathlib import Path

from .config import config_dir

log = logging.getLogger(__name__)


class Identity:
    """Self-signed certificate; devices pin its SHA-256 fingerprint when they pair."""

    def __init__(self, directory: Path | None = None):
        self.dir = directory or config_dir() / "tls"
        self.cert = self.dir / "cert.pem"
        self.key = self.dir / "key.pem"

    def ensure(self):
        if self.cert.exists() and self.key.exists():
            return
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
            "-nodes", "-days", "3650", "-subj", "/CN=screen-casting",
            "-keyout", str(self.key), "-out", str(self.cert),
        ], check=True, capture_output=True, timeout=30)
        self.key.chmod(0o600)
        log.info("created TLS identity in %s", self.dir)

    @property
    def fingerprint(self) -> str:
        der = ssl.PEM_cert_to_DER_cert(self.cert.read_text())
        return hashlib.sha256(der).hexdigest()

    def server_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.cert, self.key)
        return ctx


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class DeviceStore:
    """devices.json: paired devices and their per-device settings.

    {"<device id>": {"name": ..., "token_sha256": ..., "paired_at": ...,
                     "restore_token": ..., "settings": {...}}}
    """

    def __init__(self, path: Path | None = None):
        self.path = path or config_dir() / "devices.json"
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2) + "\n")
        tmp.chmod(0o600)
        tmp.replace(self.path)

    def get(self, device_id: str) -> dict:
        return self.data.setdefault(device_id, {})

    def is_paired(self, device_id: str, token: str | None) -> bool:
        stored = self.data.get(device_id, {}).get("token_sha256")
        return bool(stored and token and hmac.compare_digest(stored, _hash(token)))

    def pair(self, device_id: str, name: str) -> str:
        token = secrets.token_urlsafe(32)
        d = self.get(device_id)
        d.update(name=name, token_sha256=_hash(token), paired_at=int(time.time()))
        self.save()
        return token

    def forget(self, device_id: str):
        self.data.pop(device_id, None)
        self.save()

    def paired(self) -> dict[str, dict]:
        return {k: v for k, v in self.data.items() if v.get("token_sha256")}
