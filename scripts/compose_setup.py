"""Create only missing local Compose secrets. Never print credential material."""

import base64
import os
from pathlib import Path
import secrets


def initialize(directory: Path):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("postgres", "runtime", "vault", "grafana"):
        target = directory / name
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if target.is_symlink() or not target.is_file() or target.stat().st_mode & 0o077:
                raise ValueError(f"Expected a private file for {name}")
            if len(base64.b64decode(target.read_bytes().strip(), altchars=b"-_", validate=True)) != 32:
                raise ValueError(f"Invalid local secret for {name}")
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(base64.urlsafe_b64encode(secrets.token_bytes(32)) + b"\n")


if __name__ == "__main__":
    initialize(Path(__file__).resolve().parents[1] / "output/compose/secrets")
    print("Local Compose secrets ready.")
