"""Durable publication of local operator configuration files."""
import os
from pathlib import Path
import tempfile


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path, contents):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            if path.exists() and os.geteuid() == 0:
                os.fchown(output.fileno(), path.stat().st_uid, path.stat().st_gid)
            output.write(contents.encode())
            output.flush()
            os.fsync(output.fileno())
            temporary.replace(path)
            sync_dir(path.parent)
        finally:
            temporary.unlink(missing_ok=True)
