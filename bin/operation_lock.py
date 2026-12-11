"""Serialise operations on an installation's stable root directory."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import sys

CAPACITY_JOURNAL = "backup/.capacity.json"
LINK_TLS_JOURNAL = "state/tls/.link-install.json"


class OperationConflict(RuntimeError):
    pass


def acquire(root, fd, recovery=False, allow_incomplete_tls=False, capacity_recovery=False):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise OperationConflict("Another node operation is running. Retry when it finishes.") from None
    if not capacity_recovery and (root / CAPACITY_JOURNAL).exists():
        raise OperationConflict("Interrupted capacity change. Run ./bin/forgesworn-node capacity --recover first.")
    if not recovery and (root / "backup" / ".restore").exists():
        raise OperationConflict("Backup or restore in progress or interrupted. Run ./bin/forgesworn-node restore --recover first.")
    if not allow_incomplete_tls and (root / LINK_TLS_JOURNAL).exists():
        raise OperationConflict("Interrupted Link Home TLS install. Run install-tls with your certificate and key first.")


@contextmanager
def node_operation(root, recovery=False, allow_incomplete_tls=False, capacity_recovery=False):
    fd = os.open(root, os.O_RDONLY)
    try:
        acquire(root, fd, recovery, allow_incomplete_tls, capacity_recovery)
        yield fd
    finally:
        os.close(fd)


if __name__ == "__main__":
    # The shell owns descriptor 9 and keeps it open through its Docker command.
    try:
        acquire(Path(sys.argv[1]), 9)
    except (OSError, OperationConflict) as error:
        sys.exit(str(error))
