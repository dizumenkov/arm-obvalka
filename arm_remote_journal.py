"""One in-memory journal snapshot for all remote viewers in a process."""
import threading
import time


class RemoteJournalCache:
    INTERVAL = 3.0
    STALE_AFTER = 8.0
    IDLE = 30.0

    def __init__(self, loader, encode, logger):
        self.loader, self.encode, self.logger = loader, encode, logger
        self.lock = threading.Lock()
        self.payload = None
        self.started = -1.0
        self.updated = None
        self.error = None
        self.demand = None
        self.worker = None

    def publish(self, result, started):
        payload = self.encode(result)
        with self.lock:
            if started >= self.started:
                self.payload = payload
                self.started = started
                self.updated = time.monotonic()
                self.error = None

    def invalidate(self):
        """Never serve a pre-clear snapshot after successful maintenance."""
        with self.lock:
            self.payload = None
            self.updated = None
            self.started = time.monotonic()
            self.error = None

    def get(self):
        """No storage access, no waiting for the loader."""
        with self.lock:
            now = time.monotonic()
            self.demand = now
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._run, name="arm-remote-journal", daemon=True)
                self.worker.start()
            age = None if self.updated is None else now - self.updated
            stale = age is not None and (age >= self.STALE_AFTER or self.error is not None)
            return self.payload, stale, self.error

    def _run(self):
        while True:
            with self.lock:
                now = time.monotonic()
                if now - self.demand >= self.IDLE:
                    self.worker = None
                    return
                due = self.updated is None or now - self.updated >= self.INTERVAL
            if due:
                try:
                    self.publish(self.loader(), now)
                except Exception as exc:
                    with self.lock:
                        if now >= self.started:
                            changed = self.error != "snapshot_error"
                            self.error = "snapshot_error"
                        else:
                            changed = False
                    if changed:
                        self.logger.warning("Remote journal snapshot failed: %s", exc, exc_info=True)
            time.sleep(self.INTERVAL)
