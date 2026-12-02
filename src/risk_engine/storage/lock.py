import fcntl
import os
from pathlib import Path


class WorkerLock:
    """Exclusive OS file lock. Released automatically if the process dies."""

    def __init__(self, path: Path):
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> bool:
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError("another worker holds the lock")
        return self

    def __exit__(self, *exc):
        self.release()
