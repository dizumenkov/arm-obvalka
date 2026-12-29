"""Nonblocking shared/exclusive application maintenance gate."""
from threading import Lock


class MaintenanceGate:
    def __init__(self):
        self.lock = Lock()
        self.active = 0
        self.exclusive = False

    def enter(self, exclusive=False):
        with self.lock:
            if self.exclusive or (exclusive and self.active):
                return False
            if exclusive:
                self.exclusive = True
            else:
                self.active += 1
            return True

    def leave(self, exclusive=False):
        with self.lock:
            if exclusive:
                self.exclusive = False
            else:
                self.active -= 1
