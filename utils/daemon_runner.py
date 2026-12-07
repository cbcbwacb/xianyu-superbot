"""Run the local daemon with a bounded, binary-safe stderr history."""

import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time


STDERR_MAX_BYTES = 500_000_000
STDERR_FILE_BYTES = 50_000_000


class BoundedStderrLog:
    """Keep the newest bytes in an active file plus numbered older files.

    .1 is the newest archive. Together with the active file, all archives
    occupy at most max_bytes, including immediately after startup migration.
    Only one daemon runner may own this file family.
    """

    def __init__(self, path, max_bytes=STDERR_MAX_BYTES, file_bytes=STDERR_FILE_BYTES):
        if file_bytes <= 0 or max_bytes < file_bytes or max_bytes % file_bytes:
            raise ValueError("max_bytes must be a positive multiple of file_bytes")
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.file_bytes = file_bytes
        self.backups = max_bytes // file_bytes - 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = None
        archives = sorted(
            (p for p in self.path.parent.iterdir()
             if re.fullmatch(re.escape(self.path.name) + r"\.[1-9][0-9]*", p.name)),
            key=lambda p: int(p.name.rsplit(".", 1)[1]), reverse=True,
        )
        history = archives + ([self.path] if self.path.exists() else [])
        total = sum(p.stat().st_size for p in history)
        if (total > max_bytes
                or any(int(p.name.rsplit(".", 1)[1]) > self.backups for p in archives)
                or any(p.stat().st_size > file_bytes for p in history)):
            # Stream only the retained tail; never load the GB-sized legacy log
            # into memory. The anonymous temporary file is removed even on exit.
            with tempfile.TemporaryFile(dir=self.path.parent) as retained:
                skip = max(0, total - max_bytes)
                for path in history:
                    size = path.stat().st_size
                    if skip >= size:
                        skip -= size
                        continue
                    with path.open("rb") as source:
                        source.seek(skip)
                        shutil.copyfileobj(source, retained, length=64 * 1024)
                    skip = 0
                retained.seek(0)
                for path in history:
                    path.unlink()
                self._open()
                while chunk := retained.read(64 * 1024):
                    self.write(chunk)
        else:
            self._open()

    def _open(self):
        self.file = self.path.open("ab", buffering=0)
        self.size = self.path.stat().st_size

    def _rotate(self):
        self.file.close()
        if self.backups:
            self.path.with_name(f"{self.path.name}.{self.backups}").unlink(missing_ok=True)
            for index in range(self.backups - 1, 0, -1):
                source = self.path.with_name(f"{self.path.name}.{index}")
                if source.exists():
                    source.replace(self.path.with_name(f"{self.path.name}.{index + 1}"))
            self.path.replace(self.path.with_name(f"{self.path.name}.1"))
        else:
            self.path.unlink()
        self._open()

    def write(self, data):
        data = memoryview(data)
        while data:
            if self.size == self.file_bytes:
                self._rotate()
            part = data[:self.file_bytes - self.size]
            written = self.file.write(part)
            self.size += written
            data = data[written:]

    def close(self):
        if self.file is not None:
            self.file.close()


def run(command, log_path):
    """Capture native/Python/child stderr; preserve exit status and stop signals."""
    # launchd already opened the legacy stderr path. Release that descriptor
    # before renaming it, otherwise deleted files would keep occupying disk.
    # Runner diagnostics go to the existing service stdout log.
    os.dup2(sys.stdout.fileno(), sys.stderr.fileno())
    log = BoundedStderrLog(log_path)
    child = None
    previous_handlers = {}
    deadline = None

    def forward(signum, frame):
        nonlocal deadline
        deadline = time.monotonic() + 10
        try:
            child.send_signal(signum)
        except ProcessLookupError:
            pass

    try:
        # Stay in launchd's process group so its restart/stop cleanup also
        # reaches browser helpers, even if the runner itself is force-killed.
        child = subprocess.Popen(command, stderr=subprocess.PIPE)
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            previous_handlers[signum] = signal.signal(signum, forward)
        with selectors.DefaultSelector() as selector:
            selector.register(child.stderr, selectors.EVENT_READ)
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    try:
                        child.kill()
                    except ProcessLookupError:
                        pass
                    deadline = None
                ready = selector.select(timeout=0.25)
                if ready:
                    data = os.read(child.stderr.fileno(), 64 * 1024)
                    if data:
                        log.write(data)
                    else:
                        selector.unregister(child.stderr)
                elif child.poll() is not None:
                    break
        result = child.wait()
        return result if result >= 0 else 128 - result
    finally:
        if child is not None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            child.wait()
            child.stderr.close()
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        log.close()


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[2:], sys.argv[1]))
