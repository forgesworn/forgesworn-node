"""Serialise operations on an installation's stable root directory."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import sys


class OperationConflict(RuntimeError):
    pass


def acquire(root, fd, recovery=False):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise OperationConflict("Another node operation is running. Retry when it finishes.") from None
    if not recovery and (root / "backup" / ".restore").exists():
        raise OperationConflict("Interrupted restore. Run ./bin/forgesworn-node restore --recover first.")


@contextmanager
def node_operation(root, recovery=False):
    fd = os.open(root, os.O_RDONLY)
    try:
        acquire(root, fd, recovery)
        yield fd
    finally:
        os.close(fd)


if __name__ == "__main__":
    # The shell owns descriptor 9 and keeps it open through its Docker command.
    try:
        acquire(Path(sys.argv[1]), 9)
    except (OSError, OperationConflict) as error:
        sys.exit(str(error))
